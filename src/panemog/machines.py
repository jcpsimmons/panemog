"""Agents on other machines over SSH: ``claude@gpu-box`` targets, probes and the pane bridge.

A remote pane is a local Zellij pane running ``mog _remote``, which runs ``ssh -t``. Claude
Code's hooks travel back over the same SSH connection through a forwarded Unix socket, so
WAIT/READY flashes work with nothing installed on the other machine. Agents without that
bridge use the local screen watcher.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any

from panemog.config import absolute_config_arg, get_agent_config, load_config, split_target
from panemog.state import load_pane_state, log, normalize_pane_id, save_pane_state, state_dir

LOCAL = "local"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MAX_EVENT_BYTES = 256 * 1024
_NO_EVENT_FALLBACK_SECONDS = 25.0

# The only hook fields accepted from another machine. Paths are left out on purpose:
# panemog would read them on this one.
_REMOTE_PAYLOAD_KEYS = (
    "session_id",
    "prompt",
    "source",
    "reason",
    "notification_type",
    "session_title",
)

# Flags that start an interactive session with a first prompt.
_PROMPT_FLAGS: dict[str, list[str]] = {"claude": ["--"], "codex": ["--"], "agy": ["-i"], "hermes": ["chat", "-q"]}

# How each agent takes a model and an effort level at launch.
_MODEL_FLAGS: dict[str, tuple[list[str], list[str]]] = {
    "claude": (["--model", "{}"], ["--effort", "{}"]),
    "codex": (["--model", "{}"], ["-c", "model_reasoning_effort={}"]),
    "agy": (["--model", "{}"], ["--effort", "{}"]),
    "hermes": (["--model", "{}"], ["--reasoning", "{}"]),
}

_SENDER_PY = (
    "import json,socket,sys\n"
    "e=sys.argv[2]\n"
    "try: p=json.load(sys.stdin) if e!='_up' else {}\n"
    "except Exception: p={}\n"
    f"p={{k:p[k] for k in {_REMOTE_PAYLOAD_KEYS!r} if isinstance(p.get(k),str)}}\n"
    "p['prompt']=p.get('prompt','')[:4000]\n"
    "try:\n"
    " s=socket.socket(socket.AF_UNIX);s.settimeout(2);s.connect(sys.argv[1])\n"
    " s.sendall(json.dumps({'event':e,'payload':p}).encode())\n"
    "except Exception: pass\n"
)


class MachineError(ValueError):
    """A machine name or its config entry is unusable."""


def qualified_agent(state: dict[str, Any], agent: str = "") -> str:
    """Return ``agent@machine`` for a remote pane state, else the plain agent name."""
    name = agent or str(state.get("agent") or "")
    machine = str(state.get("machine") or "")
    return f"{name}@{machine}" if name and machine and "@" not in name else name


def machine_config(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """Return one validated ``[machines.<name>]`` table. ``local`` always exists."""
    machines = cfg.get("machines")
    entry = machines.get(name) if isinstance(machines, dict) else None
    if name == LOCAL:
        return dict(entry) if isinstance(entry, dict) else {}
    if not isinstance(entry, dict):
        raise MachineError(f"No [machines.{name}] in your config.")
    if not _NAME_RE.match(name):
        raise MachineError(f"Machine name {name!r} may only use letters, digits, '.', '_' and '-'.")
    dest = str(entry.get("ssh") or name).strip()
    if not dest or dest.startswith("-") or any(c.isspace() for c in dest):
        raise MachineError(f"[machines.{name}] ssh must be a host or user@host.")
    return {**entry, "ssh": dest}


def remote_agent_command(cfg: dict[str, Any], machine: str, agent: str) -> list[str]:
    """Return the command for ``agent`` on ``machine``; local extra args are not carried over."""
    agents = machine_config(cfg, machine).get("agents")
    if isinstance(agents, dict):
        raw = agents.get(agent)
        if raw is None:
            raise MachineError(f"[machines.{machine}] has no agent {agent!r}.")
        cmd = shlex.split(raw) if isinstance(raw, str) else [str(p) for p in raw or []]
        return cmd or [agent]
    if isinstance(agents, list) and agent not in agents:
        raise MachineError(f"[machines.{machine}] has no agent {agent!r}.")
    base = list(get_agent_config(cfg, agent).get("command") or [agent])
    return [os.path.basename(str(base[0])), *map(str, base[1:])]


def repo_root(cwd: str) -> str:
    """Return the Git top level holding ``cwd``, or an empty string."""
    try:
        res = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def remote_dir(cfg: dict[str, Any], machine: str, cwd: str) -> str:
    """Map a local folder to its folder on ``machine``; empty means no mapping (home)."""
    mc = machine_config(cfg, machine)
    root = repo_root(cwd) if cwd else ""
    if not root:
        return ""
    name = os.path.basename(root)
    dirs = mc.get("dirs")
    if isinstance(dirs, dict) and dirs.get(name):
        base = str(dirs[name])
    elif mc.get("repos"):
        base = f"{str(mc['repos']).rstrip('/')}/{name}"
    else:
        return ""
    sub = os.path.relpath(os.path.realpath(cwd), os.path.realpath(root))
    return base if sub == "." or sub.startswith("..") else f"{base}/{sub}"


def quote_remote_path(path: str) -> str:
    """Quote a path for a POSIX shell while keeping a leading ``~/`` working."""
    if path in ("", "~"):
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def _login_shell(script: str) -> str:
    return f'exec "${{SHELL:-/bin/sh}}" -lc {shlex.quote(script)}'


def probe(
    cfg: dict[str, Any],
    machine: str,
    agents: list[str],
    directory: str = "",
    *,
    timeout: float = 12.0,
    checks: list[str] | None = None,
) -> dict[str, Any]:
    """Check a machine live: reachable, its ``check`` command passes, folder and agents exist.

    ``checks`` are extra commands from single targets; ``out["passed"]`` lists those that exited 0.
    """
    out: dict[str, Any] = {
        "machine": machine, "up": False, "ready": False, "dir": not directory, "agents": [], "error": "",
        "passed": [],
    }
    checks = list(dict.fromkeys(checks or []))
    try:
        mc = machine_config(cfg, machine)
        commands = {}
        for a in agents:
            if machine == LOCAL:
                commands[a] = str((get_agent_config(cfg, a).get("command") or [a])[0])
            else:
                try:
                    commands[a] = remote_agent_command(cfg, machine, a)[0]
                except MachineError:
                    continue
    except MachineError as exc:
        out["error"] = str(exc)
        return out

    check = str(mc.get("check") or "").strip()
    if machine == LOCAL:
        out["up"] = True
        out["dir"] = not directory or os.path.isdir(os.path.expanduser(directory))
        out["agents"] = [a for a, exe in commands.items() if shutil.which(exe)]

        def passes(command: str) -> bool:
            try:
                return subprocess.run(
                    ["/bin/sh", "-c", command], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout
                ).returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False

        out["ready"] = not check or passes(check)
        out["passed"] = [c for c in checks if passes(c)]
        return out

    lines = ["echo MOG_UP"]
    lines.append(f"if ( {check}\n) >/dev/null 2>&1; then echo MOG_READY; fi" if check else "echo MOG_READY")
    for i, extra in enumerate(checks):
        lines.append(f"if ( {extra}\n) >/dev/null 2>&1; then echo MOG_CHECK {i}; fi")
    if directory:
        lines.append(f"if test -d {quote_remote_path(directory)}; then echo MOG_DIR; fi")
    for a, exe in commands.items():
        lines.append(
            f"if command -v {shlex.quote(exe)} >/dev/null 2>&1; then echo {shlex.quote('MOG_AGENT ' + a)}; fi"
        )
    argv = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", mc["ssh"], _login_shell("\n".join(lines)),
    ]
    try:
        res = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        out["error"] = "timed out"
        return out
    except OSError as exc:
        out["error"] = str(exc)
        return out
    seen = {line.strip() for line in res.stdout.splitlines()}
    out["up"] = "MOG_UP" in seen
    out["ready"] = "MOG_READY" in seen
    out["passed"] = [c for i, c in enumerate(checks) if f"MOG_CHECK {i}" in seen]
    out["dir"] = out["dir"] or "MOG_DIR" in seen
    out["agents"] = [a for a in commands if f"MOG_AGENT {a}" in seen]
    if not out["up"]:
        err = [line for line in res.stderr.splitlines() if line.strip()]
        out["error"] = err[-1].strip() if err else f"ssh exited {res.returncode}"
    return out


# ---- first prompts -------------------------------------------------------------


def supports_first_prompt(agent: str) -> bool:
    return agent in _PROMPT_FLAGS


def first_prompt_args(agent: str, text: str, command: list[str] | None = None) -> list[str]:
    if not text or agent not in _PROMPT_FLAGS:
        return []
    flags = _PROMPT_FLAGS[agent]
    if agent == "hermes" and "chat" in (command or []):
        flags = flags[1:]
    return [*flags, text]


def supports_model(agent: str) -> bool:
    return agent in _MODEL_FLAGS


def with_model(agent: str, command: list[str], model: str = "", effort: str = "") -> list[str]:
    """Add a model and effort level to a launch command, replacing any it already has."""
    if agent not in _MODEL_FLAGS or not (model or effort):
        return list(command)
    out = list(command)
    if agent == "hermes" and "chat" not in out:
        out.append("chat")
    for template, value in zip(_MODEL_FLAGS[agent], (model, effort)):
        if not value:
            continue
        flag, wanted = template[0], template[1].format(value)
        key = wanted.partition("=")[0] + "=" if flag == "-c" else ""
        names = {"--model": ("--model", "-m"), "-c": ("-c", "--config")}.get(flag, (flag,))
        kept: list[str] = []
        i = 0
        while i < len(out):
            tok = out[i]
            nxt = out[i + 1] if i + 1 < len(out) else ""
            if tok in names and (not key or nxt.startswith(key)):
                i += 2
                continue
            if not key and tok.startswith(f"{flag}="):
                i += 1
                continue
            kept.append(tok)
            i += 1
        out = [*kept, flag, wanted]
    return out


def write_first_prompt(text: str) -> str:
    """Store a prompt for a pane about to open; returns the ID passed to ``_pane --first-prompt``."""
    root = state_dir() / "first-prompts"
    root.mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex
    fd = os.open(root / pid, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return pid


def take_first_prompt(pid: str | None) -> str:
    """Read and delete a stored prompt. A pane that re-runs its command finds nothing to resend."""
    if not pid or not re.fullmatch(r"[0-9a-f]{32}", str(pid)):
        return ""
    path = state_dir() / "first-prompts" / str(pid)
    try:
        text = path.read_text(encoding="utf-8")
        path.unlink()
        return text
    except OSError:
        return ""


# ---- the pane bridge -----------------------------------------------------------


def build_remote_script(agent: str, command: list[str], directory: str, sock: str, prompt: str) -> str:
    """Return the shell script run on the other machine."""
    argv = list(command)
    notify = f"python3 -c {shlex.quote(_SENDER_PY)} {shlex.quote(sock)}"
    if agent == "claude":
        from panemog.hooks import CLAUDE_HOOK_EVENTS

        hooks = {
            ev: [{"hooks": [{"type": "command", "command": f"{notify} {ev} || true", "timeout": 5}]}]
            for ev in CLAUDE_HOOK_EVENTS
        }
        argv += ["--settings", json.dumps({"hooks": hooks})]
    argv += first_prompt_args(agent, prompt, argv)
    qdir = quote_remote_path(directory)
    missing = shlex.quote(f"[panemog] folder not found on this machine: {directory or '~'}")
    return "\n".join(
        [
            f"cd {qdir} || {{ echo {missing} >&2; exit 1; }}",
            f"{notify} _up </dev/null 2>/dev/null",
            shlex.join(argv),
            "rc=$?",
            f"rm -f {shlex.quote(sock)}",
            "exit $rc",
        ]
    )


def parse_remote_event(raw: bytes) -> tuple[str, dict[str, str]] | None:
    """Validate one message from the other machine; None drops it."""
    from panemog.hooks import CLAUDE_HOOK_EVENTS

    try:
        msg = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    event = msg.get("event")
    if event != "_up" and event not in CLAUDE_HOOK_EVENTS:
        return None
    src = msg.get("payload")
    src = src if isinstance(src, dict) else {}
    payload = {k: src[k] for k in _REMOTE_PAYLOAD_KEYS if isinstance(src.get(k), str)}
    if event == "SessionStart" and payload.get("source", "").lower() == "fork":
        return None  # fork panes need the transcript, which is on the other machine
    return str(event), payload


def _patch_state(session: str, pane_id: str, **fields: Any) -> None:
    st = load_pane_state(session, pane_id)
    if st and any(st.get(k) != v for k, v in fields.items()):
        st.update(fields)
        save_pane_state(session, pane_id, st)


class _Bridge:
    """Receive hook events on a private local socket and replay them for this pane, in order."""

    def __init__(self, sock_path: str, agent: str, machine: str, config: str | None) -> None:
        self.agent = agent
        self.machine = machine
        self.config = config
        self.session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or "default"
        self.pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
        self.events: queue.Queue[tuple[str, dict[str, str]]] = queue.Queue()
        self.got_hook = threading.Event()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(sock_path)
        os.chmod(sock_path, 0o600)
        self.server.listen(16)

    def start(self) -> None:
        for target in (self._accept, self._replay, self._fallback):
            threading.Thread(target=target, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(3)
                raw = b""
                try:
                    while len(raw) <= _MAX_EVENT_BYTES:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        raw += chunk
                except OSError:
                    continue
            parsed = parse_remote_event(raw) if len(raw) <= _MAX_EVENT_BYTES else None
            if parsed:
                self.events.put(parsed)

    def _replay(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        env["PANEMOG_MACHINE"] = self.machine
        while True:
            event, payload = self.events.get()
            try:
                if event == "_up":
                    _patch_state(self.session, self.pane_id, remote_up=True)
                    continue
                if self.agent != "claude" or not self.pane_id:
                    continue
                self.got_hook.set()
                cmd = [*_mog_argv(), "hook", self.agent, event]
                if self.config:
                    cmd += ["--config", self.config]
                subprocess.run(
                    cmd, input=json.dumps(payload), text=True, env=env, timeout=15,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                _patch_state(self.session, self.pane_id, remote_watch=False, remote_up=True)
            except Exception as exc:
                log(f"[{self.session}:{self.pane_id}] remote event {event} failed: {exc!r}")

    def _fallback(self) -> None:
        """No hook events (no python3 there, or socket forwarding is off): watch the screen."""
        if self.agent == "claude" and self.got_hook.wait(_NO_EVENT_FALLBACK_SECONDS):
            return
        _patch_state(self.session, self.pane_id, remote_watch=True)


def _mog_argv() -> list[str]:
    argv0 = sys.argv[0] if sys.argv else ""
    if os.path.basename(argv0) in ("mog", "panemog") and os.access(argv0, os.X_OK):
        return [os.path.abspath(argv0)]
    return [sys.executable, "-m", "panemog"]


def cmd_remote(args: argparse.Namespace) -> int:
    """Run one agent on another machine inside this pane (``mog _remote``)."""
    cfg = load_config(getattr(args, "config", None))
    try:
        mc = machine_config(cfg, args.machine)
        command = remote_agent_command(cfg, args.machine, args.agent)
    except MachineError as exc:
        print(f"[panemog] {exc}", file=sys.stderr)
        return 2
    command = with_model(args.agent, command, getattr(args, "model", "") or "", getattr(args, "effort", "") or "")
    if getattr(args, "resume", None):
        command = [*command, "resume" if args.agent == "codex" else "--resume", args.resume]
    prompt = take_first_prompt(getattr(args, "first_prompt", None))
    pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    if prompt and pane_id and args.agent != "claude":
        # No hooks to name this pane, and the screen starts with our own ssh command line.
        from panemog.summarizer import heuristic_title

        title = heuristic_title(prompt)
        session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or "default"
        if title and not load_pane_state(session, pane_id).get("title_locked"):
            _patch_state(session, pane_id, title=title, title_source="session")
    # Short path: macOS caps Unix socket paths at 104 bytes and $TMPDIR is long.
    tmp = tempfile.mkdtemp(prefix="mog-", dir="/tmp")
    local_sock = os.path.join(tmp, "s")
    remote_sock = f"/tmp/mog-{uuid.uuid4().hex}.sock"
    bridge = _Bridge(local_sock, args.agent, args.machine, absolute_config_arg(getattr(args, "config", None)))
    bridge.start()
    script = build_remote_script(args.agent, command, args.dir or "", remote_sock, prompt)
    argv = [
        "ssh", "-t", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
        "-R", f"{remote_sock}:{local_sock}", mc["ssh"], _login_shell(script),
    ]
    try:
        return subprocess.call(argv)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"[panemog] ssh failed: {exc}", file=sys.stderr)
        return 127
    finally:
        bridge.server.close()
        shutil.rmtree(tmp, ignore_errors=True)


def wait_until_ready(session: str, pane_id: str, *, remote: bool, timeout: float) -> bool:
    """Wait for a new agent that can't take a first prompt as an argument to be ready for typing."""
    from panemog.zellij import dump_screen

    norm = normalize_pane_id(pane_id)
    deadline = time.monotonic() + timeout
    last, still_since = "", time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(0.4)
        st = load_pane_state(session, norm)
        if st.get("session_id"):
            return True
        if remote and not st.get("remote_up"):
            still_since = time.monotonic()
            continue
        screen = (dump_screen(session, f"terminal_{norm}") or "").strip()
        if screen != last:
            last, still_since = screen, time.monotonic()
        elif screen and time.monotonic() - still_since >= 2.0:
            return True
    return False


def split(target: str) -> tuple[str, str]:
    """Return ``(agent, machine)`` with ``local`` filled in."""
    agent, machine = split_target(target)
    return agent, machine or LOCAL
