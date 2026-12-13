import argparse
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from panemog.config import load_config
from panemog.snapshots import (
    build_restore_kdl,
    capture_snapshot,
    checkpoint_session,
    cmd_restore,
    cmd_save,
    list_snapshots,
    load_snapshot,
    snapshots_dir,
)
from panemog.state import save_pane_state


def _cfg() -> dict:
    return load_config(Path("/nonexistent/panemog-config.toml"))


class SnapshotsDirTests(unittest.TestCase):
    def test_snapshots_dir_sanitizes_session_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                self.assertEqual(
                    snapshots_dir("work-1"),
                    Path(tmp) / "snapshots" / "work-1",
                )
                self.assertEqual(
                    snapshots_dir("../bad/sess"),
                    Path(tmp) / "snapshots" / "..badsess",
                )
                self.assertEqual(
                    snapshots_dir(".."),
                    Path(tmp) / "snapshots" / "default",
                )
                self.assertEqual(
                    snapshots_dir(""),
                    Path(tmp) / "snapshots" / "default",
                )


class CaptureAndRetentionTests(unittest.TestCase):
    def test_capture_snapshot_collects_panes_state_and_row_grouping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                save_pane_state(
                    "work",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "claude",
                        "cwd": "/tmp/repo-a",
                        "session_id": "cl-111",
                        "title": "fix auth",
                        "status": "working",
                        "title_locked": True,
                    },
                )
                save_pane_state(
                    "work",
                    "3",
                    {
                        "pane_id": "3",
                        "agent": "codex",
                        "cwd": "/tmp/repo-c",
                        "session_id": "cx-333",
                        "title": "write tests",
                        "status": "idle",
                    },
                )

                panes = [
                    # Ignored: plugin, floating, suppressed, other tab
                    {
                        "id": 90,
                        "is_plugin": True,
                        "is_floating": False,
                        "is_suppressed": False,
                        "pane_x": 0,
                        "pane_y": 80,
                        "tab_id": 0,
                    },
                    {
                        "id": 91,
                        "is_plugin": False,
                        "is_floating": True,
                        "is_suppressed": False,
                        "pane_x": 10,
                        "pane_y": 10,
                        "tab_id": 0,
                    },
                    {
                        "id": 92,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": True,
                        "pane_x": 0,
                        "pane_y": 0,
                        "tab_id": 0,
                    },
                    {
                        "id": 93,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "pane_x": 0,
                        "pane_y": 0,
                        "tab_id": 1,
                    },
                    # Intentionally unsorted active-tab panes
                    {
                        "id": 2,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "pane_x": 100,
                        "pane_y": 0,
                        "title": "🔵 ○ new session",
                        "terminal_command": "/usr/local/bin/mog _pane --agent agy --slot 2 --cwd /tmp/My Project",
                        "tab_id": 0,
                    },
                    {
                        "id": 3,
                        "is_plugin": False,
                        "is_floating": False,
                        "is_suppressed": False,
                        "pane_x": 0,
                        "pane_y": 40,
                        "terminal_command": None,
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
                        "terminal_command": "/usr/local/bin/mog _pane --agent claude --slot 1 --cwd /tmp/ignored",
                        "tab_id": 0,
                    },
                ]

                with patch("panemog.snapshots.list_panes", return_value=panes):
                    snap = capture_snapshot("work", _cfg(), now=1700000000.0)

                self.assertEqual(snap["session"], "work")
                self.assertEqual(snap["pane_count"], 3)
                self.assertEqual(snap["row_count"], 2)
                self.assertEqual(len(snap["rows"]), 2)
                self.assertEqual(len(snap["rows"][0]), 2)
                self.assertEqual(len(snap["rows"][1]), 1)

                p0, p1, p2 = snap["panes"]
                self.assertEqual(p0["pane_id"], "1")
                self.assertEqual(p0["agent"], "claude")
                self.assertEqual(p0["cwd"], "/tmp/repo-a")
                self.assertEqual(p0["session_id"], "cl-111")
                self.assertEqual(p0["title"], "fix auth")
                self.assertEqual(p0["status"], "working")
                self.assertTrue(p0["title_locked"])
                self.assertTrue(p0["is_focused"])
                self.assertEqual((p0["row"], p0["col"]), (0, 0))

                self.assertEqual(p1["pane_id"], "2")
                self.assertEqual(p1["agent"], "agy")
                self.assertEqual(p1["cwd"], "/tmp/My Project")
                self.assertEqual(p1["session_id"], "")
                self.assertEqual((p1["row"], p1["col"]), (0, 1))

                self.assertEqual(p2["pane_id"], "3")
                self.assertEqual(p2["agent"], "codex")
                self.assertEqual(p2["cwd"], "/tmp/repo-c")
                self.assertEqual(p2["session_id"], "cx-333")
                self.assertEqual(p2["status"], "idle")
                self.assertEqual((p2["row"], p2["col"]), (1, 0))

                loaded = load_snapshot("work")
                self.assertEqual(loaded, snap)
                snap_files = list(snapshots_dir("work").iterdir())
                self.assertFalse(any(p.name.startswith(".tmp-") for p in snap_files))

    def test_rolling_10_snapshot_retention_and_same_timestamp_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                panes = [
                    {
                        "id": 1,
                        "is_plugin": False,
                        "pane_x": 0,
                        "pane_y": 0,
                        "terminal_command": "mog _pane --agent claude --slot 1 --cwd /tmp/a",
                    }
                ]
                captured_ids: list[str] = []
                with patch("panemog.snapshots.list_panes", return_value=panes):
                    for i in range(15):
                        save_pane_state(
                            "roll",
                            "terminal_1",
                            {
                                "pane_id": "terminal_1",
                                "agent": "claude",
                                "cwd": "/tmp/a",
                                "session_id": f"sid-{i}",
                                "title": f"step {i}",
                                "status": "idle",
                            },
                        )
                        # Constant timestamp verifies sequence disambiguation & eviction order.
                        snap = capture_snapshot("roll", _cfg(), now=1700000100.0)
                        captured_ids.append(snap["id"])

                d = snapshots_dir("roll")
                all_json = sorted(p.name for p in d.glob("*.json"))
                self.assertEqual(len(all_json), 11)  # 10 history + latest.json
                self.assertIn("latest.json", all_json)

                listed = list_snapshots("roll")
                self.assertEqual(len(listed), 10)
                self.assertEqual([s["id"] for s in listed], list(reversed(captured_ids[5:])))

                latest = load_snapshot("roll", "latest")
                self.assertIsNotNone(latest)
                self.assertEqual(latest["id"], captured_ids[-1])
                self.assertEqual(latest["panes"][0]["session_id"], "sid-14")

                # Evicted snapshots return None; retained snapshots load by ID or filename.
                self.assertIsNone(load_snapshot("roll", captured_ids[0]))
                self.assertIsNone(load_snapshot("roll", captured_ids[4]))
                mid = load_snapshot("roll", captured_ids[5])
                self.assertIsNotNone(mid)
                self.assertEqual(mid["panes"][0]["session_id"], "sid-5")
                by_filename = load_snapshot("roll", f"{captured_ids[7]}.json")
                self.assertIsNotNone(by_filename)
                self.assertEqual(by_filename["panes"][0]["session_id"], "sid-7")

    def test_empty_panes_does_not_clobber_existing_latest_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                panes = [
                    {
                        "id": 1,
                        "is_plugin": False,
                        "pane_x": 0,
                        "pane_y": 0,
                        "terminal_command": "mog _pane --agent claude --slot 1 --cwd /tmp/a",
                    }
                ]
                with patch("panemog.snapshots.list_panes", return_value=panes):
                    first = capture_snapshot("keep", _cfg(), now=1000.0)

                with patch(
                    "panemog.snapshots.list_panes",
                    return_value=[{"id": 99, "is_plugin": True}],
                ):
                    empty = capture_snapshot("keep", _cfg(), now=1060.0)

                self.assertEqual(empty["panes"], [])
                self.assertEqual(empty["rows"], [])
                self.assertEqual(load_snapshot("keep"), first)
                self.assertEqual(len(list_snapshots("keep")), 1)


