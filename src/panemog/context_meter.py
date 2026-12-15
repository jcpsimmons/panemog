"""Read-only context-window meter and idle heat-aging helpers (`mog context`)."""

from __future__ import annotations

import glob
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from panemog.config import load_config
from panemog.layout import parse_terminal_command
from panemog.state import list_pane_states, normalize_pane_id
from panemog.timing import format_elapsed, status_age_seconds
from panemog.zellij import is_grid_pane, list_panes

DEFAULT_CONTEXT_WINDOW = 200_000
CONTEXT_WARN_THRESHOLD_PCT = 80.0
DEFAULT_HEAT_THRESHOLDS: dict[str, float] = {
    "warm": 300.0,
    "stale": 900.0,
    "cold": 1800.0,
}

# Ordered from most specific to most general substring so 1M / specialized
# variants match before family-wide defaults.
DEFAULT_MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    "[1m]": 1_000_000,
    "-1m": 1_000_000,
    "gemini-2.5": 1_000_000,
    "gemini-2.0": 1_000_000,
    "gemini-1.5": 1_000_000,
    "gemini-3": 1_000_000,
    "gemini-4": 1_000_000,
    "gemini": 1_000_000,
    "gpt-4.1": 1_000_000,
    "gpt-4o": 128_000,
    "gpt-5": 200_000,
    "codex": 200_000,
    "o3": 200_000,
    "o4": 200_000,
    "claude-opus": 200_000,
    "claude-sonnet": 200_000,
    "claude-haiku": 200_000,
    "claude-3": 200_000,
    "claude": 200_000,
}

_CLAUDE_AGENTS = frozenset({"claude", "cc", "claude-code"})
_CODEX_AGENTS = frozenset({"codex", "cdx"})
_AGY_AGENTS = frozenset({"agy", "antigravity", "gemini"})
_ESCALATING_STATUSES = frozenset({"idle", "done"})
_NON_ALNUM_DASH_RE = re.compile(r"[^a-zA-Z0-9-]")
_TOKEN_HINT_KEYS = frozenset(
    {
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "total_tokens",
        "cached_input_tokens",
    }
)

__all__ = [
    "CONTEXT_WARN_THRESHOLD_PCT",
    "DEFAULT_CONTEXT_WINDOW",
    "DEFAULT_HEAT_THRESHOLDS",
    "DEFAULT_MODEL_CONTEXT_WINDOWS",
    "cmd_context",
    "collect_context_rows",
    "find_session_log",
    "format_context_badge",
    "heat_tier",
    "read_context_metrics",
]


def _normalize_agent(agent: str | None) -> str:
    norm = str(agent or "").strip().lower()
    if norm in _CLAUDE_AGENTS:
        return "claude"
    if norm in _CODEX_AGENTS:
        return "codex"
    if norm in _AGY_AGENTS:
        return "agy"
    return norm


def _safe_session_id(session_id: str | None) -> str:
    sid = str(session_id or "").strip()
    if not sid or "/" in sid or "\\" in sid or sid in (".", ".."):
        return ""
    return sid


def _cwd_variants(cwd: str | None) -> list[str]:
    raw = str(cwd or "").strip()
    if not raw:
        return []
    expanded = Path(raw).expanduser()
    norm = os.path.normpath(os.path.abspath(expanded))
    variants = [norm]
    try:
        resolved = os.path.normpath(str(expanded.resolve()))
        if resolved not in variants:
            variants.append(resolved)
    except OSError:
        pass
    return variants


def _paths_match(a: str | None, b: str | None) -> bool:
    va = _cwd_variants(a)
    vb = _cwd_variants(b)
    if not va or not vb:
        return False
    return bool(set(va) & set(vb))


def _claude_projects_dir() -> Path:
    env = os.environ.get("PANEMOG_CLAUDE_PROJECTS_DIR", "").strip()
    return Path(env).expanduser() if env else (Path.home() / ".claude" / "projects")


def _codex_sessions_dir() -> Path:
    env = os.environ.get("PANEMOG_CODEX_SESSIONS_DIR", "").strip()
    return Path(env).expanduser() if env else (Path.home() / ".codex" / "sessions")


def _agy_dir() -> Path:
    env = os.environ.get("PANEMOG_AGY_DIR", "").strip()
    return Path(env).expanduser() if env else (Path.home() / ".gemini" / "antigravity-cli")


