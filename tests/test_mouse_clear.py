import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.mouse_clear import (
    WEZTERM_BLOCK_END,
    WEZTERM_BLOCK_START,
    _select_matching_window,
    clear_pane_by_id,
    find_pane_at_cell,
    get_macos_mouse_and_window,
    is_agent_pane,
    parse_session_from_title,
    render_wezterm_block,
    screen_point_to_cell,
    setup_wezterm_config,
)
from panemog.state import save_pane_state
from panemog.zellij import list_tabs


class ListTabsTests(unittest.TestCase):
    def test_list_tabs_success_and_failures(self) -> None:
        ok_res = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps([{"tab_id": 0, "active": True, "are_floating_panes_visible": False}]),
            stderr="",
        )
        with (
            mock.patch("panemog.zellij.find_zellij", return_value="/usr/bin/zellij"),
            mock.patch("panemog.zellij.subprocess.run", return_value=ok_res) as mock_run,
        ):
            tabs = list_tabs("panemog")
        self.assertEqual(len(tabs), 1)
        self.assertTrue(tabs[0]["active"])
        self.assertEqual(
            mock_run.call_args.args[0],
            ["/usr/bin/zellij", "--session", "panemog", "action", "list-tabs", "-j"],
        )

        # Error exit code, invalid JSON, dict root, timeout, missing binary all -> []
        bad_cases = [
            mock.patch(
                "panemog.zellij.subprocess.run",
                return_value=subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="err"),
            ),
            mock.patch(
                "panemog.zellij.subprocess.run",
                return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="{not json", stderr=""),
            ),
            mock.patch(
                "panemog.zellij.subprocess.run",
                return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout='{"not":"list"}', stderr=""),
            ),
            mock.patch(
                "panemog.zellij.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="zellij", timeout=5),
            ),
        ]
        for patch_run in bad_cases:
            with (
                mock.patch("panemog.zellij.find_zellij", return_value="/usr/bin/zellij"),
                patch_run,
            ):
                self.assertEqual(list_tabs("panemog"), [])

        with mock.patch("panemog.zellij.find_zellij", return_value=None):
            self.assertEqual(list_tabs("panemog"), [])


