"""Floating interactive attention inbox (`mog inbox`)."""

from __future__ import annotations

import argparse
import curses
import inspect
import json
import locale
import math
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

from panemog.config import format_pane_title, load_config
from panemog.dashboard import (
    _cwd_basename,
    _display_width,
    _format_age,
    _infer_from_terminal_command,
    _truncate_display,
)
from panemog.redact import STREAM_HIDDEN, mask_pane_record, stream_redacted
from panemog.state import list_pane_states, log, normalize_pane_id
from panemog.timing import is_stalled
from panemog.zellij import (
    _base_cmd,
    _run_quiet,
    focus_pane_id,
    list_panes,
    write_bytes,
    write_chars,
)

_VALID_STATUSES = frozenset({"waiting", "working", "idle", "fresh"})
_EMPTY_MESSAGE = "All clear — no panes waiting or ready."
_FOOTER_HINTS = (
    "[Enter/1-9] focus  [z] focus+zoom  [y] send y  [n] send n  "
    "[c] /clear  [r] refresh  [q] quit"
)

_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_DCS_RE = re.compile(r"\x1b[PX^_][^\x07\x1b]*(?:\x07|\x1b\\)")
_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
_ESC_RE = re.compile(r"\x1b[\x20-\x2f]*[\x30-\x7e]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ASCII_BORDER_CHARS = frozenset("-=_+|~*")


def _dump_pane_screen(session: str | None, pane_id: str) -> str:
    """Capture viewport text for ``pane_id`` via ``zellij action dump-screen``."""
    if not pane_id:
        return ""
    try:
        cmd = _base_cmd(session) + ["action", "dump-screen", "-p", str(pane_id)]
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            log(f"zellij dump-screen failed rc={res.returncode}: {err}")
            return ""
        return res.stdout or ""
    except Exception as exc:
        log(f"zellij dump-screen error: {exc!r}")
        return ""


def _toggle_fullscreen(session: str | None, pane_id: str) -> bool:
    """Toggle fullscreen zoom on ``pane_id`` via ``zellij action toggle-fullscreen``."""
    if not pane_id:
        return False
    try:
        cmd = _base_cmd(session) + ["action", "toggle-fullscreen", "-p", str(pane_id)]
        return _run_quiet(cmd)
    except Exception as exc:
        log(f"zellij toggle-fullscreen error: {exc!r}")
        return False


def _strip_ansi(text: str) -> str:
    cleaned = _OSC_RE.sub("", text)
    cleaned = _DCS_RE.sub("", cleaned)
    cleaned = _CSI_RE.sub("", cleaned)
    cleaned = _ESC_RE.sub("", cleaned)
    cleaned = _CTRL_RE.sub("", cleaned)
    return cleaned


def _is_border_char(ch: str) -> bool:
    code = ord(ch)
    if 0x2500 <= code <= 0x259F:
        return True
    return ch in _ASCII_BORDER_CHARS


def _is_box_border_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    return all(ch.isspace() or _is_border_char(ch) for ch in stripped)


def extract_preview_lines(
    raw_screen: str,
    *,
    max_lines: int = 3,
    max_cols: int = 88,
) -> list[str]:
    """Strip ANSI escapes, ignore blank/box-border lines, and return compact tail lines."""
    if not raw_screen or max_lines <= 0 or max_cols <= 0:
        return []

    cleaned = _strip_ansi(raw_screen).replace("\r\n", "\n")
    kept: list[str] = []
    for raw_line in cleaned.splitlines():
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p.strip()]
            raw_line = parts[-1] if parts else ""
        if _is_box_border_line(raw_line):
            continue
        compact = " ".join(raw_line.split())
        if not compact:
            continue
        kept.append(_truncate_display(compact, max_cols))

    return kept[-max_lines:]


def _numeric_pane_id(pane_id: str) -> tuple[int, str]:
    try:
        return (int(pane_id), pane_id)
    except (TypeError, ValueError):
        return (sys.maxsize, pane_id)


def _inbox_priority(
    status: str,
    flash_mode: str,
    flash_token: str,
    *,
    include_idle: bool,
) -> int | None:
    if status == "waiting":
        return 0
    if flash_mode == "done" and flash_token:
        return 1
    if include_idle and status == "idle":
        return 2
    return None


