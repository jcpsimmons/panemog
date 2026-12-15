"""Smart pane closing, safety guards, interactive chooser, and grid rebalance (`mog close`)."""

from __future__ import annotations

import argparse
import inspect
import json
import os
import select
import sys
import termios
import tty
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from panemog.config import format_pane_title, load_config
from panemog.layout import parse_terminal_command
from panemog.redact import mask_pane_record, stream_redacted
from panemog.state import (
    delete_pane_state,
    list_pane_states,
    log,
    normalize_pane_id,
    pane_state_path,
)
from panemog.zellij import (
    close_pane,
    current_tab_info,
    list_panes,
    list_tabs,
)

BLOCKED_STATUSES = frozenset({"working", "waiting"})
VALID_STATUSES = frozenset({"working", "idle", "waiting", "fresh"})


def _stream_rows(
    cfg: dict[str, Any] | None,
    state_map: dict[str, dict[str, Any]],
    rows: Sequence[dict[str, Any]],
    redacted: bool,
) -> list[dict[str, Any]]:
    """Return the rows to print: masked with the header's slot label under stream privacy."""
    if not redacted:
        return list(rows)
    return [
        mask_pane_record(
            r,
            slot=state_map.get(normalize_pane_id(r.get("norm_id") or r.get("pane_id") or ""), {}).get("slot"),
            cfg=cfg,
        )
        for r in rows
    ]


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
            if candidate is None:
                continue
            norm = normalize_pane_id(candidate)
            if norm:
                by_id[norm] = st
    return by_id


def _is_pane_id_target(target: str) -> bool:
    """Return True if ``target`` looks like ``N`` or ``terminal_N``."""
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


def _infer_from_terminal_command(cmd: str | None) -> tuple[str, str]:
    """Extract ``(agent, cwd)`` from a ``mog _pane`` terminal command if present."""
    parsed = parse_terminal_command(cmd)
    if not parsed:
        return "", ""
    _, cmd_args = parsed
    agent = ""
    cwd = ""
    i = 0
    while i < len(cmd_args) - 1:
        tok = cmd_args[i]
        if tok == "--agent" and not agent:
            agent = cmd_args[i + 1]
            i += 2
            continue
        if tok == "--cwd" and not cwd:
            cwd = cmd_args[i + 1]
            i += 2
            continue
        i += 1
    return agent, cwd


def _self_floating_pane_id(panes: Sequence[dict[str, Any]]) -> str | None:
    """Return normalized ID of the current pane if ``ZELLIJ_PANE_ID`` is floating."""
    raw_self = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    if not raw_self:
        return None
    self_norm = normalize_pane_id(raw_self)
    if not self_norm:
        return None
    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        if normalize_pane_id(raw_id) == self_norm and bool(pane.get("is_floating")):
            return self_norm
    return None


def _make_target_record(pane: dict[str, Any], st: dict[str, Any]) -> dict[str, Any]:
    """Build a normalized close-target record combining live pane info and saved state."""
    raw_id = pane.get("id")
    norm_id = normalize_pane_id(raw_id)
    cmd_agent, cmd_cwd = _infer_from_terminal_command(pane.get("terminal_command"))
    status = str(st.get("status") or "").strip().lower() or "-"
    agent = str(st.get("agent") or cmd_agent or "").strip() or "-"
    state_title = str(st.get("title") or "").strip()
    live_title = str(pane.get("title") or "").strip()
    title = state_title or live_title
    cwd = str(st.get("cwd") or cmd_cwd or "")
    return {
        "id": raw_id,
        "pane_id": norm_id,
        "term_id": f"terminal_{norm_id}",
        "agent": agent,
        "status": status,
        "title": title,
        "live_title": live_title,
        "cwd": cwd,
        "is_floating": bool(pane.get("is_floating")),
        "is_focused": bool(pane.get("is_focused")),
        "tab_id": pane.get("tab_id"),
        "tab_position": pane.get("tab_position"),
        "tracked": bool(st),
        "pane": pane,
    }


