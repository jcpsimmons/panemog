import unittest
from pathlib import Path

from panemog.config import load_config
from panemog.layout import generate_balance_layout_kdl, generate_layout_kdl


class LayoutTests(unittest.TestCase):
    def test_default_3x2_kdl(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        kdl = generate_layout_kdl(cfg, panemog_bin="/usr/local/bin/panemog", cwd="/tmp/proj")
        self.assertIn('split_direction="horizontal"', kdl)
        self.assertEqual(kdl.count('split_direction="vertical"'), 2)
        self.assertEqual(kdl.count('command="/usr/local/bin/panemog"'), 6)
        self.assertIn('plugin location="compact-bar"', kdl)
        self.assertIn('"--frame-style" "full"', kdl)
        self.assertEqual(kdl.count('"--frame-style"'), 1)
        self.assertIn('"--agent" "agy" "--slot" "1"', kdl)
        self.assertIn('"--agent" "claude" "--slot" "6"', kdl)

    def test_single_row_kdl(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        cfg["grid"]["rows"] = [["agy", "claude"]]
        cfg["grid"]["compact_bar"] = False
        kdl = generate_layout_kdl(cfg, panemog_bin="/usr/local/bin/panemog", cwd="/tmp/proj")
        self.assertNotIn('split_direction="horizontal"', kdl)
        self.assertEqual(kdl.count('split_direction="vertical"'), 1)
        self.assertNotIn("compact-bar", kdl)

    def test_escapes_quotes(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        cfg["grid"]["rows"] = [["agy"]]
        kdl = generate_layout_kdl(cfg, panemog_bin='/tmp/"bin"/panemog', cwd='/tmp/a"b')
        self.assertIn('command="/tmp/\\"bin\\"/panemog"', kdl)

    def test_mousebinds_disables_border_drag_by_default(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        kdl = generate_layout_kdl(cfg, panemog_bin="/usr/local/bin/panemog", cwd="/tmp/proj")
        self.assertIn("mousebinds {", kdl)
        self.assertIn('bind "Left" on="frame" { FocusPane; }', kdl)
        self.assertIn('bind "Ctrl Left" on="frame" { Ignore; }', kdl)

        cfg["mouse"]["drag_resize"] = True
        kdl_enabled = generate_layout_kdl(cfg, panemog_bin="/usr/local/bin/panemog", cwd="/tmp/proj")
        self.assertNotIn("mousebinds", kdl_enabled)

        bal_kdl = generate_balance_layout_kdl([2, 2])
        self.assertNotIn("mousebinds", bal_kdl)


if __name__ == "__main__":
    unittest.main()
