"""Scrollback peek (`mog peek`) and multi-pane digest (`mog digest`)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from typing import Any

from panemog.config import load_config
from panemog.state import list_pane_states, normalize_pane_id
from panemog.summarizer import summarize_with_providers
from panemog.timing import format_elapsed, status_age_seconds
from panemog.zellij import dump_screen, list_panes

_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|\x1b[PX^_][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x1b[()*+\-./#][0-9A-Za-z<=>?@-~]"
    r"|\x1b[0-?@-OWYZ\\a-z{|}~]"
)

_ASCII_DIVIDER_CHARS = frozenset("-=_~*")


def strip_ansi(text: str) -> str:
    """Strip ANSI CSI, OSC, DCS, and related terminal escape sequences."""
    if not text:
        return ""
    return _ANSI_RE.sub("", text)


def _is_trailing_clutter(line: str) -> bool:
    """Return True for blank lines or horizontal divider/box-border clutter."""
    plain = strip_ansi(line).strip()
    if not plain:
        return True
    if all(ch.isspace() or ("\u2500" <= ch <= "\u257f") or ch in "·•" for ch in plain):
        return True
    compact = "".join(ch for ch in plain if not ch.isspace())
    if len(compact) >= 3 and set(compact) <= _ASCII_DIVIDER_CHARS:
        return True
    return False


def _clean_screen_line(raw_line: str) -> str:
    """Trim trailing whitespace and collapse intra-line CR overwrites."""
    line = raw_line.rstrip()
    if "\r" in line:
        line = line.rsplit("\r", 1)[-1].rstrip()
    return line


def tail_pane_output(
    raw_screen: str,
    *,
    lines: int = 15,
    keep_ansi: bool = False,
) -> list[str]:
    """Extract the last ``lines`` meaningful lines from raw ``dump-screen`` text."""
    if lines <= 0 or not raw_screen:
        return []

    text = raw_screen if keep_ansi else strip_ansi(raw_screen)
    cleaned = [_clean_screen_line(ln) for ln in text.replace("\r\n", "\n").split("\n")]

    while cleaned and not strip_ansi(cleaned[0]).strip():
        cleaned.pop(0)
    while cleaned and _is_trailing_clutter(cleaned[-1]):
        cleaned.pop()

    if not cleaned:
        return []

    sliced = cleaned[-lines:]
    while sliced and not strip_ansi(sliced[0]).strip():
        sliced.pop(0)
    return sliced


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


def _live_panes(panes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return non-plugin, non-suppressed panes with a valid ID."""
    return [
        p
        for p in panes
        if not p.get("is_plugin")
        and not p.get("is_suppressed")
        and p.get("id") is not None
    ]


def _format_term_id(raw_id: Any) -> str:
    norm = normalize_pane_id(raw_id)
    return f"terminal_{norm}" if norm else ""


def _is_pane_id_target(target: str) -> bool:
    s = target.strip()
    if s.isdigit():
        return True
    if s.startswith("terminal_") and s[len("terminal_") :].isdigit():
        return True
    return False


def resolve_single_pane(
    panes: Sequence[dict[str, Any]],
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
    target: str | None,
) -> dict[str, Any] | None:
    """Resolve a single live non-plugin pane by focus default, ID, or title substring."""
    candidates = _live_panes(panes)
    if not candidates:
        return None

    target_clean = str(target).strip() if target is not None else ""
    if not target_clean:
        for pane in candidates:
            if pane.get("is_focused"):
                return pane
        return candidates[0]

    if _is_pane_id_target(target_clean):
        target_norm = normalize_pane_id(target_clean)
        for pane in candidates:
            if normalize_pane_id(pane.get("id")) == target_norm:
                return pane
    else:
        for pane in candidates:
            if str(pane.get("id")).strip() == target_clean:
                return pane

    state_map = _build_state_map(states)
    target_lower = target_clean.lower()

    for pane in candidates:
        norm_id = normalize_pane_id(pane.get("id"))
        st = state_map.get(norm_id, {})
        state_title = str(st.get("title") or "").strip().lower()
        live_title = str(pane.get("title") or "").strip().lower()
        if state_title == target_lower or live_title == target_lower:
            return pane

    for pane in candidates:
        norm_id = normalize_pane_id(pane.get("id"))
        st = state_map.get(norm_id, {})
        state_title = str(st.get("title") or "").lower()
        live_title = str(pane.get("title") or "").lower()
        if target_lower in state_title or target_lower in live_title:
            return pane

    return None


