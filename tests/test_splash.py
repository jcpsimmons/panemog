import io
import os
import re
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from panemog.cli import main
from panemog.config import DEFAULT_CONFIG, DEFAULT_CONFIG_TOML, load_config
from panemog.splash import (
    PONYSAY_MESSAGE,
    PONYSAY_REPO_URL,
    _capture_ponysay,
    check_ponysay_bundle,
    play_splash,
    should_play_splash,
    splash_seen_path,
)


class SplashTests(unittest.TestCase):
    def test_default_config_and_toml_include_splash_keys(self) -> None:
        parsed = tomllib.loads(DEFAULT_CONFIG_TOML)
        self.assertEqual(parsed["grid"]["splash"], "new_session")
        self.assertEqual(parsed["grid"]["splash_duration"], 1.6)
        self.assertEqual(DEFAULT_CONFIG["grid"]["splash"], "new_session")
        self.assertEqual(DEFAULT_CONFIG["grid"]["splash_duration"], 1.6)

    def test_should_play_splash_modes_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {"PANEMOG_STATE_DIR": tmp, "PANEMOG_NO_SPLASH": ""},
                clear=False,
            ):
                cfg = load_config(Path(tmp) / "missing.toml")
                self.assertTrue(should_play_splash(cfg, is_new_session=True, is_tty=True))
                self.assertFalse(should_play_splash(cfg, is_new_session=False, is_tty=True))
                self.assertFalse(
                    should_play_splash(cfg, is_new_session=True, no_splash=True, is_tty=True)
                )
                self.assertFalse(should_play_splash(cfg, is_new_session=True, is_tty=False))

                with mock.patch.dict(os.environ, {"PANEMOG_NO_SPLASH": "1"}, clear=False):
                    self.assertFalse(should_play_splash(cfg, is_new_session=True, is_tty=True))

                for off_val in ("off", False, "none"):
                    cfg["grid"]["splash"] = off_val
                    self.assertFalse(should_play_splash(cfg, is_new_session=True, is_tty=True))

                cfg["grid"]["splash"] = "always"
                self.assertTrue(should_play_splash(cfg, is_new_session=False, is_tty=True))

                cfg["grid"]["splash"] = "first_run"
                self.assertTrue(should_play_splash(cfg, is_new_session=False, is_tty=True))
                splash_seen_path().write_text("1\n", encoding="utf-8")
                self.assertFalse(should_play_splash(cfg, is_new_session=True, is_tty=True))

    def test_check_ponysay_bundle_reports_bundled_assets(self) -> None:
        source, detail = check_ponysay_bundle()
        self.assertEqual(source, "bundled")
        self.assertIn("ponies", detail)
        self.assertTrue(PONYSAY_REPO_URL.endswith("jcpsimmons/ponysay-rust"))

        with mock.patch("panemog.splash.ponysay.list_ponies", return_value=()):
            with self.assertRaises(RuntimeError) as ctx:
                check_ponysay_bundle()
            self.assertIn("bundled ponysay", str(ctx.exception))

    def test_capture_ponysay_trims_and_clips_bundled_render(self) -> None:
        lines = _capture_ponysay(PONYSAY_MESSAGE, use_color=False, pony="twilight")
        self.assertTrue(any(PONYSAY_MESSAGE in ln for ln in lines))
        self.assertTrue(all("\x1b[" not in ln for ln in lines))
        self.assertTrue(all(ln == ln.rstrip(" ") for ln in lines))
        self.assertTrue(lines[0].strip() and lines[-1].strip())
        # Minimum indent is removed so the block can be centered.
        self.assertEqual(min(len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip()), 0)

        clipped = _capture_ponysay(
            PONYSAY_MESSAGE, use_color=True, pony="twilight", max_cols=20, max_rows=8
        )
        self.assertEqual(len(clipped), 8)
        strip = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
        self.assertTrue(all(len(strip.sub("", ln)) <= 20 for ln in clipped))
        self.assertTrue(all(ln.endswith("\x1b[0m") for ln in clipped if "\x1b[" in ln))

    def test_ponysay_splash_static_animated_early_key_and_render_error(self) -> None:
        # Static --no-color renders the bundled pony without ANSI escapes.
        out = io.StringIO()
        ok = play_splash(
            {"grid": {"splash": "always"}},
            static=True,
            use_color=False,
            stream=out,
            size=(80, 24),
            pony="twilight",
        )
        self.assertTrue(ok)
        rendered = out.getvalue()
        self.assertIn(PONYSAY_MESSAGE, rendered)
        self.assertNotIn("\x1b[", rendered)

        # Animated color splash with early keypress + first_run sentinel
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                cfg = load_config(Path(tmp) / "missing.toml")
                cfg["grid"]["splash"] = "first_run"
                out_full = io.StringIO()
                ok_full = play_splash(
                    cfg,
                    duration=0.25,
                    use_color=True,
                    sleep_fn=lambda _s: None,
                    key_ready_fn=lambda: False,
                    stream=out_full,
                    size=(80, 24),
                )
                self.assertTrue(ok_full)
                full_txt = out_full.getvalue()
                self.assertIn("\x1b[?1049h", full_txt)
                self.assertIn("\x1b[?1049l", full_txt)
                self.assertIn("\x1b[?25h", full_txt)
                self.assertIn("\x1b[38;", full_txt)
                self.assertIn(PONYSAY_MESSAGE, re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", full_txt))
                self.assertTrue(splash_seen_path().exists())

                # Early keypress exits animation loop early
                out_anim = io.StringIO()
                sleeps: list[float] = []
                checks = iter([False, False, True])
                ok_anim = play_splash(
                    cfg,
                    duration=1.0,
                    use_color=True,
                    sleep_fn=sleeps.append,
                    key_ready_fn=lambda: next(checks, True),
                    stream=out_anim,
                    size=(80, 24),
                )
                self.assertTrue(ok_anim)
                self.assertEqual(len(sleeps), 2)

        # A broken render surfaces as RuntimeError (cmd_splash turns it into exit 1).
        with mock.patch("panemog.splash.ponysay.render", side_effect=ValueError("bad pony")):
            with self.assertRaises(RuntimeError):
                play_splash({"grid": {"splash": "always"}}, static=True, use_color=False, stream=io.StringIO())

    def test_cli_splash_static_missing_error_and_launch_integration(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch("shutil.get_terminal_size", return_value=SimpleNamespace(columns=110, lines=26)),
            redirect_stdout(buf),
        ):
            rc = main(["splash", "--static", "--no-color", "--config", "/nonexistent.toml"])
        self.assertEqual(rc, 0)
        self.assertIn(PONYSAY_MESSAGE, buf.getvalue())
        self.assertNotIn("\x1b[", buf.getvalue())

        # A render failure returns a non-zero exit code with a clear message
        err_buf = io.StringIO()
        with (
            mock.patch("panemog.splash.ponysay.render", side_effect=ValueError("pony asset missing")),
            redirect_stderr(err_buf),
        ):
            rc_err = main(["splash", "--static", "--no-color", "--config", "/nonexistent.toml"])
        self.assertEqual(rc_err, 1)
        self.assertIn("pony asset missing", err_buf.getvalue())

        # _cmd_launch: new session triggers splash unless --no-splash is set; reattach skips.
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False),
                mock.patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                mock.patch("panemog.cli.list_sessions", return_value=[]),
                mock.patch("panemog.cli.should_play_splash", return_value=True) as mock_should,
                mock.patch("panemog.cli.play_splash") as mock_play,
                mock.patch("panemog.cli.ensure_mouse_daemon"),
                mock.patch(
                    "panemog.onboard.recommended_rows_for_config",
                    return_value=([["claude"]], ["claude"]),
                ),
                mock.patch("os.execvp"),
            ):
                main(["--config", "/nonexistent.toml"])
                mock_should.assert_called_once()
                self.assertTrue(mock_should.call_args.kwargs["is_new_session"])
                self.assertFalse(mock_should.call_args.kwargs["no_splash"])
                mock_play.assert_called_once()

            with (
                mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False),
                mock.patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                mock.patch("panemog.cli.list_sessions", return_value=[("panemog", False)]),
                mock.patch("panemog.cli.should_play_splash", return_value=False) as mock_should_re,
                mock.patch("panemog.cli.play_splash") as mock_play_re,
                mock.patch("panemog.cli.ensure_mouse_daemon"),
                mock.patch(
                    "panemog.onboard.recommended_rows_for_config",
                    return_value=([["claude"]], ["claude"]),
                ),
                mock.patch("os.execvp"),
            ):
                main(["--no-splash", "--config", "/nonexistent.toml"])
                self.assertFalse(mock_should_re.call_args.kwargs["is_new_session"])
                self.assertTrue(mock_should_re.call_args.kwargs["no_splash"])
                mock_play_re.assert_not_called()


if __name__ == "__main__":
    unittest.main()
