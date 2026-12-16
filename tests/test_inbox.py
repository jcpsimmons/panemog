import argparse
import curses
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.config import load_config
from panemog.dashboard import _display_width
from panemog.inbox import (
    _curses_loop,
    _dump_pane_screen,
    _toggle_fullscreen,
    cmd_inbox,
    collect_inbox_items,
    extract_preview_lines,
    render_inbox_lines,
    run_inbox,
)
from panemog.state import save_pane_state


class _FakeStdscr:
    def __init__(self, keys: list[int], max_y: int = 30, max_x: int = 100) -> None:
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


class InboxPreviewTests(unittest.TestCase):
    def test_extract_preview_lines_strips_ansi_and_borders(self) -> None:
        raw = (
            "\x1b]0;claude\x07"
            "\x1b[32mRan unit tests:\x1b[0m\n"
            "╭──────────────────────────────────╮\n"
            "│ \x1b[1mAllow Bash:\x1b[0m pytest tests/      │\n"
            "│   [y] Yes       [n] No           │\n"
            "╰──────────────────────────────────╯\n"
            "────────────────────────────────────\n"
            "   |   |   \n"
            "\n\n"
        )
        lines = extract_preview_lines(raw, max_lines=3, max_cols=88)
        self.assertEqual(
            lines,
            [
                "Ran unit tests:",
                "│ Allow Bash: pytest tests/ │",
                "│ [y] Yes [n] No │",
            ],
        )

    def test_extract_preview_lines_handles_cr_truncation_and_edges(self) -> None:
        raw = (
            "\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\\r\n"
            "step 1/3\rstep 2/3\rDone checking repo!\n"
            + ("A" * 100)
            + "\n"
            "====================================\n"
            "+----------------------------------+\n"
        )
        lines = extract_preview_lines(raw, max_lines=2, max_cols=20)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "Done checking repo!")
        self.assertEqual(lines[1], ("A" * 19) + "…")
        self.assertLessEqual(_display_width(lines[1]), 20)

        self.assertEqual(extract_preview_lines(""), [])
        self.assertEqual(extract_preview_lines("\n  \n────\n"), [])
        self.assertEqual(extract_preview_lines("hello", max_lines=0), [])
        self.assertEqual(extract_preview_lines("hello", max_cols=0), [])

    def test_zellij_helpers_dump_and_toggle_fullscreen(self) -> None:
        ok_proc = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="line 1\n", stderr=""
        )
        with (
            mock.patch("panemog.inbox._base_cmd", return_value=["zellij", "--session", "s1"]),
            mock.patch("panemog.inbox.subprocess.run", return_value=ok_proc) as mock_run,
        ):
            out = _dump_pane_screen("s1", "terminal_3")
        self.assertEqual(out, "line 1\n")
        mock_run.assert_called_once()
        self.assertEqual(
            mock_run.call_args.args[0],
            ["zellij", "--session", "s1", "action", "dump-screen", "-p", "terminal_3"],
        )

        fail_proc = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="boom"
        )
        with (
            mock.patch("panemog.inbox._base_cmd", return_value=["zellij"]),
            mock.patch("panemog.inbox.subprocess.run", return_value=fail_proc),
            mock.patch("panemog.inbox.log"),
        ):
            self.assertEqual(_dump_pane_screen(None, "terminal_3"), "")

        with mock.patch("panemog.inbox._base_cmd", side_effect=RuntimeError("no zellij")):
            with mock.patch("panemog.inbox.log"):
                self.assertEqual(_dump_pane_screen("s1", "terminal_3"), "")
                self.assertFalse(_toggle_fullscreen("s1", "terminal_3"))

        self.assertEqual(_dump_pane_screen("s1", ""), "")
        self.assertFalse(_toggle_fullscreen("s1", ""))

        with (
            mock.patch("panemog.inbox._base_cmd", return_value=["zellij", "--session", "s1"]),
            mock.patch("panemog.inbox._run_quiet", return_value=True) as mock_quiet,
        ):
            self.assertTrue(_toggle_fullscreen("s1", "terminal_5"))
        mock_quiet.assert_called_once_with(
            ["zellij", "--session", "s1", "action", "toggle-fullscreen", "-p", "terminal_5"]
        )


class InboxCollectAndRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(Path("/nonexistent/panemog-config.toml"))

    def test_collect_inbox_items_priority_ordering_and_fields(self) -> None:
        now = 1_700_000_600.0
        panes = [
            {"id": 99, "is_plugin": True, "is_suppressed": False},
            {"id": 98, "is_plugin": False, "is_suppressed": True},
            {"id": 1, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # working -> excluded
            {"id": 2, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # idle @ t=300
            {"id": 10, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # idle @ t=300 (numeric > 2)
            {"id": 3, "is_plugin": False, "is_suppressed": False, "is_focused": True},  # waiting newer @ t=500
            {"id": 4, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # flashing done @ t=400
            {"id": 5, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # waiting older @ t=100
            {
                "id": 6,
                "is_plugin": False,
                "is_suppressed": False,
                "is_focused": False,
                "terminal_command": "/usr/local/bin/mog _pane --agent codex --cwd /tmp/repo-6",
            },  # stale flash_mode without flash_token -> plain idle @ t=250
            {"id": 7, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # fresh -> excluded
            {"id": 8, "is_plugin": False, "is_suppressed": False, "is_focused": False},  # untracked -> excluded
        ]

        screens = {
            "terminal_5": "\x1b[33mAllow Bash: rm -rf build?\x1b[0m\n[y/n]\n\n",
            "terminal_3": "Approve edit to cli.py?\n1. Yes\n2. No\n───────\n",
            "terminal_4": "All 25 tests passed.\n",
            "terminal_6": "Waiting for next prompt\n",
            "terminal_2": "Idle in callbridge\n",
            "terminal_10": "Idle in panemog\n",
        }

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state("s", "1", {"pane_id": "1", "agent": "agy", "status": "working", "title": "busy", "updated": now - 10})
                save_pane_state("s", "2", {"pane_id": "2", "agent": "claude", "status": "idle", "title": "idle two", "cwd": "/Users/dev/callbridge", "updated": 300.0})
                save_pane_state("s", "10", {"pane_id": "terminal_10", "agent": "agy", "status": "idle", "title": "idle ten", "cwd": "/Users/dev/panemog", "updated": 300.0})
                save_pane_state("s", "3", {"pane_id": "3", "agent": "claude", "status": "waiting", "title": "newer wait", "cwd": "/Users/dev/proj-a", "updated": 500.0})
                save_pane_state(
                    "s",
                    "4",
                    {
                        "pane_id": "4",
                        "agent": "agy",
                        "status": "idle",
                        "title": "done flash",
                        "flash_mode": "done",
                        "flash_token": "tok-4",
                        "cwd": "/Users/dev/proj-b",
                        "updated": 400.0,
                    },
                )
                save_pane_state(
                    "s",
                    "5",
                    {
                        "pane_id": "5",
                        "agent": "claude",
                        "status": "waiting",
                        "title": "older wait",
                        "flash_mode": "waiting",
                        "flash_token": "tok-5",
                        "cwd": "/Users/dev/proj-c",
                        "updated": 100.0,
                    },
                )
                save_pane_state(
                    "s",
                    "6",
                    {
                        "pane_id": "6",
                        "status": "idle",
                        "title": "stale flash",
                        "flash_mode": "done",
                        "updated": 250.0,
                    },
                )
                save_pane_state("s", "7", {"pane_id": "7", "agent": "agy", "status": "fresh", "title": "new session", "updated": 600.0})

                with mock.patch("panemog.inbox.list_panes", return_value=panes):
                    items = collect_inbox_items(
                        "s",
                        self.cfg,
                        preview_lines=2,
                        include_idle=True,
                        dump_fn=lambda _sess, tid: screens.get(tid, ""),
                        now=now,
                    )
                    waiting_only = collect_inbox_items(
                        "s",
                        self.cfg,
                        include_idle=False,
                        dump_fn=lambda tid: screens.get(tid, ""),
                        now=now,
                    )

        # Priority order:
        # 0 waiting: 5 (updated 100) before 3 (updated 500)
        # 1 ready (flashing done): 4
        # 2 idle: 6 (updated 250) -> 2 (updated 300, id 2) -> 10 (updated 300, id 10)
        self.assertEqual([i["pane_id"] for i in items], ["5", "3", "4", "6", "2", "10"])
        self.assertEqual([i["priority"] for i in items], [0, 0, 1, 2, 2, 2])
        self.assertEqual([i["inbox_state"] for i in items], ["waiting", "waiting", "ready", "idle", "idle", "idle"])

        self.assertFalse(items[0]["is_focused"])
        self.assertTrue(items[1]["is_focused"])
        self.assertEqual(items[0]["cwd_name"], "proj-c")
        self.assertEqual(items[0]["preview"], ["Allow Bash: rm -rf build?", "[y/n]"])
        self.assertEqual(items[1]["preview"], ["1. Yes", "2. No"])
        self.assertEqual(items[2]["formatted_title"], "🔵 ✓ done flash")
        # Pane 6 inferred agent/cwd from terminal_command and got idle age
        self.assertEqual(items[3]["agent"], "codex")
        self.assertEqual(items[3]["cwd_name"], "repo-6")
        self.assertEqual(items[3]["formatted_title"], "🟢 ✓ stale flash")
        self.assertNotEqual(items[3]["age_str"], "-")

        # --waiting-only excludes plain idle (6, 2, 10) while keeping waiting + flashing ready
        self.assertEqual([i["pane_id"] for i in waiting_only], ["5", "3", "4"])

    def test_collect_inbox_items_handles_empty_and_dump_errors(self) -> None:
        panes = [{"id": 1, "is_plugin": False, "is_suppressed": False}]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                with mock.patch("panemog.inbox.list_panes", return_value=[]):
                    self.assertEqual(collect_inbox_items("empty", self.cfg), [])

                save_pane_state("s", "1", {"pane_id": "1", "agent": "claude", "status": "waiting", "title": "ask", "updated": 100.0})

                def _boom(_sess: str, _tid: str) -> str:
                    raise RuntimeError("dump failed")

                with (
                    mock.patch("panemog.inbox.list_panes", return_value=panes),
                    mock.patch("panemog.inbox.log"),
                ):
                    items = collect_inbox_items("s", self.cfg, dump_fn=_boom, now=150.0)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["preview"], [])
        self.assertEqual(items[0]["age_str"], "50s")

    def test_render_inbox_lines_cards_truncation_and_empty_state(self) -> None:
        items = [
            {
                "pane_id": "1",
                "term_id": "terminal_1",
                "agent": "claude",
                "status": "waiting",
                "inbox_state": "waiting",
                "priority": 0,
                "title": "approve bash",
                "formatted_title": "🟠 ! approve bash with a very long description that should truncate cleanly",
                "cwd_name": "callbridge",
                "age_str": "2m",
                "is_focused": False,
                "preview": [
                    "Allow Bash: pytest -q",
                    "❯ 1. Yes   2. No",
                ],
            },
            {
                "pane_id": "2",
                "term_id": "terminal_2",
                "agent": "agy",
                "status": "idle",
                "inbox_state": "ready",
                "priority": 1,
                "title": "refactor parser",
                "formatted_title": "🔵 ✓ refactor parser",
                "cwd_name": "panemog",
                "age_str": "14s",
                "is_focused": True,
                "preview": ["All 42 tests passed."],
            },
            {
                "pane_id": "3",
                "term_id": "terminal_3",
                "agent": "codex",
                "status": "idle",
                "inbox_state": "idle",
                "priority": 2,
                "title": "idle shell",
                "formatted_title": "🟢 ✓ idle shell",
                "cwd_name": "worktree",
                "age_str": "9m",
                "is_focused": False,
                "preview": [],
            },
        ]

        lines = render_inbox_lines(
            "grid",
            items,
            selected=1,
            width=96,
            status_msg="Sent 'y' to approve bash",
        )
        self.assertEqual(lines[0], "panemog inbox · grid · 1 waiting, 1 ready, 1 idle")
        joined = "\n".join(lines)
        self.assertIn("  1. 🔴 WAIT", joined)
        self.assertIn("> 2. 🟡 READY", joined)
        self.assertIn("  3. ✓ IDLE", joined)
        self.assertIn("     │ Allow Bash: pytest -q", joined)
        self.assertIn("     │ All 42 tests passed.", joined)
        self.assertIn("focused", joined)
        self.assertEqual(lines[-2], "  Sent 'y' to approve bash")
        self.assertEqual(
            lines[-1],
            "[Enter/1-9] focus  [z] focus+zoom  [y] send y  [n] send n  [c] /clear  [r] refresh  [q] quit",
        )
        for line in lines:
            self.assertLessEqual(_display_width(line), 96)

        # Narrow width preserves metadata and stays within width, out-of-bounds selection clamps.
        narrow = render_inbox_lines("grid", items, selected=99, width=56)
        narrow_joined = "\n".join(narrow)
        self.assertIn("> 3. ✓ IDLE", narrow_joined)
        self.assertIn("callbridge", narrow_joined)
        for line in narrow:
            self.assertLessEqual(_display_width(line), 56)

        # Empty state
        empty = render_inbox_lines("clean", [], width=96)
        self.assertEqual(empty[0], "panemog inbox · clean · 0 waiting, 0 ready, 0 idle")
        self.assertIn("All clear — no panes waiting or ready.", "\n".join(empty))
        self.assertEqual(
            empty[-1],
            "[Enter/1-9] focus  [z] focus+zoom  [y] send y  [n] send n  [c] /clear  [r] refresh  [q] quit",
        )


class InboxInteractiveAndCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        self.sample_items = [
            {
                "pane_id": "2",
                "term_id": "terminal_2",
                "agent": "claude",
                "status": "waiting",
                "inbox_state": "waiting",
                "priority": 0,
                "title": "approve bash",
                "formatted_title": "🟠 ! approve bash",
                "cwd": "/tmp/proj-a",
                "cwd_name": "proj-a",
                "is_focused": False,
                "updated": 100.0,
                "age_str": "1m",
                "preview": ["Allow Bash: ls?", "[y/n]"],
            },
            {
                "pane_id": "5",
                "term_id": "terminal_5",
                "agent": "agy",
                "status": "idle",
                "inbox_state": "ready",
                "priority": 1,
                "title": "ship tests",
                "formatted_title": "🔵 ✓ ship tests",
                "cwd": "/tmp/proj-b",
                "cwd_name": "proj-b",
                "is_focused": False,
                "updated": 200.0,
                "age_str": "15s",
                "preview": ["Tests green."],
            },
        ]

    def test_run_inbox_once_and_non_tty(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch("panemog.inbox.collect_inbox_items", return_value=self.sample_items),
            mock.patch("panemog.inbox.curses.wrapper") as mock_curses,
            redirect_stdout(buf),
        ):
            rc = run_inbox("alpha", self.cfg, once=True)

        self.assertEqual(rc, 0)
        mock_curses.assert_not_called()
        out = buf.getvalue()
        self.assertIn("panemog inbox · alpha · 1 waiting, 1 ready, 0 idle", out)
        self.assertIn("Allow Bash: ls?", out)

        buf2 = io.StringIO()
        with (
            mock.patch("panemog.inbox.collect_inbox_items", return_value=[]),
            mock.patch("panemog.inbox.curses.wrapper") as mock_curses2,
            redirect_stdout(buf2),
        ):
            rc2 = run_inbox("alpha", self.cfg, once=False)
        self.assertEqual(rc2, 0)
        mock_curses2.assert_not_called()
        self.assertIn("All clear — no panes waiting or ready.", buf2.getvalue())

    def test_curses_inline_actions_y_n_c_r_and_quit(self) -> None:
        # j -> select item 2; y -> send 'y'+CR to terminal_5;
        # k -> select item 1; n -> send 'n'+CR to terminal_2;
        # c -> send '/clear'+CR to terminal_2; r -> refresh; q -> quit
        stdscr = _FakeStdscr(
            [ord("j"), ord("y"), ord("k"), ord("n"), ord("c"), ord("r"), -1, ord("q")]
        )
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch(
                "panemog.inbox.collect_inbox_items", return_value=self.sample_items
            ) as mock_collect,
            mock.patch("panemog.inbox.write_chars", return_value=True) as mock_wc,
            mock.patch("panemog.inbox.write_bytes", return_value=True) as mock_wb,
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch(
                "panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr)
            ),
        ):
            rc = run_inbox("alpha", self.cfg, interval=0.75)

        self.assertEqual(rc, 0)
        self.assertEqual(stdscr.timeout_ms, 750)
        self.assertTrue(stdscr.keypad_enabled)
        # Initial + y + n + c + r + timeout(-1) = 6 collections
        self.assertEqual(mock_collect.call_count, 6)
        self.assertEqual(
            mock_wc.call_args_list,
            [
                mock.call("alpha", "terminal_5", "y"),
                mock.call("alpha", "terminal_2", "n"),
                mock.call("alpha", "terminal_2", "/clear"),
            ],
        )
        self.assertEqual(
            mock_wb.call_args_list,
            [
                mock.call("alpha", "terminal_5", 13),
                mock.call("alpha", "terminal_2", 13),
                mock.call("alpha", "terminal_2", 13),
            ],
        )
        rendered = "\n".join(line for frame in stdscr.frames for line in frame)
        self.assertIn("Sent 'y' to ship tests", rendered)
        self.assertIn("Sent 'n' to approve bash", rendered)
        self.assertIn("Sent '/clear' to approve bash", rendered)
        self.assertIn("Refreshed inbox", rendered)

    def test_refresh_follows_selected_pane_across_reordering(self) -> None:
        screen = _FakeStdscr([ord("j"), -1, ord("y"), ord("r"), 13])
        rows = self.sample_items
        with (
            mock.patch("panemog.inbox.collect_inbox_items",
                       side_effect=[rows, rows[::-1], rows, rows[::-1]]),
            mock.patch("panemog.inbox.write_chars", return_value=True) as write,
            mock.patch("panemog.inbox.write_bytes", return_value=True),
            mock.patch("panemog.inbox.focus_pane_id") as focus,
            mock.patch("panemog.inbox.curses.curs_set"),
        ):
            _curses_loop(screen, "alpha", self.cfg, include_idle=True,
                         interval=1, dump_fn=None)
        write.assert_called_once_with("alpha", "terminal_5", "y")
        focus.assert_called_once_with("alpha", "terminal_5")

    def test_missing_selection_stays_cleared_until_navigation(self) -> None:
        screen = _FakeStdscr([-1, -1, *map(ord, "yncz"), 13, *map(ord, "jnq")])
        rows = self.sample_items
        with (
            mock.patch("panemog.inbox.collect_inbox_items",
                       side_effect=[rows, [], rows[1:], rows[1:]]),
            mock.patch("panemog.inbox.write_chars", return_value=True) as write,
            mock.patch("panemog.inbox.write_bytes", return_value=True),
            mock.patch("panemog.inbox.focus_pane_id") as focus,
            mock.patch("panemog.inbox.curses.curs_set"),
        ):
            _curses_loop(screen, "alpha", self.cfg, include_idle=True,
                         interval=1, dump_fn=None)
        self.assertNotIn("> 1.", "\n".join(screen.frames[2]))
        focus.assert_not_called()
        write.assert_called_once_with("alpha", "terminal_5", "n")

    def test_curses_enter_zoom_number_and_esc_keys(self) -> None:
        # Enter on 2nd item (via KEY_DOWN)
        stdscr_enter = _FakeStdscr([curses.KEY_DOWN, curses.KEY_ENTER])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.inbox.collect_inbox_items", return_value=self.sample_items),
            mock.patch("panemog.inbox.focus_pane_id", return_value=True) as mock_focus,
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch("panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr_enter)),
        ):
            rc = run_inbox("alpha", self.cfg)
        self.assertEqual(rc, 0)
        mock_focus.assert_called_once_with("alpha", "terminal_5")

        # 'z' focuses and toggles fullscreen
        stdscr_zoom = _FakeStdscr([ord("j"), ord("z")])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.inbox.collect_inbox_items", return_value=self.sample_items),
            mock.patch("panemog.inbox.focus_pane_id", return_value=True) as mock_focus_z,
            mock.patch("panemog.inbox._toggle_fullscreen", return_value=True) as mock_zoom,
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch("panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr_zoom)),
        ):
            rc_z = run_inbox("alpha", self.cfg)
        self.assertEqual(rc_z, 0)
        mock_focus_z.assert_called_once_with("alpha", "terminal_5")
        mock_zoom.assert_called_once_with("alpha", "terminal_5")

        # Out-of-range '9' shows status, then '1' jumps to item 1
        stdscr_num = _FakeStdscr([ord("9"), ord("1")])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.inbox.collect_inbox_items", return_value=self.sample_items),
            mock.patch("panemog.inbox.focus_pane_id", return_value=True) as mock_focus_num,
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch("panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr_num)),
        ):
            rc_num = run_inbox("alpha", self.cfg)
        self.assertEqual(rc_num, 0)
        mock_focus_num.assert_called_once_with("alpha", "terminal_2")
        self.assertIn("No item #9", "\n".join(line for f in stdscr_num.frames for line in f))

        # Esc exits 0 without focusing, even on small terminal height with scrolling
        stdscr_esc = _FakeStdscr([curses.KEY_RESIZE, curses.KEY_DOWN, curses.KEY_UP, 27], max_y=7, max_x=80)
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.inbox.collect_inbox_items", return_value=self.sample_items),
            mock.patch("panemog.inbox.focus_pane_id") as mock_focus_esc,
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch("panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr_esc)),
        ):
            rc_esc = run_inbox("alpha", self.cfg)
        self.assertEqual(rc_esc, 0)
        mock_focus_esc.assert_not_called()
        for frame in stdscr_esc.frames:
            self.assertLessEqual(len(frame), 7)

    def test_curses_empty_inbox_and_send_failure_messages(self) -> None:
        stdscr_empty = _FakeStdscr([ord("\n"), ord("z"), ord("y"), ord("n"), ord("c"), ord("q")])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.inbox.collect_inbox_items", return_value=[]),
            mock.patch("panemog.inbox.focus_pane_id") as mock_focus,
            mock.patch("panemog.inbox.write_chars") as mock_wc,
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch("panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr_empty)),
        ):
            rc_empty = run_inbox("alpha", self.cfg)
        self.assertEqual(rc_empty, 0)
        mock_focus.assert_not_called()
        mock_wc.assert_not_called()
        rendered_empty = "\n".join(line for f in stdscr_empty.frames for line in f)
        self.assertIn("No pane selected", rendered_empty)

        stdscr_fail = _FakeStdscr([ord("y"), ord("n"), ord("q")])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.inbox.collect_inbox_items", return_value=self.sample_items),
            mock.patch("panemog.inbox.write_chars", side_effect=[False, RuntimeError("disconnected")]),
            mock.patch("panemog.inbox.write_bytes"),
            mock.patch("panemog.inbox.curses.curs_set"),
            mock.patch("panemog.inbox.curses.wrapper", side_effect=lambda fn: fn(stdscr_fail)),
        ):
            rc_fail = run_inbox("alpha", self.cfg)
        self.assertEqual(rc_fail, 0)
        rendered_fail = "\n".join(line for f in stdscr_fail.frames for line in f)
        self.assertIn("Failed to send 'y' to approve bash", rendered_fail)
        self.assertIn("Error sending 'n' to approve bash: disconnected", rendered_fail)

    def test_cli_inbox_once_json_and_waiting_only(self) -> None:
        panes = [
            {"id": 1, "is_plugin": False, "is_suppressed": False, "is_focused": False},
            {"id": 2, "is_plugin": False, "is_suppressed": False, "is_focused": False},
            {"id": 3, "is_plugin": False, "is_suppressed": False, "is_focused": False},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state("beta", "1", {"pane_id": "1", "agent": "claude", "status": "waiting", "title": "need approval", "cwd": "/tmp/app", "updated": 100.0})
                save_pane_state("beta", "2", {"pane_id": "2", "agent": "agy", "status": "idle", "title": "ready task", "flash_mode": "done", "flash_token": "tok-2", "cwd": "/tmp/lib", "updated": 200.0})
                save_pane_state("beta", "3", {"pane_id": "3", "agent": "codex", "status": "idle", "title": "plain idle", "cwd": "/tmp/docs", "updated": 300.0})

                buf_json = io.StringIO()
                with (
                    mock.patch("panemog.inbox.list_panes", return_value=panes),
                    mock.patch("panemog.inbox._dump_pane_screen", return_value="Allow edit?\n[y/n]\n"),
                    redirect_stdout(buf_json),
                ):
                    rc_json = main(["inbox", "-s", "beta", "--json", "--config", "/nonexistent/c.toml"])

                buf_wait_json = io.StringIO()
                with (
                    mock.patch("panemog.inbox.list_panes", return_value=panes),
                    mock.patch("panemog.inbox._dump_pane_screen", return_value="Allow edit?\n"),
                    redirect_stdout(buf_wait_json),
                ):
                    rc_wjson = main(["-s", "beta", "inbox", "--waiting-only", "--json", "--config", "/nonexistent/c.toml"])

                buf_once = io.StringIO()
                with (
                    mock.patch("panemog.inbox.list_panes", return_value=panes),
                    mock.patch("panemog.inbox._dump_pane_screen", return_value="Allow edit?\n"),
                    redirect_stdout(buf_once),
                ):
                    rc_once = main(["inbox", "-s", "beta", "--once", "--interval", "2.0", "--config", "/nonexistent/c.toml"])

        self.assertEqual(rc_json, 0)
        self.assertEqual(rc_wjson, 0)
        self.assertEqual(rc_once, 0)

        data = json.loads(buf_json.getvalue())
        self.assertEqual(data["session"], "beta")
        self.assertEqual(data["counts"], {"waiting": 1, "ready": 1, "idle": 1})
        self.assertEqual([i["pane_id"] for i in data["items"]], ["1", "2", "3"])
        self.assertEqual(data["items"][0]["preview"], ["Allow edit?", "[y/n]"])

        data_wait = json.loads(buf_wait_json.getvalue())
        self.assertEqual(data_wait["counts"], {"waiting": 1, "ready": 1, "idle": 0})
        self.assertEqual([i["pane_id"] for i in data_wait["items"]], ["1", "2"])

        self.assertIn("panemog inbox · beta · 1 waiting, 1 ready, 1 idle", buf_once.getvalue())
        self.assertIn("need approval", buf_once.getvalue())

    def test_cmd_inbox_handles_missing_zellij(self) -> None:
        ns = argparse.Namespace(
            session="beta",
            waiting_only=False,
            once=True,
            json=False,
            interval=1.5,
            config="/nonexistent/c.toml",
        )
        err = io.StringIO()
        with (
            mock.patch("panemog.inbox.list_panes", side_effect=RuntimeError("zellij binary not found")),
            redirect_stderr(err),
        ):
            rc = cmd_inbox(ns)
        self.assertEqual(rc, 1)
        self.assertIn("zellij binary not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
