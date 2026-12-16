import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.codex_hooks import install_codex_hooks
from panemog.config import DEFAULT_CONFIG_TOML, load_config
from panemog.doctor import run_doctor
from panemog.hooks import install_agy_hooks, install_claude_hooks
from panemog.state import (
    list_pane_states,
    load_pane_state,
    pane_state_path,
    prune_stale_pane_states,
    save_pane_state,
)


class PruneStalePaneStatesTests(unittest.TestCase):
    def test_normalizes_terminal_prefix_and_prunes_closed_panes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                # Saved as terminal_0 while live list has "0" -> keep
                save_pane_state(
                    "grid",
                    "terminal_0",
                    {"pane_id": "terminal_0", "agent": "claude", "status": "idle"},
                )
                # Saved as "1" while live list has "terminal_1" -> keep
                save_pane_state(
                    "grid",
                    "1",
                    {"pane_id": "1", "agent": "agy", "status": "working"},
                )
                # Closed panes (both prefixed and unprefixed) -> prune
                save_pane_state(
                    "grid",
                    "2",
                    {"pane_id": "2", "agent": "agy", "status": "idle"},
                )
                save_pane_state(
                    "grid",
                    "terminal_3",
                    {"pane_id": "terminal_3", "agent": "claude", "status": "waiting"},
                )
                # Corrupt / missing pane_id files fall back to filename stem
                corrupt_live = pane_state_path("grid", "4")
                corrupt_live.write_text("{not-json", encoding="utf-8")
                corrupt_dead = pane_state_path("grid", "terminal_5")
                corrupt_dead.write_text("{not-json", encoding="utf-8")

                # Another session should never be touched
                save_pane_state(
                    "other",
                    "99",
                    {"pane_id": "99", "agent": "claude", "status": "idle"},
                )

                pruned = prune_stale_pane_states("grid", ["0", "terminal_1", "4"])

                self.assertEqual(sorted(pruned), ["2", "terminal_3", "terminal_5"])
                self.assertTrue(load_pane_state("grid", "terminal_0"))
                self.assertTrue(load_pane_state("grid", "1"))
                self.assertFalse(pane_state_path("grid", "2").exists())
                self.assertFalse(pane_state_path("grid", "terminal_3").exists())
                self.assertTrue(corrupt_live.exists())
                self.assertFalse(corrupt_dead.exists())
                self.assertTrue(load_pane_state("other", "99"))

    def test_skips_when_live_pane_ids_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state("grid", "0", {"pane_id": "0", "agent": "claude"})
                save_pane_state("grid", "1", {"pane_id": "1", "agent": "agy"})

                self.assertEqual(prune_stale_pane_states("grid", []), [])
                self.assertEqual(prune_stale_pane_states("grid", set()), [])
                self.assertEqual(prune_stale_pane_states("grid", ["", "terminal_"]), [])
                self.assertEqual(len(list_pane_states("grid")), 2)

    def test_cli_refresh_and_status_prune_orphans_only_when_live_panes_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False):
                save_pane_state(
                    "panemog",
                    "0",
                    {"pane_id": "0", "agent": "claude", "status": "idle", "title": "live"},
                )
                save_pane_state(
                    "panemog",
                    "9",
                    {"pane_id": "9", "agent": "agy", "status": "working", "title": "dead"},
                )

                live_panes = [
                    {"id": 0, "is_plugin": False, "is_suppressed": False, "title": "live"},
                    {"id": 9, "is_plugin": True, "is_suppressed": False},
                ]
                buf = io.StringIO()
                with (
                    mock.patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.cli.list_panes", return_value=live_panes),
                    mock.patch("panemog.cli.sync_agy_clears"),
                    mock.patch("panemog.cli.ensure_agy_watcher") as mock_watch,
                    mock.patch("panemog.cli.apply_pane_appearance") as mock_apply,
                    mock.patch("panemog.cli.set_pane_color"),
                    redirect_stdout(buf),
                ):
                    rc = main(["refresh", "-s", "panemog", "--config", "/nonexistent/mog.toml"])

                self.assertEqual(rc, 0)
                self.assertFalse(pane_state_path("panemog", "9").exists())
                self.assertTrue(pane_state_path("panemog", "0").exists())
                # Closed agy pane 9 was pruned before checking whether watcher is needed.
                mock_watch.assert_not_called()
                mock_apply.assert_called_once()

                # Recreate orphan and verify `status` prunes when live panes exist
                save_pane_state(
                    "panemog",
                    "12",
                    {"pane_id": "12", "agent": "claude", "status": "idle", "title": "gone"},
                )
                status_buf = io.StringIO()
                with (
                    mock.patch("panemog.cli.list_panes", return_value=live_panes),
                    redirect_stdout(status_buf),
                ):
                    rc2 = main(["status", "-s", "panemog", "--json", "--config", "/nonexistent/mog.toml"])

                self.assertEqual(rc2, 0)
                self.assertFalse(pane_state_path("panemog", "12").exists())
                parsed = json.loads(status_buf.getvalue())
                self.assertEqual([p["pane_id"] for p in parsed["panes"]], ["0"])

                # Transient empty list_panes() in `status` must preserve existing state
                empty_buf = io.StringIO()
                with (
                    mock.patch("panemog.cli.list_panes", return_value=[]),
                    redirect_stdout(empty_buf),
                ):
                    rc3 = main(["status", "-s", "panemog", "--json", "--config", "/nonexistent/mog.toml"])

                self.assertEqual(rc3, 0)
                self.assertTrue(pane_state_path("panemog", "0").exists())
                parsed_empty = json.loads(empty_buf.getvalue())
                self.assertEqual([p["pane_id"] for p in parsed_empty["panes"]], ["0"])


