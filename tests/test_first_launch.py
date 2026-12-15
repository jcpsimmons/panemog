"""First launch with only some agents installed, missing Zellij, and opt-in mouse defaults."""

from __future__ import annotations

import copy
import io
import os
import tempfile
import tomllib
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.config import (
    DEFAULT_CONFIG,
    DEFAULT_CONFIG_TOML,
    grid_rows_explicit,
    load_config,
)
from panemog.mouse_daemon import load_mouse_flags
from panemog.onboard import missing_grid_agents, recommended_rows_for_config


def _which_only(*names: str):
    present = set(names)

    def fake(cmd: str, *args, **kwargs):
        return f"/fake/bin/{cmd}" if cmd in present else None

    return fake


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class RecommendedRowsTests(unittest.TestCase):
    def test_claude_only_gets_claude_grid(self) -> None:
        rows, installed = recommended_rows_for_config(
            copy.deepcopy(DEFAULT_CONFIG), which_fn=_which_only("claude")
        )
        self.assertEqual(installed, ["claude"])
        self.assertEqual(rows, [["claude", "claude"], ["claude", "claude"]])

    def test_custom_command_counts_as_installed(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["agents"]["claude"]["command"] = ["my-claude"]
        rows, installed = recommended_rows_for_config(cfg, which_fn=_which_only("my-claude"))
        self.assertEqual(installed, ["claude"])
        self.assertEqual(missing_grid_agents(rows, cfg, which_fn=_which_only("my-claude")), [])

    def test_missing_grid_agents_reports_in_grid_order(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        rows = [["agy", "agy"], ["claude", "codex"]]
        self.assertEqual(
            missing_grid_agents(rows, cfg, which_fn=_which_only("claude")), ["agy", "codex"]
        )

    def test_grid_rows_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.toml"
            self.assertFalse(grid_rows_explicit(path))
            path.write_text("[grid]\nsession = 'x'\n", encoding="utf-8")
            self.assertFalse(grid_rows_explicit(path))
            path.write_text('[grid]\nrows = [["claude"]]\n', encoding="utf-8")
            self.assertTrue(grid_rows_explicit(path))


class InitTests(unittest.TestCase):
    def test_init_tailors_rows_to_installed_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            with mock.patch("shutil.which", side_effect=_which_only("claude")):
                rc, out, _ = _run(["init", "--config", str(path)])
            self.assertEqual(rc, 0)
            self.assertIn("detected claude", out)
            parsed = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["grid"]["rows"], [["claude", "claude"], ["claude", "claude"]])
            self.assertFalse(parsed["mouse"]["hover_focus"])

    def test_init_with_no_agents_writes_default_and_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            with mock.patch("shutil.which", return_value=None):
                rc, out, _ = _run(["init", "--config", str(path)])
            self.assertEqual(rc, 0)
            self.assertIn("no supported agent", out)
            self.assertEqual(path.read_text(encoding="utf-8"), DEFAULT_CONFIG_TOML)

    def test_init_never_overwrites_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text("# mine\n", encoding="utf-8")
            with mock.patch("shutil.which", side_effect=_which_only("claude")):
                rc, out, _ = _run(["init", "--config", str(path)])
                self.assertIn("already exists", out)
                self.assertEqual(path.read_text(encoding="utf-8"), "# mine\n")
                rc, out, _ = _run(["init", "--force", "--config", str(path)])
            self.assertIn("detected claude", out)
            self.assertNotEqual(path.read_text(encoding="utf-8"), "# mine\n")


class LaunchTests(unittest.TestCase):
    def _launch(self, argv: list[str], which: object, cfg_text: str | None = None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Path(tmp.name) / "config.toml"
        if cfg_text is not None:
            cfg.write_text(cfg_text, encoding="utf-8")
        with ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp.name}))
            stack.enter_context(mock.patch("shutil.which", side_effect=which))
            stack.enter_context(
                mock.patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "0.45.1"))
            )
            stack.enter_context(mock.patch("panemog.cli.list_sessions", return_value=[]))
            stack.enter_context(mock.patch("panemog.cli.should_play_splash", return_value=False))
            stack.enter_context(mock.patch("panemog.cli.ensure_mouse_daemon"))
            execvp = stack.enter_context(mock.patch("os.execvp"))
            rc, out, err = _run([*argv, "--config", str(cfg)])
        return rc, out, err, execvp

    def test_claude_only_dry_run_uses_only_claude(self) -> None:
        rc, out, err, _ = self._launch(["--dry-run"], _which_only("claude"))
        self.assertEqual(rc, 0)
        self.assertIn("claude", out)
        self.assertNotIn("agy", out)
        self.assertEqual(err, "")

    def test_claude_only_launch_has_no_missing_note(self) -> None:
        rc, _, err, execvp = self._launch([], _which_only("claude"))
        self.assertEqual(rc, 0)
        execvp.assert_called_once()
        self.assertEqual(err, "")

    def test_config_without_rows_still_auto(self) -> None:
        rc, out, _, _ = self._launch(["--dry-run"], _which_only("claude"), "[grid]\nsession = 'x'\n")
        self.assertEqual(rc, 0)
        self.assertNotIn("agy", out)

    def test_explicit_rows_are_honoured_with_note(self) -> None:
        cfg = '[grid]\nrows = [["agy", "claude"]]\n'
        rc, _, err, execvp = self._launch([], _which_only("claude"), cfg)
        self.assertEqual(rc, 0)
        execvp.assert_called_once()
        self.assertIn("'agy'", err)
        self.assertNotIn("'claude'", err)
        self.assertIn("mog --agents claude:4", err)

    def test_explicit_agents_flag_is_honoured_with_note(self) -> None:
        rc, _, err, execvp = self._launch(["--agents", "agy:2"], _which_only("claude"))
        self.assertEqual(rc, 0)
        execvp.assert_called_once()
        self.assertIn("'agy'", err)

    def test_explicit_custom_command_is_not_reported_missing(self) -> None:
        cfg = '[grid]\nrows = [["agy"]]\n[agents.agy]\ncommand = ["my-agy"]\n'
        rc, _, err, _ = self._launch([], _which_only("my-agy"), cfg)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

    def test_no_agents_installed_stops_before_grid(self) -> None:
        rc, _, err, execvp = self._launch([], _which_only())
        self.assertEqual(rc, 1)
        execvp.assert_not_called()
        self.assertIn("No supported coding agent", err)
        self.assertIn("mog onboard", err)

    def test_no_agents_installed_dry_run_still_works(self) -> None:
        rc, out, err, execvp = self._launch(["--dry-run"], _which_only())
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip())
        self.assertIn("No supported coding agent", err)
        execvp.assert_not_called()

    def test_no_agents_with_explicit_rows_still_launches(self) -> None:
        cfg = '[grid]\nrows = [["agy"]]\n'
        rc, _, err, execvp = self._launch([], _which_only(), cfg)
        self.assertEqual(rc, 0)
        execvp.assert_called_once()
        self.assertIn("'agy'", err)


