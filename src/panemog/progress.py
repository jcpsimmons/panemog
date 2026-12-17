"""Live progress in the pane title from the agent's own progress line.

Agents post a line like ``████████████░░░░░░░░ 60%  ETA ~2m  ·  3m elapsed`` on long
tasks. Hooks read the newest one from the transcript tail and the pane title shows a
compact copy (``▰▰▰▱▱ 60% ~2m``) while the pane is working. Stdlib only; it runs in
the hook hot path, so it reads at most the last 256 KB of the transcript.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

TAIL_BYTES = 256 * 1024
STALE_AFTER = 15 * 60  # seconds without a fresh line before the bar is hidden
MINI_CELLS = 5

_BAR = r"[█░▓▒■□▰▱]{4,}"
PROGRESS_RE = re.compile(
    rf"(?P<bar>{_BAR})\s*"
    r"(?:(?P<pct>\d{1,3})\s*%)?\s*"
    r"(?:ETA\s*(?P<eta>~?\s*[0-9][0-9.]*\s*(?:s|sec|m|min|h|hr)s?\b|unknown|\?))?",
    re.IGNORECASE,
)


def parse_progress(text: str) -> dict[str, Any] | None:
    """Return {"pct": int|None, "eta": str|None} for the last progress line in text."""
    found = None
    for match in PROGRESS_RE.finditer(text or ""):
        bar = match.group("bar")
        if "█" not in bar and "▰" not in bar and "▓" not in bar and "■" not in bar:
            if match.group("pct") is None and match.group("eta") is None:
                continue
        found = match
    if not found:
        return None
    pct = found.group("pct")
    eta = (found.group("eta") or "").replace(" ", "")
    if eta.lower() in ("unknown", "?"):
        eta = ""
    eta = re.sub(r"(?i)(mins?|minutes?)$", "m", eta)
    eta = re.sub(r"(?i)(secs?|seconds?)$", "s", eta)
    eta = re.sub(r"(?i)(hrs?|hours?)$", "h", eta)
    if eta and not eta.startswith("~"):
        eta = "~" + eta
    if pct is None and not eta:
        return None
    value = min(100, int(pct)) if pct is not None else None
    return {"pct": value, "eta": eta or None}


def _entry_message(entry: dict[str, Any]) -> tuple[str, Any]:
    """(role, content) for Claude, Codex rollout and Antigravity transcript lines."""
    msg = entry
    for key in ("message", "payload"):
        if isinstance(entry.get(key), dict):
            msg = entry[key]
            break
    role = str(msg.get("role") or entry.get("role") or entry.get("type") or "").lower()
    if msg.get("type") == "agent_message":
        role = "assistant"
    content = msg.get("content")
    if content is None:
        content = msg.get("message") if isinstance(msg.get("message"), str) else msg.get("text")
    return role, content


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    out = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and item.get("type") in ("text", "output_text", "input_text", None):
                txt = item.get("text")
                if isinstance(txt, str):
                    out.append(txt)
    return out


def _is_real_user_prompt(content: Any) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            isinstance(i, dict) and i.get("type") in ("text", "input_text") and str(i.get("text") or "").strip()
            for i in content
        ) and not any(isinstance(i, dict) and i.get("type") == "tool_result" for i in content)
    return False


def latest_from_transcript(path: str | Path) -> dict[str, Any] | None:
    """Newest progress line in the current turn (stops at the last real user prompt)."""
    p = Path(path).expanduser()
    try:
        with p.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    lines = raw.splitlines()
    if size > TAIL_BYTES and lines:
        lines = lines[1:]  # first line is probably cut
    for line in reversed(lines):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        role, content = _entry_message(entry)
        if role in ("assistant", "model", "planner_response"):
            for text in reversed(_texts(content)):
                found = parse_progress(text)
                if found:
                    return found
        elif role == "user" and _is_real_user_prompt(content):
            return None
    return None


def update_state(state: dict[str, Any], transcript_path: str, now: float | None = None) -> bool:
    """Refresh state["progress"] from the transcript. True when the shown value changed."""
    if not transcript_path:
        return False
    now = time.time() if now is None else now
    found = latest_from_transcript(transcript_path)
    old = state.get("progress") if isinstance(state.get("progress"), dict) else None
    if not found:
        return False
    if old and old.get("pct") == found["pct"] and old.get("eta") == found["eta"]:
        return False
    state["progress"] = {**found, "ts": now}
    return True


def clear(state: dict[str, Any]) -> bool:
    return state.pop("progress", None) is not None


def suffix(state: dict[str, Any] | None, now: float | None = None) -> str:
    """Compact title suffix like '▰▰▰▱▱ 60% ~2m', or '' when there is nothing fresh."""
    if not state:
        return ""
    prog = state.get("progress")
    if not isinstance(prog, dict):
        return ""
    now = time.time() if now is None else now
    if now - float(prog.get("ts") or 0) > STALE_AFTER:
        return ""
    pct = prog.get("pct")
    eta = prog.get("eta") or ""
    parts = []
    if pct is not None:
        filled = round(int(pct) / 100 * MINI_CELLS)
        parts.append("▰" * filled + "▱" * (MINI_CELLS - filled))
        parts.append(f"{int(pct)}%")
    if eta:
        parts.append(eta)
    return " ".join(parts)
