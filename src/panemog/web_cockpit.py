"""Localhost / Tailscale companion web cockpit (`mog serve`)."""

from __future__ import annotations

import argparse
import hmac
import html
import io
import ipaddress
import json
import math
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from panemog.config import load_config
from panemog.layout import parse_terminal_command
from panemog.peek import _build_state_map, tail_pane_output
from panemog.redact import (
    is_redacted,
    redact_title,
    refresh_redacted_panes,
    set_redacted,
    stream_scrubber,
)
from panemog.state import list_pane_states, log, normalize_pane_id
from panemog.timing import format_elapsed, is_stalled, status_age_seconds
from panemog.watcher import apply_fresh_state
from panemog.zellij import (
    dump_screen,
    focus_pane_id,
    is_grid_pane,
    list_panes,
    write_bytes,
    write_chars,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_INTERVAL = 1.0
DEFAULT_PEEK_LINES = 20
MAX_BODY_BYTES = 64 * 1024  # 64 KB cap for JSON POST payloads.

_COOKIE_NAME = "panemog_token"
_SAFE_PANE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_VALID_GLOBAL_ACTIONS = frozenset({"balance", "sound_toggle", "redact_toggle"})
_COUNT_STATUSES = frozenset({"waiting", "working", "idle", "fresh"})


def generate_serve_token() -> str:
    """Generate a cryptographically random URL-safe bearer token."""
    return secrets.token_urlsafe(24)


def detect_tailscale_ip() -> str | None:
    """Return this host's Tailscale IPv4 address via ``tailscale ip -4``, or None."""
    try:
        res = subprocess.run(
            ["tailscale", "ip", "-4"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    for raw_line in (res.stdout or "").splitlines():
        candidate = raw_line.strip()
        if not candidate:
            continue
        try:
            addr = ipaddress.IPv4Address(candidate)
        except ValueError:
            continue
        return str(addr)
    return None


def _constant_time_eq(a: str, b: str) -> bool:
    try:
        return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
    except (UnicodeEncodeError, TypeError):
        return False


def _get_header_values(headers: Any, name: str) -> list[str]:
    if not headers:
        return []
    if hasattr(headers, "get_all"):
        vals = headers.get_all(name)
        return [str(v) for v in vals] if vals else []
    target = name.lower()
    if isinstance(headers, Mapping):
        return [str(v) for k, v in headers.items() if str(k).lower() == target]
    if hasattr(headers, "get"):
        val = headers.get(name)
        return [str(val)] if val is not None else []
    return []


def _extract_query_tokens(query_string: str) -> list[str]:
    qs = (query_string or "").lstrip("?")
    if not qs:
        return []
    parsed = urllib.parse.parse_qs(qs, keep_blank_values=False)
    return [tok for tok in parsed.get("token", []) if tok]


def _extract_cookie_tokens(headers: Any) -> list[str]:
    tokens: list[str] = []
    for raw_header in _get_header_values(headers, "Cookie"):
        for part in raw_header.split(";"):
            if "=" not in part:
                continue
            key, val = part.split("=", 1)
            if key.strip() != _COOKIE_NAME:
                continue
            cleaned = val.strip()
            if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
                cleaned = cleaned[1:-1]
            if cleaned:
                tokens.append(cleaned)
    return tokens


def verify_bearer_token(
    headers: Any,
    query_string: str,
    expected_token: str | None,
) -> bool:
    """Validate auth via Bearer header, ``?token=`` query param, or session cookie."""
    if expected_token is None or expected_token == "":
        return True

    for auth_val in _get_header_values(headers, "Authorization"):
        parts = auth_val.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            candidate = parts[1].strip()
            if candidate and _constant_time_eq(candidate, expected_token):
                return True

    for candidate in _extract_query_tokens(query_string):
        if _constant_time_eq(candidate, expected_token):
            return True

    for candidate in _extract_cookie_tokens(headers):
        if _constant_time_eq(candidate, expected_token):
            return True

    return False


def _pane_id_sort_key(raw_id: Any) -> tuple[int, int | str]:
    norm = normalize_pane_id(raw_id if raw_id is not None else "")
    if norm.isdigit():
        return (0, int(norm))
    return (1, norm)


def _infer_pane_cmd_meta(
    terminal_command: str | None,
) -> tuple[str | None, str | None, int | None]:
    parsed = parse_terminal_command(terminal_command)
    if not parsed:
        return None, None, None
    _, cmd_args = parsed
    agent: str | None = None
    cwd: str | None = None
    slot: int | None = None
    i = 0
    while i < len(cmd_args):
        tok = cmd_args[i]
        if tok == "--agent" and i + 1 < len(cmd_args):
            agent = cmd_args[i + 1].strip() or None
            i += 2
        elif tok.startswith("--agent="):
            agent = tok.split("=", 1)[1].strip() or None
            i += 1
        elif tok == "--cwd" and i + 1 < len(cmd_args):
            cwd = cmd_args[i + 1] or None
            i += 2
        elif tok.startswith("--cwd="):
            cwd = tok.split("=", 1)[1] or None
            i += 1
        elif tok == "--slot" and i + 1 < len(cmd_args):
            raw_slot = cmd_args[i + 1].strip()
            if raw_slot.isdigit() and int(raw_slot) >= 1:
                slot = int(raw_slot)
            i += 2
        elif tok.startswith("--slot="):
            raw_slot = tok.split("=", 1)[1].strip()
            if raw_slot.isdigit() and int(raw_slot) >= 1:
                slot = int(raw_slot)
            i += 1
        else:
            i += 1
    return agent, cwd, slot


def _safe_is_sound_enabled(cfg: dict[str, Any]) -> bool:
    try:
        from panemog.atari_sfx import is_sound_enabled

        return bool(is_sound_enabled(cfg))
    except Exception:
        return False


def _extract_last_prompt(state: dict[str, Any]) -> str:
    raw = state.get("last_prompt")
    if not raw:
        history = state.get("history")
        if isinstance(history, list) and history:
            raw = history[-1]
    if not raw:
        return ""
    return " ".join(str(raw).split())


def peek_pane(
    session: str | None,
    term_id: str,
    *,
    lines: int = DEFAULT_PEEK_LINES,
) -> list[str]:
    """Capture and tail the last ``lines`` clean lines from ``term_id`` safely."""
    try:
        raw_screen = dump_screen(session, term_id)
    except Exception:
        return []
    return tail_pane_output(raw_screen, lines=max(1, int(lines)))


def _coerce_tail_lines(raw_tail: Any) -> list[str]:
    if raw_tail is None:
        return []
    if isinstance(raw_tail, str):
        return raw_tail.splitlines()
    if isinstance(raw_tail, list):
        return [str(ln) for ln in raw_tail]
    return [str(raw_tail)]


def build_cockpit_snapshot(
    session: str,
    cfg: dict[str, Any],
    *,
    lines: int = DEFAULT_PEEK_LINES,
) -> dict[str, Any]:
    """Build a JSON-serializable live snapshot of ``session`` for the web cockpit."""
    effective_cfg = cfg if isinstance(cfg, dict) else load_config()
    now_ts = time.time()

    try:
        raw_panes = list_panes(session)
        pane_error = ""
    except Exception as exc:
        raw_panes = []
        pane_error = str(exc)

    try:
        raw_states = list_pane_states(session)
    except Exception:
        raw_states = []
    state_map = _build_state_map(raw_states)

    try:
        redacted = bool(is_redacted(session))
    except Exception:
        redacted = False
    scrub = stream_scrubber(effective_cfg) if redacted else None

    sound_enabled = _safe_is_sound_enabled(effective_cfg)

    live_panes = [
        p
        for p in raw_panes
        if isinstance(p, dict)
        and not p.get("is_plugin")
        and not p.get("is_suppressed")
        and p.get("id") is not None
        and is_grid_pane(p, state_map.get(normalize_pane_id(p.get("id"))))
    ]
    live_panes.sort(
        key=lambda p: (
            int(p.get("pane_y") or 0),
            int(p.get("pane_x") or 0),
            _pane_id_sort_key(p.get("id")),
        )
    )

    counts = {
        "total": 0,
        "waiting": 0,
        "working": 0,
        "idle": 0,
        "fresh": 0,
        "done": 0,
    }
    pane_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for idx, pane in enumerate(live_panes, start=1):
        pane_id = normalize_pane_id(pane.get("id"))
        if not pane_id or pane_id in seen_ids:
            continue
        seen_ids.add(pane_id)
        term_id = f"terminal_{pane_id}"

        st = state_map.get(pane_id, {})
        cmd_agent, cmd_cwd, cmd_slot = _infer_pane_cmd_meta(pane.get("terminal_command"))
        agent = str(st.get("agent") or cmd_agent or "").strip()
        raw_status = str(st.get("status") or "").strip()
        status = raw_status or ("fresh" if cmd_agent else "-")
        slot = st.get("slot") or cmd_slot or idx

        flash_token = str(st.get("flash_token") or "").strip()
        raw_flash_mode = str(st.get("flash_mode") or "").strip()
        flash_mode = raw_flash_mode if flash_token else ""
        is_done = flash_mode == "done"

        if status in _COUNT_STATUSES:
            counts[status] += 1
        if is_done:
            counts["done"] += 1

        age_sec = status_age_seconds(st, now=now_ts) if st else None
        age_str = format_elapsed(age_sec) if age_sec is not None else "-"
        stalled = is_stalled(effective_cfg, st, now=now_ts) if st else False

        raw_title = str(st.get("title") or pane.get("title") or "").strip()
        raw_cwd = str(st.get("cwd") or cmd_cwd or "").strip()
        raw_prompt = _extract_last_prompt(st) if st else ""

        try:
            tail_lines = _coerce_tail_lines(peek_pane(session, term_id, lines=lines))
        except Exception:
            tail_lines = []

        if redacted:
            display_title = redact_title(raw_title, slot=slot, agent=agent)
            tail_lines = [scrub(ln) for ln in tail_lines]
            display_cwd = ""
            display_prompt = ""
        else:
            display_title = raw_title
            display_cwd = raw_cwd
            display_prompt = raw_prompt

        pane_items.append(
            {
                "pane_id": pane_id,
                "term_id": term_id,
                "slot": slot,
                "agent": agent or "-",
                "status": status,
                "flash_mode": flash_mode,
                "is_done": is_done,
                "is_focused": bool(pane.get("is_focused", False)),
                "stalled": stalled,
                "age": age_str,
                "title": display_title,
                "cwd": display_cwd,
                "last_prompt": display_prompt,
                "tail_lines": tail_lines,
                "tail": "\n".join(tail_lines),
                "pane_x": int(pane.get("pane_x") or 0),
                "pane_y": int(pane.get("pane_y") or 0),
                "pane_columns": int(pane.get("pane_columns") or 0),
                "pane_rows": int(pane.get("pane_rows") or 0),
            }
        )

    counts["total"] = len(pane_items)
    snapshot: dict[str, Any] = {
        "session": session,
        "redacted": redacted,
        "sound_enabled": sound_enabled,
        "counts": counts,
        "panes": pane_items,
    }
    if pane_error:
        snapshot["error"] = pane_error
    return snapshot


def rebalance_session(
    session: str,
    cfg: dict[str, Any] | None = None,
    *,
    config_override: str | None = None,
) -> tuple[bool, str]:
    """Rebalance the active Zellij grid via ``_cmd_balance`` without touching stdout."""
    _ = cfg
    from panemog.cli import _cmd_balance

    ns = argparse.Namespace(
        session=session,
        config=config_override,
        rows=None,
        cols=None,
        dry_run=False,
    )
    out = io.StringIO()
    err = io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = _cmd_balance(ns)
    except Exception as exc:
        return False, str(exc)

    msg = out.getvalue().strip() or err.getvalue().strip()
    if rc == 0:
        return True, msg or f"Balanced session {session!r}"
    return False, msg or f"Balance failed (exit {rc})"


def _resolve_live_target(
    session: str,
    pane_id: str,
) -> tuple[int, dict[str, Any] | None, dict[str, Any] | None]:
    """Validate ``pane_id`` against live non-plugin panes."""
    cleaned = urllib.parse.unquote(str(pane_id or "")).strip()
    norm_target = normalize_pane_id(cleaned)
    if not norm_target or not _SAFE_PANE_ID_RE.fullmatch(norm_target):
        return 400, None, {"ok": False, "error": f"Invalid pane ID: {pane_id!r}"}

    try:
        panes = list_panes(session)
    except Exception as exc:
        return 503, None, {"ok": False, "error": f"Unable to query Zellij panes: {exc}"}

    restricted_ids: set[str] = set()
    for pane in panes:
        if not isinstance(pane, dict):
            continue
        raw_id = pane.get("id")
        if raw_id is None:
            continue
        norm_id = normalize_pane_id(raw_id)
        if not norm_id:
            continue
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            restricted_ids.add(norm_id)
            continue
        if norm_id == norm_target:
            return 200, pane, None

    if norm_target in restricted_ids:
        return 403, None, {
            "ok": False,
            "error": f"Refusing to target plugin or suppressed pane {norm_target!r}",
        }
    return 404, None, {"ok": False, "error": f"Unknown pane {norm_target!r}"}


def _execute_pane_send(
    session: str,
    norm_id: str,
    term_id: str,
    payload: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    text = payload.get("text")
    if not isinstance(text, str) or text == "":
        return 400, {"ok": False, "error": "Field 'text' must be a non-empty string"}
    if "\x00" in text:
        return 400, {"ok": False, "error": "Field 'text' cannot contain null bytes"}

    raw_enter = payload.get("enter", True)
    if not isinstance(raw_enter, bool):
        return 400, {"ok": False, "error": "Field 'enter' must be a boolean"}
    enter = raw_enter

    try:
        ok = write_chars(session, term_id, text)
        if ok and enter:
            ok = write_bytes(session, term_id, 13)
    except Exception as exc:
        return 500, {"ok": False, "action": "send", "pane_id": norm_id, "error": str(exc)}

    if not ok:
        return 500, {
            "ok": False,
            "action": "send",
            "pane_id": norm_id,
            "error": f"Failed to write input to {term_id}",
        }
    return 200, {
        "ok": True,
        "action": "send",
        "pane_id": norm_id,
        "term_id": term_id,
        "enter": enter,
    }


def _execute_pane_clear(
    session: str,
    cfg: dict[str, Any],
    norm_id: str,
    term_id: str,
    pane: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    state_map = _build_state_map(list_pane_states(session))
    st = state_map.get(norm_id, {})
    cmd_agent, cmd_cwd, _ = _infer_pane_cmd_meta(pane.get("terminal_command"))
    agent = str(st.get("agent") or cmd_agent or "claude").strip()
    cwd = str(st.get("cwd") or cmd_cwd or "").strip()
    state_pane_id = str(st.get("pane_id") or norm_id).strip() or norm_id

    try:
        ok = write_chars(session, term_id, "/clear")
        if ok:
            ok = write_bytes(session, term_id, 13)
    except Exception as exc:
        return 500, {"ok": False, "action": "clear", "pane_id": norm_id, "error": str(exc)}

    if not ok:
        return 500, {
            "ok": False,
            "action": "clear",
            "pane_id": norm_id,
            "error": f"Failed to send /clear to {term_id}",
        }

    try:
        apply_fresh_state(cfg, session, state_pane_id, agent, cwd=cwd)
    except Exception as exc:
        log(f"web_cockpit apply_fresh_state error on {norm_id}: {exc!r}")

    return 200, {
        "ok": True,
        "action": "clear",
        "pane_id": norm_id,
        "term_id": term_id,
    }


def _execute_pane_focus(
    session: str,
    norm_id: str,
    term_id: str,
) -> tuple[int, dict[str, Any]]:
    try:
        ok = focus_pane_id(session, term_id)
    except Exception as exc:
        return 500, {"ok": False, "action": "focus", "pane_id": norm_id, "error": str(exc)}
    if not ok:
        return 500, {
            "ok": False,
            "action": "focus",
            "pane_id": norm_id,
            "error": f"Failed to focus {term_id}",
        }
    return 200, {
        "ok": True,
        "action": "focus",
        "pane_id": norm_id,
        "term_id": term_id,
    }


def _execute_global_action(
    session: str,
    cfg: dict[str, Any],
    payload: dict[str, Any],
    *,
    config_override: str | None = None,
) -> tuple[int, dict[str, Any]]:
    action_name = str(payload.get("action") or "").strip().lower()
    if action_name not in _VALID_GLOBAL_ACTIONS:
        return 400, {
            "ok": False,
            "error": (
                f"Unknown global action {action_name!r} "
                f"(expected one of {', '.join(sorted(_VALID_GLOBAL_ACTIONS))})"
            ),
        }

    if action_name == "balance":
        ok, message = rebalance_session(session, cfg, config_override=config_override)
        status_code = 200 if ok else 500
        return status_code, {"ok": ok, "action": "balance", "message": message}

    if action_name == "sound_toggle":
        try:
            from panemog.atari_sfx import is_sound_enabled, set_sound_enabled

            explicit = payload.get("enabled")
            if isinstance(explicit, bool):
                next_state = set_sound_enabled(explicit)
            else:
                next_state = set_sound_enabled(not is_sound_enabled(cfg))
            effective = is_sound_enabled(cfg)
            return 200, {
                "ok": True,
                "action": "sound_toggle",
                "persisted": next_state,
                "sound_enabled": effective,
            }
        except Exception as exc:
            return 500, {"ok": False, "action": "sound_toggle", "error": str(exc)}

    # redact_toggle
    try:
        explicit = payload.get("enabled")
        if isinstance(explicit, bool):
            next_red = explicit
        else:
            next_red = not is_redacted(session)
        set_redacted(next_red, session=session)
        try:
            refreshed = refresh_redacted_panes(session, cfg)
        except Exception:
            refreshed = 0
        return 200, {
            "ok": True,
            "action": "redact_toggle",
            "persisted": next_red,
            "redacted": is_redacted(session),
            "refreshed_panes": refreshed,
        }
    except Exception as exc:
        return 500, {"ok": False, "action": "redact_toggle", "error": str(exc)}


def execute_cockpit_action(
    session: str,
    cfg: dict[str, Any],
    action: str,
    *,
    pane_id: str | None = None,
    payload: dict[str, Any] | None = None,
    config_override: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Validate and execute a pane-scoped or global cockpit action."""
    body = payload if isinstance(payload, dict) else {}
    effective_cfg = cfg if isinstance(cfg, dict) else load_config(config_override)
    op = str(action or "").strip().lower()

    if op == "action":
        return _execute_global_action(
            session,
            effective_cfg,
            body,
            config_override=config_override,
        )

    if op not in ("send", "clear", "focus"):
        return 400, {"ok": False, "error": f"Unsupported action: {action!r}"}

    if pane_id is None:
        return 400, {"ok": False, "error": "Missing pane_id"}

    code, pane, err = _resolve_live_target(session, pane_id)
    if err is not None or pane is None:
        return code, err or {"ok": False, "error": "Pane lookup failed"}

    norm_id = normalize_pane_id(pane.get("id"))
    term_id = f"terminal_{norm_id}"

    if op == "send":
        return _execute_pane_send(session, norm_id, term_id, body)
    if op == "clear":
        return _execute_pane_clear(session, effective_cfg, norm_id, term_id, pane)
    return _execute_pane_focus(session, norm_id, term_id)


def _js_literal(value: Any) -> str:
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def render_cockpit_html(
    session: str,
    token_in_url: str | bool | None = None,
) -> str:
    """Render the self-contained single-page dark terminal cockpit HTML."""
    escaped_session = html.escape(session or "panemog")
    js_session = _js_literal(session or "panemog")
    seed_token = token_in_url if isinstance(token_in_url, str) else ""
    js_seed_token = _js_literal(seed_token)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<title>panemog cockpit · {escaped_session}</title>
<style>
:root {{
  --bg: #0b0f14;
  --surface: #121821;
  --surface-2: #18212d;
  --border: #253244;
  --text: #e6edf3;
  --muted: #8b9bb0;
  --wait: #f59e0b;
  --wait-alert: #ef4444;
  --work: #22d3ee;
  --done: #34d399;
  --idle: #64748b;
  --fresh: #475569;
  --mono: ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: var(--sans);
  min-height: 100vh;
}}
header.toolbar {{
  position: sticky;
  top: 0;
  z-index: 10;
  background: rgba(11, 15, 20, 0.94);
  backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--border);
  padding: 12px 16px;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
}}
.brand {{
  display: flex;
  align-items: center;
  gap: 10px;
  font-family: var(--mono);
  font-weight: 700;
  font-size: 15px;
}}
.conn-pill {{
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}}
.conn-pill.live {{ color: var(--done); border-color: rgba(52, 211, 153, 0.45); }}
.conn-pill.poll {{ color: var(--wait); border-color: rgba(245, 158, 11, 0.45); }}
.conn-pill.locked {{ color: var(--wait-alert); border-color: rgba(239, 68, 68, 0.45); }}
.counts {{
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  font-family: var(--mono);
  font-size: 12px;
}}
.count-chip {{
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--surface);
  border: 1px solid var(--border);
}}
.count-chip.waiting {{ color: var(--wait); border-color: rgba(245, 158, 11, 0.45); }}
.count-chip.working {{ color: var(--work); border-color: rgba(34, 211, 238, 0.4); }}
.count-chip.done {{ color: var(--done); border-color: rgba(52, 211, 153, 0.45); }}
.toolbar-actions {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}}
button {{
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 11px;
  cursor: pointer;
  touch-action: manipulation;
}}
button:hover {{ border-color: #466080; background: #1f2a3a; }}
button:active {{ transform: translateY(1px); }}
button.active {{ border-color: var(--done); color: var(--done); }}
button.approve {{ background: rgba(52, 211, 153, 0.16); border-color: var(--done); color: #a7f3d0; }}
button.reject {{ background: rgba(239, 68, 68, 0.16); border-color: var(--wait-alert); color: #fecaca; }}
button.clear-btn {{ color: #fda4af; border-color: rgba(244, 63, 94, 0.35); }}
.auth-bar {{
  margin: 12px 16px 0;
  padding: 12px;
  background: rgba(239, 68, 68, 0.12);
  border: 1px solid rgba(239, 68, 68, 0.45);
  border-radius: 10px;
  display: none;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}}
.auth-bar.visible {{ display: flex; }}
.auth-bar input {{
  flex: 1 1 220px;
  min-width: 0;
  background: var(--bg);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  font-family: var(--mono);
  font-size: 13px;
}}
main.grid {{
  padding: 16px;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr));
  gap: 14px;
}}
.card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-top: 3px solid var(--idle);
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}}
.card.status-waiting {{
  border-color: rgba(245, 158, 11, 0.55);
  border-top-color: var(--wait);
  box-shadow: 0 0 0 1px rgba(245, 158, 11, 0.2);
}}
.card.status-done {{
  border-color: rgba(52, 211, 153, 0.55);
  border-top-color: var(--done);
}}
.card.status-working {{
  border-color: rgba(34, 211, 238, 0.45);
  border-top-color: var(--work);
}}
.card.status-fresh {{
  border-top-color: var(--fresh);
}}
.card-head {{
  padding: 10px 12px;
  background: var(--surface-2);
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 4px;
}}
.card-meta {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-family: var(--mono);
  font-size: 12px;
}}
.badge-row {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
.status-badge {{
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
}}
.status-badge.waiting {{ background: rgba(245, 158, 11, 0.18); color: #fcd34d; }}
.status-badge.done {{ background: rgba(52, 211, 153, 0.18); color: #6ee7b7; }}
.status-badge.working {{ background: rgba(34, 211, 238, 0.16); color: #67e8f9; }}
.status-badge.idle {{ background: rgba(100, 116, 139, 0.22); color: #cbd5e1; }}
.status-badge.fresh {{ background: rgba(71, 85, 105, 0.22); color: #94a3b8; }}
.pulse-dot {{
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--work);
  animation: pulse 1.3s ease-in-out infinite;
}}
@keyframes pulse {{
  0%, 100% {{ opacity: 1; transform: scale(1); }}
  50% {{ opacity: 0.35; transform: scale(0.75); }}
}}
.card-title {{
  font-weight: 600;
  font-size: 14px;
  word-break: break-word;
}}
.wait-banner {{
  background: linear-gradient(90deg, rgba(245, 158, 11, 0.2), rgba(239, 68, 68, 0.18));
  border-bottom: 1px solid rgba(245, 158, 11, 0.45);
  padding: 8px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-family: var(--mono);
  font-size: 12px;
  color: #fde68a;
}}
.wait-actions {{ display: flex; gap: 6px; }}
pre.tail {{
  margin: 0;
  padding: 10px 12px;
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.42;
  color: #cdd9e5;
  background: #090d12;
  min-height: 130px;
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  flex: 1 1 auto;
}}
form.send-row {{
  display: flex;
  gap: 6px;
  padding: 10px 12px;
  border-top: 1px solid var(--border);
  background: var(--surface-2);
  flex-wrap: wrap;
}}
form.send-row input {{
  flex: 1 1 160px;
  min-width: 0;
  background: var(--bg);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 10px;
  font-family: var(--mono);
  font-size: 12px;
}}
.empty-state {{
  grid-column: 1 / -1;
  text-align: center;
  padding: 40px 16px;
  color: var(--muted);
  font-family: var(--mono);
  border: 1px dashed var(--border);
  border-radius: 12px;
}}
#toast {{
  position: fixed;
  right: 16px;
  bottom: 16px;
  background: var(--surface-2);
  border: 1px solid var(--border);
  color: var(--text);
  font-family: var(--mono);
  font-size: 12px;
  padding: 8px 12px;
  border-radius: 8px;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.18s ease;
}}
#toast.show {{ opacity: 1; }}
</style>
</head>
<body>
<header class="toolbar">
  <div class="brand">
    <span>panemog · <span id="session-name">{escaped_session}</span></span>
    <span id="conn-pill" class="conn-pill">connecting</span>
  </div>
  <div id="counts" class="counts"></div>
  <div class="toolbar-actions">
    <button type="button" id="btn-balance">Balance</button>
    <button type="button" id="btn-redact">Redact: OFF</button>
    <button type="button" id="btn-sound">Sound: OFF</button>
    <button type="button" id="btn-refresh">Refresh</button>
  </div>
</header>
<div id="auth-bar" class="auth-bar">
  <span>Token required:</span>
  <input id="auth-token-input" type="password" placeholder="Paste mog serve token...">
  <button type="button" id="btn-auth-save">Unlock</button>
</div>
<main id="grid" class="grid"></main>
<div id="toast"></div>
<script>
(() => {{
  const SESSION = {js_session};
  const SEED_TOKEN = {js_seed_token};
  const params = new URLSearchParams(window.location.search);
  let authToken = params.get("token") || SEED_TOKEN || sessionStorage.getItem("panemog_token") || "";
  if (authToken) {{
    try {{ sessionStorage.setItem("panemog_token", authToken); }} catch (_) {{}}
  }}

  const gridEl = document.getElementById("grid");
  const countsEl = document.getElementById("counts");
  const connPill = document.getElementById("conn-pill");
  const authBar = document.getElementById("auth-bar");
  const authInput = document.getElementById("auth-token-input");
  const btnRedact = document.getElementById("btn-redact");
  const btnSound = document.getElementById("btn-sound");
  const toastEl = document.getElementById("toast");

  let es = null;
  let toastTimer = null;
  const draftByPane = Object.create(null);

  function showToast(msg) {{
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2200);
  }}

  function setConnState(mode, label) {{
    connPill.className = "conn-pill " + mode;
    connPill.textContent = label;
  }}

  function authHeaders() {{
    const h = {{"Content-Type": "application/json"}};
    if (authToken) h["Authorization"] = "Bearer " + authToken;
    return h;
  }}

  function apiUrl(path) {{
    if (!authToken) return path;
    const sep = path.includes("?") ? "&" : "?";
    return path + sep + "token=" + encodeURIComponent(authToken);
  }}

  async function postJson(path, body) {{
    const res = await fetch(path, {{
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(body || {{}}),
    }});
    if (res.status === 401) {{
      authBar.classList.add("visible");
      setConnState("locked", "auth required");
      throw new Error("Unauthorized");
    }}
    const data = await res.json();
    if (!res.ok || !data.ok) {{
      throw new Error(data.error || data.message || ("HTTP " + res.status));
    }}
    return data;
  }}

  function renderCounts(counts) {{
    countsEl.replaceChildren();
    const items = [
      ["waiting", "WAIT " + (counts.waiting || 0)],
      ["working", "WORK " + (counts.working || 0)],
      ["done", "DONE " + (counts.done || 0)],
      ["idle", "IDLE " + (counts.idle || 0)],
      ["fresh", "FRESH " + (counts.fresh || 0)],
    ];
    for (const [cls, label] of items) {{
      const chip = document.createElement("span");
      chip.className = "count-chip " + cls;
      chip.textContent = label;
      countsEl.appendChild(chip);
    }}
  }}

  function cardClassFor(pane) {{
    if (pane.status === "waiting") return "status-waiting";
    if (pane.is_done) return "status-done";
    if (pane.status === "working") return "status-working";
    if (pane.status === "fresh") return "status-fresh";
    return "status-idle";
  }}

  function badgeClassFor(pane) {{
    if (pane.status === "waiting") return "waiting";
    if (pane.is_done) return "done";
    if (pane.status === "working") return "working";
    if (pane.status === "fresh") return "fresh";
    return "idle";
  }}

  function renderSnapshot(snap) {{
    authBar.classList.remove("visible");
    if (snap.session) {{
      document.getElementById("session-name").textContent = snap.session;
    }}
    renderCounts(snap.counts || {{}});
    btnRedact.textContent = "Redact: " + (snap.redacted ? "ON" : "OFF");
    btnRedact.classList.toggle("active", Boolean(snap.redacted));
    btnSound.textContent = "Sound: " + (snap.sound_enabled ? "ON" : "OFF");
    btnSound.classList.toggle("active", Boolean(snap.sound_enabled));

    const panes = Array.isArray(snap.panes) ? snap.panes : [];
    gridEl.replaceChildren();
    if (!panes.length) {{
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = snap.error ? ("No panes: " + snap.error) : "No live panes found in session.";
      gridEl.appendChild(empty);
      return;
    }}

    for (const pane of panes) {{
      const card = document.createElement("section");
      card.className = "card " + cardClassFor(pane);

      const head = document.createElement("div");
      head.className = "card-head";

      const meta = document.createElement("div");
      meta.className = "card-meta";

      const leftBadges = document.createElement("div");
      leftBadges.className = "badge-row";

      const badge = document.createElement("span");
      badge.className = "status-badge " + badgeClassFor(pane);
      if (pane.status === "working") {{
        const dot = document.createElement("span");
        dot.className = "pulse-dot";
        badge.appendChild(dot);
      }}
      const labelTxt = pane.is_done ? "done" : (pane.status || "-");
      badge.appendChild(document.createTextNode(labelTxt));
      leftBadges.appendChild(badge);

      const slotTag = document.createElement("span");
      slotTag.textContent = "#" + (pane.slot || pane.pane_id) + " · " + (pane.agent || "-") + " · p" + pane.pane_id;
      leftBadges.appendChild(slotTag);
      if (pane.is_focused) {{
        const foc = document.createElement("span");
        foc.textContent = "[focused]";
        leftBadges.appendChild(foc);
      }}
      if (pane.stalled) {{
        const stall = document.createElement("span");
        stall.textContent = "⏳";
        leftBadges.appendChild(stall);
      }}

      const ageEl = document.createElement("span");
      ageEl.textContent = pane.age || "-";
      meta.appendChild(leftBadges);
      meta.appendChild(ageEl);
      head.appendChild(meta);

      const titleEl = document.createElement("div");
      titleEl.className = "card-title";
      titleEl.textContent = pane.title || "(untitled)";
      head.appendChild(titleEl);
      card.appendChild(head);

      if (pane.status === "waiting") {{
        const banner = document.createElement("div");
        banner.className = "wait-banner";
        const bannerLabel = document.createElement("span");
        bannerLabel.textContent = "Waiting for confirmation";
        const waitActions = document.createElement("div");
        waitActions.className = "wait-actions";

        const approveBtn = document.createElement("button");
        approveBtn.type = "button";
        approveBtn.className = "approve";
        approveBtn.textContent = "Approve (y)";
        approveBtn.addEventListener("click", async () => {{
          try {{
            await postJson("/api/pane/" + encodeURIComponent(pane.pane_id) + "/send", {{text: "y", enter: true}});
            showToast("Approved pane " + pane.pane_id);
            fetchState();
          }} catch (err) {{
            showToast("Approve failed: " + err.message);
          }}
        }});

        const rejectBtn = document.createElement("button");
        rejectBtn.type = "button";
        rejectBtn.className = "reject";
        rejectBtn.textContent = "Reject (n)";
        rejectBtn.addEventListener("click", async () => {{
          try {{
            await postJson("/api/pane/" + encodeURIComponent(pane.pane_id) + "/send", {{text: "n", enter: true}});
            showToast("Rejected pane " + pane.pane_id);
            fetchState();
          }} catch (err) {{
            showToast("Reject failed: " + err.message);
          }}
        }});

        waitActions.appendChild(approveBtn);
        waitActions.appendChild(rejectBtn);
        banner.appendChild(bannerLabel);
        banner.appendChild(waitActions);
        card.appendChild(banner);
      }}

      const pre = document.createElement("pre");
      pre.className = "tail";
      pre.textContent = pane.tail || "(no output)";
      card.appendChild(pre);

      const form = document.createElement("form");
      form.className = "send-row";

      const input = document.createElement("input");
      input.type = "text";
      input.placeholder = "Send prompt to pane " + pane.pane_id + "...";
      input.value = draftByPane[pane.pane_id] || "";
      input.addEventListener("input", () => {{ draftByPane[pane.pane_id] = input.value; }});

      const sendBtn = document.createElement("button");
      sendBtn.type = "submit";
      sendBtn.textContent = "Send";

      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "clear-btn";
      clearBtn.textContent = "/clear";
      clearBtn.addEventListener("click", async () => {{
        try {{
          await postJson("/api/pane/" + encodeURIComponent(pane.pane_id) + "/clear", {{}});
          showToast("Cleared pane " + pane.pane_id);
          fetchState();
        }} catch (err) {{
          showToast("Clear failed: " + err.message);
        }}
      }});

      const focusBtn = document.createElement("button");
      focusBtn.type = "button";
      focusBtn.textContent = "Focus";
      focusBtn.addEventListener("click", async () => {{
        try {{
          await postJson("/api/pane/" + encodeURIComponent(pane.pane_id) + "/focus", {{}});
          showToast("Focused pane " + pane.pane_id);
          fetchState();
        }} catch (err) {{
          showToast("Focus failed: " + err.message);
        }}
      }});

      form.addEventListener("submit", async (e) => {{
        e.preventDefault();
        const text = input.value;
        if (!text) return;
        try {{
          await postJson("/api/pane/" + encodeURIComponent(pane.pane_id) + "/send", {{text, enter: true}});
          draftByPane[pane.pane_id] = "";
          input.value = "";
          showToast("Sent to pane " + pane.pane_id);
          fetchState();
        }} catch (err) {{
          showToast("Send failed: " + err.message);
        }}
      }});

      form.appendChild(input);
      form.appendChild(sendBtn);
      form.appendChild(clearBtn);
      form.appendChild(focusBtn);
      card.appendChild(form);
      gridEl.appendChild(card);
    }}
  }}

  async function fetchState() {{
    try {{
      const res = await fetch("/api/state", {{headers: authHeaders()}});
      if (res.status === 401) {{
        authBar.classList.add("visible");
        setConnState("locked", "auth required");
        return;
      }}
      if (!res.ok) return;
      const snap = await res.json();
      renderSnapshot(snap);
    }} catch (_) {{}}
  }}

  function connectEvents() {{
    if (es) {{
      es.close();
      es = null;
    }}
    if (typeof EventSource === "undefined") {{
      setConnState("poll", "polling");
      return;
    }}
    es = new EventSource(apiUrl("/api/events"));
    es.onopen = () => setConnState("live", "live sse");
    es.onmessage = (evt) => {{
      setConnState("live", "live sse");
      try {{
        renderSnapshot(JSON.parse(evt.data));
      }} catch (_) {{}}
    }};
    es.onerror = () => {{
      setConnState("poll", "reconnecting");
    }};
  }}

  document.getElementById("btn-balance").addEventListener("click", async () => {{
    try {{
      const res = await postJson("/api/action", {{action: "balance"}});
      showToast(res.message || "Balanced grid");
      fetchState();
    }} catch (err) {{
      showToast("Balance failed: " + err.message);
    }}
  }});

  btnRedact.addEventListener("click", async () => {{
    try {{
      const res = await postJson("/api/action", {{action: "redact_toggle"}});
      showToast("Redact " + (res.redacted ? "ON" : "OFF"));
      fetchState();
    }} catch (err) {{
      showToast("Redact toggle failed: " + err.message);
    }}
  }});

  btnSound.addEventListener("click", async () => {{
    try {{
      const res = await postJson("/api/action", {{action: "sound_toggle"}});
      showToast("Sound " + (res.persisted ? "ON" : "OFF"));
      fetchState();
    }} catch (err) {{
      showToast("Sound toggle failed: " + err.message);
    }}
  }});

  document.getElementById("btn-refresh").addEventListener("click", fetchState);

  document.getElementById("btn-auth-save").addEventListener("click", () => {{
    authToken = authInput.value.trim();
    try {{ sessionStorage.setItem("panemog_token", authToken); }} catch (_) {{}}
    fetchState();
    connectEvents();
  }});

  fetchState();
  connectEvents();
  setInterval(fetchState, 3000);
}})();
</script>
</body>
</html>
"""


def build_cockpit_url(host: str, port: int, token: str | None) -> str:
    """Build a clickable HTTP cockpit URL, including ``?token=`` when auth is active."""
    display_host = DEFAULT_HOST if host in ("0.0.0.0", "::", "") else host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    url = f"http://{display_host}:{int(port)}/"
    if token:
        url += f"?token={urllib.parse.quote(token, safe='')}"
    return url


class CockpitRequestHandler(BaseHTTPRequestHandler):
    """HTTP + SSE handler for the panemog web cockpit."""

    protocol_version = "HTTP/1.1"
    server: CockpitServer

    def log_message(self, format: str, *args: Any) -> None:
        # Avoid spamming stdout/stderr during interactive CLI or unit tests.
        _ = format, args

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _send_html(
        self,
        status_code: int,
        document: str,
        *,
        cookie_token: str | None = None,
    ) -> None:
        body = document.encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            if cookie_token and not any(ch in cookie_token for ch in "\r\n;"):
                self.send_header(
                    "Set-Cookie",
                    f"{_COOKIE_NAME}={cookie_token}; Path=/; HttpOnly; SameSite=Lax",
                )
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _require_auth(self, query_string: str) -> bool:
        if verify_bearer_token(self.headers, query_string, self.server.token):
            return True
        self._send_json(
            HTTPStatus.UNAUTHORIZED,
            {"ok": False, "error": "Unauthorized"},
            extra_headers={"WWW-Authenticate": "Bearer"},
        )
        return False

    def _read_bounded_json(self) -> tuple[dict[str, Any] | None, tuple[int, str] | None]:
        transfer_enc = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if transfer_enc and transfer_enc != "identity":
            return None, (400, "Unsupported Transfer-Encoding")

        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len.strip() == "":
            return {}, None
        try:
            length = int(raw_len.strip())
        except ValueError:
            return None, (400, "Invalid Content-Length header")
        if length < 0:
            return None, (400, "Negative Content-Length header")
        if length > MAX_BODY_BYTES:
            return None, (400, f"Request body exceeds {MAX_BODY_BYTES} byte limit")
        if length == 0:
            return {}, None

        raw_bytes = self.rfile.read(length)
        if len(raw_bytes) != length:
            return None, (400, "Incomplete request body")
        if not raw_bytes.strip():
            return {}, None

        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, (400, "Invalid JSON payload")
        if not isinstance(parsed, dict):
            return None, (400, "JSON payload must be an object")
        return parsed, None

    def _stream_sse(self) -> None:
        self.close_connection = True
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

        last_payload: str | None = None
        while not self.server.stop_event.is_set():
            snap = build_cockpit_snapshot(
                self.server.session,
                self.server.cfg,
                lines=self.server.peek_lines,
            )
            serialized = json.dumps(snap, sort_keys=True, ensure_ascii=False)
            try:
                if serialized != last_payload:
                    chunk = f"data: {serialized}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    last_payload = serialized
                else:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
                ValueError,
            ):
                break

            if self.server.stop_event.wait(self.server.interval):
                break

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = parsed.query

        if path == "/":
            valid_url_token: str | None = None
            if self.server.token:
                for cand in _extract_query_tokens(query):
                    if _constant_time_eq(cand, self.server.token):
                        valid_url_token = cand
                        break
            doc = render_cockpit_html(
                self.server.session,
                token_in_url=bool(valid_url_token or not self.server.token),
            )
            self._send_html(HTTPStatus.OK, doc, cookie_token=valid_url_token)
            return

        if path == "/healthz":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path == "/api/state":
            if not self._require_auth(query):
                return
            snap = build_cockpit_snapshot(
                self.server.session,
                self.server.cfg,
                lines=self.server.peek_lines,
            )
            self._send_json(HTTPStatus.OK, snap)
            return

        if path == "/api/events":
            if not self._require_auth(query):
                return
            self._stream_sse()
            return

        if path.startswith("/api/"):
            if not self._require_auth(query):
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = parsed.query

        if not path.startswith("/api/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return

        if not self._require_auth(query):
            return

        if path == "/api/action":
            body, err = self._read_bounded_json()
            if err is not None:
                self._send_json(err[0], {"ok": False, "error": err[1]})
                return
            status_code, result = execute_cockpit_action(
                self.server.session,
                self.server.cfg,
                "action",
                payload=body,
                config_override=self.server.config_path,
            )
            self._send_json(status_code, result)
            return

        if path.startswith("/api/pane/"):
            rest = path[len("/api/pane/") :]
            parts = rest.split("/")
            if len(parts) == 2 and parts[1] in ("send", "clear", "focus"):
                pane_id = parts[0]
                op = parts[1]
                body, err = self._read_bounded_json()
                if err is not None:
                    self._send_json(err[0], {"ok": False, "error": err[1]})
                    return
                status_code, result = execute_cockpit_action(
                    self.server.session,
                    self.server.cfg,
                    op,
                    pane_id=pane_id,
                    payload=body,
                    config_override=self.server.config_path,
                )
                self._send_json(status_code, result)
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})


class CockpitServer(ThreadingHTTPServer):
    """Threaded HTTP + SSE server backing the panemog companion web cockpit."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        session: str,
        cfg: dict[str, Any],
        token: str | None,
        interval: float = DEFAULT_INTERVAL,
        peek_lines: int = DEFAULT_PEEK_LINES,
        config_path: str | None = None,
    ) -> None:
        host = server_address[0]
        try:
            if host and ipaddress.ip_address(host).version == 6:
                self.address_family = socket.AF_INET6
        except ValueError:
            pass

        self.session = session
        self.cfg = cfg
        self.token = token
        self.interval = max(0.05, float(interval))
        self.peek_lines = max(1, int(peek_lines))
        self.config_path = config_path
        self.stop_event = threading.Event()
        super().__init__(server_address, CockpitRequestHandler)

    @property
    def bind_host(self) -> str:
        return str(self.server_address[0])

    @property
    def bind_port(self) -> int:
        return int(self.server_address[1])

    @property
    def cockpit_url(self) -> str:
        return build_cockpit_url(self.bind_host, self.bind_port, self.token)

    def shutdown(self) -> None:
        """Signal active SSE streams to stop before shutting down the server loop."""
        self.stop_event.set()
        super().shutdown()


def create_cockpit_server(
    session: str,
    cfg: dict[str, Any],
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    token: str | None = None,
    no_auth: bool = False,
    interval: float = DEFAULT_INTERVAL,
    peek_lines: int = DEFAULT_PEEK_LINES,
    config_path: str | None = None,
) -> CockpitServer:
    """Create and bind a configured :class:`CockpitServer` instance."""
    effective_token: str | None
    if no_auth:
        effective_token = None
    elif token is not None and str(token).strip():
        effective_token = str(token).strip()
    else:
        effective_token = generate_serve_token()

    return CockpitServer(
        (host or DEFAULT_HOST, int(port)),
        session=session,
        cfg=cfg,
        token=effective_token,
        interval=interval,
        peek_lines=peek_lines,
        config_path=config_path,
    )


def _resolve_bind_host(
    raw_host: str | None,
    *,
    tailscale: bool,
) -> tuple[str, str | None]:
    clean_host = str(raw_host).strip() if raw_host else ""
    if tailscale and (not clean_host or clean_host == DEFAULT_HOST):
        ts_ip = detect_tailscale_ip()
        if ts_ip:
            return ts_ip, ts_ip
        return DEFAULT_HOST, None
    return clean_host or DEFAULT_HOST, None


def configure_serve_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Register CLI flags for ``mog serve`` on ``parser``."""
    parser.add_argument(
        "--host",
        default=None,
        help=f"Bind address (default: {DEFAULT_HOST}; overridden by --tailscale)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"TCP listen port (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--tailscale",
        action="store_true",
        help="Bind to this host's detected Tailscale IPv4 address (fallback 127.0.0.1)",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Explicit bearer token (default: random token generated on startup)",
    )
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable bearer token authentication (not recommended outside localhost)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL,
        help=f"SSE push interval in seconds (default: {DEFAULT_INTERVAL})",
    )
    parser.add_argument(
        "--lines",
        type=int,
        default=DEFAULT_PEEK_LINES,
        help=f"Scrollback lines per pane preview (default: {DEFAULT_PEEK_LINES})",
    )
    parser.add_argument(
        "-s",
        "--session",
        default=None,
        help="Zellij session name (defaults to $ZELLIJ_SESSION_NAME or config)",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to panemog TOML config file",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print resolved cockpit URL and JSON configuration summary without serving",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output JSON (with --dry-run)",
    )
    return parser


def cmd_serve(args: argparse.Namespace) -> int:
    """CLI handler for ``mog serve``."""
    cfg_path = getattr(args, "config", None)
    cfg = load_config(cfg_path)
    session = (
        str(getattr(args, "session", "") or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )

    raw_port = getattr(args, "port", DEFAULT_PORT)
    try:
        port = int(DEFAULT_PORT if raw_port is None else raw_port)
    except (TypeError, ValueError):
        print(f"Error: invalid --port {raw_port!r}", file=sys.stderr)
        return 2
    if port < 0 or port > 65535:
        print(f"Error: --port must be between 0 and 65535 (got {port})", file=sys.stderr)
        return 2

    raw_interval = getattr(args, "interval", DEFAULT_INTERVAL)
    try:
        interval = float(DEFAULT_INTERVAL if raw_interval is None else raw_interval)
    except (TypeError, ValueError):
        print(f"Error: invalid --interval {raw_interval!r}", file=sys.stderr)
        return 2
    if not math.isfinite(interval) or interval <= 0:
        print(f"Error: --interval must be > 0 (got {interval})", file=sys.stderr)
        return 2

    raw_lines = getattr(args, "lines", None)
    if raw_lines is None:
        raw_lines = getattr(args, "peek_lines", DEFAULT_PEEK_LINES)
    try:
        peek_lines = int(DEFAULT_PEEK_LINES if raw_lines is None else raw_lines)
    except (TypeError, ValueError):
        print(f"Error: invalid --lines {raw_lines!r}", file=sys.stderr)
        return 2
    if peek_lines < 1:
        print(f"Error: --lines must be >= 1 (got {peek_lines})", file=sys.stderr)
        return 2

    tailscale = bool(getattr(args, "tailscale", False))
    no_auth = bool(getattr(args, "no_auth", False))
    raw_token = getattr(args, "token", None)
    bind_host, ts_ip = _resolve_bind_host(getattr(args, "host", None), tailscale=tailscale)

    if tailscale and ts_ip is None:
        print(
            "Warning: Tailscale IPv4 not detected; falling back to 127.0.0.1.",
            file=sys.stderr,
        )

    if bool(getattr(args, "dry_run", False)):
        if no_auth:
            effective_token: str | None = None
        elif raw_token is not None and str(raw_token).strip():
            effective_token = str(raw_token).strip()
        else:
            effective_token = generate_serve_token()

        summary = {
            "ok": True,
            "dry_run": True,
            "session": session,
            "host": bind_host,
            "port": port,
            "tailscale": tailscale,
            "tailscale_ip": ts_ip,
            "auth": not no_auth,
            "interval": interval,
            "lines": peek_lines,
            "url": build_cockpit_url(bind_host, port, effective_token),
        }
        print(json.dumps(summary, indent=2))
        return 0

    try:
        server = create_cockpit_server(
            session,
            cfg,
            host=bind_host,
            port=port,
            token=raw_token,
            no_auth=no_auth,
            interval=interval,
            peek_lines=peek_lines,
            config_path=cfg_path,
        )
    except OSError as exc:
        print(f"Error starting web cockpit on {bind_host}:{port}: {exc}", file=sys.stderr)
        return 1

    print(
        f"panemog web cockpit serving session {session!r} at {server.cockpit_url}",
        flush=True,
    )
    if no_auth:
        print("Warning: --no-auth enabled; cockpit endpoints are unauthenticated.", file=sys.stderr)

    prev_sigterm: Any = None
    installed_sigterm = False
    if threading.current_thread() is threading.main_thread():
        def _handle_sigterm(_signum: int, _frame: Any) -> None:
            server.stop_event.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

        prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_sigterm)
        installed_sigterm = True

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        if installed_sigterm:
            signal.signal(signal.SIGTERM, prev_sigterm)
        server.stop_event.set()
        server.server_close()

    return 0