class ZellijMissingTests(unittest.TestCase):
    def _run_missing(self, platform: str) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}),
                mock.patch("panemog.zellij.find_zellij", return_value=None),
                mock.patch("sys.platform", platform),
                mock.patch("panemog.cli.should_play_splash", return_value=False),
            ):
                return _run(["--agents", "claude:2", "--config", str(Path(tmp) / "c.toml")])

    def test_missing_zellij_prints_clean_hint_on_macos(self) -> None:
        rc, _, err = self._run_missing("darwin")
        self.assertEqual(rc, 1)
        self.assertIn("zellij not found", err)
        self.assertIn("brew install zellij", err)
        self.assertNotIn("Traceback", err)
        self.assertLessEqual(len(err.strip().splitlines()), 2)

    def test_missing_zellij_prints_link_elsewhere(self) -> None:
        rc, _, err = self._run_missing("linux")
        self.assertEqual(rc, 1)
        self.assertIn("https://zellij.dev", err)
        self.assertNotIn("brew", err)

    def test_other_commands_exit_cleanly_too(self) -> None:
        with (
            mock.patch("panemog.zellij.find_zellij", return_value=None),
            mock.patch("sys.platform", "darwin"),
        ):
            rc, _, err = _run(["status"])
        self.assertEqual(rc, 1)
        self.assertIn("brew install zellij", err)

    def test_unrelated_runtime_errors_still_propagate(self) -> None:
        with mock.patch("panemog.cli._cmd_launch", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                main([])


class MouseOptInTests(unittest.TestCase):
    def test_defaults_are_off_in_config_and_toml(self) -> None:
        parsed = tomllib.loads(DEFAULT_CONFIG_TOML)
        for mouse in (DEFAULT_CONFIG["mouse"], parsed["mouse"]):
            self.assertFalse(mouse["hover_focus"])
            self.assertFalse(mouse["wispr_auto_enter"])
            self.assertTrue(mouse["middle_click_zoom"])
            self.assertTrue(mouse["shift_right_click_clone"])
        self.assertIn("mog mouse on", DEFAULT_CONFIG_TOML)

    def test_missing_mouse_keys_fall_back_to_off(self) -> None:
        self.assertEqual(load_mouse_flags("s", {"mouse": {}}), (False, False))

    def test_explicit_true_is_honoured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.toml"
            path.write_text("[mouse]\nhover_focus = true\nwispr_auto_enter = true\n", encoding="utf-8")
            cfg = load_config(path)
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}):
                self.assertEqual(load_mouse_flags("s", cfg), (True, True))

    def test_mouse_on_from_default_enables_and_persists_per_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "none.toml"
            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}),
                mock.patch("panemog.mouse_daemon.ensure_mouse_daemon", return_value=True) as ensure,
            ):
                cfg = load_config(cfg_file)
                self.assertEqual(load_mouse_flags("work", cfg), (False, False))
                rc, _, _ = _run(["mouse", "on", "-s", "work", "--config", str(cfg_file)])
                self.assertEqual(rc, 0)
                ensure.assert_called()
                self.assertEqual(load_mouse_flags("work", cfg), (True, True))
                # Saved per session name: another session still follows the (off) config.
                self.assertEqual(load_mouse_flags("other", cfg), (False, False))

    def test_doctor_does_not_flag_default_off(self) -> None:
        from panemog.doctor import _check_mouse

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}),
                mock.patch("panemog.doctor.sys.platform", "darwin"),
            ):
                res = _check_mouse("work", load_config(Path(tmp) / "none.toml"))
        self.assertEqual(res["status"], "ok")
        self.assertIn("Disabled", res["detail"])


if __name__ == "__main__":
    unittest.main()
