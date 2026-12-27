import argparse
import io
import json
import os
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.agent_context import (
    MAX_MICRO_CONTEXT_CHARS,
    SKILL_MARKER,
    SKILL_REL_PATH,
    cmd_context_inject,
    cmd_help_agent,
    inject_command_context,
    install_panemog_skill,
    is_context_injection_enabled,
    render_agent_cheat_sheet,
    render_micro_context,
    set_inject_agent_context,
    uninstall_panemog_skill,
)
from panemog.config import DEFAULT_CONFIG_TOML, load_config


EXPECTED_GROUPS = (
    "Inspect & Triage",
    "Spawn & Worktrees",
    "Race & Cross-Agent Messaging",
    "Grid Layout & Maintenance",
    "Sound, Privacy & Web UI",
)

EXPECTED_COMMANDS = (
    "status",
    "top",
    "inbox",
    "peek",
    "digest",
    "diff",
    "context",
    "next",
    "focus",
    "zoom",
    "add",
    "find",
    "yoink",
    "wt",
    "clone",
    "swap",
    "close",
    "race",
    "send",
    "blast",
    "relay",
    "queue",
    "balance",
    "refresh",
    "rename",
    "unpin",
    "sound",
    "redact",
    "serve",
    "save",
    "restore",
    "preset",
    "template",
    "harnesses",
    "onboard",
    "doctor",
    "context-inject",
    "setup-terminal",
    "setup-zellij",
    "setup-wezterm",
)


class MicroContextTests(unittest.TestCase):
    def test_budget_and_defaults(self) -> None:
        ctx = render_micro_context()
        self.assertLessEqual(len(ctx), MAX_MICRO_CONTEXT_CHARS)
        self.assertLessEqual(len(ctx.split()), 90)
        self.assertIn("session=panemog", ctx)
        self.assertIn("pane=unknown", ctx)
        self.assertIn("mog help --agent", ctx)

    def test_includes_session_pane_and_agent(self) -> None:
        ctx = render_micro_context(session="sprint-4", pane_id="terminal_3", agent="claude")
        self.assertLessEqual(len(ctx), MAX_MICRO_CONTEXT_CHARS)
        self.assertIn("session=sprint-4", ctx)
        self.assertIn("pane=terminal_3", ctx)
        self.assertIn("agent=claude", ctx)
        self.assertIn("mog help --agent", ctx)

    def test_sanitizes_newlines_and_clamps_long_inputs(self) -> None:
        ctx = render_micro_context(
            session="work\nwith\tspaces-" + ("x" * 400),
            pane_id="pane\n" + ("9" * 100),
            agent="custom-" + ("a" * 100),
        )
        self.assertNotIn("\n", ctx)
        self.assertNotIn("\r", ctx)
        self.assertLessEqual(len(ctx), MAX_MICRO_CONTEXT_CHARS)


class InjectionEnablementTests(unittest.TestCase):
    def test_defaults_to_enabled(self) -> None:
        self.assertTrue(is_context_injection_enabled(None, env={}))
        self.assertTrue(is_context_injection_enabled({}, env={}))
        self.assertTrue(is_context_injection_enabled({"grid": {}}, env={}))

    def test_no_flag_highest_precedence(self) -> None:
        self.assertFalse(
            is_context_injection_enabled(
                {"grid": {"inject_agent_context": True}},
                no_flag=True,
                env={"PANEMOG_AGENT_CONTEXT": "1"},
            )
        )

    def test_env_overrides_config(self) -> None:
        cfg_true = {"grid": {"inject_agent_context": True}}
        cfg_false = {"grid": {"inject_agent_context": False}}

        for falsy in ("0", "false", "FALSE", "off", "no", " Off "):
            self.assertFalse(
                is_context_injection_enabled(cfg_true, env={"PANEMOG_AGENT_CONTEXT": falsy})
            )
        for truthy in ("1", "true", "TRUE", "on", "yes", " Yes "):
            self.assertTrue(
                is_context_injection_enabled(cfg_false, env={"PANEMOG_AGENT_CONTEXT": truthy})
            )

        # Unrecognized or empty env falls back to config.
        self.assertFalse(
            is_context_injection_enabled(cfg_false, env={"PANEMOG_AGENT_CONTEXT": ""})
        )
        self.assertFalse(
            is_context_injection_enabled(cfg_false, env={"PANEMOG_AGENT_CONTEXT": "maybe"})
        )

    def test_reads_os_environ_when_env_not_passed(self) -> None:
        with mock.patch.dict(os.environ, {"PANEMOG_AGENT_CONTEXT": "0"}, clear=False):
            self.assertFalse(is_context_injection_enabled({"grid": {"inject_agent_context": True}}))


