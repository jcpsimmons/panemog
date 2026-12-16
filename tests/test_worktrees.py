import argparse
import io
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.config import load_config
from panemog.hooks import handle_hook
from panemog.state import load_pane_state, save_pane_state
from panemog.worktrees import (
    clean_worktrees,
    cmd_wt,
    create_worktree,
    find_repo_root,
    isolate_pane,
    list_git_worktrees,
    sanitize_branch_dir,
    spawn_worktree_pane,
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )


def _init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "master", str(path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test User")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "initial commit")
    return path.resolve()


class IsolatePaneTests(unittest.TestCase):
    def test_overlay_preserves_original_and_uses_source_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp) / "repo")
            source, _ = create_worktree(repo, "second")
            _git(source, "commit", "--allow-empty", "-m", "source only")
            (source / "README.md").write_text("unsaved edits")
            row = {"pane_id": "0", "term_id": "terminal_0", "agent": "codex",
                   "cwd": str(source), "status": "idle", "slot": 2, "shared_with": ["3"]}
            with (
                mock.patch("panemog.worktrees._stream_on", return_value=False),
                mock.patch("panemog.worktrees.list_panes", return_value=[{"id": 0}]),
                mock.patch("panemog.worktrees.list_pane_states", return_value=[row]) as states,
                mock.patch("panemog.queue.load_queues") as queues,
                mock.patch("panemog.worktrees.new_pane", return_value=(True, "terminal_2")) as launch,
            ):
                queues.return_value = {"panes": {"0": {"items": ["next"]}}}
                self.assertIn("queued", isolate_pane("demo", row, None, "mog"))
                launch.assert_not_called()
                queues.return_value = {"panes": {}}
                states.side_effect = [[row], [row | {"status": "working"}]]
                self.assertIn("unchanged", isolate_pane("demo", row, None, "mog"))
                launch.assert_not_called()
                states.side_effect = None
                self.assertIn("open", isolate_pane("demo", row, None, "mog"))
                launch.assert_called_once()
                options = launch.call_args.kwargs
                self.assertTrue(options["in_place"])
                self.assertFalse(options.get("close_replaced_pane", False))
                self.assertEqual(options["pane_id"], "terminal_0")
                target = Path(options["cwd"])
                self.assertEqual(_git(target, "rev-parse", "HEAD").stdout,
                                 _git(source, "rev-parse", "HEAD").stdout)
                self.assertEqual((target / "README.md").read_text(), "hello\n")
                self.assertEqual((source / "README.md").read_text(), "unsaved edits")


class SanitizeBranchDirTests(unittest.TestCase):
    def test_sanitize_branch_dir_cases(self) -> None:
        self.assertEqual(sanitize_branch_dir("feat/auth"), "feat-auth")
        self.assertEqual(sanitize_branch_dir("feat/oauth2/google"), "feat-oauth2-google")
        self.assertEqual(sanitize_branch_dir("fix_bug-12"), "fix_bug-12")
        self.assertEqual(sanitize_branch_dir("release/v1.2.3"), "release-v1.2.3")
        self.assertEqual(sanitize_branch_dir("feat//auth/"), "feat-auth")
        self.assertEqual(sanitize_branch_dir("user@host:my branch"), "user-host-my-branch")
        self.assertEqual(sanitize_branch_dir("../../etc/passwd"), "etc-passwd")
        self.assertEqual(sanitize_branch_dir("..."), "worktree")
        self.assertEqual(sanitize_branch_dir("   "), "worktree")


class FindRepoRootTests(unittest.TestCase):
    def test_find_repo_root_mocked_and_errors(self) -> None:
        ok_proc = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="/Users/dev/project\n", stderr=""
        )
        with mock.patch("panemog.worktrees.subprocess.run", return_value=ok_proc) as m_run:
            root = find_repo_root("/Users/dev/project/src")
        self.assertEqual(root, Path("/Users/dev/project"))
        self.assertEqual(
            m_run.call_args.args[0],
            ["git", "-C", "/Users/dev/project/src", "rev-parse", "--show-toplevel"],
        )

        fail_proc = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="not a git repository"
        )
        with mock.patch("panemog.worktrees.subprocess.run", return_value=fail_proc):
            self.assertIsNone(find_repo_root("/tmp/not-a-repo"))

        with mock.patch(
            "panemog.worktrees.subprocess.run", side_effect=OSError("git missing")
        ):
            self.assertIsNone(find_repo_root("/tmp"))

    def test_find_repo_root_real_repo_from_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp) / "repo")
            sub = repo / "a" / "b"
            sub.mkdir(parents=True)
            self.assertEqual(find_repo_root(sub), repo)


