"""Stream privacy (`mog redact`) for commands that print prompts and titles.

Covers `mog send`, `mog queue`, `mog relay`, `mog blast` and `mog rename`/`pin`:
while redacted nothing printed may carry the real title, folder, prompt or screen
text, but the action itself must still reach the real pane with the real text.
"""

import argparse
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.state import save_pane_state

SESSION = "streamtest"
SECRET_TITLE = "acme-merger-tax"
SECRET_DIR = "/tmp/clientco-private-repo"
SECRET_PROMPT = "draft the clientco layoff memo"
SECRET_SCREEN = "quarterly numbers for clientco"
SECRETS = ("acme-merger", "clientco")

PANES = [
    {"id": 1, "title": "shell", "is_focused": True, "is_plugin": False, "pane_x": 0, "pane_y": 0},
    {"id": 3, "title": "claude", "is_focused": False, "is_plugin": False, "pane_x": 50, "pane_y": 0},
]


class StreamPromptBase(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(
            mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": str(self.tmp)}, clear=False)
        )
        for key in ("PANEMOG_REDACT", "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID", "ZELLIJ"):
            os.environ.pop(key, None)
        self.cfg_path = str(self.tmp / "missing.toml")
        save_pane_state(
            SESSION,
            "3",
            {
                "pane_id": "3",
                "session": SESSION,
                "agent": "claude",
                "status": "idle",
                "title": SECRET_TITLE,
                "cwd": SECRET_DIR,
                "slot": 2,
                "updated": 1.0,
            },
        )
        save_pane_state(
            SESSION,
            "1",
            {
                "pane_id": "1",
                "session": SESSION,
                "agent": "codex",
                "status": "working",
                "title": "other task",
                "cwd": "/tmp/other",
                "slot": 1,
                "updated": 1.0,
            },
        )

    def tearDown(self) -> None:
        self.stack.close()

    def redact(self, on: bool) -> None:
        os.environ["PANEMOG_REDACT"] = "1" if on else "0"

    def run_cmd(self, fn, args) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(args)
        return rc, out.getvalue() + err.getvalue()

    def assertNoLeak(self, text: str) -> None:
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def assertLeaks(self, text: str, needle: str) -> None:
        self.assertIn(needle, text)


class SendStreamTests(StreamPromptBase):
    def _args(self, **kw) -> argparse.Namespace:
        base = dict(
            target=SECRET_TITLE,
            text=[SECRET_PROMPT],
            session=SESSION,
            config=self.cfg_path,
            dry_run=False,
            json=False,
            yes=False,
            no_enter=False,
        )
        base.update(kw)
        return argparse.Namespace(**base)

    def _send(self, args) -> tuple[int, str, mock.Mock]:
        from panemog.sender import cmd_send

        with (
            mock.patch("panemog.sender.list_panes", return_value=PANES),
            mock.patch("panemog.sender.send_to_pane", return_value=True) as sent,
        ):
            rc, out = self.run_cmd(cmd_send, args)
        return rc, out, sent

    def test_redacted_dry_run_and_json_hide_title_and_text(self) -> None:
        self.redact(True)
        rc, out, _ = self._send(self._args(dry_run=True))
        self.assertEqual(rc, 0)
        self.assertNoLeak(out)
        self.assertIn("slot 2 · claude", out)
        self.assertIn("hidden in stream mode", out)

        rc, out, _ = self._send(self._args(json=True))
        payload = json.loads(out)
        self.assertNoLeak(out)
        self.assertTrue(payload["redacted"])
        self.assertEqual(payload["panes"][0]["title"], "slot 2 · claude")

    def test_redacted_send_still_types_real_text_into_matched_pane(self) -> None:
        self.redact(True)
        rc, out, sent = self._send(self._args())
        self.assertEqual(rc, 0)
        self.assertNoLeak(out)
        sent.assert_called_once_with(SESSION, "terminal_3", SECRET_PROMPT, press_enter=True)

    def test_not_redacted_output_unchanged(self) -> None:
        self.redact(False)
        _, out, _ = self._send(self._args(dry_run=True))
        self.assertIn(SECRET_TITLE, out)
        self.assertIn(repr(SECRET_PROMPT), out)
        _, out, _ = self._send(self._args(json=True))
        payload = json.loads(out)
        self.assertNotIn("redacted", payload)
        self.assertEqual(payload["text"], SECRET_PROMPT)


class QueueStreamTests(StreamPromptBase):
    def _args(self, action: str, **kw) -> argparse.Namespace:
        base = dict(queue_action=action, session=SESSION, config=self.cfg_path, json=False)
        base.update(kw)
        return argparse.Namespace(**base)

    def _queue(self, args, sender=None) -> tuple[int, str]:
        from panemog.queue import cmd_queue

        with mock.patch("panemog.queue.list_panes", return_value=PANES):
            if sender is not None:
                args.sender_fn = sender
            return self.run_cmd(cmd_queue, args)

    def test_redacted_add_list_next_hide_prompt_and_title(self) -> None:
        from panemog.queue import load_queues

        self.redact(True)
        rc, out = self._queue(self._args("add", target=SECRET_TITLE, prompt=SECRET_PROMPT))
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        self.assertIn("pane 3", out)
        # The real prompt is queued for the real pane.
        self.assertEqual(load_queues(SESSION)["panes"]["3"]["items"][0]["text"], SECRET_PROMPT)

        rc, out = self._queue(self._args("add", target="3", prompt=SECRET_PROMPT, json=True))
        self.assertNoLeak(out)
        self.assertTrue(json.loads(out)["redacted"])

        rc, out = self._queue(self._args("list"))
        self.assertNoLeak(out)
        self.assertIn("slot 2 · claude", out)
        rc, out = self._queue(self._args("list", json=True))
        self.assertNoLeak(out)

        calls: list[tuple] = []
        rc, out = self._queue(
            self._args("next", target="3"),
            sender=lambda s, t, text: calls.append((t, text)) or True,
        )
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        self.assertEqual(calls, [("terminal_3", SECRET_PROMPT)])

    def test_redacted_unknown_target_is_not_echoed(self) -> None:
        self.redact(True)
        rc, out = self._queue(self._args("add", target="clientco-nope", prompt="x"))
        self.assertEqual(rc, 1)
        self.assertNoLeak(out)

    def test_not_redacted_shows_prompt_and_title(self) -> None:
        self.redact(False)
        _, out = self._queue(self._args("add", target="3", prompt=SECRET_PROMPT))
        self.assertIn(repr(SECRET_PROMPT), out)
        _, out = self._queue(self._args("list"))
        self.assertIn(SECRET_TITLE, out)
        self.assertIn(SECRET_PROMPT, out)
        _, out = self._queue(self._args("list", json=True))
        self.assertNotIn("redacted", json.loads(out))


class RelayStreamTests(StreamPromptBase):
    def _relay(self, **kw) -> tuple[int, str, mock.Mock]:
        from panemog.relay import cmd_relay

        base = dict(source="1", target="3", session=SESSION, config=self.cfg_path, json=False)
        base.update(kw)
        with (
            mock.patch("panemog.relay.list_panes", return_value=PANES),
            mock.patch("panemog.relay.dump_screen", return_value=f"{SECRET_SCREEN}\n$ "),
            mock.patch("panemog.relay.send_to_pane", return_value=True) as sent,
            mock.patch("panemog.relay.record_event"),
        ):
            rc, out = self.run_cmd(cmd_relay, argparse.Namespace(**base))
        return rc, out, sent

    def test_redacted_dry_run_and_json_hide_payload_and_titles(self) -> None:
        self.redact(True)
        rc, out, _ = self._relay(dry_run=True)
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        self.assertIn("slot 2 · claude", out)
        rc, out, _ = self._relay(json=True, dry_run=True)
        self.assertNoLeak(out)
        payload = json.loads(out)
        self.assertTrue(payload["redacted"])
        self.assertEqual(payload["source"]["cwd"], "")

    def test_redacted_relay_sends_real_payload_to_destination(self) -> None:
        self.redact(True)
        rc, out, sent = self._relay(target=SECRET_TITLE)
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        self.assertEqual(sent.call_args.args[1], "terminal_3")
        self.assertIn(SECRET_SCREEN, sent.call_args.args[2])

    def test_redacted_unknown_target_is_not_echoed(self) -> None:
        self.redact(True)
        rc, out, _ = self._relay(target="clientco-nope")
        self.assertEqual(rc, 1)
        self.assertNoLeak(out)

    def test_not_redacted_dry_run_shows_payload(self) -> None:
        self.redact(False)
        _, out, _ = self._relay(dry_run=True)
        self.assertIn(SECRET_SCREEN, out)
        self.assertIn(SECRET_TITLE, out)
        _, out, _ = self._relay(json=True, dry_run=True)
        self.assertNotIn("redacted", json.loads(out))


class BlastStreamTests(StreamPromptBase):
    def _blast(self, **kw) -> tuple[int, str, mock.Mock]:
        from panemog.blast import cmd_blast

        base = dict(
            prompt=SECRET_PROMPT,
            all=True,
            session=SESSION,
            config=self.cfg_path,
            json=False,
            dry_run=False,
            stagger_ms=0,
        )
        base.update(kw)
        with (
            mock.patch("panemog.blast.list_panes", return_value=PANES),
            mock.patch("panemog.blast._send_to_pane", return_value=True) as sent,
            mock.patch("panemog.blast._record_event"),
        ):
            rc, out = self.run_cmd(cmd_blast, argparse.Namespace(**base))
        return rc, out, sent

    def test_redacted_dry_run_and_json_hide_prompt_titles_and_folders(self) -> None:
        self.redact(True)
        rc, out, _ = self._blast(dry_run=True)
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        self.assertIn("slot 2 · claude", out)
        rc, out, _ = self._blast(json=True, dry_run=True)
        self.assertNoLeak(out)
        self.assertTrue(json.loads(out)["redacted"])

    def test_redacted_blast_sends_real_prompt(self) -> None:
        self.redact(True)
        rc, out, sent = self._blast()
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        targets = sorted(call.args[1] for call in sent.call_args_list)
        self.assertEqual(targets, ["terminal_1", "terminal_3"])
        self.assertTrue(all(call.args[2] == SECRET_PROMPT for call in sent.call_args_list))

    def test_redacted_picker_masks_titles_but_returns_real_targets(self) -> None:
        from panemog.blast import pick_targets_interactively

        self.redact(True)
        candidates = [
            {"pane_id": "terminal_3", "agent": "claude", "status": "idle",
             "title": SECRET_TITLE, "cwd": SECRET_DIR},
        ]
        out = io.StringIO()
        picked = pick_targets_interactively(
            candidates, input_fn=lambda _p: "1", out=out, session=SESSION, redacted=True
        )
        self.assertNoLeak(out.getvalue())
        self.assertIn("slot 2 · claude", out.getvalue())
        self.assertEqual(picked[0]["title"], SECRET_TITLE)

    def test_not_redacted_dry_run_shows_prompt(self) -> None:
        self.redact(False)
        _, out, _ = self._blast(dry_run=True)
        self.assertIn(repr(SECRET_PROMPT), out)
        self.assertIn(SECRET_TITLE, out)


class RenameStreamTests(StreamPromptBase):
    def _rename(self, title: str) -> tuple[int, str]:
        from panemog.renamer import cmd_rename

        args = argparse.Namespace(
            title=title, pane="3", session=SESSION, config=self.cfg_path, unlock=False
        )
        with mock.patch("panemog.renamer.apply_pane_appearance"):
            return self.run_cmd(cmd_rename, args)

    def test_redacted_pin_saves_real_title_but_prints_slot_label(self) -> None:
        from panemog.state import load_pane_state

        self.redact(True)
        rc, out = self._rename("clientco launch plan")
        self.assertEqual(rc, 0, out)
        self.assertNoLeak(out)
        self.assertIn("slot 2 · claude", out)
        self.assertEqual(load_pane_state(SESSION, "3")["title"], "clientco launch plan")

    def test_not_redacted_pin_prints_title(self) -> None:
        self.redact(False)
        _, out = self._rename("clientco launch plan")
        self.assertIn("clientco launch plan", out)


if __name__ == "__main__":
    unittest.main()