def _call_dump_fn(
    dump_fn: Callable[..., str],
    session: str,
    term_id: str,
) -> str:
    try:
        sig = inspect.signature(dump_fn)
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
        if not has_varargs and len(positional) == 1:
            return str(dump_fn(term_id) or "")
    except (ValueError, TypeError):
        pass
    return str(dump_fn(session, term_id) or "")


def _parse_updated(raw_updated: Any) -> float | None:
    if raw_updated is None or isinstance(raw_updated, bool):
        return None
    try:
        val = float(raw_updated)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    return val


def collect_inbox_items(
    session: str,
    cfg: dict[str, Any],
    *,
    preview_lines: int = 3,
    include_idle: bool = True,
    dump_fn: Callable[..., str] | None = None,
    now: float | None = None,
    redacted: bool | None = None,
) -> list[dict[str, Any]]:
    """Collect tracked panes needing attention, ranked with screen previews.

    Under stream privacy (``redacted``, re-read from state when None) titles become
    slot labels, folders are dropped and previews become one hidden line.
    """
    if redacted is None:
        redacted = stream_redacted(session)
    now_ts = time.time() if now is None else float(now)
    panes = list_panes(session)
    if not panes:
        return []

    raw_states = list_pane_states(session)
    states_by_id: dict[str, dict[str, Any]] = {}
    for st in raw_states:
        if not isinstance(st, dict):
            continue
        pid = normalize_pane_id(str(st.get("pane_id") or ""))
        if pid:
            states_by_id[pid] = st

    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    reader = dump_fn or _dump_pane_screen

    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        pane_id = normalize_pane_id(raw_id)
        if not pane_id or pane_id in seen_ids:
            continue

        st = states_by_id.get(pane_id)
        if not st:
            continue

        status = str(st.get("status") or "").strip()
        flash_token = str(st.get("flash_token") or "").strip()
        raw_flash_mode = str(st.get("flash_mode") or "").strip()
        flash_mode = raw_flash_mode if flash_token else ""
        priority = _inbox_priority(
            status, flash_mode, flash_token, include_idle=include_idle
        )
        if priority is None:
            continue

        seen_ids.add(pane_id)
        term_id = f"terminal_{pane_id}"

        cmd_agent, cmd_cwd = _infer_from_terminal_command(pane.get("terminal_command"))
        agent = str(st.get("agent") or cmd_agent or "")
        title = str(st.get("title") or pane.get("title") or "")
        cwd = str(st.get("cwd") or cmd_cwd or "")
        cwd_name = _cwd_basename(cwd) if cwd.strip() else ""
        is_focused = bool(pane.get("is_focused", False))

        updated_val = _parse_updated(st.get("updated"))
        age_str = (
            _format_age(max(0.0, now_ts - updated_val))
            if updated_val is not None
            else "-"
        )
        sort_updated = updated_val if updated_val is not None else 0.0

        if agent and status in _VALID_STATUSES:
            formatted_title = format_pane_title(
                cfg, agent, status, title, stalled=is_stalled(cfg, st, now=now_ts)
            )
        else:
            formatted_title = title

        inbox_state = (
            "waiting" if priority == 0 else ("ready" if priority == 1 else "idle")
        )

        candidates.append(
            {
                "pane_id": pane_id,
                "term_id": term_id,
                "agent": agent,
                "status": status,
                "inbox_state": inbox_state,
                "priority": priority,
                "title": title,
                "formatted_title": formatted_title,
                "flash_mode": flash_mode,
                "cwd": cwd,
                "cwd_name": cwd_name,
                "is_focused": is_focused,
                "updated": sort_updated,
                "age_str": age_str,
                "preview": [],
            }
        )

    candidates.sort(
        key=lambda c: (c["priority"], c["updated"], _numeric_pane_id(c["pane_id"]))
    )

    if redacted:
        return [
            mask_pane_record(
                {**item, "preview": [STREAM_HIDDEN]},
                slot=states_by_id.get(item["pane_id"], {}).get("slot"),
                cfg=cfg,
            )
            for item in candidates
        ]

    for item in candidates:
        try:
            raw_screen = _call_dump_fn(reader, session, item["term_id"])
        except Exception as exc:
            log(f"inbox dump failed for {item['term_id']}: {exc!r}")
            raw_screen = ""
        item["preview"] = extract_preview_lines(raw_screen, max_lines=preview_lines)

    return candidates


