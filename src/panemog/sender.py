"""Targeted and batch command/prompt sending to Zellij panes."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from panemog.config import load_config
from panemog.state import list_pane_states
from panemog.zellij import (
    list_panes,
    normalize_pane_id,
    write_bytes,
    write_chars,
)

STATUS_TARGETS = frozenset({"working", "idle", "waiting", "fresh"})


def format_terminal_pane_id(pane_id: str | int | None) -> str:
    """Return canonical Zellij terminal pane ID (e.g. ``terminal_3``)."""
    norm = normalize_pane_id(pane_id)
    return f"terminal_{norm}" if norm else ""


def _is_pane_id_target(target: str) -> bool:
    s = target.strip()
    if not s:
        return False
    if s.isdigit():
        return True
    if s.startswith("terminal_") and s[len("terminal_") :].isdigit():
        return True
    return False


def _build_state_map(
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Index pane state dicts by normalized pane ID."""
    if not states:
        return {}
    by_id: dict[str, dict[str, Any]] = {}
    if isinstance(states, Mapping):
        entries = list(states.items())
    else:
        entries = [
            (str(st.get("pane_id") or ""), st)
            for st in states
            if isinstance(st, dict)
        ]
    for raw_key, st in entries:
        if not isinstance(st, dict):
            continue
        for candidate in (raw_key, st.get("pane_id")):
            norm = normalize_pane_id(candidate)
            if norm:
                by_id[norm] = st
    return by_id


def resolve_target_panes(
    panes: Sequence[dict[str, Any]],
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
    *,
    target: str | None = None,
    status_filter: str | None = None,
    agent_filter: str | None = None,
    send_all: bool = False,
    exclude_pane_id: str | int | None = None,
) -> list[dict[str, Any]]:
    """Filter live Zellij panes by target selector, status, agent, and self-exclusion."""
    state_map = _build_state_map(states)
    exclude_norm = normalize_pane_id(exclude_pane_id)

    target_clean = target.strip() if isinstance(target, str) else ""
    target_lower = target_clean.lower()

    effective_send_all = bool(send_all)
    effective_status = status_filter.strip().lower() if status_filter else ""
    effective_agent = agent_filter.strip().lower() if agent_filter else ""

    if not effective_send_all and target_clean:
        if target_lower == "all":
            effective_send_all = True
            target_clean = ""
            target_lower = ""
        elif target_lower in STATUS_TARGETS and not effective_status:
            effective_status = target_lower
            target_clean = ""
            target_lower = ""

    if (
        not effective_send_all
        and not target_clean
        and not effective_status
        and not effective_agent
    ):
        return []

    is_id_target = bool(target_clean and _is_pane_id_target(target_clean))
    target_id_norm = normalize_pane_id(target_clean) if is_id_target else ""

    matched: list[dict[str, Any]] = []
    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        pane_norm = normalize_pane_id(raw_id)
        if not pane_norm:
            continue
        if exclude_norm and pane_norm == exclude_norm:
            continue

        st = state_map.get(pane_norm, {})

        if not effective_send_all and target_clean:
            if is_id_target:
                if pane_norm != target_id_norm:
                    continue
            else:
                state_title = str(st.get("title") or "").lower()
                live_title = str(pane.get("title") or "").lower()
                if target_lower not in state_title and target_lower not in live_title:
                    continue

        if effective_status:
            pane_status = str(st.get("status") or "").strip().lower()
            if pane_status != effective_status:
                continue

        if effective_agent:
            pane_agent = str(st.get("agent") or "").strip().lower()
            if pane_agent != effective_agent:
                continue

        matched.append(pane)

    return matched


def send_to_pane(
    session: str | None,
    pane_id: str,
    text: str,
    *,
    press_enter: bool = True,
) -> bool:
    """Write literal characters to a pane and optionally press Enter (CR byte 13)."""
    if not write_chars(session, pane_id, text):
        return False
    if press_enter:
        return write_bytes(session, pane_id, 13)
    return True


def _parse_send_args(
    args: argparse.Namespace,
) -> tuple[str | None, str, str | None, str | None, bool, bool, str | None]:
    raw_target = getattr(args, "target", None)
    raw_text = getattr(args, "text", None)
    if raw_text is None:
        text_list: list[str] = []
    elif isinstance(raw_text, str):
        text_list = [raw_text]
    else:
        text_list = list(raw_text)

    message = getattr(args, "message", None)
    send_all = bool(getattr(args, "all", False))
    agent_filter = getattr(args, "agent", None)
    raw_status = getattr(args, "status", None)
    idle_flag = bool(getattr(args, "idle", False))

    if idle_flag:
        if raw_status and raw_status != "idle":
            return (
                None,
                "",
                None,
                None,
                False,
                False,
                "--idle cannot be combined with a different --status.",
            )
        status_filter: str | None = "idle"
    else:
        status_filter = raw_status

    positionals = ([raw_target] if raw_target is not None else []) + text_list
    has_selector_flag = bool(send_all or status_filter or agent_filter)

    if message is not None:
        if len(positionals) > 1:
            return (
                None,
                "",
                None,
                None,
                False,
                False,
                "Cannot combine positional text with -m/--message.",
            )
        if send_all and len(positionals) == 1:
            return (
                None,
                "",
                None,
                None,
                False,
                False,
                "Cannot specify both a positional target and --all with -m/--message.",
            )
        target: str | None = positionals[0] if positionals else None
        text = message
    else:
        if has_selector_flag:
            if not positionals:
                return (
                    None,
                    "",
                    None,
                    None,
                    False,
                    False,
                    "Message text is required (pass text or -m/--message).",
                )
            target = None
            text = " ".join(positionals)
        else:
            if len(positionals) < 2:
                return (
                    None,
                    "",
                    None,
                    None,
                    False,
                    False,
                    "Usage: mog send <target> <text...> (or use --status/--agent/--all).",
                )
            target = positionals[0]
            text = " ".join(positionals[1:])

    if text == "":
        return None, "", None, None, False, False, "Message text cannot be empty."

    if not target and not has_selector_flag:
        return (
            None,
            "",
            None,
            None,
            False,
            False,
            "Target pane or filter (--status/--agent/--all) is required.",
        )

    is_all_request = send_all or (target is not None and target.strip().lower() == "all")
    return target, text, status_filter, agent_filter, send_all, is_all_request, None


