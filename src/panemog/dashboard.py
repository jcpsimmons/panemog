"""Live zero-dependency TUI dashboard (`mog top` / `mog status -w`)."""

from __future__ import annotations

import argparse
import curses
import inspect
import io
import locale
import math
import os
import shutil
import sys
import time
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, Callable

from panemog.checkouts import shared_checkouts
from panemog.closer import execute_close
from panemog.config import format_pane_title, load_config
from panemog.context_meter import format_context_badge, heat_tier, read_context_metrics
from panemog.gitinfo import format_git_badge, get_git_info, pane_title_with_git
from panemog.layout import parse_terminal_command
from panemog.peek import tail_pane_output
from panemog.redact import STREAM_HIDDEN, mask_pane_record, stream_redacted
from panemog.state import list_pane_states
from panemog.zellij import (
    dump_screen,
    focus_pane_id,
    is_grid_pane,
    list_panes,
    toggle_fullscreen,
    write_bytes,
    write_chars,
)

_AGENT_EMOJIS: dict[str, str] = {
    "agy": "🔵",
    "claude": "🟠",
    "codex": "🟢",
}
_VALID_STATUSES = frozenset({"waiting", "working", "idle", "fresh"})
_FOOTER_HINTS = (
    "[Enter] foc [z] zm [p] pk [c] clr [x] cls [i] inb [s] sfx [v] red [q] quit"
)


def _format_age(seconds: float | int | None) -> str:
    """Format an elapsed duration in seconds into a compact human-readable age."""
    if seconds is None:
        return "-"
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return "-"
    if math.isnan(val) or math.isinf(val) or val < 0:
        return "-"
    secs = int(val)
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def _normalize_ids(raw_id: Any) -> tuple[str, str]:
    raw = str(raw_id if raw_id is not None else "").strip()
    if not raw:
        return "", ""
    if raw.startswith("terminal_"):
        pid = raw[len("terminal_") :]
        return pid, raw
    return raw, f"terminal_{raw}"


def _id_sort_key(raw_id: Any) -> tuple[int, int | str]:
    pid, _ = _normalize_ids(raw_id)
    if pid.isdigit():
        return (0, int(pid))
    return (1, pid)


def _pane_sort_key(pane: dict[str, Any]) -> tuple[int, int, int, int | str]:
    y = int(pane.get("pane_y") or 0)
    x = int(pane.get("pane_x") or 0)
    kind, val = _id_sort_key(pane.get("id"))
    return (y, x, kind, val)


def _extract_last_prompt(state: dict[str, Any]) -> str:
    raw = state.get("last_prompt")
    if not raw:
        history = state.get("history")
        if isinstance(history, list) and history:
            raw = history[-1]
    if not raw and isinstance(state.get("job"), dict):
        raw = state["job"].get("prompt")
    if not raw:
        return ""
    return " ".join(str(raw).split())


def _infer_from_terminal_command(cmd: str | None) -> tuple[str, str]:
    parsed = parse_terminal_command(cmd)
    if not parsed:
        return "", ""
    _, args = parsed
    agent = ""
    cwd = ""
    i = 0
    while i < len(args) - 1:
        if args[i] == "--agent" and not agent:
            agent = args[i + 1]
            i += 2
            continue
        if args[i] == "--cwd" and not cwd:
            cwd = args[i + 1]
            i += 2
            continue
        i += 1
    return agent, cwd