class FindPaneAtCellTests(unittest.TestCase):
    TABS = [
        {"tab_id": 0, "position": 0, "active": True, "are_floating_panes_visible": False},
        {"tab_id": 1, "position": 1, "active": False, "are_floating_panes_visible": True},
    ]
    PANES = [
        {
            "id": 99,
            "is_plugin": True,
            "is_floating": False,
            "is_suppressed": False,
            "pane_x": 0,
            "pane_y": 0,
            "pane_columns": 200,
            "pane_rows": 60,
            "tab_id": 0,
        },
        {
            "id": 98,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": True,
            "pane_x": 0,
            "pane_y": 0,
            "pane_columns": 100,
            "pane_rows": 30,
            "tab_id": 0,
        },
        {
            "id": 1,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_focused": True,
            "pane_x": 0,
            "pane_y": 0,
            "pane_columns": 100,
            "pane_rows": 30,
            "tab_id": 0,
        },
        {
            "id": 2,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "pane_x": 100,
            "pane_y": 0,
            "pane_columns": 100,
            "pane_rows": 30,
            "tab_id": 0,
        },
        {
            "id": 3,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "pane_x": 0,
            "pane_y": 30,
            "pane_columns": 100,
            "pane_rows": 30,
            "tab_id": 0,
        },
        {
            "id": 4,
            "is_plugin": False,
            "is_floating": True,
            "is_suppressed": False,
            "is_focused": False,
            "pane_x": 40,
            "pane_y": 10,
            "pane_columns": 80,
            "pane_rows": 25,
            "tab_id": 0,
        },
        {
            "id": 10,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "pane_x": 0,
            "pane_y": 0,
            "pane_columns": 200,
            "pane_rows": 60,
            "tab_id": 1,
        },
    ]

    def test_tiled_grid_and_boundaries(self) -> None:
        self.assertEqual(find_pane_at_cell(self.PANES, self.TABS, 0, 0)["id"], 1)
        self.assertEqual(find_pane_at_cell(self.PANES, self.TABS, 99, 29)["id"], 1)
        self.assertEqual(find_pane_at_cell(self.PANES, self.TABS, 100, 0)["id"], 2)
        self.assertEqual(find_pane_at_cell(self.PANES, self.TABS, 0, 30)["id"], 3)
        self.assertIsNone(find_pane_at_cell(self.PANES, self.TABS, 200, 0))
        self.assertIsNone(find_pane_at_cell(self.PANES, self.TABS, -1, 0))
        # Outside any pane in bottom-right gap
        self.assertIsNone(find_pane_at_cell(self.PANES, self.TABS, 150, 45))

    def test_floating_panes_visibility_and_focus_order(self) -> None:
        tabs_floating = [
            {"tab_id": 0, "active": True, "are_floating_panes_visible": True},
        ]
        # Inside floating pane (40..120, 10..35) wins over tiled panes 1 & 2
        self.assertEqual(find_pane_at_cell(self.PANES, tabs_floating, 50, 15)["id"], 4)
        # Outside floating pane falls through to tiled pane
        self.assertEqual(find_pane_at_cell(self.PANES, tabs_floating, 5, 5)["id"], 1)

        # Two overlapping floating panes: focused floating pane wins
        panes = list(self.PANES) + [
            {
                "id": 5,
                "is_plugin": False,
                "is_floating": True,
                "is_suppressed": False,
                "is_focused": True,
                "pane_x": 45,
                "pane_y": 12,
                "pane_columns": 40,
                "pane_rows": 15,
                "tab_id": 0,
            }
        ]
        self.assertEqual(find_pane_at_cell(panes, tabs_floating, 50, 15)["id"], 5)

    def test_fullscreen_tiled_pane_and_empty_tabs_fallback(self) -> None:
        panes = [
            {
                "id": 1,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_fullscreen": False,
                "pane_x": 0,
                "pane_y": 0,
                "pane_columns": 100,
                "pane_rows": 50,
                "tab_id": 0,
            },
            {
                "id": 2,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_fullscreen": True,
                "pane_x": 0,
                "pane_y": 0,
                "pane_columns": 200,
                "pane_rows": 50,
                "tab_id": 0,
            },
            {
                "id": 3,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_focused": True,
                "pane_x": 0,
                "pane_y": 0,
                "pane_columns": 200,
                "pane_rows": 50,
                "tab_id": 2,
            },
        ]
        self.assertEqual(find_pane_at_cell(panes, [{"tab_id": 0, "active": True}], 50, 20)["id"], 2)
        self.assertEqual(find_pane_at_cell(panes, [], 50, 20)["id"], 3)
        self.assertIsNone(find_pane_at_cell([], [], 0, 0))


class IsAgentPaneTests(unittest.TestCase):
    def test_state_and_command_detection(self) -> None:
        self.assertTrue(is_agent_pane({"id": 1}, {"agent": "claude"}))
        self.assertTrue(
            is_agent_pane({"id": 1, "terminal_command": "/Users/u/.local/bin/mog _pane --agent agy"})
        )
        self.assertTrue(
            is_agent_pane({"id": 1, "pane_command": "panemog _pane --agent codex"})
        )
        self.assertTrue(
            is_agent_pane({"id": 1, "terminal_command": "/usr/bin/python3 -m panemog _pane --agent agy"})
        )
        self.assertTrue(is_agent_pane({"id": 1, "terminal_command": "/opt/homebrew/bin/agy"}))
        self.assertTrue(is_agent_pane({"id": 1, "terminal_command": "agy-censor --yes"}))
        self.assertTrue(is_agent_pane({"id": 1, "terminal_command": "env FOO=1 claude --resume"}))
        self.assertTrue(is_agent_pane({"id": 1, "terminal_command": "codex"}))

        # Reject shells, plugins, popups, and unrelated tools
        self.assertFalse(is_agent_pane({"id": 0, "is_plugin": True}, {"agent": "claude"}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": None}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": "/bin/zsh"}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": "/usr/local/bin/mog top"}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": "mog inbox"}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": "mog focus"}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": "vim claude.md"}))
        self.assertFalse(is_agent_pane({"id": 2, "terminal_command": ""}, {"agent": ""}))