class InjectCommandContextTests(unittest.TestCase):
    def test_claude_injects_append_system_prompt_and_env(self) -> None:
        orig = ["/opt/homebrew/bin/claude", "--dangerously-skip-permissions"]
        new_cmd, env_updates = inject_command_context(
            "claude",
            orig,
            session="work",
            pane_id="3",
            env={},
        )
        self.assertEqual(orig, ["/opt/homebrew/bin/claude", "--dangerously-skip-permissions"])
        self.assertEqual(new_cmd[:2], orig)
        self.assertEqual(new_cmd[2], "--append-system-prompt")
        self.assertIn("session=work", new_cmd[3])
        self.assertIn("pane=3", new_cmd[3])
        self.assertLessEqual(len(new_cmd[3]), MAX_MICRO_CONTEXT_CHARS)
        self.assertEqual(env_updates["PANEMOG_SESSION"], "work")
        self.assertEqual(env_updates["PANEMOG_PANE_ID"], "3")
        self.assertEqual(env_updates["PANEMOG_AGENT"], "claude")
        self.assertEqual(env_updates["PANEMOG_HELP_CMD"], "mog help --agent")
        self.assertEqual(env_updates["PANEMOG_CONTEXT"], new_cmd[3])
        self.assertNotIn("PANEMOG_AGENT_CONTEXT", env_updates)

    def test_claude_skips_flag_when_system_prompt_flag_present(self) -> None:
        cases = [
            ["claude", "--append-system-prompt", "existing"],
            ["claude", "--append-system-prompt=existing"],
            ["claude", "--append-system-prompt-file", "/tmp/prompt.txt"],
            ["claude", "--append-system-prompt-file=/tmp/prompt.txt"],
            ["claude", "--system-prompt", "override"],
            ["claude", "--system-prompt=override"],
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                new_cmd, env_updates = inject_command_context(
                    "claude", cmd, session="s1", pane_id="1", env={}
                )
                self.assertEqual(new_cmd, cmd)
                self.assertIn("PANEMOG_CONTEXT", env_updates)
                self.assertEqual(env_updates["PANEMOG_HELP_CMD"], "mog help --agent")

    def test_claude_inserts_before_double_dash(self) -> None:
        cmd = ["claude", "--", "review this"]
        new_cmd, _ = inject_command_context("claude", cmd, session="s", pane_id="2", env={})
        self.assertEqual(new_cmd[0], "claude")
        self.assertEqual(new_cmd[1], "--append-system-prompt")
        self.assertEqual(new_cmd[3:], ["--", "review this"])

    def test_grok_injects_rules_and_avoids_duplication(self) -> None:
        new_cmd, env_updates = inject_command_context(
            "grok", ["grok", "--model", "grok-4"], session="race", pane_id="5", env={}
        )
        self.assertEqual(new_cmd[:3], ["grok", "--model", "grok-4"])
        self.assertEqual(new_cmd[3], "--rules")
        self.assertEqual(new_cmd[4], env_updates["PANEMOG_CONTEXT"])

        for existing in (
            ["grok", "--rules", "custom"],
            ["grok", "--rules=custom"],
            ["grok", "--system-prompt", "custom"],
            ["grok", "--system-prompt=custom"],
        ):
            unchanged, _ = inject_command_context(
                "grok", existing, session="race", pane_id="5", env={}
            )
            self.assertEqual(unchanged, existing)

    def test_non_claude_grok_agents_keep_cmd_unchanged(self) -> None:
        for agent in ("agy", "codex", "opencode", "cursor", "aider"):
            with self.subTest(agent=agent):
                cmd = [f"/usr/local/bin/{agent}", "--flag"]
                new_cmd, env_updates = inject_command_context(
                    agent, cmd, session="grid", pane_id="4", env={}
                )
                self.assertEqual(new_cmd, cmd)
                self.assertEqual(env_updates["PANEMOG_SESSION"], "grid")
                self.assertEqual(env_updates["PANEMOG_PANE_ID"], "4")
                self.assertEqual(env_updates["PANEMOG_AGENT"], agent)
                self.assertEqual(env_updates["PANEMOG_HELP_CMD"], "mog help --agent")
                self.assertIn("PANEMOG_CONTEXT", env_updates)

    def test_disabled_injection_returns_unchanged_cmd_and_sets_zero_flag(self) -> None:
        for kwargs in (
            {"no_flag": True, "env": {}},
            {"env": {"PANEMOG_AGENT_CONTEXT": "0"}},
            {"cfg": {"grid": {"inject_agent_context": False}}, "env": {}},
        ):
            with self.subTest(kwargs=kwargs):
                new_cmd, env_updates = inject_command_context(
                    "claude",
                    ["claude"],
                    session="s",
                    pane_id="1",
                    **kwargs,
                )
                self.assertEqual(new_cmd, ["claude"])
                self.assertEqual(env_updates["PANEMOG_AGENT_CONTEXT"], "0")
                self.assertNotIn("PANEMOG_CONTEXT", env_updates)
                self.assertEqual(env_updates["PANEMOG_SESSION"], "s")
                self.assertEqual(env_updates["PANEMOG_PANE_ID"], "1")
                self.assertEqual(env_updates["PANEMOG_AGENT"], "claude")
                self.assertEqual(env_updates["PANEMOG_HELP_CMD"], "mog help --agent")

    def test_empty_cmd_list_and_cfg_session_fallback(self) -> None:
        new_cmd, env_updates = inject_command_context(
            "claude",
            [],
            cfg={"grid": {"session": "from-cfg"}},
            pane_id="7",
            env={},
        )
        self.assertEqual(new_cmd, [])
        self.assertEqual(env_updates["PANEMOG_SESSION"], "from-cfg")
        self.assertEqual(env_updates["PANEMOG_PANE_ID"], "7")


class ManagedSkillTests(unittest.TestCase):
    def test_install_idempotent_and_uninstall_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            p1 = install_panemog_skill(home=home)
            expected = home / SKILL_REL_PATH
            self.assertEqual(p1, expected)
            self.assertTrue(expected.is_file())

            content1 = expected.read_text(encoding="utf-8")
            self.assertLessEqual(len(content1.splitlines()), 15)
            self.assertIn("name: panemog", content1)
            self.assertIn(SKILL_MARKER, content1)
            self.assertIn("$PANEMOG_SESSION", content1)
            self.assertIn("$PANEMOG_PANE_ID", content1)
            self.assertIn("mog help --agent", content1)

            # Second install is idempotent.
            p2 = install_panemog_skill(home=home)
            self.assertEqual(p2, expected)
            self.assertEqual(expected.read_text(encoding="utf-8"), content1)

            # Uninstall removes managed file and empty panemog directory.
            removed = uninstall_panemog_skill(home=home)
            self.assertEqual(removed, expected)
            self.assertFalse(expected.exists())
            self.assertFalse(expected.parent.exists())

            # Repeated uninstall is a clean no-op.
            self.assertIsNone(uninstall_panemog_skill(home=home))

    def test_preserves_non_managed_user_skill_on_uninstall_and_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            skill_path = home / SKILL_REL_PATH
            skill_path.parent.mkdir(parents=True, exist_ok=True)
            custom_text = "---\nname: panemog\ndescription: Custom user skill\n---\nKeep me.\n"
            skill_path.write_text(custom_text, encoding="utf-8")

            # Uninstall must never remove a skill without the managed marker.
            self.assertIsNone(uninstall_panemog_skill(home=home))
            self.assertTrue(skill_path.is_file())
            self.assertEqual(skill_path.read_text(encoding="utf-8"), custom_text)

            # Install without force also preserves user skill.
            install_panemog_skill(home=home)
            self.assertEqual(skill_path.read_text(encoding="utf-8"), custom_text)

            # Force overwrite replaces with managed skill, then uninstall removes it.
            install_panemog_skill(home=home, force=True)
            self.assertIn(SKILL_MARKER, skill_path.read_text(encoding="utf-8"))
            self.assertEqual(uninstall_panemog_skill(home=home), skill_path)
            self.assertFalse(skill_path.exists())

    def test_mirror_skill_dirs_install_and_selective_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            mirror_dir = Path(".codex") / "skills" / "panemog"
            custom_mirror = home / mirror_dir / "SKILL.md"
            custom_mirror.parent.mkdir(parents=True, exist_ok=True)
            custom_mirror.write_text("user-authored codex skill\n", encoding="utf-8")

            with mock.patch(
                "panemog.agent_context._SKILL_DIRS",
                (Path(".agents") / "skills" / "panemog", mirror_dir),
            ):
                primary = install_panemog_skill(home=home)
                self.assertTrue(primary.is_file())
                self.assertEqual(
                    custom_mirror.read_text(encoding="utf-8"),
                    "user-authored codex skill\n",
                )
                removed = uninstall_panemog_skill(home=home)
                self.assertEqual(removed, primary)
                self.assertFalse(primary.exists())
                self.assertTrue(custom_mirror.is_file())


class CheatSheetTests(unittest.TestCase):
    def test_text_cheat_sheet_contains_all_groups_and_commands(self) -> None:
        text = render_agent_cheat_sheet(session="demo", pane_id="9", as_json=False)
        self.assertIn("session=demo", text)
        self.assertIn("pane=9", text)
        for group in EXPECTED_GROUPS:
            self.assertIn(group, text)
        for cmd in EXPECTED_COMMANDS:
            self.assertRegex(text, rf"\bmog {cmd}\b")

    def test_json_cheat_sheet_contains_all_groups_and_commands(self) -> None:
        raw = render_agent_cheat_sheet(session="alpha", pane_id="2", as_json=True)
        data = json.loads(raw)
        self.assertEqual(data["tool"], "mog")
        self.assertEqual(data["session"], "alpha")
        self.assertEqual(data["pane_id"], "2")
        self.assertEqual(data["help_command"], "mog help --agent")

        group_names = [g["name"] for g in data["groups"]]
        self.assertEqual(tuple(group_names), EXPECTED_GROUPS)

        seen_cmds = {
            cmd["name"]: cmd
            for group in data["groups"]
            for cmd in group["commands"]
        }
        for cmd_name in EXPECTED_COMMANDS:
            self.assertIn(cmd_name, seen_cmds)
            self.assertTrue(seen_cmds[cmd_name]["usage"].startswith(f"mog {cmd_name}"))
            self.assertTrue(seen_cmds[cmd_name]["summary"])

    def test_cmd_help_agent_outputs_text_and_json(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cmd_help_agent(argparse.Namespace(json=False, session="s", pane="4"))
        self.assertEqual(rc, 0)
        self.assertIn("Inspect & Triage", out.getvalue())

        out_json = io.StringIO()
        with redirect_stdout(out_json):
            rc2 = cmd_help_agent(argparse.Namespace(json=True, session="s", pane="4"))
        self.assertEqual(rc2, 0)
        parsed = json.loads(out_json.getvalue())
        self.assertEqual(parsed["session"], "s")
        self.assertEqual(parsed["pane_id"], "4")


class ContextInjectCliTests(unittest.TestCase):
    def test_status_does_not_create_missing_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            cfg_file = Path(tmp) / "missing" / "config.toml"
            out = io.StringIO()
            with (
                mock.patch("pathlib.Path.home", return_value=home),
                mock.patch.dict(os.environ, {}, clear=False),
                redirect_stdout(out),
            ):
                os.environ.pop("PANEMOG_AGENT_CONTEXT", None)
                rc = cmd_context_inject(
                    argparse.Namespace(action="status", config=str(cfg_file), json=True)
                )
            self.assertEqual(rc, 0)
            self.assertFalse(cfg_file.exists())
            data = json.loads(out.getvalue())
            self.assertTrue(data["ok"])
            self.assertTrue(data["enabled"])
            self.assertTrue(data["config_enabled"])
            self.assertFalse(data["skill_installed"])

    def test_on_off_with_default_config_toml_preserves_multiline_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            cfg_file = Path(tmp) / "config.toml"
            cfg_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")

            with (
                mock.patch("pathlib.Path.home", return_value=home),
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("PANEMOG_AGENT_CONTEXT", None)

                out_off = io.StringIO()
                with redirect_stdout(out_off):
                    rc_off = cmd_context_inject(
                        argparse.Namespace(action="off", config=str(cfg_file), json=True)
                    )
                self.assertEqual(rc_off, 0)
                data_off = json.loads(out_off.getvalue())
                self.assertFalse(data_off["enabled"])
                self.assertFalse(data_off["config_enabled"])

                # Verify valid TOML and preserved grid/summarizer sections.
                parsed = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertIs(parsed["grid"]["inject_agent_context"], False)
                self.assertEqual(
                    parsed["grid"]["rows"],
                    [["agy", "agy", "agy"], ["claude", "claude", "claude"]],
                )
                self.assertEqual(parsed["summarizer"]["max_words"], 3)

                loaded = load_config(cfg_file)
                self.assertFalse(is_context_injection_enabled(loaded, env={}))

                # Toggle back on in-place.
                out_on = io.StringIO()
                with redirect_stdout(out_on):
                    rc_on = cmd_context_inject(
                        argparse.Namespace(action="on", config=str(cfg_file), json=True)
                    )
                self.assertEqual(rc_on, 0)
                data_on = json.loads(out_on.getvalue())
                self.assertTrue(data_on["enabled"])
                self.assertTrue(data_on["config_enabled"])
                parsed_on = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertIs(parsed_on["grid"]["inject_agent_context"], True)

    def test_set_inject_agent_context_handles_missing_file_missing_grid_and_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Missing file creates minimal valid [grid] table.
            missing = Path(tmp) / "sub" / "config.toml"
            set_inject_agent_context(missing, False)
            self.assertEqual(
                tomllib.loads(missing.read_text(encoding="utf-8")),
                {"grid": {"inject_agent_context": False}},
            )

            # 2. Existing config without [grid] appends cleanly.
            no_grid = Path(tmp) / "no_grid.toml"
            no_grid.write_text("[status]\nworking_glyph = \"*\"\n", encoding="utf-8")
            set_inject_agent_context(no_grid, True)
            parsed = tomllib.loads(no_grid.read_text(encoding="utf-8"))
            self.assertEqual(parsed["status"]["working_glyph"], "*")
            self.assertIs(parsed["grid"]["inject_agent_context"], True)

            # 3. Inline comment on inject_agent_context is preserved.
            commented = Path(tmp) / "commented.toml"
            commented.write_text(
                '[grid]\nsession = "x"\ninject_agent_context = false  # keep comment\n',
                encoding="utf-8",
            )
            set_inject_agent_context(commented, True)
            text = commented.read_text(encoding="utf-8")
            self.assertIn("inject_agent_context = true  # keep comment", text)
            self.assertIs(tomllib.loads(text)["grid"]["inject_agent_context"], True)

            # 4. Same key in another section is untouched; [grid] gets its own key.
            scoped = Path(tmp) / "scoped.toml"
            scoped.write_text(
                '[other]\ninject_agent_context = false\n\n[grid]\nsession = "s"\n',
                encoding="utf-8",
            )
            set_inject_agent_context(scoped, True)
            parsed_scoped = tomllib.loads(scoped.read_text(encoding="utf-8"))
            self.assertIs(parsed_scoped["other"]["inject_agent_context"], False)
            self.assertIs(parsed_scoped["grid"]["inject_agent_context"], True)

    def test_text_output_and_preserved_unmanaged_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            skill_path = home / SKILL_REL_PATH
            skill_path.parent.mkdir(parents=True, exist_ok=True)
            skill_path.write_text("custom skill\n", encoding="utf-8")
            cfg_file = Path(tmp) / "config.toml"

            with (
                mock.patch("pathlib.Path.home", return_value=home),
                mock.patch.dict(os.environ, {"PANEMOG_AGENT_CONTEXT": "0"}, clear=False),
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cmd_context_inject(
                        argparse.Namespace(
                            action="on",
                            skill=True,
                            config=str(cfg_file),
                            json=False,
                        )
                    )
                self.assertEqual(rc, 0)
                rendered = out.getvalue()
                self.assertIn("Agent context injection: off", rendered)
                self.assertIn("inject_agent_context=true", rendered)
                self.assertIn("PANEMOG_AGENT_CONTEXT: '0'", rendered)
                self.assertIn("unmanaged user skill", rendered)
                self.assertIn("preserved", rendered)

    def test_skill_flags_and_error_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            cfg_file = Path(tmp) / "config.toml"

            with (
                mock.patch("pathlib.Path.home", return_value=home),
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("PANEMOG_AGENT_CONTEXT", None)

                out1 = io.StringIO()
                with redirect_stdout(out1):
                    rc1 = cmd_context_inject(
                        argparse.Namespace(
                            action="on",
                            skill=True,
                            config=str(cfg_file),
                            json=True,
                        )
                    )
                self.assertEqual(rc1, 0)
                d1 = json.loads(out1.getvalue())
                self.assertEqual(d1["skill_action"], "installed")
                self.assertTrue(d1["skill_installed"])
                self.assertTrue(d1["skill_managed"])
                self.assertTrue((home / SKILL_REL_PATH).is_file())

                out2 = io.StringIO()
                with redirect_stdout(out2):
                    rc2 = cmd_context_inject(
                        argparse.Namespace(
                            action="off",
                            uninstall_skill=True,
                            config=str(cfg_file),
                            json=True,
                        )
                    )
                self.assertEqual(rc2, 0)
                d2 = json.loads(out2.getvalue())
                self.assertEqual(d2["skill_action"], "removed")
                self.assertFalse(d2["skill_installed"])
                self.assertFalse((home / SKILL_REL_PATH).exists())

                # Conflicting skill flags return exit 2.
                err = io.StringIO()
                with redirect_stderr(err):
                    rc_err = cmd_context_inject(
                        argparse.Namespace(
                            action="status",
                            skill=True,
                            uninstall_skill=True,
                            config=str(cfg_file),
                        )
                    )
                self.assertEqual(rc_err, 2)

                # Invalid action returns exit 2.
                err2 = io.StringIO()
                with redirect_stderr(err2):
                    rc_bad = cmd_context_inject(
                        argparse.Namespace(action="bogus", config=str(cfg_file))
                    )
                self.assertEqual(rc_bad, 2)

                # Corrupt TOML fails safely without overwriting file.
                corrupt = Path(tmp) / "corrupt.toml"
                corrupt.write_text("[grid\nbad = \n", encoding="utf-8")
                out_bad = io.StringIO()
                with redirect_stdout(out_bad):
                    rc_corrupt = cmd_context_inject(
                        argparse.Namespace(action="off", config=str(corrupt), json=True)
                    )
                self.assertEqual(rc_corrupt, 1)
                self.assertFalse(json.loads(out_bad.getvalue())["ok"])
                self.assertEqual(corrupt.read_text(encoding="utf-8"), "[grid\nbad = \n")


if __name__ == "__main__":
    unittest.main()