def _build_row(
    cfg: dict[str, Any],
    *,
    pane_id: str,
    term_id: str,
    state: dict[str, Any],
    pane: dict[str, Any] | None,
    now_ts: float,
    git_cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cmd_agent, cmd_cwd = _infer_from_terminal_command(
        pane.get("terminal_command") if pane else None
    )
    agent = str(state.get("agent") or cmd_agent or "-")
    status = str(state.get("status") or "-")
    pane_title = str(pane.get("title") or "") if pane else ""
    title = str(state.get("title") or pane_title or "")
    cwd = str(state.get("cwd") or (pane or {}).get("cwd") or cmd_cwd or "")
    git_info = get_git_info(cwd, cache=git_cache) if cwd else None
    branch = format_git_badge(git_info)
    last_prompt = _extract_last_prompt(state)
    is_focused = bool(pane.get("is_focused", False)) if pane else bool(state.get("is_focused", False))

    raw_updated = state.get("updated")
    updated: float | None = None
    if raw_updated is not None:
        try:
            val = float(raw_updated)
            if not math.isnan(val) and not math.isinf(val) and val > 0:
                updated = val
        except (TypeError, ValueError):
            updated = None

    age_sec = max(0.0, now_ts - updated) if updated is not None else None
    age_str = _format_age(age_sec) if age_sec is not None else "-"
    heat = heat_tier(status, age_sec, cfg)

    context_badge = ""
    if agent not in ("", "-"):
        try:
            metrics = read_context_metrics(agent, str(state.get("session_id") or ""), cwd)
            context_badge = format_context_badge(metrics)
        except Exception:
            context_badge = ""

    if agent not in ("", "-") and status in _VALID_STATUSES:
        effective_title = pane_title_with_git(cfg, title, cwd) if cwd else title
        formatted_title = format_pane_title(cfg, agent, status, effective_title, heat=heat)
    else:
        formatted_title = title

    return {
        "pane_id": pane_id,
        "term_id": term_id,
        "agent": agent,
        "status": status,
        "title": title,
        "cwd": cwd,
        "branch": branch,
        "git": git_info,
        "last_prompt": last_prompt,
        "is_focused": is_focused,
        "updated": updated,
        "age_str": age_str,
        "heat": heat,
        "context_badge": context_badge,
        "formatted_title": formatted_title,
        "slot": state.get("slot"),
    }


def collect_dashboard_rows(
    session: str,
    cfg: dict[str, Any],
    *,
    now: float | None = None,
    git_cache: dict[str, Any] | None = None,
    redacted: bool | None = None,
) -> list[dict[str, Any]]:
    """Query live panes and saved pane states, returning merged rows in reading order.

    Under stream privacy (``redacted``, re-read from state when None) each row is
    masked: slot label for the title, no folder, branch or prompt.
    """
    rows = _collect_dashboard_rows(session, cfg, now=now, git_cache=git_cache)
    if redacted is None:
        redacted = stream_redacted(session)
    if not redacted:
        return rows
    return [mask_pane_record(r, slot=r.get("slot"), cfg=cfg) for r in rows]


def _collect_dashboard_rows(
    session: str,
    cfg: dict[str, Any],
    *,
    now: float | None,
    git_cache: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    now_ts = time.time() if now is None else float(now)
    panes = list_panes(session)
    raw_states = list_pane_states(session)

    states_by_id: dict[str, dict[str, Any]] = {}
    for st in raw_states:
        pid, term_id = _normalize_ids(st.get("pane_id"))
        if pid:
            states_by_id[pid] = st
        if term_id:
            states_by_id[term_id] = st

    if panes:
        terminal_panes = [
            p
            for p in panes
            if not p.get("is_plugin") and not p.get("is_suppressed")
        ]
        terminal_panes.sort(key=_pane_sort_key)
        rows: list[dict[str, Any]] = []
        for p in terminal_panes:
            pid, term_id = _normalize_ids(p.get("id"))
            if not pid:
                continue
            st = states_by_id.get(pid) or states_by_id.get(term_id) or {}
            if not is_grid_pane(p, st):
                continue
            rows.append(
                _build_row(
                    cfg,
                    pane_id=pid,
                    term_id=term_id,
                    state=st,
                    pane=p,
                    now_ts=now_ts,
                    git_cache=git_cache,
                )
            )
        peers = shared_checkouts({
            row["pane_id"]: row["cwd"] for row in rows if row["agent"] != "-"
        })
        for row in rows:
            if row["pane_id"] in peers:
                row["shared_with"] = peers[row["pane_id"]]
        return rows

    if not raw_states:
        return []

    sorted_states = sorted(raw_states, key=lambda s: _id_sort_key(s.get("pane_id")))
    rows = []
    for st in sorted_states:
        pid, term_id = _normalize_ids(st.get("pane_id"))
        if not pid:
            continue
        rows.append(
            _build_row(
                cfg,
                pane_id=pid,
                term_id=term_id,
                state=st,
                pane=None,
                now_ts=now_ts,
                git_cache=git_cache,
            )
        )
    return rows


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _display_width(text: str) -> int:
    return sum(_char_width(ch) for ch in text)


def _truncate_display(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if _display_width(text) <= max_width:
        return text
    if max_width == 1:
        for ch in text:
            if _char_width(ch) <= 1:
                return ch
        return "…"
    out: list[str] = []
    cur = 0
    limit = max_width - 1
    for ch in text:
        cw = _char_width(ch)
        if cur + cw > limit:
            break
        out.append(ch)
        cur += cw
    out.append("…")
    return "".join(out)


def _pad_display(text: str, target_width: int) -> str:
    truncated = _truncate_display(text, target_width)
    pad = max(0, target_width - _display_width(truncated))
    return truncated + (" " * pad)


def _status_badge(agent: str, status: str) -> str:
    if status == "waiting":
        return "🔴 WAIT"
    if status == "fresh":
        return "○"
    emoji = _AGENT_EMOJIS.get(agent, "⚪" if agent and agent != "-" else "")
    if status == "working":
        return f"{emoji} ●".strip()
    if status == "idle":
        return f"{emoji} ✓".strip()
    return "-"


def _cwd_basename(cwd: str) -> str:
    cleaned = cwd.strip()
    if not cleaned:
        return "-"
    stripped = cleaned.rstrip("/\\")
    if not stripped:
        return "/"
    return os.path.basename(stripped) or stripped


def render_dashboard_lines(
    session: str,
    rows: list[dict[str, Any]],
    *,
    selected: int = 0,
    width: int = 100,
    status_msg: str = "",
    sound_on: bool | None = None,
    redacted: bool = False,
    pet_lines: list[str] | None = None,
    toast: dict[str, Any] | None = None,
) -> list[str]:
    """Render a deterministic plain-text table snapshot of dashboard rows."""
    width = max(1, int(width))
    counts = {
        "waiting": sum(1 for r in rows if r.get("status") == "waiting"),
        "working": sum(1 for r in rows if r.get("status") == "working"),
        "idle": sum(1 for r in rows if r.get("status") == "idle"),
        "fresh": sum(1 for r in rows if r.get("status") == "fresh"),
    }
    header = (
        f"panemog · {session} · {len(rows)} panes "
        f"({counts['waiting']} waiting, {counts['working']} working, "
        f"{counts['idle']} idle, {counts['fresh']} fresh)"
    )
    header_flags: list[str] = []
    if sound_on is not None:
        header_flags.append("[SOUND:ON]" if sound_on else "[SOUND:OFF]")
    if redacted:
        header_flags.append("[REDACT]")
    if header_flags:
        header = f"{header} {' '.join(header_flags)}"

    has_branch = any(bool(str(r.get("branch") or "").strip()) for r in rows)
    has_context = any(bool(str(r.get("context_badge") or "").strip()) for r in rows)
    ctx_col_w = 6 if has_context else 0  # "  CTX " (4-5 chars + 2 gap)
    fixed_prefix = 27 + (ctx_col_w if has_context else 0)  # selector(5)+sp+badge(7)+sp+agent(6)+sp+age(4)+[+ctx]+sp(2)

    if has_branch:
        max_branch = max(
            (_display_width(str(r.get("branch") or "-")) for r in rows),
            default=6,
        )
        if width >= 90:
            title_w, cwd_w = 20, 12
            branch_w = max(6, min(18, max_branch))
        elif width >= 70:
            title_w, cwd_w = 14, 10
            branch_w = max(6, min(14, max_branch))
        else:
            avail = max(12, width - fixed_prefix)
            branch_w = max(6, min(10, avail // 3))
            rem = max(6, avail - branch_w - 2)
            title_w = max(6, (rem * 3) // 5)
            cwd_w = max(4, rem - title_w - 2)
        prompt_w = max(0, width - fixed_prefix - title_w - 2 - cwd_w - 2 - branch_w - 2)
    else:
        branch_w = 0
        if width >= 90:
            title_w, cwd_w = 24, 14
        elif width >= 70:
            title_w, cwd_w = 16, 11
        else:
            avail = max(12, width - fixed_prefix)
            title_w = max(8, (avail * 3) // 5)
            cwd_w = max(4, avail - title_w - 2)
        prompt_w = max(0, width - fixed_prefix - title_w - 2 - cwd_w - 2)

    col_header = (
        f"{'  #':<5} "
        f"{_pad_display('STATUS', 7)} "
        f"{_pad_display('AGENT', 6)} "
        f"{'AGE':>4}"
    )
    if has_context:
        col_header = f"{col_header} {'CTX':>5}"
    col_header = f"{col_header}  {_pad_display('TITLE', title_w)}  {_pad_display('DIR', cwd_w)}"
    if has_branch:
        col_header = f"{col_header}  {_pad_display('BRANCH', branch_w)}"
    if prompt_w >= 6:
        col_header = f"{col_header}  PROMPT"

    lines: list[str] = [
        _truncate_display(header, width),
        _truncate_display(col_header.rstrip(), width),
    ]

    if not rows:
        lines.append(_truncate_display("  No panes found.", width))
    else:
        sel_idx = max(0, min(selected, len(rows) - 1))
        for idx, row in enumerate(rows):
            marker = ">" if idx == sel_idx else " "
            focus_mark = "*" if row.get("is_focused") else " "
            num_str = f"{idx + 1:>2}"
            warning = "!" if row.get("shared_with") else " "
            prefix = f"{marker}{num_str}{warning}{focus_mark}"
            agent = str(row.get("agent") or "-")
            status = str(row.get("status") or "-")
            badge = _status_badge(agent, status)
            age_str = str(row.get("age_str") or "-")
            title = str(row.get("title") or "-")
            cwd_base = _cwd_basename(str(row.get("cwd") or ""))
            prompt = " ".join(str(row.get("last_prompt") or "").split())

            ctx_badge = str(row.get("context_badge") or "")
            age_col = _truncate_display(age_str, 4)

            line = (
                f"{prefix} "
                f"{_pad_display(badge, 7)} "
                f"{_pad_display(agent, 6)} "
                f"{age_col:>4}"
            )
            if has_context:
                line = f"{line} {_truncate_display(ctx_badge or '-', 5):>5}"
            line = f"{line}  {_pad_display(title, title_w)}  {_pad_display(cwd_base, cwd_w)}"
            if has_branch:
                branch_text = str(row.get("branch") or "-")
                line = f"{line}  {_pad_display(branch_text, branch_w)}"
            if prompt and prompt_w >= 4:
                line = f"{line}  {_truncate_display(prompt, prompt_w)}"
            lines.append(_truncate_display(line.rstrip(), width))

    effective_status = status_msg
    if not effective_status and toast:
        try:
            from panemog.retro_fx import render_toast_banner

            effective_status = render_toast_banner(toast, width=width)
        except Exception:
            effective_status = ""

    if effective_status:
        lines.append(_truncate_display(f"  {effective_status}", width))
    hints = _FOOTER_HINTS
    if rows and rows[sel_idx].get("shared_with"):
        peers = ", ".join(
            f"#{i}" for i, row in enumerate(rows, 1)
            if row.get("pane_id") in rows[sel_idx]["shared_with"]
        )
        action = "" if redacted else "  [w] worktree"
        hints = f"! Shared checkout with {peers}{action}  [q] quit"
    elif any(r.get("shared_with") for r in rows):
        hints = "! Shared checkout  " + hints
    lines.append(_truncate_display(hints, width))
    if pet_lines:
        for pline in pet_lines[:3]:
            lines.append(_truncate_display(f"  {pline}", width))
    return lines


def _invoke_action(cb: Callable[..., Any], *args: Any) -> Any:
    try:
        sig = inspect.signature(cb)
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
        if accepts_varargs:
            return cb()
        return cb(*args[: len(positional)])
    except (ValueError, TypeError):
        return cb()


def _focus_row(
    session: str,
    row: dict[str, Any],
    actions: dict[str, Callable[..., Any]],
) -> bool:
    target = str(row.get("term_id") or row.get("pane_id") or "")
    if not target:
        return False
    focus_cb = actions.get("focus")
    if focus_cb is not None:
        return bool(_invoke_action(focus_cb, session, target))
    return focus_pane_id(session, target)


def _run_named_action(
    actions: dict[str, Callable[..., Any]],
    key: str,
    session: str,
    cfg: dict[str, Any],
    *,
    default_ok: str,
    missing_msg: str,
) -> str:
    cb = actions.get(key)
    if cb is None:
        return missing_msg
    try:
        res = _invoke_action(cb, session, cfg)
    except Exception as exc:
        return f"Error: {exc}"
    if isinstance(res, str) and res.strip():
        return res.strip()
    if res is False:
        return f"{key.capitalize()} failed"
    return default_ok


def _draw_curses_frame(
    stdscr: Any,
    lines: list[str],
    *,
    rows: list[dict[str, Any]],
    selected: int,
    max_y: int,
    has_status_msg: bool,
    extra_footer: int = 0,
) -> None:
    stdscr.erase()
    if max_y <= 0:
        stdscr.refresh()
        return

    header_count = 2
    footer_count = (2 if has_status_msg else 1) + max(0, int(extra_footer))
    body_lines = lines[header_count : len(lines) - footer_count]
    footer_lines = lines[len(lines) - footer_count :]

    avail_body = max(0, max_y - header_count - footer_count)
    start = 0
    if rows and len(body_lines) > avail_body and avail_body > 0:
        if selected >= avail_body:
            start = min(len(body_lines) - avail_body, selected - avail_body + 1)
    visible_body = body_lines[start : start + avail_body]
    vis_selected = (selected - start) if rows else -1

    display: list[tuple[str, int]] = []
    for idx, line in enumerate(lines[: min(header_count, max_y)]):
        attr = curses.A_BOLD if idx == 0 else curses.A_DIM
        display.append((line, attr))
    for idx, line in enumerate(visible_body):
        attr = curses.A_REVERSE if idx == vis_selected else curses.A_NORMAL
        display.append((line, attr))
    for idx, line in enumerate(footer_lines):
        is_hint = idx == len(footer_lines) - 1
        attr = curses.A_DIM if is_hint else curses.A_BOLD
        display.append((line, attr))

    for y, (line, attr) in enumerate(display[:max_y]):
        try:
            if attr != curses.A_NORMAL:
                stdscr.addstr(y, 0, line, attr)
            else:
                stdscr.addstr(y, 0, line)
        except curses.error:
            pass
    stdscr.refresh()


def _curses_loop(
    stdscr: Any,
    session: str,
    cfg: dict[str, Any],
    *,
    interval: float,
    keep_open: bool,
    actions: dict[str, Callable[..., Any]],
) -> int:
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)
    stdscr.timeout(max(50, int(interval * 1000)))

    selected = 0
    pending: dict[str, Any] | None = None
    status_msg = ""
    tick = 0
    konami = None
    try:
        from panemog.konami import KonamiDetector

        konami = KonamiDetector()
    except Exception:
        konami = None

    while True:
        tick += 1
        redact_flag = stream_redacted(session)
        rows = collect_dashboard_rows(session, cfg, redacted=redact_flag)
        if rows:
            selected = max(0, min(selected, len(rows) - 1))
        else:
            selected = 0

        max_y, max_x = stdscr.getmaxyx()
        draw_width = max(1, max_x - 1)
        sound_flag = None
        pet_lines: list[str] | None = None
        active_toast: dict[str, Any] | None = None
        try:
            from panemog.atari_sfx import is_sound_enabled

            sound_flag = is_sound_enabled(cfg)
        except Exception:
            pass
        try:
            from panemog.pet import render_ascii_pet
            from panemog.retro_fx import read_active_toast

            active_toast = read_active_toast(session)
            if max_y >= 10:
                pet_lines = render_ascii_pet(rows, tick=tick)
        except Exception:
            pass
        has_footer_status = bool(status_msg) or bool(active_toast)
        lines = render_dashboard_lines(
            session,
            rows,
            selected=selected,
            width=draw_width,
            status_msg=status_msg,
            sound_on=sound_flag,
            redacted=redact_flag,
            pet_lines=pet_lines,
            toast=active_toast,
        )
        _draw_curses_frame(
            stdscr,
            lines,
            rows=rows,
            selected=selected,
            max_y=max_y,
            has_status_msg=has_footer_status,
            extra_footer=len(pet_lines) if pet_lines else 0,
        )

        ch = stdscr.getch()
        if konami is not None and ch != -1 and ch != curses.KEY_RESIZE:
            try:
                if konami.feed(ch):
                    from panemog.konami import play_konami_curses
                    from panemog.scores import record_score_event

                    play_konami_curses(
                        stdscr,
                        cfg=cfg,
                        restore_timeout_ms=max(50, int(interval * 1000)),
                    )
                    record_score_event("overdrive_6up", cfg=cfg, session=session)
                    status_msg = "SYNTHWORLD OVERDRIVE UNLOCKED!"
                    continue
                if konami.progress == 9 and ch in (ord("b"), ord("B")):
                    continue
            except Exception:
                pass
        if ch == -1 or ch == curses.KEY_RESIZE:
            continue
        if pending is not None:
            target, pending = pending, None
            if ch != ord("y"):
                status_msg = "Worktree cancelled"
            elif not rows or redact_flag or any(
                rows[selected].get(k) != target.get(k)
                for k in ("pane_id", "agent", "cwd", "status", "updated", "shared_with")
            ):
                status_msg = "Pane changed. Select it again."
            else:
                status_msg = actions["isolate"](target)
            continue
        if ch == ord("w"):
            if not rows or not rows[selected].get("shared_with"):
                status_msg = "Select a pane marked !"
            elif rows[selected]["status"] not in {"idle", "fresh", "done"}:
                status_msg = "Wait for this agent to finish first."
            elif redact_flag or "isolate" not in actions:
                status_msg = "Worktree unavailable in this view"
            else:
                pending = rows[selected]
                status_msg = f"#{selected + 1} Fresh worktree at HEAD? [y/N] Keep original pane."
            continue
        if ch in (ord("q"), ord("Q"), 27):
            return 0
        if ch in (ord("j"), curses.KEY_DOWN):
            if rows:
                selected = min(len(rows) - 1, selected + 1)
            status_msg = ""
            continue
        if ch in (ord("k"), curses.KEY_UP):
            if rows:
                selected = max(0, selected - 1)
            status_msg = ""
            continue
        if ch in (10, 13, curses.KEY_ENTER):
            if rows and 0 <= selected < len(rows):
                target = rows[selected]
                _focus_row(session, target, actions)
                if not keep_open:
                    return 0
                status_msg = f"Focused pane {selected + 1} ({target['pane_id']})"
            continue
        if ord("1") <= ch <= ord("9"):
            idx = ch - ord("1")
            if 0 <= idx < len(rows):
                selected = idx
                target = rows[idx]
                _focus_row(session, target, actions)
                if not keep_open:
                    return 0
                status_msg = f"Focused pane {idx + 1} ({target['pane_id']})"
            else:
                status_msg = f"No pane #{idx + 1}"
            continue
        if ch == ord("b"):
            status_msg = _run_named_action(
                actions,
                "balance",
                session,
                cfg,
                default_ok="Balanced panes",
                missing_msg="Balance unavailable",
            )
            continue
        if ch == ord("r"):
            status_msg = _run_named_action(
                actions,
                "refresh",
                session,
                cfg,
                default_ok="Refreshed panes",
                missing_msg="Refresh unavailable",
            )
            continue
        if ch == ord("z"):
            if rows and 0 <= selected < len(rows):
                target = rows[selected]
                pane_ref = str(target.get("term_id") or target.get("pane_id") or "")
                _focus_row(session, target, actions)
                zoom_cb = actions.get("zoom")
                ok = (
                    bool(_invoke_action(zoom_cb, session, pane_ref))
                    if zoom_cb is not None
                    else toggle_fullscreen(session, pane_ref)
                )
                if not keep_open:
                    return 0
                status_msg = (
                    f"Zoomed pane {selected + 1} ({target['pane_id']})"
                    if ok
                    else f"Zoom failed for pane {selected + 1}"
                )
            continue
        if ch == ord("p"):
            if rows and 0 <= selected < len(rows):
                target = rows[selected]
                pane_ref = str(target.get("term_id") or target.get("pane_id") or "")
                peek_cb = actions.get("peek")
                if peek_cb is not None:
                    res = _invoke_action(peek_cb, session, pane_ref)
                    snippet = str(res or "").strip()
                else:
                    raw = dump_screen(session, pane_ref)
                    tail = tail_pane_output(raw, lines=2)
                    snippet = " | ".join(line.strip() for line in tail if line.strip())
                if snippet and stream_redacted(session):
                    snippet = STREAM_HIDDEN
                status_msg = (
                    f"Peek #{selected + 1}: {snippet}"
                    if snippet
                    else f"Peek #{selected + 1}: (empty screen)"
                )
            continue
        if ch == ord("c"):
            if rows and 0 <= selected < len(rows):
                target = rows[selected]
                pane_ref = str(target.get("term_id") or target.get("pane_id") or "")
                clear_cb = actions.get("clear")
                if clear_cb is not None:
                    ok = bool(_invoke_action(clear_cb, session, pane_ref))
                else:
                    ok = write_chars(session, "/clear", pane_id=pane_ref)
                    if ok:
                        ok = write_bytes(session, [13], pane_id=pane_ref)
                status_msg = (
                    f"Sent /clear to pane {selected + 1} ({target['pane_id']})"
                    if ok
                    else f"Failed to send /clear to pane {selected + 1}"
                )
            continue
        if ch == ord("x"):
            if rows and 0 <= selected < len(rows):
                target = rows[selected]
                row_status = str(target.get("status") or "-").strip().lower()
                if row_status in ("working", "waiting"):
                    status_msg = (
                        f"Pane #{selected + 1} is {row_status} — "
                        "use 'mog close --force' to close"
                    )
                else:
                    close_cb = actions.get("close")
                    if close_cb is not None:
                        ok = bool(_invoke_action(close_cb, session, target))
                    else:
                        closed = execute_close(session, [target], balance=True)
                        ok = bool(closed and closed[0].get("closed"))
                    status_msg = (
                        f"Closed pane {selected + 1} ({target['pane_id']})"
                        if ok
                        else f"Failed to close pane {selected + 1}"
                    )
            continue
        if ch == ord("i"):
            status_msg = _run_named_action(
                actions,
                "inbox",
                session,
                cfg,
                default_ok="Returned from inbox",
                missing_msg="Inbox unavailable",
            )
            continue
        if ch in (ord("s"), ord("S")):
            try:
                from panemog.atari_sfx import is_sound_enabled, play_cue, set_sound_enabled

                next_state = not is_sound_enabled(cfg)
                set_sound_enabled(next_state)
                if next_state:
                    play_cue("popup_open", cfg)
                status_msg = f"Atari sound {'on' if next_state else 'off'}"
            except Exception as exc:
                status_msg = f"Sound toggle error: {exc}"
            continue
        if ch in (ord("v"), ord("V")):
            try:
                from panemog.redact import is_redacted, refresh_redacted_panes, set_redacted

                next_red = not is_redacted(session)
                set_redacted(next_red, session=session)
                refresh_redacted_panes(session, cfg)
                status_msg = f"Privacy redact {'on' if next_red else 'off'}"
            except Exception as exc:
                status_msg = f"Redact toggle error: {exc}"
            continue


def _run_captured_cli_action(fn: Callable[[argparse.Namespace], int], ns: argparse.Namespace) -> str:
    out = io.StringIO()
    err = io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(ns)
    except Exception as exc:
        return f"Error: {exc}"
    text = out.getvalue().strip() or err.getvalue().strip()
    if text:
        return text.splitlines()[-1]
    return "Done" if rc == 0 else f"Failed (exit {rc})"


def default_actions(
    session: str,
    *,
    config_override: str | None = None,
) -> dict[str, Callable[..., str]]:
    """Build default `balance` and `refresh` dashboard callbacks for `session`."""

    def _balance() -> str:
        from panemog.cli import _cmd_balance

        ns = argparse.Namespace(
            session=session,
            config=config_override,
            rows=None,
            cols=None,
            dry_run=False,
        )
        return _run_captured_cli_action(_cmd_balance, ns)

    def _refresh() -> str:
        from panemog.cli import _cmd_refresh

        ns = argparse.Namespace(
            session=session,
            config=config_override,
            tint=False,
            no_tint=False,
        )
        return _run_captured_cli_action(_cmd_refresh, ns)

    def _inbox() -> str:
        from panemog.inbox import run_inbox

        try:
            curses.def_prog_mode()
            curses.endwin()
        except curses.error:
            pass
        try:
            rc = run_inbox(session, load_config(config_override))
            return "Returned from inbox" if rc == 0 else f"Inbox failed (exit {rc})"
        finally:
            try:
                curses.reset_prog_mode()
            except curses.error:
                pass

    def _isolate(row: dict[str, Any]) -> str:
        from panemog.cli import _resolve_panemog_bin
        from panemog.worktrees import isolate_pane

        return isolate_pane(session, row, config_override, _resolve_panemog_bin())

    return {"balance": _balance, "refresh": _refresh, "inbox": _inbox, "isolate": _isolate}


def run_dashboard(
    session: str,
    cfg: dict[str, Any],
    *,
    interval: float = 1.0,
    once: bool = False,
    keep_open: bool = False,
    actions: dict[str, Callable[..., Any]] | None = None,
) -> int:
    """Run the live curses dashboard, or print one snapshot when `once` or non-TTY."""
    is_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if once or not is_tty:
        redact_flag = stream_redacted(session)
        rows = collect_dashboard_rows(session, cfg, redacted=redact_flag)
        cols = shutil.get_terminal_size(fallback=(100, 24)).columns
        lines = render_dashboard_lines(
            session,
            rows,
            selected=0,
            width=max(40, cols),
            redacted=redact_flag,
        )
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        return 0

    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    resolved_actions = dict(actions or {})
    try:
        from panemog.atari_sfx import play_cue

        play_cue("popup_open", cfg)
    except Exception:
        pass
    try:
        return int(
            curses.wrapper(
                lambda stdscr: _curses_loop(
                    stdscr,
                    session,
                    cfg,
                    interval=interval,
                    keep_open=keep_open,
                    actions=resolved_actions,
                )
            )
        )
    finally:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("popup_close", cfg)
        except Exception:
            pass


def cmd_top(
    args: argparse.Namespace,
    *,
    balance_cb: Callable[..., Any] | None = None,
    refresh_cb: Callable[..., Any] | None = None,
) -> int:
    """CLI handler for `mog top`."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    interval = float(getattr(args, "interval", 1.0))
    once = bool(getattr(args, "once", False))
    keep_open = bool(getattr(args, "keep_open", False))

    actions: dict[str, Callable[..., Any]] = default_actions(
        session, config_override=config_override
    )
    if balance_cb is not None:
        actions["balance"] = balance_cb
    if refresh_cb is not None:
        actions["refresh"] = refresh_cb

    return run_dashboard(
        session,
        cfg,
        interval=interval,
        once=once,
        keep_open=keep_open,
        actions=actions,
    )
