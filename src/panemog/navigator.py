"""Attention ranking and pane navigation for `mog next`."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from panemog.config import format_pane_title, load_config
from panemog.redact import mask_pane_record, stream_redacted
from panemog.state import _safe_segment, list_pane_states, state_dir
from panemog.zellij import _normalize_pane_id, check_zellij, focus_pane_id, list_panes

VALID_STATUSES = ("waiting", "idle", "working", "fresh")


def _normalize_states(
    states: dict[str, dict[str, Any]] | list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    if isinstance(states, dict):
        for key, st in states.items():
            if not isinstance(st, dict):
                continue
            pid = _normalize_pane_id(key)
            if pid:
                by_id[pid] = st
            st_pid = _normalize_pane_id(str(st.get("pane_id") or ""))
            if st_pid and st_pid not in by_id:
                by_id[st_pid] = st
    else:
        for st in states:
            if not isinstance(st, dict):
                continue
            pid = _normalize_pane_id(str(st.get("pane_id") or ""))
            if pid:
                by_id[pid] = st
    return by_id


def _numeric_pane_id(pane_id: str) -> tuple[int, str]:
    try:
        return (int(pane_id), pane_id)
    except (TypeError, ValueError):
        return (sys.maxsize, pane_id)


def _pane_priority(status: str, flash_mode: str, flash_token: str) -> int:
    if status == "waiting":
        return 0
    if flash_mode == "done" and flash_token:
        return 1
    if status == "idle":
        return 2
    if status == "fresh":
        return 3
    if status == "working":
        return 4
    return 5


def rank_attention_panes(
    panes: list[dict[str, Any]],
    states: dict[str, dict[str, Any]] | list[dict[str, Any]],
    *,
    status_filter: str | None = None,
    include_focused: bool = False,
) -> list[dict[str, Any]]:
    """Rank tracked agent panes by urgency, oldest update, and numeric pane ID."""
    by_id = _normalize_states(states)
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        pane_id = _normalize_pane_id(raw_id)
        if not pane_id or pane_id in seen_ids:
            continue

        st = by_id.get(pane_id)
        if not st:
            continue

        is_focused = bool(pane.get("is_focused"))
        if not include_focused and is_focused:
            continue

        status = str(st.get("status") or "").strip()
        if status_filter is not None and status != status_filter:
            continue

        flash_token = str(st.get("flash_token") or "").strip()
        raw_flash_mode = str(st.get("flash_mode") or "").strip()
        flash_mode = raw_flash_mode if flash_token else ""
        priority = _pane_priority(status, flash_mode, flash_token)

        raw_updated = st.get("updated")
        try:
            updated = float(raw_updated) if raw_updated is not None else 0.0
        except (TypeError, ValueError):
            updated = 0.0

        seen_ids.add(pane_id)
        candidates.append(
            {
                "pane_id": pane_id,
                "term_id": f"terminal_{pane_id}",
                "agent": str(st.get("agent") or ""),
                "status": status,
                "title": str(st.get("title") or pane.get("title") or ""),
                "flash_mode": flash_mode,
                "is_focused": is_focused,
                "updated": updated,
                "priority": priority,
            }
        )

    candidates.sort(
        key=lambda c: (c["priority"], c["updated"], _numeric_pane_id(c["pane_id"]))
    )
    return candidates


def next_cursor_path(session: str) -> Path:
    """Return the round-robin cursor file path for a session."""
    safe_session = _safe_segment(session or "default")
    return state_dir() / f"next-{safe_session}.json"


def load_next_cursor(session: str) -> dict[str, Any]:
    """Load the persisted next-pane cursor dict; returns empty dict if missing."""
    path = next_cursor_path(session)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_next_cursor(session: str, cursor: dict[str, Any]) -> None:
    """Atomically write the round-robin cursor JSON to disk."""
    path = next_cursor_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cursor, f, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def select_next_pane(
    panes: list[dict[str, Any]],
    states: dict[str, dict[str, Any]] | list[dict[str, Any]],
    session: str,
    *,
    status_filter: str | None = None,
    include_all: bool = False,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Select the next pane to focus and return ``(chosen_pane, eligible_candidates)``."""
    all_ranked = rank_attention_panes(
        panes,
        states,
        status_filter=status_filter,
        include_focused=True,
    )
    if not status_filter and not include_all:
        scoped = [c for c in all_ranked if c["priority"] <= 2]
        eligible = [c for c in scoped if not c["is_focused"]]
    else:
        scoped = all_ranked
        if len(scoped) > 1:
            unfocused = [c for c in scoped if not c["is_focused"]]
            eligible = unfocused if unfocused else scoped
        else:
            eligible = scoped

    if not eligible:
        return None, []

    cursor = load_next_cursor(session)
    last_pane_id = str(cursor.get("last_pane_id") or "")
    raw_last_prio = cursor.get("last_priority")
    last_priority = (
        int(raw_last_prio) if isinstance(raw_last_prio, (int, float)) else None
    )
    raw_cursor_ts = cursor.get("updated")
    cursor_ts = (
        float(raw_cursor_ts) if isinstance(raw_cursor_ts, (int, float)) else 0.0
    )

    preempt = last_priority is not None and any(
        c["priority"] < last_priority and c["updated"] > cursor_ts
        for c in eligible
    )

    chosen = eligible[0]
    if not preempt and last_pane_id:
        idx = next(
            (i for i, c in enumerate(scoped) if c["pane_id"] == last_pane_id),
            None,
        )
        if idx is not None:
            eligible_ids = {c["pane_id"] for c in eligible}
            n = len(scoped)
            for offset in range(1, n + 1):
                cand = scoped[(idx + offset) % n]
                if cand["pane_id"] in eligible_ids:
                    chosen = cand
                    break

    return chosen, eligible


