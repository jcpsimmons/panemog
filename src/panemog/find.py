"""``mog find``: search every agent chat on every machine, then resume the one you pick.

Each machine is read by ``chat_scan.py`` (over SSH for the ones in ``[machines]``) and kept
in a small local index, so search is instant and still knows about machines that are
asleep. ``mog _index`` refreshes the other machines in the background.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from panemog.machines import LOCAL, MachineError, machine_config
from panemog.state import list_pane_states, log, normalize_pane_id, state_dir

_SCANNER = Path(__file__).with_name("chat_scan.py")
_ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z-]{7,63}$")
_AGENTS = ("claude", "codex", "agy")


# -- index ----------------------------------------------------------------------------
def _db() -> sqlite3.Connection:
    path = state_dir() / "chats.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))  # it holds prompt text
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS chats (host TEXT, id TEXT, data TEXT, PRIMARY KEY (host, id))")
    conn.execute("CREATE TABLE IF NOT EXISTS hosts (host TEXT PRIMARY KEY, scanned REAL)")
    return conn


def parse_scan(text: str) -> list[dict[str, Any]] | None:
    """Validate a scan. None when it was cut short, so a good index is never replaced by half."""
    chats: list[dict[str, Any]] = []
    done = False
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("done") is True:
            done = True
        elif row.get("agent") in _AGENTS and _ID_RE.match(str(row.get("id") or "")):
            try:
                updated = float(row.get("updated") or 0)
            except (TypeError, ValueError):
                updated = 0.0
            chats.append({
                "agent": row["agent"], "id": row["id"], "updated": updated, "live": bool(row.get("live")),
                "typed": bool(row.get("typed")), "gone": bool(row.get("gone")),
                **{k: _plain(row.get(k)) for k in ("title", "cwd", "body")},
            })
    return chats if done else None


def _plain(value: Any) -> str:
    """Text safe to print: another machine's file must not send escape codes to this terminal."""
    return "".join(c for c in str(value or "") if c == "\n" or c.isprintable())


def scan_host(cfg: dict[str, Any], host: str) -> list[dict[str, Any]] | None:
    if host == LOCAL:
        cmd = [sys.executable, str(_SCANNER)]
    else:
        try:
            dest = machine_config(cfg, host)["ssh"]
        except MachineError as exc:
            log(f"find: {exc}")
            return None
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", dest, "python3 -"]
    try:
        with _SCANNER.open("rb") as src:
            res = subprocess.run(cmd, stdin=src, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"find: scan of {host} failed: {exc!r}")
        return None
    return parse_scan(res.stdout.decode("utf-8", "replace"))


def refresh(cfg: dict[str, Any], hosts: list[str]) -> list[str]:
    """Rescan ``hosts`` in parallel; returns the ones that could not be read."""
    if not hosts:
        return []
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        results = dict(zip(hosts, pool.map(lambda h: scan_host(cfg, h), hosts)))
    conn = _db()
    try:
        with conn:
            for host, chats in results.items():
                if chats is None:
                    continue
                conn.execute("DELETE FROM chats WHERE host = ?", (host,))
                conn.executemany(
                    "INSERT OR REPLACE INTO chats VALUES (?, ?, ?)",
                    [(host, c["id"], json.dumps(c)) for c in chats],
                )
                conn.execute("INSERT OR REPLACE INTO hosts VALUES (?, ?)", (host, time.time()))
    finally:
        conn.close()
    return [h for h, chats in results.items() if chats is None]


def hosts_for(cfg: dict[str, Any]) -> list[str]:
    return [LOCAL, *(m for m in (cfg.get("machines") or {}) if m != LOCAL)]


def load_index(hosts: list[str]) -> tuple[list[dict[str, Any]], dict[str, float]]:
    conn = _db()
    try:
        scanned = dict(conn.execute("SELECT host, scanned FROM hosts"))
        chats = [
            {**json.loads(data), "host": host}
            for host, data in conn.execute("SELECT host, data FROM chats")
            if host in hosts
        ]
    finally:
        conn.close()
    return chats, scanned


# -- search ----------------------------------------------------------------------------
def search(chats: list[dict[str, Any]], words: list[str]) -> list[dict[str, Any]]:
    """Best matches first: most words found, then title hits, then most recent."""
    words = [w.lower() for w in words if w.strip()]
    ranked = []
    for c in chats:
        title = c["title"].lower()
        where = f"{c['agent']} {c['host']} {c['cwd']}".lower()
        body = c["body"].lower()
        found = sum(w in title or w in where or w in body for w in words)
        if words and not found:
            continue
        ranked.append(((found, sum(w in title for w in words), c["typed"], c["updated"]), c))
    if words and ranked:
        # Partial matches only help when nothing has every word.
        best = max(key[0] for key, _ in ranked)
        ranked = [r for r in ranked if r[0][0] == best]
    return [c for _, c in sorted(ranked, key=lambda r: r[0], reverse=True)]


