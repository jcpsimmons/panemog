"""Tests for CyberPet camera eye tracking, recording, animation export, and daemon bridge."""

from __future__ import annotations

import argparse
import ast
import csv
import io
import json
import math
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from panemog.config import DEFAULT_CONFIG
from panemog.eye import (
    eye_lock_path,
    queue_eye_action,
    run_eye_daemon,
)
from panemog.pet import (
    cmd_pet,
    configure_pet_parser,
    main as pet_main,
    run_pet_daemon,
    save_pet_enabled,
)
from panemog.pet_eye import (
    EYE_CALIBRATION_DISCLAIMER,
    EyeTrackRecorder,
    GazePaneFocusTracker,
    GazeStabilizer,
    OneEuroFilter,
    OnlineClickCalibrator,
    _poll_tui_key,
    apply_calibration,
    build_layout_calibration_targets,
    compute_calibration_offset,
    EyeSetupProgress,
    SOTA_TRACKER_SOURCE_PATH,
    _download_file,
    eye_tracker_cmd,
    evaluate_pursuit_path,
    expand_eye_features,
    export_eye_track,
    fit_affine_calibration,
    fit_feature_calibration,
    list_eye_tracks,
    load_eye_track,
    load_pet_eye_config,
    locate_gaze_pane,
    render_calibration_frame,
    render_eye_topbar_line,
    render_pursuit_frame,
    resample_eye_samples,
    resolve_eye_track_path,
    resolve_eye_tracker_cmd,
    run_eye_calibration_tui,
    run_eye_pursuit_calibration_tui,
    save_pet_eye_config,
    sota_models_dir,
    sota_runtime_status,
    sota_venv_dir,
)
from panemog.zellij import build_new_pane_cmd


def setUpModule() -> None:
    # Never spawn a real `mog _eye` daemon (camera!) from CLI tests.
    os.environ["PANEMOG_NO_EYE_DAEMON"] = "1"


def tearDownModule() -> None:
    os.environ.pop("PANEMOG_NO_EYE_DAEMON", None)


class _RecordingStdin:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.closed = False

    def write(self, data: str) -> int:
        self.lines.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeOverlayProc:
    def __init__(self) -> None:
        self.stdin = _RecordingStdin()
        self.stdout = io.StringIO("")
        self.returncode: int | None = None
        self.terminated = False
        self.waited = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class _FakeEyeProc:
    """In-memory NDJSON stdout fake for the Swift eye tracker subprocess."""

    def __init__(self, payloads: list[dict[str, object]]) -> None:
        raw = "\n".join(json.dumps(p) for p in payloads) + ("\n" if payloads else "")
        self.stdout = io.StringIO(raw)
        self.returncode: int | None = None
        self.terminated = False
        self.waited = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class TestPetEyeConfigAndCalibration(unittest.TestCase):
    def test_config_roundtrip_and_calibration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            default_cfg = load_pet_eye_config("demo", base_dir=base)
            self.assertEqual(default_cfg["mode"], "off")
            self.assertTrue(default_cfg["record"])

            saved = dict(default_cfg)
            saved["mode"] = "follow"
            saved["camera"] = "Studio Display"
            saved["fps"] = 24.0
            saved["flip_x"] = True
            save_pet_eye_config("demo", saved, base_dir=base)

            reloaded = load_pet_eye_config("demo", base_dir=base)
            self.assertEqual(reloaded["mode"], "follow")
            self.assertEqual(reloaded["camera"], "Studio Display")
            self.assertEqual(reloaded["fps"], 24.0)
            self.assertTrue(reloaded["flip_x"])

            # Compute median zero offset while ignoring detected=False rows
            samples = [
                {"detected": False, "raw_gaze_x": 0.9, "raw_gaze_y": 0.9},
                {"detected": True, "raw_gaze_x": 0.2, "raw_gaze_y": -0.1},
                {"detected": True, "raw_gaze_x": 0.22, "raw_gaze_y": -0.12},
                {"detected": True, "raw_gaze_x": 0.24, "raw_gaze_y": -0.14},
            ]
            cal_x, cal_y = compute_calibration_offset(samples, flip_x=False, flip_y=False)
            self.assertAlmostEqual(cal_x, 0.22, places=3)
            self.assertAlmostEqual(cal_y, -0.12, places=3)

            gx, gy, nx, ny = apply_calibration(
                0.22,
                -0.12,
                {"cal_x": cal_x, "cal_y": cal_y, "gain_x": 1.25, "gain_y": 1.25},
            )
            self.assertAlmostEqual(gx, 0.0, places=4)
            self.assertAlmostEqual(gy, 0.0, places=4)
            self.assertAlmostEqual(nx, 0.5, places=4)
            self.assertAlmostEqual(ny, 0.5, places=4)

            # Flip X + clamping bounds
            fx, fy, fnx, fny = apply_calibration(
                0.9,
                0.8,
                {"flip_x": True, "flip_y": True, "cal_x": 0.0, "cal_y": 0.0, "gain_x": 2.0, "gain_y": 2.0},
            )
            self.assertEqual(fx, -1.0)
            self.assertEqual(fy, -1.0)
            self.assertEqual(fnx, 0.0)
            self.assertEqual(fny, 1.0)


class TestEyeTrackRecorderAndExports(unittest.TestCase):
    def _sample_sequence(self) -> list[dict[str, object]]:
        return [
            {
                "ts": 100.0,
                "detected": True,
                "gaze_x": -0.6,
                "gaze_y": 0.4,
                "nx": 0.2,
                "ny": 0.3,
                "head_yaw": -10.0,
                "head_pitch": 5.0,
                "head_roll": 1.0,
                "left_ear": 0.31,
                "right_ear": 0.30,
                "blink": False,
                "wink": None,
            },
            # Held blink across 3 samples must count as 1 rising-edge blink
            {
                "ts": 100.1,
                "detected": True,
                "gaze_x": -0.2,
                "gaze_y": 0.2,
                "nx": 0.4,
                "ny": 0.4,
                "head_yaw": -4.0,
                "head_pitch": 2.0,
                "head_roll": 0.5,
                "left_ear": 0.09,
                "right_ear": 0.10,
                "blink": True,
                "wink": None,
            },
            {
                "ts": 100.2,
                "detected": True,
                "gaze_x": 0.0,
                "gaze_y": 0.0,
                "nx": 0.5,
                "ny": 0.5,
                "head_yaw": 0.0,
                "head_pitch": 0.0,
                "head_roll": 0.0,
                "left_ear": 0.11,
                "right_ear": 0.12,
                "blink": True,
                "wink": None,
            },
            {
                "ts": 100.3,
                "detected": True,
                "gaze_x": 0.2,
                "gaze_y": -0.2,
                "nx": 0.6,
                "ny": 0.6,
                "head_yaw": 4.0,
                "head_pitch": -2.0,
                "head_roll": -0.5,
                "left_ear": 0.10,
                "right_ear": 0.10,
                "blink": True,
                "wink": None,
            },
            # Held wink across 2 samples must count as 1 wink
            {
                "ts": 100.4,
                "detected": True,
                "gaze_x": 0.6,
                "gaze_y": -0.4,
                "nx": 0.8,
                "ny": 0.7,
                "head_yaw": 10.0,
                "head_pitch": -5.0,
                "head_roll": -1.0,
                "left_ear": 0.08,
                "right_ear": 0.30,
                "blink": False,
                "wink": "left",
            },
            {
                "ts": 100.5,
                "detected": True,
                "gaze_x": 0.8,
                "gaze_y": -0.6,
                "nx": 0.9,
                "ny": 0.8,
                "head_yaw": 12.0,
                "head_pitch": -6.0,
                "head_roll": -1.2,
                "left_ear": 0.09,
                "right_ear": 0.31,
                "blink": False,
                "wink": "left",
            },
        ]

    def test_recorder_roundtrip_and_crash_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rec = EyeTrackRecorder("demo", camera="Studio Display", fps=15.0, base_dir=base, flush_every=2)
            rec.start(started_at=100.0)
            for s in self._sample_sequence():
                rec.record(s)
            summary = rec.finish(ended_at=100.5)

            self.assertEqual(summary["sample_count"], 6)
            self.assertEqual(summary["detected_count"], 6)
            self.assertEqual(summary["blink_count"], 1)
            self.assertEqual(summary["wink_count"], 1)
            self.assertEqual(summary["left_wink_count"], 1)
            self.assertEqual(summary["right_wink_count"], 0)
            self.assertAlmostEqual(summary["duration"], 0.5, places=3)

            loaded = load_eye_track(rec.path)
            self.assertTrue(loaded["summary"]["complete"])
            self.assertEqual(len(loaded["samples"]), 6)
            self.assertEqual(loaded["summary"]["blink_count"], 1)

            # Simulate mid-session crash without footer and with a corrupt trailing JSON line
            raw_lines = rec.path.read_text(encoding="utf-8").splitlines()
            crashed_path = rec.path.with_name("crashed.jsonl")
            crashed_path.write_text("\n".join(raw_lines[:-1] + ['{"type":"sample","broken']) + "\n", encoding="utf-8")

            recovered = load_eye_track(crashed_path)
            self.assertFalse(recovered["summary"]["complete"])
            self.assertEqual(len(recovered["samples"]), 6)
            self.assertEqual(recovered["summary"]["blink_count"], 1)
            self.assertEqual(recovered["summary"]["wink_count"], 1)

            tracks = list_eye_tracks(base_dir=base, session="demo")
            self.assertEqual(len(tracks), 2)
            latest = resolve_eye_track_path("latest", base_dir=base, session="demo")
            self.assertIsNotNone(latest)

    def test_resample_and_all_exporters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rec = EyeTrackRecorder("demo", camera="Cam", fps=10.0, base_dir=base)
            rec.start(started_at=200.0)
            rec.record({"ts": 200.0, "detected": True, "gaze_x": -1.0, "gaze_y": 0.0, "nx": 0.0, "ny": 0.5, "head_yaw": -10.0, "head_pitch": 0.0, "head_roll": 0.0, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None})
            rec.record({"ts": 200.25, "detected": True, "gaze_x": 0.0, "gaze_y": 0.5, "nx": 0.5, "ny": 0.25, "head_yaw": 0.0, "head_pitch": 4.0, "head_roll": 0.0, "left_ear": 0.08, "right_ear": 0.09, "blink": True, "wink": None})
            rec.record({"ts": 200.5, "detected": True, "gaze_x": 1.0, "gaze_y": 0.0, "nx": 1.0, "ny": 0.5, "head_yaw": 10.0, "head_pitch": 0.0, "head_roll": 0.0, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": "right"})
            rec.finish(ended_at=200.5)

            loaded = load_eye_track(rec.path)
            resampled = resample_eye_samples(loaded["samples"], fps=20.0)
            self.assertEqual(len(resampled), 11)
            self.assertAlmostEqual(resampled[0]["gaze_x"], -1.0, places=3)
            self.assertAlmostEqual(resampled[5]["gaze_x"], 0.0, places=2)
            self.assertAlmostEqual(resampled[-1]["gaze_x"], 1.0, places=3)
            self.assertTrue(any(f["blink"] for f in resampled))
            self.assertTrue(any(f["wink"] == "right" for f in resampled))

            out_dir = base / "exports"
            written = export_eye_track(rec.path, fmt="all", out_dir=out_dir, fps=30.0, width=1280, height=720)
            self.assertEqual(len(written), 5)
            by_suffix = {"".join(p.suffixes): p for p in written}

            # 1. JSON
            json_data = json.loads(by_suffix[".json"].read_text(encoding="utf-8"))
            self.assertEqual(json_data["meta"]["format"], "panemog.eye_track.v1")
            self.assertEqual(json_data["meta"]["fps"], 30.0)
            self.assertGreaterEqual(len(json_data["frames"]), 15)

            # 2. CSV
            with by_suffix[".csv"].open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), len(json_data["frames"]))
            self.assertIn("gaze_x", rows[0])

            # 3. SVG
            svg_text = by_suffix[".svg"].read_text(encoding="utf-8")
            self.assertIn("<svg", svg_text)
            self.assertIn("<polyline", svg_text)
            self.assertIn("PANEMOG EYE TRACK", svg_text)

            # 4. Blender Python script must parse cleanly via ast.parse
            blender_src = by_suffix[".blender.py"].read_text(encoding="utf-8")
            ast.parse(blender_src)
            self.assertIn("PANEMOG_GazeTarget", blender_src)
            self.assertIn("PANEMOG_HeadPose", blender_src)

            # 5. After Effects ExtendScript JSX
            ae_src = by_suffix[".ae.jsx"].read_text(encoding="utf-8")
            self.assertIn('app.beginUndoGroup("Import Panemog Eye Track")', ae_src)
            self.assertIn("PANEMOG Gaze Target", ae_src)


