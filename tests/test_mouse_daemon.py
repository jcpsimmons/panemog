import fcntl
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import tomllib
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from panemog.cli import main
from panemog.config import DEFAULT_CONFIG, DEFAULT_CONFIG_TOML, load_config
from panemog.doctor import run_doctor
from panemog.mouse_daemon import (
    DEFAULT_WISPR_APP_BUNDLE,
    DEFAULT_WISPR_DB_PATH,
    HoverFocusTracker,
    WisprWatcher,
    _acquire_mouse_lock,
    _probe_lock,
    _select_frontmost_owner_window,
    _select_frontmost_owner_window_info,
    deliver_wispr_enter,
    ensure_mouse_daemon,
    get_frontmost_window_if_owner,
    get_frontmost_window_info_if_owner,
    get_mouse_location,
    is_eye_focus_active,
    is_mouse_button_down,
    load_mouse_flags,
    mouse_flags_path,
    mouse_lock_path,
    parse_wispr_timestamp,
    query_wezterm_active_pane,
    run_mouse_daemon,
    save_mouse_flags,
    screen_contains_pasted_tail,
    stop_mouse_daemon,
)


def _create_wispr_db(db_path: Path, rows: list[tuple] | None = None) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS History (
            rowid INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            app TEXT,
            status TEXT,
            pastedText TEXT,
            formattedText TEXT,
            transcriptCommand TEXT
        )
        """
    )
    if rows:
        conn.executemany(
            "INSERT INTO History (timestamp, app, status, pastedText, formattedText, transcriptCommand) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    conn.commit()
    return conn


class MouseConfigTests(unittest.TestCase):
    def test_mouse_defaults_and_toml_merge(self) -> None:
        expected = {
            "hover_focus": False,
            "hover_dwell_ms": 120,
            "wispr_auto_enter": False,
            "wispr_enter_delay_ms": 200,
            "wispr_app_bundle": DEFAULT_WISPR_APP_BUNDLE,
            "wispr_db_path": DEFAULT_WISPR_DB_PATH,
            "middle_click_zoom": True,
            "shift_right_click_clone": True,
            "drag_resize": False,
        }
        self.assertEqual(DEFAULT_CONFIG["mouse"], expected)
        parsed = tomllib.loads(DEFAULT_CONFIG_TOML)
        self.assertEqual(parsed["mouse"], expected)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text(
                '[mouse]\nhover_dwell_ms = 95\nwispr_auto_enter = true\n',
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
        self.assertEqual(cfg["mouse"]["hover_dwell_ms"], 95)
        self.assertTrue(cfg["mouse"]["wispr_auto_enter"])
        self.assertFalse(cfg["mouse"]["hover_focus"])
        self.assertEqual(cfg["mouse"]["wispr_enter_delay_ms"], 200)
        self.assertEqual(cfg["mouse"]["wispr_app_bundle"], "com.github.wez.wezterm")


class HoverFocusTrackerTests(unittest.TestCase):
    def test_dwell_debounce_and_fast_sweep(self) -> None:
        tracker = HoverFocusTracker()

        # First sample over pane 1 (already focused) sets anchor.
        self.assertIsNone(tracker.step(0.00, (50.0, 50.0), "1", "1"))

        # Move into pane 2 -> begins dwell, does not immediately focus.
        self.assertIsNone(tracker.step(0.05, (200.0, 50.0), "2", "1", dwell_sec=0.06))
        self.assertEqual(tracker.pending_pane_id, "2")

        # Sweep across into pane 3 after 30ms -> resets pending timer to pane 3; pane 2 never fires.
        self.assertIsNone(tracker.step(0.08, (400.0, 50.0), "3", "1", dwell_sec=0.06))
        self.assertEqual(tracker.pending_pane_id, "3")

        # At 50ms on pane 3 -> still pending.
        self.assertIsNone(tracker.step(0.13, (400.5, 50.5), "3", "1", dwell_sec=0.06))

        # At 60ms on pane 3 (even stationary) -> fires focus to "3".
        self.assertEqual(tracker.step(0.14, (400.5, 50.5), "3", "1", dwell_sec=0.06), "3")
        self.assertIsNone(tracker.pending_pane_id)
        self.assertEqual(tracker.last_focused_pane_id, "3")

    def test_keyboard_focus_preserved_while_mouse_stationary(self) -> None:
        tracker = HoverFocusTracker()
        self.assertIsNone(tracker.step(0.0, (50.0, 50.0), "1", "1"))

        # Keyboard jump (`mog next` / Alt+Shift+n) focuses pane 4 while mouse sits still in pane 1.
        self.assertIsNone(tracker.step(0.1, (50.0, 50.0), "1", "4"))
        self.assertIsNone(tracker.step(0.5, (51.0, 51.0), "1", "4"))  # < 3px jitter
        self.assertEqual(tracker.last_focused_pane_id, "4")

        # Once cursor moves >= 3px inside pane 1, dwell starts and returns focus to "1".
        self.assertIsNone(tracker.step(1.0, (55.0, 50.0), "1", "4", dwell_sec=0.06))
        self.assertEqual(tracker.step(1.06, (55.0, 50.0), "1", "4", dwell_sec=0.06), "1")

    def test_extra_button_focuses_immediately_without_dwell(self) -> None:
        tracker = HoverFocusTracker()
        self.assertIsNone(tracker.step(0.0, (50.0, 50.0), "1", "1"))

        # Stationary cursor over pane 2 with extra mouse button (e.g. Wispr button) pressed -> instant.
        self.assertEqual(
            tracker.step(0.02, (200.0, 50.0), "2", "1", extra_button_down=True, dwell_sec=0.06),
            "2",
        )
        # Holding the button on subsequent ticks once pane 2 is focused does not re-fire.
        self.assertIsNone(
            tracker.step(0.04, (200.0, 50.0), "2", "2", extra_button_down=True, dwell_sec=0.06)
        )

    def test_left_drag_and_floating_guards(self) -> None:
        tracker = HoverFocusTracker()
        self.assertIsNone(tracker.step(0.0, (50.0, 50.0), "1", "1"))

        # Left mouse button drag into pane 2 must not focus and keeps pending clean.
        self.assertIsNone(tracker.step(0.1, (200.0, 50.0), "2", "1", left_down=True, dwell_sec=0.06))
        self.assertIsNone(tracker.step(0.3, (200.0, 50.0), "2", "1", left_down=True, dwell_sec=0.06))
        self.assertIsNone(tracker.pending_pane_id)

        # Lifting drag starts a fresh dwell timer instead of immediately firing.
        self.assertIsNone(tracker.step(0.4, (200.0, 50.0), "2", "1", left_down=False, dwell_sec=0.06))
        self.assertIsNone(tracker.step(0.43, (200.0, 50.0), "2", "1", left_down=False, dwell_sec=0.06))
        self.assertEqual(tracker.step(0.46, (200.0, 50.0), "2", "1", left_down=False, dwell_sec=0.06), "2")

        # Floating popup visible: moving inside popup updates anchor so closing popup
        # while keyboard switched focus to pane 3 does not jump back to pane 2.
        self.assertIsNone(
            tracker.step(1.0, (400.0, 50.0), "2", "2", floating_visible=True)
        )
        self.assertIsNone(
            tracker.step(1.1, (400.0, 50.0), "2", "3", floating_visible=False)
        )

        # Dwell <= 0 focuses immediately upon moving to another pane.
        self.assertEqual(tracker.step(2.0, (100.0, 50.0), "1", "3", dwell_sec=0.0), "1")


class WisprTimestampAndWatcherTests(unittest.TestCase):
    def test_parse_wispr_timestamp_formats(self) -> None:
        self.assertAlmostEqual(parse_wispr_timestamp(1700000000.5), 1700000000.5)
        self.assertAlmostEqual(parse_wispr_timestamp(1700000000500), 1700000000.5)
        self.assertAlmostEqual(parse_wispr_timestamp("1700000000"), 1700000000.0)

        ts1 = parse_wispr_timestamp("2026-12-09 18:10:00.123 +00:00")
        ts2 = parse_wispr_timestamp("2026-12-09T18:10:00.123Z")
        ts3 = parse_wispr_timestamp("2026-12-09 18:10:00.123000")
        self.assertIsNotNone(ts1)
        self.assertAlmostEqual(ts1, ts2, places=3)
        self.assertAlmostEqual(ts1, ts3, places=3)

        self.assertIsNone(parse_wispr_timestamp(None))
        self.assertIsNone(parse_wispr_timestamp(True))
        self.assertIsNone(parse_wispr_timestamp(""))
        self.assertIsNone(parse_wispr_timestamp("not-a-timestamp"))
        self.assertIsNone(parse_wispr_timestamp(float("nan")))

    def test_wispr_watcher_wal_mode_filtering_and_stat_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "Wispr Flow" / "flow.sqlite"
            now_ts = 1796839800.0  # 2026-12-09 ~18:10 UTC
            conn = _create_wispr_db(
                db_path,
                rows=[
                    (now_ts - 1.0, "com.github.wez.wezterm", "pasted", "old row", "old row", None),
                ],
            )
            try:
                watcher = WisprWatcher()
                self.assertEqual(watcher.init_cursor(db_path), 1)

                # Unchanged stat signature skips opening SQLite completely.
                with mock.patch("panemog.mouse_daemon.sqlite3.connect") as mock_connect:
                    self.assertEqual(
                        watcher.poll_new_dictations(db_path, now=now_ts),
                        [],
                    )
                mock_connect.assert_not_called()

                # Insert new WAL rows: wrong app, empty pastedText, stale timestamp, and 1 valid row.
                conn.executemany(
                    "INSERT INTO History (timestamp, app, status, pastedText, formattedText, transcriptCommand) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (now_ts + 0.1, "com.apple.Safari", "pasted", "ignored safari", "ignored", None),
                        (now_ts + 0.2, "com.github.wez.wezterm", "failed", "   ", "", None),
                        (now_ts - 30.0, "com.github.wez.wezterm", "pasted", "stale row", "stale row", None),
                        (
                            "2026-12-09 18:10:01.000 +00:00",
                            "com.github.wez.wezterm",
                            "pasted",
                            "run the unit tests now",
                            "Run the unit tests now.",
                            None,
                        ),
                    ],
                )
                conn.commit()

                # Compute `now` matching 2026-12-09 18:10:02 UTC
                poll_now = parse_wispr_timestamp("2026-12-09 18:10:02.000 +00:00")
                assert poll_now is not None
                hits = watcher.poll_new_dictations(db_path, now=poll_now)
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["rowid"], 5)
                self.assertEqual(hits[0]["pastedText"], "run the unit tests now")
                self.assertEqual(watcher.last_rowid, 5)

                # Polling again returns empty without opening SQLite.
                with mock.patch("panemog.mouse_daemon.sqlite3.connect") as mock_connect2:
                    self.assertEqual(watcher.poll_new_dictations(db_path, now=poll_now), [])
                mock_connect2.assert_not_called()
            finally:
                conn.close()

            # Missing DB returns empty gracefully.
            missing_watcher = WisprWatcher()
            self.assertEqual(missing_watcher.init_cursor(Path(tmp) / "nope.sqlite"), 0)
            self.assertEqual(missing_watcher.poll_new_dictations(Path(tmp) / "nope.sqlite"), [])


class PastedTailAndDeliverEnterTests(unittest.TestCase):
    def test_screen_contains_pasted_tail_matching(self) -> None:
        self.assertTrue(
            screen_contains_pasted_tail(
                "\x1b[32m> please implement the\n  dark mode toggle\x1b[0m",
                "Please implement the dark mode toggle.",
            )
        )
        self.assertTrue(
            screen_contains_pasted_tail("> fix a bug", "please fix a bug")
        )
        self.assertTrue(
            screen_contains_pasted_tail(
                "> 请帮我检查一下\n这个函数的边界条件测试是否完整",
                "请帮我检查一下这个函数的边界条件测试是否完整",
            )
        )
        self.assertFalse(screen_contains_pasted_tail("> ", "run tests"))
        self.assertFalse(screen_contains_pasted_tail("> hello world", ""))

    def test_deliver_wispr_enter_agent_guard_and_delivery(self) -> None:
        tabs = [{"tab_id": 0, "active": True, "are_floating_panes_visible": False}]

        # Focused plain zsh pane -> MUST reject and never send Enter.
        shell_panes = [
            {
                "id": 2,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_focused": True,
                "terminal_command": "/bin/zsh",
                "tab_id": 0,
            }
        ]
        with (
            mock.patch("panemog.mouse_daemon.time.sleep"),
            mock.patch("panemog.mouse_daemon.list_panes", return_value=shell_panes),
            mock.patch("panemog.mouse_daemon.list_tabs", return_value=tabs),
            mock.patch("panemog.mouse_daemon.list_pane_states", return_value=[]),
            mock.patch("panemog.mouse_daemon.write_bytes") as mock_wb,
        ):
            ok, msg = deliver_wispr_enter("panemog", "ls -la", delay_ms=200)
        self.assertFalse(ok)
        self.assertEqual(msg, "not an agent pane")
        mock_wb.assert_not_called()

        # Focused agent pane -> polls dump_screen until pasted tail appears, then sends byte 13.
        agent_panes = [
            {
                "id": 1,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_focused": True,
                "terminal_command": "mog _pane --agent claude",
                "tab_id": 0,
            }
        ]
        screens = iter(["> ", "> check the auth tests"])
        with (
            mock.patch("panemog.mouse_daemon.time.sleep") as mock_sleep,
            mock.patch("panemog.mouse_daemon.list_panes", return_value=agent_panes),
            mock.patch("panemog.mouse_daemon.list_tabs", return_value=tabs),
            mock.patch(
                "panemog.mouse_daemon.list_pane_states",
                return_value=[{"pane_id": "terminal_1", "agent": "claude"}],
            ),
            mock.patch("panemog.mouse_daemon.dump_screen", side_effect=lambda *a: next(screens, "")) as mock_dump,
            mock.patch("panemog.mouse_daemon.write_bytes", return_value=True) as mock_wb,
        ):
            ok2, pane_id2 = deliver_wispr_enter(
                "panemog",
                "check the auth tests",
                delay_ms=200,
                max_wait_ms=900,
            )
        self.assertTrue(ok2)
        self.assertEqual(pane_id2, "terminal_1")
        self.assertEqual(mock_dump.call_count, 2)
        mock_wb.assert_called_once_with("panemog", "terminal_1", 13)
        self.assertGreaterEqual(mock_sleep.call_count, 1)

        # Deadline expiry bounded cleanly when dump_screen never matches & sleep is mocked.
        with (
            mock.patch("panemog.mouse_daemon.time.sleep"),
            mock.patch("panemog.mouse_daemon.list_panes", return_value=agent_panes),
            mock.patch("panemog.mouse_daemon.list_tabs", return_value=tabs),
            mock.patch("panemog.mouse_daemon.list_pane_states", return_value=[]),
            mock.patch("panemog.mouse_daemon.dump_screen", return_value="> empty") as mock_dump2,
            mock.patch("panemog.mouse_daemon.write_bytes", return_value=True) as mock_wb2,
        ):
            ok3, pane_id3 = deliver_wispr_enter("panemog", "hello world", delay_ms=100, max_wait_ms=300)
        self.assertTrue(ok3)
        self.assertEqual(pane_id3, "terminal_1")
        self.assertLessEqual(mock_dump2.call_count, 10)
        mock_wb2.assert_called_once_with("panemog", "terminal_1", 13)


class MacosHelpersTests(unittest.TestCase):
    def test_get_frontmost_window_if_owner_z_order_and_guards(self) -> None:
        # Skips layer != 0 and hidden 44pt fullscreen titlebar, selects WezTerm when frontmost.
        windows_wez_front = [
            (25, "ControlCenter", (0.0, 0.0, 300.0, 300.0)),
            (0, "WezTerm", (0.0, -44.0, 2560.0, 44.0)),
            (0, "WezTerm", (0.0, 0.0, 2560.0, 1440.0)),
            (0, "Safari", (100.0, 100.0, 1000.0, 800.0)),
        ]
        self.assertEqual(
            _select_frontmost_owner_window(windows_wez_front, "WezTerm"),
            (0.0, 0.0, 2560.0, 1440.0),
        )

        # Pauses immediately when another app is frontmost, even if WezTerm is behind it.
        windows_safari_front = [
            (0, "WezTerm", (0.0, -44.0, 2560.0, 44.0)),
            (0, "Safari", (100.0, 100.0, 1000.0, 800.0)),
            (0, "WezTerm", (0.0, 0.0, 2560.0, 1440.0)),
        ]
        self.assertIsNone(_select_frontmost_owner_window(windows_safari_front, "WezTerm"))

        with mock.patch("panemog.mouse_daemon.sys.platform", "linux"):
            self.assertIsNone(get_frontmost_window_if_owner("WezTerm"))
            self.assertIsNone(get_mouse_location())
            self.assertFalse(is_mouse_button_down(0))

        with (
            mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
            mock.patch(
                "panemog.mouse_daemon._query_macos_cg",
                return_value=((10.0, 20.0), windows_wez_front),
            ),
        ):
            self.assertEqual(
                get_frontmost_window_if_owner("WezTerm"),
                (0.0, 0.0, 2560.0, 1440.0),
            )

        with (
            mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
            mock.patch(
                "panemog.mouse_daemon._query_macos_cg",
                return_value=((10.0, 20.0), windows_safari_front),
            ),
        ):
            self.assertIsNone(get_frontmost_window_if_owner("WezTerm"))

        windows_wez_titled = [
            (25, "ControlCenter", (0.0, 0.0, 300.0, 300.0), ""),
            (0, "WezTerm", (0.0, -44.0, 2560.0, 44.0), ""),
            (0, "WezTerm", (0.0, 0.0, 2560.0, 1440.0), "panemog | 🔵 ● task"),
            (0, "WezTerm", (100.0, 100.0, 1200.0, 900.0), "hermes"),
        ]
        self.assertEqual(
            _select_frontmost_owner_window_info(windows_wez_titled, "WezTerm"),
            ((0.0, 0.0, 2560.0, 1440.0), "panemog | 🔵 ● task"),
        )
        windows_safari_titled = [
            (0, "Safari", (100.0, 100.0, 1000.0, 800.0), "Docs"),
            (0, "WezTerm", (0.0, 0.0, 2560.0, 1440.0), "panemog | tab"),
        ]
        self.assertIsNone(_select_frontmost_owner_window_info(windows_safari_titled, "WezTerm"))

        with (
            mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
            mock.patch(
                "panemog.mouse_daemon._query_macos_cg_detailed",
                return_value=((10.0, 20.0), windows_wez_titled),
            ),
        ):
            self.assertEqual(
                get_frontmost_window_info_if_owner("WezTerm"),
                ((0.0, 0.0, 2560.0, 1440.0), "panemog | 🔵 ● task"),
            )

    def test_mouse_location_and_button_state_mocked_cg(self) -> None:
        fake_cg = mock.MagicMock()
        fake_cf = mock.MagicMock()
        fake_cg.CGEventCreate.return_value = 0x1234
        fake_cg.CGEventGetLocation.return_value = SimpleNamespace(x=412.5, y=288.25)
        fake_cg.CGEventSourceButtonState.side_effect = lambda _state, btn: btn == 3

        def _cdll(path: str):
            return fake_cg if "CoreGraphics" in path else fake_cf

        with (
            mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
            mock.patch("panemog.mouse_daemon.ctypes.CDLL", side_effect=_cdll),
        ):
            self.assertEqual(get_mouse_location(), (412.5, 288.25))
            fake_cf.CFRelease.assert_called_once_with(0x1234)
            self.assertFalse(is_mouse_button_down(0))
            self.assertTrue(is_mouse_button_down(3))

    def test_query_wezterm_active_pane(self) -> None:
        sample = [
            {"pane_id": 0, "is_active": False, "title": "other | zsh"},
            {
                "pane_id": 1,
                "is_active": True,
                "title": "panemog | Tab #1",
                "size": {"cols": 160, "rows": 48, "pixel_width": 1600, "pixel_height": 960, "dpi": 144},
            },
        ]
        ok_res = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(sample), stderr="")
        with (
            mock.patch("panemog.mouse_daemon.shutil.which", return_value="/usr/local/bin/wezterm"),
            mock.patch("panemog.mouse_daemon.subprocess.run", return_value=ok_res) as mock_run,
        ):
            pane = query_wezterm_active_pane()
        self.assertIsNotNone(pane)
        self.assertEqual(pane["pane_id"], 1)
        self.assertEqual(
            mock_run.call_args.args[0],
            ["/usr/local/bin/wezterm", "cli", "list", "--format", "json"],
        )

        with (
            mock.patch("panemog.mouse_daemon.shutil.which", return_value=None),
            mock.patch("panemog.mouse_daemon.os.path.isfile", return_value=False),
        ):
            self.assertIsNone(query_wezterm_active_pane())


class DaemonFlagsLifecycleAndCliTests(unittest.TestCase):
    def test_flags_and_flock_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                cfg = load_config(Path(tmp) / "missing.toml")
                self.assertEqual(load_mouse_flags("sess-a", cfg), (False, False))
                cfg["mouse"]["hover_focus"] = True
                cfg["mouse"]["wispr_auto_enter"] = True
                self.assertEqual(load_mouse_flags("sess-a", cfg), (True, True))

                save_mouse_flags("sess-a", hover_focus=False, cfg=cfg)
                self.assertEqual(load_mouse_flags("sess-a", cfg), (False, True))
                self.assertTrue(mouse_flags_path("sess-a").is_file())

                # Real flock acquisition & probe
                self.assertEqual(_probe_lock("sess-a"), (False, None))
                lock = _acquire_mouse_lock("sess-a")
                self.assertIsNotNone(lock)
                try:
                    self.assertTrue(mouse_lock_path("sess-a").is_file())
                    running, pid = _probe_lock("sess-a")
                    self.assertTrue(running)
                    self.assertEqual(pid, os.getpid())
                    self.assertIsNone(_acquire_mouse_lock("sess-a"))

                    # ensure_mouse_daemon returns True without spawning when lock is held
                    with (
                        mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
                        mock.patch("panemog.mouse_daemon.subprocess.Popen") as mock_popen,
                    ):
                        self.assertTrue(ensure_mouse_daemon("sess-a", cfg=cfg))
                    mock_popen.assert_not_called()
                finally:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                    lock.close()

                # When unlocked, ensure_mouse_daemon spawns detached `_mouse`
                with (
                    mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
                    mock.patch("panemog.mouse_daemon.subprocess.Popen") as mock_popen,
                ):
                    self.assertTrue(ensure_mouse_daemon("sess-a", config_path="/tmp/c.toml", cfg=cfg))
                cmd = mock_popen.call_args.args[0]
                self.assertEqual(cmd[-4:], ["_mouse", "sess-a", "--config", "/tmp/c.toml"])

                # Disabled both flags -> ensure_mouse_daemon returns False
                save_mouse_flags("sess-a", hover_focus=False, wispr_auto_enter=False, cfg=cfg)
                with (
                    mock.patch("panemog.mouse_daemon.sys.platform", "darwin"),
                    mock.patch("panemog.mouse_daemon.subprocess.Popen") as mock_popen2,
                ):
                    self.assertFalse(ensure_mouse_daemon("sess-a", cfg=cfg))
                mock_popen2.assert_not_called()

    def test_stop_mouse_daemon_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                with (
                    mock.patch("panemog.mouse_daemon._probe_lock", side_effect=[(True, 99999), (False, None)]),
                    mock.patch("panemog.mouse_daemon.os.kill") as mock_kill,
                ):
                    self.assertTrue(stop_mouse_daemon("panemog"))
                mock_kill.assert_called_once()

                with mock.patch("panemog.mouse_daemon._probe_lock", return_value=(False, None)):
                    self.assertFalse(stop_mouse_daemon("panemog"))

    def test_run_mouse_daemon_hover_wispr_and_session_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "Wispr Flow" / "flow.sqlite"
            conn = _create_wispr_db(db_path)
            try:
                cfg = load_config(Path(tmp) / "missing.toml")
                cfg["mouse"]["hover_focus"] = True
                cfg["mouse"]["wispr_auto_enter"] = True
                cfg["mouse"]["wispr_db_path"] = str(db_path)
                cfg["mouse"]["hover_dwell_ms"] = 0

                panes = [
                    {
                        "id": 1,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "is_focused": True,
                        "terminal_command": "mog _pane --agent agy",
                        "pane_x": 0,
                        "pane_y": 0,
                        "pane_columns": 80,
                        "pane_rows": 40,
                        "tab_id": 0,
                    },
                    {
                        "id": 2,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "is_focused": False,
                        "terminal_command": "mog _pane --agent claude",
                        "pane_x": 80,
                        "pane_y": 0,
                        "pane_columns": 80,
                        "pane_rows": 40,
                        "tab_id": 0,
                    },
                ]
                tabs = [{"tab_id": 0, "active": True, "are_floating_panes_visible": False}]
                wt_pane = {
                    "is_active": True,
                    "title": "panemog | Tab #1",
                    "size": {"cols": 160, "rows": 40, "pixel_width": 1600, "pixel_height": 800, "dpi": 72},
                }

                focus_calls: list[tuple[str, str]] = []
                wispr_calls: list[tuple[str, str]] = []

                def _fake_sleep(_sec: float) -> None:
                    if not wispr_calls:
                        conn.execute(
                            "INSERT INTO History (timestamp, app, status, pastedText, formattedText, transcriptCommand) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                9999999999.0,
                                "com.github.wez.wezterm",
                                "pasted",
                                "run tests now",
                                "Run tests now.",
                                None,
                            ),
                        )
                        conn.commit()

                with (
                    mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False),
                    mock.patch("panemog.mouse_daemon.get_frontmost_window_if_owner", return_value=(0.0, 0.0, 1600.0, 800.0)),
                    mock.patch("panemog.mouse_daemon.get_mouse_location", return_value=(1000.0, 100.0)),
                    mock.patch("panemog.mouse_daemon.is_mouse_button_down", return_value=False),
                    mock.patch("panemog.mouse_daemon.query_wezterm_active_pane", return_value=wt_pane),
                    mock.patch("panemog.mouse_daemon.list_panes", return_value=panes),
                    mock.patch("panemog.mouse_daemon.list_tabs", return_value=tabs),
                    mock.patch("panemog.mouse_daemon.list_pane_states", return_value=[]),
                    mock.patch("panemog.mouse_daemon.list_sessions", return_value=[("panemog", False)]),
                    mock.patch(
                        "panemog.mouse_daemon.focus_pane_id",
                        side_effect=lambda s, p: focus_calls.append((s, p)) or True,
                    ),
                    mock.patch(
                        "panemog.mouse_daemon.deliver_wispr_enter",
                        side_effect=lambda s, txt, **_kw: wispr_calls.append((s, txt)) or (True, "terminal_2"),
                    ),
                    mock.patch("panemog.mouse_daemon.time.sleep", side_effect=_fake_sleep),
                ):
                    rc = run_mouse_daemon("panemog", cfg, max_iterations=2)

                self.assertEqual(rc, 0)
                self.assertEqual(focus_calls, [("panemog", "terminal_2")])
                self.assertEqual(wispr_calls, [("panemog", "run tests now")])

                # Session disappearance stops daemon cleanly after 3 consecutive misses.
                with (
                    mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False),
                    mock.patch("panemog.mouse_daemon.get_frontmost_window_if_owner", return_value=None),
                    mock.patch("panemog.mouse_daemon.list_sessions", return_value=[]),
                    mock.patch("panemog.mouse_daemon.time.sleep"),
                ):
                    rc_gone = run_mouse_daemon(
                        "panemog",
                        cfg,
                        max_iterations=10,
                        session_check_interval=0.0,
                    )
                self.assertEqual(rc_gone, 0)
            finally:
                conn.close()

    def test_cli_mouse_commands_and_doctor_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "mouse-on.toml"
            cfg_file.write_text(
                "[mouse]\nhover_focus = true\nwispr_auto_enter = true\n", encoding="utf-8"
            )
            env = {"PANEMOG_STATE_DIR": tmp}
            with ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
                stack.enter_context(mock.patch("panemog.mouse_daemon.sys.platform", "darwin"))
                mock_ensure = stack.enter_context(
                    mock.patch("panemog.mouse_daemon.ensure_mouse_daemon", return_value=True)
                )
                mock_stop = stack.enter_context(
                    mock.patch("panemog.mouse_daemon.stop_mouse_daemon", return_value=True)
                )

                # status --json
                out_status = io.StringIO()
                with redirect_stdout(out_status):
                    rc = main(["mouse", "status", "-s", "work", "--json", "--config", str(cfg_file)])
                self.assertEqual(rc, 0)
                st = json.loads(out_status.getvalue())
                self.assertEqual(st["session"], "work")
                self.assertFalse(st["running"])
                self.assertTrue(st["hover_focus"])
                self.assertTrue(st["wispr_auto_enter"])

                # hover-off preserves wispr_auto_enter=True
                out_ho = io.StringIO()
                with redirect_stdout(out_ho):
                    rc = main(["mouse", "hover-off", "-s", "work", "--json", "--config", str(cfg_file)])
                self.assertEqual(rc, 0)
                ho = json.loads(out_ho.getvalue())
                self.assertFalse(ho["hover_focus"])
                self.assertTrue(ho["wispr_auto_enter"])

                # wispr-on ensures daemon starts
                out_wo = io.StringIO()
                with redirect_stdout(out_wo):
                    rc = main(["mouse", "wispr-on", "-s", "work", "--json", "--config", str(cfg_file)])
                self.assertEqual(rc, 0)
                mock_ensure.assert_called()

                # off disables both & stops daemon
                out_off = io.StringIO()
                with redirect_stdout(out_off):
                    rc = main(["mouse", "off", "-s", "work", "--json", "--config", str(cfg_file)])
                self.assertEqual(rc, 0)
                off_payload = json.loads(out_off.getvalue())
                self.assertFalse(off_payload["hover_focus"])
                self.assertFalse(off_payload["wispr_auto_enter"])
                mock_stop.assert_called_once_with("work")

                # start fails cleanly when both flags disabled
                err_start = io.StringIO()
                with redirect_stderr(err_start):
                    rc_fail = main(["mouse", "start", "-s", "work", "--config", str(cfg_file)])
                self.assertEqual(rc_fail, 1)

                # on enables both and starts daemon
                with redirect_stdout(io.StringIO()):
                    rc_on = main(["mouse", "on", "-s", "work", "--config", str(cfg_file)])
                self.assertEqual(rc_on, 0)
                self.assertEqual(load_mouse_flags("work"), (True, True))

                # stop & start
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["mouse", "stop", "-s", "work", "--config", str(cfg_file)]), 0)
                    self.assertEqual(main(["mouse", "start", "-s", "work", "--config", str(cfg_file)]), 0)

                # _mouse hidden subcommand
                with mock.patch("panemog.mouse_daemon.run_mouse_daemon", return_value=0) as mock_run_d:
                    self.assertEqual(main(["_mouse", "work", "--config", str(cfg_file)]), 0)
                mock_run_d.assert_called_once()

                # doctor mouse check: warn when stopped -> ok when fix=True -> ok disabled when flags off
                cfg = load_config(cfg_file)
                with (
                    mock.patch("panemog.doctor.sys.platform", "darwin"),
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                    mock.patch("panemog.doctor.ensure_mouse_daemon", return_value=True) as mock_doc_fix,
                ):
                    rep_warn = run_doctor(cfg, "work", fix=False, config_override=str(cfg_file))
                    mouse_warn = {c["name"]: c for c in rep_warn["checks"]}["mouse"]
                    self.assertEqual(mouse_warn["status"], "warn")
                    self.assertIn("mog mouse start", mouse_warn["detail"])

                    rep_fix = run_doctor(cfg, "work", fix=True, config_override=str(cfg_file))
                    mouse_fix = {c["name"]: c for c in rep_fix["checks"]}["mouse"]
                    self.assertEqual(mouse_fix["status"], "ok")
                    mock_doc_fix.assert_called_once()

                    save_mouse_flags("work", hover_focus=False, wispr_auto_enter=False, cfg=cfg)
                    rep_off = run_doctor(cfg, "work", fix=False, config_override=str(cfg_file))
                    mouse_off = {c["name"]: c for c in rep_off["checks"]}["mouse"]
                    self.assertEqual(mouse_off["status"], "ok")
                    self.assertIn("disabled", mouse_off["detail"].lower())

                # _cmd_launch invokes ensure_mouse_daemon for both new session and attach
                with (
                    mock.patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    mock.patch("panemog.cli.list_sessions", side_effect=[[], [("work", False)]]),
                    mock.patch("panemog.cli.should_play_splash", return_value=False),
                    mock.patch("panemog.cli.ensure_mouse_daemon") as mock_launch_mouse,
                    mock.patch(
                        "panemog.onboard.recommended_rows_for_config",
                        return_value=([["claude"]], ["claude"]),
                    ),
                    mock.patch("os.execvp"),
                ):
                    main(["launch", "-s", "work", "--no-splash", "--config", str(cfg_file)])
                    main(["launch", "-s", "work", "--no-splash", "--config", str(cfg_file)])
                self.assertEqual(mock_launch_mouse.call_count, 2)

    def test_hover_focus_tags_done_flash_and_click_acknowledges_and_already_focused(self) -> None:
        from panemog.mouse_daemon import _acknowledge_pane_click, _mark_hover_focus
        from panemog.state import load_pane_state, save_pane_state
        from panemog.zellij import focus_pane_id

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(Path(tmp) / "missing.toml")
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state(
                    "panemog",
                    "3",
                    {
                        "pane_id": "3",
                        "session": "panemog",
                        "agent": "claude",
                        "status": "idle",
                        "title": "ready job",
                        "flash_token": "tok-3",
                        "flash_mode": "done",
                    },
                )
                _mark_hover_focus("panemog", "3")
                st = load_pane_state("panemog", "3")
                self.assertEqual(st.get("focus_source"), "hover")

                with (
                    mock.patch("panemog.mouse_daemon.apply_attention_visual", return_value=True) as mock_vis,
                    mock.patch("panemog.mouse_daemon.rename_pane", return_value=True) as mock_ren,
                ):
                    self.assertTrue(_acknowledge_pane_click("panemog", "3", cfg))
                    self.assertFalse(_acknowledge_pane_click("panemog", "3", cfg))

                mock_vis.assert_called_once_with(
                    cfg,
                    "panemog",
                    "3",
                    "done",
                    active=False,
                    agent_name="claude",
                    status="idle",
                )
                mock_ren.assert_called_once()
                st_after = load_pane_state("panemog", "3")
                self.assertNotIn("flash_token", st_after)
                self.assertNotIn("flash_mode", st_after)
                self.assertNotIn("focus_source", st_after)

        # focus_pane_id treats Zellij's "already focused" rc=2 as benign True
        fake_res = mock.Mock(returncode=2, stderr="Pane Terminal(3) is already focused")
        with (
            mock.patch("panemog.zellij._base_cmd", return_value=["zellij", "--session", "panemog"]),
            mock.patch("panemog.zellij.subprocess.run", return_value=fake_res),
        ):
            self.assertTrue(focus_pane_id("panemog", "terminal_3"))

    def test_fast_trackpad_tap_via_click_counter_and_ignores_background_clicks(self) -> None:
        from panemog.mouse_daemon import run_mouse_daemon

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(Path(tmp) / "missing.toml")
            cfg["mouse"]["hover_focus"] = True
            cfg["mouse"]["wispr_auto_enter"] = False
            cfg["mouse"]["hover_dwell_ms"] = 120
            panes = [
                {
                    "id": 1,
                    "is_plugin": False,
                    "is_floating": False,
                    "is_suppressed": False,
                    "is_focused": True,
                    "terminal_command": "mog _pane --agent agy",
                    "pane_x": 0,
                    "pane_y": 0,
                    "pane_columns": 80,
                    "pane_rows": 40,
                    "tab_id": 0,
                },
            ]
            tabs = [{"tab_id": 0, "active": True, "are_floating_panes_visible": False}]
            wt_pane = {
                "is_active": True,
                "title": "panemog | Tab #1",
                "size": {"cols": 80, "rows": 40, "pixel_width": 800, "pixel_height": 800, "dpi": 72},
            }
            # Sequence:
            # iter 0: initial click count=10 (WezTerm not frontmost -> synced)
            # iter 1: another app frontmost, click count increments to 11 (must NOT clear!)
            # iter 2: WezTerm frontmost again, click count=11 (no clear!)
            # iter 3: WezTerm frontmost, fast trackpad tap increments click count 11->12 even while left_down=False (clears!)
            front_seq = [None, None, (0.0, 0.0, 800.0, 800.0), (0.0, 0.0, 800.0, 800.0)]
            click_seq = [10, 11, 11, 12]

            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False),
                mock.patch("panemog.mouse_daemon.get_frontmost_window_if_owner", side_effect=front_seq),
                mock.patch("panemog.mouse_daemon.get_left_click_count", side_effect=[10] + click_seq),
                mock.patch("panemog.mouse_daemon.get_mouse_location", return_value=(100.0, 100.0)),
                mock.patch("panemog.mouse_daemon.query_wezterm_active_pane", return_value=wt_pane),
                mock.patch("panemog.mouse_daemon.list_panes", return_value=panes),
                mock.patch("panemog.mouse_daemon.list_tabs", return_value=tabs),
                mock.patch("panemog.mouse_daemon.list_pane_states", return_value=[]),
                mock.patch("panemog.mouse_daemon.is_mouse_button_down", return_value=False),
                mock.patch("panemog.mouse_daemon._acknowledge_pane_click", return_value=True) as mock_ack,
                mock.patch("panemog.mouse_daemon.time.sleep"),
            ):
                rc = run_mouse_daemon("panemog", cfg, max_iterations=4)

            self.assertEqual(rc, 0)
            mock_ack.assert_called_once_with("panemog", "1", cfg)

    def test_cli_new_flag_picks_next_session_and_guards_nested_same_session(self) -> None:
        from panemog.cli import _next_available_session_name, main

        self.assertEqual(_next_available_session_name("panemog", {}), "panemog")
        self.assertEqual(_next_available_session_name("panemog", {"panemog": False}), "panemog-2")
        self.assertEqual(
            _next_available_session_name("panemog", {"panemog": False, "panemog-2": True, "panemog-3": False}),
            "panemog-4",
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "c.toml"
            cfg_file.write_text('[grid]\nrows = [["claude"]]\n', encoding="utf-8")
            with (
                mock.patch.dict(
                    os.environ,
                    {"PANEMOG_STATE_DIR": tmp, "ZELLIJ_SESSION_NAME": "panemog"},
                    clear=False,
                ),
                mock.patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                mock.patch("panemog.cli.list_sessions", return_value=[("panemog", False)]),
                mock.patch("panemog.cli.should_play_splash", return_value=False),
                mock.patch("panemog.cli.ensure_mouse_daemon"),
                mock.patch("os.execvp") as mock_exec,
            ):
                # Without --new inside active 'panemog' session -> cleanly refuses nested attach
                err_buf = io.StringIO()
                with mock.patch("sys.stderr", err_buf):
                    rc_nested = main(["--config", str(cfg_file)])
                self.assertEqual(rc_nested, 1)
                self.assertIn("--new", err_buf.getvalue())
                mock_exec.assert_not_called()

                # With --new -> launches independent panemog-2 session
                rc_new = main(["--new", "--no-splash", "--config", str(cfg_file)])
                self.assertEqual(rc_new, 0)
                exec_args = mock_exec.call_args[0][1]
                self.assertIn("--new-session-with-layout", exec_args)
                self.assertEqual(exec_args[-2:], ["--session", "panemog-2"])


class FocusDisambiguationAndHoverDedupTests(unittest.TestCase):
    def test_focused_client_pane_id_parses_list_clients(self) -> None:
        from panemog.zellij import focused_client_pane_id

        stdout = (
            "CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND\n"
            "1         terminal_16    /bin/zsh\n"
        )
        ok_res = mock.Mock(returncode=0, stdout=stdout, stderr="")
        with (
            mock.patch("panemog.zellij._base_cmd", return_value=["zellij", "--session", "panemog"]),
            mock.patch("panemog.zellij.subprocess.run", return_value=ok_res),
        ):
            self.assertEqual(focused_client_pane_id("panemog"), "16")

        fail_res = mock.Mock(returncode=1, stdout="", stderr="err")
        with (
            mock.patch("panemog.zellij._base_cmd", return_value=["zellij", "--session", "panemog"]),
            mock.patch("panemog.zellij.subprocess.run", return_value=fail_res),
        ):
            self.assertIsNone(focused_client_pane_id("panemog"))

    def test_find_focused_tiled_pane_ignores_hidden_floating_and_disambiguates_duplicates(self) -> None:
        from panemog.mouse_daemon import _find_focused_tiled_pane

        panes = [
            {"id": 0, "is_plugin": False, "is_floating": False, "is_suppressed": False, "is_focused": True, "tab_id": 0},
            {"id": 6, "is_plugin": False, "is_floating": True, "is_suppressed": False, "is_focused": True, "tab_id": 0},
            {"id": 16, "is_plugin": False, "is_floating": False, "is_suppressed": False, "is_focused": True, "tab_id": 0},
        ]
        tabs_hidden_float = [{"tab_id": 0, "active": True, "are_floating_panes_visible": False}]
        tabs_visible_float = [{"tab_id": 0, "active": True, "are_floating_panes_visible": True}]

        # Visible floating pane still suppresses tiled focus detection.
        self.assertIsNone(_find_focused_tiled_pane(panes, tabs_visible_float, client_pane_id="16"))

        # Hidden floating pane with stale is_focused=True is ignored; client_pane_id wins over duplicate 0/16.
        focused = _find_focused_tiled_pane(panes, tabs_hidden_float, client_pane_id="16")
        self.assertIsNotNone(focused)
        self.assertEqual(focused["id"], 16)

        # preferred_pane_id fallback works when client_pane_id is unavailable.
        focused_pref = _find_focused_tiled_pane(panes, tabs_hidden_float, preferred_pane_id="16")
        self.assertIsNotNone(focused_pref)
        self.assertEqual(focused_pref["id"], 16)

    def test_run_mouse_daemon_hover_tick_fires_once_per_pane_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(Path(tmp) / "missing.toml")
            cfg["mouse"]["hover_focus"] = True
            cfg["mouse"]["wispr_auto_enter"] = False
            cfg["mouse"]["hover_dwell_ms"] = 0
            cfg["sound"]["enabled"] = True
            cfg["sound"]["hover_ticks"] = True

            # Pane 0 (left) and Pane 16 (right) both report is_focused=True; Pane 6 is a hidden floating pane.
            def _make_panes():
                return [
                    {
                        "id": 0,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "is_focused": True,
                        "terminal_command": "mog _pane --agent agy",
                        "pane_x": 0,
                        "pane_y": 0,
                        "pane_columns": 80,
                        "pane_rows": 40,
                        "tab_id": 0,
                    },
                    {
                        "id": 6,
                        "is_plugin": False,
                        "is_floating": True,
                        "is_suppressed": False,
                        "is_focused": True,
                        "terminal_command": "/bin/zsh",
                        "pane_x": 10,
                        "pane_y": 10,
                        "pane_columns": 60,
                        "pane_rows": 20,
                        "tab_id": 0,
                    },
                    {
                        "id": 16,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "is_focused": True,
                        "terminal_command": "mog _pane --agent claude",
                        "pane_x": 80,
                        "pane_y": 0,
                        "pane_columns": 80,
                        "pane_rows": 40,
                        "tab_id": 0,
                    },
                ]

            tabs = [{"tab_id": 0, "active": True, "are_floating_panes_visible": False}]
            wt_pane = {
                "is_active": True,
                "title": "panemog | Tab #1",
                "size": {"cols": 160, "rows": 40, "pixel_width": 1600, "pixel_height": 800, "dpi": 72},
            }

            # Move continuously in pane 0 (iters 0-2), move to pane 16 & keep moving (iters 3-6),
            # then switch back to pane 0 (iter 7) and keep moving in pane 0 (iter 8).
            mouse_seq = [
                (100.0, 100.0),
                (140.0, 110.0),
                (180.0, 120.0),
                (1000.0, 100.0),
                (1050.0, 120.0),
                (1100.0, 130.0),
                (1150.0, 140.0),
                (100.0, 100.0),
                (140.0, 110.0),
            ]
            # Advance monotonic clock cleanly past 0.4s list_panes & 0.6s grace thresholds.
            mono_seq = [10.0 + i * 0.5 for i in range(40)]
            client_focus = ["0"]

            def _focus_side_effect(_sess: str, term_id: str) -> bool:
                client_focus[0] = term_id.removeprefix("terminal_")
                return True

            hover_calls: list[tuple[str, int | None]] = []

            def _play_side_effect(cue: str, _cfg=None, *, slot=None, **_kw):
                hover_calls.append((cue, slot))
                return True

            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False),
                mock.patch("panemog.mouse_daemon.get_frontmost_window_if_owner", return_value=(0.0, 0.0, 1600.0, 800.0)),
                mock.patch("panemog.mouse_daemon.get_mouse_location", side_effect=mouse_seq),
                mock.patch("panemog.mouse_daemon.is_mouse_button_down", return_value=False),
                mock.patch("panemog.mouse_daemon.get_left_click_count", return_value=0),
                mock.patch("panemog.mouse_daemon.query_wezterm_active_pane", return_value=wt_pane),
                mock.patch("panemog.mouse_daemon.list_panes", side_effect=lambda _s: _make_panes()),
                mock.patch("panemog.mouse_daemon.list_tabs", return_value=tabs),
                mock.patch("panemog.mouse_daemon.list_pane_states", return_value=[]),
                mock.patch("panemog.mouse_daemon.focused_client_pane_id", side_effect=lambda _s: client_focus[0]),
                mock.patch("panemog.mouse_daemon.list_sessions", return_value=[("panemog", False)]),
                mock.patch("panemog.mouse_daemon.focus_pane_id", side_effect=_focus_side_effect) as mock_focus,
                mock.patch("panemog.atari_sfx.play_cue", side_effect=_play_side_effect),
                mock.patch("panemog.mouse_daemon.time.monotonic", side_effect=mono_seq),
                mock.patch("panemog.mouse_daemon.time.sleep"),
            ):
                rc = run_mouse_daemon("panemog", cfg, max_iterations=len(mouse_seq))

            self.assertEqual(rc, 0)
            self.assertEqual(
                mock_focus.call_args_list,
                [
                    mock.call("panemog", "terminal_16"),
                    mock.call("panemog", "terminal_0"),
                ],
            )
            self.assertEqual(hover_calls, [("hover", 2), ("hover", 1)])

    def test_eye_focus_active_pauses_hover_and_extra_button_but_keeps_wispr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "Wispr Flow" / "flow.sqlite"
            conn = _create_wispr_db(db_path)
            try:
                cfg = load_config(Path(tmp) / "missing.toml")
                cfg["mouse"]["hover_focus"] = True
                cfg["mouse"]["wispr_auto_enter"] = True
                cfg["mouse"]["wispr_db_path"] = str(db_path)
                cfg["mouse"]["hover_dwell_ms"] = 0

                with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                    # 1. is_eye_focus_active requires BOTH mode=="focus" AND a live eye daemon lock.
                    self.assertFalse(is_eye_focus_active("panemog"))
                    eye_path = Path(tmp) / "pet" / "panemog.eye.json"
                    eye_path.parent.mkdir(parents=True, exist_ok=True)
                    eye_path.write_text(json.dumps({"mode": "focus"}), encoding="utf-8")
                    self.assertFalse(is_eye_focus_active("panemog"))  # eye daemon not running

                    pet_lock_path = Path(tmp) / "eye-panemog.lock"
                    pet_lock = pet_lock_path.open("a+", encoding="utf-8")
                    try:
                        fcntl.flock(pet_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self.assertTrue(is_eye_focus_active("panemog"))

                        # Non-focus eye modes (eyes/follow/off) must NOT pause mouse hover/side-button focus.
                        for other_mode in ("eyes", "follow", "off"):
                            eye_path.write_text(json.dumps({"mode": other_mode}), encoding="utf-8")
                            self.assertFalse(is_eye_focus_active("panemog"))

                        eye_path.write_text(json.dumps({"mode": "focus"}), encoding="utf-8")
                        self.assertTrue(is_eye_focus_active("panemog"))

                        # 2. While eye focus is active, holding extra mouse button (e.g. MX Master side
                        # button for Wispr Flow) over another pane must NOT steal focus, while Wispr
                        # auto-enter still delivers cleanly.
                        focus_calls: list[tuple[str, str]] = []
                        wispr_calls: list[tuple[str, str]] = []

                        def _fake_sleep(_sec: float) -> None:
                            if not wispr_calls:
                                conn.execute(
                                    "INSERT INTO History (timestamp, app, status, pastedText, formattedText, transcriptCommand) "
                                    "VALUES (?, ?, ?, ?, ?, ?)",
                                    (time.time(), DEFAULT_WISPR_APP_BUNDLE, "formatted", "eye dictated prompt", "", ""),
                                )
                                conn.commit()

                        with (
                            mock.patch("panemog.mouse_daemon.get_frontmost_window_if_owner", return_value=(0.0, 0.0, 1200.0, 800.0)),
                            mock.patch("panemog.mouse_daemon.get_mouse_location", return_value=(900.0, 400.0)),
                            mock.patch("panemog.mouse_daemon.is_mouse_button_down", side_effect=lambda b: b == 3),
                            mock.patch("panemog.mouse_daemon.get_left_click_count", return_value=0),
                            mock.patch("panemog.mouse_daemon.list_sessions", return_value=[("panemog", False)]),
                            mock.patch(
                                "panemog.mouse_daemon.focus_pane_id",
                                side_effect=lambda s, p: focus_calls.append((s, p)) or True,
                            ),
                            mock.patch(
                                "panemog.mouse_daemon.deliver_wispr_enter",
                                side_effect=lambda s, txt, **_kw: wispr_calls.append((s, txt)) or (True, "terminal_1"),
                            ),
                            mock.patch("panemog.mouse_daemon.time.sleep", side_effect=_fake_sleep),
                        ):
                            rc = run_mouse_daemon("panemog", cfg, max_iterations=2)

                        self.assertEqual(rc, 0)
                        self.assertEqual(focus_calls, [])
                        self.assertEqual(wispr_calls, [("panemog", "eye dictated prompt")])
                    finally:
                        fcntl.flock(pet_lock.fileno(), fcntl.LOCK_UN)
                        pet_lock.close()
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
