"""Open a second pane when a session forks, halving the source pane so both stay visible.

- Claude ``/fork`` copies the conversation into a *background* session and keeps the
  original in this pane. Its SessionStart hook (``source: "fork"``) runs from Claude's
  background process, so the new pane attaches to the copy (``claude --resume <copy>``).
  Hooks from that copy still carry the original pane's ``ZELLIJ_PANE_ID``, so the copy's
  session ID is registered to the new pane and hook events are redirected there.
- Claude ``/branch`` switches this pane into the copy; the new pane resumes the original.
- Antigravity ``/fork`` switches this pane into the copy too (it fires no hook, but writes
  ``/fork`` to its history file, which the agy watcher tails); the new pane resumes the
  original conversation. agy writes that line even when the fork fails (``/fork <text>``
  reads the text as a project ID), so the pane opens only once agy's log confirms it.

The fork pane splits the source pane vertically (side by side, leaving the rest of the
grid untouched) and restores focus afterward. The eye daemon re-reads pane geometry and
agent badges every 0.35 s, so gaze/voice targeting follows automatically.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import argparse

from panemog.state import (
    load_pane_state,
    log,
    normalize_pane_id,
    pane_state_path,
    save_pane_state,
    state_dir,
)

_BG_PARENT_RE = re.compile(r"\bbg-spare\b|\s--bg(?:\s|$)|\bbg-session\b")
_REGISTRY_MAX = 64


def forks_enabled(cfg: dict[str, Any]) -> bool:
    return bool((cfg.get("forks") or {}).get("auto_pane", True))


# -- session -> pane registry (for Claude background forks) -------------------------
# Global, not per Zellij session: a /fork copy runs in a pre-started Claude process whose
# ZELLIJ_* env belongs to whoever started that process, so it can't be trusted at all.
def _registry_path() -> Path:
    return state_dir() / "forks.json"


def load_registry() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_registry_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(k): {"session": str(v.get("session") or ""), "pane": str(v.get("pane") or "")}
        for k, v in data.items()
        if isinstance(v, dict)
    }


def register_session_pane(session: str, session_id: str, pane_id: str) -> None:
    if not session_id or not pane_id:
        return
    reg = load_registry()
    reg.pop(session_id, None)
    reg[session_id] = {"session": session, "pane": pane_id}
    while len(reg) > _REGISTRY_MAX:
        reg.pop(next(iter(reg)))
    path = _registry_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def resolve_hook_target(session_id: str, env_session: str, env_pane: str) -> tuple[str, str]:
    """(session, pane) a hook event belongs to: a registered fork pane if still around."""
    if session_id:
        t = load_registry().get(session_id)
        if t and t["pane"] and pane_state_path(t["session"], t["pane"]).is_file():
            return t["session"], t["pane"]
    return env_session, env_pane


def is_registered(session_id: str) -> bool:
    return bool(session_id) and session_id in load_registry()


_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SID_FIELD_RE = re.compile(r'"session_?[iI]d"\s*:\s*"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"')


def fork_source_ids(transcript_path: str, own_sid: str, max_bytes: int = 4_000_000) -> list[str]:
    """Session IDs the fork's transcript was copied from (most frequent first)."""
    try:
        with open(transcript_path, "rb") as f:
            text = f.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return []
    counts: dict[str, int] = {}
    for m in _SID_FIELD_RE.finditer(text):
        sid = m.group(1)
        if sid != own_sid:
            counts[sid] = counts.get(sid, 0) + 1
    ranked = sorted(counts, key=lambda k: -counts[k])
    # Newer Claude Code rewrites every sessionId field in the fork's copy to the fork's
    # own ID. The parent's ID still appears elsewhere (tool-result paths, attachment
    # IDs such as "local_<id>"), so fall back to any other session-shaped ID.
    loose: dict[str, int] = {}
    for m in _UUID_RE.finditer(text):
        sid = m.group(0)
        if sid != own_sid and sid not in counts:
            loose[sid] = loose.get(sid, 0) + 1
    return ranked + sorted(loose, key=lambda k: -loose[k])


