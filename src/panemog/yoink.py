"""``mog yoink``: pull agent chats running in loose terminal tabs into the grid.

A running process cannot change terminals, so a chat moves by quitting its CLI and
resuming the same conversation in a pane. ``mog yoink`` only finds the chats and opens
the panes. Each pane does its own move (``mog _pane --take PID@START``): it waits for the
chat's turn to end, sends SIGTERM (all three CLIs save and exit on it), then resumes.
If anything goes wrong the old tab keeps its chat.

How a process maps to its conversation:

- Claude Code writes ``~/.claude/sessions/<pid>.json`` with the session ID and status.
- agy holds ``presence/<conversation>.lock`` open for the conversation on screen.
- Codex may keep the rollout file open itself. When it runs through its app-server daemon
  the process holds nothing, so the thread is matched by folder and start time, and only
  when one thread fits.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import select
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import argparse

AGENTS = ("claude", "codex", "agy")
IDLE, BUSY = "idle", "busy"

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UUID_RE = re.compile(_UUID)
_PS_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+(.*)$"
)
_CODEX_START_WINDOW = 30.0  # seconds from launch to the thread Codex opens with

# Launch flags worth keeping on the resumed chat. Anything else ends the scan, so words
# inside a quoted prompt can never turn into flags.
_CARRY_BOOL = {
    "claude": {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--chrome"},
    "codex": {"--dangerously-bypass-approvals-and-sandbox", "--yolo", "--search", "--oss"},
    "agy": {"--dangerously-skip-permissions", "--sandbox"},
}
_CARRY_VALUE = {
    "claude": {"--model": "--model", "--permission-mode": "--permission-mode", "--effort": "--effort"},
    "codex": {
        "--model": "--model", "-m": "--model",
        "--sandbox": "--sandbox", "-s": "--sandbox",
        "--ask-for-approval": "--ask-for-approval", "-a": "--ask-for-approval",
        "--profile": "--profile", "-p": "--profile",
    },
    "agy": {"--model": "--model", "--mode": "--mode", "--effort": "--effort"},
}
_RESUME_WORDS = {"resume", "--resume", "-r", "--conversation", "--continue", "-c", "--last"}
_CARRY_SAFE_RE = re.compile(r"^[A-Za-z0-9._:/\[\]-]+$")
# Not chats: one-shot runs, servers and maintenance subcommands.
_NOT_CHAT = {
    "claude": {"-p", "--print", "rc", "remote-control", "mcp", "doctor", "update"},
    "codex": {"exec", "e", "app-server", "mcp", "mcp-server", "exec-server", "login", "logout", "review"},
    "agy": {"-p", "--print", "--prompt", "remote-control", "server", "acp", "--hub", "mic-serve"},
}


@dataclass
class Proc:
    pid: int
    ppid: int
    tty: str
    stat: str
    started: float
    command: str

    @property
    def argv(self) -> list[str]:
        return self.command.split()

    @property
    def agent(self) -> str:
        argv = self.argv
        base = os.path.basename(argv[0]) if argv else ""
        return base if base in AGENTS else ""


@dataclass
class Chat:
    agent: str
    pid: int
    started: float
    tty: str
    cwd: str = ""
    session_id: str = ""
    title: str = ""
    status: str = BUSY
    carry: list[str] = field(default_factory=list)
    problem: str = ""  # why it stays where it is

    @property
    def token(self) -> str:
        return f"{self.pid}@{int(self.started)}"


# -- processes ----------------------------------------------------------------------
def list_processes(pid: int | None = None) -> dict[int, Proc]:
    cmd = ["ps", "-ww", "-o", "pid=,ppid=,tty=,stat=,lstart=,command="]
    cmd += ["-p", str(pid)] if pid is not None else ["-ax"]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace", timeout=10,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_ps(out)


def parse_ps(text: str) -> dict[int, Proc]:
    procs: dict[int, Proc] = {}
    for line in text.splitlines():
        m = _PS_RE.match(line)
        if not m:
            continue
        try:
            started = time.mktime(time.strptime(" ".join(m.group(5).split()), "%a %b %d %H:%M:%S %Y"))
        except (ValueError, OverflowError):
            continue
        pid = int(m.group(1))
        procs[pid] = Proc(pid, int(m.group(2)), m.group(3), m.group(4), started, m.group(6))
    return procs


def _ancestors(proc: Proc, procs: dict[int, Proc]) -> list[Proc]:
    chain: list[Proc] = []
    seen = {proc.pid}
    cur = procs.get(proc.ppid)
    while cur is not None and cur.pid not in seen:
        chain.append(cur)
        seen.add(cur.pid)
        cur = procs.get(cur.ppid)
    return chain


def loose_agent_processes(procs: dict[int, Proc]) -> list[Proc]:
    """Foreground agent CLIs in a terminal, outside Zellij and not started by another agent."""
    found = []
    for p in procs.values():
        if not p.agent or p.tty in ("??", "?", "-") or "+" not in p.stat or "Z" in p.stat:
            continue
        if _NOT_CHAT[p.agent].intersection(p.argv[1:3]):
            continue
        chain = _ancestors(p, procs)
        if any(a.agent for a in chain):
            continue
        if any("zellij" in a.command and "--server" in a.command for a in chain):
            continue
        found.append(p)
    return sorted(found, key=lambda p: (p.started, p.pid))


def _lsof(pid: int) -> tuple[str, list[str]]:
    """(cwd, open file paths) of ``pid``."""
    try:
        out = subprocess.run(
            ["lsof", "-nP", "-p", str(pid), "-Ffn"],
            capture_output=True, text=True, errors="replace", timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return "", []
    cwd, paths, fd = "", [], ""
    for line in out.splitlines():
        if line.startswith("f"):
            fd = line[1:]
        elif line.startswith("n/"):
            if fd == "cwd":
                cwd = line[1:]
            else:
                paths.append(line[1:])
    return cwd, paths


def carried_flags(agent: str, argv: list[str]) -> list[str]:
    """Launch flags to repeat on resume, stopping at the first token we don't know."""
    out: list[str] = []
    i = 1
    while i < len(argv):
        tok = argv[i]
        name, eq, val = tok.partition("=")
        if tok in _CARRY_BOOL[agent]:
            out.append(tok)
        elif name in _CARRY_VALUE[agent]:
            if not eq:
                i += 1
                val = argv[i] if i < len(argv) else ""
            if not _CARRY_SAFE_RE.match(val) or val.startswith("-"):
                break
            out += [_CARRY_VALUE[agent][name], val]
        elif tok not in _RESUME_WORDS and not _UUID_RE.fullmatch(tok):
            break
        i += 1
    return out


