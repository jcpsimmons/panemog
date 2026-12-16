import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.onboard import (
    PROBED_BINARIES,
    build_agent_heal_command,
    build_heal_prompt,
    cmd_onboard,
    configure_onboard_parser,
    discover_environment,
    recommend_grid_rows,
    render_config_toml,
    run_onboard,
    select_preferred_agent,
)


def _fake_which(available: dict[str, str]):
    def _which(name: str) -> str | None:
        return available.get(name)

    return _which


def _isolated_env(tmp: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    home = Path(tmp) / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "HOME": str(home),
        "PANEMOG_CONFIG": str(home / ".config" / "panemog" / "config.toml"),
        "PANEMOG_STATE_DIR": str(Path(tmp) / "state"),
        "PANEMOG_SOUND": "0",
        "PANEMOG_NO_WATCHER": "1",
        "PANEMOG_NO_MOUSE_DAEMON": "1",
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "GEMINI_CONFIG_DIR": str(home / ".gemini" / "config"),
        "CODEX_HOME": str(home / ".codex"),
        "ZELLIJ_CONFIG_FILE": str(home / ".config" / "zellij" / "config.kdl"),
        "ZELLIJ_CONFIG_DIR": "",
        "ZELLIJ_SESSION_NAME": "",
        "SHELL": "/bin/zsh",
        "TERM": "xterm-256color",
        "TERM_PROGRAM": "",
        "GHOSTTY_RESOURCES_DIR": "",
        "KITTY_WINDOW_ID": "",
        "WEZTERM_EXECUTABLE": "",
        "WEZTERM_PANE": "",
        "ITERM_SESSION_ID": "",
        "OPENROUTER_API_KEY": "",
        "AI_GATEWAY_API_KEY": "",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
    }
    if extra:
        env.update(extra)
    return env