def _item_bucket(item: dict[str, Any]) -> str:
    explicit = str(item.get("inbox_state") or "").strip().lower()
    if explicit in ("waiting", "ready", "idle"):
        return explicit
    prio = item.get("priority")
    if prio == 0 or str(item.get("status") or "").strip() == "waiting":
        return "waiting"
    flash_mode = str(item.get("flash_mode") or "").strip()
    flash_token = item.get("flash_token")
    if prio == 1 or (
        flash_mode == "done" and (bool(flash_token) or "flash_token" not in item)
    ):
        return "ready"
    return "idle"


def _bucket_badge(bucket: str) -> str:
    if bucket == "waiting":
        return "🔴 WAIT"
    if bucket == "ready":
        return "🟡 READY"
    return "✓ IDLE"


def _count_buckets(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"waiting": 0, "ready": 0, "idle": 0}
    for item in items:
        counts[_item_bucket(item)] += 1
    return counts


def _pad_right_display(text: str, target_width: int) -> str:
    truncated = _truncate_display(text, target_width)
    pad = max(0, target_width - _display_width(truncated))
    return truncated + (" " * pad)


def _format_card_header(
    item: dict[str, Any],
    idx: int,
    *,
    selected: bool,
    width: int,
) -> str:
    marker = ">" if selected else " "
    badge = _pad_right_display(_bucket_badge(_item_bucket(item)), 8)
    left = f"{marker} {idx + 1}. {badge}  "

    title = str(item.get("formatted_title") or item.get("title") or "-")

    meta_parts: list[str] = []
    age_str = str(item.get("age_str") or "").strip()
    if age_str and age_str != "-":
        meta_parts.append(age_str)
    cwd_name = str(item.get("cwd_name") or "").strip()
    if not cwd_name and item.get("cwd"):
        cwd_name = _cwd_basename(str(item.get("cwd") or ""))
    if cwd_name and cwd_name != "-":
        meta_parts.append(cwd_name)
    if item.get("is_focused"):
        meta_parts.append("focused")

    meta_suffix = f" · {' · '.join(meta_parts)}" if meta_parts else ""
    if meta_suffix:
        left_w = _display_width(left)
        meta_w = _display_width(meta_suffix)
        avail_title = width - left_w - meta_w
        if avail_title >= 8:
            title = _truncate_display(title, avail_title)
            return _truncate_display(f"{left}{title}{meta_suffix}", width)
    return _truncate_display(f"{left}{title}{meta_suffix}", width)


def _build_inbox_layout(
    session: str,
    items: list[dict[str, Any]],
    *,
    selected: int = 0,
    width: int = 96,
    status_msg: str = "",
) -> tuple[list[str], list[str], list[tuple[int, int]], set[int], list[str]]:
    width = max(1, int(width))
    counts = _count_buckets(items)
    header = (
        f"panemog inbox · {session} · "
        f"{counts['waiting']} waiting, {counts['ready']} ready, {counts['idle']} idle"
    )
    header_lines = [_truncate_display(header, width)]

    body_lines: list[str] = []
    card_spans: list[tuple[int, int]] = []
    card_header_indices: set[int] = set()

    if not items:
        body_lines.append("")
        body_lines.append(_truncate_display(f"  {_EMPTY_MESSAGE}", width))
        body_lines.append("")
    else:
        sel_idx = min(selected, len(items) - 1)
        for idx, item in enumerate(items):
            body_lines.append("")
            card_start = len(body_lines)
            card_header_indices.add(card_start)
            body_lines.append(
                _format_card_header(item, idx, selected=(idx == sel_idx), width=width)
            )
            raw_preview = item.get("preview")
            if isinstance(raw_preview, list):
                for pline in raw_preview:
                    text = str(pline).strip()
                    if text:
                        body_lines.append(_truncate_display(f"     │ {text}", width))
            card_spans.append((card_start, len(body_lines)))
        body_lines.append("")

    footer_lines: list[str] = []
    if status_msg:
        footer_lines.append(_truncate_display(f"  {status_msg}", width))
    footer_lines.append(_truncate_display(_FOOTER_HINTS, width))

    return header_lines, body_lines, card_spans, card_header_indices, footer_lines


