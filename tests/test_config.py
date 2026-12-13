import tempfile
import unittest
from pathlib import Path

from panemog.config import format_pane_title, load_config, parse_agents_spec


class ConfigTests(unittest.TestCase):
    def test_defaults_have_six_panes(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        self.assertEqual(
            cfg["grid"]["rows"],
            [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
        )
        self.assertEqual(cfg["summarizer"]["max_words"], 3)

    def test_toml_deep_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.toml"
            p.write_text(
                '[grid]\nsession = "work"\nbadge_style = "ascii"\n'
                '[agents.agy]\nargs = ["--dangerously-skip-permissions"]\n',
                encoding="utf-8",
            )
            cfg = load_config(p)
            self.assertEqual(cfg["grid"]["session"], "work")
            self.assertEqual(cfg["grid"]["badge_style"], "ascii")
            self.assertEqual(cfg["agents"]["agy"]["command"], ["agy"])
            self.assertEqual(
                cfg["agents"]["agy"]["args"], ["--dangerously-skip-permissions"]
            )
            self.assertEqual(cfg["agents"]["claude"]["label"], "claude")

    def test_parse_agents_spec(self) -> None:
        self.assertEqual(
            parse_agents_spec("agy:3,claude:3"),
            [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
        )
        self.assertEqual(
            parse_agents_spec("agy:2,claude:2"),
            [["agy", "agy"], ["claude", "claude"]],
        )
        self.assertEqual(
            parse_agents_spec("codex:2,claude:1", cols=3),
            [["codex", "codex", "claude"]],
        )

    def test_format_pane_title_styles(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        self.assertEqual(
            format_pane_title(cfg, "agy", "working", "stripe webhook"),
            "🔵 ● stripe webhook",
        )
        cfg["grid"]["badge_style"] = "ascii"
        self.assertEqual(
            format_pane_title(cfg, "claude", "waiting", "approve bash"),
            "[CC] ! approve bash",
        )
        cfg["grid"]["badge_style"] = "none"
        self.assertEqual(
            format_pane_title(cfg, "claude", "idle", "done task"),
            "✓ done task",
        )

    def test_format_pane_title_fresh_status(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        self.assertEqual(cfg["status"]["fresh_glyph"], "○")
        self.assertEqual(cfg["status"]["fresh_title"], "new session")
        self.assertEqual(
            format_pane_title(cfg, "agy", "fresh", "new session"),
            "○ new session",
        )
        self.assertEqual(
            format_pane_title(cfg, "claude", "fresh", "new session"),
            "○ new session",
        )
        cfg["grid"]["badge_style"] = "ascii"
        self.assertEqual(
            format_pane_title(cfg, "agy", "fresh", "new session"),
            "[AGY] ○ new session",
        )
        cfg["grid"]["badge_style"] = "none"
        cfg["status"]["fresh_glyph"] = "◯"
        self.assertEqual(
            format_pane_title(cfg, "claude", "fresh", "ready"),
            "◯ ready",
        )

    def test_mouse_drag_resize_default_and_override(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        self.assertIs(cfg["mouse"]["drag_resize"], False)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.toml"
            p.write_text("[mouse]\ndrag_resize = true\n", encoding="utf-8")
            override = load_config(p)
            self.assertIs(override["mouse"]["drag_resize"], True)


if __name__ == "__main__":
    unittest.main()
