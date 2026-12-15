import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from panemog import forks
from panemog.hooks import handle_hook
from panemog.state import load_pane_state, save_pane_state


class ForkTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(
            os.environ,
            {"PANEMOG_STATE_DIR": self._tmp.name, "ZELLIJ_SESSION_NAME": "grid", "ZELLIJ_PANE_ID": "4"},
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def _pane(self, pane: str, agent: str, sid: str, title: str = "fix flaky test") -> None:
        save_pane_state("grid", pane, {"pane_id": pane, "session": "grid", "agent": agent,
                                       "session_id": sid, "title": title, "title_source": "llm",
                                       "status": "idle", "cwd": "/tmp/app", "history": []})


class TestRegistry(ForkTestBase):
    def test_redirects_only_to_live_registered_pane(self) -> None:
        r = forks.resolve_hook_target
        self.assertEqual(r("copy", "junk", "77"), ("junk", "77"))
        forks.register_session_pane("grid", "copy", "9")
        self.assertEqual(r("copy", "junk", "77"), ("junk", "77"))  # pane 9 has no state yet
        self._pane("9", "claude", "copy")
        self.assertEqual(r("copy", "junk", "77"), ("grid", "9"))
        self.assertEqual(r("other", "junk", "77"), ("junk", "77"))

    def test_source_pane_found_from_fork_transcript(self) -> None:
        self._pane("4", "claude", "11111111-2222-3333-4444-555555555555")
        tp = os.path.join(self._tmp.name, "fork.jsonl")
        own = "aaaaaaaa-2222-3333-4444-555555555555"
        with open(tp, "w") as f:
            f.write(json.dumps({"type": "mode", "sessionId": own}) + "\n")
            for _ in range(3):
                f.write(json.dumps({"type": "user", "session_id": "11111111-2222-3333-4444-555555555555", "sessionId": own}) + "\n")
        ids = forks.fork_source_ids(tp, own)
        self.assertEqual(ids, ["11111111-2222-3333-4444-555555555555"])
        self.assertEqual(forks.find_claude_pane(ids)["pane_id"], "4")


class TestBackgroundDetection(unittest.TestCase):
    def test_walks_up_to_claude_bg_process(self) -> None:
        tree = {
            10: (9, "/bin/bash /Users/x/.local/bin/mog hook claude"),
            9: (1, "claude bg-spare --bg-spare /tmp/cc-daemon-501/a/spare/b.claim.sock"),
            20: (19, "claude"),
            30: (29, "/opt/homebrew/bin/claude --resume abc"),
        }
        with mock.patch.object(forks, "_proc_command", side_effect=lambda pid: tree.get(pid, (0, ""))):
            self.assertTrue(forks.hook_from_background_session(10))
            self.assertFalse(forks.hook_from_background_session(20))
            self.assertFalse(forks.hook_from_background_session(30))


class TestClaudeFork(ForkTestBase):
    def test_fork_opens_copy_and_branch_opens_original(self) -> None:
        self._pane("4", "claude", "orig")
        with mock.patch.object(forks, "spawn_fork_pane") as spawn:
            # /fork: background copy (junk env pane 77) -> helper finds the source pane later
            self.assertTrue(forks.handle_claude_fork({}, "junk", "77", "copy", "/tmp/app", "mog",
                                                     transcript_path="/t.jsonl", from_background=True))
            spawn.assert_called_once()
            self.assertEqual(spawn.call_args.kwargs["transcript_path"], "/t.jsonl")
            self.assertEqual(spawn.call_args.kwargs["resume_id"], "copy")
            self.assertEqual(load_pane_state("grid", "77"), {})
            self.assertEqual(load_pane_state("grid", "4")["session_id"], "orig")
            spawn.reset_mock()
            # /branch: this pane moved into the copy -> new pane resumes the original
            self.assertFalse(forks.handle_claude_fork({}, "grid", "4", "branch", "/tmp/app", "mog", from_background=False))
            self.assertEqual(spawn.call_args.kwargs["resume_id"], "orig")
            spawn.reset_mock()
            # --fork-session launch into a fresh pane: nothing to show
            self._pane("5", "claude", "")
            forks.handle_claude_fork({}, "grid", "5", "x", "/tmp/app", "mog", from_background=False)
            spawn.assert_not_called()
            # disabled in config
            forks.handle_claude_fork({"forks": {"auto_pane": False}}, "grid", "4", "c2", "", "mog",
                                     transcript_path="/t", from_background=True)
            spawn.assert_not_called()

    def test_hook_routes_copy_events_to_fork_pane(self) -> None:
        self._pane("4", "claude", "orig", title="original work")
        self._pane("9", "claude", "copy", title="original work ⑂")
        forks.register_session_pane("grid", "copy", "9")
        payload = {"session_id": "copy", "cwd": "/tmp/app", "prompt": "try the other approach"}
        with (
            mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
            mock.patch("panemog.hooks.apply_pane_appearance"),
            mock.patch("panemog.hooks.set_pane_color"),
            mock.patch("panemog.hooks._spawn_worker"),
            mock.patch("panemog.hooks._spawn_flasher"),
            mock.patch("panemog.hooks.pane_focus_state", return_value="unfocused"),
        ):
            handle_hook("claude", "UserPromptSubmit")
        self.assertEqual(load_pane_state("grid", "9")["status"], "working")
        st4 = load_pane_state("grid", "4")
        self.assertEqual((st4["session_id"], st4["status"], st4["title"]), ("orig", "idle", "original work"))

    def test_unshown_background_copy_cannot_clobber_pane(self) -> None:
        self._pane("4", "claude", "orig", title="original work")
        payload = {"session_id": "stray", "cwd": "/tmp/app", "prompt": "x"}
        with (
            mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
            mock.patch.object(forks, "hook_from_background_session", return_value=True),
            mock.patch("panemog.hooks.apply_pane_appearance"),
            mock.patch("panemog.hooks._spawn_worker"),
        ):
            handle_hook("claude", "UserPromptSubmit")
        self.assertEqual(load_pane_state("grid", "4")["title"], "original work")


def _ok(*_a, **_k) -> str:
    return "ok"


class TestAgyFork(ForkTestBase):
    def test_history_fork_line_opens_original_beside(self) -> None:
        self._pane("6", "agy", "conv-a", title="agy work")
        self._pane("7", "agy", "conv-b")
        spawn = mock.Mock()
        entry = {"display": "/fork", "type": "slash_command", "conversationId": "conv-a", "workspace": "/w"}
        self.assertEqual(forks.apply_agy_fork_entry("grid", {}, entry, spawn_fn=spawn, outcome_fn=_ok), ["6"])
        self.assertEqual(spawn.call_args.kwargs["resume_id"], "conv-a")
        self.assertEqual(spawn.call_args.kwargs["source_pane"], "6")
        self.assertEqual(load_pane_state("grid", "6")["session_id"], "")
        spawn.reset_mock()
        for e in ({"display": "fork the repo", "conversationId": "conv-b"},
                  {"display": "/clear", "type": "slash_command", "conversationId": "conv-b"}):
            self.assertEqual(forks.apply_agy_fork_entry("grid", {}, e, spawn_fn=spawn, outcome_fn=_ok), [])
        spawn.assert_not_called()

    def test_failed_agy_fork_opens_no_pane(self) -> None:
        # `/fork <text>`: agy reads the text as a project ID and the fork fails, but the
        # history line is still written. The pane stays on the original conversation.
        self._pane("6", "agy", "conv-a", title="agy work")
        spawn = mock.Mock()
        entry = {"display": "/fork make a skill", "type": "slash_command", "conversationId": "conv-a"}
        notice = mock.Mock()
        self.assertEqual(
            forks.apply_agy_fork_entry("grid", {}, entry, spawn_fn=spawn, notice_fn=notice,
                                       outcome_fn=lambda *a, **k: "failed"), []
        )
        spawn.assert_not_called()
        self.assertEqual(load_pane_state("grid", "6")["session_id"], "conv-a")
        notice.assert_called_once()
        self.assertEqual(notice.call_args.args[:2], ("grid", "conv-a"))
        # A bare `/fork` that fails for some other reason gets no project ID notice.
        notice.reset_mock()
        bare = {"display": "/fork", "type": "slash_command", "conversationId": "conv-a"}
        forks.apply_agy_fork_entry("grid", {}, bare, spawn_fn=spawn, notice_fn=notice,
                                   outcome_fn=lambda *a, **k: "failed")
        notice.assert_not_called()

    def test_agy_fork_args_notice_flashes_and_restores_title(self) -> None:
        self._pane("6", "agy", "conv-a", title="agy work")
        rename = mock.Mock()
        timers = []
        pane = forks.show_agy_fork_args_notice(
            "grid", "conv-a", rename_fn=rename, timer_fn=lambda d, fn: timers.append(fn)
        )
        self.assertEqual(pane, "6")
        self.assertIn("project ID", rename.call_args.args[2])
        self.assertEqual(len(timers), 1)
        timers[0]()
        self.assertEqual(rename.call_args.args, ("grid", "6", "agy work"))
        self.assertIsNone(forks.show_agy_fork_args_notice("grid", "nope", rename_fn=rename))

    def test_agy_fork_outcome_reads_agy_log(self) -> None:
        conv = "4196fe52-54d3-4f2f-8a8e-419592a33c09"
        ts = time.mktime((2026, 12, 15, 10, 6, 25, 0, 0, -1))
        failed = (
            "I1215 10:06:25.611877   57032 conversation_manager.go:3262] Forking conversation "
            f'{conv} (targetProjectID="the mike judge quotes")\n'
            'E1215 10:06:25.611918   57032 fork.go:36] fork failed: invalid project ID format: "x"\n'
        )
        ok = (
            f'I1215 10:06:25.353484    4793 conversation_manager.go:3072] Forking conversation {conv} (targetProjectID="")\n'
            f"I1215 10:06:25.373773    4793 server.go:3122] Forked conversation {conv} -> 7ecffebf-929c-49cc-baa8-35610b5db603\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            log_file = d / "cli-20261215_092003.log"
            for text, want in ((failed, "failed"), (ok, "ok")):
                log_file.write_text("I1215 10:06:07.695131   54982 input_loop.go:145] other\n" + text)
                os.utime(log_file, (ts, ts))
                self.assertEqual(forks.agy_fork_outcome(conv, ts * 1000, log_dir=d, wait=0), want)
            # A fork of the same conversation an hour earlier does not count.
            log_file.write_text(ok.replace("10:06:25", "09:06:25"))
            os.utime(log_file, (ts, ts))
            self.assertIsNone(forks.agy_fork_outcome(conv, ts * 1000, log_dir=d, wait=0))
            # Waits for agy to write the result, then gives up.
            log_file.write_text("")
            sleeps: list[float] = []
            self.assertIsNone(forks.agy_fork_outcome(conv, ts * 1000, log_dir=d, wait=0.05, poll=0.01,
                                                     sleep_fn=sleeps.append))

    def test_fork_title(self) -> None:
        self.assertEqual(forks.fork_title("agy work"), "agy work ⑂")
        self.assertEqual(forks.fork_title("agy work ⑂"), "agy work ⑂")
        self.assertEqual(forks.fork_title("○ new session"), "fork")


class TestForkPaneHelper(ForkTestBase):
    def test_pick_fork_split_direction(self) -> None:
        pick = forks.pick_fork_split_direction
        self.assertEqual(pick({}, {"pane_columns": 127, "pane_rows": 41}), "right")
        self.assertEqual(pick({}, {"pane_columns": 85, "pane_rows": 41}), "right")
        self.assertEqual(pick({}, {"pane_columns": 85, "pane_rows": 20}), "right")
        self.assertEqual(pick({}, None), "right")
        self.assertEqual(pick({"forks": {"split_direction": "down"}}, {"pane_columns": 200, "pane_rows": 41}), "down")
        self.assertEqual(pick({"forks": {"split_direction": "auto"}}, {"pane_columns": 85, "pane_rows": 41}), "down")
        self.assertEqual(pick({"forks": {"split_direction": "auto"}}, {"pane_columns": 127, "pane_rows": 41}), "right")

    def test_helper_waits_for_transcript_then_halves_source_pane(self) -> None:
        import argparse

        self._pane("4", "claude", "orig-sid", title="send hi")
        calls = iter([[], [], ["orig-sid"]])
        live_panes = [
            {"id": 4, "is_plugin": False, "is_focused": True, "pane_columns": 85, "pane_rows": 41},
        ]
        with (
            mock.patch.object(forks, "fork_source_ids", side_effect=lambda *_a: next(calls)),
            mock.patch.object(forks.time, "sleep"),
            mock.patch("panemog.zellij.list_panes", return_value=live_panes),
            mock.patch("panemog.zellij.new_pane", return_value=(True, "terminal_9")) as np,
            mock.patch("panemog.zellij.focus_pane_id") as focus,
            mock.patch("panemog.adder._count_active_tiled_panes", return_value=2),
            mock.patch("panemog.config.load_config", return_value={}),
        ):
            bal = mock.Mock()
            args = argparse.Namespace(session="", source_pane="", agent="claude", resume="copy-sid",
                                      cwd="", title="", transcript="/t.jsonl", config=None)
            self.assertEqual(forks.cmd_fork_pane(args, panemog_bin="mog", balance_fn=bal), 0)
        self.assertEqual(np.call_args.args[0], "grid")
        self.assertEqual(np.call_args.kwargs["direction"], "right")
        cmd = np.call_args.args[1]
        self.assertEqual(cmd[cmd.index("--attach") + 1], "copy-sid")
        self.assertEqual(cmd[cmd.index("--title") + 1], "send hi ⑂")
        bal.assert_not_called()
        focus.assert_called_once_with("grid", "terminal_4")

    def test_helper_focuses_unfocused_source_pane_before_split_then_restores_focus(self) -> None:
        import argparse

        live_panes = [
            {"id": 2, "is_plugin": False, "is_focused": True, "pane_columns": 169, "pane_rows": 42},
            {"id": 4, "is_plugin": False, "is_focused": False, "pane_columns": 127, "pane_rows": 41},
        ]
        events: list[tuple[str, str]] = []

        def fake_focus(_session: str, pane_id: str) -> bool:
            events.append(("focus", pane_id))
            return True

        def fake_new_pane(_session: str, _cmd: list[str], **kwargs: object) -> tuple[bool, str]:
            events.append(("new_pane", str(kwargs.get("direction"))))
            return True, "terminal_9"

        with (
            mock.patch.object(forks.time, "sleep"),
            mock.patch("panemog.zellij.list_panes", return_value=live_panes),
            mock.patch("panemog.zellij.new_pane", side_effect=fake_new_pane),
            mock.patch("panemog.zellij.focus_pane_id", side_effect=fake_focus),
            mock.patch("panemog.adder._count_active_tiled_panes", return_value=4),
            mock.patch("panemog.config.load_config", return_value={}),
        ):
            bal = mock.Mock()
            args = argparse.Namespace(session="grid", source_pane="4", agent="agy", resume="conv-1",
                                      cwd="/tmp/app", title="work", transcript="", config=None)
            self.assertEqual(forks.cmd_fork_pane(args, panemog_bin="mog", balance_fn=bal), 0)
        self.assertEqual(events, [("focus", "terminal_4"), ("new_pane", "right"), ("focus", "terminal_2")])
        bal.assert_not_called()

    def test_helper_rebalances_only_when_configured(self) -> None:
        import argparse

        live_panes = [
            {"id": 4, "is_plugin": False, "is_focused": True, "pane_columns": 85, "pane_rows": 41},
        ]
        with (
            mock.patch.object(forks.time, "sleep"),
            mock.patch("panemog.zellij.list_panes", return_value=live_panes),
            mock.patch("panemog.zellij.new_pane", return_value=(True, "terminal_9")),
            mock.patch("panemog.zellij.focus_pane_id"),
            mock.patch("panemog.adder._count_active_tiled_panes", return_value=2),
            mock.patch("panemog.config.load_config", return_value={"forks": {"rebalance": True}}),
        ):
            bal = mock.Mock()
            args = argparse.Namespace(session="grid", source_pane="4", agent="agy", resume="conv-1",
                                      cwd="/tmp/app", title="work", transcript="", config=None)
            self.assertEqual(forks.cmd_fork_pane(args, panemog_bin="mog", balance_fn=bal), 0)
        bal.assert_called_once()


if __name__ == "__main__":
    unittest.main()
