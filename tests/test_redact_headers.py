"""Stream privacy (`mog redact`) must mask task titles and branches on every pane header."""

import argparse
import io
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.config import load_config
from panemog.flasher import run_flasher
from panemog.redact import set_redacted
from panemog.state import save_pane_state

SECRET = "acme-merger-tax"


class RedactHeaderTestBase(unittest.TestCase):
    def _env(self, stack: ExitStack, *, redact: str | None) -> Path:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        env = {"PANEMOG_STATE_DIR": str(tmp)}
        stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
        os.environ.pop("PANEMOG_REDACT", None)
        if redact is not None:
            os.environ["PANEMOG_REDACT"] = redact
        # Git badge would show the branch; force it on so a leak is visible.
        stack.enter_context(
            mock.patch("panemog.gitinfo.get_git_info", return_value={"branch": "feat/secret-deal"})
        )
        return tmp

    def _cfg(self, tmp: Path) -> dict:
        cfg = load_config(tmp / "missing.toml")
        cfg["grid"]["show_git_branch"] = "always"
        return cfg

    def assertNoLeak(self, texts: list[str]) -> None:
        for text in texts:
            self.assertNotIn(SECRET, text)
            self.assertNotIn("secret-deal", text)


class FlasherRedactTests(RedactHeaderTestBase):
    def _save(self, mode: str, status: str) -> None:
        save_pane_state(
            "panemog",
            "3",
            {
                "pane_id": "3",
                "session": "panemog",
                "agent": "claude",
                "status": status,
                "title": SECRET,
                "cwd": "/tmp/repo",
                "slot": 2,
                "flash_token": "tok",
                "flash_mode": mode,
            },
        )

    def _run(self, tmp: Path, mode: str, focus: list[str], status_toml: str = "", **kw) -> list[str]:
        renames: list[str] = []
        cfg_path = tmp / "cfg.toml"
        cfg_path.write_text(
            f'[grid]\nshow_git_branch = "always"\n[status]\n{status_toml}', encoding="utf-8"
        )
        with (
            mock.patch("panemog.flasher.pane_focus_state", side_effect=iter(focus)),
            mock.patch(
                "panemog.flasher.rename_pane",
                side_effect=lambda _s, _p, title: renames.append(title) or True,
            ),
            mock.patch("panemog.attention.set_pane_color", return_value=True),
        ):
            run_flasher("panemog", "3", "tok", mode=mode, config_override=str(cfg_path), **kw)
        return renames

    def test_done_mode_flash_and_restore_are_redacted(self) -> None:
        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            self._save("done", "idle")
            t = [0.0]

            def sleep(sec: float) -> None:
                t[0] += sec

            renames = self._run(
                tmp,
                "done",
                ["unfocused", "unfocused", "focused"],
                sleep_fn=sleep,
                monotonic_fn=lambda: t[0],
            )
        self.assertEqual(
            renames,
            ["🟡 READY · slot 2 · claude", "🟠 ✓ slot 2 · claude", "🟠 ✓ slot 2 · claude"],
        )

    def test_waiting_mode_flash_notification_and_timeout_restore_are_redacted(self) -> None:
        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            self._save("waiting", "waiting")
            t = [0.0]

            def sleep(sec: float) -> None:
                t[0] += sec

            notes: list[str] = []
            stack.enter_context(
                mock.patch(
                    "panemog.flasher.send_macos_notification",
                    side_effect=lambda _t, msg: notes.append(msg) or True,
                )
            )
            renames = self._run(
                tmp,
                "waiting",
                ["unfocused"] * 10,
                "flash_max_seconds = 2.0\nnotify_on_waiting_seconds = 0.5\n",
                sleep_fn=sleep,
                monotonic_fn=lambda: t[0],
            )
        self.assertTrue(renames)
        self.assertEqual(renames[0], "🔴 WAIT ! slot 2 · claude")
        self.assertEqual(renames[-1], "🟠 ! slot 2 · claude")
        self.assertNoLeak(renames)
        self.assertEqual(notes, ["claude: slot 2 · claude"])

    def test_redaction_turned_on_mid_flash_takes_effect_next_tick(self) -> None:
        with ExitStack() as stack:
            tmp = self._env(stack, redact=None)
            self._save("waiting", "waiting")
            calls = [0]

            def sleep(_sec: float) -> None:
                calls[0] += 1
                if calls[0] == 1:
                    set_redacted(True, "panemog")
                if calls[0] >= 3:
                    from panemog.state import load_pane_state

                    st = load_pane_state("panemog", "3")
                    st.pop("flash_token", None)
                    save_pane_state("panemog", "3", st)

            renames = self._run(tmp, "waiting", ["unfocused"] * 10, sleep_fn=sleep)
        self.assertEqual(renames[0], "🔴 WAIT ! acme-merger-tax [feat/secret-deal]")
        self.assertEqual(renames[1:], ["🟠 ! slot 2 · claude", "🔴 WAIT ! slot 2 · claude"])

    def test_unredacted_flash_is_unchanged(self) -> None:
        with ExitStack() as stack:
            tmp = self._env(stack, redact="0")
            self._save("done", "idle")
            renames = self._run(tmp, "done", ["unfocused", "focused"], sleep_fn=lambda _s: None)
        self.assertEqual(
            renames,
            [
                "🟡 READY · acme-merger-tax [feat/secret-deal]",
                "🟠 ✓ acme-merger-tax [feat/secret-deal]",
            ],
        )


