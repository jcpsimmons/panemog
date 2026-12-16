import argparse
import curses
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.checkouts import shared_checkouts
from panemog.config import load_config
from panemog.dashboard import _display_width
from panemog.diffview import (
    MAX_PATCH_LINES,
    SHIP_PROMPT,
    _normalize_numstat_path,
    _parse_numstat,
    _parse_status_porcelain,
    build_diff_parser,
    cmd_diff,
    collect_pane_diffs,
    render_diff_list_lines,
    render_patch_lines,
    run_diff,
)
from panemog.state import save_pane_state
from panemog.worktrees import create_worktree, list_git_worktrees

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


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
    (path / "README.md").write_text("line 1\nline 2\nline 3\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "initial commit")
    return path.resolve()


class _FakeStdscr:
    def __init__(self, keys: list[int], max_y: int = 24, max_x: int = 100) -> None:
        self._keys = iter(keys)
        self._max_y = max_y
        self._max_x = max_x
        self.frames: list[list[str]] = []
        self._cur_lines: dict[int, str] = {}
        self.timeout_ms: int | None = None
        self.keypad_enabled: bool | None = None

    def keypad(self, flag: bool) -> None:
        self.keypad_enabled = flag

    def timeout(self, ms: int) -> None:
        self.timeout_ms = ms

    def getmaxyx(self) -> tuple[int, int]:
        return self._max_y, self._max_x

    def erase(self) -> None:
        self._cur_lines = {}

    def addstr(self, y: int, x: int, text: str, _attr: int = 0) -> None:
        self._cur_lines[y] = text

    def refresh(self) -> None:
        ordered = [self._cur_lines[k] for k in sorted(self._cur_lines)]
        self.frames.append(ordered)

    def getch(self) -> int:
        return next(self._keys, ord("q"))


class PorcelainAndNumstatUnitTests(unittest.TestCase):
    def test_parse_porcelain_and_numstat_renames_binary_and_quotes(self) -> None:
        porcelain = (
            " M README.md\n"
            "A  src/new.py\n"
            "R  sub/old.txt -> sub/new.txt\n"
            '?? "dir with space/note.txt"\n'
            "!! ignored.log\n"
        )
        parsed_status = _parse_status_porcelain(porcelain)
        self.assertEqual(
            parsed_status,
            [
                ("M", "README.md"),
                ("A", "src/new.py"),
                ("R", "sub/new.txt"),
                ("??", "dir with space/note.txt"),
            ],
        )

        numstat = (
            "4\t2\tREADME.md\n"
            "10\t0\tsrc/new.py\n"
            "1\t0\tsub/{old.txt => new.txt}\n"
            "-\t-\tassets/logo.png\n"
        )
        parsed_num = _parse_numstat(numstat)
        self.assertEqual(
            parsed_num,
            {
                "README.md": (4, 2),
                "src/new.py": (10, 0),
                "sub/new.txt": (1, 0),
                "assets/logo.png": (0, 0),
            },
        )
        self.assertEqual(_normalize_numstat_path("{ => nested}/a.py"), "nested/a.py")
        self.assertEqual(_normalize_numstat_path("{old => }/a.py"), "a.py")
        self.assertEqual(_normalize_numstat_path("old.py => new.py"), "new.py")


class CollectPaneDiffsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(Path("/nonexistent/panemog-config.toml"))

    def test_shared_checkout_roots_and_worktree_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_git_repo(root / "repo")
            linked, _ = create_worktree(repo, "isolated")
            (repo / "src").mkdir()
            (root / "alias").symlink_to(repo / "src", target_is_directory=True)
            self.assertEqual(shared_checkouts({
                "1": str(repo), "2": str(root / "alias"),
                "3": str(linked), "4": str(linked),
                "5": str(root), "6": str(root),
                "7": str(repo / "missing"), "8": "",
            }), {"1": ["2"], "2": ["1"], "3": ["4"], "4": ["3"]})

    def test_filtered_shared_checkout_warning_and_stream_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            stack.enter_context(mock.patch.dict(os.environ, {
                "PANEMOG_STATE_DIR": str(root / "state"),
                "PANEMOG_CONFIG": str(root / "missing.toml"),
                "PANEMOG_REDACT": "1",
            }))
            repo = _init_git_repo(root / "private-repo")
            (repo / "src").mkdir()
            linked, _ = create_worktree(repo, "private-branch")
            for pid, cwd in [("1", repo), ("2", repo / "src"), ("3", linked)]:
                save_pane_state("dev", pid, {
                    "pane_id": pid, "agent": "codex", "cwd": str(cwd), "status": "working",
                })
            panes = [{"id": i, "cwd": str(repo)} for i in range(1, 5)]
            stack.enter_context(mock.patch("panemog.diffview.list_panes", return_value=panes))
            items = collect_pane_diffs("dev", self.cfg, pane_filter="1")
            self.assertEqual([i["shared_with"] for i in items], [["2"]])
            for ansi in (True, False):
                lines = render_diff_list_lines("dev", items, ansi=ansi)
                self.assertIn("shared checkout with pane 2 | mog wt <branch>", _strip_ansi("\n".join(lines)))
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cmd_diff(build_diff_parser().parse_args(["-s", "dev", "--json"])), 0)
            self.assertNotIn("private-", buf.getvalue())
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["redacted"])
            self.assertEqual({i["pane_id"]: i["shared_with"] for i in payload["panes"]},
                             {"1": ["2"], "2": ["1"], "3": [], "4": []})

    def test_collect_pane_diffs_real_repo_and_worktree(self) -> None:
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": str(tmp / "state")}, clear=False)
            )
            main_repo = _init_git_repo(tmp / "proj")
            wt_auth, _ = create_worktree(main_repo, "feat/auth")
            wt_clean, _ = create_worktree(main_repo, "feat/clean")
            non_git = tmp / "plain_dir"
            non_git.mkdir()

            # Main repo: modify README.md + create untracked notes.txt
            (main_repo / "README.md").write_text(
                "line 1\nupdated line 2\nline 3\nextra line 4\n",
                encoding="utf-8",
            )
            (main_repo / "notes.txt").write_text("todo 1\ntodo 2\n", encoding="utf-8")

            # Worktree feat/auth: modify README.md & stage new file auth.py
            (wt_auth / "README.md").write_text("line 1\nline 3\n", encoding="utf-8")
            (wt_auth / "auth.py").write_text("def login():\n    return True\n", encoding="utf-8")
            _git(wt_auth, "add", "auth.py")
            wt_subdir = wt_auth / "src"
            wt_subdir.mkdir()

            save_pane_state(
                "dev",
                "1",
                {
                    "pane_id": "1",
                    "agent": "claude",
                    "status": "idle",
                    "title": "main docs",
                    "cwd": str(main_repo),
                },
            )
            save_pane_state(
                "dev",
                "2",
                {
                    "pane_id": "2",
                    "agent": "agy",
                    "status": "working",
                    "title": "oauth flow",
                    "cwd": str(wt_subdir),
                },
            )
            save_pane_state(
                "dev",
                "3",
                {
                    "pane_id": "3",
                    "agent": "codex",
                    "status": "idle",
                    "title": "clean wt",
                    "cwd": str(wt_clean),
                },
            )

            panes = [
                {"id": 99, "is_plugin": True, "is_suppressed": False, "pane_x": 0, "pane_y": 0},
                {"id": 98, "is_plugin": False, "is_suppressed": True, "pane_x": 0, "pane_y": 0},
                {"id": 1, "is_plugin": False, "is_suppressed": False, "is_focused": True, "pane_x": 0, "pane_y": 0},
                {"id": 2, "is_plugin": False, "is_suppressed": False, "is_focused": False, "pane_x": 50, "pane_y": 0},
                {"id": 3, "is_plugin": False, "is_suppressed": False, "is_focused": False, "pane_x": 100, "pane_y": 0},
                {
                    "id": 4,
                    "is_plugin": False,
                    "is_suppressed": False,
                    "is_focused": False,
                    "terminal_command": f"mog _pane --agent agy --cwd={non_git}",
                    "pane_x": 0,
                    "pane_y": 30,
                },
            ]

            with mock.patch("panemog.diffview.list_panes", return_value=panes):
                all_diffs = collect_pane_diffs("dev", self.cfg)
                dirty_diffs = collect_pane_diffs("dev", self.cfg, dirty_only=True)
                filtered_pane = collect_pane_diffs("dev", self.cfg, pane_filter="terminal_2")

        self.assertEqual([d["pane_id"] for d in all_diffs], ["1", "2", "3"])
        self.assertEqual([d["pane_id"] for d in dirty_diffs], ["1", "2"])
        self.assertEqual([d["pane_id"] for d in filtered_pane], ["2"])

        d1, d2, d3 = all_diffs
        # Pane 1: main repo
        self.assertEqual(Path(d1["repo_root"]), main_repo)
        self.assertEqual(d1["branch"], "master")
        self.assertFalse(d1["is_worktree"])
        self.assertTrue(d1["is_focused"])
        self.assertEqual(d1["dirty_files"], 2)
        self.assertEqual(d1["insertions"], 4)  # 2 in README.md + 2 in notes.txt
        self.assertEqual(d1["deletions"], 1)   # 1 in README.md
        files_1 = {f["path"]: f for f in d1["files"]}
        self.assertEqual(files_1["README.md"], {"path": "README.md", "ins": 2, "del": 1, "status": "M"})
        self.assertEqual(files_1["notes.txt"], {"path": "notes.txt", "ins": 2, "del": 0, "status": "??"})
        self.assertIn("+updated line 2", d1["patch"])
        self.assertIn("-line 2", d1["patch"])
        self.assertIn("+todo 1", d1["patch"])

        # Pane 2: linked worktree resolved from subdir
        self.assertEqual(Path(d2["repo_root"]), wt_auth.resolve())
        self.assertEqual(Path(d2["main_repo_root"]), main_repo)
        self.assertEqual(d2["branch"], "feat/auth")
        self.assertTrue(d2["is_worktree"])
        self.assertEqual(d2["dirty_files"], 2)
        self.assertEqual(d2["insertions"], 2)
        self.assertEqual(d2["deletions"], 1)
        files_2 = {f["path"]: f for f in d2["files"]}
        self.assertEqual(files_2["auth.py"], {"path": "auth.py", "ins": 2, "del": 0, "status": "A"})
        self.assertEqual(files_2["README.md"], {"path": "README.md", "ins": 0, "del": 1, "status": "M"})
        self.assertIn("def login():", d2["patch"])

        # Pane 3: clean worktree
        self.assertTrue(d3["is_worktree"])
        self.assertEqual(d3["branch"], "feat/clean")
        self.assertEqual(d3["dirty_files"], 0)
        self.assertEqual(d3["files"], [])
        self.assertEqual(d3["insertions"], 0)
        self.assertEqual(d3["deletions"], 0)
        self.assertEqual(d3["patch"], "")

    def test_collect_pane_diffs_bounds_patch_at_400_lines_and_handles_unborn_head(self) -> None:
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": str(tmp / "state")}, clear=False)
            )
            repo = _init_git_repo(tmp / "big")
            big_lines = "\n".join(f"line {i}" for i in range(520)) + "\n"
            (repo / "README.md").write_text(big_lines, encoding="utf-8")

            unborn = tmp / "unborn"
            unborn.mkdir()
            subprocess.run(
                ["git", "init", "-b", "master", str(unborn)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
            )
            (unborn / "staged.txt").write_text("hello unborn\n", encoding="utf-8")
            _git(unborn, "add", "staged.txt")

            save_pane_state("s", "1", {"pane_id": "1", "agent": "claude", "status": "idle", "cwd": str(repo)})
            save_pane_state("s", "2", {"pane_id": "2", "agent": "agy", "status": "fresh", "cwd": str(unborn)})

            with mock.patch("panemog.diffview.list_panes", return_value=[]):
                diffs = collect_pane_diffs("s", self.cfg)

        self.assertEqual(len(diffs), 2)
        d_big, d_unborn = diffs
        self.assertTrue(d_big["patch_truncated"])
        self.assertGreater(d_big["patch_total_lines"], MAX_PATCH_LINES)
        self.assertEqual(len(d_big["patch"].splitlines()), MAX_PATCH_LINES)

        self.assertEqual(d_unborn["branch"], "master")
        self.assertEqual(d_unborn["dirty_files"], 1)
        self.assertEqual(d_unborn["insertions"], 1)
        self.assertIn("+hello unborn", d_unborn["patch"])


class RenderDiffAndCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        self.sample_item = {
            "pane_id": "2",
            "term_id": "terminal_2",
            "agent": "claude",
            "status": "idle",
            "title": "oauth flow",
            "formatted_title": "🟠 ✓ oauth flow",
            "cwd": "/tmp/proj-wt/feat-auth",
            "cwd_name": "feat-auth",
            "is_focused": True,
            "repo_root": "/tmp/proj-wt/feat-auth",
            "main_repo_root": "/tmp/proj",
            "branch": "feat/auth",
            "ahead": 1,
            "behind": 0,
            "is_worktree": True,
            "dirty": True,
            "dirty_files": 2,
            "files": [
                {"path": "src/auth.py", "ins": 12, "del": 3, "status": "M"},
                {"path": "tests/test_auth.py", "ins": 8, "del": 0, "status": "A"},
            ],
            "insertions": 20,
            "deletions": 3,
            "patch": (
                "diff --git a/src/auth.py b/src/auth.py\n"
                "--- a/src/auth.py\n"
                "+++ b/src/auth.py\n"
                "@@ -1,4 +1,5 @@\n"
                " def check():\n"
                "-    return False\n"
                "+    return True\n"
                "+# added comment\n"
            ),
            "patch_truncated": False,
            "patch_total_lines": 8,
        }

    def test_render_diff_list_lines_ansi_and_plain(self) -> None:
        ansi_lines = render_diff_list_lines(
            "grid",
            [self.sample_item],
            selected=0,
            width=96,
            plain=False,
            status_msg="Ready to ship",
        )
        ansi_joined = "\n".join(ansi_lines)
        self.assertIn("\x1b[", ansi_joined)
        self.assertIn("\x1b[32m+20\x1b[0m", ansi_joined)
        self.assertIn("\x1b[31m-3\x1b[0m", ansi_joined)
        for line in ansi_lines:
            self.assertLessEqual(_display_width(_strip_ansi(line)), 96)

        plain_lines = render_diff_list_lines(
            "grid",
            [self.sample_item],
            selected=0,
            width=96,
            plain=True,
            status_msg="Ready to ship",
        )
        plain_joined = "\n".join(plain_lines)
        self.assertNotIn("\x1b", plain_joined)
        self.assertIn("panemog diff · grid · 1 pane (1 dirty, +20 -3)", plain_lines[0])
        self.assertIn("> 1. 🟠 ✓ oauth flow · [wt] feat/auth ↑1 · 2 files +20 -3 · pane 2 · focused", plain_joined)
        self.assertIn("     M   src/auth.py  +12 -3", plain_joined)
        self.assertIn("  Ready to ship", plain_lines[-2])

        # Empty dirty-only snapshot
        empty_plain = render_diff_list_lines("grid", [], plain=True, dirty_only=True, width=80)
        self.assertIn("All clear — no dirty git worktrees.", "\n".join(empty_plain))

        # List-first-arg overload, narrow width truncation, and max_files overflow
        many_files = dict(self.sample_item)
        many_files["files"] = [
            {"path": f"src/file_{i}.py", "ins": i + 1, "del": 0, "status": "M"}
            for i in range(7)
        ]
        narrow_lines = render_diff_list_lines([many_files], width=48, plain=True, max_files=3)
        self.assertIn("… and 4 more file(s)", "\n".join(narrow_lines))
        for line in narrow_lines:
            self.assertLessEqual(_display_width(line), 48)

        # Raw patch string overload & truncation notice
        trunc_item = dict(self.sample_item)
        trunc_item["patch_truncated"] = True
        trunc_item["patch_total_lines"] = 450
        trunc_patch = render_patch_lines(trunc_item, width=80, plain=True)
        self.assertIn("patch preview truncated", "\n".join(trunc_patch))
        raw_str_patch = render_patch_lines("diff --git a/x b/x\n+hello\n", plain=False)
        self.assertIn("\x1b[32m+hello\x1b[0m", "\n".join(raw_str_patch))

    def test_render_patch_lines_color_plain_and_scrolling(self) -> None:
        ansi_patch = render_patch_lines(self.sample_item, width=90, plain=False)
        ansi_joined = "\n".join(ansi_patch)
        self.assertIn("\x1b[36m@@ -1,4 +1,5 @@\x1b[0m", ansi_joined)
        self.assertIn("\x1b[31m-    return False\x1b[0m", ansi_joined)
        self.assertIn("\x1b[32m+    return True\x1b[0m", ansi_joined)

        plain_patch = render_patch_lines(self.sample_item, width=90, plain=True)
        self.assertNotIn("\x1b", "\n".join(plain_patch))
        self.assertIn("diff · pane 2 · 🟠 ✓ oauth flow · [wt] feat/auth (+20 -3)", plain_patch[0])

        scrolled = render_patch_lines(self.sample_item, scroll=4, height=6, width=90, plain=True)
        self.assertEqual(len(scrolled), 6)
        self.assertIn(" def check():", scrolled[1])
        self.assertIn("-    return False", scrolled[2])
        self.assertIn("[5-8/8]", scrolled[-1])

    def test_cmd_diff_json_plain_dirty_only_and_pane_flags(self) -> None:
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(
                mock.patch.dict(
                    os.environ,
                    {
                        "PANEMOG_STATE_DIR": str(tmp / "state"),
                        "PANEMOG_CONFIG": str(tmp / "missing.toml"),
                    },
                    clear=False,
                )
            )
            repo = _init_git_repo(tmp / "app")
            wt_dirty, _ = create_worktree(repo, "feat/ui")
            wt_clean, _ = create_worktree(repo, "feat/clean")
            (wt_dirty / "README.md").write_text("line 1\nchanged\nline 3\n", encoding="utf-8")

            save_pane_state("beta", "1", {"pane_id": "1", "agent": "claude", "status": "idle", "title": "dirty ui", "cwd": str(wt_dirty)})
            save_pane_state("beta", "2", {"pane_id": "2", "agent": "agy", "status": "idle", "title": "clean wt", "cwd": str(wt_clean)})

            panes = [
                {"id": 1, "is_plugin": False, "is_suppressed": False, "pane_x": 0, "pane_y": 0},
                {"id": 2, "is_plugin": False, "is_suppressed": False, "pane_x": 50, "pane_y": 0},
            ]
            parser = build_diff_parser()

            with mock.patch("panemog.diffview.list_panes", return_value=panes):
                json_buf = io.StringIO()
                with redirect_stdout(json_buf):
                    rc_json = cmd_diff(parser.parse_args(["-s", "beta", "--dirty-only", "--json"]))

                plain_buf = io.StringIO()
                with redirect_stdout(plain_buf):
                    rc_plain = cmd_diff(parser.parse_args(["-s", "beta", "--plain", "--pane", "1"]))

        self.assertEqual(rc_json, 0)
        payload = json.loads(json_buf.getvalue())
        self.assertEqual(payload["session"], "beta")
        self.assertTrue(payload["dirty_only"])
        self.assertEqual(payload["counts"]["panes"], 1)
        self.assertEqual(payload["counts"]["dirty"], 1)
        self.assertEqual(payload["panes"][0]["pane_id"], "1")
        self.assertEqual(payload["panes"][0]["branch"], "feat/ui")
        self.assertTrue(payload["panes"][0]["is_worktree"])
        self.assertIn("+changed", payload["panes"][0]["patch"])

        self.assertEqual(rc_plain, 0)
        plain_out = plain_buf.getvalue()
        self.assertNotIn("\x1b", plain_out)
        self.assertIn("feat/ui", plain_out)
        self.assertIn("+changed", plain_out)
        self.assertNotIn("feat/clean", plain_out)

    def test_cmd_diff_handles_missing_zellij(self) -> None:
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(
                mock.patch.dict(
                    os.environ,
                    {
                        "PANEMOG_STATE_DIR": str(tmp / "state"),
                        "PANEMOG_CONFIG": str(tmp / "missing.toml"),
                    },
                    clear=False,
                )
            )
            err = io.StringIO()
            with (
                mock.patch("panemog.diffview.list_panes", side_effect=RuntimeError("zellij binary not found")),
                redirect_stderr(err),
            ):
                rc = cmd_diff(argparse.Namespace(session="beta", plain=True))
        self.assertEqual(rc, 1)
        self.assertIn("zellij binary not found", err.getvalue())


class DiffInteractiveKeyHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(Path("/nonexistent/panemog-config.toml"))

    def test_keys_d_scroll_c_ship_and_q_quit(self) -> None:
        items = [
            {
                "pane_id": "1",
                "term_id": "terminal_1",
                "agent": "claude",
                "status": "idle",
                "title": "pane one",
                "formatted_title": "🟠 ✓ pane one",
                "cwd": "/tmp/r1",
                "cwd_name": "r1",
                "is_focused": False,
                "repo_root": "/tmp/r1",
                "main_repo_root": "/tmp/r1",
                "branch": "master",
                "ahead": 0,
                "behind": 0,
                "is_worktree": False,
                "dirty": True,
                "dirty_files": 1,
                "files": [{"path": "a.py", "ins": 1, "del": 0, "status": "M"}],
                "insertions": 1,
                "deletions": 0,
                "patch": "diff --git a/a.py b/a.py\n+one\n",
                "patch_truncated": False,
                "patch_total_lines": 2,
            },
            {
                "pane_id": "4",
                "term_id": "terminal_4",
                "agent": "agy",
                "status": "idle",
                "title": "auth work",
                "formatted_title": "🔵 ✓ auth work",
                "cwd": "/tmp/r-wt/feat-auth",
                "cwd_name": "feat-auth",
                "is_focused": False,
                "repo_root": "/tmp/r-wt/feat-auth",
                "main_repo_root": "/tmp/r",
                "branch": "feat/auth",
                "ahead": 0,
                "behind": 0,
                "is_worktree": True,
                "dirty": True,
                "dirty_files": 1,
                "files": [{"path": "auth.py", "ins": 2, "del": 1, "status": "M"}],
                "insertions": 2,
                "deletions": 1,
                "patch": "\n".join(
                    [
                        "diff --git a/auth.py b/auth.py",
                        "--- a/auth.py",
                        "+++ b/auth.py",
                        "@@ -1,3 +1,4 @@",
                        "-old_token",
                        "+new_token",
                        "+extra_check",
                        " context_line_1",
                        " context_line_2",
                        " context_line_3",
                    ]
                ),
                "patch_truncated": False,
                "patch_total_lines": 10,
            },
        ]

        # j (select #2) -> d (open diff viewer) -> j (scroll patch) ->
        # Esc (back to list) -> c (send ship prompt to terminal_4) -> q (quit)
        stdscr = _FakeStdscr(
            [ord("j"), ord("d"), ord("j"), 27, ord("c"), ord("q")],
            max_y=8,
            max_x=96,
        )
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.diffview.collect_pane_diffs", return_value=items),
            mock.patch("panemog.diffview.send_to_pane", return_value=True) as mock_send,
            mock.patch("panemog.diffview.curses.curs_set"),
            mock.patch("panemog.diffview.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            rc = run_diff("alpha", self.cfg)

        self.assertEqual(rc, 0)
        mock_send.assert_called_once_with("alpha", "terminal_4", SHIP_PROMPT)
        self.assertEqual(
            SHIP_PROMPT,
            "Review changes, run tests, commit cleanly, and push if appropriate.",
        )

        all_rendered = "\n".join(line for frame in stdscr.frames for line in frame)
        self.assertIn("diff · pane 4 · 🔵 ✓ auth work · [wt] feat/auth (+2 -1)", all_rendered)
        self.assertIn("+new_token", all_rendered)
        self.assertIn("Sent review/commit prompt to auth work", all_rendered)

    def test_key_f_focuses_pane_and_quits(self) -> None:
        items = [
            {
                "pane_id": "7",
                "term_id": "terminal_7",
                "agent": "codex",
                "status": "idle",
                "title": "fix tests",
                "formatted_title": "🟢 ✓ fix tests",
                "cwd": "/tmp/proj",
                "cwd_name": "proj",
                "is_focused": False,
                "repo_root": "/tmp/proj",
                "main_repo_root": "/tmp/proj",
                "branch": "master",
                "ahead": 0,
                "behind": 0,
                "is_worktree": False,
                "dirty": False,
                "dirty_files": 0,
                "files": [],
                "insertions": 0,
                "deletions": 0,
                "patch": "",
                "patch_truncated": False,
                "patch_total_lines": 0,
            }
        ]
        stdscr = _FakeStdscr([ord("f")])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.diffview.collect_pane_diffs", return_value=items),
            mock.patch("panemog.diffview.focus_pane_id", return_value=True) as mock_focus,
            mock.patch("panemog.diffview.curses.curs_set"),
            mock.patch("panemog.diffview.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            rc = run_diff("alpha", self.cfg)

        self.assertEqual(rc, 0)
        mock_focus.assert_called_once_with("alpha", "terminal_7")

    def test_key_w_cleans_merged_worktree_in_real_repo_and_protects_unmerged(self) -> None:
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": str(tmp / "state")}, clear=False)
            )
            repo = _init_git_repo(tmp / "repo")
            wt_merged, _ = create_worktree(repo, "feat/merged")
            wt_unmerged, _ = create_worktree(repo, "feat/unmerged")

            # Commit on feat/merged and merge it back into master.
            (wt_merged / "done.txt").write_text("shipped\n", encoding="utf-8")
            _git(wt_merged, "add", "done.txt")
            _git(wt_merged, "commit", "-m", "feat: merged work")
            _git(repo, "merge", "--no-ff", "feat/merged", "-m", "merge feat/merged")

            # Commit on feat/unmerged without merging into master.
            (wt_unmerged / "wip.txt").write_text("unmerged\n", encoding="utf-8")
            _git(wt_unmerged, "add", "wip.txt")
            _git(wt_unmerged, "commit", "-m", "wip: unmerged")

            save_pane_state("s", "1", {"pane_id": "1", "agent": "claude", "status": "idle", "title": "merged", "cwd": str(wt_merged)})
            save_pane_state("s", "2", {"pane_id": "2", "agent": "agy", "status": "idle", "title": "unmerged", "cwd": str(wt_unmerged)})

            panes = [
                {"id": 1, "is_plugin": False, "is_suppressed": False, "pane_x": 0, "pane_y": 0},
                {"id": 2, "is_plugin": False, "is_suppressed": False, "pane_x": 50, "pane_y": 0},
            ]

            # Press 'w' on pane 1 (merged -> removed), then 'w' on remaining pane 2 (unmerged -> kept), then 'q'.
            stdscr = _FakeStdscr([ord("w"), ord("w"), ord("q")])
            stack.enter_context(mock.patch("sys.stdin.isatty", return_value=True))
            stack.enter_context(mock.patch("sys.stdout.isatty", return_value=True))
            stack.enter_context(mock.patch("panemog.diffview.list_panes", return_value=panes))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=panes))
            stack.enter_context(mock.patch("panemog.diffview.curses.curs_set"))
            stack.enter_context(
                mock.patch("panemog.diffview.curses.wrapper", side_effect=lambda fn: fn(stdscr))
            )

            rc = run_diff("s", self.cfg)

            self.assertEqual(rc, 0)
            self.assertFalse(wt_merged.exists())
            self.assertTrue(wt_unmerged.exists())
            remaining_branches = {wt["branch"] for wt in list_git_worktrees(repo)}
            self.assertEqual(remaining_branches, {"master", "feat/unmerged"})

            rendered = "\n".join(line for frame in stdscr.frames for line in frame)
            self.assertIn("Cleaned 1 worktree(s): feat/merged", rendered)
            self.assertIn("has unmerged commits", rendered)

    def test_keys_enter_paging_refresh_failures_and_empty_actions(self) -> None:
        long_patch = "\n".join(
            ["diff --git a/f.py b/f.py", "@@ -1,20 +1,20 @@"]
            + [f"+line_{i}" for i in range(25)]
        )
        items = [
            {
                "pane_id": "1",
                "term_id": "terminal_1",
                "agent": "claude",
                "status": "idle",
                "title": "one",
                "formatted_title": "🟠 ✓ one",
                "cwd": "/tmp/r1",
                "cwd_name": "r1",
                "is_focused": False,
                "repo_root": "/tmp/r1",
                "main_repo_root": "/tmp/r1",
                "branch": "feat/one",
                "ahead": 0,
                "behind": 0,
                "is_worktree": True,
                "dirty": True,
                "dirty_files": 1,
                "files": [{"path": "f.py", "ins": 25, "del": 0, "status": "M"}],
                "insertions": 25,
                "deletions": 0,
                "patch": long_patch,
                "patch_truncated": False,
                "patch_total_lines": 27,
            }
        ]

        # Enter -> Space -> b -> G -> g -> q (back to list) ->
        # r (refresh) -> a (toggle dirty-only) -> f (fail focus) ->
        # c (fail send) -> w (dirty worktree blocked) -> Esc (quit)
        stdscr = _FakeStdscr(
            [
                curses.KEY_ENTER,
                ord(" "),
                ord("b"),
                ord("G"),
                ord("g"),
                ord("q"),
                ord("r"),
                ord("a"),
                ord("f"),
                ord("c"),
                ord("w"),
                27,
            ],
            max_y=10,
            max_x=90,
        )
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.diffview.collect_pane_diffs", return_value=items) as mock_collect,
            mock.patch("panemog.diffview.focus_pane_id", return_value=False),
            mock.patch("panemog.diffview.send_to_pane", return_value=False),
            mock.patch("panemog.diffview.curses.curs_set"),
            mock.patch("panemog.diffview.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            rc = run_diff("alpha", self.cfg)

        self.assertEqual(rc, 0)
        # Initial + 'r' + 'a' = 3 refreshes
        self.assertEqual(mock_collect.call_count, 3)
        rendered = "\n".join(line for frame in stdscr.frames for line in frame)
        self.assertIn("+line_24", rendered)
        self.assertIn("Refreshed diffs", rendered)
        self.assertIn("Showing dirty panes only", rendered)
        self.assertIn("Failed to focus one", rendered)
        self.assertIn("Failed to send ship prompt to one", rendered)
        self.assertIn("Worktree 'feat/one' has uncommitted changes", rendered)

        # Empty list actions don't crash and report No pane selected
        stdscr_empty = _FakeStdscr([ord("d"), ord("c"), ord("f"), ord("w"), ord("9"), ord("q")])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.diffview.collect_pane_diffs", return_value=[]),
            mock.patch("panemog.diffview.curses.curs_set"),
            mock.patch("panemog.diffview.curses.wrapper", side_effect=lambda fn: fn(stdscr_empty)),
        ):
            rc_empty = run_diff("alpha", self.cfg)
        self.assertEqual(rc_empty, 0)
        empty_rendered = "\n".join(line for frame in stdscr_empty.frames for line in frame)
        self.assertIn("No pane selected", empty_rendered)
        self.assertIn("No pane #9", empty_rendered)

    def test_collect_pane_diffs_skips_self_floating_popup(self) -> None:
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(
                mock.patch.dict(
                    os.environ,
                    {"PANEMOG_STATE_DIR": str(tmp / "state"), "ZELLIJ_PANE_ID": "terminal_9"},
                    clear=False,
                )
            )
            repo = _init_git_repo(tmp / "repo")
            save_pane_state("s", "1", {"pane_id": "1", "agent": "claude", "status": "idle", "cwd": str(repo)})
            panes = [
                {"id": 1, "is_plugin": False, "is_suppressed": False, "pane_x": 0, "pane_y": 0},
                {
                    "id": 9,
                    "is_plugin": False,
                    "is_suppressed": False,
                    "is_floating": True,
                    "terminal_command": f"mog diff --cwd {repo}",
                    "pane_x": 10,
                    "pane_y": 10,
                },
            ]
            with mock.patch("panemog.diffview.list_panes", return_value=panes):
                diffs = collect_pane_diffs("s", self.cfg)
        self.assertEqual([d["pane_id"] for d in diffs], ["1"])


if __name__ == "__main__":
    unittest.main()
