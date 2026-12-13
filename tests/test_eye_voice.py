from __future__ import annotations

import time
import unittest

from panemog import eye_voice
from panemog.eye_voice import F5, VoiceFollower, find_send_it


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class TestSendIt(unittest.TestCase):
    def test_detects_phrase_and_ignores_baseline(self) -> None:
        screen = "│ > fix the flaky test please, send it. │\n"
        self.assertEqual(find_send_it(screen), len(", send it."))
        self.assertIsNone(find_send_it("> keep going\n"))
        old = "agent said: then send it"
        self.assertIsNone(find_send_it(old + "\n> \n", baseline={old}))


class TestVoiceFollower(unittest.TestCase):
    def setUp(self) -> None:
        self.writes: list[tuple[str, tuple[int, ...]]] = []
        self.cues: list[str] = []
        self.screen = ""
        self.clock = FakeClock()
        self._orig_finalize = eye_voice.FINALIZE_S
        self._orig_dwell = eye_voice.START_DWELL_S
        self._orig_grace = (eye_voice.STOP_GRACE_S, eye_voice.RESTART_COOLDOWN_S)
        eye_voice.FINALIZE_S = 0.0
        eye_voice.START_DWELL_S = 0.0
        eye_voice.STOP_GRACE_S = 0.0
        eye_voice.RESTART_COOLDOWN_S = 0.0
        self._orig_handoff = eye_voice.AGY_HANDOFF_S
        eye_voice.AGY_HANDOFF_S = 0.0

    def tearDown(self) -> None:
        eye_voice.FINALIZE_S = self._orig_finalize
        eye_voice.START_DWELL_S = self._orig_dwell
        eye_voice.STOP_GRACE_S, eye_voice.RESTART_COOLDOWN_S = self._orig_grace
        eye_voice.AGY_HANDOFF_S = self._orig_handoff

    def _vf(self, claude_ready: bool = True) -> VoiceFollower:
        return VoiceFollower(
            "demo",
            write_bytes_fn=lambda _s, pane, *b: self.writes.append((pane, tuple(b))),
            dump_screen_fn=lambda _s, _p: self.screen,
            cue_fn=self.cues.append,
            claude_ready_fn=lambda: claude_ready,
            claude_enable_fn=lambda: False,
            clock=self.clock,
        )

    def _tick(self, vf: VoiceFollower, focused: str | None, closed: bool = False, **kw) -> None:
        vf.tick(
            enabled=kw.get("enabled", True),
            focused_pane=focused,
            pane_agent={"1": "agy", "2": "codex", "3": "claude"},
            pane_status=kw.get("status", {"1": "idle", "2": "idle", "3": "idle"}),
            eyes_closed=closed,
        )

    def test_agy_follows_focus_and_blink_sends(self) -> None:
        vf = self._vf()
        self._tick(vf, "1")
        self.assertEqual(vf.active_pane, "1")
        self.assertEqual(self.writes[-1], ("terminal_1", F5))
        self._tick(vf, "2")  # codex: no voice, agy turned off
        self.assertIsNone(vf.active_pane)
        self.assertEqual(self.writes[-1], ("terminal_1", F5))
        self._tick(vf, "1")
        self._tick(vf, "1", closed=True)
        self.clock.t += 0.3
        self._tick(vf, "1", closed=True)
        self.assertIn("arm", self.cues)
        self.clock.t += 0.4
        self._tick(vf, "1", closed=True)
        self.assertIn("sent", self.cues)
        time.sleep(0.05)
        self.assertEqual(self.writes[-1], ("terminal_1", (13,)))

    def test_agy_waits_for_stream_handoff_and_retries_when_busy(self) -> None:
        eye_voice.AGY_HANDOFF_S = 2.5
        vf = VoiceFollower(
            "demo",
            write_bytes_fn=lambda _s, pane, *b: self.writes.append((pane, tuple(b))),
            dump_screen_fn=lambda _s, _p: self.screen,
            cue_fn=self.cues.append,
            claude_ready_fn=lambda: True,
            claude_enable_fn=lambda: False,
            clock=self.clock,
        )
        agents = {"1": "agy", "4": "agy"}
        idle = {"1": "idle", "4": "idle"}

        def tick(p: str) -> None:
            vf.tick(enabled=True, focused_pane=p, pane_agent=agents, pane_status=idle, eyes_closed=False)

        tick("1")
        self.assertEqual(vf.active_pane, "1")
        tick("4")  # stop agy on 1; the stream is not free yet
        self.assertIsNone(vf.active_pane)
        self.clock.t += 1.0
        tick("4")
        self.assertIsNone(vf.active_pane)  # still inside the hand-off window
        self.clock.t += 2.0
        tick("4")
        self.assertEqual(vf.active_pane, "4")
        # agy reports the stream is still busy -> discard with Esc and back off
        self.screen = "Could not start transcription: another session on this account is already using voice input"
        self.clock.t += 0.6
        tick("4")
        time.sleep(0.05)
        tick("4")
        self.assertIsNone(vf.active_pane)
        self.assertEqual(self.writes[-1], ("terminal_4", (27,)))
        self.assertEqual(vf.hint, "AGY VOICE BUSY, RETRYING")

    def test_short_blink_does_not_send_and_waiting_pane_skipped(self) -> None:
        vf = self._vf()
        self._tick(vf, "1", status={"1": "waiting"})
        self.assertIsNone(vf.active_pane)  # permission prompt: never press keys there
        self._tick(vf, "1")
        self._tick(vf, "1", closed=True)
        self.clock.t += 0.2
        self._tick(vf, "1", closed=False)
        self.assertNotIn("sent", self.cues)

    def test_claude_needs_voice_enabled(self) -> None:
        vf = self._vf(claude_ready=False)
        self._tick(vf, "3")
        self.assertIsNone(vf.active_pane)
        self.assertEqual(vf.hint, "CLAUDE: run /voice once")

    def test_border_flicker_does_not_bounce(self) -> None:
        eye_voice.START_DWELL_S = 0.6
        eye_voice.STOP_GRACE_S = 0.45
        eye_voice.RESTART_COOLDOWN_S = 2.0
        vf = self._vf()
        self._tick(vf, "1")
        self.assertIsNone(vf.active_pane)  # not settled yet
        self.clock.t += 0.7
        self._tick(vf, "1")
        self.assertEqual(vf.active_pane, "1")
        starts = len(self.writes)
        for i in range(10):  # flicker to another pane and back every 0.2 s
            self.clock.t += 0.2
            self._tick(vf, "2" if i % 2 == 0 else "1")
        self.assertEqual(vf.active_pane, "1")
        self.assertEqual(len(self.writes), starts)  # no extra on/off key presses

    def test_disable_stops(self) -> None:
        vf = self._vf()
        self._tick(vf, "1")
        self._tick(vf, "1", enabled=False)
        self.assertIsNone(vf.active_pane)


