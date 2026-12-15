"""Stream privacy (`mog redact`) for Divergence views and the CyberPet overlay."""

from __future__ import annotations

import io
import json
import os
import random
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

from panemog.cli import main
from panemog.divergence import (
    _shown_branch_title,
    crown_branch,
    load_run,
    mask_run_for_stream,
    save_run,
    stream_view_run,
)
from panemog.divergence_3d import render_3d_frame
from panemog.divergence_render import render_and_save_run, render_tree_ansi
from panemog.divergence_zoom import render_zoom_frame_lines
from panemog.pet_brain import build_pane_cities, format_pane_alert_label
from panemog.pet_quips import compose_window_quip, stream_safe_states
from panemog.redact import set_redacted

TITLE = "acme-merger-tax"
FOLDER = "/tmp/clientco-vault"
BRANCH = "feat/secret-deal"
PROMPT = "draft the zephyr layoff memo"
SNIPPET = "quarterly zephyr numbers look bad"
QUESTION = "Which zephyr vendor wins?"
SECRETS = (TITLE, "clientco-vault", BRANCH, "secret-deal", "zephyr")


def _run(run_id: str = "stream-run") -> dict:
    def node(nid: str, parent: str | None, slot: str | None, pane: str) -> dict:
        return {
            "node_id": nid,
            "parent_id": parent,
            "choice_slot": slot,
            "title": f"{TITLE} {nid}",
            "question": QUESTION,
            "prompt": PROMPT,
            "snippet": SNIPPET,
            "last_excerpt": SNIPPET,
            "parent_question": QUESTION,
            "parent_excerpt": SNIPPET,
            "pane_id": pane,
            "tab_name": "live-1",
            "tab_index": 1,
            "agent": "claude",
            "harness_session_id": "",
            "cwd": FOLDER,
            "worktree_path": FOLDER,
            "worktree_branch": BRANCH,
            "status": "active",
            "created_at": 1000.0,
            "ended_at": None,
            "turn_count": 2,
            "prune_reason": "",
            "lane": "main",
            "cluster_id": 0,
            "topic": "Zephyr Vendors",
            "lane_reason": f"About {TITLE}",
            "pending_split": {
                "question": QUESTION,
                "A": {"title": f"{TITLE} A", "prompt": PROMPT},
                "B": {"title": f"{TITLE} B", "prompt": PROMPT},
                "fingerprint": "abc",
            },
            "split_fingerprints": [],
        }

    return {
        "run_id": run_id,
        "session": "diverge",
        "mode": "idea",
        "auto_fork": False,
        "max_branches": 128,
        "max_depth": 3,
        "max_live": 6,
        "panes_per_tab": 6,
        "root_agent": "claude",
        "root_cwd": FOLDER,
        "created_at": 1000.0,
        "ended_at": None,
        "crowned_node_id": "",
        "topic_clusters": {"0": "Zephyr Vendors"},
        "nodes": {
            "root": node("root", None, None, "terminal_1"),
            "A": node("A", "root", "A", "terminal_2"),
            "B": node("B", "root", "B", "terminal_3"),
        },
    }


class StreamBase(unittest.TestCase):
    def setUp(self) -> None:
        self._stack = ExitStack()
        tmp = self._stack.enter_context(tempfile.TemporaryDirectory())
        self.tmp = Path(tmp)
        self._stack.enter_context(
            mock.patch.dict(os.environ, {"PANEMOG_STATE_DIR": tmp}, clear=False)
        )
        for key in ("PANEMOG_REDACT", "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID", "ZELLIJ"):
            os.environ.pop(key, None)

    def tearDown(self) -> None:
        self._stack.close()

    def redact(self, on: bool) -> None:
        os.environ["PANEMOG_REDACT"] = "1" if on else "0"

    def assertNoSecrets(self, text: str) -> None:
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def assertHasSecrets(self, text: str) -> None:
        self.assertIn(TITLE, text)