def _pane_display_title(pane: dict[str, Any], st: dict[str, Any]) -> str:
    return str(st.get("title") or pane.get("title") or "").strip()


def _stream_title(pane_id: str, st: Mapping[str, Any]) -> str:
    """Masked pane title for stream mode, matching the pane header's slot label."""
    from panemog.redact import stream_label

    return stream_label(slot=st.get("slot"), agent=str(st.get("agent") or ""), pane_id=pane_id)


def _stream_state(session: str, cfg: dict[str, Any]) -> tuple[bool, Any]:
    """Return ``(redacted, scrub)``; a failed read counts as not redacted."""
    try:
        from panemog.redact import stream_redacted, stream_scrubber

        if stream_redacted(session):
            return True, stream_scrubber(cfg)
    except Exception:
        pass
    return False, None


def _format_pane_header(pane_id: str, title: str) -> str:
    if title:
        return f"=== Pane {pane_id} · {title} ==="
    return f"=== Pane {pane_id} ==="


def pick_pane_interactively(
    panes: Sequence[dict[str, Any]],
    state_map: Mapping[str, dict[str, Any]],
    *,
    redacted: bool = False,
) -> dict[str, Any] | None:
    """Prompt the user to pick one pane from a numbered menu (`Enter` picks focused)."""
    candidates = _live_panes(panes)
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    default_idx = 0
    for idx, pane in enumerate(candidates):
        if pane.get("is_focused"):
            default_idx = idx
            break

    print(f"Select a pane to peek (Enter for #{default_idx + 1}, q to cancel):")
    for idx, pane in enumerate(candidates, start=1):
        pid = normalize_pane_id(pane.get("id"))
        st = state_map.get(pid, {})
        title = _pane_display_title(pane, st) or "(untitled)"
        agent = str(st.get("agent") or "").strip()
        if redacted:
            title = _stream_title(pid, st)
        status = str(st.get("status") or "").strip()
        meta_parts = [p for p in (agent, status) if p]
        meta = f" [{', '.join(meta_parts)}]" if meta_parts else ""
        focused_tag = " [focused]" if pane.get("is_focused") else ""
        print(f"  {idx}) Pane {pid} · {title}{meta}{focused_tag}")

    while True:
        try:
            sys.stdout.write(f"Pane [{default_idx + 1}]: ")
            sys.stdout.flush()
            raw = sys.stdin.readline()
            if raw == "":
                return None
            choice = raw.strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None

        if not choice:
            return candidates[default_idx]
        if choice.lower() in ("q", "quit"):
            return None
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(candidates):
                return candidates[num - 1]
        print(f"Enter a number between 1 and {len(candidates)}, Enter, or q.")


def _wait_for_dismiss() -> None:
    """Block until the user presses q or Enter (for floating popup usage)."""
    sys.stdout.write("\n[Press q or Enter to close] ")
    sys.stdout.flush()
    try:
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while True:
                ch = sys.stdin.read(1)
                if not ch or ch in ("\r", "\n", "q", "Q", "\x03", "\x04"):
                    break
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\n")
        sys.stdout.flush()
        return
    except Exception:
        pass

    try:
        sys.stdin.readline()
    except (EOFError, KeyboardInterrupt):
        pass


