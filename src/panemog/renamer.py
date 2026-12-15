"""Manual pane title lock and unlock (`mog rename`, `mog pin`, `mog unpin`)."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

from panemog.config import format_pane_title, load_config
from panemog.history import record_event
from panemog.layout import parse_terminal_command
from panemog.state import load_pane_state, log, save_pane_state
from panemog.zellij import apply_pane_appearance, list_panes


def _resolve_state_pane_id(session: str, pane_id: str) -> str:
    """Return the existing state key (`pane_id` or `terminal_<id>`), or `pane_id`."""
    if load_pane_state(session, pane_id):
        return pane_id
    if pane_id.startswith("terminal_"):
        alt = pane_id[len("terminal_") :]
    else:
        alt = f"terminal_{pane_id}"
    if alt and load_pane_state(session, alt):
        return alt
    return pane_id


def _find_focused_pane(panes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the currently focused non-plugin, non-suppressed pane if present."""
    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        if pane.get("is_focused") and pane.get("id") is not None:
            return pane
    return None


def _infer_agent_from_pane(cfg: dict[str, Any], pane: dict[str, Any]) -> str | None:
    """Best-effort agent name inference from a Zellij pane's `terminal_command`."""
    parsed = parse_terminal_command(pane.get("terminal_command"))
    if not parsed:
        return None
    exe, args = parsed
    for i, token in enumerate(args):
        if token == "--agent" and i + 1 < len(args):
            return args[i + 1]
    base = Path(exe).name
    if base in cfg.get("agents", {}):
        return base
    return None


def lock_pane_title(
    cfg: dict[str, Any],
    session: str,
    pane_id: str,
    title: str,
    *,
    agent: str | None = None,
) -> dict[str, Any]:
    """Set a manual title on `pane_id` and lock it against auto-summarization."""
    cleaned = title.strip()
    if not cleaned:
        raise ValueError("Title cannot be empty")

    resolved_id = _resolve_state_pane_id(session, pane_id)
    state = load_pane_state(session, resolved_id)
    if not state:
        state = {
            "pane_id": resolved_id,
            "session": session,
            "agent": agent or "agy",
            "session_id": "",
            "title": "",
            "title_source": "default",
            "status": "idle",
            "cwd": "",
            "history": [],
        }
    else:
        state.setdefault("pane_id", resolved_id)
        state.setdefault("session", session)
        if not state.get("agent"):
            state["agent"] = agent or "agy"
        if not state.get("status"):
            state["status"] = "idle"

    now = time.time()
    state["title"] = cleaned
    state["title_source"] = "manual"
    state["title_locked"] = True
    state["updated"] = now
    save_pane_state(session, resolved_id, state)

    apply_pane_appearance(
        cfg,
        session,
        resolved_id,
        str(state["agent"]),
        str(state["status"]),
        str(state["title"]),
    )
    record_event(
        session,
        resolved_id,
        str(state["agent"]),
        "title_locked",
        title=cleaned,
        cwd=str(state.get("cwd") or ""),
        ts=now,
    )
    log(f"[{session}:{resolved_id}] locked title -> {cleaned!r}")
    return state


def unlock_pane_title(cfg: dict[str, Any], session: str, pane_id: str) -> dict[str, Any]:
    """Clear the manual title lock on `pane_id` so auto-summarization can resume."""
    resolved_id = _resolve_state_pane_id(session, pane_id)
    state = load_pane_state(session, resolved_id)
    if not state:
        return {}

    state["title_locked"] = False
    if state.get("title_source") == "manual":
        state["title_source"] = "default"
    state["updated"] = time.time()
    save_pane_state(session, resolved_id, state)
    log(f"[{session}:{resolved_id}] unlocked title")
    return state


def cmd_rename(args: argparse.Namespace) -> int:
    """CLI handler for `mog rename`, `mog pin`, and `mog unpin`."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)

    session_arg = getattr(args, "session", None)
    session = (
        str(session_arg).strip()
        if session_arg
        else (os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or cfg["grid"]["session"])
    )
    unlock = bool(getattr(args, "unlock", False))

    title = ""
    if not unlock:
        raw_title = getattr(args, "title", None)
        if isinstance(raw_title, str):
            title = raw_title.strip()
        else:
            title = " ".join(str(part) for part in (raw_title or [])).strip()
        if not title:
            print(
                "Error: title cannot be empty (pass a title or --unlock).",
                file=sys.stderr,
            )
            return 2

    pane_arg = getattr(args, "pane", None)
    pane_id = (
        str(pane_arg).strip()
        if pane_arg is not None and str(pane_arg).strip()
        else os.environ.get("ZELLIJ_PANE_ID", "").strip()
    )
    inferred_agent: str | None = None
    if not pane_id:
        try:
            panes = list_panes(session)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        focused = _find_focused_pane(panes)
        if focused is None:
            print(
                f"Could not find a focused pane in session {session!r}; pass -p/--pane.",
                file=sys.stderr,
            )
            return 1
        pane_id = str(focused["id"])
        inferred_agent = _infer_agent_from_pane(cfg, focused)

    if unlock:
        state = unlock_pane_title(cfg, session, pane_id)
        if state:
            print(f"Unlocked pane {state.get('pane_id', pane_id)} (auto-summarizer resumed)")
        else:
            print(f"Pane {pane_id} has no saved state to unlock")
        return 0

    state = lock_pane_title(cfg, session, pane_id, title, agent=inferred_agent)
    shown_title = str(state["title"])
    from panemog.redact import stream_label, stream_redacted

    if stream_redacted(session):
        # The real title is saved; only the confirmation line is masked.
        shown_title = stream_label(
            slot=state.get("slot"), agent=str(state["agent"]), pane_id=state["pane_id"]
        )
    formatted = format_pane_title(
        cfg,
        str(state["agent"]),
        str(state["status"]),
        shown_title,
    )
    print(f"Pinned pane {state['pane_id']}: {formatted}")
    return 0
