import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from panemog import cli
from panemog.config import load_config


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / "config.toml"
        self.codex = self.home / ".codex" / "hooks.json"
        self.enterContext(patch.dict(os.environ, {
            "HOME": tmp.name,
            "CODEX_HOME": str(self.home / ".codex"),
            "CLAUDE_CONFIG_DIR": str(self.home / ".claude"),
            "GEMINI_CONFIG_DIR": str(self.home / ".gemini"),
            "PANEMOG_CONFIG": str(self.config),
            "OPENAI_API_KEY": "unused",
        }))
        self.enterContext(patch("shutil.which", side_effect={"codex": "/bin/codex"}.get))
        self.enterContext(patch.object(cli, "_resolve_panemog_bin", return_value="/bin/mog"))
        self.enterContext(patch.object(cli, "check_zellij"))
        self.launch = self.enterContext(patch.object(cli, "_cmd_launch", return_value=0))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def test_setup_and_repeat_keep_other_hooks(self):
        self.codex.parent.mkdir()
        self.codex.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "other"}]}]}}))
        self.assertEqual(load_config()["summarizer"]["providers"], ["heuristic"])
        self.assertEqual(cli.main(["setup"]), 0)
        self.launch.assert_called_once()
        self.assertEqual(load_config()["grid"]["rows"], [["codex", "codex"]] * 2)
        self.assertEqual(load_config()["summarizer"]["providers"], ["heuristic"])
        self.assertFalse((self.home / ".claude").exists())
        hooks = self.codex.read_text()
        self.assertIn("other", hooks)
        self.assertIn("hook codex", hooks)
        self.assertEqual(cli.main(["setup"]), 0)
        self.assertEqual(self.codex.read_text(), hooks)

    def test_keep_existing_provider_and_rows_when_trying_shared_grid(self):
        original = '[grid]\nrows = [["codex"]]\n[summarizer]\nproviders = ["openai"]\n'
        self.config.write_text(original)
        self.assertEqual(cli.main(["setup", "--agents", "codex:3", "--cols", "2"]), 0)
        self.assertEqual(self.config.read_text(), original)
        args = self.launch.call_args.args[0]
        self.assertTrue(args.new)
        self.assertEqual(args.agents, "codex:3")
        self.assertEqual(args.cols, 2)
        self.assertIn("Title providers: openai", self.stdout.getvalue())

    def test_explicit_grid_saved_on_first_setup(self):
        self.assertEqual(cli.main(["setup", "--agents", "codex:2,codex", "--cols", "2"]), 0)
        self.assertEqual(load_config()["grid"]["rows"], [["codex", "codex"], ["codex"]])

    def test_preview_and_invalid_inputs_never_write(self):
        self.assertEqual(cli.main(["setup", "--dry-run"]), 0)
        self.assertIn("Grid: codex codex / codex codex", self.stdout.getvalue())
        self.assertEqual(cli.main(["setup", "--agents", "claude"]), 1)
        self.assertEqual(cli.main(["setup", "--agents", "codex:0"]), 1)
        with patch("shutil.which", return_value=None):
            self.assertEqual(cli.main(["setup"]), 1)
        self.assertEqual(list(self.home.iterdir()), [])
        self.launch.assert_not_called()