class GeometryAndMacosTests(unittest.TestCase):
    def test_screen_point_to_cell_fullscreen_and_windowed(self) -> None:
        # Fullscreen Retina (dpi=144 -> scale=2.0), 100x50 cells, 1000x500pt = 2000x1000px
        cell = screen_point_to_cell(
            105.0,
            25.0,
            (0.0, 0.0, 1000.0, 500.0),
            cols=100,
            rows=50,
            pane_px_w=2000,
            pane_px_h=1000,
            win_px_w=2000,
            win_px_h=1000,
            dpi=144.0,
        )
        # cell_w = 10pt, cell_h = 10pt -> (105//10, 25//10) = (10, 2)
        self.assertEqual(cell, (10, 2))

        # Windowed with 28pt titlebar, top tab bar (1 cell = 20pt), left/top padding
        # win_rect = (100, 50, 1020, 668) -> content = 1020x640 (2040x1280px at 2x) -> titlebar = 28pt
        # pane = 1000x600pt (2000x1200px) -> cols=100 (10pt), rows=30 (20pt)
        # tab_h = 20pt; left_pad = (1020-1000)/2 = 10pt; top_pad = (640-600-20)/2 = 10pt
        # Origin of cell (0,0) = (100+10, 50+28+20+10) = (110, 108)
        self.assertIsNone(
            screen_point_to_cell(
                115.0,
                100.0,  # Inside tab bar / top pad
                (100.0, 50.0, 1020.0, 668.0),
                cols=100,
                rows=30,
                pane_px_w=2000,
                pane_px_h=1200,
                win_px_w=2040,
                win_px_h=1280,
                dpi=144.0,
                tab_bar_visible=True,
                tab_bar_at_bottom=False,
            )
        )
        self.assertEqual(
            screen_point_to_cell(
                135.0,
                148.0,  # dx=25 (col 2), dy=40 (row 2)
                (100.0, 50.0, 1020.0, 668.0),
                cols=100,
                rows=30,
                pane_px_w=2000,
                pane_px_h=1200,
                win_px_w=2040,
                win_px_h=1280,
                dpi=144.0,
                tab_bar_visible=True,
                tab_bar_at_bottom=False,
            ),
            (2, 2),
        )

        # Bottom tab bar does not shift top origin by tab_h
        # top_pad = (640-600-20)/2 = 10pt -> y origin = 50+28+0+10 = 88
        self.assertEqual(
            screen_point_to_cell(
                115.0,
                98.0,
                (100.0, 50.0, 1020.0, 668.0),
                cols=100,
                rows=30,
                pane_px_w=2000,
                pane_px_h=1200,
                win_px_w=2040,
                win_px_h=1280,
                dpi=144.0,
                tab_bar_visible=True,
                tab_bar_at_bottom=True,
            ),
            (0, 0),
        )

        # Invalid dimensions & dpi <= 0 fallback
        self.assertIsNone(
            screen_point_to_cell(
                10.0, 10.0, (0, 0, 100, 100),
                cols=0, rows=10, pane_px_w=100, pane_px_h=100,
                win_px_w=100, win_px_h=100, dpi=72.0,
            )
        )
        self.assertIsNone(
            screen_point_to_cell(
                10.0, 10.0, (0, 0, 100, 100),
                cols=10, rows=0, pane_px_w=100, pane_px_h=100,
                win_px_w=100, win_px_h=100, dpi=72.0,
            )
        )
        self.assertIsNone(
            screen_point_to_cell(
                10.0, 10.0, (0, 0, 100, 100),
                cols=10, rows=10, pane_px_w=0, pane_px_h=100,
                win_px_w=100, win_px_h=100, dpi=72.0,
            )
        )
        self.assertEqual(
            screen_point_to_cell(
                15.0, 25.0, (0, 0, 100, 100),
                cols=10, rows=10, pane_px_w=100, pane_px_h=100,
                win_px_w=100, win_px_h=100, dpi=0.0,
                pad_left_pt=0.0, pad_top_pt=0.0,
            ),
            (1, 2),
        )

    def test_macos_window_selection_and_platform_guard(self) -> None:
        windows = [
            (25, "WezTerm", (0.0, 0.0, 1500.0, 900.0)),      # wrong layer
            (0, "WezTerm", (0.0, 0.0, 1512.0, 44.0)),        # hidden fullscreen titlebar
            (0, "Safari", (100.0, 100.0, 800.0, 600.0)),     # wrong owner
            (0, "WezTerm", (50.0, 50.0, 600.0, 400.0)),      # smaller, contains cursor
            (0, "WezTerm", (900.0, 50.0, 900.0, 800.0)),     # larger, does not contain cursor
        ]
        self.assertEqual(
            _select_matching_window(windows, 200.0, 200.0, "WezTerm"),
            (50.0, 50.0, 600.0, 400.0),
        )
        # Cursor outside all matching windows falls back to largest valid WezTerm window
        self.assertEqual(
            _select_matching_window(windows, 10.0, 10.0, "WezTerm"),
            (900.0, 50.0, 900.0, 800.0),
        )

        with mock.patch("panemog.mouse_clear.sys.platform", "linux"):
            self.assertIsNone(get_macos_mouse_and_window())

        with (
            mock.patch("panemog.mouse_clear.sys.platform", "darwin"),
            mock.patch("panemog.mouse_clear._query_macos_cg", return_value=((200.0, 200.0), windows)),
        ):
            self.assertEqual(
                get_macos_mouse_and_window(),
                ((200.0, 200.0), (50.0, 50.0, 600.0, 400.0)),
            )


