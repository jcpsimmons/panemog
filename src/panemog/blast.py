"""Multi-pane prompt broadcast (`mog blast`)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import json
import math
import os
import sys
import time
from typing import Any, TextIO

from panemog import history as _history_mod
from panemog import sender as _sender_mod
from panemog import state as _state_mod
from panemog import zellij as _zellij_mod
from panemog.config import load_config
from panemog.history import record_event
from panemog.layout import parse_terminal_command
from panemog.redact import STREAM_HIDDEN, mask_pane_record, stream_redacted
from panemog.sender import format_terminal_pane_id, send_to_pane
from panemog.state import list_pane_states, normalize_pane_id
from panemog.zellij import list_panes

__all__ = [
    "select_blast_targets",
    "blast_prompt",
    "pick_targets_interactively",
    "cmd_blast",
]

_DEFAULT_LIST_PANES = list_panes
_DEFAULT_LIST_PANE_STATES = list_pane_states
_DEFAULT_SEND_TO_PANE = send_to_pane
_DEFAULT_RECORD_EVENT = record_event
_DEFAULT_SLEEP = time.sleep


def _list_panes(session: str | None) -> list[dict[str, Any]]:
    fn = list_panes if list_panes is not _DEFAULT_LIST_PANES else _zellij_mod.list_panes
    return fn(session)


def _list_pane_states(session: str | None) -> list[dict[str, Any]]:
    fn = (
        list_pane_states
        if list_pane_states is not _DEFAULT_LIST_PANE_STATES
        else _state_mod.list_pane_states
    )
    return fn(session)


def _send_to_pane(
    session: str | None,
    pane_id: str,
    text: str,
    *,
    press_enter: bool = True,
) -> bool:
    fn = send_to_pane if send_to_pane is not _DEFAULT_SEND_TO_PANE else _sender_mod.send_to_pane
    return fn(session, pane_id, text, press_enter=press_enter)


def _record_event(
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
    fn = record_event if record_event is not _DEFAULT_RECORD_EVENT else _history_mod.record_event
    fn(
        session,
        pane_id,
        agent,
        kind,
        title=title,
        duration=duration,
        cwd=cwd,
        ts=ts,
    )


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


def _infer_from_terminal_command(cmd: str | None) -> tuple[str, str]:
    """Extract ``(agent, cwd)`` from a ``mog _pane`` terminal command if present."""
    parsed = parse_terminal_command(cmd)
    if not parsed:
        return "", ""
    _, cmd_args = parsed
    agent = ""
    cwd = ""
    i = 0
    while i < len(cmd_args):
        tok = cmd_args[i]
        if tok == "--agent" and i + 1 < len(cmd_args) and not agent:
            agent = cmd_args[i + 1].strip()
            i += 2
            continue
        if tok.startswith("--agent=") and not agent:
            agent = tok.split("=", 1)[1].strip()
            i += 1
            continue
        if tok == "--cwd" and i + 1 < len(cmd_args) and not cwd:
            cwd = cmd_args[i + 1].strip()
            i += 2
            continue
        if tok.startswith("--cwd=") and not cwd:
            cwd = tok.split("=", 1)[1].strip()
            i += 1
            continue
        i += 1
    return agent, cwd


def _parse_pane_csv(raw_csv: str | None) -> set[str]:
    """Parse a comma-separated list of pane IDs into normalized IDs."""
    if not raw_csv or not isinstance(raw_csv, str):
        return set()
    ids: set[str] = set()
    for part in raw_csv.split(","):
        norm = normalize_pane_id(part)
        if norm:
            ids.add(norm)
    return ids


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _id_sort_key(raw_id: Any) -> tuple[int, int | str]:
    norm = normalize_pane_id(raw_id) if raw_id is not None else ""
    if norm.isascii() and norm.isdigit():
        return (0, int(norm))
    return (1, norm)


def _pane_sort_key(pane: dict[str, Any]) -> tuple[int, int, int, int, int, int | str]:
    tab_pos = _safe_int(pane.get("tab_position"), 0)
    is_floating = int(bool(pane.get("is_floating")))
    y = _safe_int(pane.get("pane_y"), 0)
    x = _safe_int(pane.get("pane_x"), 0)
    kind, val = _id_sort_key(pane.get("id"))
    return (tab_pos, is_floating, y, x, kind, val)


def _prompt_preview(text: str, max_chars: int = 48) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


def _resolve_session(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    return (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )


def select_blast_targets(
    session: str | None,
    *,
    agent: str | None = None,
    idle_only: bool = False,
    fresh_only: bool = False,
    panes_csv: str | None = None,
    exclude_csv: str | None = None,
    all_panes: bool = False,
    panes: Sequence[dict[str, Any]] | None = None,
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Resolve ordered blast target dicts for ``session``.

    Each returned dict has keys ``{"pane_id", "agent", "status", "title", "cwd"}``.
    Plugin and suppressed panes are always skipped; floating panes are skipped
    unless explicitly included via ``panes_csv``. Pane IDs in ``exclude_csv`` are
    always ignored. Returns ``[]`` when no filter flag is provided.
    """
    agent_filter = agent.strip().lower() if isinstance(agent, str) and agent.strip() else ""
    has_panes_csv = panes_csv is not None and bool(str(panes_csv).strip())
    explicit_ids = _parse_pane_csv(panes_csv) if has_panes_csv else set()

    if not (all_panes or agent_filter or idle_only or fresh_only or has_panes_csv):
        return []
    if has_panes_csv and not explicit_ids:
        return []

    exclude_ids = _parse_pane_csv(exclude_csv)
    allowed_statuses: set[str] | None = None
    if idle_only or fresh_only:
        allowed_statuses = set()
        if idle_only:
            allowed_statuses.add("idle")
        if fresh_only:
            allowed_statuses.add("fresh")

    live_panes = list(_list_panes(session) if panes is None else panes)
    raw_states = _list_pane_states(session) if states is None else states
    state_map = _build_state_map(raw_states)

    ordered_panes = sorted(live_panes, key=_pane_sort_key)
    seen_ids: set[str] = set()
    targets: list[dict[str, Any]] = []

    for pane in ordered_panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        norm_id = normalize_pane_id(raw_id)
        if not norm_id or norm_id in seen_ids:
            continue
        seen_ids.add(norm_id)

        if norm_id in exclude_ids:
            continue
        if has_panes_csv and norm_id not in explicit_ids:
            continue
        if pane.get("is_floating") and norm_id not in explicit_ids:
            continue

        st = state_map.get(norm_id, {})
        cmd_agent, cmd_cwd = _infer_from_terminal_command(pane.get("terminal_command"))
        pane_agent = str(st.get("agent") or cmd_agent or "").strip()
        pane_status = str(st.get("status") or "").strip().lower()
        pane_title = str(st.get("title") or pane.get("title") or "").strip()
        pane_cwd = str(st.get("cwd") or pane.get("cwd") or cmd_cwd or "").strip()

        if agent_filter and pane_agent.lower() != agent_filter:
            continue
        if allowed_statuses is not None and pane_status not in allowed_statuses:
            continue

        targets.append(
            {
                "pane_id": format_terminal_pane_id(norm_id),
                "agent": pane_agent,
                "status": pane_status,
                "title": pane_title,
                "cwd": pane_cwd,
            }
        )

    return targets


