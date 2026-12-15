"""Session activity log and sprint replay (`mog history`)."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import argparse

from panemog.config import load_config
from panemog.state import normalize_pane_id, state_dir
from panemog.timing import format_elapsed

MAX_HISTORY_BYTES = 512 * 1024
ROTATE_KEEP_LINES = 2500

_SINCE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhdw])$")
_UNIT_SECONDS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}


def history_log_path() -> Path:
    """Return the path to the persistent activity JSONL log."""
    return state_dir() / "history.jsonl"


def elapsed_since(status_since: Any, now: float) -> float | None:
    """Return non-negative elapsed seconds since ``status_since``, or None if unset."""
    if status_since is None or status_since == "" or isinstance(status_since, bool):
        return None
    try:
        start = float(status_since)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(start) or not math.isfinite(now):
        return None
    return max(0.0, now - start)


def _safe_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _rotate_history_file(path: Path, keep_lines: int = ROTATE_KEEP_LINES) -> None:
    """Atomically trim ``path`` to the newest ``keep_lines`` non-empty lines."""
    content = path.read_text(encoding="utf-8", errors="replace")
    lines = [ln for ln in content.splitlines() if ln.strip()]
    tail = lines[-keep_lines:] if keep_lines > 0 else []
    new_text = ("\n".join(tail) + "\n") if tail else ""

    import tempfile

    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-history-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def record_event(
    session: str,
    pane_id: str,
    agent: str,
    kind: str,
    *,
    title: str = "",
    duration: float | None = None,
    cwd: str = "",
    ts: float | None = None,
) -> None:
    """Append one compact JSON activity event to ``history.jsonl``; never raises."""
    event_ts = _safe_float(ts)
    if event_ts is None:
        event_ts = time.time()

    record: dict[str, Any] = {
        "ts": event_ts,
        "session": str(session or ""),
        "pane_id": str(pane_id or ""),
        "agent": str(agent or ""),
        "kind": str(kind or ""),
        "title": str(title or ""),
        "cwd": str(cwd or ""),
    }
    dur_val = _safe_float(duration)
    if dur_val is not None:
        record["duration"] = round(max(0.0, dur_val), 3)

    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    path = history_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(line)
        if path.stat().st_size > MAX_HISTORY_BYTES:
            _rotate_history_file(path, keep_lines=ROTATE_KEEP_LINES)
    except OSError:
        pass


def record_state_event(
    session: str,
    pane_id: str,
    agent: str,
    kind: str,
    state: dict[str, Any],
    *,
    since: Any = None,
    now: float | None = None,
    cwd: str = "",
) -> None:
    """Record an activity event derived from a pane state transition."""
    ts = time.time() if now is None else now
    dur = elapsed_since(since, ts) if since is not None else None
    record_event(
        session,
        pane_id,
        agent,
        kind,
        title=str(state.get("title") or ""),
        duration=dur,
        cwd=str(state.get("cwd") or cwd or ""),
        ts=ts,
    )


def parse_since(spec: str, *, now: float | None = None) -> float:
    """Parse ``today``, ``yesterday``, or a relative duration (e.g. ``2h``, ``7d``)."""
    if not isinstance(spec, str):
        raise ValueError(f"Invalid --since spec: {spec!r}")
    cur = time.time() if now is None else _safe_float(now)
    if cur is None:
        raise ValueError("Invalid reference timestamp")

    cleaned = spec.strip().lower()
    if not cleaned:
        raise ValueError("Time spec cannot be empty")

    if cleaned == "today":
        midnight = datetime.fromtimestamp(cur).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return midnight.timestamp()

    if cleaned == "yesterday":
        midnight = datetime.fromtimestamp(cur).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=1)
        return midnight.timestamp()

    match = _SINCE_RE.match(cleaned)
    if not match:
        raise ValueError(
            f"Invalid --since spec {spec!r}; expected 'today', 'yesterday', "
            "or a relative duration like '30m', '2h', '1d', '7d'."
        )

    amount = float(match.group(1))
    unit = match.group(2)
    if not math.isfinite(amount):
        raise ValueError(f"Invalid duration in --since spec: {spec!r}")
    return cur - (amount * _UNIT_SECONDS[unit])


def _event_ts(event: dict[str, Any]) -> float:
    ts = _safe_float(event.get("ts"))
    return ts if ts is not None else 0.0


def read_history(
    *,
    session: str | None = None,
    pane_id: str | None = None,
    agent: str | None = None,
    since_ts: float | None = None,
    limit: int | None = 50,
) -> list[dict[str, Any]]:
    """Read and filter ``history.jsonl`` safely, returning newest entries chronologically."""
    path = history_log_path()
    if not path.is_file():
        return []

    sess_filter = session.strip() if isinstance(session, str) and session.strip() else None
    pane_filter = (
        normalize_pane_id(pane_id)
        if pane_id is not None and str(pane_id).strip()
        else None
    )
    agent_filter = agent.strip().lower() if isinstance(agent, str) and agent.strip() else None
    since_val = _safe_float(since_ts)

    events: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for raw_line in f:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    continue
                if not isinstance(parsed, dict):
                    continue

                ev_ts = _safe_float(parsed.get("ts"))
                if since_val is not None:
                    if ev_ts is None or ev_ts < since_val:
                        continue
                if sess_filter is not None and str(parsed.get("session") or "") != sess_filter:
                    continue
                if (
                    pane_filter is not None
                    and normalize_pane_id(str(parsed.get("pane_id") or "")) != pane_filter
                ):
                    continue
                if (
                    agent_filter is not None
                    and str(parsed.get("agent") or "").strip().lower() != agent_filter
                ):
                    continue

                events.append(parsed)
    except OSError:
        return []

    events.sort(key=_event_ts)
    if limit is not None:
        if limit <= 0:
            return []
        return events[-limit:]
    return events


def _repo_name(cwd: str) -> str:
    raw = str(cwd or "").strip()
    if not raw:
        return ""
    p = Path(raw)
    if raw in ("/", "~") or p == Path.home():
        return ""
    return p.name or raw


def summarize_history(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute sprint replay aggregates over ``events``."""
    turns_completed = 0
    waits_resolved = 0
    clears = 0
    total_active = 0.0
    total_wait = 0.0
    by_agent: dict[str, dict[str, Any]] = {}
    repos: list[str] = []
    seen_repos: set[str] = set()
    titles: list[str] = []
    seen_titles: set[str] = set()
    valid_events = 0

    for ev in events:
        if not isinstance(ev, dict):
            continue
        valid_events += 1
        kind = str(ev.get("kind") or "")
        agent = str(ev.get("agent") or "").strip()
        dur = _safe_float(ev.get("duration"))
        dur_pos = max(0.0, dur) if dur is not None else 0.0

        agent_stats: dict[str, Any] | None = None
        if agent:
            agent_stats = by_agent.setdefault(
                agent,
                {
                    "events": 0,
                    "turns_completed": 0,
                    "waits_resolved": 0,
                    "clears": 0,
                    "active_seconds": 0.0,
                    "wait_seconds": 0.0,
                },
            )
            agent_stats["events"] += 1

        if kind == "turn_done":
            turns_completed += 1
            total_active += dur_pos
            if agent_stats is not None:
                agent_stats["turns_completed"] += 1
                agent_stats["active_seconds"] += dur_pos
        elif kind == "waiting_resolved":
            waits_resolved += 1
            total_wait += dur_pos
            if agent_stats is not None:
                agent_stats["waits_resolved"] += 1
                agent_stats["wait_seconds"] += dur_pos
        elif kind == "cleared":
            clears += 1
            if agent_stats is not None:
                agent_stats["clears"] += 1

        repo = _repo_name(str(ev.get("cwd") or ""))
        if repo and repo not in seen_repos:
            seen_repos.add(repo)
            repos.append(repo)

        title = str(ev.get("title") or "").strip()
        if title and title.lower() != "new session" and title not in seen_titles:
            seen_titles.add(title)
            titles.append(title)

    for stats in by_agent.values():
        stats["active_seconds"] = round(stats["active_seconds"], 2)
        stats["wait_seconds"] = round(stats["wait_seconds"], 2)

    return {
        "total_events": valid_events,
        "turns_completed": turns_completed,
        "waits_resolved": waits_resolved,
        "clears": clears,
        "total_active_seconds": round(total_active, 2),
        "total_wait_seconds": round(total_wait, 2),
        "by_agent": by_agent,
        "repos": repos,
        "titles": titles,
    }


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return text[: max_chars - 1] + "…"