def resolve_close_targets(
    panes: Sequence[dict[str, Any]],
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
    *,
    target: str | None = None,
    fresh_only: bool = False,
    current: bool = False,
    force: bool = False,
    include_untracked: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve matching close targets and partition into ``(to_close, blocked)``.

    ``blocked`` contains matched panes whose status is ``"working"`` or
    ``"waiting"`` when ``force`` is ``False``.

    Floating panes (including a floating ``mog close`` popup whose ID matches
    ``ZELLIJ_PANE_ID``) are skipped unless explicitly targeted by pane ID.
    """
    del include_untracked  # Kept in public signature; ID/--current/title match all non-plugin panes.
    state_map = _build_state_map(states)
    self_floating_id = _self_floating_pane_id(panes)

    candidates: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    seen_ids: set[str] = set()
    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        norm_id = normalize_pane_id(raw_id)
        if not norm_id or norm_id in seen_ids:
            continue
        seen_ids.add(norm_id)
        candidates.append((pane, state_map.get(norm_id, {}), norm_id))

    target_clean = target.strip() if isinstance(target, str) else ""
    if not target_clean and not fresh_only and not current:
        return [], []

    matched: list[dict[str, Any]] = []
    if target_clean:
        id_matches: list[dict[str, Any]] = []
        if _is_pane_id_target(target_clean):
            target_id_norm = normalize_pane_id(target_clean)
            for pane, st, norm_id in candidates:
                if norm_id == target_id_norm:
                    id_matches.append(_make_target_record(pane, st))

        if id_matches:
            matched = id_matches
        elif not target_clean.lower().startswith("terminal_"):
            target_lower = target_clean.lower()
            for pane, st, norm_id in candidates:
                if bool(pane.get("is_floating")) or (
                    self_floating_id and norm_id == self_floating_id
                ):
                    continue
                state_title = str(st.get("title") or "").lower()
                live_title = str(pane.get("title") or "").lower()
                if target_lower in state_title or target_lower in live_title:
                    matched.append(_make_target_record(pane, st))

        if fresh_only:
            matched = [r for r in matched if r["status"] == "fresh"]
        if current:
            matched = [r for r in matched if r["is_focused"] and not r["is_floating"]]
    elif fresh_only:
        for pane, st, norm_id in candidates:
            if bool(pane.get("is_floating")) or (
                self_floating_id and norm_id == self_floating_id
            ):
                continue
            status = str(st.get("status") or "").strip().lower()
            if status == "fresh":
                matched.append(_make_target_record(pane, st))
    elif current:
        for pane, st, norm_id in candidates:
            if bool(pane.get("is_floating")) or (
                self_floating_id and norm_id == self_floating_id
            ):
                continue
            if pane.get("is_focused"):
                matched.append(_make_target_record(pane, st))

    to_close: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for rec in matched:
        if not force and rec["status"] in BLOCKED_STATUSES:
            blocked.append(rec)
        else:
            to_close.append(rec)
    return to_close, blocked


def _scope_panes_to_tab(
    panes: Sequence[dict[str, Any]], tab: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Scope ``panes`` to ``tab`` when matching tab metadata is present."""
    if tab is None:
        return list(panes)
    tab_id = tab.get("tab_id")
    if tab_id is not None and any(p.get("tab_id") is not None for p in panes):
        return [p for p in panes if p.get("tab_id") == tab_id]
    tab_pos = tab.get("position")
    if tab_pos is not None and any(p.get("tab_position") is not None for p in panes):
        return [p for p in panes if p.get("tab_position") == tab_pos]
    return list(panes)


def _active_tab_safe(session: str) -> dict[str, Any] | None:
    try:
        tab = current_tab_info(session)
        if tab is None:
            tabs = list_tabs(session)
            tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)
        return tab
    except RuntimeError:
        return None


def _has_remaining_tiled_panes(session: str, closed_norm_ids: set[str]) -> bool:
    """Return True if at least one non-plugin tiled pane remains in the active tab."""
    tab = _active_tab_safe(session)
    try:
        after_panes = list_panes(session)
    except RuntimeError:
        return False

    scoped = _scope_panes_to_tab(after_panes, tab)
    for pane in scoped:
        if pane.get("is_plugin") or pane.get("is_floating") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        norm_id = normalize_pane_id(raw_id)
        if norm_id and norm_id not in closed_norm_ids:
            return True
    return False