def find_claude_pane(session_ids: list[str], list_states_fn: Any = None) -> dict[str, Any] | None:
    """The Claude pane (any Zellij session) currently showing one of ``session_ids``."""
    from panemog.state import list_pane_states

    states = [st for st in (list_states_fn or list_pane_states)(None) if st.get("agent") == "claude"]
    for sid in session_ids:
        for st in states:
            if str(st.get("session_id") or "") == sid and st.get("pane_id") and st.get("session"):
                return st
    return None


# -- process ancestry -------------------------------------------------------------
def _proc_command(pid: int) -> tuple[int, str]:
    try:
        out = subprocess.run(
            ["ps", "-o", "ppid=,command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=2,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 0, ""
    parts = out.split(None, 1)
    if not parts:
        return 0, ""
    try:
        return int(parts[0]), parts[1] if len(parts) > 1 else ""
    except ValueError:
        return 0, ""


def hook_from_background_session(pid: int | None = None) -> bool:
    """True when this hook runs under a Claude background session (``/fork`` copies)."""
    pid = os.getppid() if pid is None else pid
    for _ in range(3):  # the hook may sit under a shell or the mog wrapper
        if pid <= 1:
            return False
        ppid, cmd = _proc_command(pid)
        if not cmd:
            return False
        if _BG_PARENT_RE.search(cmd):
            return True
        if re.search(r"(^|/)claude(\s|$)", cmd.split(None, 1)[0] + " "):
            return False  # reached the agent itself: a foreground session
        pid = ppid
    return False


# -- spawning the pane --------------------------------------------------------------
def spawn_fork_pane(
    session: str,
    *,
    source_pane: str,
    agent: str,
    resume_id: str,
    cwd: str,
    title: str,
    panemog_cmd: str | None = None,
    config_override: str | None = None,
    transcript_path: str = "",
) -> None:
    """Open the fork pane from a detached helper so the hook returns immediately."""
    if panemog_cmd and os.path.isfile(panemog_cmd) and os.access(panemog_cmd, os.X_OK):
        base = [panemog_cmd]
    else:
        base = [sys.executable, "-m", "panemog"]
    cmd = base + [
        "_fork-pane", "--session", session, "--source-pane", source_pane,
        "--agent", agent, "--resume", resume_id, "--cwd", cwd or os.getcwd(),
        "--title", title or "",
    ]
    if transcript_path:
        cmd += ["--transcript", transcript_path]
    if config_override:
        cmd += ["--config", config_override]
    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    for k in ("ZELLIJ_PANE_ID",):  # the helper is not "in" the source pane
        env.pop(k, None)
    try:
        subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        log(f"[{session or '?'}:{source_pane or '?'}] {agent} fork -> opening pane for {resume_id[:8]}")
    except OSError as exc:
        log(f"[{session}:{source_pane}] {agent} fork pane spawn failed: {exc!r}")


def fork_title(title: str) -> str:
    t = (title or "").strip()
    if not t or t.startswith("○") or t.lower() in ("new session",):
        return "fork"
    return t if t.endswith(" ⑂") else f"{t} ⑂"


_CELL_ASPECT_RATIO = 2.2


def _term_pane_id(pane_id: str) -> str:
    norm = normalize_pane_id(pane_id)
    return f"terminal_{norm}" if norm else ""


def pick_fork_split_direction(cfg: dict[str, Any], pane_info: dict[str, Any] | None) -> str:
    """Pick ``'right'`` (default, side by side) or ``'down'`` to halve ``pane_info``."""
    pref = str((cfg.get("forks") or {}).get("split_direction") or "right").strip().lower()
    if pref in ("right", "down"):
        return pref
    if pref == "auto" and pane_info:
        try:
            cols = int(pane_info.get("pane_columns") or 0)
            rows = int(pane_info.get("pane_rows") or 0)
        except (TypeError, ValueError):
            cols, rows = 0, 0
        if cols > 0 and rows > 0:
            return "right" if cols >= rows * _CELL_ASPECT_RATIO else "down"
    return "right"


def cmd_fork_pane(args: argparse.Namespace, *, panemog_bin: str, balance_fn: Any = None) -> int:
    """``mog _fork-pane``: halve ``--source-pane`` and open a pane resuming ``--resume``."""
    from panemog.adder import _count_active_tiled_panes
    from panemog.config import format_pane_title, get_agent_config, load_config
    from panemog.zellij import focus_pane_id, list_panes, new_pane, pane_display_title

    cfg = load_config(getattr(args, "config", None))
    if getattr(args, "transcript", None) and not args.source_pane:
        src = None
        deadline = time.monotonic() + 15.0
        while src is None and time.monotonic() < deadline:
            src = find_claude_pane(fork_source_ids(args.transcript, args.resume))
            if src is None:
                time.sleep(0.5)
        if src is None:
            log(f"claude fork {args.resume[:8]}: source pane not found; not opening a pane")
            return 1
        args.session, args.source_pane = str(src["session"]), str(src["pane_id"])
        args.cwd = args.cwd or str(src.get("cwd") or "")
        args.title = str(src.get("title") or "")
    session = args.session
    agent = args.agent
    slot = _count_active_tiled_panes(session) + 1
    title = fork_title(args.title)
    cmd = [
        panemog_bin, "_pane", "--agent", agent, "--slot", str(slot), "--cwd", args.cwd,
        "--attach" if getattr(args, "transcript", None) else "--resume", args.resume,
        "--title", title,
    ]
    if getattr(args, "config", None):
        cmd += ["--config", str(args.config)]
    label = str(get_agent_config(cfg, agent).get("label") or agent)
    name = format_pane_title(
        cfg,
        agent,
        "idle",
        pane_display_title(cfg, session, "", agent, title or f"{label} · {slot}", slot=slot),
    )

    norm_src = normalize_pane_id(args.source_pane)
    src_term_id = _term_pane_id(args.source_pane)
    try:
        panes = list_panes(session) or []
    except Exception:
        panes = []
    src_info = next(
        (
            p
            for p in panes
            if not p.get("is_plugin")
            and normalize_pane_id(p.get("id", "")) == norm_src
            and norm_src
        ),
        None,
    )
    prev_focused_norm = next(
        (
            normalize_pane_id(p.get("id", ""))
            for p in panes
            if not p.get("is_plugin") and p.get("is_focused") and p.get("id") is not None
        ),
        "",
    )
    direction = pick_fork_split_direction(cfg, src_info)

    switched_focus = False
    if src_term_id and not (src_info and src_info.get("is_focused")):
        try:
            switched_focus = bool(focus_pane_id(session, src_term_id))
        except Exception:
            switched_focus = False

    ok, pane_or_err = new_pane(session, cmd, cwd=args.cwd, name=name, direction=direction)
    if not ok:
        if switched_focus and prev_focused_norm and prev_focused_norm != norm_src:
            try:
                focus_pane_id(session, f"terminal_{prev_focused_norm}")
            except Exception:
                pass
        log(f"[{session}:{args.source_pane}] fork pane failed: {pane_or_err}")
        return 1
    log(f"[{session}:{args.source_pane}] {agent} fork pane {pane_or_err} ({direction}) <- {args.resume[:8]}")
    try:
        from panemog.atari_sfx import play_cue

        play_cue("pane_add", cfg)
    except Exception:
        pass
    if balance_fn is not None and bool((cfg.get("forks") or {}).get("rebalance", False)):
        try:
            import argparse

            balance_fn(argparse.Namespace(session=session, rows=None, cols=None, dry_run=False, config=getattr(args, "config", None)))
        except Exception as exc:
            log(f"[{session}] fork pane balance failed: {exc!r}")
    # Keep typing where you were: the fork pane halves the source pane, focus stays put.
    time.sleep(0.15)
    restore_id = f"terminal_{prev_focused_norm}" if prev_focused_norm else src_term_id
    if restore_id:
        try:
            focus_pane_id(session, restore_id)
        except Exception:
            pass
    return 0


# -- per-agent entry points ---------------------------------------------------------
def handle_claude_fork(
    cfg: dict[str, Any],
    session: str,
    pane_id: str,
    sid: str,
    cwd: str,
    panemog_cmd: str,
    config_override: str | None = None,
    *,
    transcript_path: str = "",
    from_background: bool | None = None,
) -> bool:
    """React to a Claude ``SessionStart`` with ``source: "fork"``.

    Returns True when the event belongs to a background copy and must not touch this
    pane's state (``/fork``); False when this pane itself moved to the copy (``/branch``).
    """
    if is_registered(sid):
        return False
    bg = hook_from_background_session() if from_background is None else from_background
    if bg:
        # The copy's env is junk (pre-started process), and its transcript is still being
        # written: the detached helper finds the source pane from it once it lands.
        if transcript_path and forks_enabled(cfg):
            spawn_fork_pane("", source_pane="", agent="claude", resume_id=sid, cwd=cwd, title="",
                            panemog_cmd=panemog_cmd, config_override=config_override,
                            transcript_path=transcript_path)
        return True
    st = load_pane_state(session, pane_id)
    prev = str(st.get("session_id") or "")
    title = str(st.get("title") or "")
    eff_cwd = cwd or str(st.get("cwd") or "")
    if prev and prev != sid and forks_enabled(cfg):
        spawn_fork_pane(session, source_pane=pane_id, agent="claude", resume_id=prev, cwd=eff_cwd,
                        title=title, panemog_cmd=panemog_cmd, config_override=config_override)
    return False


def is_fork_history_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if str(entry.get("display") or "").strip().lower().split(" ")[0] != "/fork":
        return False
    if str(entry.get("type") or "slash_command") != "slash_command":
        return False
    return bool(str(entry.get("conversationId") or "").strip())


def agy_log_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "log"


_GLOG_TIME = re.compile(r"^[IWEF](\d{2})(\d{2}) (\d{2}):(\d{2}):(\d{2})\.(\d+)")


def _glog_epoch(line: str, year: int) -> float | None:
    m = _GLOG_TIME.match(line)
    if not m:
        return None
    mon, day, hh, mm, ss, frac = m.groups()
    try:
        base = time.mktime((year, int(mon), int(day), int(hh), int(mm), int(ss), 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    return base + float(f"0.{frac}")


def agy_fork_outcome(
    conv: str,
    entry_ts_ms: float | None,
    *,
    log_dir: Path | None = None,
    wait: float = 3.0,
    poll: float = 0.1,
    window: float = 15.0,
    sleep_fn: Any = time.sleep,
) -> str | None:
    """Did agy's ``/fork`` of ``conv`` succeed? Reads agy's own CLI log.

    agy writes the ``/fork`` history line even when the fork fails (for example
    ``/fork <text>``, where agy reads the text as a target project ID), so the history
    line alone is not proof. Returns ``"ok"`` on ``Forked conversation <conv> -> ...``,
    ``"failed"`` on ``fork failed``, and None when the log shows neither in time.
    """
    d = log_dir or agy_log_dir()
    ref = (entry_ts_ms / 1000.0) if entry_ts_ms else time.time()
    year = time.localtime(ref).tm_year
    start_marker = f"Forking conversation {conv}"
    ok_marker = f"Forked conversation {conv} ->"
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        try:
            logs = [f for f in d.glob("cli-*.log") if f.stat().st_mtime >= ref - window]
        except OSError:
            logs = []
        for f in logs:
            try:
                with f.open("rb") as fh:
                    fh.seek(max(0, f.stat().st_size - 512_000))
                    lines = fh.read().decode("utf-8", errors="replace").splitlines()
            except OSError:
                continue
            started = False
            for ln in lines:
                if start_marker in ln:
                    at = _glog_epoch(ln, year)
                    started = at is not None and abs(at - ref) <= window
                    continue
                if not started:
                    continue
                if ok_marker in ln:
                    return "ok"
                if "fork failed" in ln:
                    return "failed"
        if time.monotonic() >= deadline:
            return None
        sleep_fn(poll)


AGY_FORK_ARGS_NOTICE = "agy reads /fork <text> as a project ID: send /fork alone"


def _fork_has_args(entry: dict[str, Any]) -> bool:
    return len(str(entry.get("display") or "").strip().split(None, 1)) > 1


def show_agy_fork_args_notice(
    session: str,
    conv: str,
    *,
    list_states_fn: Any = None,
    rename_fn: Any = None,
    hold: float = 8.0,
    timer_fn: Any = None,
) -> str | None:
    """Flash a title notice on the agy pane whose ``/fork <text>`` failed, then restore it."""
    from panemog.state import list_pane_states

    for st in (list_states_fn or list_pane_states)(session):
        if st.get("agent") != "agy" or str(st.get("session_id") or "") != conv:
            continue
        pane = str(st.get("pane_id") or "").strip()
        if not pane:
            continue
        if rename_fn is None:
            from panemog.zellij import rename_pane as rename_fn
        title = str(st.get("title") or "")
        rename_fn(session, pane, f"⚠ {AGY_FORK_ARGS_NOTICE}")
        if title:
            if timer_fn is None:
                import threading

                def timer_fn(delay: float, fn: Any) -> None:
                    t = threading.Timer(delay, fn)
                    t.daemon = True
                    t.start()
            timer_fn(hold, lambda: rename_fn(session, pane, title))
        return pane
    return None


def apply_agy_fork_entry(
    session: str,
    cfg: dict[str, Any],
    entry: dict[str, Any],
    *,
    panemog_cmd: str | None = None,
    config_override: str | None = None,
    list_states_fn: Any = None,
    spawn_fn: Any = None,
    outcome_fn: Any = None,
    notice_fn: Any = None,
) -> list[str]:
    """agy ``/fork`` (live history line): open a pane resuming the original conversation."""
    if not is_fork_history_entry(entry) or not forks_enabled(cfg):
        return []
    from panemog.state import list_pane_states

    conv = str(entry.get("conversationId") or "").strip()
    ts = entry.get("timestamp")
    outcome = (outcome_fn or agy_fork_outcome)(conv, float(ts) if isinstance(ts, (int, float)) else None)
    if outcome == "failed":
        # The pane stayed on the original conversation: a second pane would just
        # open the same conversation twice.
        log(f"[{session}] agy fork of {conv[:8]} failed in agy (see its log); not opening a pane")
        if _fork_has_args(entry):
            (notice_fn or show_agy_fork_args_notice)(session, conv, list_states_fn=list_states_fn)
        return []
    if outcome is None:
        log(f"[{session}] agy fork of {conv[:8]}: no fork result in agy's log; opening a pane anyway")
    spawn = spawn_fn or spawn_fork_pane
    opened: list[str] = []
    for st in (list_states_fn or list_pane_states)(session):
        if st.get("agent") != "agy" or str(st.get("session_id") or "") != conv:
            continue
        pane = str(st.get("pane_id") or "").strip()
        if not pane:
            continue
        title = str(st.get("title") or "")
        spawn(session, source_pane=pane, agent="agy", resume_id=conv,
              cwd=str(st.get("cwd") or entry.get("workspace") or ""), title=title,
              panemog_cmd=panemog_cmd, config_override=config_override)
        # This pane now runs the copy: forget the old ID so the next hook just adopts the
        # new one (keeping the title) instead of treating it as a brand-new conversation.
        st["session_id"] = ""
        st["updated"] = time.time()
        save_pane_state(session, pane, st)
        opened.append(pane)
        break  # one conversation lives in one pane
    return opened