def blast_prompt(
    session: str | None,
    targets: Sequence[dict[str, Any]],
    text: str,
    *,
    press_enter: bool = True,
    stagger_ms: int | float = 100,
    dry_run: bool = False,
    sleep_fn: Callable[[float], Any] = _DEFAULT_SLEEP,
) -> list[dict[str, Any]]:
    """Send ``text`` to each target pane with optional stagger and history logging."""
    if not isinstance(text, str) or text == "":
        raise ValueError("Prompt text cannot be empty.")

    try:
        stagger_val = float(stagger_ms)
    except (TypeError, ValueError) as exc:
        raise ValueError("stagger_ms must be a non-negative number.") from exc
    if not math.isfinite(stagger_val) or stagger_val < 0:
        raise ValueError("stagger_ms must be >= 0.")

    target_list = list(targets)
    if not target_list:
        return []

    sleeper = time.sleep if sleep_fn is _DEFAULT_SLEEP else sleep_fn
    delay_sec = stagger_val / 1000.0
    results: list[dict[str, Any]] = []
    any_sent = False

    for idx, target in enumerate(target_list):
        raw_id = target.get("pane_id")
        term_id = format_terminal_pane_id(raw_id)
        if not term_id:
            raise ValueError("Target pane_id cannot be empty.")

        agent = str(target.get("agent") or "").strip()
        status = str(target.get("status") or "").strip()
        title = str(target.get("title") or "").strip()
        cwd = str(target.get("cwd") or "").strip()

        if dry_run:
            ok = True
            sent = False
        else:
            ok = bool(_send_to_pane(session, term_id, text, press_enter=press_enter))
            sent = ok
            if ok:
                any_sent = True
                _record_event(
                    str(session or ""),
                    term_id,
                    agent,
                    "blast",
                    title=title or _prompt_preview(text),
                    cwd=cwd,
                )

        results.append(
            {
                "pane_id": term_id,
                "agent": agent,
                "status": status,
                "title": title,
                "cwd": cwd,
                "sent": sent,
                "ok": ok,
            }
        )

        if not dry_run and delay_sec > 0 and idx < len(target_list) - 1:
            sleeper(delay_sec)

    if any_sent:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("working")
        except Exception:
            pass

    return results