class CheckpointAndLoadEdgeTests(unittest.TestCase):
    def test_checkpoint_session_throttling_and_empty_pane_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                cfg = _cfg()
                panes = [
                    {
                        "id": 1,
                        "is_plugin": False,
                        "pane_x": 0,
                        "pane_y": 0,
                        "terminal_command": "mog _pane --agent claude --slot 1 --cwd /tmp/p1",
                    }
                ]

                # No live panes -> returns False without writing.
                with patch("panemog.snapshots.list_panes", return_value=[]):
                    self.assertFalse(checkpoint_session("panemog", cfg, min_interval=60.0, now=1000.0))
                self.assertIsNone(load_snapshot("panemog"))

                # First checkpoint with live panes -> True.
                with patch("panemog.snapshots.list_panes", return_value=panes) as mock_lp:
                    self.assertTrue(checkpoint_session("panemog", cfg, min_interval=60.0, now=1000.0))
                    self.assertEqual(mock_lp.call_count, 1)

                # Within min_interval -> skipped without even querying list_panes.
                with patch("panemog.snapshots.list_panes", side_effect=AssertionError("should not query")):
                    self.assertFalse(checkpoint_session("panemog", cfg, min_interval=60.0, now=1030.0))
                    self.assertFalse(checkpoint_session("panemog", cfg, min_interval=60.0, now=1059.9))

                # At interval boundary -> captures new checkpoint.
                with patch("panemog.snapshots.list_panes", return_value=panes) as mock_lp:
                    self.assertTrue(checkpoint_session("panemog", cfg, min_interval=60.0, now=1060.0))
                    self.assertEqual(mock_lp.call_count, 1)

                # RuntimeError from missing zellij binary is swallowed safely.
                with patch(
                    "panemog.snapshots.list_panes",
                    side_effect=RuntimeError("zellij binary not found"),
                ):
                    self.assertFalse(checkpoint_session("panemog", cfg, min_interval=60.0, now=2000.0))

    def test_load_and_list_missing_corrupt_and_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                self.assertIsNone(load_snapshot("missing"))
                self.assertEqual(list_snapshots("missing"), [])

                d = snapshots_dir("corrupt")
                d.mkdir(parents=True, exist_ok=True)
                (d / "latest.json").write_text("{bad json", encoding="utf-8")
                (d / "20260101T000000-000000-0000.json").write_text("not-json", encoding="utf-8")
                (d / "20260101T000001-000000-0000.json").write_text(
                    json.dumps({"session": "corrupt", "timestamp": 100.0, "panes": [], "rows": []}),
                    encoding="utf-8",
                )

                self.assertIsNone(load_snapshot("corrupt", "latest"))
                self.assertIsNone(load_snapshot("corrupt", "../etc/passwd"))
                self.assertIsNone(load_snapshot("corrupt", "does-not-exist"))

                snaps = list_snapshots("corrupt")
                self.assertEqual(len(snaps), 1)
                self.assertEqual(snaps[0]["id"], "20260101T000001-000000-0000")

                # When latest.json is absent, load_snapshot falls back to newest valid history.
                (d / "latest.json").unlink()
                fallback = load_snapshot("corrupt", "latest")
                self.assertIsNotNone(fallback)
                self.assertEqual(fallback["id"], "20260101T000001-000000-0000")