def _format_summary_lines(summary: dict[str, Any]) -> list[str]:
    turns = int(summary.get("turns_completed") or 0)
    waits = int(summary.get("waits_resolved") or 0)
    clears = int(summary.get("clears") or 0)
    active_str = format_elapsed(float(summary.get("total_active_seconds") or 0.0))
    wait_str = format_elapsed(float(summary.get("total_wait_seconds") or 0.0))

    lines = [
        f"Summary: {turns} {'turn' if turns == 1 else 'turns'} · "
        f"{waits} {'wait' if waits == 1 else 'waits'} resolved · "
        f"{clears} {'clear' if clears == 1 else 'clears'} · "
        f"{active_str} active · {wait_str} waiting"
    ]

    by_agent = summary.get("by_agent") or {}
    if by_agent:
        parts = [
            f"{ag} ({info['turns_completed']}t, {format_elapsed(info['active_seconds'])})"
            for ag, info in by_agent.items()
        ]
        lines.append(f"Agents:  {', '.join(parts)}")

    repos = summary.get("repos") or []
    if repos:
        lines.append(f"Repos:   {', '.join(repos)}")

    titles = summary.get("titles") or []
    if titles:
        shown = titles[:8]
        extra = len(titles) - len(shown)
        suffix = f" (+{extra} more)" if extra > 0 else ""
        lines.append(f"Titles:  {', '.join(shown)}{suffix}")

    return lines


