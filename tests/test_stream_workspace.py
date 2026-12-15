"""Stream privacy for workspace commands: race, wt, add/clone/swap, preset, template, save/restore, context, history."""

import argparse
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.state import save_pane_state

SECRET_TITLE = "acme-merger-tax"
SECRET_DIR = "/work/clients/globex-vault"
SECRET_BRANCH = "feat/secret-deal"
SECRET_PROMPT = "draft the initech layoff memo"
SECRETS = (SECRET_TITLE, "globex-vault", "secret-deal", "initech")


class StreamBase(unittest.TestCase):
    def _env(self, stack: ExitStack, *, redact: bool) -> Path:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(
            mock.patch.dict(
                os.environ,
                {
                    "PANEMOG_STATE_DIR": str(tmp / "state"),
                    "PANEMOG_REDACT": "1" if redact else "0",
                    "PANEMOG_TEMPLATES_DIR": str(tmp / "templates"),
                    "ZELLIJ_SESSION_NAME": "work",
                },
            )
        )
        return tmp

    def _run(self, fn, *args, **kwargs) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(*args, **kwargs)
        return rc, out.getvalue() + err.getvalue()

    def assertHidden(self, text: str) -> None:
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def assertShown(self, text: str, *secrets: str) -> None:
        for secret in secrets:
            self.assertIn(secret, text)


class ContextTests(StreamBase):
    def _go(self, redact: bool, as_json: bool) -> str:
        from panemog.context_meter import cmd_context

        with ExitStack() as stack:
            self._env(stack, redact=redact)
            save_pane_state(
                "work",
                "4",
                {"pane_id": "4", "agent": "claude", "status": "idle", "title": SECRET_TITLE,
                 "cwd": SECRET_DIR, "slot": 2},
            )
            stack.enter_context(mock.patch("panemog.context_meter.list_panes", return_value=[]))
            ns = argparse.Namespace(session="work", pane=None, agent=None, json=as_json, config=None)
            _, text = self._run(cmd_context, ns)
        return text

    def test_redacted(self) -> None:
        for as_json in (False, True):
            text = self._go(True, as_json)
            self.assertHidden(text)
            self.assertIn("slot 2", text)
        self.assertTrue(json.loads(self._go(True, True))["redacted"])

    def test_not_redacted(self) -> None:
        self.assertShown(self._go(False, False), SECRET_TITLE[:20])
        payload = json.loads(self._go(False, True))
        self.assertNotIn("redacted", payload)
        self.assertEqual(payload["panes"][0]["cwd"], SECRET_DIR)


class HistoryTests(StreamBase):
    def _go(self, redact: bool, as_json: bool) -> str:
        from panemog.history import cmd_history, record_event

        with ExitStack() as stack:
            self._env(stack, redact=redact)
            record_event("work", "4", "claude", "turn_done", title=SECRET_TITLE, cwd=SECRET_DIR, duration=5)
            ns = argparse.Namespace(
                config=None, session=None, pane=None, agent=None, today=False,
                since=None, summary=True, json=as_json, limit=40,
            )
            _, text = self._run(cmd_history, ns)
        return text

    def test_redacted(self) -> None:
        for as_json in (False, True):
            self.assertHidden(self._go(True, as_json))
        text = self._go(True, False)
        self.assertIn("slot 4 · claude", text)
        self.assertIn("Repos:   1 (hidden in stream mode)", text)

    def test_not_redacted(self) -> None:
        text = self._go(False, False)
        self.assertShown(text, "globex-vault", SECRET_TITLE)
        self.assertNotIn("redacted", json.loads(self._go(False, True)))


class RaceTests(StreamBase):
    STATUS = {
        "race_id": "r1", "session": "work", "base_ref": "HEAD", "repo_root": SECRET_DIR,
        "prompt": SECRET_PROMPT, "test_cmd": "pytest", "winner": None,
        "contestants": [
            {"index": 1, "agent": "codex", "pane_id": "terminal_3", "pane_status": "idle",
             "files_changed": 2, "insertions": 5, "deletions": 1, "judge_ok": None,
             "judge_rc": None, "judge_ms": None, "branch": SECRET_BRANCH,
             "worktree": SECRET_DIR + "-wt"},
        ],
    }

    def _go(self, redact: bool, as_json: bool) -> str:
        from panemog import race

        with ExitStack() as stack:
            self._env(stack, redact=redact)
            stack.enter_context(mock.patch.object(race, "race_status", return_value=dict(self.STATUS)))
            ns = argparse.Namespace(race_action="status", json=as_json, config=None, session="work")
            _, text = self._run(race.cmd_race, ns)
        return text

    def test_redacted(self) -> None:
        for as_json in (False, True):
            self.assertHidden(self._go(True, as_json))
        text = self._go(True, False)
        self.assertIn("Prompt: hidden in stream mode", text)
        self.assertIn("2f +5/-1", text)
        self.assertTrue(json.loads(self._go(True, True))["redacted"])

    def test_not_redacted(self) -> None:
        self.assertShown(self._go(False, False), "initech", "secret-deal")
        self.assertNotIn("redacted", json.loads(self._go(False, True)))

    def test_judge_output_tail_hidden(self) -> None:
        from panemog.race import _stream_mask_race

        masked = _stream_mask_race(
            {"ranked": [{"stdout_tail": "FAIL globex-vault", "stderr_tail": "", "branch": SECRET_BRANCH}]}
        )
        self.assertEqual(masked["ranked"][0]["stdout_tail"], "hidden in stream mode")
        self.assertEqual(masked["ranked"][0]["branch"], "")