class BuildRestoreKdlTests(unittest.TestCase):
    def test_multi_cwd_resume_and_clean_fallback_kdl(self) -> None:
        cfg = _cfg()
        snapshot = {
            "session": "work",
            "rows": [
                [
                    {
                        "pane_id": "1",
                        "agent": "claude",
                        "cwd": "/tmp/alpha",
                        "session_id": "cl-abc-123",
                        "title": "auth fix",
                        "status": "idle",
                    },
                    {
                        "pane_id": "2",
                        "agent": "codex",
                        "cwd": "/tmp/beta space",
                        "session_id": "cx-def-456",
                        "title": "tests",
                        "status": "working",
                    },
                ],
                [
                    {
                        "pane_id": "3",
                        "agent": "agy",
                        "cwd": "/tmp/gamma",
                        "session_id": "conv-789",
                        "title": "research",
                        "status": "idle",
                    },
                    {
                        "pane_id": "4",
                        "agent": "claude",
                        "cwd": "/tmp/delta",
                        "session_id": "",
                        "title": "",
                        "status": "fresh",
                    },
                    {
                        "pane_id": "5",
                        "agent": "codex",
                        "cwd": '/tmp/quote"dir',
                        "session_id": "--malicious",
                        "title": 'bad "title"',
                        "status": "idle",
                    },
                ],
            ],
        }

        kdl_resume = build_restore_kdl(
            snapshot,
            cfg,
            resume_sessions=True,
            script_bin="/opt/bin/mog",
        )
        self.assertIn('split_direction="horizontal"', kdl_resume)
        self.assertEqual(kdl_resume.count('split_direction="vertical"'), 2)
        self.assertIn('plugin location="compact-bar"', kdl_resume)

        # Claude & Codex with valid session_id use resume args and preserve CWDs.
        self.assertIn('cwd="/tmp/alpha" command="claude"', kdl_resume)
        self.assertIn('args "--resume" "cl-abc-123"', kdl_resume)
        self.assertIn('cwd="/tmp/beta space" command="codex"', kdl_resume)
        self.assertIn('args "resume" "cx-def-456"', kdl_resume)

        # Agy, empty session_id, and invalid session_id fall back to clean _pane launch.
        self.assertIn('cwd="/tmp/gamma" command="/opt/bin/mog"', kdl_resume)
        self.assertIn('args "_pane" "--agent" "agy" "--slot" "3" "--cwd" "/tmp/gamma"', kdl_resume)
        self.assertIn('cwd="/tmp/delta" command="/opt/bin/mog"', kdl_resume)
        self.assertIn('args "_pane" "--agent" "claude" "--slot" "4" "--cwd" "/tmp/delta"', kdl_resume)
        self.assertIn('cwd="/tmp/quote\\"dir" command="/opt/bin/mog"', kdl_resume)
        self.assertNotIn("--malicious", kdl_resume)

        # resume_sessions=False forces clean launch for all panes.
        kdl_no_resume = build_restore_kdl(
            snapshot,
            cfg,
            resume_sessions=False,
            script_bin="/opt/bin/mog",
        )
        self.assertEqual(kdl_no_resume.count('command="/opt/bin/mog"'), 5)
        self.assertNotIn("cl-abc-123", kdl_no_resume)
        self.assertNotIn("cx-def-456", kdl_no_resume)
        self.assertIn('"--frame-style" "full"', kdl_no_resume)

    def test_build_restore_kdl_accepts_flat_panes_and_rejects_empty(self) -> None:
        cfg = _cfg()
        flat_snap = {
            "session": "flat",
            "panes": [
                {"pane_id": "2", "agent": "codex", "cwd": "/tmp/b", "session_id": "cx2", "pane_x": 80, "pane_y": 0},
                {"pane_id": "1", "agent": "claude", "cwd": "/tmp/a", "session_id": "cl1", "pane_x": 0, "pane_y": 0},
            ],
        }
        kdl = build_restore_kdl(flat_snap, cfg, resume_sessions=True)
        self.assertNotIn('split_direction="horizontal"', kdl)
        self.assertEqual(kdl.count('split_direction="vertical"'), 1)
        self.assertLess(kdl.index("cl1"), kdl.index("cx2"))

        with self.assertRaises(ValueError):
            build_restore_kdl({"session": "empty", "rows": [], "panes": []}, cfg)

    def test_build_restore_kdl_mousebinds_disables_border_drag_by_default(self) -> None:
        cfg = _cfg()
        snap = {
            "session": "restore-drag",
            "panes": [
                {"pane_id": "1", "agent": "claude", "cwd": "/tmp/a", "pane_x": 0, "pane_y": 0},
                {"pane_id": "2", "agent": "codex", "cwd": "/tmp/b", "pane_x": 80, "pane_y": 0},
            ],
        }
        kdl = build_restore_kdl(snap, cfg, resume_sessions=False)
        self.assertIn("mousebinds {", kdl)
        self.assertIn('bind "Left" on="frame" { FocusPane; }', kdl)
        self.assertIn('bind "Ctrl Left" on="frame" { Ignore; }', kdl)

        cfg["mouse"]["drag_resize"] = True
        kdl_enabled = build_restore_kdl(snap, cfg, resume_sessions=False)
        self.assertNotIn("mousebinds", kdl_enabled)


