from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from panemog import capacity, find, router, zellij
from panemog.config import DEFAULT_CONFIG
from panemog.layout import parse_terminal_command

ID = "11111111-1111-4111-8111-11111111111"


def chat(n: int, title: str, body: str = "", **kw: object) -> dict:
    return {"agent": "claude", "id": f"{ID}{n}", "title": title, "cwd": "/w", "body": body,
            "updated": float(n), "live": False, "typed": True, "gone": False, "host": "local", **kw}


class FindTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = {**DEFAULT_CONFIG, "machines": {"box": {"ssh": "me@box"}}}

    def test_all_words_beat_some_and_titles_beat_prompts(self) -> None:
        chats = [chat(1, "Login fix"), chat(2, "Other", "fix the login"), chat(3, "login page")]
        self.assertEqual([c["updated"] for c in find.search(chats, ["fix", "login"])], [1.0, 2.0])
        self.assertEqual([c["updated"] for c in find.search(chats, [])], [3.0, 2.0, 1.0])
        self.assertEqual(len(find.search(chats, ["login", "zzz"])), 3)
        self.assertEqual(find.search(chats, ["zzz"]), [])

    def test_scan_is_validated(self) -> None:
        good = json.dumps({"agent": "codex", "id": f"{ID}1", "title": "a\x1b[31mb", "updated": 5})
        bad = json.dumps({"agent": "codex", "id": "--help"})
        self.assertIsNone(find.parse_scan(good))  # cut short
        chats = find.parse_scan("\n".join([good, bad, "junk", '{"done": true}']))
        self.assertEqual([c["title"] for c in chats or []], ["a[31mb"])

    def test_sleeping_machine_keeps_its_chats(self) -> None:
        rows = {k: v for k, v in chat(1, "x").items() if k != "host"}
        with mock.patch.object(find, "scan_host", return_value=[rows]):
            self.assertEqual(find.refresh(self.cfg, ["local", "box"]), [])
        with mock.patch.object(find, "scan_host", side_effect=lambda c, h: [] if h == "local" else None):
            self.assertEqual(find.refresh(self.cfg, ["local", "box"]), ["box"])
        chats, _ = find.load_index(["local", "box"])
        self.assertEqual([c["host"] for c in chats], ["box"])
        self.assertEqual(os.stat(os.path.join(os.environ["PANEMOG_STATE_DIR"], "chats.sqlite")).st_mode & 0o77, 0)

    def test_remote_resume_command(self) -> None:
        with mock.patch.object(find.os, "execvp") as run, mock.patch.dict(os.environ, {"ZELLIJ_SESSION_NAME": ""}):
            find.open_chat(self.cfg, chat(1, "x", agent="codex", host="box", cwd="/a b"), "", None)
        argv = run.call_args.args[1]
        self.assertEqual(argv[:3], ["ssh", "-t", "me@box"])
        self.assertIn(f"codex resume {ID}1", argv[3])

    def test_missing_folder(self) -> None:
        with mock.patch.object(find.os, "execvp") as run, mock.patch.dict(os.environ, {"ZELLIJ_SESSION_NAME": ""}):
            self.assertEqual(find.open_chat(self.cfg, chat(1, "x", host="box", gone=True), "", None), 1)
            run.assert_not_called()
            find.open_chat(self.cfg, chat(1, "x", agent="codex", host="box", gone=True), "", None)
        self.assertIn('"$HOME"', run.call_args.args[1][3])

    def test_balance_fallback_never_closes_other_tabs(self) -> None:
        def run(cmd: list[str], **_: object) -> mock.Mock:
            bad = "--apply-only-to-active-tab" in cmd
            return mock.Mock(returncode=2 if bad else 0, stderr="No active tab found" if bad else "")

        for tabs, ok, calls in ((1, True, 2), (2, False, 1), (0, False, 1)):
            with (
                mock.patch.object(zellij, "list_tabs", return_value=[{}] * tabs),
                mock.patch.object(zellij, "find_zellij", return_value="zellij"),
                mock.patch.object(zellij.subprocess, "run", side_effect=run) as ran,
            ):
                self.assertEqual(zellij.override_layout("s", "layout {}")[0], ok)
                self.assertEqual(ran.call_count, calls)

    def test_remote_pane_command_survives_balance(self) -> None:
        args = ["_pane", "--agent", "claude@box", "--cwd", "/a b", "--remote-cwd=/c d", "--resume", f"{ID}1"]
        self.assertEqual(parse_terminal_command("mog " + " ".join(args)), ("mog", args))
        args[5] = "--remote-cwd="
        self.assertEqual(parse_terminal_command("mog " + " ".join(args)), ("mog", args))


class CapacityTests(unittest.TestCase):
    def test_parsers_report_the_fullest_limit(self) -> None:
        text = (
            "Current session: 12% used · resets 3pm (America/Phoenix)\n"
            "Current week (all models): 97% used · day 4 of 7 · resets Dec 31 at 8am (America/Phoenix)\n"
            "Current week (Fable): 100% used\n"
        )
        self.assertEqual(capacity.parse_claude(text), {"used": 97.0, "resets": "Dec 31 at 8am"})
        agy = "Gemini Models\tWeekly Limit Remaining\t40%\t2027-01-03T03:16:25Z\nClaude and GPT models\tWeekly Limit Remaining\t0%\t\n"
        self.assertEqual((capacity.parse_agy(agy) or {})["used"], 60.0)
        now = time.time()
        line = json.dumps({"payload": {"rate_limits": {
            "primary": {"used_percent": 99, "resets_at": now - 5}, "secondary": {"used_percent": 30, "resets_at": now + 5},
        }}}, separators=(",", ":")).encode()
        self.assertEqual((capacity.parse_codex([line, b"{}"], now) or {})["used"], 30.0)
        self.assertIsNone(capacity.parse_claude("not signed in"))

    def plan(self, usage: dict[str, float], to: list[str], **kw: object) -> dict:
        cfg = {**DEFAULT_CONFIG, "router": {**DEFAULT_CONFIG["router"], "rules": [{"match": ".", "to": to}]}}
        up = lambda c, m, a, d="": {"up": True, "ready": True, "dir": True, "agents": list(a), "error": ""}  # noqa: E731
        used = lambda agents, **k: {a: {"used": usage[a], "resets": ""} for a in agents if a in usage}  # noqa: E731
        with mock.patch.object(router, "probe", side_effect=up), mock.patch.object(router, "plan_usage", side_effect=used):
            return router.plan_route(cfg, "task", tempfile.gettempdir(), **kw)

    def test_full_plan_goes_to_the_next_target(self) -> None:
        plan = self.plan({"claude": 98, "codex": 10}, ["claude", "codex"])
        self.assertEqual(plan["chosen"]["target"], "codex")
        self.assertTrue(plan["clear"])

    def test_offers_the_roomiest_agent_when_the_list_is_out(self) -> None:
        plan = self.plan({"claude": 98, "codex": 60, "agy": 5}, ["claude"])
        self.assertEqual(plan["chosen"]["target"], "agy")
        self.assertFalse(plan["clear"])
        self.assertIsNone(self.plan({"claude": 98, "codex": 99, "agy": 99}, ["claude"])["chosen"])

    def test_a_named_target_is_not_second_guessed(self) -> None:
        self.assertEqual(self.plan({"claude": 100}, ["codex"], forced="claude")["chosen"]["target"], "claude")


if __name__ == "__main__":
    unittest.main()
