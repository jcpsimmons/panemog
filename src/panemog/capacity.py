"""How much of each agent's subscription is used up, read from the CLIs themselves.

None of these reads costs a model call: ``claude -p /usage`` and ``agy usage`` print the
plan limits, and Codex logs them in every session file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from panemog.state import state_dir

CACHE_SECONDS = 300
_CLAUDE_RE = re.compile(r"^Current (?:session|week \(all models\)): (\d+)% used(?:.*?resets (.+))?$", re.M)


def _run(cmd: list[str]) -> str:
    env = {**os.environ, "PANEMOG_CHILD": "1"}
    env.pop("ZELLIJ_PANE_ID", None)
    try:
        return subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=15, env=env, cwd=Path.home(),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _fullest(limits: list[tuple[float, str]]) -> dict[str, Any] | None:
    if not limits:
        return None
    used, resets = max(limits, key=lambda x: x[0])
    return {"used": used, "resets": resets}


def parse_claude(text: str) -> dict[str, Any] | None:
    return _fullest([(float(m[1]), (m[2] or "").split(" (")[0].strip()) for m in _CLAUDE_RE.finditer(text)])


def _when(epoch: float) -> str:
    return time.strftime("%b %d at %H:%M", time.localtime(epoch))


def parse_agy(text: str) -> dict[str, Any] | None:
    """agy lists each model family; its own Gemini models are the ones it runs by default."""
    limits = []
    for line in text.splitlines():
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) < 3 or not cols[0].startswith("Gemini") or not cols[2].endswith("%"):
            continue
        try:
            left = float(cols[2][:-1])
        except ValueError:
            continue
        resets = ""
        if len(cols) > 3 and cols[3]:
            try:
                from datetime import datetime

                resets = _when(datetime.fromisoformat(cols[3].replace("Z", "+00:00")).timestamp())
            except ValueError:
                pass
        limits.append((100.0 - left, resets))
    return _fullest(limits)


def parse_codex(lines: list[bytes], now: float) -> dict[str, Any] | None:
    """The newest ``rate_limits`` record in a rollout file."""
    for raw in reversed(lines):
        if b'"rate_limits":{' not in raw:
            continue
        try:
            info = (json.loads(raw).get("payload") or {}).get("rate_limits") or {}
        except (ValueError, AttributeError):
            continue
        limits = []
        for key in ("primary", "secondary"):
            win = info.get(key)
            if isinstance(win, dict) and win.get("used_percent") is not None:
                resets = float(win.get("resets_at") or 0)
                used = 0.0 if resets and resets < now else float(win["used_percent"])
                limits.append((used, _when(resets) if resets else ""))
        if limits:
            return _fullest(limits)
    return None


def _read_codex() -> dict[str, Any] | None:
    from panemog.yoink import _codex_db, _query

    rows = _query(_codex_db(), "SELECT rollout_path FROM threads ORDER BY updated_at DESC LIMIT 8", ())
    for row in rows:
        try:
            with open(row["rollout_path"], "rb") as f:
                f.seek(max(0, os.path.getsize(row["rollout_path"]) - 1_000_000))
                found = parse_codex(f.read().splitlines(), time.time())
        except OSError:
            continue
        if found:
            return found
    return None


_READERS = {
    "claude": lambda: parse_claude(
        _run(["claude", "--safe-mode", "--no-session-persistence", "-p", "/usage"])
    ),
    "agy": lambda: parse_agy(_run(["agy", "usage"])),
    "codex": _read_codex,
}

PLAN_AGENTS = tuple(_READERS)


def plan_usage(agents: list[str], *, max_age: float = CACHE_SECONDS) -> dict[str, dict[str, Any]]:
    """``{agent: {"used": percent, "resets": text}}``; agents we can't read are left out."""
    path = state_dir() / "capacity.json"
    now = time.time()
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if not isinstance(cache, dict):
        cache = {}
    wanted = [a for a in dict.fromkeys(agents) if a in _READERS]
    stale = [a for a in wanted if now - float((cache.get(a) or {}).get("at") or 0) > max_age]
    if stale:
        with ThreadPoolExecutor(max_workers=len(stale)) as pool:
            for agent, found in zip(stale, pool.map(lambda a: _READERS[a](), stale)):
                cache[agent] = {**(found or {}), "at": now}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(cache), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass
    return {a: cache[a] for a in wanted if "used" in cache.get(a, {})}


def describe(agent: str, usage: dict[str, Any]) -> str:
    resets = f", resets {usage['resets']}" if usage.get("resets") else ""
    return f"{agent} plan {usage['used']:.0f}% used{resets}"
