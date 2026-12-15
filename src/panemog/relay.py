"""Agent-to-agent handoff relay (`mog relay`)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from panemog.config import load_config
from panemog.history import record_event
from panemog.layout import parse_terminal_command
from panemog.peek import resolve_single_pane, strip_ansi, tail_pane_output
from panemog.redact import STREAM_HIDDEN, mask_pane_record, stream_query, stream_redacted
from panemog.sender import (
    STATUS_TARGETS,
    format_terminal_pane_id,
    resolve_target_panes,
    send_to_pane,
)
from panemog.state import list_pane_states, normalize_pane_id
from panemog.zellij import dump_screen, list_panes

__all__ = [
    "SelfRelayError",
    "build_relay_payload",
    "cmd_relay",
    "configure_relay_parser",
    "relay_between_panes",
]


class SelfRelayError(ValueError):
    """Raised when a relay would target only the source pane without ``force=True``."""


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
    """Extract ``(agent, cwd)`` hints from a Zellij pane's ``terminal_command``."""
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


def _extract_pane_meta(
    session: str,
    pane: Mapping[str, Any],
    state_map: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    raw_id = pane.get("id")
    pane_id = normalize_pane_id(raw_id) if raw_id is not None else ""
    term_id = format_terminal_pane_id(raw_id)
    st = state_map.get(pane_id, {})
    cmd_agent, cmd_cwd = _infer_from_terminal_command(pane.get("terminal_command"))

    raw_agent = str(st.get("agent") or cmd_agent or "").strip()
    agent = "" if raw_agent == "-" else raw_agent
    status = str(st.get("status") or "").strip() or "-"
    title = str(st.get("title") or pane.get("title") or "").strip()
    cwd = str(st.get("cwd") or pane.get("cwd") or cmd_cwd or "").strip()

    return {
        "session": session,
        "pane_id": pane_id,
        "term_id": term_id,
        "agent": agent or "-",
        "status": status,
        "title": title,
        "cwd": cwd,
        "is_focused": bool(pane.get("is_focused")),
    }


def _clean_scrollback_lines(scrollback_lines: Sequence[str]) -> list[str]:
    """Strip ANSI escapes and trailing whitespace/CR artifacts from lines."""
    cleaned: list[str] = []
    for raw in scrollback_lines:
        plain = strip_ansi(str(raw)).replace("\r\n", "\n")
        for sub in plain.split("\n"):
            if "\r" in sub:
                sub = sub.rsplit("\r", 1)[-1]
            cleaned.append(sub.rstrip())
    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return cleaned


def _fence_for(text: str) -> str:
    """Choose a markdown backtick fence longer than any backtick run in ``text``."""
    longest = 0
    current = 0
    for ch in text:
        if ch == "`":
            current += 1
            if current > longest:
                longest = current
        else:
            current = 0
    return "`" * max(3, longest + 1)


def _hard_truncate(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    marker = "\n... [truncated]"
    if max_chars <= len(marker):
        return text[: max_chars - 1] + "…" if max_chars > 1 else text[:max_chars]
    return text[: max_chars - len(marker)].rstrip() + marker


def _truncate_tail_lines(lines: Sequence[str], budget: int) -> str:
    """Keep the most recent scrollback lines within ``budget`` characters."""
    if budget <= 0 or not lines:
        return ""
    full = "\n".join(lines)
    if len(full) <= budget:
        return full

    notice = "... [older output truncated]\n"
    if budget <= len(notice) + 8:
        if budget <= 3:
            return full[-budget:]
        return "..." + full[-(budget - 3) :]

    avail = budget - len(notice)
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        extra = len(line) + (1 if kept else 0)
        if used + extra <= avail:
            kept.append(line)
            used += extra
        else:
            break

    if not kept:
        last_line = lines[-1]
        if avail <= 3:
            return notice + last_line[-avail:]
        return notice + "..." + last_line[-(avail - 3) :]

    kept.reverse()
    return notice + "\n".join(kept)


def _truncate_head_text(
    text: str,
    budget: int,
    marker: str = "\n... [diff truncated]",
) -> str:
    """Keep the leading portion of ``text`` within ``budget`` characters."""
    if budget <= 0 or not text:
        return ""
    if len(text) <= budget:
        return text
    if budget <= len(marker) + 8:
        if budget <= 3:
            return text[:budget]
        return text[: budget - 3].rstrip() + "..."

    avail = budget - len(marker)
    lines = text.splitlines()
    kept: list[str] = []
    used = 0
    for line in lines:
        extra = len(line) + (1 if kept else 0)
        if used + extra <= avail:
            kept.append(line)
            used += extra
        else:
            break

    if not kept:
        return text[:avail].rstrip() + marker
    return "\n".join(kept).rstrip() + marker


def build_relay_payload(
    src_meta: dict[str, Any],
    scrollback_lines: Sequence[str],
    *,
    git_diff_text: str = "",
    prompt_prefix: str = "",
    max_chars: int = 4000,
) -> str:
    """Build a bounded structured handoff prompt from source pane metadata and output."""
    limit = int(max_chars)
    if limit <= 0:
        return ""

    raw_pane_id = (
        src_meta.get("pane_id")
        if src_meta.get("pane_id") is not None
        else src_meta.get("id")
    )
    pane_id = normalize_pane_id(raw_pane_id) if raw_pane_id is not None else ""
    term_id = str(
        src_meta.get("term_id") or (f"terminal_{pane_id}" if pane_id else "")
    ).strip()
    agent = str(src_meta.get("agent") or "").strip() or "-"
    title = str(src_meta.get("title") or "").strip() or "-"
    cwd = str(src_meta.get("cwd") or "").strip() or "-"

    if pane_id:
        if term_id and term_id != pane_id:
            heading = f"## Handoff from Pane {pane_id} ({term_id})"
        else:
            heading = f"## Handoff from Pane {pane_id}"
    else:
        heading = "## Handoff Context"

    meta_block = f"{heading}\n- Agent: {agent}\n- Title: {title}\n- CWD: {cwd}"
    prefix = str(prompt_prefix or "").strip()
    header = f"{prefix}\n\n{meta_block}" if prefix else meta_block

    cleaned_lines = _clean_scrollback_lines(scrollback_lines)
    scroll_body = "\n".join(cleaned_lines)
    diff_body = strip_ansi(str(git_diff_text or "")).strip("\r\n")
    has_diff = bool(diff_body.strip())

    if cleaned_lines:
        scroll_fence = _fence_for(scroll_body)
        scroll_section = f"### Recent Output\n{scroll_fence}\n{scroll_body}\n{scroll_fence}"
    else:
        scroll_fence = "```"
        scroll_section = "### Recent Output\n(no output)"

    sections = [header, scroll_section]
    if has_diff:
        diff_fence = _fence_for(diff_body)
        diff_section = f"### Git Diff (HEAD)\n{diff_fence}diff\n{diff_body}\n{diff_fence}"
        sections.append(diff_section)

    full_payload = "\n\n".join(sections)
    if len(full_payload) <= limit:
        return full_payload

    rem = limit - len(header)
    if rem <= 40:
        return _hard_truncate(full_payload, limit)

    if cleaned_lines and has_diff:
        scroll_overhead = len(f"\n\n### Recent Output\n{scroll_fence}\n\n{scroll_fence}")
        diff_overhead = len(
            f"\n\n### Git Diff (HEAD)\n{diff_fence}diff\n\n{diff_fence}"
        )
        content_budget = rem - scroll_overhead - diff_overhead
        if content_budget < 40:
            return _hard_truncate(full_payload, limit)

        half = content_budget // 2
        if len(scroll_body) <= half:
            s_budget = len(scroll_body)
            d_budget = content_budget - s_budget
        elif len(diff_body) <= content_budget - half:
            d_budget = len(diff_body)
            s_budget = content_budget - d_budget
        else:
            s_budget = half
            d_budget = content_budget - half

        scroll_part = _truncate_tail_lines(cleaned_lines, s_budget)
        diff_part = _truncate_head_text(diff_body, d_budget)
        bounded_sections = [
            header,
            f"### Recent Output\n{scroll_fence}\n{scroll_part}\n{scroll_fence}",
            f"### Git Diff (HEAD)\n{diff_fence}diff\n{diff_part}\n{diff_fence}",
        ]
        return _hard_truncate("\n\n".join(bounded_sections), limit)

    if cleaned_lines:
        scroll_overhead = len(f"\n\n### Recent Output\n{scroll_fence}\n\n{scroll_fence}")
        s_budget = rem - scroll_overhead
        if s_budget < 20:
            return _hard_truncate(full_payload, limit)
        scroll_part = _truncate_tail_lines(cleaned_lines, s_budget)
        bounded_sections = [
            header,
            f"### Recent Output\n{scroll_fence}\n{scroll_part}\n{scroll_fence}",
        ]
        return _hard_truncate("\n\n".join(bounded_sections), limit)

    # Empty scrollback with non-empty git diff
    diff_overhead = len(
        f"\n\n{scroll_section}\n\n### Git Diff (HEAD)\n{diff_fence}diff\n\n{diff_fence}"
    )
    d_budget = rem - diff_overhead
    if d_budget < 20:
        return _hard_truncate(full_payload, limit)
    diff_part = _truncate_head_text(diff_body, d_budget)
    bounded_sections = [
        header,
        scroll_section,
        f"### Git Diff (HEAD)\n{diff_fence}diff\n{diff_part}\n{diff_fence}",
    ]
    return _hard_truncate("\n\n".join(bounded_sections), limit)


def _run_git_diff_head(cwd: str, *, timeout: float = 5.0) -> str:
    """Run ``git diff HEAD`` in ``cwd`` and return stdout, or empty string on failure."""
    raw = str(cwd or "").strip()
    if not raw or raw == "-":
        return ""
    expanded = os.path.expanduser(raw)
    try:
        res = subprocess.run(
            ["git", "-C", expanded, "diff", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    if res.returncode != 0:
        return ""
    return res.stdout or ""


def _format_relay_history_title(
    src_title: str,
    src_pane_id: str,
    sent_results: Sequence[dict[str, Any]],
) -> str:
    dst_ids = ",".join(
        str(r.get("norm_id") or r.get("pane_id") or "") for r in sent_results
    )
    if src_title:
        return f"{src_title} -> {dst_ids}"
    return f"pane {src_pane_id} -> {dst_ids}"


def relay_between_panes(
    session: str,
    src_target: str | None,
    dst_target: str,
    *,
    lines: int = 60,
    include_diff: bool = False,
    prompt_prefix: str = "",
    max_chars: int = 4000,
    press_enter: bool = True,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Capture scrollback (and optional git diff) from source and send to destination(s)."""
    if isinstance(lines, bool):
        raise ValueError("--lines must be an integer >= 1.")
    lines_val = int(lines)
    if lines_val < 1:
        raise ValueError("--lines must be >= 1.")

    if isinstance(max_chars, bool):
        raise ValueError("--max-chars must be an integer >= 1.")
    max_chars_val = int(max_chars)
    if max_chars_val < 1:
        raise ValueError("--max-chars must be >= 1.")

    dst_clean = str(dst_target).strip() if dst_target is not None else ""
    if not dst_clean:
        raise ValueError("Destination target is required.")

    if src_target is not None:
        src_clean = str(src_target).strip()
        if not src_clean:
            raise ValueError("Source target cannot be empty.")
        effective_src: str | None = src_clean
    else:
        effective_src = None

    panes = list_panes(session)
    states = list_pane_states(session)
    state_map = _build_state_map(states)

    src_pane = resolve_single_pane(panes, states, effective_src)
    if src_pane is None:
        if effective_src is not None:
            raise ValueError(
                f"No matching source pane for {effective_src!r} in session {session!r}."
            )
        raise ValueError(f"No live panes found in session {session!r}.")

    src_meta = _extract_pane_meta(session, src_pane, state_map)
    src_pane_id = src_meta["pane_id"]
    src_term_id = src_meta["term_id"]

    dst_matches = resolve_target_panes(panes, states, target=dst_clean)
    if not dst_matches:
        raise ValueError(
            f"No matching destination pane for {dst_clean!r} in session {session!r}."
        )

    non_self = [
        p for p in dst_matches if normalize_pane_id(p.get("id")) != src_pane_id
    ]
    if force:
        dst_panes = list(dst_matches)
    else:
        if not non_self:
            raise SelfRelayError(
                f"Refusing to relay pane {src_pane_id} ({src_term_id}) to itself; "
                "pass --force to override."
            )
        if dst_clean.lower() in STATUS_TARGETS or dst_clean.lower() == "all":
            dst_panes = non_self
        elif len(non_self) < len(dst_matches):
            dst_panes = non_self
        else:
            dst_panes = list(dst_matches)

    raw_screen = dump_screen(session, src_term_id, full=True)
    scrollback_lines = tail_pane_output(raw_screen, lines=lines_val)

    git_diff_text = _run_git_diff_head(src_meta["cwd"]) if include_diff else ""
    payload = build_relay_payload(
        src_meta,
        scrollback_lines,
        git_diff_text=git_diff_text,
        prompt_prefix=prompt_prefix,
        max_chars=max_chars_val,
    )

    results: list[dict[str, Any]] = []
    all_ok = True
    for dst_pane in dst_panes:
        dst_meta = _extract_pane_meta(session, dst_pane, state_map)
        dst_term_id = dst_meta["term_id"]
        if dry_run:
            ok = True
            sent = False
        else:
            ok = bool(
                send_to_pane(session, dst_term_id, payload, press_enter=press_enter)
            )
            sent = ok
            if not ok:
                all_ok = False

        results.append(
            {
                "pane_id": dst_term_id,
                "norm_id": dst_meta["pane_id"],
                "agent": dst_meta["agent"],
                "status": dst_meta["status"],
                "title": dst_meta["title"],
                "sent": sent,
                "ok": ok,
            }
        )

    if not dry_run:
        sent_results = [r for r in results if r["sent"]]
        if sent_results:
            record_event(
                session,
                src_pane_id,
                "" if src_meta["agent"] == "-" else src_meta["agent"],
                "relay",
                title=_format_relay_history_title(
                    src_meta["title"], src_pane_id, sent_results
                ),
                cwd=src_meta["cwd"],
            )
            try:
                from panemog.atari_sfx import play_cue

                play_cue("working")
            except Exception:
                pass

    return {
        "session": session,
        "dry_run": dry_run,
        "force": force,
        "press_enter": press_enter,
        "source": src_meta,
        "destinations": results,
        "line_count": len(scrollback_lines),
        "lines": scrollback_lines,
        "include_diff": bool(include_diff),
        "diff_included": bool(git_diff_text.strip()),
        "payload": payload,
        "payload_chars": len(payload),
        "ok": all_ok,
    }


def configure_relay_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Register CLI arguments for ``mog relay`` on ``parser``."""
    parser.add_argument(
        "source",
        nargs="?",
        help="Source pane ID or title substring (omit when using --from-focused)",
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="Destination pane ID, title substring, status, or 'all'",
    )
    parser.add_argument(
        "--from-focused",
        action="store_true",
        help="Relay from the currently focused pane (single-arg: --from-focused <to>)",
    )
    parser.add_argument(
        "-n",
        "--lines",
        type=int,
        default=60,
        help="Number of trailing scrollback lines to relay (default: 60)",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Include 'git diff HEAD' from the source pane's CWD",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        default="",
        help="Optional instruction prefix prepended to the relayed payload",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=4000,
        help="Maximum payload character limit (default: 4000)",
    )
    parser.add_argument(
        "--no-enter",
        action="store_true",
        help="Write payload without pressing Enter",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow relaying a pane to itself",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview payload and destination panes without sending",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON",
    )
    parser.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    parser.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )
    return parser


def _parse_err(
    msg: str,
) -> tuple[str | None, str, int, bool, str, int, bool, bool, bool, str]:
    return (None, "", 60, False, "", 4000, True, False, False, msg)


def _parse_positive_int(raw: Any, default: int, flag: str) -> tuple[int, str | None]:
    if isinstance(raw, bool):
        return default, f"{flag} must be an integer >= 1."
    try:
        val = int(default if raw is None else raw)
    except (TypeError, ValueError):
        return default, f"{flag} must be an integer >= 1."
    if val < 1:
        return default, f"{flag} must be >= 1."
    return val, None


def _parse_relay_args(
    args: argparse.Namespace,
) -> tuple[str | None, str, int, bool, str, int, bool, bool, bool, str | None]:
    from_focused = bool(getattr(args, "from_focused", False))

    raw_targets = getattr(args, "targets", None)
    if raw_targets is not None:
        positionals = [str(x) for x in raw_targets if x is not None]
    else:
        raw_src = None
        for attr in ("source", "src", "from_target", "from_pane"):
            val = getattr(args, attr, None)
            if val is not None:
                raw_src = val
                break
        raw_dst = None
        for attr in (
            "target",
            "dst",
            "dest",
            "destination",
            "to_target",
            "to_pane",
        ):
            val = getattr(args, attr, None)
            if val is not None:
                raw_dst = val
                break
        positionals = [str(x) for x in (raw_src, raw_dst) if x is not None]

    if from_focused:
        if not positionals:
            return _parse_err("Destination target is required with --from-focused.")
        if len(positionals) > 1:
            return _parse_err(
                "--from-focused accepts a single destination target (<to>)."
            )
        src_target: str | None = None
        dst_target = positionals[0].strip()
    else:
        if len(positionals) < 2:
            return _parse_err("Usage: mog relay <from> <to> (or --from-focused <to>).")
        if len(positionals) > 2:
            return _parse_err(
                "Too many positional arguments; expected <from> <to>."
            )
        src_target = positionals[0].strip()
        dst_target = positionals[1].strip()
        if not src_target:
            return _parse_err("Source target cannot be empty.")

    if not dst_target:
        return _parse_err("Destination target cannot be empty.")

    lines, lines_err = _parse_positive_int(getattr(args, "lines", 60), 60, "--lines")
    if lines_err:
        return _parse_err(lines_err)

    max_chars, max_err = _parse_positive_int(
        getattr(args, "max_chars", 4000), 4000, "--max-chars"
    )
    if max_err:
        return _parse_err(max_err)

    include_diff = bool(
        getattr(args, "diff", False) or getattr(args, "include_diff", False)
    )
    raw_prompt = getattr(args, "prompt", None)
    if raw_prompt is None:
        raw_prompt = getattr(args, "prompt_prefix", "")
    prompt_prefix = str(raw_prompt or "")

    if getattr(args, "no_enter", False):
        press_enter = False
    elif hasattr(args, "press_enter"):
        press_enter = bool(getattr(args, "press_enter"))
    else:
        press_enter = True

    dry_run = bool(getattr(args, "dry_run", False))
    force = bool(getattr(args, "force", False))

    return (
        src_target,
        dst_target,
        lines,
        include_diff,
        prompt_prefix,
        max_chars,
        press_enter,
        dry_run,
        force,
        None,
    )


def _emit_error(session: str, msg: str, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"session": session, "ok": False, "error": msg}, indent=2))
    else:
        print(f"Error: {msg}", file=sys.stderr)


def _stream_relay_result(session: str, result: dict[str, Any]) -> dict[str, Any]:
    """Relay result as printed in stream mode: slot labels, no folder, screen or payload."""
    state_map = _build_state_map(list_pane_states(session))

    def _mask(rec: dict[str, Any]) -> dict[str, Any]:
        pid = normalize_pane_id(rec.get("norm_id") or rec.get("pane_id") or "")
        return mask_pane_record(rec, slot=state_map.get(pid, {}).get("slot"))

    shown = dict(result)
    shown["source"] = _mask(result["source"])
    shown["destinations"] = [_mask(d) for d in result["destinations"]]
    if result.get("lines"):
        shown["lines"] = [STREAM_HIDDEN]
    shown["payload"] = STREAM_HIDDEN
    shown["redacted"] = True
    return shown


def _stream_error(msg: str, targets: Sequence[str | None]) -> str:
    """Mask typed targets echoed in an error message."""
    for target in targets:
        if target:
            msg = msg.replace(repr(target), repr(stream_query(target)))
    return msg


def cmd_relay(args: argparse.Namespace) -> int:
    """Execute the ``mog relay`` CLI subcommand."""
    cfg = load_config(getattr(args, "config", None))
    session = (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    as_json = bool(getattr(args, "json", False))

    (
        src_target,
        dst_target,
        lines,
        include_diff,
        prompt_prefix,
        max_chars,
        press_enter,
        dry_run,
        force,
        err,
    ) = _parse_relay_args(args)
    if err:
        _emit_error(session, err, as_json=as_json)
        return 2

    try:
        result = relay_between_panes(
            session,
            src_target,
            dst_target,
            lines=lines,
            include_diff=include_diff,
            prompt_prefix=prompt_prefix,
            max_chars=max_chars,
            press_enter=press_enter,
            dry_run=dry_run,
            force=force,
        )
    except (ValueError, RuntimeError) as exc:
        msg = str(exc)
        if stream_redacted(session):
            msg = _stream_error(msg, [src_target, dst_target])
        _emit_error(session, msg, as_json=as_json)
        return 1

    # The real payload was sent above; only what is printed is masked.
    if stream_redacted(session):
        result = _stream_relay_result(session, result)

    if as_json:
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1

    src = result["source"]
    dests = result["destinations"]
    src_label = f"Pane {src['pane_id']}" if src["pane_id"] else "Source pane"

    if dry_run:
        noun = "pane" if len(dests) == 1 else "panes"
        enter_desc = "yes" if press_enter else "no"
        diff_desc = "yes" if result["diff_included"] else "no"
        print(
            f"[dry-run] Would relay {src_label} ({src['term_id']}) to "
            f"{len(dests)} {noun} (enter={enter_desc}, lines={result['line_count']}, "
            f"diff={diff_desc}, chars={result['payload_chars']}):"
        )
        for d in dests:
            label = f"{d['agent']}, {d['status']}" if d["agent"] != "-" else d["status"]
            suffix = f" - {d['title']}" if d["title"] else ""
            print(f"  {d['pane_id']} ({label}){suffix}")
        print("--- payload ---")
        print(result["payload"])
        return 0

    sent_ids = [d["pane_id"] for d in dests if d["ok"]]
    failed_ids = [d["pane_id"] for d in dests if not d["ok"]]
    if sent_ids:
        noun = "pane" if len(sent_ids) == 1 else "panes"
        print(
            f"Relayed {src_label} -> {len(sent_ids)} {noun}: "
            f"{', '.join(sent_ids)} ({result['payload_chars']} chars)"
        )
    if failed_ids:
        print(f"Failed to relay to: {', '.join(failed_ids)}", file=sys.stderr)
        return 1
    return 0
