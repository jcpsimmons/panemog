import argparse
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.zellij_setup import (
    BLOCK_END,
    BLOCK_START,
    cmd_setup_zellij,
    default_zellij_config_path,
    install_zellij_config,
    render_zellij_block,
    uninstall_zellij_config,
)


class ZellijSetupPathAndRenderTests(unittest.TestCase):
    def test_default_zellij_config_path_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            env = {
                "HOME": str(fake_home),
                "PANEMOG_STATE_DIR": str(Path(tmp) / "state"),
                "ZELLIJ_CONFIG_FILE": str(Path(tmp) / "custom.kdl"),
                "ZELLIJ_CONFIG_DIR": str(Path(tmp) / "zdir"),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                self.assertEqual(
                    default_zellij_config_path("~/override/cfg.kdl"),
                    Path("~/override/cfg.kdl").expanduser(),
                )
                self.assertEqual(
                    default_zellij_config_path(),
                    Path(tmp) / "custom.kdl",
                )

            env_dir_only = {
                "HOME": str(fake_home),
                "ZELLIJ_CONFIG_FILE": "",
                "ZELLIJ_CONFIG_DIR": str(Path(tmp) / "zdir"),
            }
            with mock.patch.dict(os.environ, env_dir_only, clear=False):
                self.assertEqual(
                    default_zellij_config_path(),
                    Path(tmp) / "zdir" / "config.kdl",
                )

            env_default = {
                "HOME": str(fake_home),
                "ZELLIJ_CONFIG_FILE": "",
                "ZELLIJ_CONFIG_DIR": "",
            }
            with mock.patch.dict(os.environ, env_default, clear=False):
                self.assertEqual(
                    default_zellij_config_path(),
                    fake_home / ".config" / "zellij" / "config.kdl",
                )

    def test_render_zellij_block_variants(self) -> None:
        full = render_zellij_block("/usr/local/bin/mog")
        self.assertTrue(full.startswith(BLOCK_START + "\n"))
        self.assertTrue(full.endswith(BLOCK_END + "\n"))
        self.assertIn("mouse_hover_effects false", full)
        self.assertIn("support_kitty_graphics_protocol true", full)
        self.assertIn("panemog_eye {", full)
        self.assertIn("frame_selected {", full)
        self.assertIn("frame_highlight {", full)
        self.assertIn("255 62 181", full)
        self.assertNotIn("green 0 255 102", full)
        self.assertIn('theme_dark "default"', full)
        self.assertIn('theme_light "panemog_eye"', full)
        self.assertIn('explicit_theme_hue "dark"', full)
        self.assertIn('shared_except "locked" {', full)
        for key, subcmd in (
            ("Alt Shift n", "next"),
            ("Alt Shift f", "focus"),
            ("Alt Shift i", "inbox"),
            ("Alt Shift t", "top"),
            ("Alt Shift b", "balance"),
            ("Alt Shift a", "add"),
            ("Alt Shift x", "close"),
        ):
            self.assertIn(
                f'bind "{key}" {{ Run "/usr/local/bin/mog" "{subcmd}" '
                "{ floating true; close_on_exit true; }; }",
                full,
            )
        self.assertIn('bind "Alt Shift g" { Run "/usr/local/bin/mog" "pet" "game" "toggle"', full)
        self.assertIn('bind "Alt Shift e" { Run "/usr/local/bin/mog" "eye" "off"', full)
        self.assertIn(
            'bind "Alt Shift c" { Run "/usr/local/bin/mog" "eye" "calibrate" "--if-active"',
            full,
        )

        no_keys = render_zellij_block("/usr/local/bin/mog", disable_hover=True, keys=False)
        self.assertIn("mouse_hover_effects false", no_keys)
        self.assertIn("support_kitty_graphics_protocol true", no_keys)
        self.assertNotIn("keybinds", no_keys)

        keep_hover = render_zellij_block("/usr/local/bin/mog", disable_hover=False, keys=True)
        self.assertNotIn("mouse_hover_effects", keep_hover)
        self.assertIn('bind "Alt Shift n"', keep_hover)

        no_switch = render_zellij_block("/usr/local/bin/mog", eye_theme=True, eye_theme_switch=False)
        self.assertIn("panemog_eye {", no_switch)
        self.assertNotIn('theme_light "panemog_eye"', no_switch)

        neither = render_zellij_block(
            "/usr/local/bin/mog",
            disable_hover=False,
            keys=False,
            eye_theme=False,
        )
        self.assertEqual(neither, "")

    def test_render_escapes_panemog_bin(self) -> None:
        block = render_zellij_block(r'/tmp/"my"\bin/mog', disable_hover=False, keys=True)
        self.assertIn(r'Run "/tmp/\"my\"\\bin/mog" "next"', block)


class ZellijSetupInstallUninstallTests(unittest.TestCase):
    def test_fresh_file_creation_and_idempotent_reinstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "nested" / "zellij" / "config.kdl"
            target, block = install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            self.assertEqual(target, cfg)
            self.assertTrue(cfg.is_file())
            self.assertFalse(cfg.with_name("config.kdl.bak-panemog").exists())
            first_content = cfg.read_text(encoding="utf-8")
            self.assertEqual(first_content, block)

            # Re-install with identical settings is byte-for-byte idempotent.
            _, block2 = install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            self.assertEqual(block2, block)
            self.assertEqual(cfg.read_text(encoding="utf-8"), first_content)
            self.assertEqual(first_content.count(BLOCK_START), 1)
            self.assertEqual(first_content.count(BLOCK_END), 1)

            # Re-install with a new binary path replaces the existing block cleanly.
            install_zellij_config("/opt/bin/mog", config_file=cfg)
            updated = cfg.read_text(encoding="utf-8")
            self.assertEqual(updated.count(BLOCK_START), 1)
            self.assertEqual(updated.count(BLOCK_END), 1)
            self.assertNotIn("/usr/local/bin/mog", updated)
            self.assertIn("/opt/bin/mog", updated)

    def test_backup_creation_and_preserves_existing_kdl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.kdl"
            original = (
                '// User settings\n'
                'theme "catppuccin-mocha"\n'
                'keybinds {\n'
                '    normal {\n'
                '        bind "Ctrl a" { SwitchToMode "Tmux"; }\n'
                '    }\n'
                '}\n'
            )
            cfg.write_text(original, encoding="utf-8")

            install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            bak = cfg.with_name("config.kdl.bak-panemog")
            self.assertTrue(bak.is_file())
            self.assertEqual(bak.read_text(encoding="utf-8"), original)

            installed = cfg.read_text(encoding="utf-8")
            self.assertTrue(installed.startswith(original))
            self.assertEqual(installed.count(BLOCK_START), 1)
            self.assertIn("mouse_hover_effects false", installed)

            # Second idempotent install keeps the original pre-panemog backup intact.
            install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            self.assertEqual(bak.read_text(encoding="utf-8"), original)
            self.assertEqual(cfg.read_text(encoding="utf-8"), installed)

    def test_avoids_duplicate_mouse_hover_effects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.kdl"
            user_kdl = 'theme "nord"\nmouse_hover_effects false // already off\n'
            cfg.write_text(user_kdl, encoding="utf-8")

            _, block = install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            self.assertNotIn("mouse_hover_effects", block)
            self.assertIn('bind "Alt Shift n"', block)

            content = cfg.read_text(encoding="utf-8")
            self.assertEqual(content.count("mouse_hover_effects"), 1)
            self.assertTrue(content.startswith(user_kdl))

            # With keys=False too, no empty block should be appended.
            _, empty_block = install_zellij_config(
                "/usr/local/bin/mog", config_file=cfg, keys=False
            )
            self.assertEqual(empty_block, "")
            content_no_keys = cfg.read_text(encoding="utf-8")
            self.assertNotIn(BLOCK_START, content_no_keys)
            self.assertEqual(content_no_keys, user_kdl)

    def test_avoids_duplicate_kitty_graphics_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.kdl"
            cfg.write_text("support_kitty_graphics_protocol true\n", encoding="utf-8")
            _, block = install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            content = cfg.read_text(encoding="utf-8")
            self.assertNotIn("support_kitty_graphics_protocol", block)
            self.assertEqual(content.count("support_kitty_graphics_protocol"), 1)

    def test_commented_or_string_mouse_hover_does_not_suppress_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.kdl"
            cfg.write_text(
                '// mouse_hover_effects false\n'
                '/* outer /* nested */ mouse_hover_effects false */\n'
                '/- mouse_hover_effects false\n'
                'note "mouse_hover_effects false"\n',
                encoding="utf-8",
            )
            _, block = install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            self.assertIn("mouse_hover_effects false", block)

            # Re-running still keeps mouse_hover_effects false inside the block
            # (old block is stripped before checking existing lines).
            _, block2 = install_zellij_config("/usr/local/bin/mog", config_file=cfg)
            self.assertIn("mouse_hover_effects false", block2)
            self.assertEqual(cfg.read_text(encoding="utf-8").count(BLOCK_START), 1)

    def test_uninstall_preserves_surrounding_kdl_and_noop_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.kdl"
            res_path, removed = uninstall_zellij_config(config_file=missing)
            self.assertIsNone(res_path)
            self.assertFalse(removed)

            cfg = Path(tmp) / "config.kdl"
            before_text = 'theme "dracula"\n'
            after_text = '\ncopy_on_select true\n'
            cfg.write_text(
                before_text
                + "\n"
                + render_zellij_block("/usr/local/bin/mog")
                + after_text,
                encoding="utf-8",
            )

            res_path, removed = uninstall_zellij_config(config_file=cfg)
            self.assertEqual(res_path, cfg)
            self.assertTrue(removed)
            self.assertEqual(cfg.read_text(encoding="utf-8"), before_text + after_text)

            # Uninstalling again is a no-op and preserves exact bytes (no trailing newline added).
            exact = 'theme "dracula"'
            cfg.write_text(exact, encoding="utf-8")
            res_path2, removed2 = uninstall_zellij_config(config_file=cfg)
            self.assertEqual(res_path2, cfg)
            self.assertFalse(removed2)
            self.assertEqual(cfg.read_text(encoding="utf-8"), exact)

    def test_unclosed_block_marker_does_not_truncate_user_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.kdl"
            content = f"{BLOCK_START}\ntheme \"keep-me\"\n"
            cfg.write_text(content, encoding="utf-8")

            _, removed = uninstall_zellij_config(config_file=cfg)
            self.assertFalse(removed)
            self.assertEqual(cfg.read_text(encoding="utf-8"), content)


class ZellijSetupCliTests(unittest.TestCase):
    def test_cli_dry_run_makes_no_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "nonexistent" / "config.kdl"
            env = {"PANEMOG_STATE_DIR": str(Path(tmp) / "state")}
            buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.cli._resolve_panemog_bin", return_value="/usr/local/bin/mog"),
                redirect_stdout(buf),
            ):
                rc = main(["setup-zellij", "--config-file", str(cfg), "--dry-run"])

            self.assertEqual(rc, 0)
            self.assertFalse(cfg.exists())
            self.assertFalse(cfg.parent.exists())
            out = buf.getvalue()
            self.assertIn(BLOCK_START, out)
            self.assertIn("mouse_hover_effects false", out)
            self.assertIn('bind "Alt Shift t"', out)
            self.assertIn(BLOCK_END, out)

    def test_cli_no_keys_keep_hover_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.kdl"
            cfg.write_text('theme "gruvbox"\n', encoding="utf-8")
            env = {"PANEMOG_STATE_DIR": str(Path(tmp) / "state")}

            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.cli._resolve_panemog_bin", return_value="/usr/local/bin/mog"),
            ):
                buf1 = io.StringIO()
                with redirect_stdout(buf1):
                    rc1 = main(["setup-zellij", "--config-file", str(cfg), "--no-keys"])
                self.assertEqual(rc1, 0)
                text1 = cfg.read_text(encoding="utf-8")
                self.assertIn("mouse_hover_effects false", text1)
                self.assertNotIn("keybinds", text1)

                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = main(["setup-zellij", "--config-file", str(cfg), "--keep-hover"])
                self.assertEqual(rc2, 0)
                text2 = cfg.read_text(encoding="utf-8")
                self.assertNotIn("mouse_hover_effects", text2)
                self.assertIn('bind "Alt Shift b"', text2)

                # Dry-run uninstall leaves block in place.
                buf3 = io.StringIO()
                with redirect_stdout(buf3):
                    rc3 = main(["setup-zellij", "--config-file", str(cfg), "--uninstall", "--dry-run"])
                self.assertEqual(rc3, 0)
                self.assertIn("Would remove", buf3.getvalue())
                self.assertIn(BLOCK_START, cfg.read_text(encoding="utf-8"))

                # Real uninstall removes block and preserves user theme.
                buf4 = io.StringIO()
                with redirect_stdout(buf4):
                    rc4 = main(["setup-zellij", "--config-file", str(cfg), "--uninstall"])
                self.assertEqual(rc4, 0)
                self.assertIn("Removed", buf4.getvalue())
                self.assertEqual(cfg.read_text(encoding="utf-8"), 'theme "gruvbox"\n')

    def test_cmd_setup_zellij_top_level_dry_run_and_missing_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.kdl"
            env = {"PANEMOG_STATE_DIR": str(Path(tmp) / "state")}
            buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.cli._resolve_panemog_bin", return_value="/usr/local/bin/mog"),
                redirect_stdout(buf),
            ):
                rc_dry = main(["--dry-run", "setup-zellij", "--config-file", str(missing)])
                rc_un = main(["setup-zellij", "--config-file", str(missing), "--uninstall"])

            self.assertEqual(rc_dry, 0)
            self.assertEqual(rc_un, 0)
            self.assertFalse(missing.exists())
            self.assertIn(BLOCK_START, buf.getvalue())
            self.assertIn("No Zellij config found", buf.getvalue())

            # Direct call with minimal Namespace works too.
            args = argparse.Namespace(
                config_file=str(missing),
                no_keys=True,
                keep_hover=True,
                dry_run=True,
                uninstall=False,
            )
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc_direct = cmd_setup_zellij(args, panemog_bin="/usr/local/bin/mog")
            self.assertEqual(rc_direct, 0)
            self.assertIn("Nothing to add", buf2.getvalue())

            # Partial Namespace omitting optional flags uses safe defaults.
            partial = argparse.Namespace(config_file=str(missing), dry_run=True)
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc_partial = cmd_setup_zellij(partial, panemog_bin="/usr/local/bin/mog")
            self.assertEqual(rc_partial, 0)
            self.assertIn(BLOCK_START, buf3.getvalue())
            self.assertIn('bind "Alt Shift k"', buf3.getvalue())
            self.assertIn('bind "Alt Shift v"', buf3.getvalue())
            self.assertIn('bind "Ctrl Shift k"', buf3.getvalue())
            self.assertIn('"diverge" "crown"', buf3.getvalue())
            self.assertIn('"diverge" "stop"', buf3.getvalue())


if __name__ == "__main__":
    unittest.main()