def _resolve_session(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    return (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or cfg["grid"]["session"]
    )


def cmd_peek(args: argparse.Namespace) -> int:
    """Execute the ``mog peek`` CLI subcommand."""
    lines = int(getattr(args, "lines", 15))
    if lines < 1:
        print("Error: --lines must be >= 1.", file=sys.stderr)
        return 2

    full = bool(getattr(args, "full", False))
    ansi = bool(getattr(args, "ansi", False))
    as_json = bool(getattr(args, "json", False))
    wait = bool(getattr(args, "wait", False))
    target = getattr(args, "target", None)

    cfg = load_config(getattr(args, "config", None))
    session = _resolve_session(args, cfg)

    try:
        panes = list_panes(session)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    live = _live_panes(panes)
    if not live:
        msg = f"No live panes found in session {session!r}."
        if as_json:
            print(json.dumps({"session": session, "pane": None, "error": msg}, indent=2))
        else:
            print(msg, file=sys.stderr)
        return 1

    states = list_pane_states(session)
    state_map = _build_state_map(states)

    redacted, scrub = _stream_state(session, cfg)

    target_omitted = target is None or not str(target).strip()
    is_tty = sys.stdin.isatty() and sys.stdout.isatty()
    if target_omitted and is_tty and not as_json and len(live) > 1:
        chosen = pick_pane_interactively(live, state_map, redacted=redacted)
        if chosen is None:
            return 0
    else:
        chosen = resolve_single_pane(live, state_map, target)
        if chosen is None:
            shown_target = "*" * len(str(target or "")) if redacted else target
            msg = (
                f"No pane matches that target in session {session!r}."
                if redacted
                else f"No matching pane for {target!r} in session {session!r}."
            )
            if as_json:
                print(
                    json.dumps(
                        {"session": session, "target": shown_target, "pane": None, "error": msg},
                        indent=2,
                    )
                )
            else:
                print(msg, file=sys.stderr)
            return 1

    pane_id = normalize_pane_id(chosen.get("id"))
    term_id = _format_term_id(chosen.get("id"))
    st = state_map.get(pane_id, {})
    agent = str(st.get("agent") or "-")
    status = str(st.get("status") or "-")
    title = _pane_display_title(chosen, st)

    raw_screen = dump_screen(session, term_id, full=full, ansi=ansi)
    tailed = tail_pane_output(raw_screen, lines=lines, keep_ansi=ansi)

    if redacted:
        title = _stream_title(pane_id, st)
        tailed = [scrub(ln) for ln in tailed]

    if as_json:
        print(
            json.dumps(
                {
                    "session": session,
                    "pane_id": pane_id,
                    "term_id": term_id,
                    "agent": agent,
                    "status": status,
                    "title": title,
                    "is_focused": bool(chosen.get("is_focused")),
                    "full": full,
                    "ansi": ansi,
                    "line_count": len(tailed),
                    "lines": tailed,
                },
                indent=2,
            )
        )
        return 0

    print(_format_pane_header(pane_id, title))
    if tailed:
        for ln in tailed:
            print(ln)
    else:
        print("(no output)")

    if wait and sys.stdin.isatty():
        _wait_for_dismiss()
    return 0


def _digest_priority(status: str, flash_mode: str, flash_token: str) -> int:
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


def _numeric_pane_id(pane_id: str) -> tuple[int, str]:
    try:
        return (int(pane_id), pane_id)
    except (TypeError, ValueError):
        return (sys.maxsize, pane_id)


def select_digest_panes(
    panes: Sequence[dict[str, Any]],
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None,
    *,
    include_all: bool = False,
) -> list[dict[str, Any]]:
    """Select and priority-sort panes for ``mog digest``."""
    state_map = _build_state_map(states)
    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for pane in _live_panes(panes):
        pane_id = normalize_pane_id(pane.get("id"))
        if not pane_id or pane_id in seen_ids:
            continue

        st = state_map.get(pane_id, {})
        status = str(st.get("status") or "").strip()
        flash_token = str(st.get("flash_token") or "").strip()
        raw_flash_mode = str(st.get("flash_mode") or "").strip()
        flash_mode = raw_flash_mode if flash_token else ""

        is_attention = status in ("waiting", "idle") or flash_mode == "done"
        if not include_all and not is_attention:
            continue

        raw_updated = st.get("updated")
        try:
            updated = float(raw_updated) if raw_updated is not None else 0.0
        except (TypeError, ValueError):
            updated = 0.0

        seen_ids.add(pane_id)
        selected.append(
            {
                "pane": pane,
                "state": st,
                "pane_id": pane_id,
                "term_id": _format_term_id(pane.get("id")),
                "agent": str(st.get("agent") or "-"),
                "status": status or "-",
                "flash_mode": flash_mode,
                "title": _pane_display_title(pane, st),
                "is_focused": bool(pane.get("is_focused")),
                "cwd": str(st.get("cwd") or ""),
                "updated": updated,
                "priority": _digest_priority(status, flash_mode, flash_token),
            }
        )

    selected.sort(
        key=lambda item: (
            item["priority"],
            item["updated"],
            _numeric_pane_id(item["pane_id"]),
        )
    )
    return selected


def _fallback_one_line_summary(tailed: Sequence[str], max_chars: int = 72) -> str:
    for line in reversed(tailed):
        collapsed = " ".join(strip_ansi(line).split())
        if collapsed:
            if len(collapsed) <= max_chars:
                return collapsed
            return collapsed[: max_chars - 1].rstrip() + "…"
    return ""


def _summarize_tail(
    cfg: dict[str, Any],
    tailed: Sequence[str],
    cwd: str,
) -> tuple[str, str]:
    tail_text = "\n".join(tailed).strip()
    if not tail_text:
        return "", "none"
    try:
        summary, source = summarize_with_providers(cfg, tail_text, "", [], cwd)
        if summary:
            return summary.strip(), source
    except Exception:
        pass
    fallback = _fallback_one_line_summary(tailed)
    return fallback, "tail" if fallback else "none"


def cmd_digest(args: argparse.Namespace) -> int:
    """Execute the ``mog digest`` CLI subcommand."""
    lines = int(getattr(args, "lines", 4))
    if lines < 1:
        print("Error: --lines must be >= 1.", file=sys.stderr)
        return 2

    include_all = bool(getattr(args, "all", False))
    summarize = bool(getattr(args, "summarize", False))
    as_json = bool(getattr(args, "json", False))

    cfg = load_config(getattr(args, "config", None))
    session = _resolve_session(args, cfg)

    try:
        panes = list_panes(session)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    states = list_pane_states(session)
    selected = select_digest_panes(panes, states, include_all=include_all)

    if not selected:
        if as_json:
            print(
                json.dumps(
                    {
                        "session": session,
                        "all": include_all,
                        "lines": lines,
                        "summarize": summarize,
                        "panes": [],
                    },
                    indent=2,
                )
            )
            return 0
        if include_all:
            print(f"No live panes found in session {session!r}.")
        else:
            print(
                f"No waiting, ready, or idle panes in session {session!r} "
                "(pass --all for all panes)."
            )
        return 0

    now = time.time()
    redacted, scrub = _stream_state(session, cfg)

    cards: list[dict[str, Any]] = []
    for item in selected:
        raw_screen = dump_screen(session, item["term_id"])
        tailed = tail_pane_output(raw_screen, lines=lines)
        st = item["state"]
        age_sec = status_age_seconds(st, now=now) if st else None
        age_str = format_elapsed(age_sec) if age_sec is not None else ""
        card_title = _stream_title(item["pane_id"], st) if redacted else item["title"]
        card_lines = [scrub(ln) for ln in tailed] if redacted else tailed

        card: dict[str, Any] = {
            "pane_id": item["pane_id"],
            "term_id": item["term_id"],
            "agent": item["agent"],
            "status": item["status"],
            "flash_mode": item["flash_mode"],
            "title": card_title,
            "is_focused": item["is_focused"],
            "age": age_str or "-",
            "lines": card_lines,
        }
        if summarize:
            summary, source = _summarize_tail(cfg, tailed, item["cwd"])
            card["summary"] = scrub(summary) if redacted else summary
            card["summary_source"] = source
        cards.append(card)

    if as_json:
        print(
            json.dumps(
                {
                    "session": session,
                    "all": include_all,
                    "lines": lines,
                    "summarize": summarize,
                    "panes": cards,
                },
                indent=2,
            )
        )
        return 0

    noun = "pane" if len(cards) == 1 else "panes"
    print(f"Session: {session} ({len(cards)} {noun})")

    for card in cards:
        print()
        meta: list[str] = []
        if card["agent"] != "-":
            meta.append(card["agent"])
        if card["flash_mode"] == "done":
            meta.append("ready" if card["status"] in ("idle", "-") else f"{card['status']} · ready")
        elif card["status"] != "-":
            meta.append(card["status"])
        if card["age"] != "-":
            meta.append(card["age"])
        if card["is_focused"]:
            meta.append("focused")

        base = (
            f"Pane {card['pane_id']} · {card['title']}"
            if card["title"]
            else f"Pane {card['pane_id']}"
        )
        tag = f" [{' · '.join(meta)}]" if meta else ""
        print(f"=== {base}{tag} ===")
        if summarize and card.get("summary"):
            print(f"  Summary: {card['summary']}")
        if card["lines"]:
            for ln in card["lines"]:
                print(f"  {ln}")
        else:
            print("  (no output)")

    return 0