def encode_carry(flags: list[str]) -> str:
    """Pack flags into one word that survives Zellij's space-joined command strings."""
    parts: list[str] = []
    for f in flags:
        if f.startswith("--"):
            parts.append(f[2:])
        else:
            parts[-1] += f"={f}"
    return ",".join(parts)


def decode_carry(text: str) -> list[str]:
    out: list[str] = []
    for part in filter(None, (text or "").split(",")):
        name, eq, val = part.partition("=")
        out += [f"--{name}", val] if eq else [f"--{name}"]
    return out


def merge_carry(cmd: list[str], text: str) -> list[str]:
    """Append carried flags to ``cmd``; the chat's own launch flags beat configured ones."""
    flags = decode_carry(text)
    names = {f for f in flags if f.startswith("--")}
    base: list[str] = []
    skip_value = False
    for tok in cmd:
        if skip_value:
            skip_value = False
            if not tok.startswith("-"):
                continue
        if tok.partition("=")[0] in names:
            skip_value = "=" not in tok
            continue
        base.append(tok)
    return base + flags


# -- per-agent identity ---------------------------------------------------------------
def _claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _agy_home() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli"


def _clean_title(text: Any) -> str:
    t = " ".join(str(text or "").replace("--", " ").split())
    return t if len(t) <= 40 else t[:39].rstrip() + "…"


