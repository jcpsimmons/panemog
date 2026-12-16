import argparse
import curses
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.config import load_config
from panemog.dashboard import (
    _FOOTER_HINTS,
    _display_width,
    _format_age,
    cmd_top,
    collect_dashboard_rows,
    default_actions,
    render_dashboard_lines,
    run_dashboard,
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


class DashboardUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(Path("/nonexistent/panemog-config.toml"))

    def test_shared_checkout_marks_live_agents_and_masks_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".git/HEAD").write_text("ref: refs/heads/master")
            (root / "sub").mkdir()
            states = [
                {"pane_id": str(pid), "agent": "codex", "cwd": str(path)}
                for pid, path in [(7, root), (9, root / "sub"), (11, root)]
            ]
            with (
                mock.patch("panemog.dashboard.list_panes", return_value=[
                    {"id": 7}, {"id": 9}, {"id": 11, "is_suppressed": True},
                ]),
                mock.patch("panemog.dashboard.list_pane_states", return_value=states),
            ):
                rows = collect_dashboard_rows("demo", self.cfg, redacted=True)
            self.assertEqual(rows[0]["shared_with"], ["9"])
            self.assertEqual(rows[1]["shared_with"], ["7"])
            self.assertNotIn(tmp, str(rows))
            lines = render_dashboard_lines("demo", rows, width=60, redacted=True)
            self.assertIn("1!", lines[2])
            self.assertIn("Shared checkout with #2", lines[-1])

    def test_worktree_requires_confirmation_on_same_idle_pane(self) -> None:
        from panemog.dashboard import _curses_loop

        original = {"pane_id": "3", "agent": "agy", "status": "idle", "shared_with": ["6"]}
        for keys, change, expected in [
            ("wyq", {}, 1), ("wnq", {}, 0), ("wyq", {"status": "working"}, 0),
            ("wyq", {"pane_id": "4"}, 0), ("wyq", {"shared_with": []}, 0),
        ]:
            screen = _FakeStdscr(list(map(ord, keys)))
            isolate = mock.Mock(return_value="ok")
            with (
                self.subTest(keys=keys, change=change),
                mock.patch("panemog.dashboard.curses.curs_set"),
                mock.patch("panemog.dashboard.stream_redacted", return_value=False),
                mock.patch("panemog.dashboard.collect_dashboard_rows",
                           side_effect=[[original], [original | change], [original]]),
            ):
                _curses_loop(screen, "demo", self.cfg, interval=1, keep_open=False,
                             actions={"isolate": isolate})
                self.assertEqual(isolate.call_count, expected)

    def test_format_age(self) -> None:
        self.assertEqual(_format_age(None), "-")
        self.assertEqual(_format_age(-5), "-")
        self.assertEqual(_format_age(float("nan")), "-")
        self.assertEqual(_format_age(float("inf")), "-")
        self.assertEqual(_format_age("bad"), "-")
        self.assertEqual(_format_age(0), "0s")
        self.assertEqual(_format_age(0.8), "0s")
        self.assertEqual(_format_age(59), "59s")
        self.assertEqual(_format_age(60), "1m")
        self.assertEqual(_format_age(3599), "59m")
        self.assertEqual(_format_age(3600), "1h")
        self.assertEqual(_format_age(86399), "23h")
        self.assertEqual(_format_age(86400), "1d")
        self.assertEqual(_format_age(259200), "3d")

    def test_collect_dashboard_rows_merges_and_sorts_in_reading_order(self) -> None:
        now = 1_700_000_120.0
        panes = [
            {"id": 99, "is_plugin": True, "is_suppressed": False, "pane_x": 0, "pane_y": 0},
            {"id": 98, "is_plugin": False, "is_suppressed": True, "pane_x": 0, "pane_y": 0},
            {
                "id": 2,
                "is_plugin": False,
                "is_suppressed": False,
                "is_focused": False,
                "title": "pane two",
                "pane_x": 100,
                "pane_y": 40,
            },
            {
                "id": 0,
                "is_plugin": False,
                "is_suppressed": False,
                "is_focused": True,
                "title": "pane zero",
                "pane_x": 0,
                "pane_y": 0,
            },
            {
                "id": 1,
                "is_plugin": False,
                "is_suppressed": False,
                "is_focused": False,
                "title": "zsh",
                "terminal_command": "/usr/local/bin/mog _pane --agent codex --slot 2 --cwd /tmp/other",
                "pane_x": 100,
                "pane_y": 0,
            },
            {
                "id": 3,
                "is_plugin": False,
                "is_suppressed": False,
                "is_focused": False,
                "title": "pane three",
                "pane_x": 0,
                "pane_y": 40,
            },
        ]

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state(
                    "grid",
                    "0",
                    {
                        "pane_id": "0",
                        "agent": "agy",
                        "status": "working",
                        "title": "fix oauth",
                        "cwd": "/Users/dev/repos/callbridge",
                        "history": ["first prompt", "update oauth\nrefresh token"],
                        "updated": now - 15,
                    },
                )
                save_pane_state(
                    "grid",
                    "terminal_2",
                    {
                        "pane_id": "terminal_2",
                        "agent": "claude",
                        "status": "waiting",
                        "title": "approve bash",
                        "cwd": "/Users/dev/repos/panemog",
                        "last_prompt": "run unit tests",
                        "updated": now - 180,
                    },
                )
                save_pane_state(
                    "grid",
                    "3",
                    {
                        "pane_id": "3",
                        "agent": "claude",
                        "status": "fresh",
                        "title": "new session",
                        "cwd": "/",
                        "updated": now + 5,  # minor clock skew -> 0s
                    },
                )
                with mock.patch("panemog.dashboard.list_panes", return_value=panes):
                    rows = collect_dashboard_rows("grid", self.cfg, now=now)

        # Reading order: (y=0,x=0)->0, (y=0,x=100)->1, (y=40,x=0)->3, (y=40,x=100)->2
        self.assertEqual([r["pane_id"] for r in rows], ["0", "1", "3", "2"])
        self.assertEqual([r["term_id"] for r in rows], ["terminal_0", "terminal_1", "terminal_3", "terminal_2"])

        r0, r1, r3, r2 = rows
        self.assertEqual(r0["agent"], "agy")
        self.assertEqual(r0["status"], "working")
        self.assertTrue(r0["is_focused"])
        self.assertEqual(r0["age_str"], "15s")
        self.assertEqual(r0["last_prompt"], "update oauth refresh token")
        self.assertEqual(r0["formatted_title"], "🔵 ● fix oauth")

        # Pane 1 had no saved state -> inferred agent/cwd from terminal_command
        self.assertEqual(r1["agent"], "codex")
        self.assertEqual(r1["status"], "-")
        self.assertEqual(r1["cwd"], "/tmp/other")
        self.assertEqual(r1["age_str"], "-")
        self.assertEqual(r1["formatted_title"], "zsh")

        self.assertEqual(r3["status"], "fresh")
        self.assertEqual(r3["age_str"], "0s")
        self.assertEqual(r3["formatted_title"], "○ new session")

        self.assertEqual(r2["agent"], "claude")
        self.assertEqual(r2["status"], "waiting")
        self.assertEqual(r2["age_str"], "3m")
        self.assertEqual(r2["last_prompt"], "run unit tests")
        self.assertEqual(r2["formatted_title"], "🟠 ! approve bash")

    def test_collect_dashboard_rows_falls_back_to_saved_states_sorted_by_pane_id(self) -> None:
        now = 1_700_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                for pid in ("10", "2", "1"):
                    save_pane_state(
                        "offline",
                        pid,
                        {
                            "pane_id": pid,
                            "agent": "agy",
                            "status": "idle",
                            "title": f"task {pid}",
                            "updated": now - 3600,
                        },
                    )
                with mock.patch("panemog.dashboard.list_panes", return_value=[]):
                    rows = collect_dashboard_rows("offline", self.cfg, now=now)

        self.assertEqual([r["pane_id"] for r in rows], ["1", "2", "10"])
        self.assertEqual([r["age_str"] for r in rows], ["1h", "1h", "1h"])

    def test_collect_dashboard_rows_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                with mock.patch("panemog.dashboard.list_panes", return_value=[]):
                    rows = collect_dashboard_rows("empty", self.cfg, now=1000.0)
        self.assertEqual(rows, [])

    def test_render_dashboard_lines_counts_selection_badges_and_truncation(self) -> None:
        rows = [
            {
                "pane_id": "0",
                "term_id": "terminal_0",
                "agent": "claude",
                "status": "waiting",
                "title": "approve bash",
                "cwd": "/Users/dev/work/callbridge/",
                "last_prompt": "Please run the very long migration command across all databases right now",
                "is_focused": False,
                "age_str": "12s",
            },
            {
                "pane_id": "1",
                "term_id": "terminal_1",
                "agent": "agy",
                "status": "working",
                "title": "add dashboard tests",
                "cwd": "/Users/dev/work/panemog",
                "last_prompt": "implement curses top",
                "is_focused": True,
                "age_str": "4m",
            },
            {
                "pane_id": "2",
                "term_id": "terminal_2",
                "agent": "agy",
                "status": "idle",
                "title": "done task",
                "cwd": "/",
                "last_prompt": "",
                "is_focused": False,
                "age_str": "2h",
            },
            {
                "pane_id": "3",
                "term_id": "terminal_3",
                "agent": "claude",
                "status": "fresh",
                "title": "new session",
                "cwd": "",
                "last_prompt": "",
                "is_focused": False,
                "age_str": "-",
            },
        ]

        lines = render_dashboard_lines(
            "mygrid",
            rows,
            selected=1,
            width=100,
            status_msg="Balanced 4 panes -> 2 + 2",
        )
        self.assertEqual(
            lines[0],
            "panemog · mygrid · 4 panes (1 waiting, 1 working, 1 idle, 1 fresh)",
        )
        # Rows are at indices 2..5
        self.assertTrue(lines[2].startswith("  1 "))
        self.assertIn("🔴 WAIT", lines[2])
        self.assertIn("callbridge", lines[2])
        self.assertIn("…", lines[2])

        self.assertTrue(lines[3].startswith("> 2 *"))
        self.assertIn("🔵 ●", lines[3])
        self.assertIn("panemog", lines[3])
        self.assertIn("implement curses top", lines[3])

        self.assertTrue(lines[4].startswith("  3 "))
        self.assertIn("🔵 ✓", lines[4])

        self.assertTrue(lines[5].startswith("  4 "))
        self.assertIn("○", lines[5])

        self.assertIn("Balanced 4 panes -> 2 + 2", lines[-2])
        self.assertEqual(lines[-1], _FOOTER_HINTS)
        for line in lines:
            self.assertLessEqual(_display_width(line), 100)

        # Out-of-bounds selection clamps cleanly, and narrow width never overflows.
        narrow = render_dashboard_lines("mygrid", rows, selected=99, width=48)
        self.assertTrue(narrow[5].startswith("> 4 "))
        for line in narrow:
            self.assertLessEqual(_display_width(line), 48)

    def test_render_dashboard_lines_empty_state(self) -> None:
        lines = render_dashboard_lines("idle-sess", [], width=80)
        self.assertEqual(
            lines[0],
            "panemog · idle-sess · 0 panes (0 waiting, 0 working, 0 idle, 0 fresh)",
        )
        self.assertIn("No panes found.", "\n".join(lines))
        self.assertEqual(lines[-1], _FOOTER_HINTS)

    def test_run_dashboard_once_and_non_tty(self) -> None:
        panes = [
            {"id": 0, "is_plugin": False, "is_suppressed": False, "is_focused": True, "pane_x": 0, "pane_y": 0}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state(
                    "panemog",
                    "0",
                    {
                        "pane_id": "0",
                        "agent": "agy",
                        "status": "working",
                        "title": "build top",
                        "cwd": "/tmp/proj",
                        "updated": 1_700_000_000.0,
                    },
                )
                buf = io.StringIO()
                with (
                    mock.patch("panemog.dashboard.list_panes", return_value=panes),
                    mock.patch("panemog.dashboard.curses.wrapper") as mock_curses,
                    redirect_stdout(buf),
                ):
                    rc = run_dashboard("panemog", self.cfg, once=True)

        self.assertEqual(rc, 0)
        mock_curses.assert_not_called()
        out = buf.getvalue()
        self.assertIn("panemog · panemog · 1 panes (0 waiting, 1 working, 0 idle, 0 fresh)", out)
        self.assertIn("build top", out)

        # Also falls back to snapshot when stdin/stdout are not TTYs even if once=False.
        buf2 = io.StringIO()
        with (
            mock.patch("panemog.dashboard.list_panes", return_value=[]),
            mock.patch("panemog.dashboard.list_pane_states", return_value=[]),
            mock.patch("panemog.dashboard.curses.wrapper") as mock_curses2,
            redirect_stdout(buf2),
        ):
            rc2 = run_dashboard("empty", self.cfg, once=False)
        self.assertEqual(rc2, 0)
        mock_curses2.assert_not_called()
        self.assertIn("No panes found.", buf2.getvalue())

    def test_run_dashboard_interactive_curses_navigation_actions_and_focus(self) -> None:
        rows_data = [
            {
                "pane_id": "10",
                "term_id": "terminal_10",
                "agent": "agy",
                "status": "working",
                "title": "first pane",
                "cwd": "/tmp/a",
                "last_prompt": "",
                "is_focused": False,
                "updated": 100.0,
                "age_str": "5s",
                "formatted_title": "🔵 ● first pane",
            },
            {
                "pane_id": "20",
                "term_id": "terminal_20",
                "agent": "claude",
                "status": "waiting",
                "title": "second pane",
                "cwd": "/tmp/b",
                "last_prompt": "",
                "is_focused": False,
                "updated": 100.0,
                "age_str": "10s",
                "formatted_title": "🟠 ! second pane",
            },
        ]

        # Test: move down (j), balance (b), refresh (r), Enter -> focuses pane 20 and exits
        stdscr = _FakeStdscr([ord("j"), ord("b"), ord("r"), ord("\n")])
        bal_cb = mock.Mock(return_value="Balanced 2 panes -> 2")
        ref_cb = mock.Mock(return_value="Refreshed 2 panes")

        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.dashboard.collect_dashboard_rows", return_value=rows_data),
            mock.patch("panemog.dashboard.focus_pane_id", return_value=True) as mock_focus,
            mock.patch("panemog.dashboard.curses.curs_set"),
            mock.patch("panemog.dashboard.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            rc = run_dashboard(
                "panemog",
                self.cfg,
                interval=0.5,
                actions={"balance": bal_cb, "refresh": ref_cb},
            )

        self.assertEqual(rc, 0)
        self.assertEqual(stdscr.timeout_ms, 500)
        self.assertTrue(stdscr.keypad_enabled)
        bal_cb.assert_called_once_with()
        ref_cb.assert_called_once_with()
        mock_focus.assert_called_once_with("panemog", "terminal_20")
        rendered_all = "\n".join(line for frame in stdscr.frames for line in frame)
        self.assertIn("Balanced 2 panes -> 2", rendered_all)
        self.assertIn("Refreshed 2 panes", rendered_all)

        # Test: number key '1' jumps straight to pane 10, keeps open when keep_open=True, then Esc exits
        stdscr2 = _FakeStdscr([ord("9"), ord("1"), 27])
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.dashboard.collect_dashboard_rows", return_value=rows_data),
            mock.patch("panemog.dashboard.focus_pane_id", return_value=True) as mock_focus2,
            mock.patch("panemog.dashboard.curses.curs_set"),
            mock.patch("panemog.dashboard.curses.wrapper", side_effect=lambda fn: fn(stdscr2)),
        ):
            rc2 = run_dashboard("panemog", self.cfg, keep_open=True)

        self.assertEqual(rc2, 0)
        mock_focus2.assert_called_once_with("panemog", "terminal_10")
        rendered_all2 = "\n".join(line for frame in stdscr2.frames for line in frame)
        self.assertIn("No pane #9", rendered_all2)
        self.assertIn("Focused pane 1 (10)", rendered_all2)

    def test_cli_top_and_status_watch_routing(self) -> None:
        panes = [{"id": 5, "is_plugin": False, "is_suppressed": False, "pane_x": 0, "pane_y": 0}]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state(
                    "alpha",
                    "5",
                    {
                        "pane_id": "5",
                        "agent": "claude",
                        "status": "idle",
                        "title": "ship feature",
                        "cwd": "/tmp/repo",
                        "updated": 1_700_000_000.0,
                    },
                )
                buf_top = io.StringIO()
                with (
                    mock.patch("panemog.dashboard.list_panes", return_value=panes),
                    redirect_stdout(buf_top),
                ):
                    rc_top = main(["top", "-s", "alpha", "--once", "--config", "/nonexistent/c.toml"])

                buf_top_prefix = io.StringIO()
                with (
                    mock.patch("panemog.dashboard.list_panes", return_value=panes),
                    redirect_stdout(buf_top_prefix),
                ):
                    rc_prefix = main(["-s", "alpha", "top", "--once", "--config", "/nonexistent/c.toml"])

                buf_status_watch = io.StringIO()
                with (
                    mock.patch("panemog.dashboard.list_panes", return_value=panes),
                    redirect_stdout(buf_status_watch),
                ):
                    rc_sw = main(["status", "-s", "alpha", "--watch", "--once", "--config", "/nonexistent/c.toml"])

                buf_status_json = io.StringIO()
                with (
                    mock.patch("panemog.cli.list_panes", return_value=panes),
                    redirect_stdout(buf_status_json),
                ):
                    rc_sj = main(["status", "-s", "alpha", "--json", "--config", "/nonexistent/c.toml"])

        self.assertEqual(rc_top, 0)
        self.assertEqual(rc_prefix, 0)
        self.assertEqual(rc_sw, 0)
        self.assertEqual(rc_sj, 0)

        for out in (buf_top.getvalue(), buf_top_prefix.getvalue(), buf_status_watch.getvalue()):
            self.assertIn("panemog · alpha · 1 panes (0 waiting, 0 working, 1 idle, 0 fresh)", out)
            self.assertIn("ship feature", out)

        parsed = json.loads(buf_status_json.getvalue())
        self.assertEqual(parsed["session"], "alpha")
        self.assertEqual(parsed["panes"][0]["title"], "ship feature")

    def test_status_watch_delegates_to_run_dashboard_with_flags(self) -> None:
        with mock.patch("panemog.cli.run_dashboard", return_value=0) as mock_run:
            rc = main(
                [
                    "status",
                    "-s",
                    "beta",
                    "-w",
                    "--interval",
                    "2.5",
                    "--keep-open",
                    "--config",
                    "/nonexistent/c.toml",
                ]
            )
        self.assertEqual(rc, 0)
        mock_run.assert_called_once()
        args, kwargs = mock_run.call_args
        self.assertEqual(args[0], "beta")
        self.assertEqual(kwargs["interval"], 2.5)
        self.assertFalse(kwargs["once"])
        self.assertTrue(kwargs["keep_open"])
        self.assertIn("balance", kwargs["actions"])
        self.assertIn("refresh", kwargs["actions"])

    def test_cmd_top_forwards_custom_callbacks(self) -> None:
        bal = mock.Mock(return_value="ok-b")
        ref = mock.Mock(return_value="ok-r")
        ns = argparse.Namespace(
            session="gamma",
            interval=0.25,
            once=True,
            keep_open=True,
            config="/nonexistent/c.toml",
        )
        with mock.patch("panemog.dashboard.run_dashboard", return_value=0) as mock_run:
            rc = cmd_top(ns, balance_cb=bal, refresh_cb=ref)

        self.assertEqual(rc, 0)
        mock_run.assert_called_once()
        args, kwargs = mock_run.call_args
        self.assertEqual(args[0], "gamma")
        self.assertEqual(kwargs["interval"], 0.25)
        self.assertTrue(kwargs["once"])
        self.assertTrue(kwargs["keep_open"])
        self.assertIs(kwargs["actions"]["balance"], bal)
        self.assertIs(kwargs["actions"]["refresh"], ref)

    def test_curses_arrows_timeout_scroll_and_default_actions(self) -> None:
        rows_data = [
            {
                "pane_id": str(i),
                "term_id": f"terminal_{i}",
                "agent": "agy",
                "status": "working",
                "title": f"pane {i}",
                "cwd": "/tmp/a",
                "last_prompt": "",
                "is_focused": False,
                "updated": 100.0,
                "age_str": "5s",
                "formatted_title": f"🔵 ● pane {i}",
            }
            for i in range(4)
        ]
        # Tiny terminal height (max_y=5 => 2 header + 2 visible body + 1 footer)
        # Keys: timeout(-1), resize, KEY_DOWN, KEY_DOWN, k, KEY_UP, KEY_DOWN, Enter
        stdscr = _FakeStdscr(
            [-1, curses.KEY_RESIZE, curses.KEY_DOWN, curses.KEY_DOWN, ord("k"), curses.KEY_UP, curses.KEY_DOWN, curses.KEY_ENTER],
            max_y=5,
            max_x=80,
        )
        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.dashboard.collect_dashboard_rows", return_value=rows_data),
            mock.patch("panemog.dashboard.focus_pane_id", return_value=True) as mock_focus,
            mock.patch("panemog.dashboard.curses.curs_set"),
            mock.patch("panemog.dashboard.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            rc = run_dashboard("panemog", self.cfg)

        self.assertEqual(rc, 0)
        # 0 -> down(1) -> down(2) -> k(1) -> up(0) -> down(1) -> Enter focuses pane 1
        mock_focus.assert_called_once_with("panemog", "terminal_1")
        for frame in stdscr.frames:
            self.assertLessEqual(len(frame), 5)

        # default_actions captures stdout/errors cleanly without writing to real stdout
        acts = default_actions("panemog", config_override="/nonexistent/c.toml")
        with mock.patch("panemog.cli._cmd_balance", side_effect=lambda _ns: print("Balanced 4 panes -> 2 + 2") or 0):
            self.assertEqual(acts["balance"](), "Balanced 4 panes -> 2 + 2")
        with mock.patch("panemog.cli._cmd_refresh", side_effect=RuntimeError("no zellij")):
            self.assertEqual(acts["refresh"](), "Error: no zellij")

    def test_curses_mission_control_keys_zoom_peek_clear_close_inbox(self) -> None:
        rows_data = [
            {
                "pane_id": "10",
                "term_id": "terminal_10",
                "agent": "agy",
                "status": "working",
                "title": "active job",
                "cwd": "/tmp/a",
                "last_prompt": "",
                "is_focused": False,
                "updated": 100.0,
                "age_str": "5s",
                "formatted_title": "🔵 ● active job",
            },
            {
                "pane_id": "20",
                "term_id": "terminal_20",
                "agent": "claude",
                "status": "fresh",
                "title": "new session",
                "cwd": "/tmp/b",
                "last_prompt": "",
                "is_focused": False,
                "updated": 100.0,
                "age_str": "2s",
                "formatted_title": "○ new session",
            },
        ]

        # Test: peek ('p'), clear ('c'), active close blocked ('x'),
        # move down ('j'), fresh close ('x'), inbox ('i'), move up ('k'), zoom ('z')
        stdscr = _FakeStdscr(
            [ord("p"), ord("c"), ord("x"), ord("j"), ord("x"), ord("i"), ord("k"), ord("z")]
        )
        inbox_cb = mock.Mock(return_value="Inbox done")

        with (
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("sys.stdout.isatty", return_value=True),
            mock.patch("panemog.dashboard.collect_dashboard_rows", return_value=rows_data),
            mock.patch("panemog.dashboard.dump_screen", return_value="hello\nlast output line\n"),
            mock.patch("panemog.dashboard.write_chars", return_value=True) as mock_write,
            mock.patch("panemog.dashboard.write_bytes", return_value=True) as mock_bytes,
            mock.patch(
                "panemog.dashboard.execute_close",
                return_value=[{"pane_id": "20", "closed": True}],
            ) as mock_close,
            mock.patch("panemog.dashboard.focus_pane_id", return_value=True) as mock_focus,
            mock.patch("panemog.dashboard.toggle_fullscreen", return_value=True) as mock_zoom,
            mock.patch("panemog.dashboard.curses.curs_set"),
            mock.patch("panemog.dashboard.curses.wrapper", side_effect=lambda fn: fn(stdscr)),
        ):
            rc = run_dashboard(
                "panemog",
                self.cfg,
                actions={"inbox": inbox_cb},
            )

        self.assertEqual(rc, 0)
        mock_write.assert_called_once_with("panemog", "/clear", pane_id="terminal_10")
        mock_bytes.assert_called_once_with("panemog", [13], pane_id="terminal_10")
        mock_close.assert_called_once_with("panemog", [rows_data[1]], balance=True)
        inbox_cb.assert_called_once_with()
        mock_focus.assert_called_once_with("panemog", "terminal_10")
        mock_zoom.assert_called_once_with("panemog", "terminal_10")
        rendered = "\n".join(line for frame in stdscr.frames for line in frame)
        self.assertIn("Peek #1: hello | last output line", rendered)
        self.assertIn("Sent /clear to pane 1 (10)", rendered)
        self.assertIn("Pane #1 is working", rendered)
        self.assertIn("Closed pane 2 (20)", rendered)
        self.assertIn("Inbox done", rendered)


if __name__ == "__main__":
    unittest.main()


class DefaultInboxActionTest(unittest.TestCase):
    def test_inbox_action_loads_config_and_runs_inbox(self) -> None:
        from panemog.dashboard import default_actions

        actions = default_actions("sess", config_override=None)
        with mock.patch("panemog.inbox.run_inbox", return_value=0) as run_inbox, \
                mock.patch("panemog.dashboard.load_config", return_value={"k": 1}), \
                mock.patch("curses.def_prog_mode"), mock.patch("curses.endwin"), \
                mock.patch("curses.reset_prog_mode"):
            msg = actions["inbox"]()
        run_inbox.assert_called_once_with("sess", {"k": 1})
        self.assertEqual(msg, "Returned from inbox")