def render_inbox_lines(
    session: str,
    items: list[dict[str, Any]],
    *,
    selected: int = 0,
    width: int = 96,
    status_msg: str = "",
) -> list[str]:
    """Render a deterministic plain-text card snapshot of the attention inbox."""
    header_lines, body_lines, _, _, footer_lines = _build_inbox_layout(
        session,
        items,
        selected=selected,
        width=width,
        status_msg=status_msg,
    )
    return header_lines + body_lines + footer_lines


def _send_pane_input(
    session: str,
    item: dict[str, Any],
    text: str,
) -> tuple[bool, str]:
    term_id = str(item.get("term_id") or "")
    if not term_id and item.get("pane_id") is not None:
        term_id = f"terminal_{normalize_pane_id(item['pane_id'])}"
    if not term_id:
        return False, "Missing target pane ID"
    label = str(item.get("title") or item.get("pane_id") or term_id)
    try:
        ok = bool(write_chars(session, term_id, text)) and bool(
            write_bytes(session, term_id, 13)
        )
    except Exception as exc:
        return False, f"Error sending {text!r} to {label}: {exc}"
    if ok:
        return True, f"Sent {text!r} to {label}"
    return False, f"Failed to send {text!r} to {label}"


def _draw_curses_frame(
    stdscr: Any,
    session: str,
    items: list[dict[str, Any]],
    *,
    selected: int,
    scroll_top: int,
    status_msg: str,
) -> int:
    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()
    if max_y <= 0:
        stdscr.refresh()
        return 0

    draw_width = max(1, max_x - 1)
    header_lines, body_lines, card_spans, card_header_indices, footer_lines = (
        _build_inbox_layout(
            session,
            items,
            selected=selected,
            width=draw_width,
            status_msg=status_msg,
        )
    )

    avail_body = max(0, max_y - len(header_lines) - len(footer_lines))
    next_scroll = max(0, scroll_top)
    if items and card_spans and avail_body > 0:
        sel_idx = max(0, min(selected, len(card_spans) - 1))
        sel_start, sel_end = card_spans[sel_idx]
        if sel_end > next_scroll + avail_body:
            next_scroll = sel_end - avail_body
        if sel_start < next_scroll:
            next_scroll = sel_start
        max_scroll = max(0, len(body_lines) - avail_body)
        next_scroll = max(0, min(next_scroll, max_scroll))
    else:
        next_scroll = 0

    selected_header_idx = (
        card_spans[max(0, min(selected, len(card_spans) - 1))][0]
        if items and card_spans and selected >= 0
        else -1
    )

    display: list[tuple[str, int]] = []
    for line in header_lines[:max_y]:
        display.append((line, curses.A_BOLD))

    visible_body = body_lines[next_scroll : next_scroll + avail_body]
    for offset, line in enumerate(visible_body):
        abs_idx = next_scroll + offset
        if abs_idx == selected_header_idx:
            attr = curses.A_REVERSE | curses.A_BOLD
        elif abs_idx in card_header_indices:
            attr = curses.A_BOLD
        else:
            attr = curses.A_NORMAL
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
    return next_scroll


_REPLY_KEYS: dict[int, str] = {
    ord("y"): "y",
    ord("Y"): "y",
    ord("n"): "n",
    ord("N"): "n",
    ord("c"): "/clear",
    ord("C"): "/clear",
}


