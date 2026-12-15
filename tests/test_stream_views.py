"""Stream privacy (`mog redact`) for the views panemog draws itself: top, status, inbox,
focus, next, diff, close, peek, digest and the web cockpit tail."""

import argparse
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.config import load_config
from panemog.redact import STREAM_HIDDEN, set_redacted
from panemog.state import save_pane_state

SESSION = "panemog"
TITLE = "acme-merger-tax"
FOLDER = "clientco-repo"
BRANCH = "feat/secret-deal"
PROMPT = "draft the zorblax filing"
SCREEN = "quarterly numbers for Globex"
FILE_NAME = "globex_plan.py"
SECRETS = (TITLE, FOLDER, BRANCH, "secret-deal", PROMPT, "zorblax", SCREEN, "Globex", FILE_NAME)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )


class StreamViewBase(unittest.TestCase):
    """Seeds one tracked pane (id 3, slot 2) full of secrets in a temp state dir."""

    redact: str | None = "1"

    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        state = self.tmp / "state"
        self.stack.enter_context(
            mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": str(state)}, clear=False)
        )
        for key in ("PANEMOG_REDACT", "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID"):
            os.environ.pop(key, None)
        if self.redact is not None:
            os.environ["PANEMOG_REDACT"] = self.redact
        self.repo = self.tmp / FOLDER
        self.repo.mkdir()
        self.cfg_path = self.tmp / "config.toml"
        self.cfg_path.write_text('[redact]\nterms = ["Globex"]\n', encoding="utf-8")
        self.cfg = load_config(self.cfg_path)
        save_pane_state(
            SESSION,
            "3",
            {
                "pane_id": "3",
                "session": SESSION,
                "agent": "claude",
                "status": "waiting",
                "title": TITLE,
                "cwd": str(self.repo),
                "slot": 2,
                "last_prompt": PROMPT,
                "updated": 1.0,
            },
        )
        self.panes = [
            {
                "id": 3,
                "title": f"🔴 ! {TITLE}",
                "is_focused": False,
                "is_plugin": False,
                "is_floating": False,
                "pane_x": 0,
                "pane_y": 0,
                "terminal_command": f"mog _pane --agent claude --cwd {self.repo}",
            },
            {
                "id": 5,
                "title": "zsh",
                "is_focused": True,
                "is_plugin": False,
                "is_floating": False,
                "pane_x": 50,
                "pane_y": 0,
            },
        ]
        git_info = {"branch": BRANCH, "dirty": False, "ahead": 0, "behind": 0}
        for target in ("panemog.dashboard.get_git_info", "panemog.cli.get_git_info"):
            self.stack.enter_context(mock.patch(target, return_value=git_info))

    @property
    def redacted(self) -> bool:
        return self.redact == "1"

    def check(self, text: str, *, secrets: tuple[str, ...] = SECRETS) -> None:
        """Redacted: no secret appears. Not redacted: the title does appear."""
        if self.redacted:
            for secret in secrets:
                self.assertNotIn(secret, text)
        else:
            self.assertIn(TITLE, text)

    def run_cli(self, fn, ns: argparse.Namespace, *, tty: bool = False) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdin.isatty", return_value=tty),
            mock.patch("sys.stdout.isatty", return_value=tty),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            rc = fn(ns)
        return rc, out.getvalue() + err.getvalue()


class _FakeStdscr:
    def __init__(self, keys: list[int], on_getch=None) -> None:
        self._keys = iter(keys)
        self._on_getch = on_getch
        self.frames: list[str] = []
        self._cur: dict[int, str] = {}

    def keypad(self, _flag: bool) -> None:
        pass

    def timeout(self, _ms: int) -> None:
        pass

    def getmaxyx(self) -> tuple[int, int]:
        return 30, 140

    def erase(self) -> None:
        self._cur = {}

    def addstr(self, y: int, _x: int, text: str, _attr: int = 0) -> None:
        self._cur[y] = text

    def refresh(self) -> None:
        self.frames.append("\n".join(self._cur[k] for k in sorted(self._cur)))

    def getch(self) -> int:
        if self._on_getch is not None:
            self._on_getch(len(self.frames))
        return next(self._keys, ord("q"))


