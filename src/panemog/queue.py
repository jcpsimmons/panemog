"""Per-pane auto-pilot prompt queue (`mog queue`)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import inspect
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Callable, Iterator
import uuid

from panemog import sender as _sender_mod
from panemog.config import load_config
from panemog.history import record_state_event
from panemog.redact import STREAM_HIDDEN, stream_label, stream_query, stream_redacted
from panemog.sender import format_terminal_pane_id, resolve_target_panes, send_to_pane
from panemog.state import (
    _safe_segment,
    list_pane_states,
    load_pane_state,
    log,
    normalize_pane_id,
    save_pane_state,
    state_dir,
)
from panemog.timing import transition_status
from panemog.zellij import list_panes

DEFAULT_SETTLE_SECONDS = 2.5
READY_STATUSES = frozenset({"done", "idle", "fresh"})
_STATUS_KEYWORDS = frozenset({"working", "idle", "waiting", "fresh", "all"})
_ORIG_SEND_TO_PANE = _sender_mod.send_to_pane

__all__ = [
    "DEFAULT_SETTLE_SECONDS",
    "READY_STATUSES",
    "clear_queue",
    "cmd_queue",
    "enqueue_prompt",
    "load_queues",
    "process_queues_once",
    "queue_path",
    "set_queue_paused",
]


def queue_path(session: str) -> Path:
    """Return the JSON queue file path for ``session``."""
    safe_session = _safe_segment(session or "default")
    return state_dir() / "queues" / f"{safe_session}.json"


def _queue_lock_path(path: Path) -> Path:
    return path.parent / f".{path.name}.lock"


@contextmanager
def _queue_lock(session: str, *, shared: bool = False) -> Iterator[Path]:
    """Acquire an ``fcntl.flock`` lock on the session queue lockfile."""
    path = queue_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _queue_lock_path(path)
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), mode)
        try:
            yield path
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-queue-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _safe_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _require_pane_id(pane_id: str | int) -> str:
    norm = normalize_pane_id(pane_id)
    if not norm:
        raise ValueError("Pane ID cannot be empty.")
    return norm


def _numeric_pane_sort_key(pane_id: str) -> tuple[int, str]:
    try:
        return (int(pane_id), pane_id)
    except (TypeError, ValueError):
        return (sys.maxsize, pane_id)


def _normalize_item(raw_item: Any) -> dict[str, Any] | None:
    if not isinstance(raw_item, dict):
        return None
    raw_text = raw_item.get("text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None
    raw_id = str(raw_item.get("id") or "").strip()
    added_at = _safe_float(raw_item.get("added_at"))
    return {
        "id": raw_id or uuid.uuid4().hex[:12],
        "text": raw_text,
        "added_at": added_at if added_at is not None else 0.0,
    }


def _normalize_queue_data(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"panes": {}}
    raw_panes = raw.get("panes")
    if not isinstance(raw_panes, dict):
        return {"panes": {}}

    panes: dict[str, dict[str, Any]] = {}
    for raw_pid, raw_entry in raw_panes.items():
        norm_id = normalize_pane_id(str(raw_pid or ""))
        if not norm_id or not isinstance(raw_entry, dict):
            continue
        paused = bool(raw_entry.get("paused", False))
        raw_items = raw_entry.get("items")
        items: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for raw_item in raw_items:
                item = _normalize_item(raw_item)
                if item is not None:
                    items.append(item)

        if norm_id in panes:
            panes[norm_id]["paused"] = panes[norm_id]["paused"] or paused
            panes[norm_id]["items"].extend(items)
        else:
            panes[norm_id] = {"paused": paused, "items": items}

    return {"panes": panes}


def _read_queue_unlocked(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"panes": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"panes": {}}
    return _normalize_queue_data(raw)


def load_queues(session: str) -> dict[str, Any]:
    """Load persisted prompt queues for ``session`` safely under a shared lock."""
    path = queue_path(session)
    lock_path = _queue_lock_path(path)
    if not path.is_file() and not lock_path.exists():
        return {"panes": {}}
    with _queue_lock(session, shared=True) as locked_path:
        return _read_queue_unlocked(locked_path)


def enqueue_prompt(
    session: str,
    pane_id: str,
    text: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Append a prompt item to ``pane_id``'s FIFO queue in ``session``."""
    norm_id = _require_pane_id(pane_id)
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Prompt text cannot be empty.")

    ts = time.time() if now is None else _safe_float(now)
    if ts is None:
        raise ValueError("Invalid timestamp.")

    item: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "text": text,
        "added_at": ts,
    }

    with _queue_lock(session) as path:
        data = _read_queue_unlocked(path)
        entry = data["panes"].setdefault(norm_id, {"paused": False, "items": []})
        entry["items"].append(item)
        _atomic_write_json(path, data)

    return dict(item)