class TitleParseAndClearPaneTests(unittest.TestCase):
    def test_parse_session_from_title(self) -> None:
        self.assertEqual(parse_session_from_title("panemog | Tab #1"), "panemog")
        self.assertEqual(parse_session_from_title("work-2 | 🔵 ● fix auth"), "work-2")
        self.assertEqual(parse_session_from_title("panemog | "), "panemog")
        self.assertIsNone(parse_session_from_title(""))
        self.assertIsNone(parse_session_from_title(None))
        self.assertIsNone(parse_session_from_title("plain zsh"))
        self.assertIsNone(parse_session_from_title(" | missing session"))
        self.assertIsNone(parse_session_from_title("Some Window | App"))
        self.assertIsNone(parse_session_from_title("a|b"))

    def test_clear_pane_by_id_sequence_and_errors(self) -> None:
        calls: list[tuple[str, tuple]] = []

        def _wb(sess: str, pid: str, *b: int) -> bool:
            calls.append(("wb", (sess, pid, b)))
            return True

        def _wc(sess: str, pid: str, text: str) -> bool:
            calls.append(("wc", (sess, pid, text)))
            return True

        with (
            mock.patch("panemog.mouse_clear.write_bytes", side_effect=_wb),
            mock.patch("panemog.mouse_clear.write_chars", side_effect=_wc),
            mock.patch("panemog.mouse_clear.time.sleep") as mock_sleep,
        ):
            ok = clear_pane_by_id("panemog", 2, command="/clear", delay=0.08, clear_line=True)

        self.assertTrue(ok)
        mock_sleep.assert_called_once_with(0.08)
        self.assertEqual(
            calls,
            [
                ("wb", ("panemog", "terminal_2", (21,))),
                ("wc", ("panemog", "terminal_2", "/clear")),
                ("wb", ("panemog", "terminal_2", (13,))),
            ],
        )

        # Without clear_line
        calls.clear()
        with (
            mock.patch("panemog.mouse_clear.write_bytes", side_effect=_wb),
            mock.patch("panemog.mouse_clear.write_chars", side_effect=_wc),
            mock.patch("panemog.mouse_clear.time.sleep") as mock_sleep,
        ):
            ok2 = clear_pane_by_id("panemog", "terminal_3", command="/compact", delay=0.0, clear_line=False)
        self.assertTrue(ok2)
        mock_sleep.assert_not_called()
        self.assertEqual(
            calls,
            [
                ("wc", ("panemog", "terminal_3", "/compact")),
                ("wb", ("panemog", "terminal_3", (13,))),
            ],
        )

        # Failure handling
        with mock.patch("panemog.mouse_clear.write_bytes", return_value=False):
            self.assertFalse(clear_pane_by_id("panemog", 2))
        with mock.patch("panemog.mouse_clear.write_bytes", side_effect=RuntimeError("no zellij")):
            self.assertFalse(clear_pane_by_id("panemog", 2))