def _eye_daemon_patches(win_rect, panes, states=None, monotonic=None, sleep=None):
    """Patch window/pane polling for the standalone eye daemon."""
    import contextlib

    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch("panemog.pet.get_frontmost_window_if_owner", return_value=win_rect))
    stack.enter_context(mock.patch("panemog.pet.query_wezterm_active_pane", return_value={"title": "demo | claude"}))
    stack.enter_context(mock.patch("panemog.eye.list_panes", return_value=panes))
    stack.enter_context(mock.patch("panemog.eye.list_tabs", return_value=[]))
    if isinstance(states, list) and states and isinstance(states[0], list):
        stack.enter_context(mock.patch("panemog.eye.list_pane_states", side_effect=states))
    else:
        stack.enter_context(mock.patch("panemog.eye.list_pane_states", return_value=states or []))
    if monotonic is not None:
        stack.enter_context(mock.patch("panemog.pet.time.monotonic", side_effect=monotonic))
    stack.enter_context(mock.patch("panemog.pet.time.sleep", side_effect=sleep))
    return stack


class TestEyeDaemon(unittest.TestCase):
    def test_eyes_mode_records_and_publishes_gaze_without_overlay(self) -> None:
        from panemog.pet_eye import read_eye_gaze

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config(
                    "demo",
                    {"mode": "eyes", "record": True, "cal_x": 0.0, "cal_y": 0.0, "gain_x": 1.0, "gain_y": 1.0},
                )
                fake_overlay = _FakeOverlayProc()
                fake_eye = _FakeEyeProc(
                    [
                        {"ts": 100.0, "detected": True, "gaze_x": 0.45, "gaze_y": -0.25, "nx": 0.725, "ny": 0.625, "head_yaw": 4.0, "head_pitch": -2.0, "head_roll": 0.0, "left_ear": 0.08, "right_ear": 0.30, "blink": False, "wink": "left"},
                        {"ts": 100.1, "detected": True, "gaze_x": -0.35, "gaze_y": 0.5, "nx": 0.325, "ny": 0.25, "head_yaw": -3.0, "head_pitch": 3.0, "head_roll": 0.0, "left_ear": 0.10, "right_ear": 0.11, "blink": True, "wink": None},
                    ]
                )
                panes = [{"id": 1, "is_plugin": False, "is_focused": True, "pane_x": 0, "pane_y": 0, "pane_width": 80, "pane_height": 24}]
                times = iter([10.0, 10.2, 10.4, 10.6, 10.8])
                with _eye_daemon_patches((0.0, 0.0, 1000.0, 700.0), panes, monotonic=lambda: next(times, 11.0)):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=2,
                        spawn_overlay_fn=lambda _p: fake_overlay,
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )

                self.assertEqual(rc, 0)
                self.assertTrue(fake_eye.terminated or fake_eye.waited)
                # eyes mode draws nothing itself: the pet renders the gaze
                self.assertEqual(fake_overlay.stdin.lines, [])
                gaze = read_eye_gaze("demo", max_age=60.0)
                assert gaze is not None
                self.assertEqual(gaze["mode"], "eyes")
                self.assertTrue(gaze["blink"])
                self.assertTrue(gaze["rec"])
                self.assertLess(gaze["gaze_x"], 0.45)

                tracks = list_eye_tracks(session="demo")
                self.assertEqual(len(tracks), 1)
                self.assertEqual(tracks[0]["sample_count"], 2)
                self.assertEqual(tracks[0]["blink_count"], 1)
                self.assertEqual(tracks[0]["wink_count"], 1)
                self.assertTrue(tracks[0]["complete"])

    def test_center_calibration_action_sets_offset_and_notice(self) -> None:
        from panemog.pet_eye import read_eye_notice

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config(
                    "demo",
                    {"mode": "follow", "record": False, "cal_x": 0.0, "cal_y": 0.0, "gain_x": 1.0, "gain_y": 1.0},
                )
                queue_eye_action("demo", {"sub": "calibrate"})
                fake_eye = _FakeEyeProc(
                    [
                        {"ts": 10.0, "detected": True, "gaze_x": 0.5, "gaze_y": 0.5, "nx": 0.75, "ny": 0.25, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None},
                    ]
                )
                panes = [{"id": 1, "is_plugin": False, "is_focused": True, "pane_x": 0, "pane_y": 0, "pane_width": 40, "pane_height": 24}]
                clock = [10.0]

                def _advance_sleep(_sec: float) -> None:
                    clock[0] += 3.0

                with _eye_daemon_patches((0.0, 0.0, 1000.0, 800.0), panes, monotonic=lambda: clock[0], sleep=_advance_sleep):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=2,
                        spawn_overlay_fn=lambda _p: _FakeOverlayProc(),
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )

                self.assertEqual(rc, 0)
                cal_cfg = load_pet_eye_config("demo")
                self.assertAlmostEqual(cal_cfg["cal_x"], 0.5, places=3)
                self.assertAlmostEqual(cal_cfg["cal_y"], 0.5, places=3)
                self.assertEqual(read_eye_notice("demo"), "EYE CALIBRATED ★")

    def test_camera_permission_error_resets_mode_with_notice(self) -> None:
        from panemog.pet_eye import read_eye_notice

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config("demo", {"mode": "eyes", "record": False})
                fake_eye = _FakeEyeProc([{"error": "camera_permission_denied", "message": "Denied"}])
                panes = [{"id": 1, "is_plugin": False, "is_focused": True, "pane_x": 0, "pane_y": 0, "pane_width": 80, "pane_height": 24}]
                with _eye_daemon_patches((0.0, 0.0, 1000.0, 800.0), panes, monotonic=[10.0, 10.2, 10.4, 10.6]):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=1,
                        spawn_overlay_fn=lambda _p: _FakeOverlayProc(),
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )

                self.assertEqual(rc, 0)
                self.assertIn("CAMERA_PERMISSION", (read_eye_notice("demo") or "").upper())
                self.assertEqual(load_pet_eye_config("demo")["mode"], "off")

    def test_daemon_exits_after_mode_goes_off_and_releases_lock(self) -> None:
        from panemog.eye import _probe_eye_lock

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config("demo", {"mode": "focus", "record": False})
                fake_overlay = _FakeOverlayProc()
                fake_eye = _FakeEyeProc([])
                clock = [10.0]
                iters = [0]

                def _sleep(_sec: float) -> None:
                    iters[0] += 1
                    clock[0] += 1.0
                    if iters[0] == 2:
                        save_pet_eye_config("demo", {"mode": "off"})

                with (
                    _eye_daemon_patches((0.0, 0.0, 1000.0, 800.0), [], monotonic=lambda: clock[0], sleep=_sleep),
                    mock.patch("panemog.eye.set_pane_border_style", return_value=True),
                    mock.patch("panemog.eye.set_session_theme_mode", return_value=True),
                    mock.patch("panemog.eye.list_sessions", return_value=[("demo", False)]),
                ):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=50,
                        spawn_overlay_fn=lambda _p: fake_overlay,
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )
                self.assertEqual(rc, 0)
                # Off at iteration ~3, then ~3 s idle: well before the 50-iteration cap.
                self.assertLess(iters[0], 10)
                self.assertTrue(fake_eye.terminated or fake_eye.waited)
                self.assertTrue(fake_overlay.stdin.closed)
                self.assertFalse(_probe_eye_lock("demo")[0])
                self.assertTrue(eye_lock_path("demo").exists())


