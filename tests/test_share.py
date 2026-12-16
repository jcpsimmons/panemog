import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from panemog.cli import main


class ShareTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", ZELLIJ_SESSION_NAME=""))

    def run_share(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = main(["share", *args])
        return result, out.getvalue().strip(), err.getvalue()

    def test_only_grid_data(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.toml"
            path.write_text("""
[grid]
rows = [["claude","claude","codex"],["claude","agy"]]
session = "private"
[agents.claude]
command = ["/private/claude", "--key", "secret"]
""")
            self.assertEqual(self.run_share("--config", str(path)), (
                0, "https://panemog.pdl.wtf/play#agents=claude:2,codex:1,claude:1,agy:1&cols=3", ""
            ))

    def test_share_auto_rows(self):
        with tempfile.TemporaryDirectory() as d, patch(
            "panemog.onboard.recommended_rows_for_config",
            return_value=([["agy", "codex"], ["grok", "cursor-agent", "opencode"]], ["agy"]),
        ):
            code, url, warning = self.run_share("--config", str(Path(d) / "missing.toml"))
            self.assertEqual(code, 0)
            self.assertTrue(url.endswith("#agents=agy:1,codex:1,grok:1,cursor:1,opencode:1&cols=3"))
            self.assertIn("Reflowing", warning)

    def test_live_grid(self):
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", ZELLIJ_SESSION_NAME="private"), patch(
            "panemog.presets.snapshot_active_tab",
            return_value={"rows": [["codex", "agy"]], "slot_cwds": ["/secret", "/private"]},
        ) as snapshot:
            args = ["--config", str(Path(d) / "missing.toml")]
            self.assertEqual(self.run_share(*args), (
                0, "https://panemog.pdl.wtf/play#agents=codex:1,agy:1&cols=2", ""
            ))
            self.assertTrue(self.run_share(*args, "--agents", "claude")[1].endswith("claude:1&cols=1"))
            snapshot.assert_called_once()

    def test_skip_non_agent_panes(self):
        from panemog.presets import snapshot_active_tab
        panes = [
            {"id": 1, "terminal_command": "/bin/zsh"},
            {"id": 2, "terminal_command": "mog _pane --agent codex", "pane_y": 2},
        ]
        grid = snapshot_active_tab("test", {}, panes=panes, states=[], agents_only=True)
        self.assertEqual(grid["rows"], [["codex"]])

    def test_override(self):
        self.assertEqual(self.run_share("--agents", "codex:6,agent:6", "--cols", "6"), (
            0, "https://panemog.pdl.wtf/play#agents=codex:6,cursor:6&cols=6", ""
        ))

    def test_invalid_grid_has_no_link(self):
        for spec, cols in [("secret", 1), ("codex&secret", 2), ("codex", 7),
                           ("agy:0", 1), ("agy:999999999", 1), ("claude:12,agy", 3),
                           ("codex", 0), ("", 1)]:
            with self.subTest(spec=spec, cols=cols):
                code, url, error = self.run_share("--agents", spec, "--cols", str(cols))
                self.assertEqual((code, url), (2, ""))
                self.assertNotIn("secret", error)