class DashboardAndStatusStreamTests(StreamViewBase):
    def _top(self) -> str:
        from panemog.dashboard import run_dashboard

        out = io.StringIO()
        with (
            mock.patch("panemog.dashboard.list_panes", return_value=self.panes),
            mock.patch("sys.stdin.isatty", return_value=False),
            mock.patch("sys.stdout.isatty", return_value=False),
            redirect_stdout(out),
        ):
            run_dashboard(SESSION, self.cfg, once=True)
        return out.getvalue()

    def test_top_snapshot(self) -> None:
        text = self._top()
        self.check(text)
        if self.redacted:
            self.assertIn("slot 2 · claude", text)
            self.assertIn("[REDACT]", text)
            self.assertIn("WAIT", text)
        else:
            self.assertIn("clientco-re", text)
            self.assertIn(BRANCH, text)
            self.assertIn("draft the zorblax", text)

    def test_status_plain_and_json(self) -> None:
        from panemog.cli import _cmd_status

        ns = argparse.Namespace(config=str(self.cfg_path), session=SESSION, json=False, watch=False)
        with mock.patch("panemog.cli.list_panes", return_value=self.panes):
            _, text = self.run_cli(_cmd_status, ns)
            ns.json = True
            _, js = self.run_cli(_cmd_status, ns)
        self.check(text)
        self.check(js)
        payload = json.loads(js)
        if self.redacted:
            self.assertIn("slot 2 · claude", text)
            self.assertTrue(payload["redacted"])
            self.assertEqual(payload["panes"][0]["status"], "waiting")
        else:
            self.assertNotIn("redacted", payload)
            self.assertIn(BRANCH, text)


