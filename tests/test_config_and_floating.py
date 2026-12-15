"""`--config` reaches every pane, and floating shells are not grid panes."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from panemog import cli
from panemog.config import DEFAULT_CONFIG, export_config_env
from panemog.snapshots import build_restore_kdl
from panemog.templates import render_template_kdl
from panemog.zellij import is_grid_pane

TILED = {"id": 0, "title": "t", "terminal_command": "mog _pane --agent claude"}
SHELL = {"id": 5, "title": "zsh", "is_floating": True, "terminal_command": "/bin/zsh"}
FLOAT_AGENT = {"id": 6, "title": "a", "is_floating": True}
STATES = [
    {"pane_id": "0", "agent": "claude", "status": "idle", "title": "one"},
    {"pane_id": "6", "agent": "codex", "status": "idle", "title": "two"},
]


class ConfigReachesPanesTests(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("PANEMOG_CONFIG", None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.cfg = self.dir / "alt.toml"
        self.cfg.write_text('[grid]\nrows = [["claude", "codex"]]\n')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)

    def test_relative_config_is_absolute_on_every_pane(self) -> None:
        os.chdir(self.dir)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = cli.main(["--config", "alt.toml", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().count(f'"--config" "{self.cfg}"'), 2)

    def test_no_config_adds_nothing(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["--agents", "claude:2", "--dry-run"])
        self.assertNotIn("--config", out.getvalue())

    def test_launch_exports_config_to_zellij(self) -> None:
        seen = {}
        with (
            mock.patch("panemog.cli.check_zellij", return_value=("/z", "0.46")),
            mock.patch("panemog.cli.list_sessions", return_value=[]),
            mock.patch("panemog.cli.ensure_mouse_daemon"),
            mock.patch("panemog.cli.state_dir", return_value=self.dir),
            mock.patch("panemog.cli.os.execvp", side_effect=lambda *_: seen.update(os.environ)),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            cli.main(["--config", str(self.cfg), "--no-splash"])
        self.assertEqual(seen.get("PANEMOG_CONFIG"), str(self.cfg))

    def test_export_ignores_missing_override(self) -> None:
        export_config_env(None)
        self.assertNotIn("PANEMOG_CONFIG", os.environ)

    def test_template_and_restore_layouts(self) -> None:
        pane = {"agent": "claude", "cwd": "/tmp"}
        kdl = render_template_kdl(
            {"rows": [[pane]]}, DEFAULT_CONFIG, session_name="s", config_override="/x/alt.toml"
        )
        self.assertIn('"--config" "/x/alt.toml"', kdl)
        kdl = build_restore_kdl(
            {"session": "s", "rows": [[pane]]}, DEFAULT_CONFIG,
            resume_sessions=False, config_override="/x/alt.toml",
        )
        self.assertIn('"--config" "/x/alt.toml"', kdl)


class FloatingPaneTests(unittest.TestCase):
    def test_is_grid_pane(self) -> None:
        self.assertTrue(is_grid_pane(TILED))
        self.assertTrue(is_grid_pane({"id": 1, "terminal_command": "/bin/zsh"}))
        self.assertFalse(is_grid_pane(SHELL, {}))
        self.assertTrue(is_grid_pane(FLOAT_AGENT, STATES[1]))
        self.assertTrue(is_grid_pane({**TILED, "is_floating": True}))
        self.assertFalse(is_grid_pane({"id": 2, "is_plugin": True}))

    def _patches(self, mod: str):
        return (
            mock.patch(f"panemog.{mod}.list_panes", return_value=[TILED, SHELL, FLOAT_AGENT]),
            mock.patch(f"panemog.{mod}.list_pane_states", return_value=STATES),
        )

    def _status_ids(self, *argv: str) -> list[str]:
        out = io.StringIO()
        a, b = self._patches("cli")
        with a, b, mock.patch("panemog.cli.prune_stale_pane_states"), contextlib.redirect_stdout(out):
            cli.main(["status", "--json", "-s", "s", *argv])
        return [str(p["pane_id"]) for p in json.loads(out.getvalue())["panes"]]

    def test_status(self) -> None:
        self.assertEqual(self._status_ids(), ["0", "6"])

    def test_refresh_leaves_floating_shell_alone(self) -> None:
        out = io.StringIO()
        a, b = self._patches("cli")
        with (
            a, b,
            mock.patch("panemog.cli.check_zellij"),
            mock.patch("panemog.cli.prune_stale_pane_states"),
            mock.patch("panemog.cli.sync_agy_clears"),
            mock.patch("panemog.cli.apply_pane_appearance"),
            mock.patch("panemog.cli.set_pane_color") as color,
            contextlib.redirect_stdout(out),
        ):
            cli.main(["refresh", "-s", "s"])
        self.assertIn("Refreshed 2 panes", out.getvalue())
        color.assert_not_called()

    def test_dashboard_context_cockpit_and_cartridge(self) -> None:
        from panemog.cartridge import collect_cartridge_stats
        from panemog.context_meter import collect_context_rows
        from panemog.dashboard import collect_dashboard_rows
        from panemog.web_cockpit import build_cockpit_snapshot

        cases = [
            ("dashboard", lambda: collect_dashboard_rows("s", DEFAULT_CONFIG)),
            ("context_meter", lambda: collect_context_rows("s", DEFAULT_CONFIG)),
            ("web_cockpit", lambda: build_cockpit_snapshot("s", DEFAULT_CONFIG)["panes"]),
            ("cartridge", lambda: collect_cartridge_stats("s", DEFAULT_CONFIG)["panes"]),
        ]
        for mod, rows in cases:
            a, b = self._patches(mod)
            with self.subTest(mod), a, b:
                self.assertEqual([str(r["pane_id"]) for r in rows()], ["0", "6"])


if __name__ == "__main__":
    unittest.main()
