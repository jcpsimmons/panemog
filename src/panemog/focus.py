"""Interactive fuzzy jump & zoom overlay (`mog focus` and `mog zoom`)."""

from __future__ import annotations

import argparse
import curses
import json
import locale
import math
import os
import re
import shutil
import sys
from typing import Any

from panemog.config import DEFAULT_CONFIG, format_pane_title, load_config
from panemog.dashboard import (
    _display_width,
    _infer_from_terminal_command,
    _truncate_display,
)
from panemog.navigator import (
    VALID_STATUSES,
    _normalize_states,
    _numeric_pane_id,
    _pane_priority,
)
from panemog.redact import mask_pane_record, stream_query, stream_redacted
from panemog.state import list_pane_states, normalize_pane_id
from panemog.zellij import focus_pane_id, list_panes, toggle_fullscreen

FOOTER_HINT = "[Enter] focus  [Tab/Ctrl+Z] focus+zoom  [Up/Down] move  [Esc] cancel"


def _extract_cwd_name(cwd: str) -> str:
    cleaned = cwd.strip()
    if not cleaned:
        return ""
    stripped = cleaned.rstrip("/\\")
    if not stripped:
        return "/"
    return os.path.basename(stripped) or stripped


def _safe_updated(raw_updated: Any) -> float:
    if raw_updated is None:
        return 0.0
    try:
        val = float(raw_updated)
    except (TypeError, ValueError):
        return 0.0
    return val if math.isfinite(val) else 0.0


def _is_word_match(text: str, needle: str) -> bool:
    if not text or not needle:
        return False
    return re.search(rf"(?:^|[\s\-_/.]){re.escape(needle)}", text) is not None


def _field_match_score(
    value: str,
    needle: str,
    *,
    exact: int,
    prefix: int,
    word: int,
    substr: int,
) -> int:
    if not value or not needle:
        return 0
    if value == needle:
        return exact
    if value.startswith(needle):
        return prefix
    if _is_word_match(value, needle):
        return word
    if needle in value:
        return substr
    return 0


def _subsequence_score(needle: str, haystack: str) -> int | None:
    if not needle or not haystack or len(needle) > len(haystack):
        return None
    n_len = len(needle)
    h_len = len(haystack)
    first_ch = needle[0]
    best: int | None = None

    for start in range(h_len - n_len + 1):
        if haystack[start] != first_ch:
            continue
        positions = [start]
        pos = start + 1
        matched = True
        for ch in needle[1:]:
            found = haystack.find(ch, pos)
            if found == -1:
                matched = False
                break
            positions.append(found)
            pos = found + 1
        if not matched:
            continue

        base = n_len * 10
        consecutive = sum(
            15
            for idx in range(1, n_len)
            if positions[idx] == positions[idx - 1] + 1
        )
        boundary = sum(
            12
            for p in positions
            if p == 0 or haystack[p - 1] in " -_/."
        )
        span_gap = (positions[-1] - positions[0] + 1) - n_len
        score = max(1, base + consecutive + boundary - span_gap)
        if best is None or score > best:
            best = score

    return best


