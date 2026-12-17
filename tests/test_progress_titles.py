import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from panemog import progress
from panemog.hooks import handle_hook
from panemog.state import load_pane_state, save_pane_state


def _claude_state(**extra):
    state = {
        "pane_id": "16",
        "session": "test-grid",
        "agent": "claude",
        "session_id": "s1",
        "title": "skills sync",
        "title_source": "llm",
        "status": "working",
        "cwd": "/tmp/app",
        "history": ["set up skills sync"],
    }
    state.update(extra)
    return state


def _write_transcript(path: Path, entries: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")


def _assistant(text: str) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def _user(text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}}


class ProgressParseTests(unittest.TestCase):
    def test_parses_agent_progress_line(self) -> None:
        line = "Working.\n`████████████░░░░░░░░ 60%  ETA ~2m  ·  3m elapsed`"
        self.assertEqual(progress.parse_progress(line), {"pct": 60, "eta": "~2m"})

    def test_normalizes_units_and_ignores_plain_text(self) -> None:
        self.assertEqual(progress.parse_progress("████░░░░ 20% ETA 10 min")["eta"], "~10m")
        self.assertIsNone(progress.parse_progress("we are 100% done, ETA ~2m"))

    def test_suffix_is_compact_and_goes_stale(self) -> None:
        now = time.time()
        state = {"progress": {"pct": 60, "eta": "~2m", "ts": now}}
        self.assertEqual(progress.suffix(state, now=now), "▰▰▰▱▱ 60% ~2m")
        self.assertEqual(progress.suffix(state, now=now + progress.STALE_AFTER + 1), "")

    def test_transcript_only_reads_current_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            _write_transcript(path, [_assistant("██████░░ 75% ETA ~1m"), _user("new question")])
            self.assertIsNone(progress.latest_from_transcript(path))
            _write_transcript(
                path,
                [
                    _user("do the thing"),
                    _assistant("███░░░░░ 30% ETA ~4m"),
                    {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
                    _assistant("still going"),
                ],
            )
            self.assertEqual(progress.latest_from_transcript(path), {"pct": 30, "eta": "~4m"})

    def test_codex_rollout_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout.jsonl"
            _write_transcript(
                path,
                [{"type": "response_item", "payload": {"type": "message", "role": "assistant",
                  "content": [{"type": "output_text", "text": "████░░░░ 50% ETA ~3m"}]}}],
            )
            self.assertEqual(progress.latest_from_transcript(path), {"pct": 50, "eta": "~3m"})


class HookIntegrationTests(unittest.TestCase):
    def _env(self, tmp: str, **extra) -> dict:
        env = {"PANEMOG_STATE_DIR": tmp, "ZELLIJ_PANE_ID": "16", "ZELLIJ_SESSION_NAME": "test-grid",
               "CLAUDE_CODE_ENTRYPOINT": "cli"}
        env.update(extra)
        return env

    def test_tool_event_puts_progress_in_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "t.jsonl"
            _write_transcript(transcript, [_user("build it"), _assistant("████████████░░░░░░░░ 60%  ETA ~2m")])
            with (
                mock.patch.dict(os.environ, self._env(tmp), clear=False),
                mock.patch("panemog.hooks.apply_pane_appearance") as mock_apply,
            ):
                save_pane_state("test-grid", "16", _claude_state())
                payload = {"session_id": "s1", "cwd": "/tmp/app", "transcript_path": str(transcript)}
                with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
                    handle_hook("claude", "PreToolUse")
                st = load_pane_state("test-grid", "16")
                self.assertEqual(st["progress"]["pct"], 60)
                mock_apply.assert_called_once()
                # Same line again: no extra title write.
                with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
                    handle_hook("claude", "PostToolUse")
                mock_apply.assert_called_once()

    def test_headless_claude_p_helper_cannot_hijack_pane(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, self._env(tmp, CLAUDE_CODE_ENTRYPOINT="sdk-cli"), clear=False),
                mock.patch("panemog.hooks.apply_pane_appearance") as mock_apply,
                mock.patch("panemog.hooks._spawn_worker"),
            ):
                save_pane_state("test-grid", "16", _claude_state())
                payload = {"session_id": "helper", "cwd": "/tmp", "prompt": "classify this skill as shared or work"}
                with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
                    handle_hook("claude", "UserPromptSubmit")
                st = load_pane_state("test-grid", "16")
                self.assertEqual(st["session_id"], "s1")
                self.assertEqual(st["title"], "skills sync")
                mock_apply.assert_not_called()

    def test_first_prompt_becomes_task_goal_for_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, self._env(tmp), clear=False),
                mock.patch("panemog.hooks.apply_pane_appearance"),
                mock.patch("panemog.hooks._spawn_worker"),
            ):
                save_pane_state("test-grid", "16", _claude_state(title="", title_source="default", history=[]))
                for i, prompt in enumerate(["set up skills sync across machines", "also what time is it"]):
                    st = load_pane_state("test-grid", "16")
                    st.pop("busy", None)
                    save_pane_state("test-grid", "16", st)
                    payload = {"session_id": "s1", "cwd": "/tmp/app", "prompt": prompt}
                    with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
                        handle_hook("claude", "UserPromptSubmit")
                st = load_pane_state("test-grid", "16")
                self.assertEqual(st["goal"], "set up skills sync across machines")
                self.assertEqual(st["job"]["goal"], "set up skills sync across machines")


class ShiftPromptTests(unittest.TestCase):
    def test_shift_prompt_carries_goal(self) -> None:
        from panemog import summarizer

        seen = {}

        def fake_cli(prompt, timeout=25.0):
            seen["prompt"] = prompt
            return "KEEP"

        cfg = {"summarizer": {"providers": ["claude_cli"]}}
        with mock.patch.object(summarizer, "_call_claude_cli", fake_cli):
            title, _ = summarizer.summarize_with_providers(
                cfg, "what's a sparkline", "skills sync", ["set up skills sync"], "/tmp", goal="set up skills sync"
            )
        self.assertIsNone(title)
        self.assertIn("Request that started this task:\nset up skills sync", seen["prompt"])
        self.assertIn("OVERALL task", seen["prompt"])


class ForkSourceTests(unittest.TestCase):
    def test_finds_parent_when_fork_rewrote_session_ids(self) -> None:
        from panemog.forks import find_claude_pane, fork_source_ids

        own = "77467681-3328-4e4a-8318-93ddbfe67dca"
        parent = "8b1fee30-01c0-4883-b38f-cc120c1f2f84"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fork.jsonl"
            _write_transcript(
                path,
                [
                    {"type": "mode", "sessionId": own},
                    {"type": "attachment", "sessionId": own, "id": f"local_skills_{parent}"},
                    {"type": "user", "sessionId": own, "message": {"role": "user", "content": f"/tmp/x/{parent}/a.png"}},
                ],
            )
            ids = fork_source_ids(str(path), own)
            self.assertEqual(ids[0], parent)
            states = [{"agent": "claude", "session_id": parent, "pane_id": "10", "session": "grid"}]
            found = find_claude_pane(ids, list_states_fn=lambda _s: states)
            self.assertEqual(found["pane_id"], "10")


if __name__ == "__main__":
    unittest.main()