def clear_queue(session: str, pane_id: str | None = None) -> int:
    """Clear queued prompts for ``pane_id`` or all panes in ``session``; returns removed count."""
    target_id = _require_pane_id(pane_id) if pane_id is not None else None

    with _queue_lock(session) as path:
        data = _read_queue_unlocked(path)
        panes = data["panes"]
        if target_id is None:
            removed = sum(len(entry.get("items") or []) for entry in panes.values())
            if panes:
                data["panes"] = {}
                _atomic_write_json(path, data)
            return removed

        entry = panes.pop(target_id, None)
        removed = len(entry.get("items") or []) if isinstance(entry, dict) else 0
        if entry is not None:
            _atomic_write_json(path, data)
        return removed


def set_queue_paused(session: str, pane_id: str, paused: bool) -> dict[str, Any]:
    """Pause or resume automatic queue dispatch for ``pane_id`` in ``session``."""
    norm_id = _require_pane_id(pane_id)
    paused_flag = bool(paused)

    with _queue_lock(session) as path:
        data = _read_queue_unlocked(path)
        entry = data["panes"].setdefault(norm_id, {"paused": paused_flag, "items": []})
        entry["paused"] = paused_flag
        _atomic_write_json(path, data)
        return {
            "paused": bool(entry["paused"]),
            "items": [dict(item) for item in entry["items"]],
        }


def _parse_settle_seconds(cfg: dict[str, Any] | None) -> float:
    queue_cfg = (cfg or {}).get("queue")
    if not isinstance(queue_cfg, dict):
        return DEFAULT_SETTLE_SECONDS
    raw = queue_cfg.get("settle_seconds", DEFAULT_SETTLE_SECONDS)
    val = _safe_float(raw)
    if val is None or val < 0:
        return DEFAULT_SETTLE_SECONDS
    return val


def _extract_status_since(state: dict[str, Any]) -> float | None:
    since = _safe_float(state.get("status_since"))
    if since is not None:
        return since
    return _safe_float(state.get("updated"))


def _load_pane_state_any(session: str, pane_id: str) -> tuple[str, dict[str, Any]]:
    norm_id = normalize_pane_id(pane_id)
    candidates: list[str] = []
    for cand in (str(pane_id).strip(), norm_id, format_terminal_pane_id(norm_id)):
        if cand and cand not in candidates:
            candidates.append(cand)
    for key in candidates:
        st = load_pane_state(session, key)
        if st:
            return key, st

    for st in list_pane_states(session):
        st_pid = normalize_pane_id(str(st.get("pane_id") or ""))
        if norm_id and st_pid == norm_id:
            raw_key = str(st.get("pane_id") or norm_id).strip() or norm_id
            return raw_key, st
    return norm_id, {}


def _resolve_dispatch_fn(sender_fn: Callable[..., Any] | None) -> Callable[..., Any]:
    if sender_fn is not None:
        return sender_fn
    if send_to_pane is not _ORIG_SEND_TO_PANE:
        return send_to_pane
    return _sender_mod.send_to_pane