def _curses_loop(
    stdscr: Any,
    session: str,
    cfg: dict[str, Any],
    *,
    include_idle: bool,
    interval: float,
    dump_fn: Callable[..., str] | None,
) -> int:
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)
    stdscr.timeout(max(50, int(interval * 1000)))

    selected = 0
    scroll_top = 0
    status_msg = ""
    items: list[dict[str, Any]] = []
    need_refresh = True

    while True:
        if need_refresh:
            # Never let a reordered row inherit another pane's reply keys.
            pane_id = items[selected]["pane_id"] if items and selected >= 0 else None
            items = collect_inbox_items(
                session,
                cfg,
                include_idle=include_idle,
                dump_fn=dump_fn,
            )
            if pane_id is not None:
                selected = next(
                    (i for i, item in enumerate(items) if item["pane_id"] == pane_id),
                    -1,
                )
                if selected == -1:
                    status_msg = "Pane left the inbox. Select another with j/k."
            need_refresh = False

        scroll_top = _draw_curses_frame(
            stdscr,
            session,
            items,
            selected=selected,
            scroll_top=scroll_top,
            status_msg=status_msg,
        )

        ch = stdscr.getch()
        if ch == -1:
            need_refresh = True
            continue
        if ch == curses.KEY_RESIZE:
            continue
        if ch in (ord("q"), ord("Q"), 27):
            return 0
        if ch in (ord("j"), curses.KEY_DOWN):
            if items:
                selected = min(len(items) - 1, selected + 1)
            status_msg = ""
            continue
        if ch in (ord("k"), curses.KEY_UP):
            if items:
                selected = max(0, selected - 1)
            status_msg = ""
            continue
        if ch in (10, 13, curses.KEY_ENTER):
            if items and 0 <= selected < len(items):
                target = items[selected]
                term_id = str(target.get("term_id") or f"terminal_{target['pane_id']}")
                focus_pane_id(session, term_id)
                return 0
            status_msg = "No pane selected. Use j/k."
            continue
        if ord("1") <= ch <= ord("9"):
            idx = ch - ord("1")
            if 0 <= idx < len(items):
                target = items[idx]
                term_id = str(target.get("term_id") or f"terminal_{target['pane_id']}")
                focus_pane_id(session, term_id)
                return 0
            status_msg = f"No item #{idx + 1}"
            continue
        if ch in (ord("z"), ord("Z")):
            if items and 0 <= selected < len(items):
                target = items[selected]
                term_id = str(target.get("term_id") or f"terminal_{target['pane_id']}")
                if focus_pane_id(session, term_id):
                    _toggle_fullscreen(session, term_id)
                return 0
            status_msg = "No pane selected. Use j/k."
            continue
        reply_text = _REPLY_KEYS.get(ch)
        if reply_text is not None:
            if items and 0 <= selected < len(items):
                _, status_msg = _send_pane_input(session, items[selected], reply_text)
                need_refresh = True
            else:
                status_msg = "No pane selected. Use j/k."
            continue
        if ch in (ord("r"), ord("R")):
            status_msg = "Refreshed inbox"
            need_refresh = True
            continue


def run_inbox(
    session: str,
    cfg: dict[str, Any],
    *,
    once: bool = False,
    include_idle: bool = True,
    interval: float = 1.5,
    dump_fn: Callable[..., str] | None = None,
) -> int:
    """Run the interactive curses attention inbox, or print one snapshot when ``once``/non-TTY."""
    is_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if once or not is_tty:
        items = collect_inbox_items(
            session,
            cfg,
            include_idle=include_idle,
            dump_fn=dump_fn,
        )
        cols = shutil.get_terminal_size(fallback=(96, 24)).columns
        lines = render_inbox_lines(
            session,
            items,
            selected=0,
            width=max(40, cols),
        )
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        return 0

    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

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
                    include_idle=include_idle,
                    interval=interval,
                    dump_fn=dump_fn,
                )
            )
        )
    finally:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("popup_close", cfg)
        except Exception:
            pass


def cmd_inbox(args: argparse.Namespace) -> int:
    """CLI handler for ``mog inbox``."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = (
        str(getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or cfg["grid"]["session"]
    )
    include_idle = not bool(getattr(args, "waiting_only", False))
    once = bool(getattr(args, "once", False))
    as_json = bool(getattr(args, "json", False))
    interval = float(getattr(args, "interval", 1.5))

    try:
        if as_json:
            redacted = stream_redacted(session)
            items = collect_inbox_items(
                session, cfg, include_idle=include_idle, redacted=redacted
            )
            payload: dict[str, Any] = {
                "session": session,
                "counts": _count_buckets(items),
                "items": items,
            }
            if redacted:
                payload["redacted"] = True
            print(json.dumps(payload, indent=2))
            return 0
        return run_inbox(
            session,
            cfg,
            once=once,
            include_idle=include_idle,
            interval=interval,
        )
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