class DivergeStreamTests(StreamBase):
    def _cli(self, *argv: str) -> str:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(list(argv))
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def test_mask_keeps_ids_and_actions_fields(self) -> None:
        masked = mask_run_for_stream(_run())
        self.assertNoSecrets(json.dumps(masked))
        node = masked["nodes"]["A"]
        self.assertEqual(node["title"], "A · claude")
        self.assertEqual(node["snippet"], "hidden in stream mode")
        self.assertEqual(node["pane_id"], "terminal_2")
        self.assertEqual(node["status"], "active")
        self.assertEqual(node["pending_split"]["A"]["title"], "Path A")
        self.assertEqual(masked["topic_clusters"], {"0": "topic 0"})

    def test_status_text_and_json(self) -> None:
        save_run(_run())
        self.redact(True)
        text = self._cli("diverge", "status", "--session", "diverge")
        data = self._cli("diverge", "status", "--session", "diverge", "--json")
        self.assertNoSecrets(text + data)
        self.assertIn("A · claude", text)
        self.assertTrue(json.loads(data)["redacted"])

        self.redact(False)
        text = self._cli("diverge", "status", "--session", "diverge")
        data = self._cli("diverge", "status", "--session", "diverge", "--json")
        self.assertHasSecrets(text)
        self.assertIn(PROMPT, data)
        self.assertNotIn('"redacted"', data)

    def test_list_json(self) -> None:
        save_run(_run())
        self.redact(True)
        out = self._cli("diverge", "list", "--json")
        self.assertNoSecrets(out)
        self.assertTrue(json.loads(out)[0]["redacted"])
        self.redact(False)
        out = self._cli("diverge", "list", "--json")
        self.assertIn(PROMPT, out)
        self.assertNotIn('"redacted"', out)

    def test_graph_ansi_and_svg(self) -> None:
        save_run(_run())
        self.redact(True)
        out = self._cli("diverge", "graph", "--session", "diverge", "--no-color", "--format", "ansi")
        self.assertNoSecrets(out)
        out = self._cli("diverge", "graph", "--session", "diverge", "--format", "svg")
        svg_path = out.strip().split("SVG: ", 1)[1].splitlines()[0]
        self.assertNoSecrets(Path(svg_path).read_text(encoding="utf-8"))

        self.redact(False)
        out = self._cli("diverge", "graph", "--session", "diverge", "--format", "svg")
        svg_path = out.strip().split("SVG: ", 1)[1].splitlines()[0]
        self.assertIn("acme-merger", Path(svg_path).read_text(encoding="utf-8"))

    def test_steer_output_masked_but_saves_real_prompts(self) -> None:
        save_run(_run())
        self.redact(True)
        out = self._cli(
            "diverge", "steer", "--session", "diverge", "--node", "A",
            "--a", PROMPT, "--b", f"{PROMPT} two", "--json",
        )
        self.assertNoSecrets(out)
        saved = load_run("stream-run")["nodes"]["A"]["pending_split"]
        self.assertEqual(saved["A"]["prompt"], PROMPT)
        text = self._cli(
            "diverge", "steer", "--session", "diverge", "--node", "B",
            "--a", PROMPT, "--b", f"{PROMPT} two",
        )
        self.assertIn("A='Path A'", text)
        self.assertNoSecrets(text)

    def test_zoom_levels_and_3d_frame(self) -> None:
        run = _run()
        self.redact(True)
        _, view = stream_view_run(run, "diverge")
        texts: list[str] = []
        for level in (1, 2):
            lines, _ = render_zoom_frame_lines(view, level=level, width=120, height=40, selected_id="A")
            texts.append("\n".join(lines))
        lines, _, _ = render_3d_frame(view, width=120, height=36, selected_id="A", show_inspector=True)
        texts.append("\n".join("".join(row) if isinstance(row, list) else str(row) for row in lines))
        self.assertNoSecrets("\n".join(texts))
        self.assertIn("A · claude", texts[1])
        self.assertNoSecrets(render_tree_ansi(view, color=False))

        # Turning it off takes effect on the next frame without a restart.
        self.redact(False)
        _, view = stream_view_run(run, "diverge")
        lines, _ = render_zoom_frame_lines(view, level=2, width=120, height=40, selected_id="A")
        self.assertIn("acme-merger", "\n".join(lines))

    def test_session_toggle_reread(self) -> None:
        run = _run()
        self.assertFalse(stream_view_run(run, "diverge")[0])
        set_redacted(True, "diverge")
        self.assertTrue(stream_view_run(run, "diverge")[0])

    def test_crown_renders_masked_graph_and_closes_real_panes(self) -> None:
        save_run(_run())
        self.redact(True)
        closed: list[tuple[str, str]] = []
        renames: list[str] = []
        with (
            mock.patch("panemog.divergence.rename_pane", side_effect=lambda _s, _p, t: renames.append(t) or True),
            mock.patch("panemog.divergence.go_to_tab_name", return_value=True),
            mock.patch("panemog.divergence.focus_pane_id", return_value=True),
        ):
            res = crown_branch(
                "stream-run",
                "A",
                close_losers=True,
                open_graphic=False,
                pane_closer=lambda s, p: closed.append((s, p)) or True,
            )
        self.assertEqual(sorted(p for _, p in closed), ["terminal_1", "terminal_3"])
        self.assertEqual(renames, ["[★A] branch"])
        svg = Path(res["rendered"]["svg_path"]).read_text(encoding="utf-8")
        self.assertNoSecrets(svg)
        self.assertNoSecrets(res["rendered"]["ansi"])
        self.assertIn(TITLE, res["run"]["nodes"]["A"]["title"])

    def test_branch_pane_title(self) -> None:
        self.redact(True)
        self.assertEqual(_shown_branch_title("diverge", "AB", TITLE, "paused"), "[AB⏸] branch")
        self.redact(False)
        self.assertIn("acme", _shown_branch_title("diverge", "AB", TITLE))

    def test_render_and_save_real_run_unchanged_when_off(self) -> None:
        run = _run()
        self.redact(False)
        redacted, view = stream_view_run(run, "diverge")
        self.assertFalse(redacted)
        self.assertIs(view, run)
        self.assertIn(TITLE, render_and_save_run(view, fmt="ansi", color=False)["ansi"])