class WorktreeTests(StreamBase):
    WTS = [
        {"path": Path(SECRET_DIR), "head": "abc1234def", "branch": "master", "bare": False, "is_main": True},
        {"path": Path(SECRET_DIR + "-wt"), "head": "fff0000aaa", "branch": SECRET_BRANCH,
         "bare": False, "is_main": False},
    ]

    def _list(self, redact: bool, as_json: bool) -> str:
        from panemog import worktrees

        with ExitStack() as stack:
            self._env(stack, redact=redact)
            stack.enter_context(mock.patch.object(worktrees, "find_repo_root", return_value=Path(SECRET_DIR)))
            stack.enter_context(
                mock.patch.object(worktrees, "_resolve_main_repo_root", return_value=Path(SECRET_DIR))
            )
            stack.enter_context(mock.patch.object(worktrees, "list_git_worktrees", return_value=self.WTS))
            ns = argparse.Namespace(action="list", json=as_json, config=None, session="work", cwd=SECRET_DIR)
            _, text = self._run(worktrees.cmd_wt, ns, panemog_bin="mog")
        return text

    def test_list_redacted(self) -> None:
        for as_json in (False, True):
            self.assertHidden(self._list(True, as_json))
        text = self._list(True, False)
        self.assertIn("2 worktrees", text)
        self.assertIn("fff0000", text)

    def test_list_not_redacted(self) -> None:
        self.assertShown(self._list(False, False), "globex-vault", "secret-deal")
        self.assertNotIn("redacted", json.loads(self._list(False, True)))

    def test_clean_removes_real_paths_but_prints_none(self) -> None:
        from panemog import worktrees

        cand = [{"path": Path(SECRET_DIR + "-wt"), "branch": SECRET_BRANCH, "head": "fff0000aaa"}]
        for redact in (True, False):
            with ExitStack() as stack:
                self._env(stack, redact=redact)
                stack.enter_context(mock.patch.object(worktrees, "collect_live_cwds", return_value=set()))
                clean = stack.enter_context(
                    mock.patch.object(worktrees, "clean_worktrees", return_value=cand)
                )
                rc, text = self._run(
                    worktrees._cmd_wt_clean, Path(SECRET_DIR), "work", dry_run=False, yes=True, use_json=False
                )
            self.assertEqual(rc, 0)
            self.assertEqual(clean.call_args_list[-1].args[0], Path(SECRET_DIR))
            if redact:
                self.assertHidden(text)
                self.assertIn("Removed worktree fff0000", text)
            else:
                self.assertShown(text, "globex-vault", "secret-deal")


class AddCloneTests(StreamBase):
    def test_add_dry_run(self) -> None:
        from panemog import adder

        for redact in (True, False):
            with ExitStack() as stack:
                self._env(stack, redact=redact)
                stack.enter_context(mock.patch.object(adder, "_count_active_tiled_panes", return_value=2))
                stack.enter_context(mock.patch("panemog.zellij.find_zellij", return_value="/usr/bin/zellij"))
                ns = argparse.Namespace(
                    config=None, agent="codex", session="work", cwd=SECRET_DIR, direction=None,
                    floating=False, no_balance=False, dry_run=True, worktree=None,
                )
                rc, text = self._run(adder.cmd_add, ns, panemog_bin="mog", balance_fn=lambda _a: 0)
            self.assertEqual(rc, 0)
            if redact:
                self.assertHidden(text)
                self.assertIn("slot 3", text)
            else:
                self.assertIn("globex-vault", text)

    def test_clone_confirmation_and_target(self) -> None:
        from panemog import clone_swap

        source = {"pane_id": "4", "term_id": "terminal_4", "agent": "claude", "cwd": SECRET_DIR,
                  "pane": {"id": 4}, "status": "idle", "state": {}, "slot": 2}
        for redact in (True, False):
            with ExitStack() as stack:
                self._env(stack, redact=redact)
                stack.enter_context(
                    mock.patch.object(clone_swap, "_resolve_source_or_report", return_value=(source, 0))
                )
                stack.enter_context(mock.patch.object(clone_swap, "_next_slot_for_pane", return_value=3))
                np = stack.enter_context(
                    mock.patch.object(clone_swap, "new_pane", return_value=(True, "terminal_9"))
                )
                ns = argparse.Namespace(config=None, session="work", pane="4", agent="codex",
                                        floating=True, no_balance=True, dry_run=False)
                rc, text = self._run(clone_swap.cmd_clone, ns, panemog_bin="mog")
            self.assertEqual(rc, 0)
            self.assertEqual(np.call_args.kwargs["cwd"], SECRET_DIR)
            if redact:
                self.assertHidden(text)
                self.assertIn("Cloned pane 4 -> codex pane terminal_9", text)
            else:
                self.assertIn("globex-vault", text)