class DoctorTests(unittest.TestCase):
    def _clean_env(self, tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            "PANEMOG_STATE_DIR": str(tmp_path / "state"),
            "HOME": str(tmp_path),
            "CLAUDE_CONFIG_DIR": str(tmp_path / ".claude"),
            "GEMINI_CONFIG_DIR": str(tmp_path / ".gemini" / "config"),
            "CODEX_HOME": str(tmp_path / ".codex"),
            "PANEMOG_CONFIG": str(tmp_path / ".config" / "panemog" / "config.toml"),
            "OPENROUTER_API_KEY": "",
            "AI_GATEWAY_API_KEY": "",
            "OPENAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "",
        }
        if extra:
            env.update(extra)
        return env

    def test_run_doctor_all_ok_and_never_leaks_secrets(self) -> None:
        secret = "sk-or-v1-ultra-secret-token-987654321"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            cfg_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")

            claude_dir = root / ".claude"
            gemini_dir = root / ".gemini"
            codex_dir = root / ".codex"
            install_claude_hooks("/usr/local/bin/mog", claude_dir=claude_dir)
            install_agy_hooks("/usr/local/bin/mog", gemini_dir=gemini_dir)
            install_codex_hooks("/usr/local/bin/mog", codex_dir=codex_dir)

            comp_path = root / ".zsh" / "completions" / "_mog"
            comp_path.parent.mkdir(parents=True, exist_ok=True)
            comp_path.write_text("#compdef mog\n", encoding="utf-8")

            env = self._clean_env(root, {"OPENROUTER_API_KEY": secret})
            with mock.patch.dict(os.environ, env, clear=False):
                save_pane_state("panemog", "0", {"pane_id": "0", "agent": "agy", "status": "idle"})
                save_pane_state("panemog", "1", {"pane_id": "1", "agent": "claude", "status": "idle"})
                cfg = load_config(cfg_file)
                cfg["summarizer"]["providers"] = ["openrouter", "heuristic"]
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/opt/homebrew/bin/zellij", "zellij 0.41.2")),
                    mock.patch("panemog.doctor.check_ponysay_bundle", return_value=("bundled", "ponysay renderer, 475 ponies")),
                    mock.patch("panemog.doctor.list_panes", return_value=[{"id": 0, "is_plugin": False}, {"id": 1, "is_plugin": False}]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=True),
                    mock.patch(
                        "panemog.doctor.mouse_daemon_status",
                        return_value={
                            "running": True,
                            "pid": 1234,
                            "hover_focus": True,
                            "wispr_auto_enter": True,
                        },
                    ),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=(comp_path,)),
                ):
                    report = run_doctor(cfg, "panemog", config_override=str(cfg_file))

            self.assertTrue(report["ok"])
            self.assertEqual(report["session"], "panemog")
            by_name = {c["name"]: c for c in report["checks"]}
            self.assertEqual(
                list(by_name.keys()),
                [
                    "zellij",
                    "ponysay",
                    "config",
                    "claude_hooks",
                    "agy_hooks",
                    "codex_hooks",
                    "summarizer",
                    "watcher",
                    "mouse",
                    "stale_panes",
                    "zsh_completion",
                ],
            )
            for name, check in by_name.items():
                self.assertEqual(check["status"], "ok", f"{name} unexpected: {check}")
            self.assertIn("OPENROUTER_API_KEY", by_name["summarizer"]["detail"])
            self.assertNotIn(secret, json.dumps(report))

    def test_summarizer_providers_and_secret_safety(self) -> None:
        custom_secret = "custom-super-secret-value-xyz"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = self._clean_env(root, {"CUSTOM_KEY": custom_secret})
            with mock.patch.dict(os.environ, env, clear=False):
                cfg = load_config(root / "missing.toml")
                cfg["summarizer"]["providers"] = ["custom", "heuristic"]
                cfg["summarizer"]["custom_base_url"] = "http://localhost:11434/v1"
                cfg["summarizer"]["custom_model"] = "qwen2.5"
                cfg["summarizer"]["custom_api_key_env"] = "CUSTOM_KEY"

                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_custom = run_doctor(cfg, "panemog", config_override=str(root / "missing.toml"))

                by_name = {c["name"]: c for c in rep_custom["checks"]}
                self.assertEqual(by_name["summarizer"]["status"], "ok")
                self.assertIn("custom", by_name["summarizer"]["detail"])
                self.assertNotIn(custom_secret, json.dumps(rep_custom))

                # With only heuristic available (LLM providers unconfigured) -> warn
                cfg["summarizer"]["providers"] = ["openai", "claude_cli", "heuristic"]
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._find_claude_bin", return_value=None),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_heur = run_doctor(cfg, "panemog", config_override=str(root / "missing.toml"))
                self.assertEqual(
                    {c["name"]: c for c in rep_heur["checks"]}["summarizer"]["status"],
                    "warn",
                )

                # With claude_cli available -> ok
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._find_claude_bin", return_value="/usr/local/bin/claude"),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_cli = run_doctor(cfg, "panemog", config_override=str(root / "missing.toml"))
                sum_cli = {c["name"]: c for c in rep_cli["checks"]}["summarizer"]
                self.assertEqual(sum_cli["status"], "ok")
                self.assertIn("claude_cli", sum_cli["detail"])

                # With no providers ready at all -> fail
                cfg["summarizer"]["providers"] = ["openai"]
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_fail = run_doctor(cfg, "panemog", config_override=str(root / "missing.toml"))
                self.assertFalse(rep_fail["ok"])
                self.assertEqual(
                    {c["name"]: c for c in rep_fail["checks"]}["summarizer"]["status"],
                    "fail",
                )

    def test_fix_mode_starts_watcher_and_prunes_stale_panes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = self._clean_env(root)
            with mock.patch.dict(os.environ, env, clear=False):
                save_pane_state("grid", "terminal_0", {"pane_id": "terminal_0", "agent": "agy"})
                save_pane_state("grid", "7", {"pane_id": "7", "agent": "claude"})
                cfg = load_config(root / "missing.toml")

                live_panes = [{"id": 0, "is_plugin": False}]

                # Without fix -> both watcher and stale_panes warn; state file remains
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=live_panes),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor.ensure_agy_watcher") as mock_ensure,
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep = run_doctor(cfg, "grid", fix=False, config_override=str(root / "missing.toml"))

                by_name = {c["name"]: c for c in rep["checks"]}
                self.assertEqual(by_name["watcher"]["status"], "warn")
                self.assertEqual(by_name["stale_panes"]["status"], "warn")
                self.assertTrue(pane_state_path("grid", "7").exists())
                mock_ensure.assert_not_called()

                # With fix=True -> starts watcher and prunes pane 7 while keeping terminal_0
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=live_panes),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor.ensure_agy_watcher", return_value=True) as mock_ensure_fix,
                    mock.patch("panemog.doctor.ensure_mouse_daemon", return_value=True),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_fix = run_doctor(
                        cfg,
                        "grid",
                        fix=True,
                        config_override=str(root / "missing.toml"),
                        panemog_bin="/usr/local/bin/mog",
                    )

                by_name_fix = {c["name"]: c for c in rep_fix["checks"]}
                self.assertEqual(by_name_fix["watcher"]["status"], "ok")
                self.assertEqual(by_name_fix["stale_panes"]["status"], "ok")
                self.assertIn("Pruned 1", by_name_fix["stale_panes"]["detail"])
                self.assertFalse(pane_state_path("grid", "7").exists())
                self.assertTrue(pane_state_path("grid", "terminal_0").exists())
                mock_ensure_fix.assert_called_once_with(
                    "/usr/local/bin/mog",
                    "grid",
                    config_override=str(root / "missing.toml"),
                )

    def test_cli_doctor_text_json_and_failure_exit_codes(self) -> None:
        secret = "sk-openai-secret-do-not-print"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_cfg = root / "bad.toml"
            bad_cfg.write_text("not = [valid toml", encoding="utf-8")

            env = self._clean_env(root, {"OPENAI_API_KEY": secret})
            with mock.patch.dict(os.environ, env, clear=False):
                # Failing checks (missing zellij + invalid TOML) -> exit code 1
                buf_fail = io.StringIO()
                with (
                    mock.patch("panemog.doctor.check_zellij", side_effect=RuntimeError("zellij missing")),
                    mock.patch("panemog.doctor.check_ponysay_bundle", side_effect=RuntimeError("ponysay-rust missing")),
                    mock.patch("panemog.doctor.list_panes", side_effect=RuntimeError("zellij missing")),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                    redirect_stdout(buf_fail),
                ):
                    rc_fail = main(["doctor", "-s", "alpha", "--config", str(bad_cfg)])

                out_fail = buf_fail.getvalue()
                self.assertEqual(rc_fail, 1)
                self.assertIn("[FAIL]", out_fail)
                self.assertIn("zellij", out_fail)
                self.assertIn("ponysay", out_fail)
                self.assertIn("config", out_fail)
                self.assertNotIn(secret, out_fail)

                # Healthy checks with --json and --fix -> exit code 0
                good_cfg = root / "good.toml"
                good_cfg.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
                save_pane_state("beta", "99", {"pane_id": "99", "agent": "claude"})

                buf_json = io.StringIO()
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.41.2")),
                    mock.patch("panemog.doctor.check_ponysay_bundle", return_value=("bundled", "ponysay renderer, 475 ponies")),
                    mock.patch("panemog.doctor.list_panes", return_value=[{"id": 1, "is_plugin": False}]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor.ensure_mouse_daemon", return_value=True),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                    redirect_stdout(buf_json),
                ):
                    rc_ok = main(["-s", "beta", "doctor", "--fix", "--json", "--config", str(good_cfg)])

                self.assertEqual(rc_ok, 0)
                raw_json = buf_json.getvalue()
                self.assertNotIn(secret, raw_json)
                payload = json.loads(raw_json)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["session"], "beta")
                self.assertEqual(len(payload["checks"]), 11)
                self.assertFalse(pane_state_path("beta", "99").exists())

                # Verify text table badges ([OK], [WARN]) without --json
                buf_text = io.StringIO()
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.41.2")),
                    mock.patch("panemog.doctor.check_ponysay_bundle", return_value=("bundled", "ponysay renderer, 475 ponies")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                    redirect_stdout(buf_text),
                ):
                    rc_text = main(["doctor", "-s", "beta", "--config", str(good_cfg)])

                self.assertEqual(rc_text, 0)
                text = buf_text.getvalue()
                self.assertIn("[OK]", text)
                self.assertIn("[WARN]", text)
                self.assertNotIn("[FAIL]", text)
                self.assertNotIn(secret, text)

    def test_corrupt_hook_json_reports_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            (claude_dir / "settings.json").write_text("{bad", encoding="utf-8")
            gemini_dir = root / ".gemini" / "config"
            gemini_dir.mkdir(parents=True)
            (gemini_dir / "hooks.json").write_text("{bad", encoding="utf-8")
            codex_dir = root / ".codex"
            codex_dir.mkdir(parents=True)
            (codex_dir / "hooks.json").write_text("{bad", encoding="utf-8")

            env = self._clean_env(root, {"OPENROUTER_API_KEY": "secret-val"})
            with mock.patch.dict(os.environ, env, clear=False):
                cfg = load_config(root / "missing.toml")
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep = run_doctor(cfg, "panemog", config_override=str(root / "missing.toml"))

            self.assertFalse(rep["ok"])
            by_name = {c["name"]: c for c in rep["checks"]}
            self.assertEqual(by_name["claude_hooks"]["status"], "fail")
            self.assertEqual(by_name["agy_hooks"]["status"], "fail")
            self.assertEqual(by_name["codex_hooks"]["status"], "fail")

    def test_partial_hooks_empty_list_panes_fix_and_all_env_keys(self) -> None:
        from panemog.doctor import _zsh_completion_paths

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            (claude_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "hooks": {
                            "Stop": [
                                {"hooks": [{"type": "command", "command": '"mog" hook claude Stop'}]}
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            gemini_dir = root / ".gemini" / "config"
            gemini_dir.mkdir(parents=True)
            (gemini_dir / "hooks.json").write_text(
                json.dumps({"panemog": {"Stop": [{"type": "command", "command": '"mog" hook agy'}]}}),
                encoding="utf-8",
            )

            env = self._clean_env(root)
            with mock.patch.dict(os.environ, env, clear=False):
                # Verify default zsh completion paths include the 3 standard locations
                std_paths = _zsh_completion_paths()
                self.assertEqual(
                    [str(p) for p in std_paths],
                    [
                        "/opt/homebrew/share/zsh/site-functions/_mog",
                        "/usr/local/share/zsh/site-functions/_mog",
                        str(root / ".zsh" / "completions" / "_mog"),
                    ],
                )

                # Save a live claude pane (0) and a dead agy pane (8).
                save_pane_state("grid", "0", {"pane_id": "0", "agent": "claude"})
                save_pane_state("grid", "8", {"pane_id": "8", "agent": "agy"})
                cfg = load_config(root / "missing.toml")

                # Empty list_panes with fix=True must keep all saved states intact
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor.ensure_agy_watcher") as mock_watch_empty,
                    mock.patch("panemog.doctor.ensure_mouse_daemon", return_value=True),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_empty = run_doctor(cfg, "grid", fix=True, config_override=str(root / "missing.toml"))
                self.assertTrue(pane_state_path("grid", "0").exists())
                self.assertTrue(pane_state_path("grid", "8").exists())
                by_empty = {c["name"]: c for c in rep_empty["checks"]}
                self.assertEqual(by_empty["claude_hooks"]["status"], "warn")
                self.assertIn("Partial hooks", by_empty["claude_hooks"]["detail"])
                self.assertEqual(by_empty["agy_hooks"]["status"], "warn")
                self.assertIn("Partial 'panemog' hooks", by_empty["agy_hooks"]["detail"])

                # Now list_panes returns only pane 0 (claude): fix=True prunes dead agy pane 8
                # BEFORE checking watcher, so ensure_agy_watcher is NOT started!
                with (
                    mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                    mock.patch("panemog.doctor.list_panes", return_value=[{"id": 0, "is_plugin": False}]),
                    mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                    mock.patch("panemog.doctor.ensure_agy_watcher") as mock_watch_after_prune,
                    mock.patch("panemog.doctor.ensure_mouse_daemon", return_value=True),
                    mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                ):
                    rep_pruned = run_doctor(cfg, "grid", fix=True, config_override=str(root / "missing.toml"))
                self.assertFalse(pane_state_path("grid", "8").exists())
                mock_watch_after_prune.assert_not_called()
                self.assertEqual(
                    {c["name"]: c for c in rep_pruned["checks"]}["watcher"]["status"],
                    "ok",
                )

            # Verify each supported API key env var activates its provider without leaking the value
            for provider, env_var in (
                ("openrouter", "OPENROUTER_API_KEY"),
                ("ai_gateway", "AI_GATEWAY_API_KEY"),
                ("openai", "OPENAI_API_KEY"),
                ("anthropic", "ANTHROPIC_API_KEY"),
            ):
                secret = f"secret-{provider}-token"
                with mock.patch.dict(os.environ, self._clean_env(root, {env_var: secret}), clear=False):
                    cfg = load_config(root / "missing.toml")
                    cfg["summarizer"]["providers"] = [provider, "heuristic"]
                    with (
                        mock.patch("panemog.doctor.check_zellij", return_value=("/usr/bin/zellij", "0.41.2")),
                        mock.patch("panemog.doctor.list_panes", return_value=[]),
                        mock.patch("panemog.doctor.is_watcher_running", return_value=False),
                        mock.patch("panemog.doctor._zsh_completion_paths", return_value=()),
                    ):
                        rep = run_doctor(cfg, "grid", config_override=str(root / "missing.toml"))
                    sum_check = {c["name"]: c for c in rep["checks"]}["summarizer"]
                    self.assertEqual(sum_check["status"], "ok")
                    self.assertIn(provider, sum_check["detail"])
                    self.assertNotIn(secret, json.dumps(rep))


if __name__ == "__main__":
    unittest.main()