def _newest_file(paths: list[Path]) -> Path | None:
    best: Path | None = None
    best_mtime = -1.0
    for path in paths:
        try:
            if not path.is_file():
                continue
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= best_mtime:
            best_mtime = mtime
            best = path
    return best


def _read_head_lines(
    path: Path, max_bytes: int = 262_144, max_lines: int = 24
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    bytes_read = 0
    try:
        with path.open("rb") as f:
            for _ in range(max_lines):
                raw_line = f.readline()
                if not raw_line:
                    break
                bytes_read += len(raw_line)
                if bytes_read > max_bytes:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    records.append(obj)
    except OSError:
        return records
    return records


def _extract_record_cwd(obj: dict[str, Any]) -> str:
    for key in ("cwd", "workspace"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    payload = obj.get("payload")
    if isinstance(payload, dict):
        for key in ("cwd", "workspace"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _extract_record_session_id(obj: dict[str, Any]) -> str:
    for key in ("session_id", "sessionId", "conversationId", "id"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    payload = obj.get("payload")
    if isinstance(payload, dict):
        for key in ("session_id", "sessionId", "id"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _find_claude_log(session_id: str, cwd: str) -> Path | None:
    base = _claude_projects_dir()
    if not base.is_dir():
        return None

    encoded_dirs = [base / _NON_ALNUM_DASH_RE.sub("-", v) for v in _cwd_variants(cwd)]

    if session_id:
        candidates: list[Path] = []
        for proj_dir in encoded_dirs:
            candidates.append(proj_dir / f"{session_id}.jsonl")
        candidates.append(base / f"{session_id}.jsonl")
        escaped_sid = glob.escape(session_id)
        extra_matches: list[Path] = []
        try:
            extra_matches.extend(base.glob(f"*/{escaped_sid}.jsonl"))
        except OSError:
            pass
        for cand in candidates:
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
        return _newest_file(extra_matches)

    if not cwd:
        return None

    direct_files: list[Path] = []
    for proj_dir in encoded_dirs:
        try:
            if proj_dir.is_dir():
                direct_files.extend(p for p in proj_dir.glob("*.jsonl") if p.is_file())
        except OSError:
            continue
    if direct_files:
        return _newest_file(direct_files)

    # Fallback: scan newest project JSONL headers when directory name doesn't match encoding.
    all_files: list[tuple[float, Path]] = []
    try:
        for pattern in ("*.jsonl", "*/*.jsonl"):
            for p in base.glob(pattern):
                try:
                    if p.is_file():
                        all_files.append((p.stat().st_mtime, p))
                except OSError:
                    continue
    except OSError:
        return None
    all_files.sort(key=lambda item: item[0], reverse=True)
    for _, p in all_files[:30]:
        for obj in _read_head_lines(p):
            rec_cwd = _extract_record_cwd(obj)
            if rec_cwd and _paths_match(rec_cwd, cwd):
                return p
    return None


def _find_codex_log(session_id: str, cwd: str) -> Path | None:
    base = _codex_sessions_dir()
    if not base.is_dir():
        return None

    if session_id:
        matches: list[Path] = []
        escaped_sid = glob.escape(session_id)
        try:
            for p in base.rglob(f"*{escaped_sid}*.jsonl"):
                if p.is_file():
                    matches.append(p)
        except OSError:
            return None
        if matches:
            return _newest_file(matches)

        # Fallback: inspect recent session headers if filename omits session_id.
        recent: list[tuple[float, Path]] = []
        try:
            for p in base.rglob("*.jsonl"):
                try:
                    if p.is_file():
                        recent.append((p.stat().st_mtime, p))
                except OSError:
                    continue
        except OSError:
            return None
        recent.sort(key=lambda item: item[0], reverse=True)
        for _, p in recent[:30]:
            for obj in _read_head_lines(p):
                if _extract_record_session_id(obj) == session_id:
                    return p
        return None

    if not cwd:
        return None

    recent_files: list[tuple[float, Path]] = []
    try:
        for p in base.rglob("*.jsonl"):
            try:
                if p.is_file():
                    recent_files.append((p.stat().st_mtime, p))
            except OSError:
                continue
    except OSError:
        return None

    recent_files.sort(key=lambda item: item[0], reverse=True)
    for _, p in recent_files[:100]:
        for obj in _read_head_lines(p):
            rec_cwd = _extract_record_cwd(obj)
            if rec_cwd and _paths_match(rec_cwd, cwd):
                return p
    return None


def _agy_transcript_for_id(base: Path, conv_id: str) -> Path | None:
    if not conv_id:
        return None
    candidates = [
        base / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl",
        base / "brain" / conv_id / "transcript.jsonl",
        base / "conversations" / f"{conv_id}.jsonl",
        base / f"{conv_id}.jsonl",
    ]
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    brain_conv = base / "brain" / conv_id
    try:
        if brain_conv.is_dir():
            extra = [p for p in brain_conv.glob("*.jsonl") if p.is_file()]
            if extra:
                return _newest_file(extra)
    except OSError:
        pass
    return None


def _uri_matches_cwd(raw_uri: str, cwd: str) -> bool:
    text = str(raw_uri or "").strip()
    if not text:
        return False
    if text.startswith("file://"):
        parsed = urlparse(text)
        path_str = unquote(parsed.path)
    else:
        path_str = text
    return _paths_match(path_str, cwd)


def _find_agy_log(session_id: str, cwd: str) -> Path | None:
    base = _agy_dir()
    if not base.is_dir():
        return None

    if session_id:
        return _agy_transcript_for_id(base, session_id)

    if not cwd:
        return None

    # 1. Check tail of Antigravity CLI history.jsonl for matching workspace.
    history_path = base / "history.jsonl"
    if history_path.is_file():
        lines = _read_tail_lines(history_path, tail_bytes=262_144)
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            ws = str(entry.get("workspace") or "").strip()
            cid = _safe_session_id(entry.get("conversationId"))
            if ws and cid and _paths_match(ws, cwd):
                found = _agy_transcript_for_id(base, cid)
                if found is not None:
                    return found

    # 2. Check read-only conversation_summaries.db for matching workspace_uris.
    db_path = base / "conversation_summaries.db"
    if db_path.is_file():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.2)
            try:
                rows = conn.execute(
                    "SELECT conversation_id, workspace_uris "
                    "FROM conversation_summaries "
                    "ORDER BY last_modified_time DESC LIMIT 100"
                ).fetchall()
            finally:
                conn.close()
            for row in rows:
                cid = _safe_session_id(row[0] if row else "")
                raw_uris = row[1] if row and len(row) > 1 else ""
                if not cid or not raw_uris:
                    continue
                try:
                    uris = json.loads(raw_uris) if isinstance(raw_uris, str) else raw_uris
                except ValueError:
                    uris = [str(raw_uris)]
                if isinstance(uris, list) and any(
                    _uri_matches_cwd(str(u), cwd) for u in uris
                ):
                    found = _agy_transcript_for_id(base, cid)
                    if found is not None:
                        return found
        except Exception:
            pass

    # 3. Fallback: inspect transcript headers when only brain/<id> files exist.
    brain_dir = base / "brain"
    if brain_dir.is_dir():
        transcripts: list[tuple[float, Path]] = []
        try:
            for p in brain_dir.glob("*/.system_generated/logs/transcript.jsonl"):
                if p.is_file():
                    transcripts.append((p.stat().st_mtime, p))
        except OSError:
            transcripts = []
        transcripts.sort(key=lambda item: item[0], reverse=True)
        for _, p in transcripts[:30]:
            for obj in _read_head_lines(p):
                rec_cwd = _extract_record_cwd(obj)
                if rec_cwd and _paths_match(rec_cwd, cwd):
                    return p

    return None


def find_session_log(agent: str, session_id: str = "", cwd: str = "") -> Path | None:
    """Locate a live session JSONL/log read-only across Claude, Codex, and Antigravity."""
    norm_agent = _normalize_agent(agent)
    sid = _safe_session_id(session_id)
    clean_cwd = str(cwd or "").strip()
    if not sid and not clean_cwd:
        return None

    if norm_agent == "claude":
        return _find_claude_log(sid, clean_cwd)
    if norm_agent == "codex":
        return _find_codex_log(sid, clean_cwd)
    if norm_agent == "agy":
        return _find_agy_log(sid, clean_cwd)
    return None


def _read_tail_lines(path: Path, tail_bytes: int = 65536) -> list[str]:
    if tail_bytes <= 0:
        return []
    try:
        size = int(path.stat().st_size)
        if size <= 0:
            return []
        start = max(0, size - int(tail_bytes))
        with path.open("rb") as f:
            if start > 0:
                f.seek(start - 1)
                prev = f.read(1)
                if prev != b"\n":
                    # Discard truncated line starting mid-record.
                    f.readline()
            raw = f.read()
    except OSError:
        return []

    if not raw:
        return []
    return [
        ln
        for ln in raw.decode("utf-8", errors="replace").splitlines()
        if ln.strip()
    ]


def _safe_nonneg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return int(num)


def _safe_pos_int(val: Any) -> int | None:
    n = _safe_nonneg_int(val)
    return n if n is not None and n > 0 else None


def _resolve_context_window(model: str = "", explicit_window: int | None = None) -> int:
    if explicit_window is not None and explicit_window > 0:
        return explicit_window
    lowered = str(model or "").strip().lower()
    if lowered:
        for substr, window in DEFAULT_MODEL_CONTEXT_WINDOWS.items():
            if substr in lowered:
                return window
    return DEFAULT_CONTEXT_WINDOW


def _empty_metrics(log_path: Path | None = None) -> dict[str, Any]:
    return {
        "used_tokens": 0,
        "window_tokens": 0,
        "pct": 0.0,
        "turns": 0,
        "model": "",
        "log_path": str(log_path) if log_path is not None else "",
    }


def _extract_window_from_dicts(*dicts: Any) -> int | None:
    for d in dicts:
        if not isinstance(d, dict):
            continue
        for key in ("context_window", "model_context_window", "max_context_tokens"):
            val = _safe_pos_int(d.get(key))
            if val is not None:
                return val
    return None


def _extract_model_from_dicts(*dicts: Any) -> str:
    for d in dicts:
        if not isinstance(d, dict):
            continue
        for key in ("model", "requestedModel"):
            val = d.get(key)
            if isinstance(val, str):
                cleaned = val.strip()
                if cleaned and cleaned != "<synthetic>":
                    return cleaned
    return ""


def _usage_dict_to_tokens(usage: dict[str, Any]) -> int | None:
    if not any(k in usage for k in _TOKEN_HINT_KEYS):
        return None

    inp = _safe_nonneg_int(usage.get("input_tokens"))
    cache_read = _safe_nonneg_int(
        usage.get("cache_read_input_tokens")
        if "cache_read_input_tokens" in usage
        else usage.get("cache_read_tokens")
    )
    cache_create = _safe_nonneg_int(
        usage.get("cache_creation_input_tokens")
        if "cache_creation_input_tokens" in usage
        else usage.get("cache_creation_tokens")
    )
    cached_subset = _safe_nonneg_int(usage.get("cached_input_tokens"))
    total = _safe_nonneg_int(usage.get("total_tokens"))

    if all(v is None for v in (inp, cache_read, cache_create, cached_subset, total)):
        return None

    additive = (inp or 0) + (cache_read or 0) + (cache_create or 0)
    return max(additive, cached_subset or 0, total or 0)


def _parse_line_usage(
    obj: dict[str, Any],
) -> tuple[int | None, int | None, str, str, str]:
    """Extract ``(used_tokens, explicit_window, model, dedupe_key, source_kind)`` from one JSONL dict."""
    row_type = str(obj.get("type") or "").strip()
    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else None
    message = obj.get("message") if isinstance(obj.get("message"), dict) else None

    explicit_window = _extract_window_from_dicts(
        obj,
        message,
        message.get("usage") if message else None,
        payload,
        payload.get("info") if payload else None,
        obj.get("usage"),
    )
    model = _extract_model_from_dicts(message, payload, obj)

    # Codex `event_msg` with `payload.type == "token_count"`.
    if row_type == "event_msg" and payload and payload.get("type") == "token_count":
        info = payload.get("info")
        if not isinstance(info, dict):
            return None, explicit_window, model, "", "codex_meta"
        explicit_window = _extract_window_from_dicts(info, payload, obj) or explicit_window
        last_usage = info.get("last_token_usage")
        if isinstance(last_usage, dict):
            used = _usage_dict_to_tokens(last_usage)
            return used, explicit_window, model, "", "codex_token_count"
        total_usage = info.get("total_token_usage")
        if isinstance(total_usage, dict):
            used = _usage_dict_to_tokens(total_usage)
            return used, explicit_window, model, "", "codex_token_count"
        return None, explicit_window, model, "", "codex_meta"

    # Codex `token_usage_record`.
    if row_type == "token_usage_record" and payload:
        u = payload.get("usage")
        if isinstance(u, dict):
            used = _usage_dict_to_tokens(u)
            return used, explicit_window, model, "", "codex_usage_record"
        return None, explicit_window, model, "", "codex_meta"

    # Claude `assistant` message (or generic `message.usage`).
    if message is not None:
        if str(message.get("model") or "").strip() == "<synthetic>":
            return None, explicit_window, "", "", "skip"
        u = message.get("usage")
        if isinstance(u, dict):
            used = _usage_dict_to_tokens(u)
            msg_id = str(message.get("id") or "").strip()
            return used, explicit_window, model, msg_id, "message"

    # Generic / top-level `usage` dict.
    top_usage = obj.get("usage")
    if isinstance(top_usage, dict):
        used = _usage_dict_to_tokens(top_usage)
        return used, explicit_window, model, "", "generic"

    # Antigravity `PLANNER_RESPONSE` or flat token fields on the root object.
    if any(k in obj for k in _TOKEN_HINT_KEYS):
        used = _usage_dict_to_tokens(obj)
        return used, explicit_window, model, "", "flat"

    return None, explicit_window, model, "", "meta"


def read_context_metrics(
    agent: str,
    session_id: str = "",
    cwd: str = "",
    *,
    tail_bytes: int = 65536,
) -> dict[str, Any]:
    """Read tail of live session log and return context usage metrics."""
    log_path = find_session_log(agent, session_id=session_id, cwd=cwd)
    if log_path is None:
        return _empty_metrics(None)

    lines = _read_tail_lines(log_path, tail_bytes=tail_bytes)
    if not lines:
        return _empty_metrics(log_path)

    latest_used: int | None = None
    latest_window: int | None = None
    latest_model = ""
    seen_msg_ids: set[str] = set()
    generic_turns = 0
    codex_tc_turns = 0
    codex_tur_turns = 0

    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        used, explicit_window, model, dedupe_key, kind = _parse_line_usage(obj)
        if model:
            latest_model = model
        if explicit_window is not None:
            latest_window = explicit_window

        if used is None:
            continue

        latest_used = used
        if kind == "codex_token_count":
            codex_tc_turns += 1
        elif kind == "codex_usage_record":
            codex_tur_turns += 1
        elif dedupe_key:
            if dedupe_key not in seen_msg_ids:
                seen_msg_ids.add(dedupe_key)
                generic_turns += 1
        else:
            generic_turns += 1

    turns = generic_turns + max(codex_tc_turns, codex_tur_turns)
    if latest_used is None or turns == 0:
        return _empty_metrics(log_path)

    window_tokens = _resolve_context_window(latest_model, latest_window)
    raw_pct = (latest_used / window_tokens) * 100.0 if window_tokens > 0 else 0.0
    pct = round(max(0.0, min(100.0, raw_pct)), 1)

    return {
        "used_tokens": latest_used,
        "window_tokens": window_tokens,
        "pct": pct,
        "turns": turns,
        "model": latest_model,
        "log_path": str(log_path),
    }


def format_context_badge(metrics: dict[str, Any] | None) -> str:
    """Format context metrics into a compact badge like ``42%``, ``85%⚠``, or ``""``."""
    if not isinstance(metrics, dict) or not metrics:
        return ""
    raw_pct = metrics.get("pct")
    if raw_pct is None or isinstance(raw_pct, bool):
        return ""
    try:
        pct_val = float(raw_pct)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(pct_val):
        return ""

    if "window_tokens" in metrics:
        win = _safe_nonneg_int(metrics.get("window_tokens"))
        if win is None or win <= 0:
            return ""
    if "turns" in metrics:
        turns = _safe_nonneg_int(metrics.get("turns"))
        used = _safe_nonneg_int(metrics.get("used_tokens")) or 0
        if (turns is None or turns <= 0) and used <= 0 and pct_val <= 0:
            return ""

    clamped = max(0.0, min(100.0, pct_val))
    if clamped >= CONTEXT_WARN_THRESHOLD_PCT:
        pct_int = min(100, int(round(clamped)))
        return f"{pct_int}%⚠"

    pct_int = min(79, int(round(clamped)))
    return f"{pct_int}%"


def _resolve_heat_threshold(
    cfg: dict[str, Any] | None,
    tier: str,
    default: float,
) -> float | None:
    if not isinstance(cfg, dict):
        return default
    for section_key in ("context", "status", "heat"):
        section = cfg.get(section_key)
        if not isinstance(section, dict):
            continue
        for key in (f"{tier}_seconds", f"heat_{tier}_seconds"):
            if key not in section:
                continue
            raw = section.get(key)
            if raw is None or isinstance(raw, bool):
                return None
            try:
                val = float(raw)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(val) or val <= 0:
                return None
            return val
    return default


def heat_tier(
    status: str,
    age_seconds: float | None,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Return idle heat tier: ``normal``, ``warm``, ``stale``, or ``cold``."""
    norm_status = str(status or "").strip().lower()
    if norm_status not in _ESCALATING_STATUSES:
        return "normal"

    if age_seconds is None or isinstance(age_seconds, bool):
        return "normal"
    try:
        age = float(age_seconds)
    except (TypeError, ValueError):
        return "normal"
    if not math.isfinite(age) or age < 0:
        return "normal"

    cold_s = _resolve_heat_threshold(cfg, "cold", DEFAULT_HEAT_THRESHOLDS["cold"])
    stale_s = _resolve_heat_threshold(cfg, "stale", DEFAULT_HEAT_THRESHOLDS["stale"])
    warm_s = _resolve_heat_threshold(cfg, "warm", DEFAULT_HEAT_THRESHOLDS["warm"])

    if cold_s is not None and age >= cold_s:
        return "cold"
    if stale_s is not None and age >= stale_s:
        return "stale"
    if warm_s is not None and age >= warm_s:
        return "warm"
    return "normal"


def _id_sort_key(raw_id: Any) -> tuple[int, int | str]:
    pid = normalize_pane_id(raw_id if raw_id is not None else "")
    if pid.isdigit():
        return (0, int(pid))
    return (1, pid)


def _pane_sort_key(pane: dict[str, Any]) -> tuple[int, int, int, int | str]:
    y = int(pane.get("pane_y") or 0)
    x = int(pane.get("pane_x") or 0)
    kind, val = _id_sort_key(pane.get("id"))
    return (y, x, kind, val)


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


def _build_context_row(
    cfg: dict[str, Any],
    pane_id: str,
    st: dict[str, Any],
    pane: dict[str, Any] | None,
    *,
    now: float,
) -> dict[str, Any]:
    cmd_agent, cmd_cwd = _infer_from_terminal_command(
        pane.get("terminal_command") if pane else None
    )
    agent = str(st.get("agent") or cmd_agent or "-")
    status = str(st.get("status") or "-")
    title = str(st.get("title") or (pane.get("title") if pane else "") or "")
    session_id = str(st.get("session_id") or "")
    cwd = str(st.get("cwd") or cmd_cwd or "")

    age_sec = status_age_seconds(st, now=now) if st else None
    age_str = format_elapsed(age_sec) if age_sec is not None else "-"
    tier = heat_tier(status, age_sec, cfg)

    if status.strip().lower() == "fresh" and not session_id:
        metrics = _empty_metrics(None)
    elif agent not in ("", "-"):
        metrics = read_context_metrics(agent, session_id=session_id, cwd=cwd)
    else:
        metrics = _empty_metrics(None)

    badge = format_context_badge(metrics)
    return {
        "pane_id": pane_id,
        "agent": agent,
        "status": status,
        "heat": tier,
        "age": age_str,
        "age_seconds": round(age_sec, 1) if age_sec is not None else None,
        "used_tokens": metrics["used_tokens"],
        "window_tokens": metrics["window_tokens"],
        "pct": metrics["pct"],
        "turns": metrics["turns"],
        "model": metrics["model"],
        "badge": badge,
        "title": title,
        "cwd": cwd,
        "session_id": session_id,
        "log_path": metrics["log_path"],
    }


def collect_context_rows(
    session: str,
    cfg: dict[str, Any],
    *,
    pane_filter: str | None = None,
    agent_filter: str | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Collect per-pane context usage and idle heat rows for ``session``."""
    now_ts = time.time() if now is None else float(now)
    panes = list_panes(session)
    raw_states = list_pane_states(session)

    states_by_id: dict[str, dict[str, Any]] = {}
    for st in raw_states:
        if not isinstance(st, dict):
            continue
        pid = normalize_pane_id(str(st.get("pane_id") or ""))
        if pid:
            states_by_id[pid] = st

    rows: list[dict[str, Any]] = []
    if panes:
        terminal_panes = [
            p
            for p in panes
            if not p.get("is_plugin") and not p.get("is_suppressed")
        ]
        terminal_panes.sort(key=_pane_sort_key)
        for p in terminal_panes:
            pid = normalize_pane_id(p.get("id") if p.get("id") is not None else "")
            if not pid:
                continue
            st = states_by_id.get(pid) or {}
            if not is_grid_pane(p, st):
                continue
            rows.append(_build_context_row(cfg, pid, st, p, now=now_ts))
    else:
        sorted_states = sorted(
            (s for s in raw_states if isinstance(s, dict)),
            key=lambda s: _id_sort_key(s.get("pane_id")),
        )
        for st in sorted_states:
            pid = normalize_pane_id(str(st.get("pane_id") or ""))
            if not pid:
                continue
            rows.append(_build_context_row(cfg, pid, st, None, now=now_ts))

    if pane_filter:
        target_pid = normalize_pane_id(pane_filter)
        rows = [r for r in rows if normalize_pane_id(r["pane_id"]) == target_pid]

    if agent_filter:
        target_agent = _normalize_agent(agent_filter)
        rows = [
            r
            for r in rows
            if _normalize_agent(r["agent"]) == target_agent
            or str(r["agent"]).strip().lower() == str(agent_filter).strip().lower()
        ]

    return rows


def _format_tokens_compact(count: int) -> str:
    if count <= 0:
        return "0"
    if count < 1000:
        return str(count)
    if count < 1_000_000:
        k = count / 1000.0
        text = f"{k:.1f}".rstrip("0").rstrip(".")
        return f"{text}k"
    m = count / 1_000_000.0
    text = f"{m:.2f}".rstrip("0").rstrip(".")
    return f"{text}M"


def _format_tokens_ratio(used: int, window: int) -> str:
    if window <= 0:
        return "-"
    return f"{_format_tokens_compact(used)}/{_format_tokens_compact(window)}"


def cmd_context(args: Any = None, *, now: float | None = None) -> int:
    """CLI handler for ``mog context``."""
    cfg = load_config(getattr(args, "config", None))
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    pane_filter = getattr(args, "pane", None)
    agent_filter = getattr(args, "agent", None)
    as_json = bool(getattr(args, "json", False))

    rows = collect_context_rows(
        session,
        cfg,
        pane_filter=pane_filter,
        agent_filter=agent_filter,
        now=now,
    )

    from panemog.redact import mask_pane_record, stream_redacted

    redacted = stream_redacted(session)
    if redacted:
        slots = {
            normalize_pane_id(str(st.get("pane_id") or "")): st.get("slot")
            for st in list_pane_states(session)
            if isinstance(st, dict)
        }
        rows = [
            {
                **mask_pane_record(r, slot=slots.get(normalize_pane_id(r["pane_id"]))),
                "log_path": "" if r.get("log_path") else r.get("log_path"),
            }
            for r in rows
        ]

    if as_json:
        payload: dict[str, Any] = {"session": session, "panes": rows}
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0

    if not rows:
        print(f"No panes found for session {session!r}.")
        return 0

    print(f"Session: {session}")
    print(
        f"{'PANE':<8} {'AGENT':<8} {'STATUS':<9} {'HEAT':<8} {'AGE':<8} "
        f"{'CONTEXT':<9} {'TOKENS':<16} {'TITLE'}"
    )
    for r in rows:
        ctx_cell = r["badge"] or "-"
        tok_cell = _format_tokens_ratio(r["used_tokens"], r["window_tokens"])
        title_cell = str(r["title"] or "-")[:24]
        print(
            f"{r['pane_id']:<8} {r['agent']:<8} {r['status']:<9} {r['heat']:<8} "
            f"{r['age']:<8} {ctx_cell:<9} {tok_cell:<16} {title_cell}"
        )
    return 0