def _parse_selection_spec(spec: str, count: int) -> list[int]:
    """Parse ``'a'`` or comma-separated 1-based indices/ranges like ``'1,3-5'``."""
    cleaned = spec.strip().lower()
    if not cleaned:
        raise ValueError("Empty selection.")
    if cleaned in ("a", "all", "*"):
        return list(range(count))

    selected: set[int] = set()
    for raw_part in cleaned.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"Invalid selection segment in {spec!r}.")
        if "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"Invalid range {part!r}.")
            start = int(bounds[0].strip())
            end = int(bounds[1].strip())
            if start < 1 or end > count or start > end:
                raise ValueError(f"Range {part!r} out of bounds (1-{count}).")
            selected.update(range(start - 1, end))
        else:
            if not part.isdigit():
                raise ValueError(f"Invalid index {part!r}.")
            num = int(part)
            if num < 1 or num > count:
                raise ValueError(f"Index {num} out of bounds (1-{count}).")
            selected.add(num - 1)

    return sorted(selected)


def _stream_rows(session: str | None, rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows as printed in stream mode: header slot label, no folder."""
    try:
        state_map = _build_state_map(_list_pane_states(session))
    except Exception:
        state_map = {}
    return [
        mask_pane_record(
            r, slot=state_map.get(normalize_pane_id(str(r.get("pane_id") or "")), {}).get("slot")
        )
        for r in rows
    ]


def pick_targets_interactively(
    targets_or_session: Sequence[dict[str, Any]] | str | None,
    *,
    exclude_csv: str | None = None,
    input_fn: Callable[[str], str] | None = None,
    out: TextIO | None = None,
    session: str | None = None,
    redacted: bool = False,
) -> list[dict[str, Any]]:
    """Prompt the user in a TTY to select one or more panes via numbers/ranges or ``a``."""
    if isinstance(targets_or_session, str) or targets_or_session is None:
        candidates = select_blast_targets(
            targets_or_session,
            all_panes=True,
            exclude_csv=exclude_csv,
        )
    else:
        candidates = list(targets_or_session)

    if not candidates:
        return []

    stream = out if out is not None else sys.stdout
    reader = input_fn if input_fn is not None else input

    # Selection returns the real records; only the menu is masked in stream mode.
    shown = _stream_rows(session, candidates) if redacted else candidates
    stream.write("Select target panes (e.g. 1,3-5, a=all, q=cancel):\n")
    for idx, item in enumerate(shown, start=1):
        pane_id = str(item.get("pane_id") or "-")
        agent = str(item.get("agent") or "").strip()
        status = str(item.get("status") or "").strip()
        title = str(item.get("title") or "").strip() or "(untitled)"
        meta = ", ".join(part for part in (agent, status) if part)
        meta_str = f" [{meta}]" if meta else ""
        stream.write(f"  {idx}) {pane_id}{meta_str}  {title}\n")
    stream.flush()

    while True:
        try:
            raw = reader("Targets [1,3-5 / a / q]: ")
        except (EOFError, KeyboardInterrupt):
            stream.write("\n")
            stream.flush()
            return []

        choice = raw.strip()
        if not choice or choice.lower() in ("q", "quit", "cancel"):
            return []

        try:
            indices = _parse_selection_spec(choice, len(candidates))
        except ValueError as exc:
            stream.write(f"{exc} Enter 1-{len(candidates)}, 'a' for all, or 'q' to cancel.\n")
            stream.flush()
            continue

        return [candidates[i] for i in indices]


def _emit_error(msg: str, *, as_json: bool, session: str, dry_run: bool) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "session": session,
                    "dry_run": dry_run,
                    "error": msg,
                    "panes": [],
                },
                indent=2,
            )
        )
    else:
        print(f"Error: {msg}", file=sys.stderr)


def build_blast_parser() -> argparse.ArgumentParser:
    """Build a standalone parser matching ``mog blast`` arguments."""
    parser = argparse.ArgumentParser(prog="mog blast")
    parser.add_argument("--prompt", "-m", dest="prompt", help="Prompt text to broadcast")
    parser.add_argument("--all", action="store_true", help="Target all eligible panes")
    parser.add_argument("--idle", action="store_true", help="Target idle panes")
    parser.add_argument("--fresh", action="store_true", help="Target fresh panes")
    parser.add_argument("--agent", help="Filter target panes by agent name")
    parser.add_argument("--panes", help="Comma-separated target pane IDs")
    parser.add_argument("--exclude", help="Comma-separated pane IDs to exclude")
    parser.add_argument(
        "--no-enter",
        action="store_true",
        help="Write prompt without pressing Enter",
    )
    parser.add_argument(
        "--stagger-ms",
        type=int,
        default=100,
        help="Delay in milliseconds between pane sends (default: 100)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview targets without sending")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("-s", "--session", help="Zellij session name")
    parser.add_argument("--config", help="Path to config.toml")
    return parser


def _read_prompt_from_input_or_stdin(
    *,
    as_json: bool,
    session: str,
    dry_run: bool,
) -> tuple[str | None, int]:
    if sys.stdin.isatty():
        try:
            raw = input("Prompt: ")
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.", file=sys.stderr)
            return None, 1
        prompt = raw.rstrip("\r\n")
    else:
        prompt = sys.stdin.read().rstrip("\r\n")

    if not prompt.strip():
        _emit_error("Prompt text cannot be empty.", as_json=as_json, session=session, dry_run=dry_run)
        return None, 2
    return prompt, 0


def _parse_stagger_ms(raw_stagger: Any) -> tuple[float, int | float] | None:
    """Validate and normalize ``--stagger-ms``; returns ``(float_val, display_val)`` or None."""
    if raw_stagger is None:
        return 100.0, 100
    try:
        stagger_val = float(raw_stagger)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(stagger_val) or stagger_val < 0:
        return None
    stagger_out: int | float = int(stagger_val) if stagger_val.is_integer() else stagger_val
    return stagger_val, stagger_out


def _resolve_cli_targets(
    args: argparse.Namespace,
    session: str,
    *,
    as_json: bool,
    dry_run: bool,
) -> tuple[list[dict[str, Any]] | None, int]:
    """Resolve blast targets from explicit CLI filters or TTY interactive fallback."""
    all_panes = bool(getattr(args, "all", False) or getattr(args, "all_panes", False))
    idle_only = bool(getattr(args, "idle", False) or getattr(args, "idle_only", False))
    fresh_only = bool(getattr(args, "fresh", False) or getattr(args, "fresh_only", False))
    raw_agent = getattr(args, "agent", None)
    agent = raw_agent.strip() if isinstance(raw_agent, str) and raw_agent.strip() else None

    panes_csv = getattr(args, "panes", None)
    if panes_csv is None:
        panes_csv = getattr(args, "panes_csv", None)
    if panes_csv is not None and not str(panes_csv).strip():
        _emit_error("--panes cannot be empty.", as_json=as_json, session=session, dry_run=dry_run)
        return None, 2

    exclude_csv = getattr(args, "exclude", None)
    if exclude_csv is None:
        exclude_csv = getattr(args, "exclude_csv", None)

    has_panes_csv = panes_csv is not None and bool(str(panes_csv).strip())
    has_explicit_filter = bool(all_panes or idle_only or fresh_only or agent or has_panes_csv)

    if has_explicit_filter:
        targets = select_blast_targets(
            session,
            agent=agent,
            idle_only=idle_only,
            fresh_only=fresh_only,
            panes_csv=panes_csv,
            exclude_csv=exclude_csv,
            all_panes=all_panes,
        )
        if not targets:
            _emit_error(
                f"No matching panes found in session {session!r}.",
                as_json=as_json,
                session=session,
                dry_run=dry_run,
            )
            return None, 1
        return targets, 0

    is_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if not is_tty or as_json:
        _emit_error(
            "Specify a target filter (--all, --idle, --fresh, --agent, or --panes) "
            "or run in a TTY for interactive selection.",
            as_json=as_json,
            session=session,
            dry_run=dry_run,
        )
        return None, 2

    candidates = select_blast_targets(session, all_panes=True, exclude_csv=exclude_csv)
    if not candidates:
        _emit_error(
            f"No eligible panes found in session {session!r}.",
            as_json=as_json,
            session=session,
            dry_run=dry_run,
        )
        return None, 1

    targets = pick_targets_interactively(
        candidates, session=session, redacted=stream_redacted(session)
    )
    if not targets:
        print("Cancelled.")
        return None, 0
    return targets, 0


def _print_blast_output(
    results: list[dict[str, Any]],
    *,
    session: str,
    prompt_text: str,
    press_enter: bool,
    stagger_out: int | float,
    dry_run: bool,
    as_json: bool,
) -> int:
    """Format and emit JSON or human-readable output for ``cmd_blast``."""
    all_ok = all(r["ok"] for r in results)
    # The prompt already went to the real panes; mask what is printed in stream mode.
    redacted = stream_redacted(session)
    shown_prompt = prompt_text
    if redacted:
        shown_prompt = STREAM_HIDDEN
        results = _stream_rows(session, results)

    if as_json:
        payload: dict[str, Any] = {
            "session": session,
            "dry_run": dry_run,
            "prompt": shown_prompt,
            "press_enter": press_enter,
            "stagger_ms": stagger_out,
            "count": len(results),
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
            f"[dry-run] Would blast to {len(results)} {noun} "
            f"(enter={enter_desc}, stagger={stagger_out}ms): "
            + (f"({shown_prompt})" if redacted else repr(prompt_text))
        )
        for r in results:
            agent_disp = r["agent"] or "-"
            status_disp = r["status"] or "-"
            label = f"{agent_disp}, {status_disp}" if agent_disp != "-" else status_disp
            suffix = f" - {r['title']}" if r["title"] else ""
            print(f"  {r['pane_id']} ({label}){suffix}")
        return 0

    sent_ids = [r["pane_id"] for r in results if r["ok"]]
    failed_ids = [r["pane_id"] for r in results if not r["ok"]]
    if sent_ids:
        noun = "pane" if len(sent_ids) == 1 else "panes"
        print(f"Blasted to {len(sent_ids)} {noun}: {', '.join(sent_ids)}")
    if failed_ids:
        print(f"Failed to blast to: {', '.join(failed_ids)}", file=sys.stderr)
        return 1
    return 0


def cmd_blast(args: argparse.Namespace) -> int:
    """CLI handler for ``mog blast``."""
    cfg = load_config(getattr(args, "config", None))
    session = _resolve_session(args, cfg)
    dry_run = bool(getattr(args, "dry_run", False))
    as_json = bool(getattr(args, "json", False))
    press_enter = not bool(getattr(args, "no_enter", False))

    parsed_stagger = _parse_stagger_ms(getattr(args, "stagger_ms", 100))
    if parsed_stagger is None:
        _emit_error(
            "--stagger-ms must be a non-negative number.",
            as_json=as_json,
            session=session,
            dry_run=dry_run,
        )
        return 2
    stagger_val, stagger_out = parsed_stagger

    raw_prompt = getattr(args, "prompt", None)
    prompt_text = ""
    if raw_prompt is not None:
        prompt_text = str(raw_prompt)
        if not prompt_text.strip():
            _emit_error(
                "Prompt text cannot be empty.",
                as_json=as_json,
                session=session,
                dry_run=dry_run,
            )
            return 2

    try:
        targets, target_rc = _resolve_cli_targets(
            args, session, as_json=as_json, dry_run=dry_run
        )
    except RuntimeError as exc:
        _emit_error(str(exc), as_json=as_json, session=session, dry_run=dry_run)
        return 1
    if targets is None:
        return target_rc

    if raw_prompt is None:
        resolved_prompt, err_rc = _read_prompt_from_input_or_stdin(
            as_json=as_json,
            session=session,
            dry_run=dry_run,
        )
        if resolved_prompt is None:
            return err_rc
        prompt_text = resolved_prompt

    try:
        results = blast_prompt(
            session,
            targets,
            prompt_text,
            press_enter=press_enter,
            stagger_ms=stagger_val,
            dry_run=dry_run,
        )
    except RuntimeError as exc:
        _emit_error(str(exc), as_json=as_json, session=session, dry_run=dry_run)
        return 1
    except ValueError as exc:
        _emit_error(str(exc), as_json=as_json, session=session, dry_run=dry_run)
        return 2

    return _print_blast_output(
        results,
        session=session,
        prompt_text=prompt_text,
        press_enter=press_enter,
        stagger_out=stagger_out,
        dry_run=dry_run,
        as_json=as_json,
    )