def snippet(chat: dict[str, Any], words: list[str], width: int = 70) -> str:
    """The prompt text around the first matching word, when the title doesn't show it."""
    for w in (w.lower() for w in words):
        if w in chat["title"].lower():
            continue
        for line in chat["body"].splitlines():
            at = line.lower().find(w)
            if at >= 0:
                start = max(0, at - width // 3)
                cut = line[start : start + width].strip()
                return ("…" if start else "") + cut + ("…" if start + width < len(line) else "")
    return ""


def _age(updated: float) -> str:
    s = max(0, time.time() - updated)
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= size:
            return f"{int(s // size)}{unit}"
    return "now"


def _print_results(chats: list[dict[str, Any]], words: list[str], *, hide: bool) -> None:
    for i, c in enumerate(chats, 1):
        title = "hidden in stream mode" if hide else c["title"] or "untitled"
        title = title if len(title) <= 46 else title[:45].rstrip() + "…"
        host = "this one" if c["host"] == LOCAL else c["host"]
        note = "  (open)" if c["live"] else "  (folder gone)" if c["gone"] else ""
        print(f"{i:>2}. {c['agent']:<6} {host:<10.10} {_age(c['updated']):>4}  {title}{note}")
        text = "" if hide else snippet(c, words)
        if text:
            print(f"      {text}")


# -- resume ----------------------------------------------------------------------------
def _resume_argv(chat: dict[str, Any], command: list[str]) -> list[str]:
    return [*command, *(["resume"] if chat["agent"] == "codex" else ["--resume"]), chat["id"]]


def open_chat(
    cfg: dict[str, Any], chat: dict[str, Any], session: str, config: str | None, *, here: bool = False
) -> int:
    """Resume ``chat`` in a pane of ``session``, or right here with ``here`` or no ``session``."""
    local = chat["host"] == LOCAL
    loose = None
    if chat["gone"]:
        if chat["agent"] == "claude":  # Claude Code only finds a chat from its own folder
            where = "" if local else f" on {chat['host']}"
            print(f"Its folder is gone{where}: {chat['cwd']}. Recreate it to resume this chat.", file=sys.stderr)
            return 1
        chat = {**chat, "cwd": str(Path.home()) if local else "~"}
    if local:
        from panemog.yoink import find_chats
        from panemog.zellij import extract_live_pane_ids, focus_pane_id, list_panes

        for st in list_pane_states(None):
            where = str(st.get("session") or "")
            if st.get("session_id") != chat["id"] or st.get("machine") or not where:
                continue
            pane = normalize_pane_id(st.get("pane_id") or "")
            try:
                alive = {normalize_pane_id(p) for p in extract_live_pane_ids(list_panes(where))}
            except RuntimeError:
                continue
            if pane in alive:
                focus_pane_id(where, f"terminal_{pane}")
                print(f"Already open in pane {pane} of session {where!r}, now focused.")
                if not session:
                    print(f"Attach with: mog -s {where}")
                return 0
        loose = next((c for c in find_chats() if c.session_id == chat["id"]), None)

    if session:
        from panemog.adder import spawn_agent_pane
        from panemog.yoink import _clean_title

        extra = ["--resume", chat["id"]]
        if chat["title"]:
            extra += ["--title", _clean_title(chat["title"])]
        if loose:
            extra += ["--take", loose.token]
        target = chat["agent"] if local else f"{chat['agent']}@{chat['host']}"
        cwd = chat["cwd"] if local and os.path.isdir(chat["cwd"]) else os.getcwd()
        if here:
            from panemog.adder import exec_agent_pane

            print(exec_agent_pane(
                cfg, target, cwd=cwd, config_arg=config, remote_cwd=None if local else chat["cwd"], extra=extra,
            ), file=sys.stderr)
            return 1
        ok, result = spawn_agent_pane(
            cfg, session, target, cwd=cwd, config_arg=config,
            remote_cwd=None if local else chat["cwd"], extra=extra,
        )
        if not ok:
            print(f"Could not open a pane: {result}", file=sys.stderr)
            return 1
        print(f"Resumed in pane {normalize_pane_id(result)} of session {session!r}.")
        if not os.environ.get("ZELLIJ_SESSION_NAME") and sys.stdin.isatty() and sys.stdout.isatty():
            from panemog.zellij import check_zellij

            sys.stdout.flush()
            zellij_bin = check_zellij()[0]
            os.execvp(zellij_bin, [zellij_bin, "attach", session])
        return 0

    if loose:
        print(f"That chat is already open in {loose.tty}. Pull it into the grid with: mog yoink {loose.tty}")
        return 1
    if local:
        from panemog.config import get_agent_config

        argv = _resume_argv(chat, list(get_agent_config(cfg, chat["agent"]).get("command") or [chat["agent"]]))
        if chat["cwd"]:
            try:
                os.chdir(chat["cwd"])
            except OSError:
                print(f"Its folder is gone: {chat['cwd']}", file=sys.stderr)
                return 1
    else:
        from panemog.machines import _login_shell, quote_remote_path, remote_agent_command

        try:
            command = remote_agent_command(cfg, chat["host"], chat["agent"])
            dest = machine_config(cfg, chat["host"])["ssh"]
        except MachineError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        script = f"cd {quote_remote_path(chat['cwd'])} && exec {shlex.join(_resume_argv(chat, command))}"
        argv = ["ssh", "-t", dest, _login_shell(script)]
    sys.stdout.flush()
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        print(f"Could not start {argv[0]}: {exc}", file=sys.stderr)
    return 1


# -- background index --------------------------------------------------------------------
def _settings(cfg: dict[str, Any]) -> tuple[bool, float]:
    find = cfg.get("find") or {}
    return bool(find.get("background", True)), max(1.0, float(find.get("interval_minutes", 5))) * 60


def _lock_path() -> Path:
    return state_dir() / "find-index.lock"


def _daemon_pid() -> int:
    try:
        with _lock_path().open("r", encoding="utf-8") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return int(f.read().strip() or 0)
    except (OSError, ValueError):
        pass
    return 0


def ensure_indexer(cfg: dict[str, Any], config: str | None = None) -> bool:
    """Start the background indexer unless it is running, turned off, or has nothing to do."""
    if os.environ.get("PANEMOG_NO_INDEXER") or len(hosts_for(cfg)) < 2:
        return False  # this computer is rescanned on every search anyway
    if not _settings(cfg)[0] or _daemon_pid():
        return False
    cmd = [sys.executable, "-m", "panemog", "_index"] + (["--config", str(config)] if config else [])
    env = {k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")}
    env["PANEMOG_CHILD"] = "1"
    try:
        subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=env, cwd=Path.home(),
        )
    except OSError:
        return False
    return True


def cmd__index(args: argparse.Namespace) -> int:
    """Background loop: rescan every machine, one process per user."""
    from panemog.config import load_config

    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        while True:
            interval = 300.0
            try:
                cfg = load_config(getattr(args, "config", None))  # picks up new machines
                enabled, interval = _settings(cfg)
                if not enabled:
                    return 0
                refresh(cfg, hosts_for(cfg))
            except Exception as exc:
                log(f"find: background refresh failed: {exc!r}")
            time.sleep(interval)


# -- command -----------------------------------------------------------------------------
def cmd_find(args: argparse.Namespace) -> int:
    from panemog.config import load_config
    from panemog.redact import stream_redacted

    config = getattr(args, "config", None)
    cfg = load_config(config)
    if args.stop:
        pid = _daemon_pid()
        if pid:
            os.kill(pid, signal.SIGTERM)
        print("Background index stopped." if pid else "The background index isn't running.")
        return 0

    inside = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    session = str(getattr(args, "session", None) or inside)
    words = " ".join(args.words).split()
    hosts = hosts_for(cfg)
    _, scanned = load_index(hosts)
    # This machine takes a fraction of a second. Others wait for the background index
    # unless they have never been read.
    failed = refresh(cfg, [h for h in hosts if h == LOCAL or args.refresh or h not in scanned])
    ensure_indexer(cfg, config)
    chats, scanned = load_index(hosts)
    results = search(chats, words)[: max(1, args.limit)]
    hide = stream_redacted(session or None)

    if args.json:
        keys = ("agent", "host", "id", "title", "cwd", "updated", "live")
        rows = [{k: c[k] for k in keys} for c in results]
        if hide:
            rows = [{**r, "title": "", "cwd": "", "redacted": True} for r in rows]
        print(json.dumps(rows, indent=2))
        return 0
    for h in failed:
        when = f"showing its chats from {_age(scanned[h])} ago" if h in scanned else "not searched"
        print(f"Can't reach {h}: {when}.", file=sys.stderr)
    if not results:
        print("No chats found." if not words else f"No chat mentions {' '.join(words)!r}.")
        return 1

    pick = args.open
    if pick is None:
        _print_results(results, words, hide=hide)
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return 0
        while pick is None:
            try:
                raw = input("Enter resumes 1, or type a number, q to quit: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if raw in ("q", "n", "no"):
                return 0
            pick = 1 if not raw else int(raw) if raw.isdigit() and 1 <= int(raw) <= len(results) else None
    if not 1 <= pick <= len(results):
        print(f"There are only {len(results)} results.", file=sys.stderr)
        return 2
    return open_chat(cfg, results[pick - 1], session, config, here=bool(getattr(args, "here", False)))