class ListGitWorktreesTests(unittest.TestCase):
    def test_porcelain_parsing_variants(self) -> None:
        porcelain = (
            "worktree /Users/dev/app\n"
            "HEAD 1111111111111111111111111111111111111111\n"
            "branch refs/heads/master\n"
            "\n"
            "worktree /Users/dev/app-wt/feat-auth\n"
            "HEAD 2222222222222222222222222222222222222222\n"
            "branch refs/heads/feat/auth\n"
            "locked reason here\n"
            "\n"
            "worktree /Users/dev/app-wt/detached\n"
            "HEAD 3333333333333333333333333333333333333333\n"
            "detached\n"
            "\n"
            "worktree /Users/dev/bare.git\n"
            "bare"
        )
        proc = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=porcelain, stderr=""
        )
        with mock.patch("panemog.worktrees.subprocess.run", return_value=proc) as m_run:
            wts = list_git_worktrees(Path("/Users/dev/app"))

        self.assertEqual(
            m_run.call_args.args[0],
            ["git", "-C", "/Users/dev/app", "worktree", "list", "--porcelain"],
        )
        self.assertEqual(
            wts,
            [
                {
                    "path": Path("/Users/dev/app"),
                    "head": "1111111111111111111111111111111111111111",
                    "branch": "master",
                    "bare": False,
                    "is_main": True,
                },
                {
                    "path": Path("/Users/dev/app-wt/feat-auth"),
                    "head": "2222222222222222222222222222222222222222",
                    "branch": "feat/auth",
                    "bare": False,
                    "is_main": False,
                },
                {
                    "path": Path("/Users/dev/app-wt/detached"),
                    "head": "3333333333333333333333333333333333333333",
                    "branch": "",
                    "bare": False,
                    "is_main": False,
                },
                {
                    "path": Path("/Users/dev/bare.git"),
                    "head": "",
                    "branch": "",
                    "bare": True,
                    "is_main": False,
                },
            ],
        )

    def test_list_git_worktrees_error_returns_empty(self) -> None:
        fail = subprocess.CompletedProcess(args=[], returncode=128, stdout="", stderr="err")
        with mock.patch("panemog.worktrees.subprocess.run", return_value=fail):
            self.assertEqual(list_git_worktrees(Path("/tmp/none")), [])


class CreateWorktreeTests(unittest.TestCase):
    def test_create_worktree_new_branch_and_base_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "myrepo"
            repo.mkdir()
            show_ref_miss = subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr=""
            )
            add_ok = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            )
            with mock.patch(
                "panemog.worktrees.subprocess.run",
                side_effect=[show_ref_miss, add_ok],
            ) as m_run:
                wt_path, created = create_worktree(repo, "feat/auth", base_ref="origin/main")

        expected_target = repo.parent / "myrepo-wt" / "feat-auth"
        self.assertEqual(wt_path, expected_target)
        self.assertTrue(created)
        self.assertEqual(
            m_run.call_args_list[0].args[0],
            ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", "refs/heads/feat/auth"],
        )
        self.assertEqual(
            m_run.call_args_list[1].args[0],
            [
                "git",
                "-C",
                str(repo),
                "worktree",
                "add",
                "-b",
                "feat/auth",
                str(expected_target),
                "origin/main",
            ],
        )

    def test_create_worktree_existing_branch_uses_non_dash_b(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "myrepo"
            repo.mkdir()
            custom_base = Path(tmp) / "custom-wts"
            show_ref_hit = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            )
            add_ok = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            )
            with mock.patch(
                "panemog.worktrees.subprocess.run",
                side_effect=[show_ref_hit, add_ok],
            ) as m_run:
                wt_path, created = create_worktree(repo, "feat/auth", base_dir=custom_base)

        expected_target = custom_base / "feat-auth"
        self.assertEqual(wt_path, expected_target)
        self.assertTrue(created)
        self.assertEqual(
            m_run.call_args_list[1].args[0],
            ["git", "-C", str(repo), "worktree", "add", str(expected_target), "feat/auth"],
        )

    def test_create_worktree_reuses_existing_worktree_without_git_add(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "myrepo"
            repo.mkdir()
            existing = repo.parent / "myrepo-wt" / "feat-auth"
            existing.mkdir(parents=True)
            (existing / ".git").write_text("gitdir: ...\n", encoding="utf-8")

            with mock.patch("panemog.worktrees.subprocess.run") as m_run:
                wt_path, created = create_worktree(repo, "feat/auth")

        self.assertEqual(wt_path, existing)
        self.assertFalse(created)
        m_run.assert_not_called()

    def test_create_worktree_real_git_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp) / "proj")
            wt1, created1 = create_worktree(repo, "feat/payments")
            self.assertTrue(created1)
            self.assertTrue(wt1.is_dir())
            self.assertEqual(wt1, repo.parent / "proj-wt" / "feat-payments")

            # Second call reuses existing worktree cleanly.
            wt2, created2 = create_worktree(repo, "feat/payments")
            self.assertFalse(created2)
            self.assertEqual(wt2, wt1)

            # Remove worktree directory via git; branch still exists, re-adding checks it out cleanly.
            _git(repo, "worktree", "remove", str(wt1))
            wt3, created3 = create_worktree(repo, "feat/payments")
            self.assertTrue(created3)
            self.assertEqual(wt3, wt1)
            self.assertTrue(wt3.is_dir())


