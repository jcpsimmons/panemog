import argparse
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from panemog.config import load_config
from panemog.state import save_pane_state
from panemog.templates import (
    capture_live_template,
    cmd_template,
    delete_template,
    launch_template,
    list_templates,
    load_template,
    render_template_kdl,
    sanitize_template_name,
    save_template,
    templates_dir,
)


def _init_git_repo(repo_dir: Path, branch: str = "master") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", branch, str(repo_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
        text=True,
    )
    (repo_dir / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo_dir), "add", "README.md"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "init"],
        check=True,
        capture_output=True,
        text=True,
    )


class TemplatesStorageTests(unittest.TestCase):
    def test_templates_dir_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "cfg" / "config.toml"
            custom_dir = Path(tmp) / "custom-templates"

            with patch.dict(
                os.environ,
                {"PANEMOG_CONFIG": str(cfg_file)},
                clear=False,
            ):
                os.environ.pop("PANEMOG_TEMPLATES_DIR", None)
                self.assertEqual(templates_dir(), cfg_file.parent / "templates")

                with patch.dict(os.environ, {"PANEMOG_TEMPLATES_DIR": str(custom_dir)}):
                    self.assertEqual(templates_dir(), custom_dir)

    def test_sanitize_template_name_and_traversal_containment(self) -> None:
        self.assertEqual(sanitize_template_name("fullstack"), "fullstack")
        self.assertEqual(sanitize_template_name("my_repo-01"), "my_repo-01")
        self.assertEqual(sanitize_template_name("my workspace/v1"), "my-workspace-v1")
        self.assertEqual(sanitize_template_name("../../etc/passwd"), "etc-passwd")

        for bad in ("", "   ", ".", "..", "...", "///", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    sanitize_template_name(bad)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "templates"
            outside_target = Path(tmp) / "escape.json"
            with patch.dict(os.environ, {"PANEMOG_TEMPLATES_DIR": str(tdir)}):
                saved = save_template("../escape", {"rows": [[{"agent": "agy", "cwd": tmp}]]})
                self.assertEqual(saved.resolve().parent, tdir.resolve())
                self.assertEqual(saved.name, "escape.json")
                self.assertFalse(outside_target.exists())

    def test_save_load_list_delete_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "templates"
            with patch.dict(os.environ, {"PANEMOG_TEMPLATES_DIR": str(tdir)}):
                self.assertEqual(list_templates(), [])
                self.assertFalse(delete_template("missing"))
                with self.assertRaises(FileNotFoundError):
                    load_template("missing")

                spec_b = {
                    "name": "beta",
                    "session": "beta-sess",
                    "rows": [
                        [
                            {"agent": "agy", "cwd": "/tmp/repo-b1", "branch": "master", "worktree": False, "title": "api"},
                        ]
                    ],
                }
                spec_a = {
                    "name": "alpha",
                    "session": "alpha-sess",
                    "rows": [
                        [
                            {"agent": "claude", "cwd": "/tmp/repo-a1", "branch": "feat/auth", "worktree": True, "title": "auth"},
                            {"agent": "codex", "cwd": "/tmp/repo-a2", "branch": "", "worktree": False, "title": "tests"},
                        ]
                    ],
                }

                path_b = save_template("beta", spec_b)
                path_a = save_template("alpha", spec_a)
                self.assertTrue(path_a.is_file())
                self.assertTrue(path_b.is_file())
                self.assertEqual([p.name for p in tdir.glob(".tmp-*")], [])

                loaded_a = load_template("alpha")
                self.assertEqual(loaded_a["name"], "alpha")
                self.assertEqual(loaded_a["session"], "alpha-sess")
                self.assertEqual(loaded_a["rows"], spec_a["rows"])

                # Corrupt and hidden files are ignored in list_templates
                (tdir / ".tmp-ignored.json").write_text("{}", encoding="utf-8")
                (tdir / "corrupt.json").write_text("{not-json", encoding="utf-8")

                listed = list_templates()
                self.assertEqual([item["name"] for item in listed], ["alpha", "beta"])

                with self.assertRaises(ValueError):
                    load_template("corrupt")

                # Overwrite existing template cleanly
                spec_a_v2 = dict(spec_a, session="alpha-v2")
                save_template("alpha", spec_a_v2)
                self.assertEqual(load_template("alpha")["session"], "alpha-v2")

                self.assertTrue(delete_template("alpha"))
                self.assertFalse(delete_template("alpha"))
                self.assertEqual([item["name"] for item in list_templates()], ["beta"])

    def test_atomic_save_failure_leaves_existing_template_intact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "templates"
            with patch.dict(os.environ, {"PANEMOG_TEMPLATES_DIR": str(tdir)}):
                original = {"name": "work", "rows": [[{"agent": "agy", "cwd": "/tmp/a"}]]}
                target = save_template("work", original)
                with patch("panemog.presets.os.replace", side_effect=OSError("disk full")):
                    with self.assertRaises(OSError):
                        save_template("work", {"name": "work", "rows": [[{"agent": "claude", "cwd": "/tmp/b"}]]})
                self.assertEqual(load_template("work")["rows"], original["rows"])
                self.assertEqual(list(tdir.glob(".tmp-*")), [])
                self.assertTrue(target.is_file())


class CaptureLiveTemplateTests(unittest.TestCase):
    def test_capture_groups_rows_reads_states_and_git_worktree_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_main = tmp_path / "repo-api"
            _init_git_repo(repo_main, branch="master")

            wt_dir = tmp_path / "repo-api-wt" / "feat-auth"
            wt_dir.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "-C", str(repo_main), "worktree", "add", "-b", "feat/auth", str(wt_dir)],
                check=True,
                capture_output=True,
                text=True,
            )

            non_git_dir = tmp_path / "notes"
            non_git_dir.mkdir()

            state_root = tmp_path / "state"
            cfg = load_config(Path("/nonexistent/panemog-config.toml"))

            panes = [
                # Ignored panes: plugin, floating, suppressed, other tab
                {"id": 90, "is_plugin": True, "is_floating": False, "is_suppressed": False, "pane_x": 0, "pane_y": 80, "tab_id": 1},
                {"id": 91, "is_plugin": False, "is_floating": True, "is_suppressed": False, "pane_x": 0, "pane_y": 0, "tab_id": 1},
                {"id": 92, "is_plugin": False, "is_floating": False, "is_suppressed": True, "pane_x": 0, "pane_y": 0, "tab_id": 1},
                {"id": 93, "is_plugin": False, "is_floating": False, "is_suppressed": False, "pane_x": 0, "pane_y": 0, "tab_id": 2},
                # Active tab (tab_id=1), out of order:
                # Row 1 (y=25): codex in non_git_dir from terminal_command
                {
                    "id": 4,
                    "is_plugin": False,
                    "is_floating": False,
                    "is_suppressed": False,
                    "pane_x": 0,
                    "pane_y": 25,
                    "title": "scratch notes",
                    "terminal_command": f"/usr/local/bin/mog _pane --agent codex --slot 3 --cwd {non_git_dir}",
                    "tab_id": 1,
                },
                # Row 0 (y=0), col 1 (x=80): claude in linked git worktree from saved state
                {
                    "id": 2,
                    "is_plugin": False,
                    "is_floating": False,
                    "is_suppressed": False,
                    "pane_x": 80,
                    "pane_y": 0,
                    "title": "fallback title",
                    "terminal_command": None,
                    "tab_id": 1,
                },
                # Row 0 (y=0), col 0 (x=0): agy in main repo from saved state + terminal_command
                {
                    "id": 1,
                    "is_plugin": False,
                    "is_floating": False,
                    "is_suppressed": False,
                    "pane_x": 0,
                    "pane_y": 0,
                    "title": "raw pane title",
                    "terminal_command": f"/usr/local/bin/mog _pane --agent agy --slot 1 --cwd {repo_main}",
                    "tab_id": 1,
                },
            ]

            with patch.dict(os.environ, {"PANEMOG_STATE_DIR": str(state_root)}):
                save_pane_state(
                    "multi",
                    "terminal_1",
                    {
                        "pane_id": "terminal_1",
                        "agent": "agy",
                        "cwd": str(repo_main),
                        "title": "api server",
                    },
                )
                save_pane_state(
                    "multi",
                    "2",
                    {
                        "pane_id": "2",
                        "agent": "claude",
                        "cwd": str(wt_dir),
                        "title": "oauth login",
                    },
                )
                with (
                    patch("panemog.templates.current_tab_info", return_value={"tab_id": 1}),
                    patch("panemog.templates.list_panes", return_value=panes),
                ):
                    spec = capture_live_template("multi", cfg, name="fullstack")

            self.assertEqual(spec["name"], "fullstack")
            self.assertEqual(spec["session"], "multi")
            self.assertEqual(len(spec["rows"]), 2)
            self.assertEqual(len(spec["rows"][0]), 2)
            self.assertEqual(len(spec["rows"][1]), 1)

            pane_1, pane_2 = spec["rows"][0]
            pane_3 = spec["rows"][1][0]

            self.assertEqual(pane_1["agent"], "agy")
            self.assertEqual(pane_1["cwd"], str(repo_main))
            self.assertEqual(pane_1["branch"], "master")
            self.assertFalse(pane_1["worktree"])
            self.assertEqual(pane_1["title"], "api server")

            self.assertEqual(pane_2["agent"], "claude")
            self.assertEqual(pane_2["cwd"], str(wt_dir))
            self.assertEqual(pane_2["branch"], "feat/auth")
            self.assertTrue(pane_2["worktree"])
            self.assertEqual(pane_2["title"], "oauth login")

            self.assertEqual(pane_3["agent"], "codex")
            self.assertEqual(pane_3["cwd"], str(non_git_dir))
            self.assertEqual(pane_3["branch"], "")
            self.assertFalse(pane_3["worktree"])
            self.assertEqual(pane_3["title"], "scratch notes")

    def test_capture_fallback_state_branch_worktree_and_direct_command(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        panes = [
            {
                "id": 7,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "pane_x": 0,
                "pane_y": 0,
                "terminal_command": "/opt/homebrew/bin/claude --resume",
                "cwd": "/nonexistent/repo-x",
                "tab_id": 0,
            }
        ]
        states = [
            {
                "pane_id": "terminal_7",
                "cwd": "/nonexistent/repo-x-wt",
                "branch": "feat/offline",
                "worktree": True,
                "title": "offline hint",
            }
        ]
        spec = capture_live_template("dev", cfg, name="offline", panes=panes, states=states)
        pane = spec["rows"][0][0]
        self.assertEqual(pane["agent"], "claude")
        self.assertEqual(pane["cwd"], "/nonexistent/repo-x-wt")
        self.assertEqual(pane["branch"], "feat/offline")
        self.assertTrue(pane["worktree"])
        self.assertEqual(pane["title"], "offline hint")


class RenderTemplateKdlTests(unittest.TestCase):
    def test_multi_cwd_kdl_generation_and_agent_specs(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        cfg["agents"]["reviewer"] = {
            "command": ["claude", "--review"],
            "args": [],
            "label": "rev",
            "emoji": "🟣",
            "ascii_badge": "REV",
        }
        spec = {
            "name": "multi",
            "session": "multi-sess",
            "frame_style": "titles",
            "compact_bar": True,
            "rows": [
                [
                    {"agent": "agy", "cwd": "/tmp/repo-alpha", "title": "backend"},
                    {"agent": "reviewer", "cwd": "/tmp/repo-beta", "title": "review"},
                ],
                [
                    {"agent": "codex", "cwd": "/tmp/repo-gamma", "title": ""},
                ],
            ],
        }
        kdl = render_template_kdl(
            spec,
            cfg,
            session_name="multi-sess",
            script_bin="/usr/local/bin/mog",
        )
        self.assertTrue(kdl.startswith("layout {"))
        self.assertIn("// session: multi-sess", kdl)
        self.assertIn('plugin location="compact-bar"', kdl)
        self.assertIn('split_direction="horizontal"', kdl)
        self.assertEqual(kdl.count('split_direction="vertical"'), 1)
        self.assertEqual(kdl.count('command="/usr/local/bin/mog"'), 3)
        self.assertIn('cwd "/tmp/repo-alpha"', kdl)
        self.assertIn('cwd "/tmp/repo-beta"', kdl)
        self.assertIn('cwd "/tmp/repo-gamma"', kdl)
        self.assertIn('name="🔵 backend"', kdl)
        self.assertIn('name="🟣 review"', kdl)
        self.assertIn('name="🟢 codex · 3"', kdl)
        self.assertIn('"--agent" "agy" "--slot" "1" "--cwd" "/tmp/repo-alpha" "--frame-style" "titles"', kdl)
        self.assertIn('"--agent" "reviewer" "--slot" "2" "--cwd" "/tmp/repo-beta"', kdl)
        self.assertIn('"--agent" "codex" "--slot" "3" "--cwd" "/tmp/repo-gamma"', kdl)
        self.assertEqual(kdl.count('"--frame-style"'), 1)

    def test_single_row_and_kdl_escaping(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        spec = {
            "name": "quoted",
            "compact_bar": False,
            "rows": [
                [
                    {
                        "agent": "agy",
                        "cwd": '/tmp/my "repo"\\sub',
                        "title": 'fix "quotes" & \\slash\nline',
                    }
                ]
            ],
        }
        kdl = render_template_kdl(
            spec,
            cfg,
            session_name="sess\ninjected",
            script_bin='/tmp/"bin"/mog',
        )
        self.assertNotIn("compact-bar", kdl)
        self.assertNotIn("split_direction", kdl)
        self.assertIn("// session: sess injected", kdl)
        self.assertIn('command="/tmp/\\"bin\\"/mog"', kdl)
        self.assertIn('cwd "/tmp/my \\"repo\\"\\\\sub"', kdl)
        self.assertIn('name="🔵 fix \\"quotes\\" & \\\\slash line"', kdl)
        self.assertIn('"--cwd" "/tmp/my \\"repo\\"\\\\sub"', kdl)

    def test_invalid_rows_raise_value_error(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        for bad_spec in ({"rows": []}, {"rows": [[]]}, {}):
            with self.subTest(bad_spec=bad_spec):
                with self.assertRaises(ValueError):
                    render_template_kdl(bad_spec, cfg, session_name="test")

    def test_mousebinds_disables_border_drag_by_default(self) -> None:
        cfg = load_config(Path("/nonexistent/panemog-config.toml"))
        spec = {"name": "drag-check", "rows": [["agy", "claude"]]}
        kdl = render_template_kdl(spec, cfg, session_name="drag-check", script_bin="/usr/local/bin/mog")
        self.assertIn("mousebinds {", kdl)
        self.assertIn('bind "Left" on="frame" { FocusPane; }', kdl)
        self.assertIn('bind "Ctrl Left" on="frame" { Ignore; }', kdl)

        cfg["mouse"]["drag_resize"] = True
        kdl_enabled = render_template_kdl(spec, cfg, session_name="drag-check", script_bin="/usr/local/bin/mog")
        self.assertNotIn("mousebinds", kdl_enabled)


class LaunchAndCliTests(unittest.TestCase):
    def test_launch_template_dry_run_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "templates"
            sdir = Path(tmp) / "state"
            cfg = load_config(Path("/nonexistent/panemog-config.toml"))
            with patch.dict(
                os.environ,
                {"PANEMOG_TEMPLATES_DIR": str(tdir), "PANEMOG_STATE_DIR": str(sdir)},
            ):
                err = io.StringIO()
                with redirect_stderr(err):
                    rc_missing = launch_template("missing", cfg, dry_run=True)
                self.assertEqual(rc_missing, 1)
                self.assertIn("not found", err.getvalue())

                save_template(
                    "stack",
                    {
                        "name": "stack",
                        "session": "stack-sess",
                        "rows": [
                            [
                                {"agent": "agy", "cwd": "/tmp/service-a", "title": "api"},
                                {"agent": "claude", "cwd": "/tmp/service-b", "title": "web"},
                            ]
                        ],
                    },
                )

                out = io.StringIO()
                with redirect_stdout(out):
                    rc = launch_template("stack", cfg, dry_run=True, script_bin="mog")
                self.assertEqual(rc, 0)
                rendered = out.getvalue()
                self.assertIn("layout {", rendered)
                self.assertIn("// session: stack-sess", rendered)
                self.assertIn('cwd "/tmp/service-a"', rendered)
                self.assertIn('cwd "/tmp/service-b"', rendered)
                self.assertIn("zellij --new-session-with-layout", rendered)
                self.assertIn("--session stack-sess", rendered)
                self.assertFalse((sdir / "layouts" / "stack-sess.kdl").exists())

    def test_launch_template_creates_new_and_attaches_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "templates"
            sdir = Path(tmp) / "state"
            cfg = load_config(Path("/nonexistent/panemog-config.toml"))
            with patch.dict(
                os.environ,
                {
                    "PANEMOG_TEMPLATES_DIR": str(tdir),
                    "PANEMOG_STATE_DIR": str(sdir),
                    "PANEMOG_NO_MOUSE_DAEMON": "1",
                    "PANEMOG_NO_SPLASH": "1",
                },
            ):
                save_template(
                    "stack",
                    {
                        "name": "stack",
                        "session": "stack-sess",
                        "rows": [[{"agent": "agy", "cwd": "/tmp/service-a"}]],
                    },
                )

                with (
                    patch("panemog.templates.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.templates.list_sessions", return_value=[]),
                    patch("panemog.templates.os.execvp") as mock_exec,
                ):
                    rc = launch_template("stack", cfg, script_bin="mog")
                self.assertEqual(rc, 0)
                expected_layout = sdir / "layouts" / "stack-sess.kdl"
                self.assertTrue(expected_layout.is_file())
                self.assertIn('cwd "/tmp/service-a"', expected_layout.read_text(encoding="utf-8"))
                mock_exec.assert_called_once_with(
                    "/usr/bin/zellij",
                    [
                        "/usr/bin/zellij",
                        "--new-session-with-layout",
                        str(expected_layout),
                        "--session",
                        "stack-sess",
                    ],
                )

                with (
                    patch("panemog.templates.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.templates.list_sessions", return_value=[("stack-sess", False)]),
                    patch("panemog.templates.os.execvp") as mock_attach,
                ):
                    rc_attach = launch_template("stack", cfg, script_bin="mog")
                self.assertEqual(rc_attach, 0)
                mock_attach.assert_called_once_with(
                    "/usr/bin/zellij",
                    ["/usr/bin/zellij", "attach", "stack-sess"],
                )

                # Already inside target session returns 1 without execvp
                with (
                    patch.dict(os.environ, {"ZELLIJ_SESSION_NAME": "stack-sess"}),
                    patch("panemog.templates.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.templates.list_sessions", return_value=[("stack-sess", False)]),
                    patch("panemog.templates.os.execvp") as mock_noop,
                    redirect_stderr(io.StringIO()) as inside_err,
                ):
                    rc_inside = launch_template("stack", cfg, script_bin="mog")
                self.assertEqual(rc_inside, 1)
                self.assertIn("Already inside", inside_err.getvalue())
                mock_noop.assert_not_called()

                # fresh=True kills active session, deletes it, and recreates
                with (
                    patch("panemog.templates.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.templates.list_sessions", return_value=[("stack-sess", False)]),
                    patch("panemog.templates.subprocess.run") as mock_kill,
                    patch("panemog.templates.delete_session") as mock_del,
                    patch("panemog.templates.os.execvp") as mock_fresh_exec,
                ):
                    rc_fresh = launch_template("stack", cfg, fresh=True, script_bin="mog")
                self.assertEqual(rc_fresh, 0)
                mock_kill.assert_called_once()
                mock_del.assert_called_once_with("stack-sess")
                mock_fresh_exec.assert_called_once()

                # new=True allocates next available session name
                with (
                    patch("panemog.templates.check_zellij", return_value=("/usr/bin/zellij", "0.45.1")),
                    patch("panemog.templates.list_sessions", return_value=[("stack-sess", False)]),
                    patch("panemog.templates.os.execvp") as mock_new_exec,
                ):
                    rc_new = launch_template("stack", cfg, new=True, script_bin="mog")
                self.assertEqual(rc_new, 0)
                self.assertEqual(mock_new_exec.call_args[0][1][-1], "stack-sess-2")

    def test_cmd_template_save_list_show_load_delete_with_json_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "templates"
            sdir = Path(tmp) / "state"
            cfg_file = Path(tmp) / "config.toml"
            cfg_file.write_text('[grid]\nsession = "work"\n', encoding="utf-8")

            panes = [
                {
                    "id": 1,
                    "is_plugin": False,
                    "is_floating": False,
                    "is_suppressed": False,
                    "pane_x": 0,
                    "pane_y": 0,
                    "title": "backend",
                    "terminal_command": "/usr/local/bin/mog _pane --agent agy --slot 1 --cwd /tmp/repo-a",
                    "tab_id": 0,
                },
                {
                    "id": 2,
                    "is_plugin": False,
                    "is_floating": False,
                    "is_suppressed": False,
                    "pane_x": 80,
                    "pane_y": 0,
                    "title": "frontend",
                    "terminal_command": "/usr/local/bin/mog _pane --agent claude --slot 2 --cwd /tmp/repo-b",
                    "tab_id": 0,
                },
            ]

            with patch.dict(
                os.environ,
                {"PANEMOG_TEMPLATES_DIR": str(tdir), "PANEMOG_STATE_DIR": str(sdir)},
            ):
                # Missing action returns usage error 2
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(cmd_template(argparse.Namespace()), 2)

                # Save --dry-run does not create file
                with (
                    patch("panemog.templates.current_tab_info", return_value={"tab_id": 0}),
                    patch("panemog.templates.list_panes", return_value=panes),
                ):
                    dry_save_out = io.StringIO()
                    with redirect_stdout(dry_save_out):
                        rc = cmd_template(
                            argparse.Namespace(
                                template_action="save",
                                name="multi",
                                session="work",
                                config=str(cfg_file),
                                dry_run=True,
                                json=True,
                            )
                        )
                    self.assertEqual(rc, 0)
                    dry_payload = json.loads(dry_save_out.getvalue())
                    self.assertTrue(dry_payload["dry_run"])
                    self.assertEqual(dry_payload["template"]["name"], "multi")
                    self.assertEqual(list_templates(), [])

                    # Real save --json
                    save_out = io.StringIO()
                    with redirect_stdout(save_out):
                        rc = cmd_template(
                            argparse.Namespace(
                                template_action="save",
                                name="multi",
                                session="work",
                                config=str(cfg_file),
                                dry_run=False,
                                json=True,
                            )
                        )
                    self.assertEqual(rc, 0)
                    saved_payload = json.loads(save_out.getvalue())
                    self.assertEqual(saved_payload["template"]["rows"][0][0]["cwd"], "/tmp/repo-a")
                    self.assertEqual(saved_payload["template"]["rows"][0][1]["cwd"], "/tmp/repo-b")

                # List table & JSON
                list_out = io.StringIO()
                with redirect_stdout(list_out):
                    rc = cmd_template(argparse.Namespace(template_action="list", config=str(cfg_file)))
                self.assertEqual(rc, 0)
                self.assertIn("multi", list_out.getvalue())
                self.assertIn("repo-a", list_out.getvalue())

                list_json_out = io.StringIO()
                with redirect_stdout(list_json_out):
                    rc = cmd_template(
                        argparse.Namespace(template_action="list", json=True, config=str(cfg_file))
                    )
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(list_json_out.getvalue())["templates"][0]["name"], "multi")

                # Show human & JSON
                show_out = io.StringIO()
                with redirect_stdout(show_out):
                    rc = cmd_template(
                        argparse.Namespace(template_action="show", name="multi", config=str(cfg_file))
                    )
                self.assertEqual(rc, 0)
                self.assertIn("Template: multi", show_out.getvalue())
                self.assertIn("/tmp/repo-a", show_out.getvalue())

                show_json_out = io.StringIO()
                with redirect_stdout(show_json_out):
                    rc = cmd_template(
                        argparse.Namespace(
                            template_action="show", name="multi", json=True, config=str(cfg_file)
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(show_json_out.getvalue())["name"], "multi")

                # Load --dry-run (KDL) & --json --dry-run
                load_dry_out = io.StringIO()
                with redirect_stdout(load_dry_out):
                    rc = cmd_template(
                        argparse.Namespace(
                            template_action="load",
                            name="multi",
                            session="custom-work",
                            dry_run=True,
                            config=str(cfg_file),
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertIn('cwd "/tmp/repo-a"', load_dry_out.getvalue())
                self.assertIn('cwd "/tmp/repo-b"', load_dry_out.getvalue())
                self.assertIn("--session custom-work", load_dry_out.getvalue())

                load_json_out = io.StringIO()
                with redirect_stdout(load_json_out):
                    rc = cmd_template(
                        argparse.Namespace(
                            template_action="load",
                            name="multi",
                            session="custom-work",
                            dry_run=True,
                            json=True,
                            config=str(cfg_file),
                        )
                    )
                self.assertEqual(rc, 0)
                load_payload = json.loads(load_json_out.getvalue())
                self.assertTrue(load_payload["dry_run"])
                self.assertEqual(load_payload["session"], "custom-work")
                self.assertIn('cwd "/tmp/repo-b"', load_payload["kdl"])

                # Delete --dry-run keeps file, then real delete removes it
                del_dry_out = io.StringIO()
                with redirect_stdout(del_dry_out):
                    rc = cmd_template(
                        argparse.Namespace(
                            template_action="delete",
                            name="multi",
                            dry_run=True,
                            config=str(cfg_file),
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertEqual(len(list_templates()), 1)

                del_out = io.StringIO()
                with redirect_stdout(del_out):
                    rc = cmd_template(
                        argparse.Namespace(
                            template_action="delete",
                            name="multi",
                            json=True,
                            config=str(cfg_file),
                        )
                    )
                self.assertEqual(rc, 0)
                self.assertTrue(json.loads(del_out.getvalue())["deleted"])
                self.assertEqual(list_templates(), [])


if __name__ == "__main__":
    unittest.main()