class DiscoverEnvironmentTests(unittest.TestCase):
    def test_probes_all_expected_binaries_and_summarizer_without_secret_leak(self) -> None:
        available = {
            "zellij": "/opt/homebrew/bin/zellij",
            "wezterm": "/opt/homebrew/bin/wezterm",
            "agy": "/usr/local/bin/agy",
            "claude": "/usr/local/bin/claude",
            "git": "/usr/bin/git",
        }
        secret_value = "sk-or-super-secret-value-12345"
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(
                tmp,
                {
                    "TERM_PROGRAM": "WezTerm",
                    "OPENROUTER_API_KEY": secret_value,
                    "OPENAI_API_KEY": "sk-openai-secret-999",
                },
            )
            with mock.patch.dict(os.environ, env, clear=False):
                info = discover_environment(
                    cfg={"summarizer": {"providers": ["openrouter", "heuristic"]}},
                    which_fn=_fake_which(available),
                )

        self.assertEqual(set(info["binaries"].keys()), set(PROBED_BINARIES))
        self.assertEqual(info["terminal"], "wezterm")
        self.assertEqual(info["shell"], "zsh")
        self.assertEqual(info["installed_agents"], ["agy", "claude"])
        self.assertEqual(
            info["recommended_rows"],
            [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
        )
        self.assertEqual(info["summarizer"]["active"], "openrouter")
        self.assertTrue(info["summarizer"]["has_llm"])
        self.assertIn("OPENROUTER_API_KEY", info["summarizer"]["env_vars_set"])
        self.assertIn("OPENAI_API_KEY", info["summarizer"]["env_vars_set"])
        self.assertNotIn(secret_value, json.dumps(info))
        self.assertNotIn("sk-openai-secret-999", json.dumps(info))

    def test_summarizer_claude_fallback_and_heuristic_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp)
            with mock.patch.dict(os.environ, env, clear=False):
                with_claude = discover_environment(
                    cfg={"summarizer": {"providers": ["claude_cli", "heuristic"]}},
                    which_fn=_fake_which({"claude": "/usr/local/bin/claude"})
                )
                without_llm = discover_environment(
                    which_fn=_fake_which({"codex": "/usr/local/bin/codex"})
                )

        self.assertEqual(with_claude["summarizer"]["active"], "claude_cli")
        self.assertTrue(with_claude["summarizer"]["has_llm"])
        self.assertEqual(with_claude["recommended_rows"], [["claude", "claude"], ["claude", "claude"]])

        self.assertEqual(without_llm["summarizer"]["active"], "heuristic")
        self.assertFalse(without_llm["summarizer"]["has_llm"])
        self.assertEqual(without_llm["summarizer"]["ready"], ["heuristic"])
        self.assertEqual(without_llm["recommended_rows"], [["codex", "codex"], ["codex", "codex"]])

    def test_terminal_detection_fallback_and_optional_terminals_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ghostty_env = _isolated_env(
                tmp,
                {"TERM_PROGRAM": "tmux", "GHOSTTY_RESOURCES_DIR": "/Applications/Ghostty.app/Contents/Resources/ghostty"},
            )
            with mock.patch.dict(os.environ, ghostty_env, clear=False):
                self.assertEqual(discover_environment(which_fn=_fake_which({}))["terminal"], "ghostty")

            kitty_env = _isolated_env(tmp, {"KITTY_WINDOW_ID": "7"})
            with mock.patch.dict(os.environ, kitty_env, clear=False):
                self.assertEqual(discover_environment(which_fn=_fake_which({}))["terminal"], "kitty")

            fake_terminals = types.ModuleType("panemog.terminals")
            fake_terminals.detect_terminal = lambda: "custom-term"  # type: ignore[attr-defined]
            with (
                mock.patch.dict(os.environ, kitty_env, clear=False),
                mock.patch.dict(sys.modules, {"panemog.terminals": fake_terminals}),
            ):
                self.assertEqual(discover_environment(which_fn=_fake_which({}))["terminal"], "custom-term")

    def test_recommend_grid_rows_variants(self) -> None:
        self.assertEqual(
            recommend_grid_rows([]),
            [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
        )
        self.assertEqual(recommend_grid_rows(["claude"]), [["claude", "claude"], ["claude", "claude"]])
        self.assertEqual(
            recommend_grid_rows(["agy", "claude"]),
            [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
        )
        self.assertEqual(
            recommend_grid_rows(["agy", "claude", "codex"]),
            [["agy", "claude", "codex"], ["agy", "claude", "codex"]],
        )
        self.assertEqual(
            recommend_grid_rows(["agy", "claude", "codex", "grok"]),
            [["agy", "claude"], ["codex", "grok"]],
        )
        self.assertEqual(
            recommend_grid_rows(["cursor-agent", "agent"]),
            [["cursor-agent", "cursor-agent"], ["cursor-agent", "cursor-agent"]],
        )

    def test_render_config_toml_valid_and_updates_rows(self) -> None:
        toml_text = render_config_toml([["claude", "claude"], ["claude", "claude"]])
        parsed = tomllib.loads(toml_text)
        self.assertEqual(parsed["grid"]["rows"], [["claude", "claude"], ["claude", "claude"]])
        self.assertEqual(parsed["grid"]["session"], "panemog")


class SelectAndCommandTests(unittest.TestCase):
    def test_select_preferred_agent_respects_preferred_rows_and_cursor_mapping(self) -> None:
        which_both = _fake_which(
            {"agy": "/bin/agy", "claude": "/bin/claude", "codex": "/bin/codex"}
        )
        self.assertEqual(select_preferred_agent(None, preferred="codex", which_fn=which_both), "codex")
        self.assertEqual(select_preferred_agent(None, which_fn=which_both), "claude")

        cfg_agy_first = {"grid": {"rows": [["agy", "agy"], ["claude", "claude"]]}}
        self.assertEqual(select_preferred_agent(cfg_agy_first, which_fn=which_both), "agy")

        # Missing preferred falls back to grid.rows / priority order
        self.assertEqual(
            select_preferred_agent(cfg_agy_first, preferred="grok", which_fn=which_both),
            "agy",
        )

        # Cursor maps to cursor-agent or agent (ignoring bare IDE binary "cursor")
        self.assertIsNone(select_preferred_agent(None, which_fn=_fake_which({"cursor": "/bin/cursor"})))
        self.assertEqual(
            select_preferred_agent(None, which_fn=_fake_which({"agent": "/bin/agent"})),
            "cursor",
        )
        self.assertEqual(
            select_preferred_agent(
                None,
                preferred="cursor",
                which_fn=_fake_which({"cursor-agent": "/bin/cursor-agent"}),
            ),
            "cursor",
        )

    def test_build_agent_heal_command_all_agents(self) -> None:
        prompt = "fix checks"
        self.assertEqual(build_agent_heal_command("claude", prompt), ["claude", "-p", prompt])
        self.assertEqual(build_agent_heal_command("agy", prompt), ["agy", "--print", prompt])
        self.assertEqual(build_agent_heal_command("codex", prompt), ["codex", "exec", prompt])
        self.assertEqual(build_agent_heal_command("grok", prompt), ["grok", "-p", prompt])
        self.assertEqual(build_agent_heal_command("opencode", prompt), ["opencode", "run", prompt])
        self.assertEqual(
            build_agent_heal_command(
                "cursor",
                prompt,
                which_fn=_fake_which({"cursor-agent": "/bin/cursor-agent", "agent": "/bin/agent"}),
            ),
            ["cursor-agent", "-p", prompt],
        )
        self.assertEqual(
            build_agent_heal_command(
                "cursor",
                prompt,
                which_fn=_fake_which({"agent": "/bin/agent"}),
            ),
            ["agent", "-p", prompt],
        )
        with self.assertRaises(ValueError):
            build_agent_heal_command("", prompt)

    def test_build_heal_prompt_filters_ok_and_includes_context_and_safety(self) -> None:
        report = {
            "session": "work",
            "ok": False,
            "checks": [
                {"name": "config", "status": "ok", "detail": "Valid TOML"},
                {"name": "zsh_completion", "status": "warn", "detail": "Missing _mog"},
                {"name": "zellij", "status": "fail", "detail": "zellij not found"},
            ],
        }
        env_info = {
            "os": "darwin",
            "shell": "zsh",
            "terminal": "ghostty",
            "binaries": {"claude": "/usr/local/bin/claude", "zellij": None, "git": "/usr/bin/git"},
        }
        prompt = build_heal_prompt(report, env_info)
        self.assertIn("[FAIL] zellij: zellij not found", prompt)
        self.assertIn("[WARN] zsh_completion: Missing _mog", prompt)
        self.assertNotIn("Valid TOML", prompt)
        self.assertLess(prompt.index("[FAIL] zellij"), prompt.index("[WARN] zsh_completion"))
        self.assertIn("darwin", prompt)
        self.assertIn("zsh", prompt)
        self.assertIn("ghostty", prompt)
        self.assertIn("claude, git", prompt)
        self.assertIn("~/.config/panemog/config.toml", prompt)
        self.assertIn("~/.config/zellij/config.kdl", prompt)
        self.assertIn("~/.wezterm.lua", prompt)
        self.assertIn("mog doctor", prompt)


class RunOnboardAndCliTests(unittest.TestCase):
    def test_dry_run_makes_zero_filesystem_or_subprocess_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp, {"TERM_PROGRAM": "WezTerm"})
            cfg_file = Path(env["PANEMOG_CONFIG"])
            wezterm_file = Path(env["HOME"]) / ".wezterm.lua"
            kdl_file = Path(env["ZELLIJ_CONFIG_FILE"])
            claude_file = Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json"
            fake_report = {
                "session": "panemog",
                "ok": False,
                "checks": [
                    {"name": "zellij", "status": "fail", "detail": "missing zellij"},
                    {"name": "config", "status": "ok", "detail": "ok"},
                ],
            }
            lines: list[str] = []
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report) as mock_doc,
                mock.patch("panemog.onboard.subprocess.run") as mock_sub,
            ):
                result = run_onboard(
                    input_fn=lambda _: (_ for _ in ()).throw(AssertionError("should not prompt")),
                    print_fn=lines.append,
                    which_fn=_fake_which({"claude": "/bin/claude", "wezterm": "/bin/wezterm"}),
                    heal=True,
                    dry_run=True,
                )

            self.assertFalse(cfg_file.exists())
            self.assertFalse(wezterm_file.exists())
            self.assertFalse(kdl_file.exists())
            self.assertFalse(claude_file.exists())
            mock_sub.assert_not_called()
            mock_doc.assert_called_once()
            self.assertFalse(mock_doc.call_args.kwargs["fix"])
            self.assertEqual(result["config_action"], "would_write")
            self.assertEqual(result["heal_status"], "dry_run")
            self.assertEqual(result["heal_agent"], "claude")
            self.assertEqual(result["heal_cmd"][:2], ["claude", "-p"])
            self.assertIn("[FAIL] zellij", result["heal_prompt"])
            self.assertTrue(any("[dry-run]" in line for line in lines))

    def test_interactive_onboard_writes_config_runs_installers_and_heals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp, {"TERM_PROGRAM": "WezTerm"})
            cfg_file = Path(env["PANEMOG_CONFIG"])
            wezterm_file = Path(env["HOME"]) / ".wezterm.lua"
            kdl_file = Path(env["ZELLIJ_CONFIG_FILE"])
            claude_file = Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json"
            agy_file = Path(env["GEMINI_CONFIG_DIR"]) / "hooks.json"
            codex_file = Path(env["CODEX_HOME"]) / "hooks.json"

            answers = iter(["y", "y"])
            lines: list[str] = []
            fake_report = {
                "session": "panemog",
                "ok": True,
                "checks": [
                    {"name": "claude_hooks", "status": "ok", "detail": "ok"},
                    {"name": "zsh_completion", "status": "warn", "detail": "missing _mog"},
                ],
            }
            fake_proc = subprocess.CompletedProcess(
                args=["claude", "-p", "..."],
                returncode=0,
                stdout="Installed completion cleanly.\n",
                stderr="",
            )

            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report) as mock_doc,
                mock.patch("panemog.onboard.subprocess.run", return_value=fake_proc) as mock_sub,
            ):
                result = run_onboard(
                    input_fn=lambda _prompt: next(answers),
                    print_fn=lines.append,
                    which_fn=_fake_which(
                        {
                            "mog": "/usr/local/bin/mog",
                            "zellij": "/usr/local/bin/zellij",
                            "claude": "/usr/local/bin/claude",
                            "wezterm": "/usr/local/bin/wezterm",
                        }
                    ),
                )

            self.assertTrue(result["config_written"])
            self.assertEqual(result["config_action"], "written")
            self.assertTrue(cfg_file.is_file())
            parsed = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(parsed["grid"]["rows"], [["claude", "claude"], ["claude", "claude"]])
            self.assertTrue(claude_file.is_file())
            self.assertTrue(agy_file.is_file())
            self.assertTrue(codex_file.is_file())
            self.assertTrue(kdl_file.is_file())
            self.assertTrue(wezterm_file.is_file())
            self.assertEqual(result["installs"]["wezterm"]["status"], "ok")
            self.assertTrue(mock_doc.call_args.kwargs["fix"])
            mock_sub.assert_called_once()
            self.assertEqual(mock_sub.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(mock_sub.call_args.kwargs["env"]["PANEMOG_CHILD"], "1")
            self.assertEqual(result["heal_status"], "ran")
            self.assertEqual(result["heal_returncode"], 0)
            self.assertIn("Installed completion cleanly.", lines)

    def test_yes_without_heal_and_non_wezterm_skips_wezterm_and_agent_exec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(
                tmp,
                {
                    "GHOSTTY_RESOURCES_DIR": "/Applications/Ghostty.app/Contents/Resources/ghostty",
                },
            )
            cfg_file = Path(env["PANEMOG_CONFIG"])
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text('[grid]\nsession = "custom"\n', encoding="utf-8")

            fake_report = {
                "session": "custom",
                "ok": True,
                "checks": [
                    {"name": "summarizer", "status": "warn", "detail": "heuristic only"},
                ],
            }
            lines: list[str] = []
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report),
                mock.patch("panemog.onboard.subprocess.run") as mock_sub,
            ):
                result = run_onboard(
                    input_fn=lambda _: (_ for _ in ()).throw(AssertionError("should not prompt with --yes")),
                    print_fn=lines.append,
                    which_fn=_fake_which({"claude": "/bin/claude", "ghostty": "/bin/ghostty"}),
                    yes=True,
                    heal=False,
                )

            self.assertFalse(result["config_written"])
            self.assertEqual(result["config_action"], "existing")
            self.assertEqual(result["session"], "custom")
            self.assertEqual(result["installs"]["wezterm"]["status"], "skipped")
            self.assertFalse((Path(env["HOME"]) / ".wezterm.lua").exists())
            self.assertEqual(result["heal_status"], "skipped")
            mock_sub.assert_not_called()

    def test_installer_error_is_isolated_and_no_agent_handled_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp)
            claude_file = Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json"
            claude_file.parent.mkdir(parents=True, exist_ok=True)
            claude_file.write_text("{broken-json", encoding="utf-8")

            fake_report = {
                "session": "panemog",
                "ok": False,
                "checks": [{"name": "claude_hooks", "status": "fail", "detail": "Invalid JSON"}],
            }
            lines: list[str] = []
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report),
                mock.patch("panemog.onboard.subprocess.run") as mock_sub,
            ):
                result = run_onboard(
                    print_fn=lines.append,
                    which_fn=_fake_which({}),
                    yes=True,
                    heal=True,
                )

            self.assertEqual(result["installs"]["claude_hooks"]["status"], "error")
            self.assertEqual(result["installs"]["agy_hooks"]["status"], "ok")
            self.assertEqual(result["installs"]["codex_hooks"]["status"], "ok")
            self.assertEqual(result["heal_status"], "no_agent")
            self.assertFalse(result["ok"])
            mock_sub.assert_not_called()

    def test_heal_subprocess_timeout_and_failure_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp)
            fake_report = {
                "session": "panemog",
                "ok": False,
                "checks": [{"name": "zellij", "status": "fail", "detail": "missing"}],
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report),
                mock.patch(
                    "panemog.onboard.subprocess.run",
                    side_effect=subprocess.TimeoutExpired(cmd=["claude"], timeout=5),
                ),
            ):
                result = run_onboard(
                    print_fn=lambda _line: None,
                    which_fn=_fake_which({"claude": "/bin/claude"}),
                    yes=True,
                    heal=True,
                    heal_timeout=5.0,
                )
            self.assertEqual(result["heal_status"], "error")
            self.assertFalse(result["ok"])

    def test_cli_parser_and_cmd_onboard_json_and_exit_codes(self) -> None:
        parser = argparse.ArgumentParser()
        configure_onboard_parser(parser)
        parsed = parser.parse_args(
            ["-y", "--heal", "--agent", "codex", "-s", "dev", "--config", "/tmp/c.toml", "--dry-run", "--json"]
        )
        self.assertTrue(parsed.yes)
        self.assertTrue(parsed.heal)
        self.assertEqual(parsed.agent, "codex")
        self.assertEqual(parsed.session, "dev")
        self.assertEqual(parsed.config, "/tmp/c.toml")
        self.assertTrue(parsed.dry_run)
        self.assertTrue(parsed.json)

        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp)
            buf = io.StringIO()
            fake_report = {
                "session": "dev",
                "ok": False,
                "checks": [{"name": "zellij", "status": "fail", "detail": "missing"}],
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.shutil.which", side_effect=_fake_which({"codex": "/bin/codex"})),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report),
                redirect_stdout(buf),
            ):
                rc_dry = cmd_onboard(parsed)

            self.assertEqual(rc_dry, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["session"], "dev")
            self.assertEqual(payload["heal_status"], "dry_run")
            self.assertEqual(payload["heal_cmd"][:2], ["codex", "exec"])

            # Non-dry-run failing doctor without heal returns 1
            fail_args = argparse.Namespace(yes=True, heal=False, dry_run=False, json=True)
            buf2 = io.StringIO()
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.shutil.which", side_effect=_fake_which({})),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fake_report),
                redirect_stdout(buf2),
            ):
                rc_fail = cmd_onboard(fail_args)
            self.assertEqual(rc_fail, 1)
            self.assertFalse(json.loads(buf2.getvalue())["ok"])

    def test_interactive_decline_and_all_ok_and_failed_heal_and_custom_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp)
            cfg_file = Path(env["PANEMOG_CONFIG"])

            # 1) User declines config creation and declines heal
            answers = iter(["n", "n"])
            warn_report = {
                "session": "panemog",
                "ok": True,
                "checks": [{"name": "zsh_completion", "status": "warn", "detail": "missing"}],
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=warn_report),
                mock.patch("panemog.onboard.subprocess.run") as mock_sub,
            ):
                res_decline = run_onboard(
                    input_fn=lambda _p: next(answers),
                    print_fn=lambda _l: None,
                    which_fn=_fake_which({"claude": "/bin/claude"}),
                )
            self.assertFalse(cfg_file.exists())
            self.assertEqual(res_decline["config_action"], "skipped")
            self.assertEqual(res_decline["heal_status"], "skipped")
            mock_sub.assert_not_called()

            # 2) All checks OK -> heal not needed even when heal=True
            ok_report = {
                "session": "panemog",
                "ok": True,
                "checks": [{"name": "config", "status": "ok", "detail": "ok"}],
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=ok_report),
                mock.patch("panemog.onboard.subprocess.run") as mock_sub,
            ):
                res_ok = run_onboard(
                    print_fn=lambda _l: None,
                    which_fn=_fake_which({"claude": "/bin/claude"}),
                    yes=True,
                    heal=True,
                )
            self.assertEqual(res_ok["heal_status"], "not_needed")
            self.assertEqual(res_ok["issues_remaining"], 0)
            mock_sub.assert_not_called()

            # 3) Heal agent returns non-zero -> cmd_onboard returns 1
            fail_report = {
                "session": "panemog",
                "ok": False,
                "checks": [{"name": "zellij", "status": "fail", "detail": "missing"}],
            }
            fail_proc = subprocess.CompletedProcess(
                args=["claude", "-p", "..."],
                returncode=2,
                stdout="",
                stderr="unable to install\n",
            )
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.onboard.shutil.which", side_effect=_fake_which({"claude": "/bin/claude"})),
                mock.patch("panemog.onboard.doctor.run_doctor", return_value=fail_report),
                mock.patch("panemog.onboard.subprocess.run", return_value=fail_proc),
                redirect_stdout(io.StringIO()),
            ):
                rc_heal_fail = cmd_onboard(
                    argparse.Namespace(yes=True, heal=True, dry_run=False, json=True)
                )
            self.assertEqual(rc_heal_fail, 1)

            # 4) Custom agent in cfg["agents"] and build_heal_prompt(env_info=None)
            custom_cfg = {
                "grid": {"rows": [["myagent"]]},
                "agents": {"myagent": {"command": ["/opt/bin/myagent"]}},
            }
            which_custom = _fake_which({"/opt/bin/myagent": "/opt/bin/myagent"})
            self.assertEqual(
                select_preferred_agent(custom_cfg, which_fn=which_custom),
                "myagent",
            )
            self.assertEqual(
                build_agent_heal_command("myagent", "fix", custom_cfg),
                ["/opt/bin/myagent", "-p", "fix"],
            )
            with mock.patch.dict(os.environ, env, clear=False):
                standalone_prompt = build_heal_prompt(fail_report)
            self.assertIn("[FAIL] zellij: missing", standalone_prompt)
            self.assertIn("mog doctor", standalone_prompt)

    def test_real_doctor_signature_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp, {"OPENROUTER_API_KEY": "sk-test-token"})
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("panemog.doctor.check_zellij", return_value=("/opt/bin/zellij", "0.41.2")),
                mock.patch("panemog.doctor.list_panes", return_value=[]),
            ):
                res = run_onboard(
                    print_fn=lambda _l: None,
                    which_fn=_fake_which({"zellij": "/opt/bin/zellij", "claude": "/opt/bin/claude"}),
                    yes=True,
                    heal=False,
                )
            self.assertTrue(res["ok"])
            by_name = {c["name"]: c["status"] for c in res["doctor"]["checks"]}
            self.assertEqual(by_name["zellij"], "ok")
            self.assertEqual(by_name["config"], "ok")
            self.assertEqual(by_name["claude_hooks"], "ok")
            self.assertEqual(by_name["agy_hooks"], "ok")
            self.assertEqual(by_name["codex_hooks"], "ok")
            self.assertEqual(by_name["summarizer"], "ok")


if __name__ == "__main__":
    unittest.main()