class SpawnWorktreePaneTests(unittest.TestCase):
    def _isolated_env(self, stack: ExitStack) -> Path:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        env = {
            "PANEMOG_STATE_DIR": str(tmp / "state"),
            "PANEMOG_CONFIG": str(tmp / "nonexistent.toml"),
            "ZELLIJ_SESSION_NAME": "",
        }
        stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
        return tmp

    def test_spawn_worktree_pane_locks_title_renames_and_balances(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = (tmp / "app").resolve()
            repo.mkdir()
            wt_dir = (tmp / "app-wt" / "feat-auth").resolve()
            cfg = load_config(tmp / "nonexistent.toml")

            stack.enter_context(mock.patch("panemog.worktrees.find_repo_root", return_value=repo))
            stack.enter_context(
                mock.patch("panemog.worktrees.create_worktree", return_value=(wt_dir, True))
            )
            stack.enter_context(
                mock.patch("panemog.worktrees.current_tab_info", return_value={"tab_id": 0})
            )
            stack.enter_context(
                mock.patch(
                    "panemog.worktrees.list_panes",
                    return_value=[
                        {"id": 1, "is_plugin": False, "is_floating": False, "is_suppressed": False, "tab_id": 0},
                        {"id": 2, "is_plugin": False, "is_floating": False, "is_suppressed": False, "tab_id": 0},
                    ],
                )
            )
            mock_new = stack.enter_context(
                mock.patch("panemog.worktrees.new_pane", return_value=(True, "terminal_12"))
            )
            mock_rename = stack.enter_context(
                mock.patch("panemog.worktrees.rename_pane", return_value=True)
            )
            mock_bal = mock.MagicMock(return_value=0)
            out = io.StringIO()
            stack.enter_context(redirect_stdout(out))

            rc = spawn_worktree_pane(
                cfg,
                "panemog",
                "feat/auth",
                "claude",
                cwd=repo,
                base_ref="master",
                panemog_bin="/usr/local/bin/mog",
                balance_fn=mock_bal,
            )
            st = load_pane_state("panemog", "12")

        self.assertEqual(rc, 0)
        mock_new.assert_called_once_with(
            "panemog",
            [
                "/usr/local/bin/mog",
                "_pane",
                "--agent",
                "claude",
                "--slot",
                "3",
                "--cwd",
                str(wt_dir),
            ],
            cwd=str(wt_dir),
            name="○ feat/auth",
            direction=None,
            floating=False,
        )
        mock_rename.assert_called_once_with("panemog", "terminal_12", "○ feat/auth")
        mock_bal.assert_called_once()
        self.assertEqual(mock_bal.call_args.args[0].session, "panemog")
        self.assertEqual(st["title"], "feat/auth")
        self.assertTrue(st["title_locked"])
        self.assertEqual(st["title_source"], "manual")
        self.assertEqual(st["status"], "fresh")
        self.assertEqual(st["agent"], "claude")
        self.assertEqual(st["cwd"], str(wt_dir))
        self.assertIn("created worktree", out.getvalue())

    def test_locked_worktree_title_preserved_by_pane_and_hooks(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "app")
            cfg = load_config(tmp / "nonexistent.toml")

            stack.enter_context(
                mock.patch("panemog.worktrees.current_tab_info", return_value=None)
            )
            stack.enter_context(mock.patch("panemog.worktrees.list_tabs", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            stack.enter_context(
                mock.patch("panemog.worktrees.new_pane", return_value=(True, "terminal_21"))
            )
            stack.enter_context(mock.patch("panemog.worktrees.rename_pane", return_value=True))
            stack.enter_context(redirect_stdout(io.StringIO()))

            rc = spawn_worktree_pane(
                cfg,
                "panemog",
                "feat/auth",
                "claude",
                cwd=repo,
                no_balance=True,
                panemog_bin="/usr/local/bin/mog",
            )
            self.assertEqual(rc, 0)
            wt_dir = repo.parent / "app-wt" / "feat-auth"

            # Simulate `_pane` starting inside the newly created pane, then Claude hooks firing.
            pane_env = {
                "ZELLIJ_PANE_ID": "21",
                "ZELLIJ_SESSION_NAME": "panemog",
            }
            stack.enter_context(mock.patch.dict(os.environ, pane_env, clear=False))
            stack.enter_context(mock.patch("panemog.cli.shutil.which", return_value=None))
            stack.enter_context(mock.patch("panemog.cli.apply_pane_appearance"))
            stack.enter_context(mock.patch("panemog.cli.set_pane_color"))
            # Avoid deleting state when mock `which` returns None by stopping before exit cleanup:
            # Instead test `_cmd_pane` state preservation with shell_on_exit=False and mocked call.
            cfg_no_exit = tmp / "cfg.toml"
            cfg_no_exit.write_text("[grid]\nshell_on_exit = false\n", encoding="utf-8")
            with (
                mock.patch("panemog.cli.shutil.which", return_value="/usr/bin/claude"),
                mock.patch("panemog.cli.os.chdir"),
                mock.patch("panemog.cli.subprocess.call") as mock_call,
            ):
                def _run_claude_hooks(_cmd: list[str]) -> int:
                    st_before = load_pane_state("panemog", "21")
                    self.assertEqual(st_before["title"], "feat/auth")
                    self.assertTrue(st_before["title_locked"])
                    self.assertEqual(st_before["title_source"], "manual")

                    with (
                        mock.patch("panemog.hooks.apply_pane_appearance") as mock_hook_apply,
                        mock.patch("panemog.hooks._spawn_worker") as mock_worker,
                        mock.patch("sys.stdin", io.StringIO(json.dumps({
                            "session_id": "sid-1",
                            "source": "startup",
                            "cwd": str(wt_dir),
                        }))),
                    ):
                        handle_hook("claude", "SessionStart")
                        st_after_start = load_pane_state("panemog", "21")
                        self.assertEqual(st_after_start["title"], "feat/auth")
                        self.assertTrue(st_after_start["title_locked"])

                    with (
                        mock.patch("panemog.hooks.apply_pane_appearance") as mock_hook_apply2,
                        mock.patch("panemog.hooks._spawn_worker") as mock_worker2,
                        mock.patch("sys.stdin", io.StringIO(json.dumps({
                            "session_id": "sid-1",
                            "cwd": str(wt_dir),
                            "prompt": "implement OAuth2 token refresh flow",
                        }))),
                    ):
                        handle_hook("claude", "UserPromptSubmit")
                        mock_worker2.assert_not_called()
                        st_after_prompt = load_pane_state("panemog", "21")
                        self.assertEqual(st_after_prompt["title"], "feat/auth")
                        self.assertTrue(st_after_prompt["title_locked"])
                        self.assertEqual(mock_hook_apply2.call_args.args[5], "feat/auth")
                    return 0

                mock_call.side_effect = _run_claude_hooks
                main(["_pane", "--agent", "claude", "--slot", "1", "--cwd", str(wt_dir), "--config", str(cfg_no_exit)])

    def test_spawn_floating_no_balance_and_dry_run(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = (tmp / "app").resolve()
            repo.mkdir()
            wt_dir = repo.parent / "app-wt" / "fix-bug"
            cfg = load_config(tmp / "nonexistent.toml")

            stack.enter_context(mock.patch("panemog.worktrees.find_repo_root", return_value=repo))
            stack.enter_context(mock.patch("panemog.worktrees.current_tab_info", return_value=None))
            stack.enter_context(mock.patch("panemog.worktrees.list_tabs", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            stack.enter_context(mock.patch("panemog.zellij.find_zellij", return_value="/usr/bin/zellij"))
            mock_create = stack.enter_context(mock.patch("panemog.worktrees.create_worktree"))
            mock_new = stack.enter_context(mock.patch("panemog.worktrees.new_pane"))
            mock_bal = mock.MagicMock(return_value=0)
            out = io.StringIO()
            stack.enter_context(redirect_stdout(out))

            rc_dry = spawn_worktree_pane(
                cfg,
                "work",
                "fix/bug",
                "codex",
                cwd=repo,
                dry_run=True,
                panemog_bin="/usr/local/bin/mog",
                balance_fn=mock_bal,
            )
            self.assertEqual(rc_dry, 0)
            mock_create.assert_not_called()
            mock_new.assert_not_called()
            mock_bal.assert_not_called()
            parsed = shlex.split(out.getvalue().strip())
            self.assertEqual(
                parsed,
                [
                    "/usr/bin/zellij",
                    "--session",
                    "work",
                    "action",
                    "new-pane",
                    "--cwd",
                    str(wt_dir),
                    "--name",
                    "○ fix/bug",
                    "--",
                    "/usr/local/bin/mog",
                    "_pane",
                    "--agent",
                    "codex",
                    "--slot",
                    "1",
                    "--cwd",
                    str(wt_dir),
                ],
            )

            # Floating skips balance
            mock_create.return_value = (wt_dir, False)
            mock_new.return_value = (True, "terminal_8")
            with mock.patch("panemog.worktrees.rename_pane"):
                rc_float = spawn_worktree_pane(
                    cfg,
                    "work",
                    "fix/bug",
                    "codex",
                    cwd=repo,
                    floating=True,
                    panemog_bin="/usr/local/bin/mog",
                    balance_fn=mock_bal,
                )
            self.assertEqual(rc_float, 0)
            self.assertTrue(mock_new.call_args.kwargs["floating"])
            mock_bal.assert_not_called()


class CleanWorktreesTests(unittest.TestCase):
    def test_clean_worktrees_skips_dirty_and_in_use_removes_clean_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp) / "repo")
            wt_active, _ = create_worktree(repo, "feat/active")
            wt_dirty, _ = create_worktree(repo, "feat/dirty")
            wt_clean_idle, _ = create_worktree(repo, "feat/done")

            # Make wt_dirty dirty with an untracked file.
            (wt_dirty / "wip.txt").write_text("uncommitted\n", encoding="utf-8")

            # Mark wt_active as live via a subdirectory path.
            active_subdir = wt_active / "sub"
            active_subdir.mkdir()
            live_cwds = {str(active_subdir)}

            # Dry run reports only wt_clean_idle without deleting it.
            candidates = clean_worktrees(repo, live_cwds, dry_run=True)
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0]["path"].resolve(), wt_clean_idle.resolve())
            self.assertEqual(candidates[0]["branch"], "feat/done")
            self.assertFalse(candidates[0]["removed"])
            self.assertTrue(wt_clean_idle.exists())
            self.assertTrue(wt_dirty.exists())
            self.assertTrue(wt_active.exists())

            # Actual run removes only wt_clean_idle; keeps dirty, active, and main.
            cleaned = clean_worktrees(repo, live_cwds, dry_run=False)
            self.assertEqual(len(cleaned), 1)
            self.assertEqual(cleaned[0]["path"].resolve(), wt_clean_idle.resolve())
            self.assertTrue(cleaned[0]["removed"])
            self.assertFalse(wt_clean_idle.exists())
            self.assertTrue(wt_dirty.exists())
            self.assertTrue(wt_active.exists())
            self.assertTrue(repo.exists())

            remaining_branches = {wt["branch"] for wt in list_git_worktrees(repo)}
            self.assertEqual(remaining_branches, {"master", "feat/active", "feat/dirty"})

    def test_clean_worktrees_runs_remove_and_prune_commands(self) -> None:
        main_wt = Path("/tmp/repo")
        idle_wt = Path("/tmp/repo-wt/idle")
        dirty_wt = Path("/tmp/repo-wt/dirty")
        live_wt = Path("/tmp/repo-wt/live")
        fake_wts = [
            {"path": main_wt, "head": "aaa", "branch": "master", "bare": False, "is_main": True},
            {"path": live_wt, "head": "bbb", "branch": "feat/live", "bare": False, "is_main": False},
            {"path": dirty_wt, "head": "ccc", "branch": "feat/dirty", "bare": False, "is_main": False},
            {"path": idle_wt, "head": "ddd", "branch": "feat/idle", "bare": False, "is_main": False},
        ]

        def fake_git(args: list[str], *, timeout: float = 10.0) -> subprocess.CompletedProcess[str]:
            if args == ["-C", str(dirty_wt), "status", "--porcelain"]:
                return subprocess.CompletedProcess(args, 0, stdout=" M app.py\n", stderr="")
            if args == ["-C", str(idle_wt), "status", "--porcelain"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            if args == ["-C", str(main_wt), "worktree", "remove", str(idle_wt)]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            if args == ["-C", str(main_wt), "worktree", "prune"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            raise AssertionError(f"Unexpected git args: {args}")

        with (
            mock.patch("panemog.worktrees.list_git_worktrees", return_value=fake_wts),
            mock.patch("panemog.worktrees._run_git", side_effect=fake_git) as m_git,
        ):
            cleaned = clean_worktrees(main_wt, {str(live_wt)}, dry_run=False)

        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["path"], idle_wt)
        self.assertTrue(cleaned[0]["removed"])
        git_cmds = [call.args[0] for call in m_git.call_args_list]
        self.assertIn(["-C", str(main_wt), "worktree", "remove", str(idle_wt)], git_cmds)
        self.assertIn(["-C", str(main_wt), "worktree", "prune"], git_cmds)


class WorktreeCliTests(unittest.TestCase):
    def _isolated_env(self, stack: ExitStack) -> Path:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        env = {
            "PANEMOG_STATE_DIR": str(tmp / "state"),
            "PANEMOG_CONFIG": str(tmp / "nonexistent.toml"),
            "ZELLIJ_SESSION_NAME": "",
        }
        stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
        return tmp

    def test_cli_wt_list_text_and_json_and_alias(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "repo")
            wt, _ = create_worktree(repo, "feat/api")

            out_txt = io.StringIO()
            with redirect_stdout(out_txt):
                rc = main(["wt", "list", "-C", str(repo)])
            self.assertEqual(rc, 0)
            self.assertIn("feat/api", out_txt.getvalue())
            self.assertIn(str(wt), out_txt.getvalue())

            out_json = io.StringIO()
            with redirect_stdout(out_json):
                rc2 = main(["worktree", "list", "--json", "-C", str(repo)])
            self.assertEqual(rc2, 0)
            payload = json.loads(out_json.getvalue())
            self.assertEqual(Path(payload["repo_root"]), repo)
            branches = {entry["branch"] for entry in payload["worktrees"]}
            self.assertEqual(branches, {"master", "feat/api"})

    def test_cli_wt_clean_requires_yes_non_tty_and_respects_live_panes(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "repo")
            wt_live, _ = create_worktree(repo, "feat/live")
            wt_stale_state, _ = create_worktree(repo, "feat/stale")
            wt_dirty, _ = create_worktree(repo, "feat/dirty")
            (wt_dirty / "dirty.txt").write_text("x", encoding="utf-8")

            # Pane 1 is live in wt_live; pane 99 is orphaned state (not in live list_panes) so wt_stale_state IS cleanable.
            save_pane_state(
                "sess",
                "1",
                {"pane_id": "1", "session": "sess", "agent": "claude", "cwd": str(wt_live)},
            )
            save_pane_state(
                "sess",
                "99",
                {"pane_id": "99", "session": "sess", "agent": "agy", "cwd": str(wt_stale_state)},
            )
            stack.enter_context(
                mock.patch(
                    "panemog.worktrees.list_panes",
                    return_value=[{"id": 1, "is_plugin": False, "is_suppressed": False}],
                )
            )
            stack.enter_context(mock.patch("panemog.worktrees.sys.stdin.isatty", return_value=False))

            # Dry run previews wt_stale_state without removing it.
            out_dry = io.StringIO()
            with redirect_stdout(out_dry):
                rc_dry = main(["wt", "clean", "--dry-run", "-s", "sess", "-C", str(repo)])
            self.assertEqual(rc_dry, 0)
            self.assertIn(str(wt_stale_state), out_dry.getvalue())
            self.assertTrue(wt_stale_state.exists())

            # Without --yes in non-TTY -> exit code 2, no removal.
            err_no_yes = io.StringIO()
            with redirect_stderr(err_no_yes):
                rc_no_yes = main(["wt", "clean", "-s", "sess", "-C", str(repo)])
            self.assertEqual(rc_no_yes, 2)
            self.assertIn("--yes", err_no_yes.getvalue())
            self.assertTrue(wt_stale_state.exists())

            # With --yes -> removes wt_stale_state, keeps wt_live and wt_dirty.
            out_yes = io.StringIO()
            with redirect_stdout(out_yes):
                rc_yes = main(["wt", "clean", "--yes", "-s", "sess", "-C", str(repo)])
            self.assertEqual(rc_yes, 0)
            self.assertFalse(wt_stale_state.exists())
            self.assertTrue(wt_live.exists())
            self.assertTrue(wt_dirty.exists())

    def test_cli_wt_shorthand_new_and_interactive_prompt(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "repo")
            stack.enter_context(
                mock.patch("panemog.cli._resolve_panemog_bin", return_value="/usr/local/bin/mog")
            )
            stack.enter_context(mock.patch("panemog.worktrees.current_tab_info", return_value=None))
            stack.enter_context(mock.patch("panemog.worktrees.list_tabs", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            mock_new = stack.enter_context(
                mock.patch("panemog.worktrees.new_pane", return_value=(True, "terminal_3"))
            )
            mock_rename = stack.enter_context(
                mock.patch("panemog.worktrees.rename_pane", return_value=True)
            )
            mock_bal = stack.enter_context(mock.patch("panemog.cli._cmd_balance", return_value=0))

            # Shorthand: `mog wt feat/short codex`
            with redirect_stdout(io.StringIO()):
                rc1 = main(["-s", "dev", "-C", str(repo), "wt", "feat/short", "codex"])
            self.assertEqual(rc1, 0)
            wt_short = repo.parent / "repo-wt" / "feat-short"
            self.assertTrue(wt_short.is_dir())
            self.assertEqual(mock_new.call_args.kwargs["name"], "○ feat/short")
            self.assertIn("codex", mock_new.call_args.args[1])
            mock_rename.assert_called_with("dev", "terminal_3", "○ feat/short")
            mock_bal.assert_called_once()

            # Explicit `mog wt new feat/explicit claude --no-balance`
            mock_bal.reset_mock()
            with redirect_stdout(io.StringIO()):
                rc2 = main(["wt", "new", "feat/explicit", "claude", "-s", "dev", "-C", str(repo), "--no-balance"])
            self.assertEqual(rc2, 0)
            self.assertTrue((repo.parent / "repo-wt" / "feat-explicit").is_dir())
            mock_bal.assert_not_called()

            # Bare `mog wt` in non-TTY -> exit 2
            with (
                mock.patch("panemog.worktrees.sys.stdin.isatty", return_value=False),
                redirect_stderr(io.StringIO()),
            ):
                rc_nontty = main(["wt", "-C", str(repo)])
            self.assertEqual(rc_nontty, 2)

            # Bare `mog wt` in interactive TTY popup -> prompts for branch + agent
            with (
                mock.patch("panemog.worktrees.sys.stdin.isatty", return_value=True),
                mock.patch("builtins.input", side_effect=["feat/popup", ""]),
                redirect_stdout(io.StringIO()),
            ):
                rc_tty = main(["wt", "-s", "dev", "-C", str(repo), "--floating"])
            self.assertEqual(rc_tty, 0)
            self.assertTrue((repo.parent / "repo-wt" / "feat-popup").is_dir())
            self.assertTrue(mock_new.call_args.kwargs["floating"])
            self.assertEqual(load_pane_state("dev", "3")["title"], "feat/popup")

    def test_cli_add_with_worktree_flag_delegates_to_spawn_worktree_pane(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "repo")
            stack.enter_context(
                mock.patch("panemog.cli._resolve_panemog_bin", return_value="/usr/local/bin/mog")
            )
            stack.enter_context(mock.patch("panemog.worktrees.current_tab_info", return_value=None))
            stack.enter_context(mock.patch("panemog.worktrees.list_tabs", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            mock_new = stack.enter_context(
                mock.patch("panemog.worktrees.new_pane", return_value=(True, "terminal_9"))
            )
            mock_rename = stack.enter_context(
                mock.patch("panemog.worktrees.rename_pane", return_value=True)
            )
            mock_bal = stack.enter_context(mock.patch("panemog.cli._cmd_balance", return_value=0))

            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(
                    [
                        "add",
                        "claude",
                        "--worktree",
                        "feat/add-wt",
                        "--base",
                        "master",
                        "-s",
                        "grid",
                        "-C",
                        str(repo),
                        "-d",
                        "right",
                    ]
                )

            self.assertEqual(rc, 0)
            expected_wt = repo.parent / "repo-wt" / "feat-add-wt"
            self.assertTrue(expected_wt.is_dir())
            mock_new.assert_called_once_with(
                "grid",
                [
                    "/usr/local/bin/mog",
                    "_pane",
                    "--agent",
                    "claude",
                    "--slot",
                    "1",
                    "--cwd",
                    str(expected_wt),
                ],
                cwd=str(expected_wt),
                name="○ feat/add-wt",
                direction="right",
                floating=False,
            )
            mock_rename.assert_called_once_with("grid", "terminal_9", "○ feat/add-wt")
            mock_bal.assert_called_once()
            st = load_pane_state("grid", "9")
            self.assertEqual(st["title"], "feat/add-wt")
            self.assertTrue(st["title_locked"])

    def test_cli_add_empty_worktree_returns_error(self) -> None:
        with ExitStack() as stack:
            self._isolated_env(stack)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = main(["add", "--worktree", "   "])
            self.assertEqual(rc, 2)
            self.assertIn("cannot be empty", err.getvalue())

    def test_cmd_wt_direct_namespace_interactive_clean_abort_and_confirm(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "repo")
            wt_idle, _ = create_worktree(repo, "feat/abort")
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.sys.stdin.isatty", return_value=True))

            with (
                mock.patch("builtins.input", return_value="n"),
                redirect_stdout(io.StringIO()) as out_abort,
            ):
                rc = cmd_wt(
                    argparse.Namespace(action="clean", cwd=str(repo), session="panemog"),
                    panemog_bin="mog",
                )
            self.assertEqual(rc, 0)
            self.assertIn("Aborted.", out_abort.getvalue())
            self.assertTrue(wt_idle.exists())

            with (
                mock.patch("builtins.input", return_value="y"),
                redirect_stdout(io.StringIO()) as out_yes,
            ):
                rc2 = cmd_wt(
                    argparse.Namespace(action="clean", cwd=str(repo), session="panemog"),
                    panemog_bin="mog",
                )
            self.assertEqual(rc2, 0)
            self.assertIn("Removed worktree", out_yes.getvalue())
            self.assertFalse(wt_idle.exists())

    def test_spawn_from_inside_linked_worktree_uses_main_repo_root(self) -> None:
        with ExitStack() as stack:
            tmp = self._isolated_env(stack)
            repo = _init_git_repo(tmp / "repo")
            wt_one, _ = create_worktree(repo, "feat/one")
            cfg = load_config(tmp / "nonexistent.toml")
            stack.enter_context(mock.patch("panemog.worktrees.current_tab_info", return_value=None))
            stack.enter_context(mock.patch("panemog.worktrees.list_tabs", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            mock_new = stack.enter_context(
                mock.patch("panemog.worktrees.new_pane", return_value=(True, "terminal_4"))
            )
            stack.enter_context(mock.patch("panemog.worktrees.rename_pane", return_value=True))
            with redirect_stdout(io.StringIO()):
                rc = spawn_worktree_pane(
                    cfg,
                    "panemog",
                    "feat/two",
                    "claude",
                    cwd=wt_one,
                    no_balance=True,
                )
            self.assertEqual(rc, 0)
            expected_wt_two = repo.parent / "repo-wt" / "feat-two"
            self.assertTrue(expected_wt_two.is_dir())
            self.assertEqual(mock_new.call_args.kwargs["cwd"], str(expected_wt_two))


if __name__ == "__main__":
    unittest.main()