class CmdSaveAndRestoreTests(unittest.TestCase):
    def test_cmd_save_dry_run_save_json_list_and_empty_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text('[grid]\nsession = "work"\n', encoding="utf-8")
            panes = [
                {
                    "id": 1,
                    "is_plugin": False,
                    "pane_x": 0,
                    "pane_y": 0,
                    "terminal_command": "mog _pane --agent claude --slot 1 --cwd /tmp/repo-1",
                }
            ]

            with (
                patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}),
                patch("panemog.snapshots.list_panes", return_value=panes),
            ):
                save_pane_state(
                    "work",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "claude",
                        "cwd": "/tmp/repo-1",
                        "session_id": "sid-save-1",
                        "title": "ship feature",
                        "status": "idle",
                    },
                )

                # Dry-run writes nothing
                dry_out = io.StringIO()
                with redirect_stdout(dry_out):
                    rc = cmd_save(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            dry_run=True,
                            json=True,
                        )
                    )
                self.assertEqual(rc, 0)
                dry_data = json.loads(dry_out.getvalue())
                self.assertEqual(dry_data["panes"][0]["session_id"], "sid-save-1")
                self.assertEqual(list_snapshots("work"), [])

                # Real save persists snapshot and prints JSON
                save_out = io.StringIO()
                with redirect_stdout(save_out):
                    rc = cmd_save(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            dry_run=False,
                            json=True,
                        )
                    )
                self.assertEqual(rc, 0)
                saved = json.loads(save_out.getvalue())
                self.assertEqual(len(list_snapshots("work")), 1)
                self.assertEqual(load_snapshot("work")["id"], saved["id"])

                # --list outputs table and JSON
                list_out = io.StringIO()
                with redirect_stdout(list_out):
                    rc = cmd_save(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            list=True,
                            json=False,
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertIn(saved["id"], list_out.getvalue())

            # Empty live panes returns 1 cleanly
            err = io.StringIO()
            with (
                patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}),
                patch("panemog.snapshots.list_panes", return_value=[]),
                redirect_stderr(err),
            ):
                rc = cmd_save(argparse.Namespace(session="work", config=str(cfg_path)))
            self.assertEqual(rc, 1)
            self.assertIn("No open tiled panes", err.getvalue())

    def test_cmd_restore_list_dry_run_flags_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text('[grid]\nsession = "work"\n', encoding="utf-8")

            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                # Missing snapshot returns 1
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = cmd_restore(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            dry_run=True,
                        )
                    )
                self.assertEqual(rc, 1)
                self.assertIn("No snapshot", err.getvalue())

                # Empty --list returns 0 cleanly
                empty_list = io.StringIO()
                with redirect_stdout(empty_list):
                    rc = cmd_restore(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            list=True,
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertIn("No snapshots saved", empty_list.getvalue())

                # Capture a multi-CWD snapshot with claude + codex
                save_pane_state(
                    "work",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "claude",
                        "cwd": "/tmp/app-one",
                        "session_id": "cl-99",
                        "title": "backend",
                        "status": "idle",
                    },
                )
                save_pane_state(
                    "work",
                    "terminal_2",
                    {
                        "pane_id": "terminal_2",
                        "agent": "codex",
                        "cwd": "/tmp/app-two",
                        "session_id": "cx-88",
                        "title": "frontend",
                        "status": "working",
                    },
                )
                panes = [
                    {"id": 1, "is_plugin": False, "pane_x": 0, "pane_y": 0},
                    {"id": 2, "is_plugin": False, "pane_x": 80, "pane_y": 0},
                ]
                with patch("panemog.snapshots.list_panes", return_value=panes):
                    snap = capture_snapshot("work", load_config(cfg_path), now=1700000500.0)

                # Dry-run defaults to resume=True even when separate store_true flags are both False.
                out_kdl = io.StringIO()
                with redirect_stdout(out_kdl):
                    rc = cmd_restore(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            dry_run=True,
                            resume=False,
                            no_resume=False,
                        ),
                        script_bin="/usr/local/bin/mog",
                    )
                self.assertEqual(rc, 0)
                self.assertIn('args "--resume" "cl-99"', out_kdl.getvalue())
                self.assertIn('args "resume" "cx-88"', out_kdl.getvalue())

                # --no-resume disables resume args.
                out_no_resume = io.StringIO()
                with redirect_stdout(out_no_resume):
                    rc = cmd_restore(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            dry_run=True,
                            no_resume=True,
                            json=True,
                        ),
                        script_bin="/usr/local/bin/mog",
                    )
                self.assertEqual(rc, 0)
                parsed = json.loads(out_no_resume.getvalue())
                self.assertFalse(parsed["resume_sessions"])
                self.assertEqual(parsed["snapshot_id"], snap["id"])
                self.assertNotIn("cl-99", parsed["kdl"])
                self.assertIn('command="/usr/local/bin/mog"', parsed["kdl"])

                # --list --json returns snapshot list
                list_json = io.StringIO()
                with redirect_stdout(list_json):
                    rc = cmd_restore(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            list=True,
                            json=True,
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertEqual(len(json.loads(list_json.getvalue())["snapshots"]), 1)

    def test_cmd_restore_execs_zellij_and_handles_existing_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text('[grid]\nsession = "work"\n', encoding="utf-8")

            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                save_pane_state(
                    "work",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "claude",
                        "cwd": "/tmp/app",
                        "session_id": "cl-exec",
                        "title": "recover",
                        "status": "idle",
                    },
                )
                with patch(
                    "panemog.snapshots.list_panes",
                    return_value=[{"id": 1, "is_plugin": False, "pane_x": 0, "pane_y": 0}],
                ):
                    capture_snapshot("work", load_config(cfg_path), now=1700000900.0)

                # Active session blocks restore unless --fresh is given.
                err = io.StringIO()
                with (
                    patch("panemog.snapshots.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.snapshots.list_sessions", return_value=[("work", False)]),
                    redirect_stderr(err),
                ):
                    rc = cmd_restore(argparse.Namespace(session="work", config=str(cfg_path)))
                self.assertEqual(rc, 1)
                self.assertIn("already running", err.getvalue())

                # Exited session is deleted and restored via zellij --new-session-with-layout.
                mock_exec = MagicMock()
                mock_del = MagicMock(return_value=True)
                with (
                    patch("panemog.snapshots.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.snapshots.list_sessions", return_value=[("work", True)]),
                    patch("panemog.snapshots.delete_session", mock_del),
                    patch("panemog.snapshots.os.execvp", mock_exec),
                ):
                    rc = cmd_restore(argparse.Namespace(session="work", config=str(cfg_path)))
                self.assertEqual(rc, 0)
                mock_del.assert_called_once_with("work")
                mock_exec.assert_called_once()
                exec_bin, exec_argv = mock_exec.call_args[0]
                self.assertEqual(exec_bin, "/usr/bin/zellij")
                self.assertEqual(exec_argv[0], "/usr/bin/zellij")
                self.assertEqual(exec_argv[1], "--new-session-with-layout")
                self.assertEqual(exec_argv[3:], ["--session", "work"])
                layout_file = Path(exec_argv[2])
                self.assertTrue(layout_file.is_file())
                self.assertIn('args "--resume" "cl-exec"', layout_file.read_text(encoding="utf-8"))

                # --fresh kills and deletes an active session when outside it.
                mock_exec2 = MagicMock()
                mock_del2 = MagicMock(return_value=True)
                mock_run = MagicMock()
                with (
                    patch.dict(os.environ, {"ZELLIJ_SESSION_NAME": "other"}, clear=False),
                    patch("panemog.snapshots.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.snapshots.list_sessions", return_value=[("work", False)]),
                    patch("panemog.snapshots.subprocess.run", mock_run),
                    patch("panemog.snapshots.delete_session", mock_del2),
                    patch("panemog.snapshots.os.execvp", mock_exec2),
                ):
                    rc = cmd_restore(
                        argparse.Namespace(session="work", config=str(cfg_path), fresh=True)
                    )
                self.assertEqual(rc, 0)
                mock_run.assert_called_once()
                self.assertEqual(mock_run.call_args[0][0], ["/usr/bin/zellij", "kill-session", "work"])
                mock_del2.assert_called_once_with("work")
                mock_exec2.assert_called_once()

                # --fresh refuses to kill the session we are currently inside.
                err_self = io.StringIO()
                with (
                    patch.dict(os.environ, {"ZELLIJ_SESSION_NAME": "work"}, clear=False),
                    patch("panemog.snapshots.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.snapshots.list_sessions", return_value=[("work", False)]),
                    redirect_stderr(err_self),
                ):
                    rc = cmd_restore(
                        argparse.Namespace(session="work", config=str(cfg_path), fresh=True)
                    )
                self.assertEqual(rc, 1)
                self.assertIn("Already inside active Zellij session", err_self.getvalue())

                # Missing zellij binary reports error cleanly.
                err_zj = io.StringIO()
                with (
                    patch("panemog.snapshots.check_zellij", side_effect=RuntimeError("zellij missing")),
                    redirect_stderr(err_zj),
                ):
                    rc = cmd_restore(argparse.Namespace(session="work", config=str(cfg_path)))
                self.assertEqual(rc, 1)
                self.assertIn("zellij missing", err_zj.getvalue())

    def test_cmd_restore_selects_historical_snapshot_and_boolean_optional_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text('[grid]\nsession = "work"\ncompact_bar = false\nframe_style = "titles"\n', encoding="utf-8")

            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                save_pane_state(
                    "work",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "claude",
                        "cwd": "/tmp/v1",
                        "session_id": "sid-old",
                        "title": "v1",
                        "status": "idle",
                    },
                )
                with patch(
                    "panemog.snapshots.list_panes",
                    return_value=[{"id": 1, "is_plugin": False, "pane_x": 0, "pane_y": 0}],
                ):
                    old_snap = capture_snapshot("work", load_config(cfg_path), now=1700000100.0)

                save_pane_state(
                    "work",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "claude",
                        "cwd": "/tmp/v2",
                        "session_id": "sid-new",
                        "title": "v2",
                        "status": "idle",
                    },
                )
                with patch(
                    "panemog.snapshots.list_panes",
                    return_value=[{"id": 1, "is_plugin": False, "pane_x": 0, "pane_y": 0}],
                ):
                    capture_snapshot("work", load_config(cfg_path), now=1700000200.0)

                # Explicit --snapshot selects older snapshot; BooleanOptionalAction resume=False disables resume.
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cmd_restore(
                        argparse.Namespace(
                            session="work",
                            config=str(cfg_path),
                            snapshot=old_snap["id"],
                            resume=False,
                            dry_run=True,
                        ),
                        script_bin="/bin/mog",
                    )
                self.assertEqual(rc, 0)
                kdl = out.getvalue()
                self.assertNotIn("compact-bar", kdl)
                self.assertNotIn("split_direction", kdl)
                self.assertIn('cwd="/tmp/v1" command="/bin/mog"', kdl)
                self.assertIn('"--frame-style" "titles"', kdl)
                self.assertNotIn("sid-old", kdl)
                self.assertNotIn("sid-new", kdl)

    def test_build_restore_kdl_custom_args_string_rows_and_clock_skew(self) -> None:
        cfg = _cfg()
        cfg["agents"]["claude"]["args"] = ["--dangerously-skip-permissions"]
        string_rows_snap = {
            "rows": [["claude", "agy"]],
            "slot_cwds": ["/tmp/c-dir", "/tmp/a-dir"],
            "panes": [
                {"agent": "claude", "cwd": "/tmp/c-dir", "session_id": "s-custom"},
                {"agent": "agy", "cwd": "/tmp/a-dir", "session_id": ""},
            ],
        }
        kdl = build_restore_kdl(string_rows_snap, cfg, resume_sessions=True, script_bin="mog")
        self.assertIn('args "--dangerously-skip-permissions" "--resume" "s-custom"', kdl)
        self.assertIn('args "_pane" "--agent" "agy" "--slot" "2" "--cwd" "/tmp/a-dir"', kdl)

        # Clock skew backward & min_interval=0.0 in checkpoint_session
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                panes = [{"id": 1, "is_plugin": False, "pane_x": 0, "pane_y": 0}]
                with patch("panemog.snapshots.list_panes", return_value=panes):
                    self.assertTrue(checkpoint_session("skew", cfg, min_interval=60.0, now=1000.0))
                    # Backward clock skew does not lock out checkpoints
                    self.assertTrue(checkpoint_session("skew", cfg, min_interval=60.0, now=900.0))
                    # min_interval=0 always checkpoints when panes exist
                    self.assertTrue(checkpoint_session("skew", cfg, min_interval=0.0, now=900.0))


if __name__ == "__main__":
    unittest.main()