class PresetTests(StreamBase):
    def _go(self, redact: bool, action: str, as_json: bool) -> str:
        from panemog.presets import cmd_preset

        with ExitStack() as stack:
            tmp = self._env(stack, redact=redact)
            cfg = tmp / "config.toml"
            cfg.write_text(
                '[presets.duo]\nrows = [["claude", "codex"]]\n'
                f'slot_cwds = ["{SECRET_DIR}", "{SECRET_DIR}-2"]\n',
                encoding="utf-8",
            )
            ns = argparse.Namespace(preset_action=action, name="duo", config=str(cfg), json=as_json, session=None)
            _, text = self._run(cmd_preset, ns, launch_fn=lambda _n: 0)
        return text

    def test_redacted(self) -> None:
        for action in ("list", "show"):
            for as_json in (False, True):
                self.assertHidden(self._go(True, action, as_json))
        self.assertIn("claude", self._go(True, "show", False))

    def test_not_redacted(self) -> None:
        self.assertIn("globex-vault", self._go(False, "show", False))
        self.assertIn("globex-vault", self._go(False, "list", True))


class TemplateTests(StreamBase):
    SPEC = {
        "name": "duo",
        "session": "work",
        "rows": [[{"agent": "claude", "cwd": SECRET_DIR, "branch": SECRET_BRANCH,
                   "worktree": True, "title": SECRET_TITLE}]],
    }

    def _go(self, redact: bool, action: str, as_json: bool) -> str:
        from panemog.templates import cmd_template, save_template

        with ExitStack() as stack:
            self._env(stack, redact=redact)
            save_template("duo", dict(self.SPEC))
            ns = argparse.Namespace(template_action=action, name="duo", config=None,
                                    json=as_json, dry_run=False, session=None)
            _, text = self._run(cmd_template, ns)
        return text

    def test_redacted(self) -> None:
        for action in ("list", "show"):
            for as_json in (False, True):
                self.assertHidden(self._go(True, action, as_json))
        self.assertIn("slot 1 · claude", self._go(True, "show", False))

    def test_not_redacted(self) -> None:
        text = self._go(False, "show", False)
        self.assertShown(text, "globex-vault", "secret-deal", SECRET_TITLE)
        self.assertIn("globex-vault", self._go(False, "list", False))


class SnapshotTests(StreamBase):
    SNAP = {
        "version": 1, "id": "snap-1", "session": "work", "created_at": "2026-12-15T00:00:00Z",
        "pane_count": 1, "row_count": 1,
        "panes": [{"pane_id": "4", "agent": "claude", "cwd": SECRET_DIR, "title": SECRET_TITLE,
                   "status": "idle", "session_id": ""}],
    }

    def _list(self, redact: bool) -> str:
        from panemog import snapshots

        with ExitStack() as stack:
            self._env(stack, redact=redact)
            snap = json.loads(json.dumps(self.SNAP))
            snap["rows"] = [snap["panes"]]
            stack.enter_context(mock.patch.object(snapshots, "list_snapshots", return_value=[snap]))
            ns = argparse.Namespace(config=None, session="work", json=True, list=True)
            _, text = self._run(snapshots.cmd_save, ns)
        return text

    def test_list_json(self) -> None:
        text = self._list(True)
        self.assertHidden(text)
        payload = json.loads(text)
        self.assertTrue(payload["redacted"])
        self.assertEqual(payload["snapshots"][0]["panes"][0]["title"], "slot 1 · claude")
        self.assertIn("globex-vault", self._list(False))

    def test_restore_dry_run_hides_layout(self) -> None:
        from panemog import snapshots

        for redact in (True, False):
            with ExitStack() as stack:
                self._env(stack, redact=redact)
                stack.enter_context(mock.patch.object(snapshots, "load_snapshot", return_value=self.SNAP))
                kdl = stack.enter_context(
                    mock.patch.object(snapshots, "build_restore_kdl", return_value=f'pane cwd="{SECRET_DIR}"\n')
                )
                ns = argparse.Namespace(config=None, session="work", json=False, list=False, dry_run=True)
                rc, text = self._run(snapshots.cmd_restore, ns, script_bin="mog")
            self.assertEqual(rc, 0)
            self.assertIs(kdl.call_args.args[0], self.SNAP)
            if redact:
                self.assertHidden(text)
                self.assertIn("mog redact off", text)
            else:
                self.assertIn("globex-vault", text)


if __name__ == "__main__":
    unittest.main()