def cmd_send(args: argparse.Namespace) -> int:
    """Execute the `mog send` CLI subcommand."""
    target, text, status_filter, agent_filter, send_all, is_all_request, err = (
        _parse_send_args(args)
    )
    if err:
        print(f"Error: {err}", file=sys.stderr)
        return 2

    cfg = load_config(getattr(args, "config", None))
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or cfg["grid"]["session"]
    )

    try:
        panes = list_panes(session)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    states = list_pane_states(session)
    exclude_pane_id = (
        os.environ.get("ZELLIJ_PANE_ID", "").strip() or None
        if getattr(args, "exclude_self", False)
        else None
    )

    targets = resolve_target_panes(
        panes,
        states,
        target=target,
        status_filter=status_filter,
        agent_filter=agent_filter,
        send_all=send_all,
        exclude_pane_id=exclude_pane_id,
    )

    if not targets:
        print(f"No matching panes found in session {session!r}.", file=sys.stderr)
        return 1

    dry_run = bool(getattr(args, "dry_run", False))
    yes = bool(getattr(args, "yes", False))
    if is_all_request and not yes and not dry_run:
        noun = "pane" if len(targets) == 1 else "panes"
        print(
            f"Pass --yes to send to all {len(targets)} {noun} (or --dry-run to preview).",
            file=sys.stderr,
        )
        return 2

    state_map = _build_state_map(states)
    press_enter = not bool(getattr(args, "no_enter", False))
    use_json = bool(getattr(args, "json", False))

    results: list[dict[str, Any]] = []
    all_ok = True
    for pane in targets:
        raw_id = pane.get("id")
        term_id = format_terminal_pane_id(raw_id)
        pane_norm = normalize_pane_id(raw_id)
        st = state_map.get(pane_norm, {})
        agent = str(st.get("agent") or "-")
        status = str(st.get("status") or "-")
        title = str(st.get("title") or pane.get("title") or "")

        if dry_run:
            ok = True
            sent = False
        else:
            try:
                ok = send_to_pane(session, term_id, text, press_enter=press_enter)
            except RuntimeError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            sent = ok
            if not ok:
                all_ok = False

        results.append(
            {
                "pane_id": term_id,
                "agent": agent,
                "status": status,
                "title": title,
                "sent": sent,
                "ok": ok,
            }
        )

    # The text went to the real panes above; what is printed is masked in stream mode.
    from panemog.redact import STREAM_HIDDEN, mask_pane_record, stream_redacted

    redacted = stream_redacted(session)
    shown_text = text
    if redacted:
        shown_text = STREAM_HIDDEN
        results = [
            mask_pane_record(
                r, slot=state_map.get(normalize_pane_id(r["pane_id"]), {}).get("slot")
            )
            for r in results
        ]

    if use_json:
        payload: dict[str, Any] = {
            "session": session,
            "dry_run": dry_run,
            "text": shown_text,
            "press_enter": press_enter,
            "panes": results,
        }
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0 if all_ok else 1

    if dry_run:
        noun = "pane" if len(results) == 1 else "panes"
        enter_desc = "yes" if press_enter else "no"
        print(
            f"[dry-run] Would send to {len(results)} {noun} (enter={enter_desc}): "
            + (f"({shown_text})" if redacted else repr(text))
        )
        for r in results:
            label = f"{r['agent']}, {r['status']}" if r["agent"] != "-" else r["status"]
            suffix = f" - {r['title']}" if r["title"] else ""
            print(f"  {r['pane_id']} ({label}){suffix}")
        return 0

    sent_ids = [r["pane_id"] for r in results if r["ok"]]
    failed_ids = [r["pane_id"] for r in results if not r["ok"]]
    if sent_ids:
        noun = "pane" if len(sent_ids) == 1 else "panes"
        print(f"Sent to {len(sent_ids)} {noun}: {', '.join(sent_ids)}")
    if failed_ids:
        print(f"Failed to send to: {', '.join(failed_ids)}", file=sys.stderr)
        return 1
    return 0