def _format_candidate_label(cfg: dict[str, Any], candidate: dict[str, Any]) -> str:
    label = format_pane_title(
        cfg,
        candidate["agent"],
        candidate["status"],
        candidate["title"],
    )
    return label or candidate["title"] or candidate["status"]


def _stream_mask(
    session: str,
    cfg: dict[str, Any],
    states: dict[str, dict[str, Any]] | list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Mask candidate titles with the pane header's slot label under stream privacy."""
    if not candidates or not stream_redacted(session):
        return candidates
    by_id = _normalize_states(states)
    return [
        mask_pane_record(c, slot=by_id.get(c["pane_id"], {}).get("slot"), cfg=cfg)
        for c in candidates
    ]


def cmd_next(args: argparse.Namespace) -> int:
    """Jump to (or list) the next tracked agent pane needing attention."""
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    status_filter = getattr(args, "status", None)
    include_all = bool(getattr(args, "all", False))
    list_only = bool(getattr(args, "list", False))
    as_json = bool(getattr(args, "json", False))

    check_zellij()
    panes = list_panes(session)
    states = list_pane_states(session)

    chosen, eligible = select_next_pane(
        panes,
        states,
        session,
        status_filter=status_filter,
        include_all=include_all,
    )
    # Focus and the cursor use the real record; everything printed uses `shown`.
    shown_chosen, eligible = chosen, _stream_mask(session, cfg, states, eligible)
    if chosen is not None and stream_redacted(session):
        shown_chosen = _stream_mask(session, cfg, states, [chosen])[0]

    if list_only:
        if as_json:
            print(json.dumps({"session": session, "candidates": eligible}, indent=2))
            return 0
        if not eligible:
            msg = (
                f"No panes with status {status_filter!r} in session {session!r}."
                if status_filter
                else f"No panes need attention in session {session!r}."
            )
            print(msg)
            return 0
        print(f"Session: {session}")
        print(f"{'PANE':<8} {'PRIO':<6} {'AGENT':<8} {'STATUS':<9} {'LABEL'}")
        for c in eligible:
            label = _format_candidate_label(cfg, c)
            suffix = " [flash]" if c["flash_mode"] else ""
            if c["is_focused"]:
                suffix += " [focused]"
            print(
                f"{c['pane_id']:<8} {c['priority']:<6} {c['agent'] or '-':<8} "
                f"{c['status'] or '-':<9} {label}{suffix}"
            )
        return 0

    if chosen is None:
        if as_json:
            print(
                json.dumps(
                    {"session": session, "focused": None, "candidates": []},
                    indent=2,
                )
            )
        elif status_filter:
            print(f"No panes with status {status_filter!r} in session {session!r}.")
        else:
            print(f"No panes need attention in session {session!r}.")
        return 1

    if not focus_pane_id(session, chosen["term_id"]):
        if as_json:
            print(
                json.dumps(
                    {
                        "session": session,
                        "focused": None,
                        "candidates": eligible,
                        "error": f"Failed to focus pane {chosen['pane_id']}",
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"Failed to focus pane {chosen['pane_id']} in session {session!r}.",
                file=sys.stderr,
            )
        return 1

    save_next_cursor(
        session,
        {
            "last_pane_id": chosen["pane_id"],
            "last_priority": chosen["priority"],
            "updated": time.time(),
        },
    )

    label = _format_candidate_label(cfg, shown_chosen)
    if as_json:
        print(
            json.dumps(
                {
                    "session": session,
                    "focused": shown_chosen,
                    "label": label,
                    "candidates": eligible,
                },
                indent=2,
            )
        )
    elif label:
        print(f"Focused pane {chosen['pane_id']} ({label})")
    else:
        print(f"Focused pane {chosen['pane_id']}")
    return 0