class ClearAtCliTests(unittest.TestCase):
    SAMPLE_TABS = [
        {"tab_id": 0, "position": 0, "active": True, "are_floating_panes_visible": False},
    ]
    SAMPLE_PANES = [
        {
            "id": 1,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "terminal_command": "/usr/local/bin/mog _pane --agent claude --slot 1",
            "title": "🟠 ✓ fix login",
            "pane_x": 0,
            "pane_y": 0,
            "pane_columns": 80,
            "pane_rows": 24,
            "tab_id": 0,
        },
        {
            "id": 2,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "terminal_command": "/bin/zsh",
            "title": "zsh",
            "pane_x": 80,
            "pane_y": 0,
            "pane_columns": 80,
            "pane_rows": 24,
            "tab_id": 0,
        },
    ]

    def test_clear_at_col_row_and_dry_run_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_cfg = str(Path(tmp) / "missing.toml")
            env = {"PANEMOG_STATE_DIR": tmp}
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.mouse_clear.list_panes", return_value=self.SAMPLE_PANES),
                mock.patch("panemog.mouse_clear.list_tabs", return_value=self.SAMPLE_TABS),
            ):
                save_pane_state(
                    "panemog",
                    "terminal_1",
                    {"pane_id": "terminal_1", "agent": "claude", "title": "fix login"},
                )

                # Dry-run JSON
                out_dry = io.StringIO()
                with (
                    mock.patch("panemog.mouse_clear.write_bytes") as mock_wb,
                    mock.patch("panemog.mouse_clear.write_chars") as mock_wc,
                    redirect_stdout(out_dry),
                ):
                    rc = main(
                        [
                            "clear-at",
                            "--col",
                            "10",
                            "--row",
                            "5",
                            "--dry-run",
                            "--json",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc, 0)
                mock_wb.assert_not_called()
                mock_wc.assert_not_called()
                payload = json.loads(out_dry.getvalue())
                self.assertEqual(
                    payload,
                    {
                        "ok": True,
                        "session": "panemog",
                        "col": 10,
                        "row": 5,
                        "pane_id": "terminal_1",
                        "title": "fix login",
                        "is_agent": True,
                        "command": "/clear",
                        "sent": False,
                    },
                )

                # Live send JSON
                out_send = io.StringIO()
                with (
                    mock.patch("panemog.mouse_clear.write_bytes", return_value=True) as mock_wb,
                    mock.patch("panemog.mouse_clear.write_chars", return_value=True) as mock_wc,
                    mock.patch("panemog.mouse_clear.time.sleep"),
                    redirect_stdout(out_send),
                ):
                    rc_send = main(
                        [
                            "clear-at",
                            "--col",
                            "10",
                            "--row",
                            "5",
                            "--json",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_send, 0)
                mock_wc.assert_called_once_with("panemog", "terminal_1", "/clear")
                self.assertEqual(mock_wb.call_count, 2)
                send_payload = json.loads(out_send.getvalue())
                self.assertTrue(send_payload["ok"])
                self.assertTrue(send_payload["sent"])
                self.assertEqual(send_payload["pane_id"], "terminal_1")

    def test_clear_at_from_cursor_session_precedence_and_non_agent_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_cfg = str(Path(tmp) / "missing.toml")
            env = {"PANEMOG_STATE_DIR": tmp}
            with ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
                mock_lp = stack.enter_context(
                    mock.patch("panemog.mouse_clear.list_panes", return_value=self.SAMPLE_PANES)
                )
                stack.enter_context(
                    mock.patch("panemog.mouse_clear.list_tabs", return_value=self.SAMPLE_TABS)
                )
                # Mouse at (50, 50) inside fullscreen 1600x240px (160x24 cells -> 10x10pt cells) -> (5, 5)
                stack.enter_context(
                    mock.patch(
                        "panemog.mouse_clear.get_macos_mouse_and_window",
                        return_value=((50.0, 50.0), (0.0, 0.0, 1600.0, 240.0)),
                    )
                )
                mock_wb = stack.enter_context(
                    mock.patch("panemog.mouse_clear.write_bytes", return_value=True)
                )
                mock_wc = stack.enter_context(
                    mock.patch("panemog.mouse_clear.write_chars", return_value=True)
                )
                stack.enter_context(mock.patch("panemog.mouse_clear.time.sleep"))

                out = io.StringIO()
                with redirect_stdout(out):
                    rc = main(
                        [
                            "clear-at",
                            "--from-cursor",
                            "--title",
                            "work-sess | Tab #1",
                            "--cols",
                            "160",
                            "--rows",
                            "24",
                            "--pane-px",
                            "3200x480",
                            "--win-px",
                            "3200x480",
                            "--dpi",
                            "144",
                            "--tab-bar",
                            "0",
                            "--tab-bar-bottom",
                            "0",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc, 0)
                mock_lp.assert_called_with("work-sess")
                mock_wc.assert_called_once_with("work-sess", "terminal_1", "/clear")
                self.assertEqual(mock_wb.call_count, 2)

                # Explicit -s overrides --title
                with redirect_stdout(io.StringIO()):
                    rc_override = main(
                        [
                            "clear-at",
                            "-s",
                            "explicit-sess",
                            "--col",
                            "5",
                            "--row",
                            "5",
                            "--title",
                            "work-sess | Tab #1",
                            "--dry-run",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_override, 0)
                mock_lp.assert_called_with("explicit-sess")

                # Non-agent guard rejects plain zsh pane at (100, 5)
                mock_wc.reset_mock()
                mock_wb.reset_mock()
                err = io.StringIO()
                with redirect_stderr(err):
                    rc_guard = main(
                        [
                            "clear-at",
                            "--col",
                            "100",
                            "--row",
                            "5",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_guard, 1)
                self.assertIn("not an agent pane", err.getvalue())
                mock_wc.assert_not_called()

                # --any overrides non-agent guard; --no-clear-line skips Ctrl+U
                with redirect_stdout(io.StringIO()):
                    rc_any = main(
                        [
                            "clear-at",
                            "--col",
                            "100",
                            "--row",
                            "5",
                            "--any",
                            "--no-clear-line",
                            "--command",
                            "clear",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_any, 0)
                mock_wc.assert_called_once_with("panemog", "terminal_2", "clear")
                mock_wb.assert_called_once_with("panemog", "terminal_2", 13)

                # Out-of-grid cell returns non-zero cleanly
                err2 = io.StringIO()
                with redirect_stderr(err2):
                    rc_miss = main(
                        [
                            "clear-at",
                            "--col",
                            "999",
                            "--row",
                            "999",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_miss, 1)

                # --json error output for non-agent guard & missing args / cursor error
                out_guard_json = io.StringIO()
                with redirect_stdout(out_guard_json):
                    rc_gj = main(
                        [
                            "clear-at",
                            "--col",
                            "100",
                            "--row",
                            "5",
                            "--json",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_gj, 1)
                gj_payload = json.loads(out_guard_json.getvalue())
                self.assertFalse(gj_payload["ok"])
                self.assertFalse(gj_payload["sent"])
                self.assertFalse(gj_payload["is_agent"])
                self.assertEqual(gj_payload["pane_id"], "terminal_2")

                # Top-level --dry-run and -s work before subcommand
                out_top = io.StringIO()
                with redirect_stdout(out_top):
                    rc_top = main(
                        [
                            "-s",
                            "top-sess",
                            "--dry-run",
                            "--config",
                            missing_cfg,
                            "clear-at",
                            "--col",
                            "5",
                            "--row",
                            "5",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_top, 0)
                self.assertEqual(json.loads(out_top.getvalue())["session"], "top-sess")

                # Missing cursor geometry / missing macOS cursor returns clean error
                err_bad = io.StringIO()
                with redirect_stderr(err_bad):
                    self.assertEqual(main(["clear-at", "--from-cursor", "--config", missing_cfg]), 2)
                    self.assertEqual(main(["clear-at", "--col", "1", "--from-cursor", "--config", missing_cfg]), 2)

                with (
                    mock.patch("panemog.mouse_clear.get_macos_mouse_and_window", return_value=None),
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(
                        main(
                            [
                                "clear-at",
                                "--from-cursor",
                                "--cols",
                                "100",
                                "--rows",
                                "30",
                                "--pane-px",
                                "2000x1200",
                                "--win-px",
                                "2000x1200",
                                "--config",
                                missing_cfg,
                            ]
                        ),
                        1,
                    )

                # State file keyed by numeric pane ID without internal pane_id key still enables agent detection
                shell_but_tracked = [
                    {
                        "id": 7,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "terminal_command": "/bin/zsh",
                        "title": "tracked",
                        "pane_x": 0,
                        "pane_y": 0,
                        "pane_columns": 80,
                        "pane_rows": 24,
                        "tab_id": 0,
                    }
                ]
                save_pane_state("panemog", "7", {"agent": "agy", "title": "tracked pane"})
                with (
                    mock.patch("panemog.mouse_clear.list_panes", return_value=shell_but_tracked),
                    redirect_stdout(io.StringIO()) as out_st,
                ):
                    rc_st = main(
                        [
                            "clear-at",
                            "--col",
                            "5",
                            "--row",
                            "5",
                            "--dry-run",
                            "--json",
                            "--config",
                            missing_cfg,
                        ]
                    )
                self.assertEqual(rc_st, 0)
                st_payload = json.loads(out_st.getvalue())
                self.assertTrue(st_payload["is_agent"])
                self.assertEqual(st_payload["title"], "tracked pane")


class SetupWeztermTests(unittest.TestCase):
    def test_fresh_insert_custom_var_idempotent_update_and_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Missing file creates standalone config
            fresh = Path(tmp) / "nested" / ".wezterm.lua"
            changed, msg = setup_wezterm_config(fresh, mog_bin="/opt/bin/mog")
            self.assertTrue(changed)
            self.assertIn(str(fresh), msg)
            content = fresh.read_text(encoding="utf-8")
            self.assertIn(WEZTERM_BLOCK_START, content)
            self.assertIn(WEZTERM_BLOCK_END, content)
            self.assertIn('"/opt/bin/mog"', content)
            self.assertIn("return config", content)
            self.assertIn(':match("zellij$")', content)
            self.assertIn("mouse_reporting = true", content)
            self.assertIn('Down = { streak = 1, button = "Right" }', content)
            self.assertIn('Up = { streak = 1, button = "Right" }', content)
            self.assertIn("wezterm.background_child_process", content)

            # Second identical run is idempotent
            changed2, _ = setup_wezterm_config(fresh, mog_bin="/opt/bin/mog")
            self.assertFalse(changed2)
            self.assertEqual(fresh.read_text(encoding="utf-8"), content)

            # 2. Custom return variable + existing mouse_bindings preserved
            custom = Path(tmp) / "custom.lua"
            original = (
                'local wezterm = require("wezterm")\n'
                "wezterm.on('format-tab-title', function(tab)\n"
                "  return tab.active_pane.title\n"
                "end)\n"
                "local my_cfg = wezterm.config_builder()\n"
                "my_cfg.mouse_bindings = {\n"
                '  { event = { Up = { streak = 1, button = "Left" } }, mods = "NONE", action = wezterm.action.Nop },\n'
                "}\n\n"
                "return my_cfg -- done\n"
            )
            custom.write_text(original, encoding="utf-8")

            c1, _ = setup_wezterm_config(custom, mog_bin="/usr/local/bin/mog")
            self.assertTrue(c1)
            bak = custom.with_name("custom.lua.bak-panemog")
            self.assertTrue(bak.is_file())
            self.assertEqual(bak.read_text(encoding="utf-8"), original)

            installed = custom.read_text(encoding="utf-8")
            self.assertIn("my_cfg.mouse_bindings = my_cfg.mouse_bindings or {}", installed)
            self.assertIn("table.insert(my_cfg.mouse_bindings,", installed)
            self.assertIn('mods = "SUPER|SHIFT"', installed)
            self.assertIn('"toggle"', installed)
            self.assertIn('button = "Left"', installed)
            self.assertLess(installed.index(WEZTERM_BLOCK_END), installed.index("return my_cfg"))

            # Idempotent re-run
            c2, _ = setup_wezterm_config(custom, mog_bin="/usr/local/bin/mog")
            self.assertFalse(c2)
            self.assertEqual(custom.read_text(encoding="utf-8"), installed)

            # Re-run with updated mog_bin replaces cleanly
            c3, _ = setup_wezterm_config(custom, mog_bin="/new/bin/mog")
            self.assertTrue(c3)
            reupdated = custom.read_text(encoding="utf-8")
            self.assertEqual(reupdated.count(WEZTERM_BLOCK_START), 1)
            self.assertNotIn("/usr/local/bin/mog", reupdated)
            self.assertIn("/new/bin/mog", reupdated)

            # Remove restores exact original content
            c4, _ = setup_wezterm_config(custom, remove=True)
            self.assertTrue(c4)
            self.assertEqual(custom.read_text(encoding="utf-8"), original)

            # Remove when absent is no-op
            c5, _ = setup_wezterm_config(custom, remove=True)
            self.assertFalse(c5)

    def test_no_trailing_newline_idempotency_and_cli_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / ".wezterm.lua"
            cfg_path.write_text("local cfg = {}\nreturn cfg", encoding="utf-8")

            changed1, _ = setup_wezterm_config(cfg_path, mog_bin="/usr/bin/mog")
            self.assertTrue(changed1)
            after1 = cfg_path.read_text(encoding="utf-8")
            changed2, _ = setup_wezterm_config(cfg_path, mog_bin="/usr/bin/mog")
            self.assertFalse(changed2)
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), after1)

            # CLI --print & --dry-run do not touch nonexistent target
            dry_target = Path(tmp) / "uncreated" / ".wezterm.lua"
            out_print = io.StringIO()
            with (
                mock.patch("panemog.mouse_clear.shutil.which", return_value="/usr/local/bin/mog"),
                redirect_stdout(out_print),
            ):
                rc_p = main(["setup-wezterm", "--print"])
            self.assertEqual(rc_p, 0)
            self.assertIn(WEZTERM_BLOCK_START, out_print.getvalue())
            self.assertIn("--tab-bar-bottom", out_print.getvalue())

            out_dry = io.StringIO()
            with redirect_stdout(out_dry):
                rc_d = main(["setup-wezterm", "--path", str(dry_target), "--dry-run"])
            self.assertEqual(rc_d, 0)
            self.assertFalse(dry_target.exists())
            self.assertFalse(dry_target.parent.exists())
            self.assertIn("dry-run", out_dry.getvalue())

            # CLI install & remove
            with redirect_stdout(io.StringIO()):
                rc_i = main(["setup-wezterm", "--path", str(dry_target)])
                rc_r = main(["setup-wezterm", "--path", str(dry_target), "--remove"])
            self.assertEqual(rc_i, 0)
            self.assertEqual(rc_r, 0)
            self.assertNotIn(WEZTERM_BLOCK_START, dry_target.read_text(encoding="utf-8"))

            # Direct render_wezterm_block checks
            snippet = render_wezterm_block("cfg", "/opt/mog")
            self.assertIn("cfg.enable_kitty_graphics = true", snippet)
            self.assertIn("cfg.enable_kitty_keyboard = true", snippet)
            self.assertIn('key = "Enter"', snippet)
            self.assertIn('mods = "CTRL"', snippet)
            self.assertIn('mods = "SHIFT"', snippet)
            self.assertIn('SendString("\\x1b[13;5u")', snippet)
            self.assertIn('SendString("\\x1b[13;2u")', snippet)
            self.assertIn('SendKey({ key = "Enter", mods = "CTRL" })', snippet)
            self.assertIn("cfg.mouse_bindings", snippet)
            self.assertIn('mods = "SUPER|SHIFT"', snippet)
            for key, action in (("K", "prune"), ("Y", "split"), ("W", "crown"), ("L", "pause"), ("V", "zoom-out")):
                self.assertIn(f'key = "{key}"', snippet)
                self.assertIn(f'"{action}"', snippet)
            self.assertIn("_panemog_eye_active", snippet)
            self.assertIn('key = "e"', snippet)
            self.assertIn('key = "r"', snippet)
            self.assertIn('mods = "SUPER"', snippet)
            self.assertIn("ReloadConfiguration", snippet)
            self.assertIn('"/opt/mog", "eye", "off"', snippet)
            self.assertIn('"/opt/mog", "eye", "calibrate", "--if-active"', snippet)
            self.assertIn("WheelDown", snippet)
            self.assertIn("ScrollByCurrentEventWheelDelta", snippet)


if __name__ == "__main__":
    unittest.main()