def _stream_mask_history(
    events: list[dict[str, Any]],
    summary: dict[str, Any],
    session: str,
) -> tuple[bool, list[dict[str, Any]], dict[str, Any], int, int]:
    """Mask titles and folders under stream privacy for ``session`` or any event's session.

    Returns ``(redacted, events, summary, repo_count, title_count)``; events keep pane,
    agent, kind and timing, titles become the pane header's slot label.
    """
    from panemog.redact import mask_pane_record, stream_redacted
    from panemog.state import load_pane_state

    sessions = {session} | {str(ev.get("session") or "") for ev in events}
    flags = {sess: stream_redacted(sess or None) for sess in sessions}
    if not any(flags.values()):
        return False, events, summary, 0, 0

    def _slot(ev: dict[str, Any]) -> Any:
        try:
            st = load_pane_state(str(ev.get("session") or session), normalize_pane_id(str(ev.get("pane_id") or "")))
        except Exception:
            return None
        return st.get("slot") if isinstance(st, dict) else None

    masked = [mask_pane_record(ev, slot=_slot(ev)) for ev in events]
    repo_count = len(summary.get("repos") or [])
    title_count = len(summary.get("titles") or [])
    return True, masked, {**summary, "repos": [], "titles": []}, repo_count, title_count


def _print_hidden_counts(redacted: bool, repo_count: int, title_count: int) -> None:
    if not redacted:
        return
    from panemog.redact import STREAM_HIDDEN

    if repo_count:
        print(f"Repos:   {repo_count} ({STREAM_HIDDEN})")
    if title_count:
        print(f"Titles:  {title_count} ({STREAM_HIDDEN})")


def cmd_history(args: argparse.Namespace) -> int:
    """CLI handler for ``mog history``."""
    cfg = load_config(getattr(args, "config", None))

    raw_session = getattr(args, "session", None)
    session_filter = str(raw_session).strip() or None if raw_session is not None else None
    raw_pane = getattr(args, "pane", None)
    pane_filter = str(raw_pane).strip() or None if raw_pane is not None else None
    raw_agent = getattr(args, "agent", None)
    agent_filter = str(raw_agent).strip() or None if raw_agent is not None else None

    today = bool(getattr(args, "today", False))
    since_spec = getattr(args, "since", None)
    show_summary = bool(getattr(args, "summary", False)) or today
    as_json = bool(getattr(args, "json", False))

    raw_limit = getattr(args, "limit", 40)
    limit = 40 if raw_limit is None else int(raw_limit)
    if limit < 0:
        print("Error: --limit must be >= 0.", file=sys.stderr)
        return 2

    since_ts: float | None = None
    if since_spec:
        try:
            since_ts = parse_since(str(since_spec))
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
    elif today:
        since_ts = parse_since("today")

    events = read_history(
        session=session_filter,
        pane_id=pane_filter,
        agent=agent_filter,
        since_ts=since_ts,
        limit=limit,
    )
    summary = summarize_history(events)
    # History has no session of its own unless filtered; stream mode follows the
    # filter, then $ZELLIJ_SESSION_NAME, then the configured grid session.
    stream_session = (
        session_filter
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    redacted, events, summary, repo_count, title_count = _stream_mask_history(
        events, summary, stream_session
    )

    if as_json:
        payload: dict[str, Any] = {
            "events": events,
            "summary": summary,
            "count": len(events),
        }
        if redacted:
            payload["redacted"] = True
        if session_filter:
            payload["session"] = session_filter
        if pane_filter:
            payload["pane_id"] = pane_filter
        if agent_filter:
            payload["agent"] = agent_filter
        if since_ts is not None:
            payload["since_ts"] = since_ts
        print(json.dumps(payload, indent=2))
        return 0

    if not events:
        print("No activity recorded.")
        if show_summary:
            for line in _format_summary_lines(summary):
                print(line)
            _print_hidden_counts(redacted, repo_count, title_count)
        return 0

    print(
        f"{'TIME':<5}  {'PANE':<4}  {'AGENT':<7}  {'EVENT':<16}  "
        f"{'DUR':<7}  {'TITLE':<24}  {'REPO'}"
    )
    for ev in events:
        ts_val = _event_ts(ev)
        hhmm = time.strftime("%H:%M", time.localtime(ts_val)) if ts_val > 0 else "--:--"
        pane = normalize_pane_id(str(ev.get("pane_id") or "")) or "-"
        agent = str(ev.get("agent") or "-")
        kind = str(ev.get("kind") or "-")
        dur_raw = _safe_float(ev.get("duration"))
        dur = format_elapsed(dur_raw) if dur_raw is not None else "-"
        title = _truncate(str(ev.get("title") or "-"), 24)
        repo = _repo_name(str(ev.get("cwd") or "")) or "-"
        print(
            f"{hhmm:<5}  {pane:<4}  {agent:<7}  {kind:<16}  "
            f"{dur:<7}  {title:<24}  {repo}"
        )

    if show_summary:
        print("---")
        for line in _format_summary_lines(summary):
            print(line)
        _print_hidden_counts(redacted, repo_count, title_count)

    return 0