def _call_sender_fn(
    fn: Callable[..., Any],
    session: str,
    term_id: str,
    text: str,
) -> bool:
    try:
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        positional = [
            p
            for p in params
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        if not has_varargs and len(positional) == 2:
            return bool(fn(term_id, text))
    except (ValueError, TypeError):
        pass
    return bool(fn(session, term_id, text))


def _pop_dispatched_item(session: str, pane_id: str, item_id: str) -> int:
    """Remove dispatched ``item_id`` from ``pane_id`` under lock; returns remaining count."""
    with _queue_lock(session) as path:
        data = _read_queue_unlocked(path)
        entry = data["panes"].get(pane_id)
        if not isinstance(entry, dict):
            return 0
        items = entry.get("items") or []
        if items and items[0].get("id") == item_id:
            items.pop(0)
            _atomic_write_json(path, data)
        else:
            idx = next((i for i, it in enumerate(items) if it.get("id") == item_id), None)
            if idx is not None:
                items.pop(idx)
                _atomic_write_json(path, data)
        return len(items)


def _dispatch_item(
    session: str,
    norm_id: str,
    item: dict[str, Any],
    *,
    now: float,
    sender_fn: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Send ``item`` to ``norm_id``, update pane state, record history, and pop on success."""
    term_id = format_terminal_pane_id(norm_id)
    dispatch_fn = _resolve_dispatch_fn(sender_fn)

    try:
        ok = _call_sender_fn(dispatch_fn, session, term_id, item["text"])
    except Exception as exc:
        log(f"[{session}:{norm_id}] queue dispatch error for {item['id']}: {exc!r}")
        return None

    if not ok:
        log(f"[{session}:{norm_id}] queue dispatch failed for {item['id']}")
        return None

    remaining = _pop_dispatched_item(session, norm_id, item["id"])

    state_key, latest_state = _load_pane_state_any(session, norm_id)
    if not latest_state:
        latest_state = {
            "pane_id": norm_id,
            "session": session,
            "agent": "",
            "title": "",
            "cwd": "",
            "history": [],
        }
        state_key = norm_id

    prev_status = str(latest_state.get("status") or "")
    latest_state.pop("flash_token", None)
    latest_state.pop("flash_mode", None)
    latest_state.pop("focus_source", None)
    transition_status(latest_state, "working", now=now)
    latest_state["updated"] = now
    save_pane_state(session, state_key, latest_state)

    agent = str(latest_state.get("agent") or "")
    hist_pane_id = str(latest_state.get("pane_id") or norm_id)
    record_state_event(
        session,
        hist_pane_id,
        agent,
        "queue_dispatch",
        latest_state,
        now=now,
    )
    log(f"[{session}:{norm_id}] dispatched queued item {item['id']}")

    return {
        "session": session,
        "pane_id": norm_id,
        "term_id": term_id,
        "id": item["id"],
        "text": item["text"],
        "dispatched_at": now,
        "remaining": remaining,
        "agent": agent,
        "previous_status": prev_status,
    }


def process_queues_once(
    session: str,
    cfg: dict[str, Any],
    *,
    now: float | None = None,
    sender_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Inspect all pane queues in ``session`` and dispatch eligible head prompts once."""
    cur_now = time.time() if now is None else _safe_float(now)
    if cur_now is None:
        return []

    settle_seconds = _parse_settle_seconds(cfg)
    snapshot = load_queues(session)
    panes = snapshot.get("panes") or {}
    if not panes:
        return []

    dispatched: list[dict[str, Any]] = []
    for pane_id in sorted(panes.keys(), key=_numeric_pane_sort_key):
        entry = panes[pane_id]
        if entry.get("paused"):
            continue
        items = entry.get("items") or []
        if not items:
            continue

        _, state = _load_pane_state_any(session, pane_id)
        if not state:
            continue

        status = str(state.get("status") or "").strip().lower()
        if status not in READY_STATUSES:
            continue

        since = _extract_status_since(state)
        if since is None or (cur_now - since) < settle_seconds:
            continue

        result = _dispatch_item(
            session,
            pane_id,
            items[0],
            now=cur_now,
            sender_fn=sender_fn,
        )
        if result is not None:
            dispatched.append(result)

    if dispatched:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("working", cfg)
        except Exception:
            pass

    return dispatched


def _is_pane_id_target(target: str) -> bool:
    s = target.strip()
    if not s:
        return False
    if s.isascii() and s.isdigit():
        return True
    lower = s.lower()
    if lower.startswith("terminal_"):
        suffix = lower[len("terminal_") :]
        return suffix.isascii() and suffix.isdigit()
    return False


def _resolve_queue_target(session: str, target: str | None) -> tuple[str | None, str | None]:
    pane_id, err = _resolve_queue_target_raw(session, target)
    if err and target is not None and stream_redacted(session):
        # Never echo a typed title back in stream mode.
        err = err.replace(repr(target), repr(stream_query(str(target))))
    return pane_id, err


def _shown_item(item: dict[str, Any], redacted: bool) -> dict[str, Any]:
    """Queue item as printed: prompt text hidden in stream mode."""
    return {**item, "text": STREAM_HIDDEN} if redacted else item


def _resolve_queue_target_raw(
    session: str, target: str | None
) -> tuple[str | None, str | None]:
    cleaned = str(target).strip() if target is not None else ""
    if not cleaned:
        return None, "Target pane is required."

    if _is_pane_id_target(cleaned):
        norm_id = normalize_pane_id(cleaned)
        if not norm_id:
            return None, f"Invalid target pane ID: {target!r}."
        return norm_id, None

    lower = cleaned.lower()
    try:
        panes = list_panes(session)
    except RuntimeError:
        panes = []
    states = list_pane_states(session)

    if panes:
        state_map: dict[str, dict[str, Any]] = {}
        for st in states:
            pid = normalize_pane_id(str(st.get("pane_id") or ""))
            if pid:
                state_map[pid] = st

        live_candidates = [
            p
            for p in panes
            if not p.get("is_plugin")
            and not p.get("is_suppressed")
            and p.get("id") is not None
        ]
        exact = [
            p
            for p in live_candidates
            if str(
                state_map.get(normalize_pane_id(p["id"]), {}).get("title") or ""
            ).strip().lower()
            == lower
            or str(p.get("title") or "").strip().lower() == lower
        ]
        if len(exact) == 1:
            return normalize_pane_id(exact[0]["id"]), None

        if lower in _STATUS_KEYWORDS:
            matched = [
                p
                for p in live_candidates
                if lower
                in str(
                    state_map.get(normalize_pane_id(p["id"]), {}).get("title") or ""
                ).lower()
                or lower in str(p.get("title") or "").lower()
            ]
        else:
            matched = resolve_target_panes(panes, states, target=cleaned)

        if len(matched) == 1:
            return normalize_pane_id(matched[0]["id"]), None
        if len(matched) > 1:
            ids = ", ".join(normalize_pane_id(p["id"]) for p in matched)
            return None, f"Target {target!r} matched multiple panes ({ids}); pass a pane ID."
        return None, f"No matching pane found for {target!r} in session {session!r}."

    # Fallback when Zellij is unavailable: match against saved pane states.
    exact_states = [
        st
        for st in states
        if str(st.get("title") or "").strip().lower() == lower
        and normalize_pane_id(str(st.get("pane_id") or ""))
    ]
    if len(exact_states) == 1:
        return normalize_pane_id(str(exact_states[0]["pane_id"])), None

    sub_states = [
        st
        for st in states
        if lower in str(st.get("title") or "").lower()
        and normalize_pane_id(str(st.get("pane_id") or ""))
    ]
    if len(sub_states) == 1:
        return normalize_pane_id(str(sub_states[0]["pane_id"])), None
    if len(sub_states) > 1:
        ids = ", ".join(normalize_pane_id(str(st["pane_id"])) for st in sub_states)
        return None, f"Target {target!r} matched multiple panes ({ids}); pass a pane ID."
    return None, f"No matching pane found for {target!r} in session {session!r}."


def _extract_prompt_text(args: argparse.Namespace) -> str:
    for attr in ("prompt", "text", "message"):
        raw = getattr(args, attr, None)
        if raw is None:
            continue
        if isinstance(raw, str):
            return raw.strip()
        return " ".join(str(part) for part in raw).strip()
    return ""


def _resolve_session(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    raw = getattr(args, "session", None)
    if raw is not None and str(raw).strip():
        return str(raw).strip()
    env_sess = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    if env_sess:
        return env_sess
    return str(cfg.get("grid", {}).get("session") or "panemog")


def _resolve_cli_target(
    session: str, target: Any, action_label: str
) -> tuple[str | None, int]:
    if target is None or not str(target).strip():
        print(
            f"Error: target pane is required for 'mog queue {action_label}'.",
            file=sys.stderr,
        )
        return None, 2
    pane_id, err = _resolve_queue_target(session, str(target))
    if err or not pane_id:
        print(f"Error: {err}", file=sys.stderr)
        return None, 1
    return pane_id, 0


def _cmd_queue_add(
    args: argparse.Namespace, session: str, *, use_json: bool
) -> int:
    target = getattr(args, "target", None)
    if target is None or not str(target).strip():
        print("Error: target pane is required for 'mog queue add'.", file=sys.stderr)
        return 2

    prompt_text = _extract_prompt_text(args)
    if not prompt_text:
        print("Error: prompt text cannot be empty.", file=sys.stderr)
        return 2

    pane_id, rc = _resolve_cli_target(session, target, "add")
    if rc or not pane_id:
        return rc

    item = enqueue_prompt(session, pane_id, prompt_text)
    queues = load_queues(session)
    pane_entry = queues["panes"].get(pane_id, {"paused": False, "items": [item]})
    paused = bool(pane_entry.get("paused", False))
    queue_len = len(pane_entry.get("items") or [])

    redacted = stream_redacted(session)
    if use_json:
        payload: dict[str, Any] = {
            "action": "add",
            "session": session,
            "pane_id": pane_id,
            "term_id": format_terminal_pane_id(pane_id),
            "item": _shown_item(item, redacted),
            "paused": paused,
            "queue_length": queue_len,
        }
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0

    suffix = " (paused)" if paused else ""
    shown_text = f"({STREAM_HIDDEN})" if redacted else repr(prompt_text)
    print(
        f"Queued #{queue_len} for pane {pane_id}{suffix}: "
        f"{shown_text} [{item['id']}]"
    )
    return 0


def _cmd_queue_list(
    args: argparse.Namespace, session: str, *, use_json: bool
) -> int:
    data = load_queues(session)
    panes = data["panes"]
    target = getattr(args, "target", None)
    if target is not None and str(target).strip():
        pane_id, err = _resolve_queue_target(session, str(target))
        if err or not pane_id:
            print(f"Error: {err}", file=sys.stderr)
            return 1
        panes = {pane_id: panes[pane_id]} if pane_id in panes else {}

    ordered = {
        pid: panes[pid]
        for pid in sorted(panes.keys(), key=_numeric_pane_sort_key)
    }
    redacted = stream_redacted(session)
    if redacted:
        ordered = {
            pid: {
                **entry,
                "items": [_shown_item(it, True) for it in entry.get("items") or []],
            }
            for pid, entry in ordered.items()
        }
    if use_json:
        payload: dict[str, Any] = {
            "action": "list",
            "session": session,
            "panes": ordered,
        }
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0

    visible = [
        (pid, entry)
        for pid, entry in ordered.items()
        if entry.get("items") or entry.get("paused")
    ]
    if not visible:
        print(f"No queued prompts in session {session!r}.")
        return 0

    state_map: dict[str, dict[str, Any]] = {}
    for st in list_pane_states(session):
        pid = normalize_pane_id(str(st.get("pane_id") or ""))
        if pid:
            state_map[pid] = st

    for pid, entry in visible:
        st = state_map.get(pid, {})
        status = str(st.get("status") or "-")
        agent = str(st.get("agent") or "-")
        title = str(st.get("title") or "").strip()
        if redacted and title:
            title = stream_label(slot=st.get("slot"), agent=str(st.get("agent") or ""), pane_id=pid)
        paused_label = "paused" if entry.get("paused") else "active"
        items = entry.get("items") or []
        header_parts = [f"Pane {pid}", f"[{paused_label}]", f"{agent}:{status}"]
        if title:
            header_parts.append(f"- {title}")
        header_parts.append(f"({len(items)} queued)")
        print(" ".join(header_parts))
        for idx, item in enumerate(items, start=1):
            print(f"  {idx}. [{item['id']}] {item['text']}")
    return 0


def _cmd_queue_clear(
    args: argparse.Namespace, session: str, *, use_json: bool
) -> int:
    target = getattr(args, "target", None)
    pane_id: str | None = None
    if target is not None and str(target).strip():
        pane_id, err = _resolve_queue_target(session, str(target))
        if err or not pane_id:
            print(f"Error: {err}", file=sys.stderr)
            return 1

    removed = clear_queue(session, pane_id=pane_id)
    if use_json:
        print(
            json.dumps(
                {
                    "action": "clear",
                    "session": session,
                    "pane_id": pane_id,
                    "cleared": removed,
                },
                indent=2,
            )
        )
        return 0

    noun = "prompt" if removed == 1 else "prompts"
    if pane_id is not None:
        print(f"Cleared {removed} queued {noun} for pane {pane_id}.")
    else:
        print(f"Cleared {removed} queued {noun} across session {session!r}.")
    return 0


def _cmd_queue_pause(
    args: argparse.Namespace, session: str, *, paused: bool, use_json: bool
) -> int:
    action = "pause" if paused else "resume"
    pane_id, rc = _resolve_cli_target(session, getattr(args, "target", None), action)
    if rc or not pane_id:
        return rc

    entry = set_queue_paused(session, pane_id, paused)
    queue_len = len(entry.get("items") or [])
    if use_json:
        print(
            json.dumps(
                {
                    "action": action,
                    "session": session,
                    "pane_id": pane_id,
                    "paused": paused,
                    "queue_length": queue_len,
                },
                indent=2,
            )
        )
        return 0

    verb = "Paused" if paused else "Resumed"
    print(f"{verb} queue for pane {pane_id} ({queue_len} queued).")
    return 0


def _cmd_queue_next(
    args: argparse.Namespace, session: str, *, use_json: bool
) -> int:
    pane_id, rc = _resolve_cli_target(session, getattr(args, "target", None), "next")
    if rc or not pane_id:
        return rc

    data = load_queues(session)
    entry = data["panes"].get(pane_id) or {}
    items = entry.get("items") or []
    term_id = format_terminal_pane_id(pane_id)
    if not items:
        if use_json:
            print(
                json.dumps(
                    {
                        "action": "next",
                        "session": session,
                        "pane_id": pane_id,
                        "term_id": term_id,
                        "dispatched": False,
                        "ok": False,
                        "reason": "empty",
                    },
                    indent=2,
                )
            )
        else:
            print(f"Queue for pane {pane_id} is empty.", file=sys.stderr)
        return 1

    head_item = items[0]
    redacted = stream_redacted(session)
    sender_fn = getattr(args, "sender_fn", None)
    result = _dispatch_item(
        session,
        pane_id,
        head_item,
        now=time.time(),
        sender_fn=sender_fn,
    )
    if result is None:
        if use_json:
            print(
                json.dumps(
                    {
                        "action": "next",
                        "session": session,
                        "pane_id": pane_id,
                        "term_id": term_id,
                        "dispatched": False,
                        "ok": False,
                        "reason": "send_failed",
                        "item": _shown_item(head_item, redacted),
                        **({"redacted": True} if redacted else {}),
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"Failed to dispatch queued prompt to pane {pane_id}; item retained.",
                file=sys.stderr,
            )
        return 1

    if use_json:
        print(
            json.dumps(
                {
                    "action": "next",
                    "session": session,
                    "pane_id": pane_id,
                    "term_id": term_id,
                    "dispatched": True,
                    "ok": True,
                    "item": _shown_item(head_item, redacted),
                    "remaining": result["remaining"],
                    **({"redacted": True} if redacted else {}),
                },
                indent=2,
            )
        )
        return 0

    shown_text = f"({STREAM_HIDDEN})" if redacted else repr(head_item["text"])
    print(
        f"Dispatched next prompt to pane {pane_id} "
        f"({result['remaining']} remaining): {shown_text}"
    )
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    """CLI handler for ``mog queue``."""
    action = (
        getattr(args, "queue_action", None)
        or getattr(args, "action", None)
        or getattr(args, "subaction", None)
    )
    if not action:
        queue_parser = getattr(args, "_queue_parser", None)
        if queue_parser is not None:
            queue_parser.print_help()
        else:
            print(
                "Usage: mog queue {add,list,clear,pause,resume,next} ...",
                file=sys.stderr,
            )
        return 2

    action = str(action).strip().lower()
    cfg = load_config(getattr(args, "config", None))
    session = _resolve_session(args, cfg)
    use_json = bool(getattr(args, "json", False))

    if action == "add":
        return _cmd_queue_add(args, session, use_json=use_json)
    if action == "list":
        return _cmd_queue_list(args, session, use_json=use_json)
    if action == "clear":
        return _cmd_queue_clear(args, session, use_json=use_json)
    if action in ("pause", "resume"):
        return _cmd_queue_pause(
            args, session, paused=(action == "pause"), use_json=use_json
        )
    if action == "next":
        return _cmd_queue_next(args, session, use_json=use_json)

    print(f"Error: unknown queue action {action!r}.", file=sys.stderr)
    return 2