class TestPetReadsSharedGaze(unittest.TestCase):
    def _run_pet(self, mode: str, gaze: dict | None, states_seq=None):
        from panemog.pet_eye import write_eye_gaze

        save_pet_enabled("demo", True)
        save_pet_eye_config("demo", {"mode": mode, "record": False})
        if gaze is not None:
            write_eye_gaze("demo", {**gaze, "ts": time.time() + 60.0})
        fake_overlay = _FakeOverlayProc()
        panes = [
            {"id": 1, "is_plugin": False, "is_focused": True, "pane_x": 0, "pane_y": 0, "pane_width": 40, "pane_height": 24},
            {"id": 2, "is_plugin": False, "is_focused": False, "pane_x": 40, "pane_y": 0, "pane_width": 40, "pane_height": 24},
        ]
        clock = [10.0]

        def _advance_sleep(_sec: float) -> None:
            clock[0] += 3.0

        states_patch = (
            mock.patch("panemog.pet.list_pane_states", side_effect=states_seq)
            if states_seq
            else mock.patch("panemog.pet.list_pane_states", return_value=[])
        )
        with (
            mock.patch("panemog.pet.get_frontmost_window_if_owner", return_value=(0.0, 0.0, 1000.0, 800.0)),
            mock.patch("panemog.pet.query_wezterm_active_pane", return_value={"title": "demo | claude"}),
            mock.patch("panemog.pet.list_panes", return_value=panes),
            mock.patch("panemog.pet.list_tabs", return_value=[]),
            states_patch,
            mock.patch("panemog.pet.time.monotonic", side_effect=lambda: clock[0]),
            mock.patch("panemog.pet.time.sleep", side_effect=_advance_sleep),
        ):
            rc = run_pet_daemon(
                "demo",
                DEFAULT_CONFIG,
                max_iterations=2,
                spawn_overlay_fn=lambda _p: fake_overlay,
                binary_path=Path("/fake/pet"),
            )
        self.assertEqual(rc, 0)
        return [json.loads(line) for line in fake_overlay.stdin.lines]

    def test_follow_mode_steers_pet_toward_shared_gaze_and_keeps_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                sent = self._run_pet(
                    "follow",
                    {"nx": 0.75, "ny": 0.25, "gaze_x": 0.5, "gaze_y": 0.5, "blink": True, "wink": None, "rec": False},
                    states_seq=[[], [{"pane_id": "2", "status": "waiting"}], []],
                )
                self.assertEqual(sent[0]["eye_mode"], "follow")
                self.assertFalse(sent[0]["eye_reticle"])
                self.assertTrue(sent[0]["eye_blink"])
                self.assertEqual(sent[0]["eye_gaze_x"], 0.5)
                self.assertFalse(sent[0]["hide"])
                self.assertEqual(sent[1]["mood"], "alert")
                self.assertLess(sent[1]["x"], 850.0)
                self.assertGreater(sent[1]["x"], 100.0)

    def test_pet_ignores_gaze_in_focus_mode_and_stale_samples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                sent = self._run_pet("focus", {"nx": 0.75, "ny": 0.25, "gaze_x": 0.5, "gaze_y": 0.5})
                self.assertEqual(sent[0]["eye_mode"], "off")
                self.assertNotIn("eye_gaze_x", sent[0])
                from panemog.pet_eye import write_eye_gaze

                write_eye_gaze("demo", {"nx": 0.9, "ny": 0.9, "gaze_x": 0.8, "gaze_y": -0.8, "ts": time.time() - 30.0})
                sent2 = self._run_pet("follow", None)
                self.assertEqual(sent2[0]["eye_mode"], "follow")
                self.assertNotIn("eye_gaze_x", sent2[0])  # stale sample ignored