class DashboardStreamOnlyTests(StreamViewBase):
    redact = None

    def test_turning_redaction_on_takes_effect_on_next_refresh(self) -> None:
        from panemog.dashboard import run_dashboard

        def on_getch(n_frames: int) -> None:
            if n_frames == 1:
                set_redacted(True, SESSION)

        stdscr = _FakeStdscr([-1, ord("q")], on_getch=on_getch)
        with (
            mock.patch("panemog.dashboard.list_panes", return_value=self.panes),
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.dashboard.curses.curs_set"),
            mock.patch("panemog.dashboard.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            run_dashboard(SESSION, self.cfg)
        self.assertGreaterEqual(len(stdscr.frames), 2)
        self.assertIn(TITLE, stdscr.frames[0])
        self.assertNotIn(TITLE, stdscr.frames[-1])
        self.assertNotIn(PROMPT, stdscr.frames[-1])
        self.assertIn("slot 2 · claude", stdscr.frames[-1])

    def test_failed_redaction_read_counts_as_off(self) -> None:
        from panemog.dashboard import collect_dashboard_rows

        with (
            mock.patch("panemog.dashboard.list_panes", return_value=self.panes),
            mock.patch("panemog.redact.is_redacted", side_effect=OSError("boom")),
        ):
            rows = collect_dashboard_rows(SESSION, self.cfg)
        self.assertEqual(rows[0]["title"], TITLE)


class InboxStreamTests(StreamViewBase):
    def test_snapshot_json_and_quick_reply(self) -> None:
        from panemog.inbox import _send_pane_input, cmd_inbox, collect_inbox_items, render_inbox_lines

        with mock.patch("panemog.inbox.list_panes", return_value=self.panes):
            items = collect_inbox_items(SESSION, self.cfg, dump_fn=lambda *_a, **_k: SCREEN)
            text = "\n".join(render_inbox_lines(SESSION, items, width=140))
            with mock.patch("panemog.inbox._dump_pane_screen", return_value=SCREEN):
                _, js = self.run_cli(
                    cmd_inbox,
                    argparse.Namespace(config=str(self.cfg_path), session=SESSION, json=True),
                )
        self.check(text)
        self.check(js)
        if self.redacted:
            self.assertIn("slot 2 · claude", text)
            self.assertIn(STREAM_HIDDEN, text)
            self.assertTrue(json.loads(js)["redacted"])
        else:
            self.assertIn(SCREEN, text)
            self.assertIn(FOLDER, text)
            self.assertNotIn("redacted", json.loads(js))

        sent: list[tuple] = []
        with (
            mock.patch("panemog.inbox.write_chars", side_effect=lambda *a: sent.append(a) or True),
            mock.patch("panemog.inbox.write_bytes", return_value=True),
        ):
            ok, msg = _send_pane_input(SESSION, items[0], "y")
        self.assertTrue(ok)
        self.assertEqual(sent, [(SESSION, "terminal_3", "y")])
        self.check(msg, secrets=(TITLE,)) if self.redacted else self.assertIn(TITLE, msg)


class FocusAndNextStreamTests(StreamViewBase):
    def _focus_ns(self, query: str, **kw) -> argparse.Namespace:
        return argparse.Namespace(
            config=str(self.cfg_path), session=SESSION, query=query, list=False, json=False, **kw
        )

    def test_focus_by_real_title_targets_pane_without_echoing_it(self) -> None:
        from panemog.focus import cmd_focus, cmd_zoom

        with (
            mock.patch("panemog.focus.list_panes", return_value=self.panes),
            mock.patch("panemog.focus.focus_pane_id", return_value=True) as focus,
            mock.patch("panemog.focus.toggle_fullscreen", return_value=True) as zoom,
        ):
            rc, text = self.run_cli(cmd_focus, self._focus_ns("acme merger"))
            rc2, ztext = self.run_cli(cmd_zoom, self._focus_ns(FOLDER))
        self.assertEqual((rc, rc2), (0, 0))
        focus.assert_any_call(SESSION, "terminal_3")
        zoom.assert_called_once_with(SESSION, "terminal_3")
        self.check(text)
        self.check(ztext)
        if self.redacted:
            self.assertIn("slot 2 · claude", text)

    def test_focus_by_slot_label_and_masked_no_match_and_json(self) -> None:
        from panemog.focus import cmd_focus, fuzzy_match_panes, render_focus_lines

        with (
            mock.patch("panemog.focus.list_panes", return_value=self.panes),
            mock.patch("panemog.focus.focus_pane_id", return_value=True),
        ):
            _, miss = self.run_cli(cmd_focus, self._focus_ns(f"{TITLE} nope"))
            ns = self._focus_ns(TITLE)
            ns.json = True
            _, js = self.run_cli(cmd_focus, ns)
            ns = self._focus_ns("")
            ns.list = True
            _, listing = self.run_cli(cmd_focus, ns)
        self.check(miss)
        self.check(js)
        self.check(listing)
        from panemog.state import list_pane_states

        matches = fuzzy_match_panes(self.panes, list_pane_states(SESSION), TITLE, redacted=self.redacted)
        picker = "\n".join(render_focus_lines(matches, query=TITLE, redacted=self.redacted))
        self.check(picker)
        if self.redacted:
            self.assertTrue(json.loads(js)["redacted"])
            by_slot = fuzzy_match_panes(self.panes, list_pane_states(SESSION), "slot 2", redacted=True)
            self.assertEqual(by_slot[0]["pane_id"], "3")

    def test_next_list_and_jump(self) -> None:
        from panemog.navigator import cmd_next

        ns = argparse.Namespace(
            config=str(self.cfg_path), session=SESSION, status=None, all=False, list=True, json=False
        )
        with (
            mock.patch("panemog.navigator.check_zellij"),
            mock.patch("panemog.navigator.list_panes", return_value=self.panes),
            mock.patch("panemog.navigator.focus_pane_id", return_value=True) as focus,
        ):
            _, listing = self.run_cli(cmd_next, ns)
            ns.list = False
            rc, jumped = self.run_cli(cmd_next, ns)
            ns.json = True
            _, js = self.run_cli(cmd_next, ns)
        self.assertEqual(rc, 0)
        focus.assert_any_call(SESSION, "terminal_3")
        for text in (listing, jumped, js):
            self.check(text)
        if self.redacted:
            self.assertIn("slot 2 · claude", jumped)


class CloseStreamTests(StreamViewBase):
    def test_close_by_real_title_dry_run_json_and_close(self) -> None:
        from panemog.closer import cmd_close

        def ns(**kw) -> argparse.Namespace:
            base = dict(
                config=str(self.cfg_path), session=SESSION, target="acme-merger", fresh=False,
                current=False, force=True, yes=True, no_balance=True, dry_run=False, json=False,
                include_untracked=False,
            )
            base.update(kw)
            return argparse.Namespace(**base)

        with (
            mock.patch("panemog.closer.list_panes", return_value=self.panes),
            mock.patch("panemog.closer.current_tab_info", return_value=None),
            mock.patch("panemog.closer.close_pane", return_value=True) as close,
        ):
            _, dry = self.run_cli(cmd_close, ns(dry_run=True))
            _, js = self.run_cli(cmd_close, ns(dry_run=True, json=True))
            rc, done = self.run_cli(cmd_close, ns())
        self.assertEqual(rc, 0)
        close.assert_called_once_with(SESSION, "terminal_3")
        for text in (dry, js):
            self.check(text)
        self.assertNotIn(TITLE, done)

    def test_picker_rows_and_confirm_prompt(self) -> None:
        from panemog.closer import run_close_picker

        keys = iter(["1", "y"])
        out = io.StringIO()
        with (
            mock.patch("panemog.closer.list_panes", return_value=self.panes),
            mock.patch("panemog.closer.current_tab_info", return_value=None),
            mock.patch("panemog.closer.close_pane", return_value=True) as close,
        ):
            rc = run_close_picker(SESSION, self.cfg, read_key_fn=lambda: next(keys), out=out)
        self.assertEqual(rc, 0)
        close.assert_called_once_with(SESSION, "terminal_3")
        self.check(out.getvalue())
        if self.redacted:
            self.assertIn("slot 2 · claude", out.getvalue())


class DiffStreamTests(StreamViewBase):
    def setUp(self) -> None:
        super().setUp()
        subprocess.run(
            ["git", "init", "-b", "master", str(self.repo)],
            stdin=subprocess.DEVNULL, capture_output=True, check=True,
        )
        _git(self.repo, "config", "user.email", "t@example.invalid")
        _git(self.repo, "config", "user.name", "T")
        (self.repo / "README.md").write_text("hi\n", encoding="utf-8")
        _git(self.repo, "add", "README.md")
        _git(self.repo, "commit", "-m", "init")
        _git(self.repo, "checkout", "-b", BRANCH)
        (self.repo / FILE_NAME).write_text(f"{SCREEN}\n", encoding="utf-8")

    def test_plain_snapshot_with_patch_and_json(self) -> None:
        from panemog.diffview import cmd_diff

        def ns(**kw) -> argparse.Namespace:
            base = dict(
                config=str(self.cfg_path), session=SESSION, dirty_only=False, plain=True,
                json=False, once=True, pane="3", interval=2.0,
            )
            base.update(kw)
            return argparse.Namespace(**base)

        with mock.patch("panemog.diffview.list_panes", return_value=self.panes):
            _, text = self.run_cli(cmd_diff, ns())
            _, js = self.run_cli(cmd_diff, ns(json=True, pane=TITLE))
        self.check(text)
        self.check(js)
        payload = json.loads(js)
        self.assertEqual(payload["counts"]["files"], 1)
        if self.redacted:
            self.assertIn("mog redact off", text)
            self.assertIn("1 file +1 -0", text)
            self.assertIn("slot 2 · claude", text)
            self.assertTrue(payload["redacted"])
            self.assertEqual(payload["panes"][0]["files"], [])
        else:
            self.assertIn(FILE_NAME, text)
            self.assertIn(BRANCH, text)
            self.assertNotIn("redacted", payload)

    def test_tui_hides_patch_and_ship_still_targets_real_pane(self) -> None:
        from panemog.diffview import SHIP_PROMPT, run_diff

        stdscr = _FakeStdscr([ord("d"), 27, ord("c"), ord("q")])
        with (
            mock.patch("panemog.diffview.list_panes", return_value=self.panes),
            mock.patch("panemog.diffview.send_to_pane", return_value=True) as send,
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.diffview.curses.curs_set"),
            mock.patch("panemog.diffview.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            run_diff(SESSION, self.cfg)
        send.assert_called_once_with(SESSION, "terminal_3", SHIP_PROMPT)
        self.check("\n".join(stdscr.frames))


class PeekDigestCockpitStreamTests(StreamViewBase):
    screen = f"{SCREEN}\nlast line\n"

    def test_peek_masks_title_terms_and_target_echo(self) -> None:
        from panemog.peek import cmd_peek

        def ns(target: str, **kw) -> argparse.Namespace:
            base = dict(
                config=str(self.cfg_path), session=SESSION, target=target, lines=15,
                full=False, ansi=False, json=False, wait=False,
            )
            base.update(kw)
            return argparse.Namespace(**base)

        with (
            mock.patch("panemog.peek.list_panes", return_value=self.panes),
            mock.patch("panemog.peek.dump_screen", return_value=self.screen) as dump,
        ):
            _, text = self.run_cli(cmd_peek, ns("3"))
            _, js = self.run_cli(cmd_peek, ns("3", json=True))
            _, miss = self.run_cli(cmd_peek, ns(f"{TITLE}-nope"))
        dump.assert_any_call(SESSION, "terminal_3", full=False, ansi=False)
        # Peek output keeps the documented redact_text filter: configured terms are masked.
        self.check(text, secrets=(TITLE, "Globex"))
        self.check(js, secrets=(TITLE, "Globex"))
        self.check(miss, secrets=(TITLE,)) if self.redacted else self.assertIn(TITLE, miss)
        if self.redacted:
            self.assertIn("slot 2 · claude", text)

    def test_digest_masks_title_and_terms(self) -> None:
        from panemog.peek import cmd_digest

        ns = argparse.Namespace(
            config=str(self.cfg_path), session=SESSION, lines=4, all=True,
            summarize=False, json=False,
        )
        with (
            mock.patch("panemog.peek.list_panes", return_value=self.panes),
            mock.patch("panemog.peek.dump_screen", return_value=self.screen),
        ):
            _, text = self.run_cli(cmd_digest, ns)
        self.check(text, secrets=(TITLE, "Globex"))

    def test_cockpit_tail_masks_configured_terms(self) -> None:
        from panemog.web_cockpit import build_cockpit_snapshot

        with (
            mock.patch("panemog.web_cockpit.list_panes", return_value=self.panes),
            mock.patch("panemog.web_cockpit.peek_pane", return_value=self.screen.splitlines()),
        ):
            snap = build_cockpit_snapshot(SESSION, self.cfg)
        self.check(json.dumps(snap), secrets=(TITLE, FOLDER, PROMPT, "Globex"))


class NotRedactedDashboardAndStatusTests(DashboardAndStatusStreamTests):
    redact = "0"


class NotRedactedInboxTests(InboxStreamTests):
    redact = "0"


class NotRedactedFocusAndNextTests(FocusAndNextStreamTests):
    redact = "0"


class NotRedactedCloseTests(CloseStreamTests):
    redact = "0"


class NotRedactedDiffTests(DiffStreamTests):
    redact = "0"


class NotRedactedPeekDigestCockpitTests(PeekDigestCockpitStreamTests):
    redact = "0"


if __name__ == "__main__":
    unittest.main()