class PetStreamTests(StreamBase):
    def _states(self) -> dict:
        return {
            "1": {
                "pane_id": "1",
                "agent": "claude",
                "status": "working",
                "status_since": 0.0,
                "title": TITLE,
                "cwd": FOLDER,
                "history": [PROMPT],
            },
            "2": {
                "pane_id": "2",
                "agent": "codex",
                "status": "waiting",
                "title": TITLE,
                "cwd": FOLDER,
                "history": [PROMPT],
            },
        }

    def _quips(self, states: dict) -> str:
        out = []
        for seed in range(40):
            for mood in ("working", "alert", "celebrate", "idle"):
                out.append(
                    compose_window_quip(
                        states, mood=mood, rng=random.Random(seed), now_wall=1000.0
                    )
                )
        return "\n".join(out).lower()

    def test_window_quips(self) -> None:
        safe = stream_safe_states(self._states())
        text = self._quips(safe)
        self.assertNotIn("acme", text)
        self.assertNotIn("clientco", text)
        self.assertNotIn("zephyr", text)
        self.assertIn("acme", self._quips(self._states()))

    def test_city_and_alert_labels(self) -> None:
        panes = [{"id": 1, "pane_x": 0, "pane_y": 0}, {"id": 2, "pane_x": 10, "pane_y": 0}]
        safe = stream_safe_states(self._states())
        cities = build_pane_cities(panes, safe)
        self.assertNoSecrets(json.dumps(cities).lower())
        self.assertNotIn("CLIENTCO", json.dumps(cities))
        self.assertEqual(cities[0]["label"], "PANE 1")
        self.assertEqual(format_pane_alert_label("!", safe["1"]), "!")
        self.assertIn("ACME", json.dumps(build_pane_cities(panes, self._states())))

    def test_pet_quip_window_command(self) -> None:
        from panemog.state import save_pane_state

        for pid, st in self._states().items():
            save_pane_state("panemog", pid, st)

        def run_quip() -> str:
            outputs = []
            for _ in range(30):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = main(["pet", "quip", "window", "--session", "panemog", "--json"])
                self.assertEqual(rc, 0)
                outputs.append(json.loads(buf.getvalue())["quip"])
            return "\n".join(outputs).lower()

        self.redact(True)
        text = run_quip()
        self.assertNotIn("acme", text)
        self.assertNotIn("clientco", text)


if __name__ == "__main__":
    unittest.main()
