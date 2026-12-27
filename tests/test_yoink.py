from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from panemog import yoink
from panemog.cli_parser import build_parser
from panemog.layout import parse_terminal_command
from panemog.yoink import BUSY, IDLE, Chat, Proc

SID_A = "11111111-1111-4111-8111-111111111111"
SID_B = "22222222-2222-4222-8222-222222222222"

PS = """\
  100     1 ??       Ss   Sun Dec 27 13:00:00 2026     /opt/homebrew/bin/zellij --server /tmp/z
  101   100 ttys001  S+   Sun Dec 27 13:00:01 2026     claude
  200     1 ttys002  Ss   Sun Dec 27 13:00:00 2026     -zsh
  201   200 ttys002  S+   Sun Dec 27 13:00:05 2026     claude --model opus
  202   201 ttys002  S+   Sun Dec 27 13:00:06 2026     codex
  300     1 ttys003  T    Sun Dec 27 13:00:05 2026     claude
  301     1 ttys004  S+   Sun Dec 27 13:00:03 2026     /opt/bin/codex
  302     1 ttys005  S+   Sun Dec 27 13:00:03 2026     claude rc
  303     1 ??       S    Sun Dec 27 13:00:03 2026     agy remote-control serve
  304     1 ttys006  S+   Sun Dec 27 13:00:03 2026     codex exec do it
"""


class ProcessTests(unittest.TestCase):
    def test_only_loose_foreground_chats(self) -> None:
        # Skips: inside Zellij, a child of another agent, stopped, servers, one-shots.
        found = yoink.loose_agent_processes(yoink.parse_ps(PS))
        self.assertEqual([p.pid for p in found], [301, 201])

    def test_same_process_rejects_reused_pid(self) -> None:
        proc = Proc(7, 1, "ttys001", "S+", 1000.0, "claude")
        with mock.patch.object(yoink, "list_processes", return_value={7: proc}):
            self.assertEqual(yoink.same_process("7@1000"), 7)
            self.assertEqual(yoink.same_process("7@999"), 0)
            self.assertEqual(yoink.same_process("junk"), 0)


class CarryTests(unittest.TestCase):
    def test_prompt_text_never_becomes_a_flag(self) -> None:
        argv = "claude --model opus explain --dangerously-skip-permissions".split()
        self.assertEqual(yoink.carried_flags("claude", argv), ["--model", "opus"])

    def test_resume_words_are_dropped_and_scan_continues(self) -> None:
        argv = ["codex", "resume", SID_A, "-m", "gpt-6", "--yolo"]
        self.assertEqual(yoink.carried_flags("codex", argv), ["--model", "gpt-6", "--yolo"])

    def test_round_trip_and_override(self) -> None:
        text = yoink.encode_carry(["--model", "opus[1m]", "--chrome"])
        self.assertEqual(text, "model=opus[1m],chrome")
        self.assertEqual(
            yoink.merge_carry(["claude", "--model", "haiku", "--chrome", "--verbose"], text),
            ["claude", "--verbose", "--model", "opus[1m]", "--chrome"],
        )

    def test_pane_command_survives_balance(self) -> None:
        chat = Chat("claude", 9, 1000.0, "ttys001", "/tmp/my proj", SID_A, "fix the thing", IDLE, ["--model", "opus"])
        args = yoink._pane_args(chat, 2, now=True, config=None)
        self.assertEqual(parse_terminal_command(" ".join(["/bin/mog", *args])), ("/bin/mog", args))
        ns = build_parser().parse_args(args)
        self.assertEqual((ns.take, ns.take_now, ns.carry, ns.resume), ("9@1000", True, "model=opus", SID_A))


class IdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": tmp.name, "CODEX_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def _claude(self, **rec: object) -> Chat:
        (self.home / "sessions").mkdir(exist_ok=True)
        base = {"sessionId": SID_A, "cwd": "/w/app", "kind": "interactive", "status": "idle", "name": "Fix login"}
        (self.home / "sessions" / "5.json").write_text(json.dumps({**base, **rec}))
        chat = Chat("claude", 5, 1.0, "ttys001", cwd="/w/app/sub")
        yoink._identify_claude(chat)
        return chat

    def test_claude(self) -> None:
        self.assertEqual(self._claude().problem, "no messages yet")
        folder = self.home / "projects" / "-w-app"
        folder.mkdir(parents=True)
        (folder / f"{SID_A}.jsonl").write_text("{}\n")
        chat = self._claude()
        self.assertEqual((chat.session_id, chat.cwd, chat.status, chat.title), (SID_A, "/w/app", IDLE, "Fix login"))
        self.assertEqual(self._claude(status="waiting").status, BUSY)
        self.assertTrue(self._claude(kind="bg").problem)

    def _threads(self, *rows: tuple[str, float]) -> None:
        conn = sqlite3.connect(self.home / "state_5.sqlite")
        conn.execute(
            "CREATE TABLE threads (id, rollout_path, created_at, source, cwd, title, archived, originator)"
        )
        for sid, created in rows:
            path = self.home / f"{sid}.jsonl"
            path.write_text(json.dumps({"payload": {"type": "task_complete"}}) + "\n")
            conn.execute("INSERT INTO threads VALUES (?,?,?,'vscode','/w','t',0,'codex-tui')", (sid, str(path), created))
        conn.commit()
        conn.close()

    def test_codex_two_tabs_same_folder(self) -> None:
        self._threads((SID_A, 1002), (SID_B, 1012))
        one, two = Chat("codex", 1, 1000.0, "a", cwd="/w"), Chat("codex", 2, 1010.0, "b", cwd="/w")
        yoink._identify_codex([(one, ["codex"], []), (two, ["codex"], [])])
        self.assertEqual((one.session_id, two.session_id), (SID_A, SID_B))
        self.assertEqual(one.status, IDLE)

    def test_codex_never_guesses(self) -> None:
        self._threads((SID_A, 1002), (SID_B, 5000))
        chat = Chat("codex", 1, 1000.0, "a", cwd="/w")
        yoink._identify_codex([(chat, ["codex"], [])])
        self.assertEqual(chat.session_id, "")
        self.assertIn("2 Codex chats", chat.problem)

    def test_codex_open_rollout_wins(self) -> None:
        self._threads((SID_A, 1002), (SID_B, 5000))
        chat = Chat("codex", 1, 1000.0, "a", cwd="/w")
        yoink._identify_codex([(chat, ["codex"], [f"/x/rollout-2026-12-27T13-00-00-{SID_B}.jsonl"])])
        self.assertEqual(chat.session_id, SID_B)

    def test_codex_busy(self) -> None:
        path = self.home / "r.jsonl"
        path.write_text('{"payload":{"type":"task_complete"}}\n{"payload":{"type":"task_started"}}\n')
        self.assertTrue(yoink._codex_busy({"rollout_path": str(path)}))

    def test_agy(self) -> None:
        self.assertEqual(yoink._agy_conversation([f"/h/presence/{SID_A}.lock"]), SID_A)
        self.assertEqual(yoink._agy_status({"status": "CASCADE_RUN_STATUS_IDLE"}), IDLE)
        self.assertEqual(yoink._agy_status({"status": "CASCADE_RUN_STATUS_IDLE", "has_waiting_steps": 1}), BUSY)
        self.assertEqual(yoink._agy_status({}), BUSY)


class TakeOverTests(unittest.TestCase):
    def _run(self, alive: list[int], states: list[tuple[str, str]], **kw: object) -> tuple[str | None, mock.Mock]:
        with (
            mock.patch.object(yoink, "same_process", side_effect=alive),
            mock.patch.object(yoink, "live_state", side_effect=states),
            mock.patch.object(yoink.os, "kill") as kill,
            redirect_stdout(io.StringIO()),
        ):
            return yoink.take_over("claude", "7@1", SID_A, **kw), kill  # type: ignore[arg-type]

    def test_idle_moves_at_once(self) -> None:
        sid, kill = self._run([7, 7, 0], [(SID_A, IDLE)])
        self.assertEqual(sid, SID_A)
        kill.assert_called_once_with(7, yoink.signal.SIGTERM)

    def test_busy_waits_for_two_idle_reads_and_follows_the_session(self) -> None:
        sid, kill = self._run(
            [7, 7, 7, 7, 7, 7, 0],
            [(SID_A, BUSY), (SID_A, IDLE), (SID_A, BUSY), (SID_B, IDLE), (SID_B, IDLE)],
            enter_fn=lambda _t: False,
        )
        self.assertEqual(sid, SID_B)
        self.assertEqual(kill.call_count, 1)

    def test_cancel_leaves_the_old_chat_alone(self) -> None:
        def ctrl_c(_t: float) -> bool:
            raise KeyboardInterrupt

        sid, kill = self._run([7], [(SID_A, BUSY)], enter_fn=ctrl_c)
        self.assertIsNone(sid)
        kill.assert_not_called()

    def test_stubborn_process_keeps_its_chat(self) -> None:
        sid, _ = self._run([7, 7, 7], [(SID_A, IDLE)], quit_timeout=-1)
        self.assertIsNone(sid)

    def test_already_closed_just_resumes(self) -> None:
        sid, kill = self._run([0], [])
        self.assertEqual(sid, SID_A)
        kill.assert_not_called()


