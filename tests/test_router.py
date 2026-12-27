import argparse
import contextlib
import io
import json
import os
import re
import socket
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from panemog import machines, router
from panemog.config import get_agent_config, load_config, split_target
from panemog.harnesses import poll_generic_watcher_panes
from panemog.state import load_pane_state, save_pane_state
from panemog.watcher import apply_fresh_state

CONFIG = """
[machines.box]
ssh = "me@box"
agents = ["claude", "codex"]
repos = "~/code"
dirs = { site = "/srv/site" }
[machines.bare]
[router]
model = "tiny"
fallback = ["claude"]
[router.labels]
size = ["small", "large"]
[router.labels.kind]
gpu = "CUDA"
other = "the rest"
[[router.rules]]
name = "explicit"
match = "on the box"
to = ["claude@box"]
[[router.rules]]
name = "gpu"
when = { kind = "gpu" }
to = ["codex@box", "claude@box"]
"""


def up(machine, agents, **over):
    return {"machine": machine, "up": True, "ready": True, "dir": True, "agents": agents, "error": "", **over}


class RouterCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg_path = self.root / "config.toml"
        (self.root / "router.toml").write_text(CONFIG, encoding="utf-8")
        env = {"PANEMOG_STATE_DIR": str(self.root / "state"), "PANEMOG_CONFIG": str(self.cfg_path), "ZELLIJ_PANE_ID": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        plans = mock.patch.object(router, "plan_usage", return_value={})  # never read real plans
        plans.start()
        self.addCleanup(plans.stop)
        self.repo = self.root / "api"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.cfg = load_config()

    def plan(self, task, answers=(), probes=None, note="", **kw):
        probes = probes or {}
        with (
            mock.patch.object(router, "label_task", return_value=(list(answers), "")) as lt,
            mock.patch.object(router, "probe", side_effect=lambda c, m, a, d: probes.get(m) or up(m, a)),
            mock.patch.object(router, "unsynced_note", return_value=note),
        ):
            plan = router.plan_route(self.cfg, task, str(self.repo), **kw)
        self.model_called = lt.called
        return plan


class ConfigTests(RouterCase):
    def test_router_file_only_adds_router_and_machines(self) -> None:
        self.assertEqual(self.cfg["router"]["model"], "tiny")
        (self.root / "router.toml").write_text('[grid]\nsession = "x"\n', encoding="utf-8")
        self.assertEqual(load_config()["grid"]["session"], "panemog")

    def test_broken_router_file_keeps_the_rest_working(self) -> None:
        (self.root / "router.toml").write_text("[router\n", encoding="utf-8")
        cfg = load_config()
        self.assertEqual(cfg["grid"]["session"], "panemog")
        with self.assertRaisesRegex(router.RouterError, "router.toml"):
            router.validate_router(cfg)

    def test_shipped_example_is_valid(self) -> None:
        (self.root / "router.toml").write_text(router.EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        labels, rules = router.validate_router(load_config())
        self.assertEqual(set(labels), {"kind", "size"})
        self.assertEqual(len(rules), len(tomllib.loads(router.EXAMPLE_PATH.read_text(encoding="utf-8"))["router"]["rules"]))

    def test_bad_rules_name_the_problem(self) -> None:
        for rule, message in (
            ({"to": ["claude@nope"]}, "machines.nope"),
            ({"to": ["agy@box"]}, "no agent 'agy'"),
            ({"to": ["claude"], "when": {"kind": "gpuu"}}, "'gpuu'"),
            ({"to": ["claude"], "when": {"mood": "x"}}, "'mood'"),
            ({"to": ["claude"], "mach": "x"}, "unknown key"),
            ({"to": ["claude"], "match": "("}, "bad match"),
            ({}, "needs to"),
        ):
            self.cfg["router"]["rules"] = [rule]
            with self.assertRaisesRegex(router.RouterError, re.escape(message)):
                router.validate_router(self.cfg)

    def test_targets(self) -> None:
        self.assertEqual(split_target("claude@box"), ("claude", "box"))
        self.assertEqual(split_target("claude"), ("claude", ""))
        self.assertEqual(get_agent_config(self.cfg, "claude@box")["label"], "claude@box")
        self.assertEqual(get_agent_config(self.cfg, "claude@box")["emoji"], get_agent_config(self.cfg, "claude")["emoji"])

    def test_ssh_destination_cannot_be_an_option(self) -> None:
        for bad in ("-oProxyCommand=x", "a b"):
            self.cfg["machines"]["box"]["ssh"] = bad
            with self.assertRaises(machines.MachineError):
                machines.machine_config(self.cfg, "box")
        self.assertEqual(machines.machine_config(self.cfg, "bare")["ssh"], "bare")


class ModelTests(RouterCase):
    def test_request_limits_answers_and_flips_order(self) -> None:
        labels = router.normalize_labels(self.cfg["router"]["labels"])
        a = router.build_label_request(self.cfg["router"], labels, "t")
        b = router.build_label_request(self.cfg["router"], labels, "t", flip=True)
        enum = lambda r: r["response_format"]["json_schema"]["schema"]["properties"]["size"]["enum"]
        self.assertEqual(enum(a), ["small", "large"])
        self.assertEqual(enum(b), ["large", "small"])

    def test_parse_rejects_values_you_never_defined(self) -> None:
        labels = router.normalize_labels(self.cfg["router"]["labels"])
        self.assertEqual(router.parse_labels('x {"kind":"gpu","size":"small"} y', labels), {"kind": "gpu", "size": "small"})
        self.assertIsNone(router.parse_labels('{"kind":"root","size":"small"}', labels))
        self.assertIsNone(router.parse_labels('{"kind":"gpu"}', labels))
        self.assertIsNone(router.parse_labels("nope", labels))

    def test_no_server_and_no_start_command(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        answers, err = router.label_task(
            {"model": "m", "base_url": f"http://127.0.0.1:{port}/v1"}, {"k": {"a": "", "b": ""}}, "t"
        )
        self.assertEqual(answers, [])
        self.assertIn("nothing is listening", err)


class PlanTests(RouterCase):
    GPU = {"kind": "gpu", "size": "small"}
    OTHER = {"kind": "other", "size": "small"}

    def test_match_rule_skips_the_model(self) -> None:
        plan = self.plan("run it On The Box")
        self.assertFalse(self.model_called)
        self.assertEqual(plan["chosen"]["target"], "claude@box")
        self.assertEqual(plan["chosen"]["dir"], "~/code/api")
        self.assertTrue(plan["clear"])

    def test_labels_pick_the_rule(self) -> None:
        plan = self.plan("train", [self.GPU, self.GPU])
        self.assertEqual((plan["rule"], plan["chosen"]["target"], plan["clear"]), ("gpu", "codex@box", True))

    def test_second_look_disagreeing_is_not_clear(self) -> None:
        self.assertFalse(self.plan("train", [self.GPU, self.OTHER])["clear"])

    def test_no_rule_uses_fallback_and_asks(self) -> None:
        plan = self.plan("hello", [self.OTHER, self.OTHER])
        self.assertEqual(plan["chosen"]["target"], "claude")
        self.assertFalse(plan["clear"])

    def test_unavailable_targets_are_skipped(self) -> None:
        for bad, problem in (
            ({"up": False, "error": "timed out"}, "offline"),
            ({"ready": False}, "busy"),
            ({"dir": False}, "no copy of api"),
        ):
            plan = self.plan("train", [self.GPU, self.GPU], {"box": up("box", ["codex", "claude"], **bad)})
            self.assertEqual(plan["chosen"]["target"], "claude")
            self.assertIn(problem, plan["options"][0]["problem"])
            self.assertFalse(plan["clear"])
        plan = self.plan("train", [self.GPU, self.GPU], {"box": up("box", ["claude"])})
        self.assertEqual(plan["chosen"]["target"], "claude@box")

    def test_unsynced_work_asks_first(self) -> None:
        self.assertFalse(self.plan("on the box", note="dirty")["clear"])

    def test_forced_target(self) -> None:
        plan = self.plan("x", forced="codex@box")
        self.assertFalse(self.model_called)
        self.assertEqual(plan["chosen"]["target"], "codex@box")

    def test_command_never_sends_without_a_yes(self) -> None:
        args = argparse.Namespace(task=["on the box"], cwd=str(self.repo), json=True)
        with (
            mock.patch.object(router, "probe", side_effect=lambda c, m, a, d: up(m, a)),
            mock.patch.object(router, "send_route") as send,
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(router.cmd_route(args), 3)
        send.assert_not_called()
        self.assertFalse(json.loads(out.getvalue())["sent"])


class ReuseTests(RouterCase):
    def test_only_a_quiet_matching_pane_is_reused(self) -> None:
        base = {"session": "s", "agent": "claude", "machine": "box", "remote_up": True, "remote_cwd": "~/code/api", "status_since": 1.0}
        save_pane_state("s", "1", {**base, "pane_id": "1", "status": "working"})
        save_pane_state("s", "2", {**base, "pane_id": "2", "status": "fresh", "remote_cwd": "~/code/web"})
        save_pane_state("s", "3", {**base, "pane_id": "3", "status": "idle"})
        save_pane_state("s", "4", {**base, "pane_id": "4", "status": "fresh", "machine": ""})
        opt = {"agent": "claude", "machine": "box", "dir": "~/code/api"}
        live = {"1", "2", "3", "4"}
        self.assertEqual(router.find_reusable_pane(self.cfg, "s", opt, str(self.repo), live), "")
        self.cfg["router"]["reuse"] = "idle"
        self.assertEqual(router.find_reusable_pane(self.cfg, "s", opt, str(self.repo), live), "3")
        self.assertEqual(router.find_reusable_pane(self.cfg, "s", opt, str(self.repo), {"1"}), "")


class MachineTests(RouterCase):
    def test_remote_dir_mapping(self) -> None:
        (self.repo / "src").mkdir()
        self.assertEqual(machines.remote_dir(self.cfg, "box", str(self.repo / "src")), "~/code/api/src")
        self.assertEqual(machines.remote_dir(self.cfg, "bare", str(self.repo)), "")
        site = self.root / "site"
        subprocess.run(["git", "init", "-q", str(site)], check=True)
        self.assertEqual(machines.remote_dir(self.cfg, "box", str(site)), "/srv/site")
        self.assertEqual(machines.quote_remote_path("~/a b;x"), "\"$HOME\"/'a b;x'")

    def test_first_prompt_is_used_once(self) -> None:
        pid = machines.write_first_prompt("do it")
        self.assertEqual(machines.take_first_prompt(pid), "do it")
        self.assertEqual(machines.take_first_prompt(pid), "")
        self.assertEqual(machines.take_first_prompt("../../etc/passwd"), "")
        self.assertEqual(machines.first_prompt_args("claude", "--help"), ["--", "--help"])

    def test_remote_events_are_filtered(self) -> None:
        def ev(event, **payload):
            return machines.parse_remote_event(json.dumps({"event": event, "payload": payload}).encode())

        self.assertEqual(ev("Stop", session_id="a", transcript_path="/etc/passwd", cwd="/x"), ("Stop", {"session_id": "a"}))
        self.assertIsNone(ev("Evil"))
        self.assertIsNone(ev("SessionStart", source="fork"))
        self.assertIsNone(machines.parse_remote_event(b"\xff"))
        self.assertIsNone(machines.parse_remote_event(b"[]"))

    def test_remote_script_runs_and_reports_over_the_socket(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            sock = os.path.join(tmp, "s")
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(sock)
                server.listen(4)
                server.settimeout(10)
                script = machines.build_remote_script("codex", ["echo"], tmp, sock, "it's; $HOME")
                res = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=20)
                conn, _ = server.accept()
                with conn:
                    raw = conn.recv(4096)
        self.assertEqual(machines.parse_remote_event(raw), ("_up", {"prompt": ""}))
        self.assertIn("it's; $HOME", res.stdout)
        self.assertEqual(res.returncode, 0)

    def test_missing_remote_folder_stops(self) -> None:
        script = machines.build_remote_script("codex", ["echo", "ran"], "/no/such/dir", "/tmp/none", "")
        res = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=20)
        self.assertEqual((res.returncode, res.stdout), (1, ""))

    def test_machine_survives_a_clear(self) -> None:
        save_pane_state("s", "1", {"pane_id": "1", "agent": "claude", "machine": "box", "remote_up": True})
        with mock.patch("panemog.watcher.apply_pane_appearance"):
            apply_fresh_state(self.cfg, "s", "1", "claude")
        self.assertEqual(load_pane_state("s", "1")["machine"], "box")

    def test_hook_env_only_tags_its_own_pane(self) -> None:
        with mock.patch.dict(os.environ, {"PANEMOG_MACHINE": "box", "ZELLIJ_PANE_ID": "1"}):
            save_pane_state("s", "1", {"pane_id": "1"})
            save_pane_state("s", "2", {"pane_id": "2"})
        self.assertEqual(load_pane_state("s", "1").get("machine"), "box")
        self.assertNotIn("machine", load_pane_state("s", "2"))

    def test_exited_remote_pane_is_not_picked_up_again(self) -> None:
        panes = [{"id": 1, "terminal_command": "mog _pane --agent claude@box --slot 1 --cwd /tmp"}]
        got = poll_generic_watcher_panes("s", self.cfg, dump_fn=lambda *_: "$ ", list_panes_fn=lambda _: panes)
        self.assertEqual(got, [])
        self.assertEqual(load_pane_state("s", "1"), {})


if __name__ == "__main__":
    unittest.main()