class TestPetEyeCLI(unittest.TestCase):
    def test_cli_subcommands_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                parser = argparse.ArgumentParser()
                configure_pet_parser(parser)

                # 1. status
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cmd_pet(parser.parse_args(["eye", "status", "-s", "demo", "--json"]))
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(out.getvalue())["eye"]["mode"], "off")

                # 2. on -> follow -> toggle (off)
                with (
                    mock.patch("panemog.eye.ensure_eye_daemon", return_value=False),
                    mock.patch("panemog.eye.ensure_pet_daemon", return_value=False),
                    mock.patch("panemog.eye.list_cameras", return_value=[{"name": "Studio Display Camera", "default": True, "device_type": "built_in", "id": "cam1"}]),
                    mock.patch("panemog.eye.sota_runtime_status", return_value={"ready": True}),
                ):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "on", "-s", "demo", "--camera", "Studio Display", "--fps", "20", "--json"]))
                    self.assertEqual(rc, 0)
                    payload = json.loads(out.getvalue())
                    self.assertEqual(payload["mode"], "eyes")
                    self.assertEqual(payload["eye"]["fps"], 20.0)

                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "follow", "-s", "demo", "--json"]))
                    self.assertEqual(rc, 0)
                    self.assertEqual(json.loads(out.getvalue())["mode"], "follow")

                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "focus", "-s", "demo", "--json"]))
                    self.assertEqual(rc, 0)
                    self.assertEqual(json.loads(out.getvalue())["mode"], "focus")

                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "reticle", "-s", "demo", "--json"]))
                    self.assertEqual(rc, 0)
                    self.assertEqual(json.loads(out.getvalue())["mode"], "focus")

                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "toggle", "-s", "demo", "--json"]))
                    self.assertEqual(rc, 0)
                    self.assertEqual(json.loads(out.getvalue())["mode"], "off")

                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "cameras", "-s", "demo", "--json"]))
                    self.assertEqual(rc, 0)
                    self.assertEqual(json.loads(out.getvalue())["cameras"][0]["name"], "Studio Display Camera")

                # 3. create a track + list + export
                rec = EyeTrackRecorder("demo", camera="Studio", fps=15.0)
                rec.start(started_at=300.0)
                rec.record({"ts": 300.0, "detected": True, "gaze_x": 0.0, "gaze_y": 0.0, "nx": 0.5, "ny": 0.5, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None})
                rec.record({"ts": 300.2, "detected": True, "gaze_x": 0.4, "gaze_y": 0.2, "nx": 0.7, "ny": 0.4, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None})
                rec.finish(ended_at=300.2)

                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cmd_pet(parser.parse_args(["eye", "tracks", "-s", "demo", "--json"]))
                self.assertEqual(rc, 0)
                self.assertEqual(len(json.loads(out.getvalue())["tracks"]), 1)

                export_dir = Path(tmp) / "cli-export"
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cmd_pet(parser.parse_args(["eye", "export", "latest", "-s", "demo", "--format", "svg", "--out", str(export_dir), "--json"]))
                self.assertEqual(rc, 0)
                exp_payload = json.loads(out.getvalue())
                self.assertTrue(exp_payload["ok"])
                self.assertTrue(Path(exp_payload["files"][0]).is_file())

    def test_zellij_calibration_tui_and_floating_pane_dispatch(self) -> None:
        # 1. Floating pane command builder includes fullscreen 100%x100% + borderless flags
        cmd = build_new_pane_cmd(
            "demo",
            ["mog", "eye", "calibrate", "--tui"],
            name="eye-calibrate",
            floating=True,
            close_on_exit=True,
            x=0,
            y=0,
            width="100%",
            height="100%",
            borderless=True,
            pinned=True,
            binary="/opt/homebrew/bin/zellij",
        )
        self.assertEqual(
            cmd[:5],
            ["/opt/homebrew/bin/zellij", "--session", "demo", "action", "new-pane"],
        )
        self.assertIn("--floating", cmd)
        self.assertIn("--close-on-exit", cmd)
        self.assertIn("100%", cmd)
        self.assertIn("--borderless", cmd)
        self.assertIn("--pinned", cmd)

        # 2. Frame renderer paints true black screen, centered X, and fullscreen disclaimer
        frame = render_calibration_frame(80, 24, progress=0.5)
        self.assertIn("\x1b[48;2;0;0;0m", frame)
        self.assertTrue(frame.startswith("\x1b[?2026h"))
        self.assertTrue(frame.endswith("\x1b[?2026l"))
        self.assertNotIn("\x1b[2J", frame)
        self.assertEqual(frame.count("\x1b[1;1H"), 1)
        self.assertIn(EYE_CALIBRATION_DISCLAIMER, frame)
        self.assertIn("██         ██", frame)
        self.assertIn("50%", frame)

        # 3. Non-TTY calibration TUI completes cleanly and restores terminal alt screen
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                stream = io.StringIO()
                queued: list[tuple[str, float]] = []

                def _queue_cal(sess: str, dur: float) -> None:
                    queued.append((sess, dur))
                    cfg = load_pet_eye_config(sess)
                    cfg["cal_x"] = 0.12
                    cfg["cal_y"] = -0.08
                    save_pet_eye_config(sess, cfg)

                rc = run_eye_calibration_tui(
                    "demo",
                    queue_calibrate_fn=_queue_cal,
                    is_daemon_running_fn=lambda _s: True,
                    settle_seconds=0.0,
                    duration_seconds=0.1,
                    hold_done_seconds=0.0,
                    stream=stream,
                )
                self.assertEqual(rc, 0)
                self.assertEqual(len(queued), 1)
                rendered = stream.getvalue()
                self.assertIn("\x1b[?1049h", rendered)
                self.assertIn("\x1b[?1049l", rendered)
                self.assertIn("CALIBRATED", rendered)

                # 4. cmd_pet eye calibrate spawns 100%x100% borderless floating pane + disclaimer
                parser = argparse.ArgumentParser()
                configure_pet_parser(parser)
                with mock.patch("panemog.eye.new_pane", return_value=(True, "terminal_99")) as mock_np:
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "calibrate", "-s", "demo"]))
                self.assertEqual(rc, 0)
                self.assertIn(EYE_CALIBRATION_DISCLAIMER, out.getvalue())
                mock_np.assert_called_once()
                _, kwargs = mock_np.call_args
                self.assertTrue(kwargs["floating"])
                self.assertTrue(kwargs["close_on_exit"])
                self.assertTrue(kwargs["borderless"])
                self.assertTrue(kwargs["pinned"])
                self.assertEqual(kwargs["width"], "100%")
                self.assertEqual(kwargs["height"], "100%")

                # 5. JSON mode returns disclaimer without opening a Zellij pane
                with mock.patch("panemog.eye.new_pane") as mock_np_json:
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = cmd_pet(parser.parse_args(["eye", "calibrate", "-s", "demo", "--json"]))
                self.assertEqual(rc, 0)
                mock_np_json.assert_not_called()
                j_payload = json.loads(out.getvalue())
                self.assertEqual(j_payload["disclaimer"], EYE_CALIBRATION_DISCLAIMER)

                # 6. _poll_tui_key ignores focus/mouse CSI sequences, cancels on bare Esc/Ctrl-C/q
                r_fd, w_fd = os.pipe()
                try:
                    os.write(w_fd, b"\x1b[I")
                    self.assertIsNone(_poll_tui_key(r_fd, 0.05))
                    os.write(w_fd, b"\x1b[<35;10;10M")
                    self.assertIsNone(_poll_tui_key(r_fd, 0.05))
                    os.write(w_fd, b"\x1b")
                    self.assertEqual(_poll_tui_key(r_fd, 0.05), "cancel")
                    os.write(w_fd, b"q")
                    self.assertEqual(_poll_tui_key(r_fd, 0.05), "cancel")
                    os.write(w_fd, b"\x03")
                    self.assertEqual(_poll_tui_key(r_fd, 0.05), "cancel")
                    os.write(w_fd, b"\n")
                    self.assertEqual(_poll_tui_key(r_fd, 0.05), "skip")
                finally:
                    os.close(r_fd)
                    os.close(w_fd)

                # 7. --tui closes its own floating pane on exit even when cancelled
                with (
                    mock.patch.dict(os.environ, {"ZELLIJ_PANE_ID": "25"}, clear=False),
                    mock.patch("panemog.eye.run_eye_pursuit_calibration_tui", return_value=1),
                    mock.patch("panemog.eye.close_pane") as mock_close,
                ):
                    rc = cmd_pet(parser.parse_args(["eye", "calibrate", "--tui", "-s", "demo"]))
                self.assertEqual(rc, 0)
                mock_close.assert_called_once_with("demo", "terminal_25")

    def test_multipoint_affine_calibration_and_stream(self) -> None:
        # 1. Exact 2D affine recovery with cross-axis tilt + offset
        # True map: nx = 0.45 + 0.80 * rx + 0.15 * ry; ny = 0.55 - 0.10 * rx - 0.90 * ry
        sample_inputs = [
            (0.0, 0.0),
            (-0.4, 0.3),
            (0.4, 0.3),
            (-0.4, -0.3),
            (0.4, -0.3),
        ]
        pairs = []
        for rx, ry in sample_inputs:
            tnx = 0.45 + 0.80 * rx + 0.15 * ry
            tny = 0.55 - 0.10 * rx - 0.90 * ry
            pairs.append((rx, ry, tnx, tny))
        coeffs, mean_err = fit_affine_calibration(pairs, ridge=1e-4)
        self.assertLess(mean_err, 1e-2)
        gx, gy, nx, ny = apply_calibration(0.4, -0.3, {"cal_affine": coeffs})
        expected_nx = 0.45 + 0.80 * 0.4 + 0.15 * (-0.3)
        expected_ny = 0.55 - 0.10 * 0.4 - 0.90 * (-0.3)
        self.assertAlmostEqual(nx, expected_nx, places=3)
        self.assertAlmostEqual(ny, expected_ny, places=3)
        self.assertAlmostEqual(gx, expected_nx * 2.0 - 1.0, places=3)
        self.assertAlmostEqual(gy, 1.0 - expected_ny * 2.0, places=3)

        # Degenerate collinear 2-point input must stay nonsingular
        col_coeffs, _ = fit_affine_calibration([(-0.3, 0.1, 0.2, 0.5), (0.3, 0.1, 0.8, 0.5)])
        self.assertEqual(len(col_coeffs), 6)

        # Fallback when cal_affine is None
        _, _, fnx, fny = apply_calibration(0.0, 0.0, {"cal_affine": None, "cal_x": 0.0, "cal_y": 0.0, "gain_x": 1.0, "gain_y": 1.0})
        self.assertAlmostEqual(fnx, 0.5, places=4)
        self.assertAlmostEqual(fny, 0.5, places=4)

        # 2. Layout target builder: Center + per-pane centers, plus single-pane corner fallback
        panes_grid = [
            {"id": 1, "title": "editor", "is_plugin": False, "is_floating": False, "pane_x": 0, "pane_y": 0, "pane_columns": 50, "pane_rows": 20},
            {"id": 2, "title": "logs", "is_plugin": False, "is_floating": False, "pane_x": 50, "pane_y": 0, "pane_columns": 50, "pane_rows": 20},
            {"id": 3, "title": "tests", "is_plugin": False, "is_floating": False, "pane_x": 0, "pane_y": 20, "pane_columns": 100, "pane_rows": 20},
        ]
        targets = build_layout_calibration_targets(panes_grid)
        self.assertEqual(targets[0]["label"], "CENTER")
        self.assertEqual(len(targets), 4)
        self.assertAlmostEqual(targets[1]["nx"], 0.25, places=2)
        self.assertAlmostEqual(targets[1]["ny"], 0.25, places=2)
        self.assertAlmostEqual(targets[3]["nx"], 0.5, places=2)
        self.assertAlmostEqual(targets[3]["ny"], 0.75, places=2)

        single_pane = [{"id": 1, "is_plugin": False, "is_floating": False, "pane_x": 0, "pane_y": 0, "pane_columns": 100, "pane_rows": 40}]
        fallback_targets = build_layout_calibration_targets(single_pane)
        self.assertGreaterEqual(len(fallback_targets), 5)

        # 3. Render non-center target + done/pending markers
        rendered = render_calibration_frame(
            100,
            40,
            progress=0.5,
            target_nx=0.2,
            target_ny=0.8,
            all_targets=targets,
            active_index=2,
        )
        self.assertIn("✓", rendered)
        self.assertIn("·", rendered)

        # 4. Multi-point TUI reads live stream samples per target and fits cal_affine
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                stream_file = Path(tmp) / "cal_stream.jsonl"
                started: list[Path] = []
                stopped: list[str] = []
                target_pts = [
                    {"label": "CENTER", "nx": 0.5, "ny": 0.5},
                    {"label": "TOP-LEFT", "nx": 0.2, "ny": 0.2},
                    {"label": "BOTTOM-RIGHT", "nx": 0.8, "ny": 0.8},
                ]
                out_stream = io.StringIO()
                call_idx = [-1]

                def _fake_read(path: Path, off: int):
                    call_idx[0] += 1
                    # 2 reads per point: capture loop + tail
                    pt_i = min(len(target_pts) - 1, call_idx[0] // 2)
                    t = target_pts[pt_i]
                    return (
                        [{"detected": True, "raw_gaze_x": t["nx"] - 0.5, "raw_gaze_y": -(t["ny"] - 0.5)}],
                        off,
                    )

                with mock.patch("panemog.pet_eye._read_new_stream_samples", side_effect=_fake_read):
                    rc = run_eye_calibration_tui(
                        "demo",
                        queue_calibrate_fn=lambda _s, _d: None,
                        is_daemon_running_fn=lambda _s: True,
                        targets=target_pts,
                        start_stream_fn=lambda _s, p: started.append(p),
                        stop_stream_fn=lambda s: stopped.append(s),
                        settle_seconds=0.0,
                        capture_seconds_per_point=0.05,
                        hold_done_seconds=0.0,
                        stream=out_stream,
                        stream_path=stream_file,
                    )

                self.assertEqual(rc, 0)
                self.assertEqual(len(started), 1)
                self.assertEqual(stopped, ["demo"])
                saved_cfg = load_pet_eye_config("demo")
                self.assertIsNotNone(saved_cfg["cal_affine"])
                self.assertEqual(len(saved_cfg["cal_affine"]), 6)

                # 5. Eye daemon cal_stream_start forwards 6-D features into the stream
                save_pet_enabled("demo", True)
                save_pet_eye_config("demo", {"mode": "follow", "record": False})
                daemon_stream = Path(tmp) / "daemon_cal.jsonl"
                queue_eye_action("demo", {"sub": "cal_stream_start", "path": str(daemon_stream)})
                fake_overlay = _FakeOverlayProc()
                sample_feats = [0.12, -0.05, 0.22, -0.18, 0.04, -0.02]
                fake_eye = _FakeEyeProc(
                    [
                        {"ts": 50.0, "detected": True, "gaze_x": 0.25, "gaze_y": -0.35, "nx": 0.625, "ny": 0.675, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None, "features": sample_feats},
                    ]
                )
                with (
                    mock.patch("panemog.pet.get_frontmost_window_if_owner", return_value=(0.0, 0.0, 1000.0, 800.0)),
                    mock.patch("panemog.pet.query_wezterm_active_pane", return_value={"title": "demo | claude"}),
                    mock.patch("panemog.eye.list_panes", return_value=single_pane),
                    mock.patch("panemog.eye.list_tabs", return_value=[]),
                    mock.patch("panemog.eye.list_pane_states", return_value=[]),
                    mock.patch("panemog.pet.time.monotonic", side_effect=[10.0, 11.0, 12.0, 13.0]),
                    mock.patch("panemog.pet.time.sleep"),
                ):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=1,
                        spawn_overlay_fn=lambda _p: fake_overlay,
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )
                self.assertEqual(rc, 0)
                # follow mode: the eye daemon draws no reticle, so nothing reaches its overlay
                self.assertEqual(fake_overlay.stdin.lines, [])
                lines = [json.loads(ln) for ln in daemon_stream.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual(len(lines), 1)
                self.assertAlmostEqual(lines[0]["raw_gaze_x"], 0.25, places=4)
                self.assertAlmostEqual(lines[0]["raw_gaze_y"], -0.35, places=4)
                self.assertEqual(lines[0]["features"], sample_feats)

                # 6. 6-D standardized ridge regression + OneEuroFilter accuracy check
                rng_feats = [
                    [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
                    [-0.4, 0.2, -0.3, 0.1, -0.2, 0.1],
                    [0.4, 0.2, 0.3, 0.1, 0.2, 0.1],
                    [-0.4, -0.2, -0.3, -0.2, -0.2, -0.1],
                    [0.4, -0.2, 0.3, -0.2, 0.2, -0.1],
                    [0.0, 0.3, 0.0, 0.25, 0.0, 0.2],
                    [0.0, -0.3, 0.0, -0.25, 0.0, -0.2],
                ]
                f_pairs = []
                for f in rng_feats:
                    tnx = 0.5 + 0.4 * f[0] + 0.5 * f[2] + 0.2 * f[4]
                    tny = 0.5 - 0.35 * f[1] - 0.55 * f[3] - 0.15 * f[5]
                    f_pairs.append((f, tnx, tny))
                f_model, f_err = fit_feature_calibration(f_pairs, ridge=1e-4)
                self.assertLess(f_err, 1e-2)
                test_f = rng_feats[2]
                _, _, pred_nx, pred_ny = apply_calibration(0.0, 0.0, {"cal_model": f_model}, features=test_f)
                self.assertAlmostEqual(pred_nx, f_pairs[2][1], places=2)
                self.assertAlmostEqual(pred_ny, f_pairs[2][2], places=2)

                flt = OneEuroFilter(min_cutoff=0.9, beta=1.8)
                v0 = flt.filter(0.5, 0.0)
                v_jit = flt.filter(0.56, 0.06)
                self.assertEqual(v0, 0.5)
                self.assertLess(abs(v_jit - 0.5), 0.04)  # dampens small static jitter
                v_step = flt.filter(0.95, 0.12)
                self.assertGreater(v_step, v_jit + 0.1)  # tracks real saccade quickly

    def test_focus_mode_reticle_pane_locator_and_dwell_focus(self) -> None:
        panes = [
            {"id": 1, "is_plugin": False, "is_floating": False, "is_focused": True, "pane_x": 0, "pane_y": 0, "pane_columns": 50, "pane_rows": 40},
            {"id": 2, "is_plugin": False, "is_floating": False, "is_focused": False, "pane_x": 50, "pane_y": 0, "pane_columns": 50, "pane_rows": 40},
        ]
        win_rect = (0.0, 0.0, 1000.0, 800.0)

        pid1, r1 = locate_gaze_pane(250.0, 400.0, panes, win_rect)
        self.assertEqual(pid1, "1")
        self.assertEqual(r1, (0.0, 0.0, 500.0, 800.0))

        pid2, r2 = locate_gaze_pane(750.0, 400.0, panes, win_rect)
        self.assertEqual(pid2, "2")
        self.assertEqual(r2, (500.0, 0.0, 500.0, 800.0))

        # Edge fallback clamps gracefully to nearest pane
        pid_edge, _ = locate_gaze_pane(1020.0, 400.0, panes, win_rect)
        self.assertEqual(pid_edge, "2")

        # Dwell tracker skips already-focused pane, dwells, switches once, respects cooldown
        tracker = GazePaneFocusTracker(dwell_seconds=0.22, cooldown_seconds=0.15)
        self.assertEqual(tracker.step(1.0, "1", current_focused_id="1"), (None, 1.0))
        res0, prog0 = tracker.step(1.1, "2", current_focused_id="1")
        self.assertIsNone(res0)
        self.assertEqual(prog0, 0.0)
        res1, prog1 = tracker.step(1.25, "2", current_focused_id="1")
        self.assertIsNone(res1)
        self.assertGreater(prog1, 0.5)
        res2, prog2 = tracker.step(1.35, "2", current_focused_id="1")
        self.assertEqual(res2, "2")
        self.assertEqual(prog2, 1.0)
        # Cooldown prevents rapid bounce-back within 0.15s
        self.assertEqual(tracker.step(1.40, "1", current_focused_id="2"), (None, 0.0))

        # Daemon integration in focus mode
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_enabled("demo", True)
                save_pet_eye_config(
                    "demo",
                    {"mode": "focus", "record": False, "cal_x": 0.0, "cal_y": 0.0, "gain_x": 1.0, "gain_y": 1.0},
                )
                fake_overlay = _FakeOverlayProc()
                fake_eye = _FakeEyeProc(
                    [
                        {"ts": 10.0, "detected": True, "gaze_x": 0.5, "gaze_y": 0.0, "nx": 0.75, "ny": 0.5, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None},
                    ]
                )
                clock = [10.0]

                def _advance_sleep(_sec: float) -> None:
                    clock[0] += 0.30

                with (
                    mock.patch("panemog.pet.get_frontmost_window_if_owner", return_value=win_rect),
                    mock.patch("panemog.pet.query_wezterm_active_pane", return_value={"title": "demo | claude"}),
                    mock.patch("panemog.eye.list_panes", return_value=panes),
                    mock.patch("panemog.eye.list_tabs", return_value=[]),
                    mock.patch("panemog.eye.list_pane_states", return_value=[]),
                    mock.patch("panemog.eye.focus_pane_id", return_value=True) as mock_focus,
                    mock.patch("panemog.eye._acknowledge_pane_click", return_value=True) as mock_ack,
                    mock.patch("panemog.eye.set_pane_border_style", return_value=True) as mock_border,
                    mock.patch("panemog.eye.set_session_theme_mode", return_value=True) as mock_theme,
                    mock.patch("panemog.eye.get_left_click_count", return_value=1),
                    mock.patch("panemog.pet.time.monotonic", side_effect=lambda: clock[0]),
                    mock.patch("panemog.pet.time.sleep", side_effect=_advance_sleep),
                ):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=2,
                        spawn_overlay_fn=lambda _p: fake_overlay,
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )

                self.assertEqual(rc, 0)
                sent = [json.loads(line) for line in fake_overlay.stdin.lines]
                self.assertEqual(sent[0]["eye_mode"], "focus")
                self.assertTrue(sent[0]["eye_reticle"])
                self.assertNotIn("eye_pane_rect", sent[0])
                mock_focus.assert_called_once_with("demo", "terminal_2")
                mock_ack.assert_called_once_with("demo", "2", DEFAULT_CONFIG)
                self.assertEqual(
                    mock_border.call_args_list,
                    [
                        mock.call("demo", "terminal_1", "double"),
                        mock.call("demo", "terminal_1", "single"),
                        mock.call("demo", "terminal_2", "double"),
                        mock.call("demo", "terminal_2", "single"),
                    ],
                )
                self.assertEqual(
                    mock_theme.call_args_list,
                    [
                        mock.call("demo", "light"),
                        mock.call("demo", "dark"),
                    ],
                )

    def test_experimental_robotics_stabilizer_z_depth_and_click_calibration(self) -> None:
        # 1. Feature expansion: 8-D -> 10-D with Z-depth interactions & 6-D compat
        raw6 = [0.2, -0.1, 0.3, 0.15, 0.05, -0.05]
        self.assertEqual(len(expand_eye_features(raw6)), 6)
        raw8 = [0.2, -0.1, 0.3, 0.15, 0.05, -0.05, 0.4, 0.1]
        exp10 = expand_eye_features(raw8, flip_x=False, flip_y=False)
        self.assertEqual(len(exp10), 10)
        self.assertAlmostEqual(exp10[8], 0.3 * 0.4, places=6)   # yaw * inv_iod
        self.assertAlmostEqual(exp10[9], 0.15 * 0.4, places=6)  # pitch * inv_iod
        exp10_flip = expand_eye_features(raw8, flip_x=True, flip_y=True)
        self.assertAlmostEqual(exp10_flip[0], -0.2, places=6)
        self.assertAlmostEqual(exp10_flip[1], 0.1, places=6)
        self.assertAlmostEqual(exp10_flip[7], -0.1, places=6)

        # 2. 10-D Z-depth weighted ridge regression recovers lean-invariant gaze
        synthetic_raw8 = [
            [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            [-0.4, 0.2, -0.3, 0.2, -0.2, 0.1, -0.3, 0.05],
            [0.4, 0.2, 0.3, 0.2, 0.2, 0.1, -0.3, -0.05],
            [-0.4, -0.2, -0.3, -0.2, -0.2, -0.1, 0.5, 0.05],
            [0.4, -0.2, 0.3, -0.2, 0.2, -0.1, 0.5, -0.05],
            [0.2, 0.3, 0.2, 0.3, 0.1, 0.15, 0.25, 0.02],
            [-0.2, -0.3, -0.2, -0.3, -0.1, -0.15, -0.25, -0.02],
            [0.3, 0.0, 0.25, 0.0, 0.1, 0.0, 0.4, 0.0],
            [-0.3, 0.0, -0.25, 0.0, -0.1, 0.0, -0.4, 0.0],
            [0.0, 0.3, 0.0, 0.25, 0.0, 0.1, 0.4, 0.0],
            [0.0, -0.3, 0.0, -0.25, 0.0, -0.1, -0.4, 0.0],
        ]
        pairs_10 = []
        weights_10 = []
        for idx, rf in enumerate(synthetic_raw8):
            e = expand_eye_features(rf)
            tnx = 0.5 + 0.35 * e[0] + 0.45 * e[2] + 0.15 * e[6] + 0.30 * e[8]
            tny = 0.5 - 0.30 * e[1] - 0.40 * e[3] - 0.10 * e[6] + 0.25 * e[9]
            pairs_10.append((e, tnx, tny))
            weights_10.append(3.0 if idx < 7 else 1.0)
        model10, err10 = fit_feature_calibration(pairs_10, ridge=1e-4, weights=weights_10)
        self.assertEqual(len(model10["wx"]), 11)
        self.assertLess(err10, 1e-2)
        _, _, pnx, pny = apply_calibration(0.0, 0.0, {"cal_model": model10}, features=synthetic_raw8[3])
        self.assertAlmostEqual(pnx, pairs_10[3][1], places=2)
        self.assertAlmostEqual(pny, pairs_10[3][2], places=2)

        # 2b. Stationary-head 7-point calibration resists Z-depth/pose overfitting
        stationary_raw8 = [
            [0.16, 0.51, -0.01, -0.21, 0.02, -0.39, 0.37, 0.0],
            [-0.20, 0.58, -0.02, -0.21, 0.00, -0.36, 0.39, 0.0],
            [0.14, 0.55, -0.03, -0.20, 0.00, -0.36, 0.39, 0.0],
            [0.46, 0.54, -0.03, -0.20, 0.01, -0.36, 0.39, 0.0],
            [-0.18, 0.38, -0.01, -0.19, 0.00, -0.36, 0.39, 0.0],
            [0.13, 0.39, -0.02, -0.19, 0.01, -0.36, 0.40, 0.0],
            [0.39, 0.38, -0.03, -0.19, 0.01, -0.36, 0.40, 0.0],
        ]
        stat_targets = [
            (0.50, 0.50),
            (0.17, 0.25),
            (0.50, 0.25),
            (0.83, 0.25),
            (0.17, 0.75),
            (0.50, 0.75),
            (0.83, 0.75),
        ]
        stat_pairs = [(expand_eye_features(rf), tx, ty) for rf, (tx, ty) in zip(stationary_raw8, stat_targets)]
        stat_model, _ = fit_feature_calibration(stat_pairs)
        base_f = list(stationary_raw8[0])
        lean_f = list(base_f)
        lean_f[4] += 0.08
        lean_f[5] += 0.08
        lean_f[6] += 0.15
        _, _, bnx, bny = apply_calibration(0.0, 0.0, {"cal_model": stat_model}, features=base_f)
        _, _, lnx, lny = apply_calibration(0.0, 0.0, {"cal_model": stat_model}, features=lean_f)
        self.assertLess(abs(lnx - bnx), 0.05)
        self.assertLess(abs(lny - bny), 0.05)

        # 3. GazeStabilizer rejects 1-frame spikes, holds deadband, and tracks sustained saccades
        stab = GazeStabilizer(deadband_radius=0.05, ivt_vel_thresh=0.60)
        x0, y0 = stab.step(0.50, 0.50, 1.00)
        self.assertEqual((x0, y0), (0.50, 0.50))
        x1, y1 = stab.step(0.512, 0.492, 1.05)
        self.assertEqual((x1, y1), (x0, y0))
        xs, ys = stab.step(0.95, 0.10, 1.09)  # single-frame Vision spike must be ignored
        self.assertEqual((xs, ys), (x0, y0))
        stab.step(0.85, 0.50, 1.13)
        stab.step(0.85, 0.50, 1.17)
        x3, y3 = stab.step(0.85, 0.50, 1.21)
        self.assertGreater(x3, 0.65)

        # 4. OnlineClickCalibrator preserves explicit anchors and incorporates clicks
        cal = OnlineClickCalibrator(max_clicks=12, anchor_weight=3.0, click_weight=1.0)
        cal.seed_anchors(
            [
                {"features": synthetic_raw8[0], "nx": pairs_10[0][1], "ny": pairs_10[0][2]},
                {"features": synthetic_raw8[1], "nx": pairs_10[1][1], "ny": pairs_10[1][2]},
                {"features": synthetic_raw8[2], "nx": pairs_10[2][1], "ny": pairs_10[2][2]},
            ]
        )
        updated_model = cal.record_click(synthetic_raw8[4], pairs_10[4][1], pairs_10[4][2])
        self.assertIsNotNone(updated_model)
        assert updated_model is not None
        self.assertEqual(len(updated_model["wx"]), 11)

        # 5. Daemon focus mode snaps reticle toward pane centroid and learns from clicks
        panes = [
            {"id": 1, "is_plugin": False, "is_floating": False, "is_focused": True, "pane_x": 0, "pane_y": 0, "pane_columns": 50, "pane_rows": 40},
            {"id": 2, "is_plugin": False, "is_floating": False, "is_focused": False, "pane_x": 50, "pane_y": 0, "pane_columns": 50, "pane_rows": 40},
        ]
        win_rect = (0.0, 0.0, 1000.0, 800.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_enabled("demo", True)
                save_pet_eye_config(
                    "demo",
                    {
                        "mode": "focus",
                        "record": False,
                        "cal_anchors": [
                            {"features": synthetic_raw8[0], "nx": 0.5, "ny": 0.5},
                            {"features": synthetic_raw8[1], "nx": 0.2, "ny": 0.2},
                            {"features": synthetic_raw8[2], "nx": 0.8, "ny": 0.2},
                        ],
                    },
                )
                fake_overlay = _FakeOverlayProc()
                # Gaze lands at (0.60, 0.20) = (600, 160) inside pane 2 whose center is (750, 400)
                fake_eye = _FakeEyeProc(
                    [
                        {"ts": 10.0, "detected": True, "gaze_x": 0.2, "gaze_y": 0.6, "nx": 0.60, "ny": 0.20, "left_ear": 0.3, "right_ear": 0.3, "blink": False, "wink": None, "features": synthetic_raw8[7]},
                    ]
                )
                clicks = iter([5, 6, 6])
                c_clock = [10.0]

                def _step_sleep(_sec: float) -> None:
                    c_clock[0] += 0.15

                with (
                    mock.patch("panemog.pet.get_frontmost_window_if_owner", return_value=win_rect),
                    mock.patch("panemog.pet.query_wezterm_active_pane", return_value={"title": "demo | claude"}),
                    mock.patch("panemog.eye.list_panes", return_value=panes),
                    mock.patch("panemog.eye.list_tabs", return_value=[]),
                    mock.patch("panemog.eye.list_pane_states", return_value=[]),
                    mock.patch("panemog.eye.focus_pane_id", return_value=True),
                    mock.patch("panemog.eye._acknowledge_pane_click", return_value=True),
                    mock.patch("panemog.eye.set_pane_border_style", return_value=True),
                    mock.patch("panemog.eye.set_session_theme_mode", return_value=True),
                    mock.patch("panemog.eye.get_left_click_count", side_effect=lambda: next(clicks, 6)),
                    mock.patch("panemog.eye.get_mouse_location", return_value=(750.0, 400.0)),
                    mock.patch("panemog.pet.time.monotonic", side_effect=lambda: c_clock[0]),
                    mock.patch("panemog.pet.time.sleep", side_effect=_step_sleep),
                ):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=2,
                        spawn_overlay_fn=lambda _p: fake_overlay,
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )
                self.assertEqual(rc, 0)
                sent = [json.loads(line) for line in fake_overlay.stdin.lines]
                # Reticle snaps to the exact pane center (750, 400)
                self.assertEqual(sent[0]["x"], 750.0)
                self.assertEqual(sent[0]["y"], 400.0)
                # Click on iter 1 fitted and persisted a 10-D cal_model
                persisted = load_pet_eye_config("demo")
                self.assertIsNotNone(persisted["cal_model"])
                self.assertEqual(len(persisted["cal_model"]["wx"]), 11)

    def test_calibrate_if_active_skips_when_off_and_runs_when_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config("demo", {"mode": "off"})
                with mock.patch("panemog.eye.new_pane") as m_pane:
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = pet_main(["eye", "calibrate", "--if-active", "-s", "demo", "--json"])
                self.assertEqual(rc, 0)
                m_pane.assert_not_called()
                self.assertTrue(json.loads(out.getvalue())["skipped"])

                save_pet_eye_config("demo", {"mode": "focus"})
                with (
                    mock.patch("panemog.eye.list_panes", return_value=[]),
                    mock.patch("panemog.eye.list_tabs", return_value=[]),
                    mock.patch("panemog.eye.new_pane", return_value=(True, "terminal_99")) as m_pane,
                    redirect_stdout(io.StringIO()),
                ):
                    rc2 = pet_main(["eye", "calibrate", "--if-active", "-s", "demo"])
                self.assertEqual(rc2, 0)
                m_pane.assert_called_once()

    def test_sota_10d_features_calibration_and_runtime_resolution(self) -> None:
        # 1. SOTA 10-D->15-D feature expansion & axis flips (with Y-curvature + corner coupling)
        sota10 = [0.2, -0.3, 0.15, -0.05, 0.1, -0.2, 0.25, -0.1, 0.08, -0.04]
        exp = expand_eye_features(sota10)
        self.assertEqual(len(exp), 15)
        self.assertEqual(exp[:10], sota10)
        self.assertAlmostEqual(exp[10], (-0.3) ** 2, places=6)
        self.assertAlmostEqual(exp[11], (-0.2) ** 2, places=6)
        self.assertAlmostEqual(exp[12], (-0.1) ** 2, places=6)
        self.assertAlmostEqual(exp[13], 0.2 * (-0.3), places=6)
        self.assertAlmostEqual(exp[14], 0.1 * (-0.2), places=6)
        fx = expand_eye_features(sota10, flip_x=True, flip_y=False)
        self.assertEqual(fx[:10], [-0.2, -0.3, -0.15, -0.05, -0.1, -0.2, -0.25, -0.1, -0.08, -0.04])
        self.assertAlmostEqual(fx[13], (-0.2) * (-0.3), places=6)
        fy = expand_eye_features(sota10, flip_x=False, flip_y=True)
        self.assertEqual(fy[:10], [0.2, 0.3, 0.15, 0.05, 0.1, 0.2, 0.25, 0.1, 0.08, 0.04])
        self.assertAlmostEqual(fy[14], 0.1 * 0.2, places=6)

        # 2. Multi-modal 15-D SOTA fusion regression fits nonlinear Y-curvature + corner coupling
        sota_pairs = []
        for idx in range(28):
            a = -0.5 + idx * (1.0 / 27.0)
            b = -0.4 + ((idx * 5) % 11) * 0.08
            f = [
                a * 0.8,
                b * 0.7,
                -a * 0.4,
                -b * 0.3,
                a * 0.3,
                -b * 0.25,
                a * 0.35,
                -b * 0.2,
                a * 0.15,
                b * 0.12,
            ]
            fv = expand_eye_features(f)
            tnx = max(0.05, min(0.95, 0.5 + 0.45 * fv[0] + 0.15 * fv[4] + 0.10 * fv[6] - 0.18 * fv[13]))
            tny = max(0.05, min(0.95, 0.5 + 0.40 * fv[1] - 0.15 * fv[5] + 0.55 * fv[10] + 0.20 * fv[11]))
            sota_pairs.append((fv, tnx, tny))
        sota_model, sota_err = fit_feature_calibration(sota_pairs, ridge=1e-4)
        self.assertEqual(len(sota_model["wx"]), 16)
        self.assertLess(sota_err, 0.02)

        # 3. Runtime readiness + single neural engine resolution
        with tempfile.TemporaryDirectory() as tmp:
            st_empty = sota_runtime_status(cache_dir=tmp)
            self.assertFalse(st_empty["ready"])
            for legacy in ("auto", "sota", "vision", "unigaze"):
                self.assertEqual(resolve_eye_tracker_cmd({"engine": legacy}, cache_dir=tmp), ([], "unigaze"))

            venv_py = sota_venv_dir(tmp) / "bin" / "python"
            venv_py.parent.mkdir(parents=True, exist_ok=True)
            venv_py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            venv_py.chmod(0o755)
            models = sota_models_dir(tmp)
            models.mkdir(parents=True, exist_ok=True)
            with (models / "face_landmarker.task").open("wb") as f:
                f.truncate(150_000)
            (models / "unigaze_b16.onnx").write_bytes(b"graph")
            with (models / "unigaze_b16.onnx.data").open("wb") as f:
                f.truncate(1_200_000)

            st_ready = sota_runtime_status(cache_dir=tmp)
            self.assertTrue(st_ready["ready"])
            self.assertFalse(sota_runtime_status(cache_dir=tmp, model="unigaze_h14")["ready"])
            cmd, eng = resolve_eye_tracker_cmd({"engine": "vision"}, cache_dir=tmp)
            self.assertEqual(eng, "unigaze")
            self.assertEqual(cmd[0], str(venv_py))
            self.assertEqual(cmd[-2:], ["--model", "unigaze_b16"])
            full = eye_tracker_cmd({"fps": 20, "camera": "Studio", "hfov": 100}, cache_dir=tmp)
            self.assertIn("--hfov", full)
            self.assertEqual(full[full.index("--camera") + 1], "Studio")

    def test_pet_eye_setup_and_engine_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                # Pre-seed stale calibration and a legacy engine that must normalize/clear
                save_pet_eye_config(
                    "demo",
                    {"mode": "off", "engine": "vision", "cal_model": {"wx": [0.5] + [0.0] * 10, "wy": [0.5] + [0.0] * 10}},
                )
                self.assertEqual(load_pet_eye_config("demo")["engine"], "unigaze")
                with (
                    mock.patch(
                        "panemog.eye.setup_sota_eye_runtime",
                        return_value={"ok": True, "engine": "unigaze", "model": "unigaze_b16", "infer_ms": 22.0},
                    ) as m_setup,
                    mock.patch("panemog.eye.queue_eye_action") as m_queue,
                ):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = pet_main(["eye", "setup", "-s", "demo", "--json"])
                self.assertEqual(rc, 0)
                self.assertTrue(json.loads(out.getvalue())["ok"])
                self.assertIsNone(m_setup.call_args.kwargs["progress"])  # no bar in JSON mode
                m_queue.assert_called_with("demo", {"sub": "reload"})
                self.assertIsNone(load_pet_eye_config("demo")["cal_model"])

                # Switching to an installed model saves config
                with (
                    mock.patch("panemog.eye.sota_runtime_status", return_value={"ready": True}),
                    mock.patch("panemog.eye.queue_eye_action"),
                    redirect_stdout(io.StringIO()),
                ):
                    rc_e = pet_main(["eye", "model", "unigaze_h14", "-s", "demo", "--json"])
                self.assertEqual(rc_e, 0)
                self.assertEqual(load_pet_eye_config("demo")["model"], "unigaze_h14")

                # Unknown / uninstalled models fail cleanly in JSON mode
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(pet_main(["eye", "model", "nope", "-s", "demo", "--json"]), 2)
                with (
                    mock.patch("panemog.eye.sota_runtime_status", return_value={"ready": False}),
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(pet_main(["eye", "model", "unigaze_l16", "-s", "demo", "--json"]), 2)

    def test_first_enable_requires_setup_and_never_downloads_silently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config("demo", {"mode": "off"})
                with (
                    mock.patch("panemog.eye.sota_runtime_status", return_value={"ready": False}),
                    mock.patch("panemog.eye.setup_sota_eye_runtime") as m_setup,
                    mock.patch("panemog.eye.queue_eye_action") as m_queue,
                ):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = pet_main(["eye", "focus", "-s", "demo", "--json"])
                self.assertEqual(rc, 2)
                self.assertEqual(json.loads(out.getvalue())["error"], "eye_runtime_missing")
                m_setup.assert_not_called()
                m_queue.assert_not_called()
                self.assertEqual(load_pet_eye_config("demo")["mode"], "off")

                # --yes accepts the download, runs setup, then enables focus mode
                with (
                    mock.patch("panemog.eye.sota_runtime_status", return_value={"ready": False}),
                    mock.patch("panemog.eye.eye_download_plan", return_value={
                        "ready": False, "label": "UniGaze-B", "total_mb": 350, "disk_mb": 1050,
                        "license_url": "https://example.invalid/LICENSE",
                    }),
                    mock.patch(
                        "panemog.eye.setup_sota_eye_runtime",
                        return_value={"ok": True, "model": "unigaze_b16", "infer_ms": 22.0},
                    ) as m_setup2,
                    mock.patch("panemog.eye.queue_eye_action"),
                    mock.patch("panemog.eye.load_pet_enabled", return_value=True),
                    redirect_stdout(io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc2 = pet_main(["eye", "focus", "-s", "demo", "--yes"])
                self.assertEqual(rc2, 0)
                m_setup2.assert_called_once()
                self.assertEqual(load_pet_eye_config("demo")["mode"], "focus")

    def test_resumable_pinned_download_and_progress_bar(self) -> None:
        import hashlib as _hl
        import http.server
        import threading

        payload = os.urandom(3_000_000)
        digest = _hl.sha256(payload).hexdigest()

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:
                rng = self.headers.get("Range")
                start = int(rng.split("=")[1].split("-")[0]) if rng else 0
                body = payload[start:]
                self.send_response(206 if rng else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/w.bin"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "w.bin"
                # Simulate an interrupted earlier download: resume must append, not restart
                (Path(tmp) / "w.bin.part").write_bytes(payload[:1_000_000])
                seen: list[tuple[int, int]] = []
                _download_file(url, dest, sha256=digest, progress=lambda d, t: seen.append((d, t)))
                self.assertEqual(dest.read_bytes(), payload)
                self.assertFalse((Path(tmp) / "w.bin.part").exists())
                self.assertGreaterEqual(seen[0][0], 1_000_000)
                self.assertEqual(seen[-1], (3_000_000, 3_000_000))

                # Hash mismatch never lands a file and discards the partial
                bad = Path(tmp) / "bad.bin"
                with self.assertRaises(ValueError):
                    _download_file(url, bad, sha256="0" * 64)
                self.assertFalse(bad.exists())
                self.assertFalse((Path(tmp) / "bad.bin.part").exists())
        finally:
            srv.shutdown()
            srv.server_close()

        class _TTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        buf = _TTY()
        bar = EyeSetupProgress(buf, total_steps=5)
        bar.begin("UniGaze-B weights")
        bar._rate, bar._rate_t = 50e6, time.monotonic()
        bar.bytes(173_000_000, 346_000_000)
        bar.done("verified")
        text = buf.getvalue()
        self.assertIn("[1/5] UniGaze-B weights", text)
        self.assertIn(" 50%", text)
        self.assertIn("173/346 MB", text)
        self.assertIn("ETA 0:03", text)
        self.assertIn("✓ verified", text)

    def test_tracker_screen_geometry(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("_trk", SOTA_TRACKER_SOURCE_PATH)
        trk = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(trk)
        screen = (600.0, 340.0)
        # Looking straight into the lens lands above the screen's top-centre
        nx, ny = trk.screen_hit((0.0, 0.0, 600.0), (0.0, 0.0, -1.0), screen, 8.0)
        self.assertAlmostEqual(nx, 0.5)
        self.assertLess(ny, 0.0)
        # Ray toward camera-frame (-150, 178) mm on the screen plane -> user's right half, middle row
        d = [-150.0, 178.0, -600.0]
        nrm = math.sqrt(sum(v * v for v in d))
        nx2, ny2 = trk.screen_hit((0.0, 0.0, 600.0), [v / nrm for v in d], screen, 8.0)
        self.assertAlmostEqual(nx2, 0.75, places=6)
        self.assertAlmostEqual(ny2, 0.5, places=6)

    @unittest.skipUnless(sota_runtime_status()["ready"], "UniGaze eye-tracking runtime not installed")
    def test_sota_tracker_self_test_when_installed(self) -> None:
        st = sota_runtime_status()
        res = subprocess.run(
            [st["venv_python"], st["script_path"], "--self-test", "--models-dir", st["models_dir"]],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(res.returncode, 0)
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["engine"], "unigaze")
        self.assertEqual(payload["feat_dim"], 768)

    def test_smooth_pursuit_path_render_calibration_and_topbar(self) -> None:
        # 1. Pursuit path starts and ends at center and sweeps corners
        self.assertEqual(evaluate_pursuit_path(0.0), (0.50, 0.50))
        self.assertEqual(evaluate_pursuit_path(1.0), (0.50, 0.50))
        sampled = [evaluate_pursuit_path(i / 40.0) for i in range(41)]
        self.assertLess(min(p[0] for p in sampled), 0.10)
        self.assertGreater(max(p[0] for p in sampled), 0.90)
        self.assertLess(min(p[1] for p in sampled), 0.10)
        self.assertGreater(max(p[1] for p in sampled), 0.90)
        pct_steps = [evaluate_pursuit_path(i / 100.0) for i in range(101)]
        max_step = max(
            ((pct_steps[i + 1][0] - pct_steps[i][0]) ** 2 + (pct_steps[i + 1][1] - pct_steps[i][1]) ** 2) ** 0.5
            for i in range(100)
        )
        self.assertLess(max_step, 0.16)
        self.assertEqual(evaluate_pursuit_path(0.13), evaluate_pursuit_path(0.14))

        # 2. Pursuit TUI frame renders glowing orb, trail, progress bar, and disclaimer
        frame = render_pursuit_frame(
            100,
            30,
            progress=0.5,
            target_nx=0.9,
            target_ny=0.2,
            trail=[(0.82, 0.2), (0.86, 0.2)],
        )
        self.assertTrue(frame.startswith("\x1b[?2026h"))
        self.assertTrue(frame.endswith("\x1b[?2026l"))
        self.assertNotIn("\x1b[2J", frame)
        self.assertEqual(frame.count("\x1b[1;1H"), 1)
        self.assertIn(EYE_CALIBRATION_DISCLAIMER, frame)
        self.assertIn("◉", frame)
        self.assertIn("FOLLOW ME WITH YOUR EYES", frame)
        self.assertIn("50%", frame)
        done_frame = render_pursuit_frame(100, 30, progress=1.0, done=True)
        self.assertNotIn("FOLLOW ME WITH YOUR EYES", done_frame)

        # Pre-roll explains the run, then counts down on the resting dot.
        from panemog.pet_eye import PURSUIT_INTRO_LINES, eye_is_calibrated

        intro_frame = render_pursuit_frame(100, 30, intro=PURSUIT_INTRO_LINES, status="GET READY")
        self.assertIn("Keep your head still", intro_frame)
        self.assertNotIn("FOLLOW ME WITH YOUR EYES", intro_frame)
        cd_frame = render_pursuit_frame(100, 30, countdown=3, status="IT STARTS MOVING IN 3")
        self.assertIn("█████", cd_frame)
        self.assertIn("IT STARTS MOVING IN 3", cd_frame)
        self.assertFalse(eye_is_calibrated({"cal_model": None, "cal_affine": None, "cal_anchors": []}))
        self.assertTrue(eye_is_calibrated({"cal_model": {"w": [1.0]}}))

        # 3. Topbar line renders hotkey strip cleanly without wrapping
        wide = render_eye_topbar_line(120, mode="focus", rec=True, engine="sota")
        warming = render_eye_topbar_line(180, boot={"pending": True, "remaining": 14.2, "eta": 22.0})
        from panemog.pet_eye import render_eye_boot_card

        card = render_eye_boot_card(60, 12, {"pending": True, "remaining": 9.5, "eta": 22.0})
        self.assertIn("WARMING UP EYE TRACKING", card)
        self.assertIn("0:10", card)
        self.assertIn("Esc / q", card)
        self.assertIn("EYE FOCUS", warming)  # already tracking on CPU
        self.assertIn("GPU [", warming)
        self.assertIn("0:15", warming)
        self.assertIn("Cmd+R", warming)  # hotkeys stay visible while the GPU loads
        self.assertIn("EYE FOCUS", wide)
        self.assertIn("Cmd+R", wide)
        self.assertIn("RECALIBRATE", wide)
        self.assertIn("Cmd+E", wide)
        self.assertIn("STOP", wide)
        narrow = render_eye_topbar_line(24, mode="focus", rec=False, engine="vision")
        self.assertIn("EYE FOCUS", narrow)

        # Eye daemon notices replace the GPU segment in amber, and expire on their own
        noticed = render_eye_topbar_line(180, boot={"pending": True, "remaining": 14.2, "eta": 22.0}, notice="Eye calibrated ★")
        self.assertIn("EYE CALIBRATED ★", noticed)
        self.assertNotIn("GPU [", noticed)
        self.assertIn("Cmd+R", noticed)
        from panemog.pet_eye import read_eye_notice, write_eye_notice

        with tempfile.TemporaryDirectory() as tmp:
            write_eye_notice("demo", "voice in use", ttl=2.0, base_dir=Path(tmp))
            self.assertEqual(read_eye_notice("demo", Path(tmp)), "voice in use")
            self.assertIsNone(read_eye_notice("demo", Path(tmp), now=time.time() + 5.0))

        # 4. Realtime smooth-pursuit calibration compensates lag and fits 15-D SOTA model
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                stream_file = Path(tmp) / "pursuit_stream.jsonl"
                clock = [100.0]
                sweep_dur = 2.0
                lag = 0.10

                def _sleep_and_emit(sec: float) -> None:
                    clock[0] += sec
                    t_now = clock[0]
                    frac_lag = max(0.0, min(1.0, (t_now - lag - 100.0) / sweep_dur))
                    tx, ty = evaluate_pursuit_path(frac_lag)
                    dx = (tx - 0.5) / 0.45
                    dy = (ty - 0.5) / 0.40
                    # Invert curved Y response lightly so 10-D->15-D fit learns target directly
                    f = [
                        dx * 0.9,
                        dy * 0.8 - 0.12 * (dy ** 2),
                        -dx * 0.4,
                        -dy * 0.3,
                        dx * 0.3,
                        -dy * 0.25,
                        dx * 0.35,
                        -dy * 0.2,
                        0.0,
                        0.0,
                    ]
                    row = {
                        "ts": t_now,
                        "detected": True,
                        "gaze_x": tx * 2.0 - 1.0,
                        "gaze_y": 1.0 - ty * 2.0,
                        "left_ear": 0.3,
                        "right_ear": 0.3,
                        "blink": False,
                        "features": f,
                    }
                    with stream_file.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(row) + "\n")

                tui_out = io.StringIO()
                rc = run_eye_pursuit_calibration_tui(
                    "demo",
                    is_daemon_running_fn=lambda _s: True,
                    settle_seconds=0.0,
                    pursuit_seconds=sweep_dur,
                    hold_done_seconds=0.0,
                    lag_seconds=lag,
                    stream=tui_out,
                    start_stream_fn=lambda _s, _p: None,
                    stop_stream_fn=lambda _s: None,
                    stream_path=stream_file,
                    clock_fn=lambda: clock[0],
                    sleep_fn=_sleep_and_emit,
                )
                self.assertEqual(rc, 0)
                saved = load_pet_eye_config("demo")
                self.assertIsNotNone(saved["cal_model"])
                self.assertEqual(len(saved["cal_model"]["wx"]), 16)
                self.assertEqual(len(saved["cal_anchors"]), 16)
                self.assertEqual(len(saved["cal_anchors"][0]["features"]), 10)

    def test_y_axis_stabilizer_auto_lag_and_axis_aware_ridge(self) -> None:
        # 1. Axis-aware 15-D ridge keeps cross-axis X weights small in wy while fitting Y-curvature
        pairs = []
        for idx in range(36):
            ax = -0.6 + (idx % 6) * 0.24
            ay = -0.5 + (idx // 6) * 0.20
            # Include slight correlation between X and head pose to stress cross-axis leakage
            f = [
                ax * 0.8,
                ay * 0.7,
                -ax * 0.4,
                -ay * 0.3,
                ax * 0.35,
                -ay * 0.25,
                ax * 0.30,
                -ay * 0.20,
                ax * 0.15 + ay * 0.05,
                ay * 0.12 + ax * 0.02,
            ]
            fv = expand_eye_features(f)
            tnx = max(0.05, min(0.95, 0.5 + 0.45 * fv[0] + 0.15 * fv[4]))
            tny = max(0.05, min(0.95, 0.5 + 0.45 * fv[1] - 0.15 * fv[5] + 0.50 * fv[10]))
            pairs.append((fv, tnx, tny))
        model, fit_err = fit_feature_calibration(pairs, ridge=0.45)
        self.assertLess(fit_err, 0.02)
        self.assertLess(abs(model["wy"][1]), 0.08)
        self.assertLess(abs(model["wy"][3]), 0.08)
        self.assertGreater(abs(model["wy"][11]), 0.10)

        # 2. Auto-lag estimation recovers 250ms lag & trims poisoned startup outliers from anchors
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                stream_file = Path(tmp) / "autolag_stream.jsonl"
                clock = [200.0]
                sweep_dur = 4.0
                true_lag = 0.25

                def _sleep_emit(sec: float) -> None:
                    clock[0] += sec
                    t_now = clock[0]
                    elapsed = t_now - 200.0
                    if elapsed < 0.25:
                        # Poisoned gaze jump while eyes snap from text prompt
                        f = [3.5, -3.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
                        gx, gy = 1.0, -1.0
                    else:
                        frac_lag = max(0.0, min(1.0, (t_now - true_lag - 200.0) / sweep_dur))
                        tx, ty = evaluate_pursuit_path(frac_lag)
                        dx = (tx - 0.5) / 0.45
                        dy = (ty - 0.5) / 0.40
                        f = [
                            dx * 0.9,
                            dy * 0.8 - 0.14 * (dy ** 2),
                            -dx * 0.4,
                            -dy * 0.3,
                            dx * 0.3,
                            -dy * 0.25,
                            dx * 0.35,
                            -dy * 0.2,
                            0.0,
                            0.0,
                        ]
                        gx, gy = tx * 2.0 - 1.0, 1.0 - ty * 2.0
                    row = {
                        "ts": t_now,
                        "detected": True,
                        "gaze_x": gx,
                        "gaze_y": gy,
                        "left_ear": 0.3,
                        "right_ear": 0.3,
                        "blink": False,
                        "features": f,
                    }
                    with stream_file.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(row) + "\n")

                tui_out = io.StringIO()
                rc = run_eye_pursuit_calibration_tui(
                    "demo",
                    is_daemon_running_fn=lambda _s: True,
                    settle_seconds=0.0,
                    pursuit_seconds=sweep_dur,
                    hold_done_seconds=0.0,
                    lag_seconds=0.10,
                    auto_lag=True,
                    stream=tui_out,
                    start_stream_fn=lambda _s, _p: None,
                    stop_stream_fn=lambda _s: None,
                    stream_path=stream_file,
                    clock_fn=lambda: clock[0],
                    sleep_fn=_sleep_emit,
                )
                self.assertEqual(rc, 0)
                self.assertIn("lag 250ms", tui_out.getvalue())
                saved = load_pet_eye_config("demo")
                self.assertEqual(len(saved["cal_anchors"]), 16)
                self.assertTrue(all(abs(a["features"][0]) < 2.0 for a in saved["cal_anchors"]))

                # Evaluate prediction accuracy at top/bottom centerline (dy = -1.0 and +1.0)
                for ty_chk in (0.10, 0.90):
                    dy = (ty_chk - 0.5) / 0.40
                    f_chk = [0.0, dy * 0.8 - 0.14 * (dy ** 2), 0.0, -dy * 0.3, 0.0, -dy * 0.25, 0.0, -dy * 0.2, 0.0, 0.0]
                    _, _, _px, py = apply_calibration(0.0, 0.0, saved, features=f_chk)
                    self.assertLess(abs(py - ty_chk), 0.06)

        # 3. Anisotropic GazeStabilizer: 5-frame Y median rejects 2-frame vertical eyelid spikes
        stab = GazeStabilizer()
        stab.step(0.50, 0.50, 1.00)
        stab.step(0.50, 0.50, 1.04)
        ax0, ay0 = stab.step(0.50, 0.50, 1.08)
        self.assertEqual((ax0, ay0), (0.50, 0.50))
        # Two-frame vertical eyelid spike -> rejected by 5-frame Y median
        stab.step(0.50, 0.88, 1.12)
        _, y_sp = stab.step(0.50, 0.88, 1.16)
        self.assertEqual(y_sp, 0.50)
        # Return to steady + gentle vertical drift within elliptical Y deadband stays locked
        stab.step(0.50, 0.50, 1.20)
        stab.step(0.50, 0.55, 1.24)
        _, y_drift = stab.step(0.50, 0.56, 1.28)
        self.assertLess(abs(y_drift - 0.50), 0.04)
        # Sustained 3-frame vertical saccade breaks through cleanly
        stab.step(0.50, 0.88, 1.32)
        stab.step(0.50, 0.88, 1.36)
        _, y_sac = stab.step(0.50, 0.88, 1.40)
        self.assertGreater(y_sac, 0.65)

    def test_eye_focus_locks_pane_while_extra_mouse_button_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pet_eye_config("demo", {"mode": "focus", "record": False, "gain_x": 1.0, "gain_y": 1.0})
                fake_overlay = _FakeOverlayProc()
                eye_lines = [
                    {"detected": True, "gaze_x": 0.65, "gaze_y": 0.0, "blink": False, "ts": 1.0},
                    {"detected": True, "gaze_x": 0.65, "gaze_y": 0.0, "blink": False, "ts": 1.4},
                ]
                fake_eye = _FakeEyeProc(eye_lines)
                panes = [
                    {"id": "terminal_1", "pane_x": 0, "pane_y": 0, "pane_columns": 60, "pane_rows": 40, "is_focused": True, "is_plugin": False},
                    {"id": "terminal_2", "pane_x": 60, "pane_y": 0, "pane_columns": 60, "pane_rows": 40, "is_focused": False, "is_plugin": False},
                ]
                win_rect = (0.0, 0.0, 1200.0, 800.0)
                clock = [100.0]

                def _advance_sleep(_sec: float) -> None:
                    clock[0] += 0.40

                with (
                    mock.patch("panemog.pet.get_frontmost_window_if_owner", return_value=win_rect),
                    mock.patch("panemog.pet.query_wezterm_active_pane", return_value={"title": "demo | claude"}),
                    mock.patch("panemog.eye.list_panes", return_value=panes),
                    mock.patch("panemog.eye.list_tabs", return_value=[]),
                    mock.patch("panemog.eye.list_pane_states", return_value=[]),
                    mock.patch("panemog.eye.focus_pane_id", return_value=True) as mock_focus,
                    mock.patch("panemog.eye._acknowledge_pane_click", return_value=True),
                    mock.patch("panemog.eye.set_pane_border_style", return_value=True),
                    mock.patch("panemog.eye.set_session_theme_mode", return_value=True),
                    mock.patch("panemog.eye.get_left_click_count", return_value=1),
                    mock.patch("panemog.eye.is_mouse_button_down", side_effect=lambda b: b == 4),
                    mock.patch("panemog.pet.time.monotonic", side_effect=lambda: clock[0]),
                    mock.patch("panemog.pet.time.sleep", side_effect=_advance_sleep),
                ):
                    rc = run_eye_daemon(
                        "demo",
                        DEFAULT_CONFIG,
                        max_iterations=2,
                        spawn_overlay_fn=lambda _p: fake_overlay,
                        binary_path=Path("/fake/pet"),
                        spawn_eye_fn=lambda _p, _cfg: fake_eye,
                        eye_binary_path=Path("/fake/eye"),
                    )

                self.assertEqual(rc, 0)
                mock_focus.assert_not_called()
                sent = [json.loads(line) for line in fake_overlay.stdin.lines]
                self.assertTrue(sent)
                self.assertTrue(all(frame.get("eye_reticle") for frame in sent))
                self.assertTrue(all(frame.get("eye_dwell") == 0.0 for frame in sent))



class TestGazeCursorFilter(unittest.TestCase):
    def test_fixation_smooth_saccade_fast_outlier_ignored(self) -> None:
        import random

        from panemog.pet_eye import GazeCursorFilter

        rng = random.Random(1)
        f = GazeCursorFilter()
        t = 0.0
        pts = []
        for _ in range(60):
            t += 1 / 30
            pts.append(f.step(0.3 + rng.gauss(0, 0.015), 0.3 + rng.gauss(0, 0.015), t))
        tail = [p[0] for p in pts[20:]]
        mean = sum(tail) / len(tail)
        sd = (sum((v - mean) ** 2 for v in tail) / len(tail)) ** 0.5
        self.assertLess(sd, 0.008)  # fixation jitter well under the 0.015 input noise
        for _ in range(2):
            t += 1 / 30
            x, y = f.step(0.7, 0.6, t)
        self.assertAlmostEqual(x, 0.7, places=2)  # saccade lands within 2 samples
        g = GazeCursorFilter()
        g.step(0.3, 0.3, 0.0)
        self.assertEqual(g.step(0.9, 0.9, 0.033), (0.3, 0.3))  # lone outlier ignored
        self.assertEqual(g.step(0.3, 0.3, 0.066), (0.3, 0.3))


if __name__ == "__main__":
    unittest.main()