def _invoke_balance_fn(
    balance_fn: Callable[..., Any], balance_args: argparse.Namespace
) -> int:
    try:
        sig = inspect.signature(balance_fn)
        params = list(sig.parameters.values())
        accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        positional = [
            p
            for p in params
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        if accepts_varargs or positional:
            rc = balance_fn(balance_args)
        else:
            rc = balance_fn()
    except (ValueError, TypeError):
        rc = balance_fn(balance_args)
    return rc if isinstance(rc, int) and not isinstance(rc, bool) else 0


def execute_close(
    session: str,
    targets: Sequence[dict[str, Any]],
    *,
    dry_run: bool = False,
    balance: bool = True,
    balance_fn: Callable[..., Any] | None = None,
    config_override: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Close ``targets``, clean up pane state files, and auto-balance if appropriate."""
    if not targets:
        return []

    results: list[dict[str, Any]] = []
    for target in targets:
        raw_id = target.get("pane_id") if target.get("pane_id") is not None else target.get("id")
        norm_id = normalize_pane_id(raw_id) if raw_id is not None else ""
        term_id = str(target.get("term_id") or (f"terminal_{norm_id}" if norm_id else ""))
        is_floating = bool(target.get("is_floating"))
        agent = str(target.get("agent") or "-")
        status = str(target.get("status") or "-")
        title = str(target.get("title") or "")

        if not term_id:
            continue

        if dry_run:
            results.append(
                {
                    "pane_id": term_id,
                    "norm_id": norm_id,
                    "agent": agent,
                    "status": status,
                    "title": title,
                    "is_floating": is_floating,
                    "closed": False,
                    "ok": True,
                }
            )
            continue

        ok = bool(close_pane(session, term_id))
        if ok:
            if norm_id:
                delete_pane_state(session, norm_id)
            if term_id != norm_id and pane_state_path(session, term_id).is_file():
                delete_pane_state(session, term_id)
            log(f"[{session}] closed pane {term_id} (status={status}, title={title!r})")
            try:
                from panemog.atari_sfx import play_cue

                play_cue("pane_close")
            except Exception:
                pass

        results.append(
            {
                "pane_id": term_id,
                "norm_id": norm_id,
                "agent": agent,
                "status": status,
                "title": title,
                "is_floating": is_floating,
                "closed": ok,
                "ok": ok,
            }
        )

    if not dry_run and balance and balance_fn is not None:
        closed_tiled = [r for r in results if r["closed"] and not r["is_floating"]]
        closed_norm_ids = {r["norm_id"] for r in results if r["closed"] and r["norm_id"]}
        if closed_tiled and _has_remaining_tiled_panes(session, closed_norm_ids):
            balance_args = argparse.Namespace(
                session=session,
                rows=None,
                cols=None,
                dry_run=False,
                config=config_override,
            )
            _invoke_balance_fn(balance_fn, balance_args)

    return results


def _id_sort_key(raw_id: Any) -> tuple[int, int | str]:
    norm = normalize_pane_id(raw_id) if raw_id is not None else ""
    if norm.isascii() and norm.isdigit():
        return (0, int(norm))
    return (1, norm)


def _pane_sort_key(pane: dict[str, Any]) -> tuple[int, int, int, int | str]:
    y = int(pane.get("pane_y") or 0)
    x = int(pane.get("pane_x") or 0)
    kind, val = _id_sort_key(pane.get("id"))
    return (y, x, kind, val)


def _format_picker_row(cfg: dict[str, Any], idx: int, row: dict[str, Any]) -> str:
    num_tag = f"[{idx + 1}]" if idx < 9 else f" {idx + 1}"
    focus_mark = "*" if row.get("is_focused") else " "
    agent = str(row.get("agent") or "-")
    status = str(row.get("status") or "-")
    title = str(row.get("title") or "")
    if agent != "-" and status in VALID_STATUSES:
        label = format_pane_title(cfg, agent, status, title)
    else:
        label = title or f"pane {row['pane_id']}"
    if status == "fresh":
        if agent != "-":
            return f"{focus_mark} {num_tag} {label}  ({agent}, fresh)"
        return f"{focus_mark} {num_tag} {label}  (fresh)"
    status_tag = f"({status})" if status in VALID_STATUSES else "(shell)"
    return f"{focus_mark} {num_tag} {label}  {status_tag}"


def _read_single_key() -> str:
    """Read a single keypress without Enter on TTYs, or next char from non-TTY stdin."""
    if not sys.stdin.isatty():
        while True:
            ch = sys.stdin.read(1)
            if ch == "":
                return ""
            if ch not in ("\r", "\n"):
                return ch

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = os.read(fd, 1).decode("utf-8", errors="replace")
        if ch == "\x1b":
            ready, _, _ = select.select([fd], [], [], 0.02)
            if ready:
                os.read(fd, 32)
                return "ESC_SEQ"
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def _next_key(read_key_fn: Callable[[], str]) -> str:
    try:
        key = read_key_fn()
    except (EOFError, StopIteration, KeyboardInterrupt):
        return ""
    return key if isinstance(key, str) else ""


def run_close_picker(
    session: str,
    cfg: dict[str, Any],
    *,
    balance_fn: Callable[..., Any] | None = None,
    read_key_fn: Callable[[], str] | None = None,
    out: TextIO | None = None,
    config_override: str | Path | None = None,
) -> int:
    """Present an interactive numbered close chooser for a floating popup."""
    stream = out if out is not None else sys.stdout
    try:
        panes = list_panes(session)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    tab = _active_tab_safe(session)
    tab_panes = _scope_panes_to_tab(panes, tab)
    tiled_panes = [
        p
        for p in tab_panes
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
        and p.get("id") is not None
    ]
    tiled_panes.sort(key=_pane_sort_key)

    state_map = _build_state_map(list_pane_states(session))
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for pane in tiled_panes:
        norm_id = normalize_pane_id(pane.get("id"))
        if not norm_id or norm_id in seen_ids:
            continue
        seen_ids.add(norm_id)
        rows.append(_make_target_record(pane, state_map.get(norm_id, {})))

    if not rows:
        stream.write(f"No open tiled panes in session {session!r}.\n")
        stream.flush()
        return 0

    fresh_rows = [r for r in rows if r["status"] == "fresh"]
    # Keys act on the real records in `rows`; the menu prints `shown`.
    shown = _stream_rows(cfg, state_map, rows, stream_redacted(session))
    lines: list[str] = [f"panemog · close pane ({session})", ""]
    if fresh_rows:
        lines.append(
            f"  [f] Sweep all fresh (○ new session) panes ({len(fresh_rows)})"
        )
        lines.append("")
    for idx, row in enumerate(shown):
        lines.append(_format_picker_row(cfg, idx, row))
    lines.append("")
    max_num = min(9, len(rows))
    num_hint = "[1]" if max_num == 1 else f"[1-{max_num}]"
    hints = [f"{num_hint} close & rebalance"]
    if fresh_rows:
        hints.append("[f] sweep fresh")
    hints.append("[q/Esc] cancel")
    lines.append("  " + "  ".join(hints))

    stream.write("\n".join(lines) + "\n")
    stream.flush()

    key_reader = read_key_fn if read_key_fn is not None else _read_single_key
    while True:
        key = _next_key(key_reader)
        if not key or key in ("q", "Q", "\x1b", "\x03"):
            stream.write("Cancelled.\n")
            stream.flush()
            return 0
        if key in ("f", "F"):
            if not fresh_rows:
                stream.write("No fresh panes to sweep.\n")
                stream.flush()
                continue
            try:
                results = execute_close(
                    session,
                    fresh_rows,
                    dry_run=False,
                    balance=True,
                    balance_fn=balance_fn,
                    config_override=config_override,
                )
            except RuntimeError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            closed_n = sum(1 for r in results if r["closed"])
            noun = "pane" if closed_n == 1 else "panes"
            stream.write(f"Swept {closed_n} fresh {noun}.\n")
            stream.flush()
            return 0 if all(r["ok"] for r in results) else 1
        if "1" <= key <= "9":
            idx = int(key) - 1
            if idx >= len(rows):
                stream.write(f"No pane #{idx + 1}.\n")
                stream.flush()
                continue
            chosen = rows[idx]
            if chosen["status"] in BLOCKED_STATUSES:
                desc = shown[idx]["title"] or chosen["agent"]
                stream.write(
                    f"Pane {chosen['pane_id']} ({desc}) is {chosen['status']}. "
                    "Close anyway? [y/N] "
                )
                stream.flush()
                confirm = _next_key(key_reader)
                if confirm not in ("y", "Y"):
                    if confirm in ("", "q", "Q", "\x1b", "\x03"):
                        stream.write("\nCancelled.\n")
                        stream.flush()
                        return 0
                    stream.write("\nSkipped.\n")
                    stream.flush()
                    continue
                stream.write("\n")
            try:
                results = execute_close(
                    session,
                    [chosen],
                    dry_run=False,
                    balance=True,
                    balance_fn=balance_fn,
                    config_override=config_override,
                )
            except RuntimeError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            if results and results[0]["ok"]:
                stream.write(f"Closed pane {results[0]['pane_id']}.\n")
                stream.flush()
                return 0
            stream.write(f"Failed to close pane {chosen['term_id']}.\n")
            stream.flush()
            return 1


def _blocked_entry(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "pane_id": record["term_id"],
        "norm_id": record["pane_id"],
        "agent": record["agent"],
        "status": record["status"],
        "title": record["title"],
        "is_floating": record["is_floating"],
    }


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2))


def cmd_close(
    args: argparse.Namespace,
    *,
    balance_fn: Callable[..., Any] | None = None,
) -> int:
    """CLI handler for ``mog close``."""
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    session = (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )

    if balance_fn is None:
        from panemog.cli import _cmd_balance

        balance_fn = _cmd_balance

    raw_target = getattr(args, "target", None)
    target = raw_target.strip() if isinstance(raw_target, str) and raw_target.strip() else None
    fresh_only = bool(getattr(args, "fresh", False))
    current = bool(getattr(args, "current", False))
    force = bool(getattr(args, "force", False))
    yes = bool(getattr(args, "yes", False))
    no_balance = bool(getattr(args, "no_balance", False))
    dry_run = bool(getattr(args, "dry_run", False))
    as_json = bool(getattr(args, "json", False))
    include_untracked = bool(getattr(args, "include_untracked", False))

    selector_count = int(target is not None) + int(fresh_only) + int(current)
    if selector_count > 1:
        msg = "Specify only one of target, --fresh, or --current."
        if as_json:
            _print_json({"session": session, "error": msg, "closed": [], "blocked": []})
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 2

    if selector_count == 0:
        is_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
        if is_tty and not as_json and not dry_run:
            return run_close_picker(
                session,
                cfg,
                balance_fn=None if no_balance else balance_fn,
                config_override=config_arg,
            )
        msg = (
            "Specify a target pane, --fresh, or --current "
            "(or run in a TTY for interactive chooser)."
        )
        if as_json:
            _print_json({"session": session, "error": msg, "closed": [], "blocked": []})
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 2

    try:
        panes = list_panes(session)
    except RuntimeError as exc:
        if as_json:
            _print_json({"session": session, "error": str(exc), "closed": [], "blocked": []})
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    states = list_pane_states(session)
    to_close, blocked = resolve_close_targets(
        panes,
        states,
        target=target,
        fresh_only=fresh_only,
        current=current,
        force=force,
        include_untracked=include_untracked,
    )
    redacted = stream_redacted(session)
    state_map = _build_state_map(states)
    blocked_rows = _stream_rows(cfg, state_map, [_blocked_entry(r) for r in blocked], redacted)

    if not to_close and not blocked:
        if fresh_only:
            if as_json:
                _print_json(
                    {
                        "session": session,
                        "dry_run": dry_run,
                        "force": force,
                        "balanced": False,
                        "closed": [],
                        "blocked": [],
                    }
                )
            else:
                print(f"No fresh panes to close in session {session!r}.")
            return 0
        msg = f"No matching panes found in session {session!r}."
        if as_json:
            _print_json(
                {
                    "session": session,
                    "dry_run": dry_run,
                    "force": force,
                    "balanced": False,
                    "closed": [],
                    "blocked": [],
                    "error": msg,
                }
            )
        else:
            print(msg, file=sys.stderr)
        return 1

    if not to_close and blocked and not dry_run:
        blocked_desc = ", ".join(
            f"{b['pane_id']} ({b['status']})" for b in blocked_rows
        )
        msg = (
            f"Refusing to close active pane(s): {blocked_desc}. "
            "Pass --force to close anyway."
        )
        if as_json:
            _print_json(
                {
                    "session": session,
                    "dry_run": False,
                    "force": force,
                    "balanced": False,
                    "closed": [],
                    "blocked": blocked_rows,
                    "error": msg,
                }
            )
        else:
            print(msg, file=sys.stderr)
        return 1

    non_fresh_count = sum(
        1 for t in to_close if str(t.get("status") or "").strip().lower() != "fresh"
    )
    if non_fresh_count > 1 and not yes and not dry_run:
        msg = (
            f"Pass --yes to close {non_fresh_count} non-fresh panes "
            "(or --dry-run to preview)."
        )
        if as_json:
            _print_json(
                {
                    "session": session,
                    "dry_run": False,
                    "force": force,
                    "balanced": False,
                    "closed": [],
                    "blocked": blocked_rows,
                    "error": msg,
                }
            )
        else:
            print(msg, file=sys.stderr)
        return 2

    rebalanced = False
    balance_rc = 0

    def _tracked_balance(balance_args: Any = None) -> int:
        nonlocal rebalanced, balance_rc
        rebalanced = True
        balance_rc = _invoke_balance_fn(balance_fn, balance_args)
        return balance_rc

    try:
        results = execute_close(
            session,
            to_close,
            dry_run=dry_run,
            balance=not no_balance,
            balance_fn=_tracked_balance if not no_balance else None,
            config_override=config_arg,
        )
    except RuntimeError as exc:
        if as_json:
            _print_json(
                {
                    "session": session,
                    "dry_run": dry_run,
                    "force": force,
                    "balanced": False,
                    "closed": [],
                    "blocked": blocked_rows,
                    "error": str(exc),
                }
            )
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    all_ok = all(r["ok"] for r in results)
    results = _stream_rows(cfg, state_map, results, redacted)
    if as_json:
        _print_json(
            {
                "session": session,
                "dry_run": dry_run,
                "force": force,
                "balanced": rebalanced,
                "closed": results,
                "blocked": blocked_rows,
            }
        )
        if not all_ok or (blocked_rows and not dry_run):
            return 1
        return balance_rc if balance_rc else 0

    if dry_run:
        if results:
            noun = "pane" if len(results) == 1 else "panes"
            print(f"[dry-run] Would close {len(results)} {noun}:")
            for r in results:
                label = (
                    f"{r['agent']}, {r['status']}" if r["agent"] != "-" else r["status"]
                )
                suffix = f" - {r['title']}" if r["title"] else ""
                print(f"  {r['pane_id']} ({label}){suffix}")
        if blocked_rows:
            noun = "pane" if len(blocked_rows) == 1 else "panes"
            print(
                f"[dry-run] Blocked {len(blocked_rows)} active {noun} (pass --force):"
            )
            for b in blocked_rows:
                label = (
                    f"{b['agent']}, {b['status']}" if b["agent"] != "-" else b["status"]
                )
                suffix = f" - {b['title']}" if b["title"] else ""
                print(f"  {b['pane_id']} ({label}){suffix}")
        return 0

    closed_ids = [r["pane_id"] for r in results if r["closed"]]
    failed_ids = [r["pane_id"] for r in results if not r["ok"]]
    if closed_ids:
        noun = "pane" if len(closed_ids) == 1 else "panes"
        suffix = " and rebalanced" if rebalanced else ""
        print(f"Closed {len(closed_ids)} {noun}{suffix}: {', '.join(closed_ids)}")
    if blocked_rows:
        blocked_desc = ", ".join(
            f"{b['pane_id']} ({b['status']})" for b in blocked_rows
        )
        print(
            f"Skipped active pane(s) (pass --force to close): {blocked_desc}",
            file=sys.stderr,
        )
    if failed_ids:
        print(f"Failed to close: {', '.join(failed_ids)}", file=sys.stderr)
        return 1
    if blocked_rows:
        return 1
    return balance_rc if balance_rc else 0