def _score_pane(entry: dict[str, Any], query: str) -> int | None:
    q = query.strip().lower()
    if not q:
        return 0

    pane_id_l = entry["pane_id"].lower()
    term_id_l = entry["term_id"].lower()
    agent_l = entry["agent"].lower()
    title_l = entry["title"].lower()
    cwd_name_l = entry["cwd_name"].lower()

    id_score = 1000 if q in (pane_id_l, term_id_l) else 0
    title_score = _field_match_score(
        title_l, q, exact=900, prefix=800, word=720, substr=680
    )
    agent_score = _field_match_score(
        agent_l, q, exact=880, prefix=780, word=700, substr=660
    )
    cwd_score = _field_match_score(
        cwd_name_l, q, exact=860, prefix=760, word=650, substr=620
    )

    field_scores = (id_score, title_score, agent_score, cwd_score)
    best_direct = max(field_scores)
    if best_direct > 0:
        extra_matches = sum(1 for s in field_scores if s > 0) - 1
        return best_direct + (extra_matches * 3)

    haystack = " ".join(
        part for part in (pane_id_l, agent_l, title_l, cwd_name_l) if part
    )
    sub_score = _subsequence_score(q, haystack)

    tokens = q.split()
    if len(tokens) > 1 and all(len(t) >= 2 or t.isdigit() for t in tokens):
        all_tokens_match = all(
            tok in (pane_id_l, term_id_l)
            or tok in title_l
            or tok in agent_l
            or tok in cwd_name_l
            for tok in tokens
        )
        if all_tokens_match:
            sub_bonus = min(40, (sub_score or 0) // 10)
            return 560 + sub_bonus

    if sub_score is not None:
        return 100 + min(450, sub_score)

    return None


def fuzzy_match_panes(
    panes: list[dict[str, Any]],
    states: dict[str, dict[str, Any]] | list[dict[str, Any]],
    query: str = "",
    *,
    cfg: dict[str, Any] | None = None,
    redacted: bool = False,
) -> list[dict[str, Any]]:
    """Filter, collect, and score live panes against a fuzzy search query.

    With ``redacted`` (stream privacy) the query still matches real titles and
    folders, plus the ``slot N`` label, but every returned entry is masked.
    """
    effective_cfg = cfg if cfg is not None else DEFAULT_CONFIG
    by_id = _normalize_states(states)
    clean_query = query.strip()

    records: list[tuple[int, int, dict[str, Any]]] = []
    seen_ids: set[str] = set()

    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        pane_id = normalize_pane_id(raw_id)
        if not pane_id or pane_id in seen_ids:
            continue
        seen_ids.add(pane_id)

        st = by_id.get(pane_id, {})
        cmd_agent, cmd_cwd = _infer_from_terminal_command(
            pane.get("terminal_command")
        )
        agent = str(st.get("agent") or cmd_agent or "").strip()
        status = str(st.get("status") or "").strip()
        title = str(st.get("title") or pane.get("title") or "")
        cwd = str(st.get("cwd") or pane.get("cwd") or cmd_cwd or "")
        cwd_name = _extract_cwd_name(cwd)

        flash_token = str(st.get("flash_token") or "").strip()
        raw_flash_mode = str(st.get("flash_mode") or "").strip()
        flash_mode = raw_flash_mode if flash_token else ""
        priority = _pane_priority(status, flash_mode, flash_token)

        if agent and status in VALID_STATUSES:
            formatted_title = format_pane_title(effective_cfg, agent, status, title)
        else:
            formatted_title = title

        entry: dict[str, Any] = {
            "pane_id": pane_id,
            "term_id": f"terminal_{pane_id}",
            "agent": agent,
            "status": status,
            "title": title,
            "cwd": cwd,
            "cwd_name": cwd_name,
            "is_focused": bool(pane.get("is_focused", False)),
            "updated": _safe_updated(st.get("updated")),
            "formatted_title": formatted_title,
        }

        if redacted:
            masked = mask_pane_record(entry, slot=st.get("slot"), cfg=effective_cfg)
        if clean_query:
            score = _score_pane(entry, clean_query)
            if redacted:
                masked_score = _score_pane(masked, clean_query)
                if masked_score is not None and (score is None or masked_score > score):
                    score = masked_score
            if score is None:
                continue
        else:
            score = 0
        if redacted:
            entry = masked

        records.append((score, priority, entry))

    if clean_query:
        records.sort(
            key=lambda r: (-r[0], r[1], _numeric_pane_id(r[2]["pane_id"]))
        )
    else:
        records.sort(
            key=lambda r: (r[1], _numeric_pane_id(r[2]["pane_id"]))
        )

    return [r[2] for r in records]


def _filter_self_popup(
    panes: list[dict[str, Any]],
    states: list[dict[str, Any]] | dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    self_pid = normalize_pane_id(os.environ.get("ZELLIJ_PANE_ID", ""))
    if not self_pid:
        return panes
    by_id = _normalize_states(states)
    filtered: list[dict[str, Any]] = []
    for p in panes:
        pid = normalize_pane_id(p.get("id", "")) if p.get("id") is not None else ""
        cmd = str(p.get("terminal_command") or "")
        is_self_popup = (
            bool(pid)
            and pid == self_pid
            and bool(p.get("is_floating"))
            and pid not in by_id
            and any(tok in cmd for tok in ("focus", "zoom"))
        )
        if not is_self_popup:
            filtered.append(p)
    return filtered


def _load_session_data(
    session: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_panes = list_panes(session)
    states = list_pane_states(session)
    return _filter_self_popup(raw_panes, states), states


def _collect_matches(
    session: str,
    cfg: dict[str, Any],
    query: str = "",
    *,
    redacted: bool = False,
) -> list[dict[str, Any]]:
    panes, states = _load_session_data(session)
    return fuzzy_match_panes(panes, states, query, cfg=cfg, redacted=redacted)


def _format_match_row(
    item: dict[str, Any],
    *,
    index: int,
    selected: bool,
    width: int,
) -> str:
    cursor = ">" if selected else " "
    status = str(item.get("status") or "-")
    pane_id = str(item.get("pane_id") or "-")
    agent = str(item.get("agent") or "")
    title = str(item.get("title") or "-")
    cwd_name = str(item.get("cwd_name") or "")

    parts = [f"{cursor} {index + 1}. [{status}] {pane_id}"]
    if agent:
        parts.append(agent)
    parts.append(title)
    if cwd_name:
        parts.append(f"({cwd_name})")
    return _truncate_display("  ".join(parts), width)


def _format_plain_match_lines(
    matches: list[dict[str, Any]], *, width: int = 200
) -> list[str]:
    return [
        _format_match_row(item, index=idx, selected=False, width=width).lstrip()
        for idx, item in enumerate(matches)
    ]


def render_focus_lines(
    matches: list[dict[str, Any]],
    *,
    query: str = "",
    selected: int = 0,
    zoom_default: bool = False,
    width: int = 80,
    redacted: bool = False,
) -> list[str]:
    """Render deterministic lines for the fuzzy focus picker."""
    width = max(1, int(width))
    prefix = "Focus+Zoom> " if zoom_default else "Focus> "
    if redacted:
        query = stream_query(query)
    top_line = f"{prefix}{query}"
    if _display_width(top_line) > width:
        avail_q = max(0, width - _display_width(prefix))
        q_tail = query[-avail_q:] if avail_q > 0 else ""
        top_line = _truncate_display(f"{prefix}{q_tail}", width)

    lines: list[str] = [top_line]
    if not matches:
        empty_msg = "  No matching panes." if query.strip() else "  No panes found."
        lines.append(_truncate_display(empty_msg, width))
    else:
        sel_idx = max(0, min(selected, len(matches) - 1))
        for idx, item in enumerate(matches):
            lines.append(
                _format_match_row(
                    item,
                    index=idx,
                    selected=(idx == sel_idx),
                    width=width,
                )
            )
    lines.append(_truncate_display(FOOTER_HINT, width))
    return lines


def _draw_picker_frame(
    stdscr: Any,
    matches: list[dict[str, Any]],
    *,
    query: str,
    selected: int,
    zoom_default: bool,
    max_y: int,
    max_x: int,
    redacted: bool = False,
) -> None:
    stdscr.erase()
    if max_y <= 0:
        stdscr.refresh()
        return

    draw_width = max(1, max_x - 1)
    all_lines = render_focus_lines(
        matches,
        query=query,
        selected=selected,
        zoom_default=zoom_default,
        width=draw_width,
        redacted=redacted,
    )
    top_line = all_lines[0]
    footer_line = all_lines[-1]
    body_lines = all_lines[1:-1]

    try:
        stdscr.addstr(0, 0, top_line, curses.A_BOLD)
    except curses.error:
        pass

    if max_y >= 2:
        avail_body = max(0, max_y - 2)
        start = 0
        if matches and len(body_lines) > avail_body and avail_body > 0:
            if selected >= avail_body:
                start = min(len(body_lines) - avail_body, selected - avail_body + 1)
        visible_body = body_lines[start : start + avail_body]
        for idx, line in enumerate(visible_body):
            row_idx = start + idx
            is_sel = bool(matches) and row_idx == selected
            attr = curses.A_REVERSE if is_sel else curses.A_NORMAL
            try:
                if attr != curses.A_NORMAL:
                    stdscr.addstr(1 + idx, 0, line, attr)
                else:
                    stdscr.addstr(1 + idx, 0, line)
            except curses.error:
                pass

        try:
            stdscr.addstr(max_y - 1, 0, footer_line, curses.A_DIM)
        except curses.error:
            pass

    if hasattr(stdscr, "move"):
        try:
            cursor_x = min(draw_width, _display_width(top_line))
            stdscr.move(0, cursor_x)
        except curses.error:
            pass
    stdscr.refresh()


def _activate_match(
    session: str,
    match: dict[str, Any],
    *,
    zoom: bool,
) -> bool:
    term_id = str(match.get("term_id") or "")
    if not term_id:
        return False
    if focus_pane_id(session, term_id) is False:
        return False
    if zoom and toggle_fullscreen(session, term_id) is False:
        return False
    return True


def _peek_escape_sequence(stdscr: Any) -> int:
    if not hasattr(stdscr, "nodelay"):
        return -1
    try:
        stdscr.nodelay(True)
        return stdscr.getch()
    except StopIteration:
        return -1
    finally:
        try:
            stdscr.nodelay(False)
        except Exception:
            pass


def _curses_picker_loop(
    stdscr: Any,
    session: str,
    cfg: dict[str, Any],
    *,
    initial_query: str = "",
    zoom_default: bool = False,
) -> int:
    try:
        if hasattr(curses, "set_escdelay"):
            curses.set_escdelay(25)
    except (AttributeError, curses.error):
        pass
    try:
        curses.raw()
    except curses.error:
        pass
    try:
        curses.curs_set(1)
    except curses.error:
        pass

    stdscr.keypad(True)
    if hasattr(stdscr, "timeout"):
        stdscr.timeout(500)

    redacted = stream_redacted(session)

    def _match(q: str) -> list[dict[str, Any]]:
        return fuzzy_match_panes(panes, states, q, cfg=cfg, redacted=redacted)

    try:
        panes, states = _load_session_data(session)
        query = initial_query
        matches = _match(query)
        selected = 0

        while True:
            if matches:
                selected = max(0, min(selected, len(matches) - 1))
            else:
                selected = 0

            max_y, max_x = stdscr.getmaxyx()
            _draw_picker_frame(
                stdscr,
                matches,
                query=query,
                selected=selected,
                zoom_default=zoom_default,
                max_y=max_y,
                max_x=max_x,
                redacted=redacted,
            )

            ch = stdscr.getch()
            if ch == -1 or ch == curses.KEY_RESIZE:
                if ch == -1:
                    panes, states = _load_session_data(session)
                    redacted = stream_redacted(session)
                    matches = _match(query)
                continue

            if ch == 3:  # Ctrl+C
                return 0

            if ch == 27:  # Esc or Alt+Enter
                nxt = _peek_escape_sequence(stdscr)
                if nxt in (10, 13, curses.KEY_ENTER):
                    if matches and 0 <= selected < len(matches):
                        return 0 if _activate_match(session, matches[selected], zoom=True) else 1
                    continue
                return 0

            if ch in (9, 26):  # Tab or Ctrl+Z (\x1a)
                if matches and 0 <= selected < len(matches):
                    return 0 if _activate_match(session, matches[selected], zoom=True) else 1
                continue

            if ch in (10, 13, curses.KEY_ENTER):
                if matches and 0 <= selected < len(matches):
                    return (
                        0
                        if _activate_match(
                            session, matches[selected], zoom=zoom_default
                        )
                        else 1
                    )
                continue

            if ch in (curses.KEY_UP, 16):  # Up or Ctrl+P
                if matches:
                    selected = max(0, selected - 1)
                continue

            if ch in (curses.KEY_DOWN, 14):  # Down or Ctrl+N
                if matches:
                    selected = min(len(matches) - 1, selected + 1)
                continue

            if ch in (curses.KEY_BACKSPACE, 127, 8):
                if query:
                    query = query[:-1]
                    matches = _match(query)
                    selected = 0
                continue

            if ch == 21:  # Ctrl+U
                if query:
                    query = ""
                    matches = _match(query)
                    selected = 0
                continue

            if 32 <= ch <= 126:
                query += chr(ch)
                matches = _match(query)
                selected = 0
                continue
    finally:
        try:
            curses.noraw()
        except curses.error:
            pass


def _print_ranked_matches(
    session: str,
    matches: list[dict[str, Any]],
    *,
    query: str = "",
    redacted: bool = False,
) -> int:
    if not matches:
        if query:
            print(f"{_no_match_message(query, redacted)} in session {session!r}.")
            return 1
        print(f"No panes found in session {session!r}.")
        return 0
    cols = shutil.get_terminal_size(fallback=(100, 24)).columns
    print(f"Session: {session}")
    for line in _format_plain_match_lines(matches, width=max(40, cols)):
        print(line)
    return 0


def _no_match_message(query: str, redacted: bool) -> str:
    if redacted:
        return "No panes match that query"
    return f"No panes matching {query!r}"


def run_focus_picker(
    session: str,
    cfg: dict[str, Any],
    *,
    initial_query: str = "",
    zoom_default: bool = False,
) -> int:
    """Run the interactive curses fuzzy picker (or print ranked matches if non-TTY)."""
    is_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if not is_tty:
        redacted = stream_redacted(session)
        try:
            matches = _collect_matches(session, cfg, initial_query, redacted=redacted)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return _print_ranked_matches(
            session, matches, query=initial_query.strip(), redacted=redacted
        )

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
                lambda stdscr: _curses_picker_loop(
                    stdscr,
                    session,
                    cfg,
                    initial_query=initial_query,
                    zoom_default=zoom_default,
                )
            )
        )
    except KeyboardInterrupt:
        return 0
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("popup_close", cfg)
        except Exception:
            pass


def _resolve_query(args: argparse.Namespace) -> str:
    raw_query = getattr(args, "query", None)
    if isinstance(raw_query, str):
        return raw_query.strip()
    if raw_query:
        return " ".join(str(part) for part in raw_query if str(part).strip()).strip()
    return ""


def _run_focus(args: argparse.Namespace, *, zoom: bool) -> int:
    cfg = load_config(getattr(args, "config", None))
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    query = _resolve_query(args)
    list_only = bool(getattr(args, "list", False))
    as_json = bool(getattr(args, "json", False))

    if not list_only and not as_json and not query and sys.stdin.isatty() and sys.stdout.isatty():
        return run_focus_picker(session, cfg, zoom_default=zoom)

    redacted = stream_redacted(session)
    try:
        matches = _collect_matches(session, cfg, query, redacted=redacted)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if as_json:
        payload: dict[str, Any] = {
            "session": session,
            "query": stream_query(query) if redacted else query,
            "matches": matches,
        }
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 1 if (query and not matches) else 0

    if list_only or not query:
        return _print_ranked_matches(session, matches, query=query, redacted=redacted)

    if not matches:
        print(
            f"{_no_match_message(query, redacted)} in session {session!r}.",
            file=sys.stderr,
        )
        return 1

    target = matches[0]
    term_id = str(target["term_id"])
    if focus_pane_id(session, term_id) is False:
        print(
            f"Failed to focus pane {target['pane_id']} in session {session!r}.",
            file=sys.stderr,
        )
        return 1
    if zoom and toggle_fullscreen(session, term_id) is False:
        print(
            f"Failed to zoom pane {target['pane_id']} in session {session!r}.",
            file=sys.stderr,
        )
        return 1
    label = target["formatted_title"] or target["title"] or target["pane_id"]
    verb = "Focused & zoomed" if zoom else "Focused"
    print(f"{verb} pane {target['pane_id']} ({label})")
    return 0


def cmd_focus(args: argparse.Namespace) -> int:
    """CLI handler for `mog focus`."""
    return _run_focus(args, zoom=bool(getattr(args, "zoom", False)))


def cmd_zoom(args: argparse.Namespace) -> int:
    """CLI handler for `mog zoom`."""
    return _run_focus(args, zoom=True)