class TestTitleInference(unittest.TestCase):
    def test_badges(self) -> None:
        from panemog.eye_voice import agent_status_from_title as f

        self.assertEqual(f("🟠 ✓ voice chat"), ("claude", "done"))
        self.assertEqual(f("🔵 ● migrating notion"), ("agy", "working"))
        self.assertEqual(f("🔴 WAIT ! approve sh"), ("", "waiting"))
        self.assertEqual(f("○ new session"), ("", "idle"))


class TestTabCounterTitle(unittest.TestCase):
    def test_wezterm_tab_prefix(self) -> None:
        from panemog.mouse_clear import parse_session_from_title

        self.assertEqual(parse_session_from_title("[1/2] panemog | 🔵 ✓ x"), "panemog")
        self.assertEqual(parse_session_from_title("panemog | x"), "panemog")


class TestEnableClaudeVoice(unittest.TestCase):
    def test_sets_only_voice_keys(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        from panemog.eye_voice import claude_voice_enabled, ensure_claude_voice_enabled

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            p.write_text(json.dumps({"model": "opus", "voice": {"enabled": False, "mode": "hold"}}))
            self.assertFalse(claude_voice_enabled(p))
            self.assertTrue(ensure_claude_voice_enabled(p))
            data = json.loads(p.read_text())
            self.assertEqual(data["model"], "opus")
            self.assertTrue(claude_voice_enabled(p))
            p.write_text("{not json")
            self.assertFalse(ensure_claude_voice_enabled(p))
            self.assertEqual(p.read_text(), "{not json")


if __name__ == "__main__":
    unittest.main()


class TestClosedEyeDetector(unittest.TestCase):
    def test_adapts_to_user_and_ignores_normal_blinks(self) -> None:
        from panemog.eye_voice import ClosedEyeDetector

        d = ClosedEyeDetector()
        t = 0.0
        for _ in range(100):  # open eyes read ~0.27 for this user
            t += 0.033
            d.update(0.27, 0.26, False, t)
            self.assertFalse(d.closed(t))
        self.assertAlmostEqual(d.threshold(), 0.27 * 0.65, places=2)
        # A normal 0.15 s blink: closed only briefly
        held = 0.0
        for _ in range(5):
            t += 0.033
            d.update(0.09, 0.12, True, t)
            held += 0.033 if d.closed(t) else 0.0
        for _ in range(10):
            t += 0.033
            d.update(0.27, 0.26, False, t)
        self.assertFalse(d.closed(t))
        self.assertLess(held, 0.6)
        # Deliberate close reading 0.09-0.16 (never near 0.06), with a flicker frame
        start = t
        for i in range(30):
            t += 0.033
            hi = 0.19 if i == 10 else 0.16
            d.update(0.09, hi, True, t)
            self.assertTrue(d.closed(t), f"frame {i}")
        self.assertGreaterEqual(t - start, 0.9)


class TestScreenAgentOverride(unittest.TestCase):
    def test_footer_beats_stale_title(self) -> None:
        from panemog.eye_voice import F5, VoiceFollower, agent_from_screen

        agy_screen = ">\n" + "─" * 20 + "\n? for shortcuts      auto · Orchestrator · Gemini 4 Neon · high\n" + "\n" * 30
        claude_screen = "❯ \n  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt\n"
        self.assertEqual(agent_from_screen(agy_screen), "agy")
        self.assertEqual(agent_from_screen(claude_screen), "claude")
        self.assertIsNone(agent_from_screen("$ ls\n"))

        writes: list[tuple[str, tuple[int, ...]]] = []
        vf = VoiceFollower(
            "demo",
            write_bytes_fn=lambda _s, pane, *b: writes.append((pane, tuple(b))),
            dump_screen_fn=lambda _s, _p: agy_screen,
            cue_fn=lambda _k: None,
            claude_ready_fn=lambda: True,
            claude_enable_fn=lambda: False,
            clock=FakeClock(),
        )
        orig = (eye_voice.START_DWELL_S,)
        eye_voice.START_DWELL_S = 0.0
        try:
            # Title badge still says claude, but the pane now runs agy: use F5, not held Space.
            vf.tick(enabled=True, focused_pane="5", pane_agent={"5": "claude"}, pane_status={"5": "idle"}, eyes_closed=False)
        finally:
            eye_voice.START_DWELL_S = orig[0]
        self.assertEqual(vf.active_agent, "agy")
        self.assertEqual(writes[0], ("terminal_5", F5))
        vf.stop()


class FakeMic:
    def __init__(self) -> None:
        self.db: float | None = -62.0
        self.active = False

    def set_active(self, on: bool) -> None:
        self.active = on

    def level(self) -> float | None:
        return self.db

    def close(self) -> None:
        self.active = False


class TestPauseCommit(unittest.TestCase):
    def setUp(self) -> None:
        self._orig = (eye_voice.START_DWELL_S, eye_voice.FINALIZE_S)
        eye_voice.START_DWELL_S = 0.0
        eye_voice.FINALIZE_S = 0.0
        self.writes: list[tuple[str, tuple[int, ...]]] = []
        self.cues: list[str] = []
        self.screen = "> \n? for shortcuts      auto · Orchestrator · Gemini 4 Neon · high\n"
        self.clock = FakeClock()
        self.mic = FakeMic()
        self.vf = VoiceFollower(
            "demo",
            write_bytes_fn=lambda _s, pane, *b: self.writes.append((pane, tuple(b))),
            dump_screen_fn=lambda _s, _p: self.screen,
            cue_fn=self.cues.append,
            claude_ready_fn=lambda: True,
            claude_enable_fn=lambda: False,
            clock=self.clock,
            mic=self.mic,
        )

    def tearDown(self) -> None:
        eye_voice.START_DWELL_S, eye_voice.FINALIZE_S = self._orig

    def _run(self, seconds: float, db: float) -> None:
        self.mic.db = db
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.clock.t += 0.033
            self.vf.tick(enabled=True, focused_pane="1", pane_agent={"1": "agy"}, pane_status={"1": "idle"}, eyes_closed=False)

    def test_pause_commits_and_send_it_submits(self) -> None:
        self._run(0.5, -62.0)  # settle noise floor, start dictation
        self.assertEqual(self.vf.active_pane, "1")
        self.assertTrue(self.mic.active)
        self._run(0.8, -30.0)  # speaking
        self._run(1.0, -62.0)  # pause -> commit (F5 inserts the transcript)
        self.assertIsNone(self.vf.active_pane)
        self.assertEqual(self.writes[-1], ("terminal_1", F5))
        self.screen = "> fix the flaky test, send it.\n? for shortcuts      auto · Orchestrator · Gemini 4 Neon · high\n"
        self._run(0.7, -62.0)
        self.assertIn("sent", self.cues)
        self.assertEqual(self.writes[-1], ("terminal_1", (13,)))
        self.assertEqual(self.writes[-2], ("terminal_1", tuple([127] * len(", send it."))))

    def test_pause_without_send_it_restarts_dictation(self) -> None:
        self._run(0.5, -62.0)
        self._run(0.8, -30.0)
        self._run(1.0, -62.0)
        self.screen = "> fix the flaky test\n? for shortcuts      auto · Orchestrator · Gemini 4 Neon · high\n"
        n_before = len(self.writes)
        self._run(0.7, -62.0)
        self.assertNotIn("sent", self.cues)
        self.assertEqual(self.vf.active_pane, "1")
        self.assertEqual(self.writes[n_before:], [("terminal_1", F5)])  # recording again

    def test_silence_alone_never_commits(self) -> None:
        self._run(5.0, -62.0)
        self.assertEqual(self.vf.active_pane, "1")
        self.assertEqual(len(self.writes), 1)  # just the start


class TestClaudePttBinding(unittest.TestCase):
    def test_adds_binding_and_respects_user_choices(self) -> None:
        import json as _json
        import tempfile
        from pathlib import Path as _P

        from panemog.eye_voice import CLAUDE_PTT_BYTES, VoiceFollower, ensure_claude_ptt_binding

        with tempfile.TemporaryDirectory() as td:
            kb = _P(td) / "keybindings.json"
            self.assertTrue(ensure_claude_ptt_binding(kb))  # created
            data = _json.loads(kb.read_text())
            self.assertEqual(data["bindings"][0]["bindings"]["meta+k"], "voice:pushToTalk")
            # existing Chat block keeps its other keys
            kb.write_text(_json.dumps({"bindings": [{"context": "Chat", "bindings": {"ctrl+e": "chat:externalEditor"}}]}))
            self.assertTrue(ensure_claude_ptt_binding(kb))
            keys = _json.loads(kb.read_text())["bindings"][0]["bindings"]
            self.assertEqual(keys["ctrl+e"], "chat:externalEditor")
            self.assertEqual(keys["meta+k"], "voice:pushToTalk")
            # user bound Option+K elsewhere: leave it alone
            kb.write_text(_json.dumps({"bindings": [{"context": "Chat", "bindings": {"meta+k": "chat:something"}}]}))
            self.assertFalse(ensure_claude_ptt_binding(kb))
            self.assertIn("chat:something", kb.read_text())
            # unparseable: never overwritten
            kb.write_text("{nope")
            self.assertFalse(ensure_claude_ptt_binding(kb))
            self.assertEqual(kb.read_text(), "{nope")

        writes: list[tuple[str, tuple[int, ...]]] = []
        vf = VoiceFollower(
            "demo",
            write_bytes_fn=lambda _s, pane, *b: writes.append((pane, tuple(b))),
            dump_screen_fn=lambda _s, _p: "",
            cue_fn=lambda _k: None,
            claude_ready_fn=lambda: True,
            claude_enable_fn=lambda: False,
            clock=FakeClock(),
            claude_ptt_fn=lambda: True,
        )
        orig = eye_voice.START_DWELL_S
        eye_voice.START_DWELL_S = 0.0
        try:
            vf.tick(enabled=True, focused_pane="3", pane_agent={"3": "claude"}, pane_status={"3": "idle"}, eyes_closed=False)
            time.sleep(0.08)
        finally:
            eye_voice.START_DWELL_S = orig
            vf.stop()
        self.assertTrue(writes)
        self.assertTrue(all(w == ("terminal_3", CLAUDE_PTT_BYTES) for w in writes))