def _claude_record(pid: int) -> dict[str, Any]:
    try:
        data = json.loads((_claude_home() / "sessions" / f"{pid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _identify_claude(chat: Chat) -> None:
    rec = _claude_record(chat.pid)
    sid = str(rec.get("sessionId") or "")
    if not _UUID_RE.fullmatch(sid) or rec.get("kind", "interactive") != "interactive":
        chat.problem = "not a chat Claude Code can resume"
        return
    chat.title = _clean_title(rec.get("name"))
    chat.status = IDLE if rec.get("status") == "idle" else BUSY
    transcripts = list((_claude_home() / "projects").glob(f"*/{sid}.jsonl"))
    if not transcripts:
        chat.problem = "no messages yet"
        return
    # `claude --resume` looks the session up under the folder it started in.
    folders = {t.parent.name for t in transcripts}
    for cwd in (str(rec.get("cwd") or ""), chat.cwd):
        if cwd and re.sub(r"[^A-Za-z0-9]", "-", cwd) in folders:
            chat.cwd = cwd
            break
    chat.session_id = sid


def _agy_conversation(paths: list[str]) -> str:
    for p in paths:
        m = re.search(rf"/presence/({_UUID})\.lock$", p)
        if m:
            return m.group(1)
    return ""


def _agy_summary(sid: str) -> dict[str, Any]:
    return _query_one(
        _agy_home() / "conversation_summaries.db",
        "SELECT * FROM conversation_summaries WHERE conversation_id = ?",
        (sid,),
    )


def _identify_agy(chat: Chat, paths: list[str]) -> None:
    sid = _agy_conversation(paths)
    if not sid:
        chat.problem = "no messages yet"
        return
    row = _agy_summary(sid)
    chat.session_id = sid
    chat.title = _clean_title(row.get("title") or row.get("preview"))
    chat.status = _agy_status(row)


def _agy_status(row: dict[str, Any]) -> str:
    done = str(row.get("status") or "").endswith("_IDLE")
    return IDLE if done and not row.get("not_fully_idle") and not row.get("has_waiting_steps") else BUSY


def _query(db: Path, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    if not db.is_file():
        return []
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def _query_one(db: Path, sql: str, params: tuple[Any, ...]) -> dict[str, Any]:
    rows = _query(db, sql, params)
    return rows[0] if rows else {}


def _codex_db() -> Path:
    dbs = sorted(_codex_home().glob("state_*.sqlite"), key=lambda p: p.stat().st_mtime)
    return dbs[-1] if dbs else _codex_home() / "state.sqlite"


def _codex_thread(sid: str) -> dict[str, Any]:
    return _query_one(_codex_db(), "SELECT * FROM threads WHERE id = ?", (sid,))


def _codex_tui_threads(cwd: str) -> list[dict[str, Any]]:
    rows = _query(_codex_db(), "SELECT * FROM threads WHERE cwd = ? AND archived = 0", (cwd,))
    return [
        r for r in rows
        if "subagent" not in str(r.get("source") or "")
        and str(r.get("originator") or "codex-tui").lower().startswith("codex-tui")
    ]


def _codex_busy(row: dict[str, Any]) -> bool:
    """True while the last turn in the thread's rollout file has no end marker."""
    path = Path(str(row.get("rollout_path") or ""))
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 2_000_000))
            lines = f.read().splitlines()
    except OSError:
        return True
    for raw in reversed(lines):
        if b'"task_complete"' not in raw and b'"turn_aborted"' not in raw and b'"task_started"' not in raw:
            continue
        try:
            kind = (json.loads(raw).get("payload") or {}).get("type")
        except (ValueError, AttributeError):
            continue
        if kind in ("task_complete", "turn_aborted"):
            return False
        if kind == "task_started":
            return True
    return False


def _set_codex(chat: Chat, row: dict[str, Any]) -> None:
    chat.session_id = str(row["id"])
    chat.title = _clean_title(row.get("name") or row.get("title"))
    chat.status = BUSY if _codex_busy(row) else IDLE


def _identify_codex(chats: list[tuple[Chat, list[str], list[str]]]) -> None:
    """Match every Codex process at once, so two tabs never claim the same thread."""
    unmatched: list[Chat] = []
    claimed: set[str] = set()
    for chat, argv, paths in chats:
        sid = next((m.group(1) for p in paths if (m := re.search(rf"/rollout-.*({_UUID})\.jsonl$", p))), "")
        if not sid and "resume" in argv[1:]:
            sid = next((a for a in argv if _UUID_RE.fullmatch(a)), "")
        row = _codex_thread(sid) if sid else {}
        if row:
            _set_codex(chat, row)
            claimed.add(sid)
        else:
            unmatched.append(chat)

    threads = {cwd: _codex_tui_threads(cwd) for cwd in {c.cwd for c in unmatched}}
    pairs = sorted(
        (
            (float(t.get("created_at") or 0) - c.started, c.pid, c, t)
            for c in unmatched
            for t in threads[c.cwd]
            if t["id"] not in claimed
            and -2 <= float(t.get("created_at") or 0) - c.started <= _CODEX_START_WINDOW
        ),
        key=lambda x: (x[0], x[1]),
    )
    opened: dict[int, dict[str, Any]] = {}
    for _, pid, _chat, thread in pairs:
        if pid not in opened and thread["id"] not in claimed:
            opened[pid] = thread
            claimed.add(thread["id"])
    for chat in unmatched:
        first = opened.get(chat.pid)
        # A later thread from this folder could be this tab after `/new`, or another tab
        # that has since closed. Nothing on disk tells them apart, so don't guess.
        later = [
            t for t in threads[chat.cwd]
            if t["id"] not in claimed and float(t.get("created_at") or 0) > chat.started
        ]
        if later:
            chat.problem = f"can't tell which of {len(later) + bool(first)} Codex chats is open in it"
        elif first is None:
            chat.problem = "no messages yet"
        else:
            _set_codex(chat, first)


def find_chats(procs: dict[int, Proc] | None = None) -> list[Chat]:
    procs = list_processes() if procs is None else procs
    chats: list[Chat] = []
    codex: list[tuple[Chat, list[str], list[str]]] = []
    for p in loose_agent_processes(procs):
        cwd, paths = _lsof(p.pid)
        chat = Chat(p.agent, p.pid, p.started, p.tty, cwd=cwd, carry=carried_flags(p.agent, p.argv))
        if p.agent == "claude":
            _identify_claude(chat)
        elif p.agent == "agy":
            _identify_agy(chat, paths)
        else:
            codex.append((chat, p.argv, paths))
        chats.append(chat)
    _identify_codex(codex)
    seen: set[str] = set()
    for chat in chats:
        if chat.session_id and chat.session_id in seen:
            chat.problem, chat.session_id = "same chat is open in another tab", ""
        elif chat.session_id:
            seen.add(chat.session_id)
    return chats


# -- the move, run inside the new pane --------------------------------------------------
def same_process(token: str) -> int:
    """PID behind ``PID@START`` if that very process still runs, else 0."""
    raw_pid, _, raw_start = token.partition("@")
    try:
        pid, start = int(raw_pid), int(raw_start)
    except ValueError:
        return 0
    proc = list_processes(pid).get(pid)
    if proc is None or "Z" in proc.stat or not proc.agent or int(proc.started) != start:
        return 0
    return pid


def live_state(agent: str, pid: int, session_id: str) -> tuple[str, str]:
    """(session ID on screen right now, status) for a running chat."""
    if agent == "claude":
        rec = _claude_record(pid)
        sid = str(rec.get("sessionId") or "") or session_id
        return sid, IDLE if rec.get("status") == "idle" else BUSY
    if agent == "agy":
        sid = _agy_conversation(_lsof(pid)[1]) or session_id
        return sid, _agy_status(_agy_summary(sid))
    return session_id, BUSY if _codex_busy(_codex_thread(session_id)) else IDLE


def _enter_pressed(timeout: float) -> bool:
    if not sys.stdin.isatty():
        time.sleep(timeout)
        return False
    ready, _, _ = select.select([sys.stdin], [], [], timeout)
    return bool(ready and sys.stdin.readline())


def take_over(
    agent: str,
    token: str,
    session_id: str,
    *,
    now: bool = False,
    poll: float = 1.0,
    quit_timeout: float = 15.0,
    enter_fn: Callable[[float], bool] = _enter_pressed,
) -> str | None:
    """Wait for the chat's turn to end, quit it, and return the session ID to resume.

    Returns None, with the old tab untouched, when the user cancels with Ctrl+C or the
    old process will not exit.
    """
    pid = same_process(token)
    if not pid:
        return session_id  # already closed: just resume it
    try:
        session_id, status = live_state(agent, pid, session_id)
        if status != IDLE and not now:
            print(
                f"This {agent} chat is mid-turn in its old tab and moves here when the turn ends.\n"
                "Enter: interrupt it and move now.  Ctrl+C: leave it where it is.",
                flush=True,
            )
            quiet = 0
            while quiet < 2:  # twice in a row, so a queued prompt isn't cut off
                if enter_fn(poll):
                    break
                if not same_process(token):
                    return session_id
                session_id, status = live_state(agent, pid, session_id)
                quiet = quiet + 1 if status == IDLE else 0
        if not same_process(token):
            return session_id
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + quit_timeout
        while same_process(token):
            if time.monotonic() >= deadline:
                print(f"The old {agent} process ({pid}) did not quit, so the chat stays in its tab.", flush=True)
                return None
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\nLeft the chat in its old tab.", flush=True)
        return None
    except OSError as exc:
        print(f"Could not quit the old {agent} process: {exc}", flush=True)
        return None
    return session_id


# A yoinked grid opens with at least this many panes; fresh agents fill the rest.
MIN_PANES = 6


# -- the command ----------------------------------------------------------------------
def _pane_args(chat: Chat, slot: int, *, now: bool, config: str | None) -> list[str]:
    args = [
        "_pane", "--agent", chat.agent, "--slot", str(slot), "--cwd", chat.cwd or os.getcwd(),
        "--resume", chat.session_id, "--take", chat.token,
    ]
    if now:
        args.append("--take-now")
    if chat.carry:
        args += ["--carry", encode_carry(chat.carry)]
    if chat.title:
        args += ["--title", chat.title]
    if config:
        args += ["--config", str(config)]
    return args


def _matches(chat: Chat, words: list[str]) -> bool:
    hay = f"{chat.agent} {chat.title} {chat.tty} {chat.cwd}".lower()
    return not words or any(w.lower() in hay for w in words)


def _print_table(chats: list[Chat], *, now: bool, hide: bool) -> None:
    for c in chats:
        if c.problem:
            what = f"stays: {c.problem}"
        elif c.status == IDLE or now:
            what = "moves now"
        else:
            what = "moves when its turn ends"
        title = "hidden in stream mode" if hide else (c.title or "untitled")
        print(f"  {c.agent:<7} {c.tty:<8} {title:<41} {what}")


def cmd_yoink(
    args: argparse.Namespace,
    *,
    panemog_bin: str,
    balance_fn: Callable[[Any], Any],
) -> int:
    """Move agent chats from loose terminal tabs into a grid, creating it if needed."""
    from panemog.adder import _count_active_tiled_panes, default_agent_from_config
    from panemog.config import export_config_env, load_config
    from panemog.redact import stream_redacted
    from panemog.zellij import check_zellij, list_sessions

    config = getattr(args, "config", None)
    cfg = load_config(config)
    inside = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    session = (getattr(args, "session", None) or "").strip() or inside or str(cfg["grid"]["session"])
    now = bool(getattr(args, "now", False))
    try:
        zellij_bin, _ = check_zellij()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    sessions = dict(list_sessions())
    if getattr(args, "new", False):
        from panemog.cli import _next_available_session_name

        session = _next_available_session_name(session, sessions)
    running = session in sessions and not sessions[session]

    chats = [c for c in find_chats() if _matches(c, getattr(args, "match", None) or [])]
    movable = [c for c in chats if not c.problem]
    if not chats:
        print("No loose agent chats found. Every open one is already in Zellij, or none match.")
        return 0
    print(f"{'Would move' if args.dry_run else 'Moving'} {len(movable)} of {len(chats)} loose chats into {session!r}:")
    _print_table(chats, now=now, hide=stream_redacted(session))
    minimum = getattr(args, "min_panes", None)
    minimum = MIN_PANES if minimum is None else max(0, int(minimum))
    open_panes = _count_active_tiled_panes(session) if running else 0
    fresh = max(0, minimum - open_panes - len(movable)) if movable else 0
    if fresh:
        filler = default_agent_from_config(cfg)
        print(f"{'Would add' if args.dry_run else 'Adding'} {fresh} fresh {filler} "
              f"{'pane' if fresh == 1 else 'panes'} to reach {minimum}.")
    if not movable or args.dry_run:
        return 0 if args.dry_run else 1

    if running:
        failed = _add_panes(session, movable, cfg, panemog_bin, balance_fn, now=now, config=config, minimum=minimum)
    else:
        failed = 0
        layout = _write_layout(session, movable, cfg, panemog_bin, now=now, config=config, fresh=fresh)

    can_attach = not inside and sys.stdin.isatty() and sys.stdout.isatty()
    export_config_env(config)
    from panemog.mouse_daemon import ensure_mouse_daemon

    if not running:
        if session in sessions:  # an exited session of that name
            from panemog.zellij import delete_session

            delete_session(session)
        ensure_mouse_daemon(session, config_path=config, cfg=cfg)
        if can_attach:
            os.execvp(zellij_bin, [zellij_bin, "--new-session-with-layout", str(layout), "--session", session])
        env = {k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")}
        res = subprocess.run(
            [zellij_bin, "attach", "--create-background", session, "options", "--default-layout", str(layout)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, env=env,
        )
        if res.returncode != 0:
            print(f"Failed to start session {session!r}: {(res.stderr or res.stdout).strip()}", file=sys.stderr)
            return 1
    elif can_attach and failed < len(movable):
        ensure_mouse_daemon(session, config_path=config, cfg=cfg)
        os.execvp(zellij_bin, [zellij_bin, "attach", session])
    if inside != session:
        print(f"Open the grid with: mog -s {session}")
    return 1 if failed else 0


def _add_panes(
    session: str,
    chats: list[Chat],
    cfg: dict[str, Any],
    panemog_bin: str,
    balance_fn: Callable[[Any], Any],
    *,
    now: bool,
    config: str | None,
    minimum: int = 0,
) -> int:
    import argparse as _argparse

    from panemog.adder import _count_active_tiled_panes, build_agent_pane, default_agent_from_config
    from panemog.zellij import new_pane

    def rebalance() -> None:
        # Balance every time: a row of ever-narrower splits runs out of room.
        with contextlib.redirect_stdout(io.StringIO()):
            balance_fn(_argparse.Namespace(session=session, rows=None, cols=None, dry_run=False, config=config))

    failed = 0
    slot = _count_active_tiled_panes(session)
    for chat in chats:
        ok, err = new_pane(
            session,
            [panemog_bin, *_pane_args(chat, slot + 1, now=now, config=config)],
            cwd=chat.cwd or None,
            name=chat.title or chat.agent,
            direction="right",
        )
        if not ok:
            failed += 1
            print(f"No pane for the {chat.agent} chat on {chat.tty}, so it stays there: {err}", file=sys.stderr)
            continue
        slot += 1
        rebalance()
    if failed == len(chats):
        return failed
    agent, cwd = default_agent_from_config(cfg), os.getcwd()
    while slot < minimum:
        cmd, name = build_agent_pane(cfg, agent, slot + 1, cwd, panemog_bin=panemog_bin, config_arg=config)
        ok, err = new_pane(session, cmd, cwd=cwd, name=name, direction="right")
        if not ok:
            print(f"Could not add a fresh {agent} pane: {err}", file=sys.stderr)
            break
        slot += 1
        rebalance()
    return failed


def _write_layout(
    session: str,
    chats: list[Chat],
    cfg: dict[str, Any],
    panemog_bin: str,
    *,
    now: bool,
    config: str | None,
    fresh: int = 0,
) -> Path:
    from panemog.adder import build_agent_pane, default_agent_from_config
    from panemog.layout import balanced_row_counts, generate_balance_layout_kdl, render_layout_mousebinds_kdl
    from panemog.state import _safe_segment, state_dir

    commands: list[tuple[str, list[str]] | None] = []
    for slot, chat in enumerate(chats, start=1):
        args = _pane_args(chat, slot, now=now, config=config)
        frame = str(cfg["grid"].get("frame_style", "full"))
        if slot == 1 and frame in ("full", "titles", "none"):
            args += ["--frame-style", frame]
        commands.append((panemog_bin, args))
    cwds: list[str | None] = [chat.cwd or os.getcwd() for chat in chats]
    for slot in range(len(chats) + 1, len(chats) + fresh + 1):
        cmd, _ = build_agent_pane(
            cfg, default_agent_from_config(cfg), slot, os.getcwd(), panemog_bin=panemog_bin, config_arg=config
        )
        commands.append((cmd[0], cmd[1:]))
        cwds.append(os.getcwd())
    kdl = generate_balance_layout_kdl(
        balanced_row_counts(len(commands)),
        pane_commands=commands,
        pane_cwds=cwds,
        bottom_bars=[("compact-bar", 1)] if cfg["grid"].get("compact_bar", True) else None,
    )
    kdl += "\n".join(render_layout_mousebinds_kdl(cfg)) + "\n"
    path = state_dir() / "layouts" / f"{_safe_segment(session)}-yoink.kdl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(kdl, encoding="utf-8")
    return path