class AckRestoreRedactTests(RedactHeaderTestBase):
    def test_mouse_daemon_click_ack_restores_redacted_title(self) -> None:
        from panemog.mouse_daemon import _acknowledge_pane_click

        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            save_pane_state(
                "panemog",
                "3",
                {
                    "pane_id": "3",
                    "agent": "claude",
                    "status": "idle",
                    "title": SECRET,
                    "cwd": "/tmp/repo",
                    "slot": 4,
                    "flash_token": "tok",
                    "flash_mode": "done",
                },
            )
            stack.enter_context(mock.patch("panemog.mouse_daemon.apply_attention_visual"))
            ren = stack.enter_context(mock.patch("panemog.mouse_daemon.rename_pane"))
            stack.enter_context(mock.patch("panemog.atari_sfx.play_cue"))
            self.assertTrue(_acknowledge_pane_click("panemog", "3", self._cfg(tmp)))
        ren.assert_called_once_with("panemog", "3", "🟠 ✓ slot 4 · claude")

    def test_mouse_actions_clear_done_restores_redacted_title(self) -> None:
        from panemog.mouse_actions import _clear_done_attention

        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            state = {
                "pane_id": "1",
                "agent": "claude",
                "status": "idle",
                "title": SECRET,
                "cwd": "/tmp/repo",
                "slot": 1,
                "flash_token": "tok",
                "flash_mode": "done",
            }
            save_pane_state("panemog", "1", state)
            stack.enter_context(mock.patch("panemog.mouse_actions.apply_attention_visual"))
            ren = stack.enter_context(mock.patch("panemog.mouse_actions.rename_pane"))
            ok = _clear_done_attention(
                self._cfg(tmp), "panemog", {"id": 1, "title": SECRET}, state, "1", "1", "terminal_1"
            )
        self.assertTrue(ok)
        ren.assert_called_once_with("panemog", "terminal_1", "🟠 ✓ slot 1 · claude")


class NewPaneNameRedactTests(RedactHeaderTestBase):
    def test_worktree_pane_name_hides_branch(self) -> None:
        from panemog.worktrees import spawn_worktree_pane

        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            repo = (tmp / "app").resolve()
            repo.mkdir()
            stack.enter_context(mock.patch("panemog.worktrees.find_repo_root", return_value=repo))
            stack.enter_context(mock.patch("panemog.worktrees.current_tab_info", return_value=None))
            stack.enter_context(mock.patch("panemog.worktrees.list_tabs", return_value=[]))
            stack.enter_context(mock.patch("panemog.worktrees.list_panes", return_value=[]))
            stack.enter_context(mock.patch("panemog.zellij.find_zellij", return_value="/usr/bin/zellij"))
            out = io.StringIO()
            stack.enter_context(redirect_stdout(out))
            rc = spawn_worktree_pane(
                self._cfg(tmp), "work", "feat/secret-deal", "codex", cwd=repo,
                dry_run=True, panemog_bin="mog",
            )
        self.assertEqual(rc, 0)
        # The dry-run command carries the worktree path (which names the branch),
        # so stream mode prints a summary instead of the command.
        text = out.getvalue()
        self.assertIn("slot 1", text)
        self.assertNotIn("secret-deal", text)
        self.assertNotIn("--cwd", text)

    def test_fork_pane_name_hides_title(self) -> None:
        from panemog import forks

        with ExitStack() as stack:
            self._env(stack, redact="1")
            stack.enter_context(mock.patch.object(forks.time, "sleep"))
            stack.enter_context(mock.patch("panemog.zellij.list_panes", return_value=[]))
            np = stack.enter_context(
                mock.patch("panemog.zellij.new_pane", return_value=(True, "terminal_9"))
            )
            stack.enter_context(mock.patch("panemog.zellij.focus_pane_id"))
            stack.enter_context(mock.patch("panemog.adder._count_active_tiled_panes", return_value=2))
            args = argparse.Namespace(
                session="grid", source_pane="4", agent="claude", resume="sid",
                cwd="/tmp/app", title=SECRET, transcript="", config=None,
            )
            self.assertEqual(forks.cmd_fork_pane(args, panemog_bin="mog"), 0)
        self.assertEqual(np.call_args.kwargs["name"], "🟠 ✓ slot 3 · claude")

    def test_snapshot_restore_layout_hides_titles(self) -> None:
        from panemog.snapshots import build_restore_kdl

        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            kdl = build_restore_kdl(
                {
                    "session": "work",
                    "rows": [[{"pane_id": "1", "agent": "claude", "cwd": "/tmp/a",
                               "session_id": "", "title": SECRET, "status": "idle"}]],
                },
                self._cfg(tmp),
            )
        self.assertNotIn(SECRET, kdl)
        self.assertIn('name="🟠 slot 1 · claude"', kdl)

    def test_template_layout_hides_titles(self) -> None:
        from panemog.templates import render_template_kdl

        with ExitStack() as stack:
            tmp = self._env(stack, redact="1")
            kdl = render_template_kdl(
                {"rows": [[{"agent": "codex", "cwd": "/tmp", "title": SECRET}]]},
                self._cfg(tmp),
                session_name="work",
            )
        self.assertNotIn(SECRET, kdl)
        self.assertIn('slot 1 · codex"', kdl)


if __name__ == "__main__":
    unittest.main()
