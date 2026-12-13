"""Tests for Panemog Divergence engine: persistence, parsing, forking, splitting, pruning, crowning."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from panemog.cli import main
from panemog.cli_parser import build_parser
from panemog.config import load_config
from panemog.divergence import (
    DEFAULT_MAX_BRANCHES,
    DEFAULT_MAX_DEPTH,
    DEFAULT_MAX_LIVE,
    active_node_count,
    build_fork_command,
    build_transcript_handoff_seed,
    child_node_id,
    crown_branch,
    descendant_ids,
    execute_split,
    format_branch_pane_title,
    generate_diverge_layout_kdl,
    get_claude_divergence_context,
    handle_divergence_stop,
    has_active_divergence,
    lineage_path,
    load_run,
    maybe_notify_divergence_stop,
    merge_branches,
    node_depth,
    parse_divergence_block,
    prune_branch,
    read_latest_assistant_text,
    resolve_panemog_argv,
    save_run,
    steer_pending_split,
    stop_divergence_run,
    toggle_pause_branch,
)
from panemog.hooks import handle_agy_hook


def _sample_run(run_id: str = "run-test-1", *, auto_fork: bool = True, mode: str = "idea") -> dict:
    return {
        "run_id": run_id,
        "session": "diverge",
        "mode": mode,
        "auto_fork": auto_fork,
        "max_branches": DEFAULT_MAX_BRANCHES,
        "max_depth": 7,
        "panes_per_tab": 6,
        "root_agent": "claude",
        "root_cwd": "/tmp",
        "created_at": 1000.0,
        "ended_at": None,
        "crowned_node_id": "",
        "nodes": {
            "root": {
                "node_id": "root",
                "parent_id": None,
                "choice_slot": None,
                "title": "Root exploration",
                "question": "",
                "prompt": "Explore caching options",
                "snippet": "",
                "pane_id": "terminal_1",
                "tab_name": "live-1",
                "tab_index": 1,
                "agent": "claude",
                "harness_session_id": "sid-root",
                "cwd": "/tmp",
                "worktree_path": "",
                "worktree_branch": "",
                "status": "active",
                "created_at": 1000.0,
                "ended_at": None,
                "turn_count": 0,
                "prune_reason": "",
                "pending_split": None,
                "split_fingerprints": [],
            }
        },
    }


class DivergenceCoreTests(unittest.TestCase):
    def test_lineage_helpers(self) -> None:
        self.assertEqual(child_node_id("root", "A"), "A")
        self.assertEqual(child_node_id("AB", "B"), "ABB")
        self.assertEqual(node_depth("root"), 0)
        self.assertEqual(node_depth("A"), 1)
        self.assertEqual(node_depth("ABB"), 3)
        with self.assertRaises(ValueError):
            child_node_id("root", "C")

        nodes = {
            "root": {"parent_id": None},
            "A": {"parent_id": "root"},
            "B": {"parent_id": "root"},
            "AB": {"parent_id": "A"},
        }
        self.assertEqual(lineage_path(nodes, "AB"), ["root", "A", "AB"])
        self.assertEqual(descendant_ids(nodes, "root"), ["A", "B", "AB"])

    def test_format_branch_pane_title(self) -> None:
        self.assertTrue(format_branch_pane_title("AB", "SQLite cache", "active").startswith("[AB] "))
        self.assertTrue(format_branch_pane_title("AB", "SQLite cache", "crowned").startswith("[★AB] "))
        self.assertTrue(format_branch_pane_title("AB", "SQLite cache", "paused").startswith("[AB⏸] "))
        self.assertTrue(format_branch_pane_title("AB", "SQLite cache", "waiting_split").startswith("[AB⚡] "))

    def test_parse_divergence_block_clean_wrapped_and_invalid(self) -> None:
        clean = (
            "Thinking through options...\n\n"
            "```mog-diverge\n"
            '{"question": "Pick storage layer?", "A": {"title": "SQLite WAL", "prompt": "Implement SQLite WAL"}, '
            '"B": {"title": "Redis streams", "prompt": "Implement Redis streams"}}\n'
            "```\n"
        )
        parsed = parse_divergence_block(clean)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["question"], "Pick storage layer?")
        self.assertEqual(parsed["A"]["title"], "SQLite WAL")
        self.assertEqual(parsed["B"]["title"], "Redis streams")
        self.assertEqual(len(parsed["fingerprint"]), 12)

        # Simulated soft-wrapped terminal dump-screen text with ANSI codes
        wrapped = (
            "\x1b[32m```mog-diverge\n"
            '{"question": "Pick approach?", "A": {"title": "Option Alpha", "prompt": "Do\n'
            '  alpha cleanly"}, "B": {"title": "Option Beta", "prompt": "Do\n'
            '  beta cleanly"}}\n'
            "```\x1b[0m\n"
        )
        parsed_w = parse_divergence_block(wrapped)
        self.assertIsNotNone(parsed_w)
        assert parsed_w is not None
        self.assertEqual(parsed_w["A"]["title"], "Option Alpha")
        self.assertIn("alpha cleanly", parsed_w["A"]["prompt"])

        self.assertIsNone(parse_divergence_block("Just regular markdown\n```python\nx = 1\n```"))
        self.assertIsNone(parse_divergence_block("```mog-diverge\n{not json\n```"))

    def test_build_fork_command_all_harnesses(self) -> None:
        seed = "HANDOFF"
        d = "DIRECTIVE"
        cmd_cc = build_fork_command("claude", parent_session_id="sid-1", b_prompt="Go B", directive=d, handoff_seed=seed)
        self.assertIn("--resume", cmd_cc)
        self.assertIn("sid-1", cmd_cc)
        self.assertIn("--fork-session", cmd_cc)
        self.assertIn("--append-system-prompt", cmd_cc)

        cmd_cdx = build_fork_command("codex", parent_session_id="sid-2", b_prompt="Go B", directive=d, handoff_seed=seed)
        self.assertEqual(cmd_cdx[:3], ["codex", "fork", "sid-2"])

        cmd_oc = build_fork_command("opencode", parent_session_id="sid-3", b_prompt="Go B", directive=d, handoff_seed=seed)
        self.assertEqual(cmd_oc[:4], ["opencode", "-s", "sid-3", "--fork"])

        cmd_grk = build_fork_command("grok", parent_session_id="", b_prompt="Go B", directive=d, handoff_seed=seed)
        self.assertIn("--fork-session", cmd_grk)

        cmd_agy = build_fork_command("agy", parent_session_id="conv-1", b_prompt="Go B", directive=d, handoff_seed=seed)
        self.assertEqual(cmd_agy, ["agy", "-i", seed])

        cmd_cur = build_fork_command("cursor", parent_session_id="", b_prompt="Go B", directive=d, handoff_seed=seed)
        self.assertEqual(cmd_cur[1], seed)

    def test_build_transcript_handoff_seed_bounded(self) -> None:
        run = _sample_run()
        seed = build_transcript_handoff_seed(
            "agy",
            run,
            run["nodes"]["root"],
            {"title": "Redis cache", "prompt": "Try Redis", "question": "SQLite vs Redis?"},
            parent_excerpt="x " * 2000,
            max_chars=1200,
        )
        self.assertLessEqual(len(seed), 1200)
        self.assertIn("Your Path B Assignment (Redis cache)", seed)

    def test_split_overflow_prune_pause_and_crown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_DIVERGENCE_DIR": tmp, "PANEMOG_NO_OPEN": "1"}):
                run = _sample_run()
                save_run(run)
                self.assertTrue(has_active_divergence("diverge"))

                spawned_tabs: list[str] = []
                spawned_panes: list[str] = []
                closed_panes: list[str] = []
                next_id = [10]

                def _fake_pane(sess, cmd, **kwargs):
                    next_id[0] += 1
                    pid = f"terminal_{next_id[0]}"
                    spawned_panes.append(pid)
                    return True, pid

                def _fake_tab(sess, **kwargs):
                    next_id[0] += 1
                    pid = f"terminal_{next_id[0]}"
                    spawned_tabs.append(kwargs.get("name", ""))
                    return True, pid

                with (
                    mock.patch("panemog.divergence.rename_pane", return_value=True),
                    mock.patch("panemog.divergence.write_chars", return_value=True),
                    mock.patch("panemog.divergence.write_bytes", return_value=True),
                    mock.patch("panemog.divergence.go_to_tab_name", return_value=True),
                    mock.patch("panemog.divergence.focus_pane_id", return_value=True),
                    mock.patch("panemog.divergence.list_tabs", return_value=[]),
                    mock.patch("panemog.divergence.list_panes", return_value=[]),
                    mock.patch("panemog.divergence.load_pane_state", return_value={"session_id": "sid-root"}),
                ):
                    proposal = parse_divergence_block(
                        '```mog-diverge\n{"question":"Q?","A":{"title":"Alpha","prompt":"Do A"},"B":{"title":"Beta","prompt":"Do B"}}\n```'
                    )
                    res = execute_split(
                        run["run_id"],
                        "root",
                        proposal=proposal,
                        pane_spawner=_fake_pane,
                        tab_spawner=_fake_tab,
                        balancer=lambda *_: None,
                    )
                    self.assertTrue(res["split"])
                    self.assertEqual(res["child_a"], "A")
                    self.assertEqual(res["child_b"], "B")
                    self.assertEqual(len(spawned_panes), 1)

                    # Pause / unpause
                    st1 = toggle_pause_branch(run["run_id"], "A")
                    self.assertEqual(st1, "paused")
                    st2 = toggle_pause_branch(run["run_id"], "A")
                    self.assertEqual(st2, "active")

                    # Simulate filling live-1 to 6 panes and verify overflow creates live-2
                    def _fill_tab(r: dict) -> None:
                        for i in range(4):
                            nid = f"B{'A' * (i + 1)}"
                            r["nodes"][nid] = {
                                "node_id": nid,
                                "parent_id": "B",
                                "choice_slot": "A",
                                "title": f"Extra {i}",
                                "prompt": "p",
                                "pane_id": f"terminal_{50 + i}",
                                "tab_name": "live-1",
                                "tab_index": 1,
                                "agent": "claude",
                                "status": "active",
                            }

                    from panemog.divergence import update_run

                    update_run(run["run_id"], _fill_tab)
                    prop2 = parse_divergence_block(
                        '```mog-diverge\n{"question":"Q2?","A":{"title":"A2","prompt":"Do A2"},"B":{"title":"B2","prompt":"Do B2"}}\n```'
                    )
                    res2 = execute_split(
                        run["run_id"],
                        "A",
                        proposal=prop2,
                        pane_spawner=_fake_pane,
                        tab_spawner=_fake_tab,
                        balancer=lambda *_: None,
                    )
                    self.assertEqual(res2["tab_name"], "live-2")
                    self.assertEqual(spawned_tabs, ["live-2"])

                    # Prune AA soft-preserves record in JSON
                    pruned = prune_branch(
                        run["run_id"],
                        "AA",
                        pane_closer=lambda s, p: closed_panes.append(p) or True,
                    )
                    self.assertEqual(pruned, ["AA"])
                    after_prune = load_run(run["run_id"])
                    self.assertIn("AA", after_prune["nodes"])
                    self.assertEqual(after_prune["nodes"]["AA"]["status"], "pruned")

                    # Crown AB closes losing live panes & emits SVG + PNG
                    crown_res = crown_branch(
                        run["run_id"],
                        "AB",
                        close_losers=True,
                        open_graphic=False,
                        pane_closer=lambda s, p: closed_panes.append(p) or True,
                    )
                    self.assertGreater(crown_res["closed_losers"], 0)
                    self.assertTrue(Path(crown_res["rendered"]["svg_path"]).is_file())
                    self.assertTrue(Path(crown_res["rendered"]["png_path"]).is_file())
                    self.assertFalse(has_active_divergence("diverge"))

    def test_code_mode_worktree_isolation_and_stop_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
            (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            # Dirty edit should propagate into Branch B worktree
            (repo / "app.py").write_text("print('v2-dirty')\n", encoding="utf-8")

            div_dir = Path(tmp) / "divdata"
            with mock.patch.dict(os.environ, {"PANEMOG_DIVERGENCE_DIR": str(div_dir)}):
                run = _sample_run("run-code-1", auto_fork=True, mode="code")
                run["root_cwd"] = str(repo)
                run["nodes"]["root"]["cwd"] = str(repo)
                save_run(run)

                ctx = get_claude_divergence_context("diverge", "terminal_1")
                self.assertIn("mog-diverge", ctx)

                with (
                    mock.patch("panemog.divergence.rename_pane", return_value=True),
                    mock.patch("panemog.divergence.write_chars", return_value=True),
                    mock.patch("panemog.divergence.write_bytes", return_value=True),
                    mock.patch("panemog.divergence.go_to_tab_name", return_value=True),
                    mock.patch("panemog.divergence.list_tabs", return_value=[]),
                    mock.patch("panemog.divergence.list_panes", return_value=[]),
                    mock.patch("panemog.divergence.new_pane", return_value=(True, "terminal_99")),
                    mock.patch("panemog.divergence._balance_tab"),
                    mock.patch("panemog.divergence.load_pane_state", return_value={"session_id": "sid-root"}),
                ):
                    stop_res = handle_divergence_stop(
                        "diverge",
                        "terminal_1",
                        assistant_text=(
                            "Summary line.\n"
                            "```mog-diverge\n"
                            '{"question":"Refactor?","A":{"title":"Keep simple","prompt":"Do A"},"B":{"title":"Extract module","prompt":"Do B"}}\n'
                            "```"
                        ),
                    )
                    self.assertIsNotNone(stop_res)
                    assert stop_res is not None
                    self.assertEqual(stop_res["child_b"], "B")
                    updated = load_run("run-code-1")
                    wt_path = Path(updated["nodes"]["B"]["worktree_path"])
                    self.assertTrue(wt_path.is_dir())
                    self.assertIn("v2-dirty", (wt_path / "app.py").read_text(encoding="utf-8"))
                    self.assertGreaterEqual(active_node_count(updated), 2)

    def test_generate_layout_and_cli_dry_run(self) -> None:
        kdl = generate_diverge_layout_kdl("diverge", "run-abc", "agy", "/tmp", "/usr/local/bin/mog")
        self.assertIn('tab name="live-1" focus=true', kdl)
        self.assertIn('tab name="tree"', kdl)
        self.assertIn('"_root"', kdl)
        self.assertIn('"zoom"', kdl)

        buf = io.StringIO()
        with mock.patch("panemog.cli._resolve_panemog_bin", return_value="/usr/local/bin/mog"), redirect_stdout(buf):
            rc = main(["diverge", "start", "agy", "Design cache", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn('tab name="live-1" focus=true', buf.getvalue())
        self.assertIn('tab name="tree"', buf.getvalue())
        self.assertIn("mousebinds {", kdl)
        self.assertIn('bind "Left" on="frame" { FocusPane; }', kdl)
        self.assertIn('bind "Ctrl Left" on="frame" { Ignore; }', kdl)

        kdl_drag = generate_diverge_layout_kdl(
            "diverge",
            "run-abc",
            "agy",
            "/tmp",
            "/usr/local/bin/mog",
            cfg={"mouse": {"drag_resize": True}},
        )
        self.assertNotIn("mousebinds", kdl_drag)

    def test_resolve_panemog_argv_and_agy_stop_hook_camel_case_transcript(self) -> None:
        resolved = resolve_panemog_argv("/nonexistent/__main__.py", "diverge", "_on-stop")
        self.assertFalse(resolved[0].endswith("__main__.py"))
        self.assertTrue(
            os.access(resolved[0], os.X_OK) or (len(resolved) >= 3 and resolved[1:3] == ["-m", "panemog"])
        )
        self.assertEqual(resolved[-2:], ["diverge", "_on-stop"])

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_DIVERGENCE_DIR": tmp}):
                run = _sample_run("run-agy-stop")
                save_run(run)
                with mock.patch("panemog.divergence.subprocess.Popen") as mock_popen:
                    ok = maybe_notify_divergence_stop(
                        "diverge",
                        "0",
                        "/nonexistent/__main__.py",
                        {"transcriptPath": "/tmp/agy_transcript.jsonl"},
                    )
                self.assertTrue(ok)
                mock_popen.assert_called_once()
                spawned_cmd = mock_popen.call_args.args[0]
                self.assertFalse(spawned_cmd[0].endswith("__main__.py"))
                self.assertIn("--transcript", spawned_cmd)
                self.assertIn("/tmp/agy_transcript.jsonl", spawned_cmd)

    def test_read_agy_planner_response_transcript_and_auto_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "transcript.jsonl"
            records = [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": "Design caching architecture",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "content": (
                        "Evaluated storage approaches.\n\n"
                        "```mog-diverge\n"
                        '{"question": "Pick storage engine?", '
                        '"A": {"title": "SQLite WAL", "prompt": "Implement SQLite WAL"}, '
                        '"B": {"title": "LMDB Zero-Copy", "prompt": "Implement LMDB"}}\n'
                        "```\n"
                    ),
                },
            ]
            tpath.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            text = read_latest_assistant_text(
                "agy",
                session="diverge",
                pane_id="0",
                transcript_path=str(tpath),
            )
            self.assertIn("Evaluated storage approaches.", text)
            parsed = parse_divergence_block(text)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["question"], "Pick storage engine?")
            self.assertEqual(parsed["A"]["title"], "SQLite WAL")
            self.assertEqual(parsed["B"]["title"], "LMDB Zero-Copy")

    def test_agy_pre_invocation_injects_divergence_directive_only_on_inv0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            div_dir = Path(tmp) / "div"
            st_dir = Path(tmp) / "state"
            with mock.patch.dict(
                os.environ,
                {
                    "PANEMOG_DIVERGENCE_DIR": str(div_dir),
                    "PANEMOG_STATE_DIR": str(st_dir),
                    "PANEMOG_NO_WATCHER": "1",
                    "PANEMOG_SOUND": "0",
                },
            ):
                cfg = load_config()
                run = _sample_run("run-agy-hook")
                run["root_agent"] = "agy"
                run["nodes"]["root"]["agent"] = "agy"
                run["nodes"]["root"]["pane_id"] = "0"
                save_run(run)

                with mock.patch("panemog.hooks.apply_pane_appearance"):
                    resp0 = handle_agy_hook(
                        {
                            "hookEventName": "PreInvocation",
                            "invocationNum": 0,
                            "conversationId": "conv-1",
                            "lastUserInput": "Explore architecture options",
                        },
                        "diverge",
                        "0",
                        cfg,
                        "/usr/local/bin/mog",
                    )
                    self.assertIsNotNone(resp0)
                    assert resp0 is not None
                    msg = resp0["injectSteps"][0]["systemMessage"]["systemMessage"]
                    self.assertIn("mog-diverge", msg)

                    # Tool follow-up invocations inside the same turn must not duplicate injection.
                    resp1 = handle_agy_hook(
                        {
                            "hookEventName": "PreInvocation",
                            "invocationNum": 1,
                            "conversationId": "conv-1",
                        },
                        "diverge",
                        "0",
                        cfg,
                        "/usr/local/bin/mog",
                    )
                    self.assertIsNone(resp1)

                    # Non-divergence session must not inject anything.
                    resp_other = handle_agy_hook(
                        {
                            "hookEventName": "PreInvocation",
                            "invocationNum": 0,
                            "conversationId": "conv-2",
                            "lastUserInput": "Normal chat",
                        },
                        "normal-sess",
                        "0",
                        cfg,
                        "/usr/local/bin/mog",
                    )
                    self.assertIsNone(resp_other)

    def test_gated_default_max_live_cap_and_stop_killswitch(self) -> None:
        self.assertEqual(DEFAULT_MAX_DEPTH, 3)
        self.assertEqual(DEFAULT_MAX_LIVE, 6)

        parser = build_parser()
        start_defaults = parser.parse_args(["diverge", "start"])
        self.assertFalse(start_defaults.auto)
        self.assertEqual(start_defaults.max_depth, 3)
        self.assertEqual(start_defaults.max_live, 6)

        start_auto = parser.parse_args(["diverge", "start", "--auto", "--max-live", "4", "--max-depth", "5"])
        self.assertTrue(start_auto.auto)
        self.assertEqual(start_auto.max_live, 4)
        self.assertEqual(start_auto.max_depth, 5)

        prop_text = (
            "Analysis done.\n"
            "```mog-diverge\n"
            '{"question":"Pick engine?","A":{"title":"SQLite","prompt":"Do SQLite"},'
            '"B":{"title":"DuckDB","prompt":"Do DuckDB"}}\n'
            "```"
        )

        with tempfile.TemporaryDirectory() as tmp:
            div_dir = Path(tmp) / "div"
            st_dir = Path(tmp) / "state"
            with mock.patch.dict(
                os.environ,
                {
                    "PANEMOG_DIVERGENCE_DIR": str(div_dir),
                    "PANEMOG_STATE_DIR": str(st_dir),
                    "PANEMOG_NO_AUDIT": "1",
                },
            ):
                # 1) Gated default (auto_fork=False) queues waiting_split without spawning
                gated = _sample_run("run-gated", auto_fork=False)
                gated["max_depth"] = DEFAULT_MAX_DEPTH
                gated["max_live"] = DEFAULT_MAX_LIVE
                save_run(gated)
                with (
                    mock.patch("panemog.divergence.rename_pane", return_value=True),
                    mock.patch("panemog.divergence.load_pane_state", return_value={}),
                ):
                    res_gated = handle_divergence_stop(
                        "diverge",
                        "terminal_1",
                        assistant_text=prop_text,
                    )
                self.assertIsNotNone(res_gated)
                assert res_gated is not None
                self.assertEqual(res_gated["status"], "waiting_split")
                self.assertTrue(res_gated["proposal"])
                reloaded_gated = load_run("run-gated")
                self.assertIsNotNone(reloaded_gated["nodes"]["root"]["pending_split"])
                self.assertNotIn("B", reloaded_gated["nodes"])

                # 2) Auto-fork pauses when live_pane_nodes >= max_live; execute_split respects cap unless forced
                capped = _sample_run("run-capped", auto_fork=True)
                capped["session"] = "diverge-cap"
                capped["max_live"] = 2
                capped["nodes"]["root"]["status"] = "split"
                capped["nodes"]["root"]["pane_id"] = ""
                capped["nodes"]["A"] = {
                    "node_id": "A",
                    "parent_id": "root",
                    "choice_slot": "A",
                    "title": "Alpha",
                    "prompt": "Go A",
                    "pane_id": "terminal_2",
                    "tab_name": "live-1",
                    "tab_index": 1,
                    "agent": "claude",
                    "status": "active",
                }
                capped["nodes"]["B"] = {
                    "node_id": "B",
                    "parent_id": "root",
                    "choice_slot": "B",
                    "title": "Beta",
                    "prompt": "Go B",
                    "pane_id": "terminal_3",
                    "tab_name": "live-1",
                    "tab_index": 1,
                    "agent": "claude",
                    "status": "active",
                }
                save_run(capped)
                with (
                    mock.patch("panemog.divergence.rename_pane", return_value=True),
                    mock.patch("panemog.divergence.load_pane_state", return_value={}),
                ):
                    res_cap = handle_divergence_stop(
                        "diverge-cap",
                        "terminal_2",
                        assistant_text=prop_text,
                    )
                self.assertIsNotNone(res_cap)
                assert res_cap is not None
                self.assertEqual(res_cap["status"], "waiting_split")
                self.assertTrue(res_cap.get("live_cap_reached"))

                skip_res = execute_split("run-capped", "A", panemog_bin="mog")
                self.assertEqual(skip_res, {"skipped": "max_live=2"})

                # 3) Emergency killswitch stops run, kills session & processes, clears active pointer
                killed_sess: list[str] = []
                killed_procs: list[tuple[str, str, bool]] = []
                stop_res = stop_divergence_run(
                    stop_all=True,
                    session_deleter=lambda s: killed_sess.append(s) or True,
                    proc_killer=lambda rid, sess, g: killed_procs.append((rid, sess, g)) or 1,
                )
                self.assertEqual(sorted(stop_res["stopped_runs"]), ["run-capped", "run-gated"])
                self.assertEqual(sorted(killed_sess), ["diverge", "diverge-cap"])
                self.assertEqual(len(killed_procs), 2)
                self.assertFalse(has_active_divergence("diverge"))
                self.assertFalse(has_active_divergence("diverge-cap"))

    def test_steer_pending_split_and_merge_branches(self) -> None:
        parser = build_parser()
        st_args = parser.parse_args(
            ["diverge", "steer", "-n", "A", "--a", "Benchmark SQLite WAL", "--b", "Benchmark DuckDB", "--split"]
        )
        self.assertEqual(st_args.node, "A")
        self.assertTrue(st_args.split)

        mg_args = parser.parse_args(["diverge", "merge", "A", "B", "--title", "Unified Engine"])
        self.assertEqual((mg_args.node_a, mg_args.node_b, mg_args.title), ("A", "B", "Unified Engine"))

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PANEMOG_DIVERGENCE_DIR": tmp, "PANEMOG_NO_AUDIT": "1"}):
                run = _sample_run("run-steer-merge", auto_fork=False)
                save_run(run)

                prop = steer_pending_split(
                    "run-steer-merge",
                    "root",
                    prompt_a="Implement SQLite WAL connection pool",
                    prompt_b="Implement DuckDB columnar cache",
                    question="Which storage backend wins?",
                )
                self.assertEqual(prop["A"]["prompt"], "Implement SQLite WAL connection pool")
                self.assertEqual(prop["B"]["prompt"], "Implement DuckDB columnar cache")
                after_steer = load_run("run-steer-merge")
                self.assertEqual(after_steer["nodes"]["root"]["status"], "waiting_split")

                with (
                    mock.patch("panemog.divergence.rename_pane", return_value=True),
                    mock.patch("panemog.divergence.write_chars", return_value=True),
                    mock.patch("panemog.divergence.write_bytes", return_value=True),
                    mock.patch("panemog.divergence.go_to_tab_name", return_value=True),
                    mock.patch("panemog.divergence.list_tabs", return_value=[]),
                    mock.patch("panemog.divergence.list_panes", return_value=[]),
                    mock.patch("panemog.divergence.load_pane_state", return_value={"session_id": "sid-root"}),
                ):
                    split_res = execute_split(
                        "run-steer-merge",
                        "root",
                        pane_spawner=lambda *a, **kw: (True, "terminal_22"),
                        balancer=lambda *a: None,
                    )
                    self.assertTrue(split_res["split"])

                    mres = merge_branches(
                        "run-steer-merge",
                        "A",
                        "B",
                        title="Hybrid SQLite+DuckDB",
                        prompt="Combine OLTP writes with analytics",
                        pane_spawner=lambda *a, **kw: (True, "terminal_33"),
                        balancer=lambda *a: None,
                    )
                self.assertTrue(mres["merged"])
                self.assertEqual(mres["node_id"], "M1")
                self.assertEqual(mres["merged_from"], ["A", "B"])
                self.assertEqual(mres["pane_id"], "terminal_33")
                reloaded = load_run("run-steer-merge")
                mnode = reloaded["nodes"]["M1"]
                self.assertEqual(mnode["merged_from"], ["A", "B"])
                self.assertIn("Combine OLTP writes with analytics", mnode["prompt"])


if __name__ == "__main__":
    unittest.main()