class CommandTests(unittest.TestCase):
    def _run(self, argv: list[str], chats: list[Chat], sessions: list[tuple[str, bool]]):
        balance = mock.Mock(return_value=0)
        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp, "PANEMOG_CONFIG": f"{tmp}/none.toml"}),
            mock.patch.object(yoink, "find_chats", return_value=chats),
            mock.patch("panemog.zellij.check_zellij", return_value=("/bin/zellij", "0.46")),
            mock.patch("panemog.zellij.list_sessions", return_value=sessions),
            mock.patch("panemog.zellij.new_pane", return_value=(True, "terminal_3")) as new_pane,
            mock.patch("panemog.adder._count_active_tiled_panes", return_value=2),
            mock.patch("panemog.mouse_daemon.ensure_mouse_daemon"),
            mock.patch.object(yoink.subprocess, "run", return_value=mock.Mock(returncode=0)) as run,
            redirect_stdout(out),
        ):
            os.environ.pop("ZELLIJ_SESSION_NAME", None)
            with mock.patch.object(yoink.sys, "stdin", io.StringIO()):
                rc = yoink.cmd_yoink(build_parser().parse_args(argv), panemog_bin="/bin/mog", balance_fn=balance)
            layout = Path(run.call_args.args[0][-1]).read_text() if run.called else ""
        return rc, out.getvalue(), new_pane, balance, layout

    def _chats(self) -> list[Chat]:
        return [
            Chat("claude", 1, 1.0, "ttys001", "/w", SID_A, "login bug", IDLE),
            Chat("codex", 2, 2.0, "ttys002", "/w", SID_B, "tests", BUSY),
            Chat("agy", 3, 3.0, "ttys003", "/w", problem="no messages yet"),
        ]

    def test_adds_to_running_session(self) -> None:
        rc, out, new_pane, balance, _ = self._run(["yoink", "-s", "g"], self._chats(), [("g", False)])
        self.assertEqual(rc, 0)
        # 2 panes were open and 2 chats moved in, so 2 fresh agents make it 6.
        self.assertEqual(new_pane.call_count, 4)
        self.assertEqual(balance.call_count, 4)
        self.assertIn("Adding 2 fresh agy panes to reach 6", out)
        self.assertNotIn("--resume", new_pane.call_args.args[1])
        self.assertIn("moves when its turn ends", out)
        self.assertIn("stays: no messages yet", out)

    def test_new_session_gets_only_these_chats(self) -> None:
        rc, _, new_pane, _, layout = self._run(["yoink", "-N", "-s", "g"], self._chats(), [("g", False)])
        self.assertEqual(rc, 0)
        new_pane.assert_not_called()
        self.assertIn(SID_A, layout)
        self.assertIn(SID_B, layout)
        self.assertEqual(layout.count('"_pane"'), 6)
        self.assertEqual(layout.count("--resume"), 2)
        self.assertEqual(layout.count('cwd "/w"'), 2)

    def test_min_panes_zero_adds_no_fresh_panes(self) -> None:
        _, out, new_pane, _, _ = self._run(["yoink", "--min-panes", "0", "-s", "g"], self._chats(), [("g", False)])
        self.assertEqual(new_pane.call_count, 2)
        self.assertNotIn("fresh", out)

    def test_match_and_dry_run(self) -> None:
        rc, out, new_pane, _, _ = self._run(["yoink", "login", "--dry-run", "-s", "g"], self._chats(), [("g", False)])
        self.assertEqual(rc, 0)
        self.assertIn("Would move 1 of 1", out)
        new_pane.assert_not_called()

    def test_nothing_found(self) -> None:
        rc, out, _, _, _ = self._run(["yoink"], [], [])
        self.assertEqual(rc, 0)
        self.assertIn("No loose agent chats", out)


class ResumeTitleTests(unittest.TestCase):
    def test_claude_resume_keeps_the_title_it_arrived_with(self) -> None:
        from panemog.config import load_config
        from panemog.hooks import handle_claude_hook
        from panemog.state import load_pane_state, save_pane_state

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}),
            mock.patch("panemog.hooks.apply_pane_appearance"),
        ):
            save_pane_state("g", "3", {
                "pane_id": "3", "session": "g", "agent": "claude", "session_id": SID_A,
                "title": "login bug", "title_source": "session", "status": "idle", "updated": time.time(),
            })
            handle_claude_hook(
                {"session_id": SID_A, "source": "resume", "cwd": "/w"}, "SessionStart", "g", "3",
                load_config(f"{tmp}/none.toml"), "mog",
            )
            self.assertEqual(load_pane_state("g", "3")["title"], "login bug")


if __name__ == "__main__":
    unittest.main()
