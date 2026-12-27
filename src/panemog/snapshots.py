"""Auto-checkpoint snapshots and crash-proof session restore (`mog save`, `mog restore`)."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from panemog.config import export_config_env, format_pane_title, get_agent_config, load_config
from panemog.layout import kdl_escape, parse_terminal_command, render_layout_mousebinds_kdl
from panemog.state import (
    _safe_segment,
    load_pane_state,
    log,
    normalize_pane_id,
    state_dir,
)
from panemog.zellij import (
    check_zellij,
    delete_session,
    list_panes,
    list_sessions,
    pane_display_title,
)

MAX_SNAPSHOTS = 10
DEFAULT_CHECKPOINT_INTERVAL = 60.0

_VALID_FRAME_STYLES = frozenset({"full", "titles", "none"})
_VALID_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:-]*$")
_INVALID_SESSION_ID_LITERALS = frozenset({"none", "null", "undefined", "na", "n/a"})
_SEQ_SUFFIX_RE = re.compile(r"-(\d+)$")

__all__ = [
    "DEFAULT_CHECKPOINT_INTERVAL",
    "MAX_SNAPSHOTS",
    "build_restore_kdl",
    "capture_snapshot",
    "checkpoint_session",
    "cmd_restore",
    "cmd_save",
    "list_snapshots",
    "load_snapshot",
    "snapshots_dir",
]


def _safe_session(session: str | None) -> str:
    cleaned = _safe_segment((session or "").strip() or "default")
    if cleaned in ("", ".", ".."):
        return "default"
    return cleaned


def snapshots_dir(session: str) -> Path:
    """Return the snapshot history directory for ``session``."""
    return state_dir() / "snapshots" / _safe_session(session)


def _resolve_session(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    raw = getattr(args, "session", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    env = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    if env:
        return env
    return str(cfg.get("grid", {}).get("session") or "panemog")


def _default_agent_from_config(cfg: dict[str, Any]) -> str:
    rows = cfg.get("grid", {}).get("rows")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, list):
                for agent in row:
                    if isinstance(agent, str) and agent.strip():
                        return agent.strip()
    return "agy"


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _pane_coord(pane: dict[str, Any], primary: str, fallback: str, default: int = 0) -> int:
    raw = pane.get(primary)
    if raw is None:
        raw = pane.get(fallback)
    return _safe_int(raw, default)


def _pane_id_sort_key(raw_id: Any) -> tuple[int, str]:
    if raw_id is None:
        return (1, "")
    norm = normalize_pane_id(raw_id)
    if norm.isdigit():
        return (0, f"{int(norm):012d}")
    return (1, norm)


def _is_valid_session_id(session_id: Any) -> str | None:
    if not isinstance(session_id, str):
        return None
    cleaned = session_id.strip()
    if not cleaned:
        return None
    if cleaned.lower() in _INVALID_SESSION_ID_LITERALS:
        return None
    if not _VALID_SESSION_ID_RE.fullmatch(cleaned):
        return None
    return cleaned


def _extract_agent_and_cwd_from_command(
    terminal_command: str | None,
    cfg: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Extract ``(agent, cwd)`` from a pane's ``terminal_command`` string."""
    parsed = parse_terminal_command(terminal_command)
    if parsed is None:
        return None, None
    exe, cmd_args = parsed

    is_mog_pane = "_pane" in cmd_args
    scan_args = cmd_args[cmd_args.index("_pane") + 1 :] if is_mog_pane else cmd_args

    agent: str | None = None
    cwd: str | None = None
    i = 0
    while i < len(scan_args):
        tok = scan_args[i]
        if is_mog_pane and tok == "--agent" and i + 1 < len(scan_args):
            agent = scan_args[i + 1].strip() or None
            i += 2
        elif is_mog_pane and tok.startswith("--agent="):
            agent = tok.split("=", 1)[1].strip() or None
            i += 1
        elif tok == "--cwd" and i + 1 < len(scan_args):
            cwd = scan_args[i + 1] or None
            i += 2
        elif tok.startswith("--cwd="):
            cwd = tok.split("=", 1)[1] or None
            i += 1
        else:
            i += 1

    if agent is None and not is_mog_pane:
        tokens = [exe, *cmd_args]
        idx = 0
        if Path(tokens[0]).name == "env":
            idx = 1
            while idx < len(tokens) and (
                "=" in tokens[idx] or tokens[idx].startswith("-")
            ):
                idx += 1
        if idx < len(tokens):
            prog = Path(tokens[idx]).name
            known = set((cfg or {}).get("agents", {}).keys()) | {"agy", "claude", "codex"}
            if prog in known:
                agent = prog

    return agent, cwd


def _filter_by_tab_key(pane_list: list[dict[str, Any]], key: str) -> list[dict[str, Any]] | None:
    values = {p.get(key) for p in pane_list if p.get(key) is not None}
    if len(values) <= 1:
        return None
    active = next(
        (
            p.get(key)
            for p in pane_list
            if p.get("is_focused") and not p.get("is_plugin") and p.get(key) is not None
        ),
        None,
    )
    if active is None:
        active = next(
            (p.get(key) for p in pane_list if p.get("is_focused") and p.get(key) is not None),
            None,
        )
    if active is None:
        active = min(values, key=str)
    return [p for p in pane_list if p.get(key) == active]


def _select_active_tab_panes(panes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter ``panes`` to the active tab when multiple tabs are present."""
    pane_list = [p for p in panes if isinstance(p, dict)]
    for key in ("tab_id", "tab_position"):
        filtered = _filter_by_tab_key(pane_list, key)
        if filtered is not None:
            return filtered
    return pane_list


def _load_state_for_pane(session: str, raw_pane_id: Any) -> dict[str, Any]:
    """Load saved pane state trying raw, normalized, and ``terminal_`` ID keys."""
    if raw_pane_id is None:
        return {}
    raw_str = str(raw_pane_id).strip()
    norm = normalize_pane_id(raw_str)
    candidates: list[str] = []
    for cand in (raw_str, norm, f"terminal_{norm}" if norm else ""):
        if cand and cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        st = load_pane_state(session, cand)
        if isinstance(st, dict) and st:
            return st
    return {}


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _format_utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _allocate_snapshot_id(directory: Path, ts: float) -> str:
    """Create a collision-free, lexicographically ordered snapshot ID."""
    sec = int(ts)
    usec = int(round((ts - sec) * 1_000_000))
    if usec >= 1_000_000:
        sec += 1
        usec -= 1_000_000
    elif usec < 0:
        usec = 0
    dt = datetime.fromtimestamp(sec, tz=timezone.utc)
    base_id = f"{dt.strftime('%Y%m%dT%H%M%S')}-{usec:06d}"

    next_seq = 0
    if directory.is_dir():
        for existing in directory.glob(f"{base_id}-*.json"):
            m = _SEQ_SUFFIX_RE.search(existing.stem)
            if m:
                next_seq = max(next_seq, int(m.group(1)) + 1)
    return f"{base_id}-{next_seq:04d}"


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _history_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return [
        p
        for p in directory.glob("*.json")
        if p.is_file() and p.name != "latest.json" and not p.name.startswith(".")
    ]


def _snapshot_sort_key(path: Path, data: dict[str, Any] | None) -> tuple[float, str]:
    ts_val: float | None = None
    if isinstance(data, dict):
        raw_ts = data.get("timestamp")
        if raw_ts is not None and not isinstance(raw_ts, bool):
            try:
                parsed = float(raw_ts)
                if math.isfinite(parsed):
                    ts_val = parsed
            except (TypeError, ValueError):
                pass
    if ts_val is None:
        try:
            ts_val = float(path.stat().st_mtime)
        except OSError:
            ts_val = 0.0
    return (ts_val, path.name)


def _prune_history(directory: Path, max_history: int = MAX_SNAPSHOTS) -> None:
    keep = max(1, int(max_history))
    files = _history_files(directory)
    if len(files) <= keep:
        return
    ranked = sorted(
        files,
        key=lambda p: _snapshot_sort_key(p, _read_json_dict(p)),
        reverse=True,
    )
    for stale in ranked[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass


def _collect_snapshot_payload(
    session: str,
    cfg: dict[str, Any],
    *,
    ts: float,
    snap_id: str,
) -> dict[str, Any]:
    resolved_session = (session or "").strip() or str(
        cfg.get("grid", {}).get("session") or "panemog"
    )
    raw_panes = list_panes(resolved_session)
    tab_panes = _select_active_tab_panes(raw_panes)
    terminals = [
        p
        for p in tab_panes
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
    ]

    default_agent = _default_agent_from_config(cfg)
    fallback_cwd = os.getcwd()

    by_y: dict[int, list[dict[str, Any]]] = {}
    for pane in terminals:
        by_y.setdefault(_pane_coord(pane, "pane_y", "y", 0), []).append(pane)

    rows: list[list[dict[str, Any]]] = []
    flat_panes: list[dict[str, Any]] = []

    for row_idx, y in enumerate(sorted(by_y)):
        row_panes = sorted(
            by_y[y],
            key=lambda p: (
                _pane_coord(p, "pane_x", "x", 0),
                _pane_id_sort_key(p.get("id")),
            ),
        )
        row_records: list[dict[str, Any]] = []
        for col_idx, pane in enumerate(row_panes):
            raw_id = pane.get("id")
            norm_id = normalize_pane_id(raw_id) if raw_id is not None else ""
            pane_id = norm_id or (str(raw_id).strip() if raw_id is not None else "")
            st = _load_state_for_pane(resolved_session, raw_id)

            cmd_agent, cmd_cwd = _extract_agent_and_cwd_from_command(
                pane.get("terminal_command"),
                cfg=cfg,
            )
            raw_state_agent = st.get("agent")
            state_agent = (
                raw_state_agent.strip()
                if isinstance(raw_state_agent, str)
                and raw_state_agent.strip()
                and raw_state_agent.strip() != "-"
                else None
            )
            from panemog.machines import qualified_agent
            agent = qualified_agent(st, state_agent or cmd_agent or default_agent)

            raw_state_cwd = st.get("cwd")
            state_cwd = (
                raw_state_cwd.strip()
                if isinstance(raw_state_cwd, str) and raw_state_cwd.strip()
                else None
            )
            pane_cwd_raw = pane.get("cwd")
            pane_cwd = (
                pane_cwd_raw.strip()
                if isinstance(pane_cwd_raw, str) and pane_cwd_raw.strip()
                else None
            )
            cwd = state_cwd or cmd_cwd or pane_cwd or fallback_cwd

            session_id = str(st.get("session_id") or "").strip()
            title = str(st.get("title") or pane.get("title") or "").strip()
            status = str(st.get("status") or "").strip()
            pane_x = _pane_coord(pane, "pane_x", "x", 0)
            pane_y = y

            record: dict[str, Any] = {
                "pane_id": pane_id,
                "agent": agent,
                "cwd": cwd,
                "session_id": session_id,
                "title": title,
                "status": status,
                "row": row_idx,
                "col": col_idx,
                "pane_x": pane_x,
                "pane_y": pane_y,
                "title_locked": bool(st.get("title_locked", False)),
                "is_focused": bool(pane.get("is_focused", False)),
            }
            row_records.append(record)
            flat_panes.append(record)
        rows.append(row_records)

    return {
        "version": 1,
        "id": snap_id,
        "session": resolved_session,
        "timestamp": ts,
        "created_at": _format_utc_iso(ts),
        "pane_count": len(flat_panes),
        "row_count": len(rows),
        "rows": rows,
        "panes": flat_panes,
    }


def capture_snapshot(
    session: str,
    cfg: dict[str, Any],
    *,
    now: float | None = None,
    max_history: int = MAX_SNAPSHOTS,
) -> dict[str, Any]:
    """Capture live layout + pane state for ``session`` and persist rolling history."""
    resolved_session = (session or "").strip() or str(
        cfg.get("grid", {}).get("session") or "panemog"
    )
    ts = time.time() if now is None else float(now)
    dest_dir = snapshots_dir(resolved_session)
    snap_id = _allocate_snapshot_id(dest_dir, ts)

    snapshot = _collect_snapshot_payload(
        resolved_session,
        cfg,
        ts=ts,
        snap_id=snap_id,
    )
    if not snapshot["panes"]:
        snapshot["id"] = ""
        return snapshot

    history_path = dest_dir / f"{snap_id}.json"
    latest_path = dest_dir / "latest.json"
    _atomic_write_json(history_path, snapshot)
    _atomic_write_json(latest_path, snapshot)
    _prune_history(dest_dir, max_history=max_history)
    return snapshot


def _last_checkpoint_timestamp(session: str) -> float | None:
    latest = _read_json_dict(snapshots_dir(session) / "latest.json")
    if not isinstance(latest, dict):
        return None
    raw_ts = latest.get("timestamp")
    if raw_ts is None or isinstance(raw_ts, bool):
        return None
    try:
        parsed = float(raw_ts)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def checkpoint_session(
    session: str,
    cfg: dict[str, Any],
    *,
    min_interval: float = DEFAULT_CHECKPOINT_INTERVAL,
    now: float | None = None,
) -> bool:
    """Rate-limited snapshot checkpoint safe for periodic watcher invocation."""
    resolved_session = (session or "").strip() or str(
        cfg.get("grid", {}).get("session") or "panemog"
    )
    current_now = time.time() if now is None else float(now)
    interval = max(0.0, float(min_interval))

    if interval > 0.0:
        last_ts = _last_checkpoint_timestamp(resolved_session)
        if last_ts is not None and 0.0 <= (current_now - last_ts) < interval:
            return False

    try:
        snapshot = capture_snapshot(resolved_session, cfg, now=current_now)
    except Exception as exc:
        log(f"[{resolved_session}] checkpoint_session failed: {exc!r}")
        return False

    return bool(snapshot.get("panes"))


def list_snapshots(session: str) -> list[dict[str, Any]]:
    """List saved historical snapshots for ``session``, newest first."""
    dest_dir = snapshots_dir(session)
    files = _history_files(dest_dir)
    if not files:
        return []

    entries: list[tuple[tuple[float, str], dict[str, Any]]] = []
    for path in files:
        data = _read_json_dict(path)
        if data is None:
            continue
        if not data.get("id"):
            data = {**data, "id": path.stem}
        entries.append((_snapshot_sort_key(path, data), data))

    entries.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in entries]


def load_snapshot(session: str, which: str = "latest") -> dict[str, Any] | None:
    """Load a saved snapshot by ``'latest'`` or snapshot ID/filename."""
    dest_dir = snapshots_dir(session)
    if not dest_dir.is_dir():
        return None

    target = (which or "latest").strip()
    if target == "latest":
        latest_path = dest_dir / "latest.json"
        if latest_path.exists():
            return _read_json_dict(latest_path)
        snaps = list_snapshots(session)
        return snaps[0] if snaps else None

    if Path(target).name != target or target in (".", ".."):
        return None

    candidates = [dest_dir / target] if target.endswith(".json") else [dest_dir / f"{target}.json", dest_dir / target]
    for path in candidates:
        if path.is_file():
            return _read_json_dict(path)

    for snap in list_snapshots(session):
        if str(snap.get("id") or "") == target:
            return snap
    return None


def _normalize_snapshot_rows(
    snapshot: dict[str, Any],
    cfg: dict[str, Any],
) -> list[list[dict[str, Any]]]:
    """Normalize snapshot ``rows`` / ``panes`` into ``list[list[pane_dict]]``."""
    default_agent = _default_agent_from_config(cfg)
    fallback_cwd = os.getcwd()
    raw_panes = snapshot.get("panes")
    flat_panes = (
        [p for p in raw_panes if isinstance(p, dict)]
        if isinstance(raw_panes, list)
        else []
    )
    raw_slot_cwds = snapshot.get("slot_cwds")
    slot_cwds = (
        [str(c) for c in raw_slot_cwds]
        if isinstance(raw_slot_cwds, list)
        else []
    )

    def _coerce_pane(item: Any, idx: int) -> dict[str, Any]:
        if isinstance(item, dict):
            agent = str(item.get("agent") or default_agent).strip() or default_agent
            cwd = str(item.get("cwd") or "").strip() or (
                slot_cwds[idx] if idx < len(slot_cwds) and slot_cwds[idx] else fallback_cwd
            )
            return {
                "pane_id": str(item.get("pane_id") or ""),
                "agent": agent,
                "cwd": cwd,
                "session_id": str(item.get("session_id") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "status": str(item.get("status") or "").strip(),
            }
        # Support preset-style string rows paired with flat panes / slot_cwds.
        meta = flat_panes[idx] if idx < len(flat_panes) else {}
        agent = str(item or meta.get("agent") or default_agent).strip() or default_agent
        cwd = str(meta.get("cwd") or "").strip() or (
            slot_cwds[idx] if idx < len(slot_cwds) and slot_cwds[idx] else fallback_cwd
        )
        return {
            "pane_id": str(meta.get("pane_id") or ""),
            "agent": agent,
            "cwd": cwd,
            "session_id": str(meta.get("session_id") or "").strip(),
            "title": str(meta.get("title") or "").strip(),
            "status": str(meta.get("status") or "").strip(),
        }

    raw_rows = snapshot.get("rows")
    if isinstance(raw_rows, list) and raw_rows:
        rows: list[list[dict[str, Any]]] = []
        slot_idx = 0
        for row in raw_rows:
            if not isinstance(row, list) or not row:
                continue
            coerced_row: list[dict[str, Any]] = []
            for item in row:
                coerced_row.append(_coerce_pane(item, slot_idx))
                slot_idx += 1
            if coerced_row:
                rows.append(coerced_row)
        if rows:
            return rows

    if not flat_panes:
        return []

    if any(p.get("row") is not None for p in flat_panes):
        by_row: dict[int, list[dict[str, Any]]] = {}
        for idx, pane in enumerate(flat_panes):
            by_row.setdefault(_safe_int(pane.get("row"), 0), []).append(
                _coerce_pane(pane, idx)
            )
        return [by_row[r] for r in sorted(by_row)]

    if any(p.get("pane_y") is not None or p.get("y") is not None for p in flat_panes):
        by_y: dict[int, list[tuple[int, dict[str, Any]]]] = {}
        for idx, pane in enumerate(flat_panes):
            y_val = _pane_coord(pane, "pane_y", "y", 0)
            x_val = _pane_coord(pane, "pane_x", "x", idx)
            by_y.setdefault(y_val, []).append((x_val, _coerce_pane(pane, idx)))
        return [
            [p for _, p in sorted(by_y[y], key=lambda pair: pair[0])]
            for y in sorted(by_y)
        ]

    return [[_coerce_pane(pane, idx) for idx, pane in enumerate(flat_panes)]]


def _resume_args_for_pane(agent_name: str, session_id: Any) -> list[str] | None:
    sid = _is_valid_session_id(session_id)
    if sid is None:
        return None
    if agent_name == "claude":
        return ["--resume", sid]
    if agent_name == "codex":
        return ["resume", sid]
    return None


def build_restore_kdl(
    snapshot: dict[str, Any],
    cfg: dict[str, Any],
    *,
    resume_sessions: bool = True,
    script_bin: str = "mog",
    config_override: str | Path | None = None,
) -> str:
    """Build a multi-CWD Zellij KDL layout from ``snapshot`` with optional resume args."""
    rows = _normalize_snapshot_rows(snapshot, cfg)
    if not rows:
        raise ValueError("Snapshot contains no panes to restore")

    grid = cfg.get("grid", {})
    compact_bar = bool(grid.get("compact_bar", True))
    frame_style = str(grid.get("frame_style", "full"))
    snapshot_session = str(snapshot.get("session") or "") or None

    lines: list[str] = ["layout {"]
    if compact_bar:
        lines.extend(
            [
                "    default_tab_template {",
                "        children",
                '        pane size=1 borderless=true {',
                '            plugin location="compact-bar"',
                "        }",
                "    }",
            ]
        )

    def _emit_row(row_panes: list[dict[str, Any]], indent: str, slot_start: int) -> int:
        slot = slot_start
        for pane in row_panes:
            agent_name = str(pane.get("agent") or "agy")
            agent_cfg = get_agent_config(cfg, agent_name)
            label = str(agent_cfg.get("label") or agent_name)
            saved_title = str(pane.get("title") or "").strip()
            title_status = "fresh" if pane.get("status") == "fresh" else ""
            pane_title = format_pane_title(
                cfg,
                agent_name,
                title_status,
                pane_display_title(
                    cfg,
                    snapshot_session,
                    "",
                    agent_name,
                    saved_title or f"{label} · {slot}",
                    slot=slot,
                ),
            )
            pane_cwd = os.path.expanduser(str(pane.get("cwd") or os.getcwd()))

            resume_args = (
                _resume_args_for_pane(agent_name, pane.get("session_id"))
                if resume_sessions
                else None
            )

            if resume_args is not None:
                cmd_spec = list(agent_cfg.get("command") or [agent_name])
                cmd_bin = str(cmd_spec[0])
                extra_cfg_args = [str(a) for a in cmd_spec[1:]] + [
                    str(a) for a in (agent_cfg.get("args") or [])
                ]
                arg_values = [*extra_cfg_args, *resume_args]
            else:
                cmd_bin = script_bin
                arg_values = [
                    "_pane",
                    "--agent",
                    agent_name,
                    "--slot",
                    str(slot),
                    "--cwd",
                    pane_cwd,
                ]
                if slot == 1 and frame_style in _VALID_FRAME_STYLES:
                    arg_values.extend(["--frame-style", frame_style])
                if config_override:
                    arg_values.extend(["--config", str(config_override)])

            escaped_args = " ".join(f'"{kdl_escape(a)}"' for a in arg_values)
            lines.append(
                f'{indent}pane name="{kdl_escape(pane_title)}" '
                f'cwd="{kdl_escape(pane_cwd)}" '
                f'command="{kdl_escape(cmd_bin)}" {{'
            )
            lines.append(f"{indent}    args {escaped_args}")
            lines.append(f"{indent}}}")
            slot += 1
        return slot

    slot = 1
    if len(rows) == 1:
        if len(rows[0]) == 1:
            _emit_row(rows[0], "    ", slot)
        else:
            lines.append('    pane split_direction="vertical" {')
            _emit_row(rows[0], "        ", slot)
            lines.append("    }")
    else:
        lines.append('    pane split_direction="horizontal" {')
        for row in rows:
            if len(row) == 1:
                slot = _emit_row(row, "        ", slot)
            else:
                lines.append('        pane split_direction="vertical" {')
                slot = _emit_row(row, "            ", slot)
                lines.append("        }")
        lines.append("    }")

    lines.append("}")
    mousebinds_lines = render_layout_mousebinds_kdl(cfg)
    if mousebinds_lines:
        lines.append("")
        lines.extend(mousebinds_lines)
    return "\n".join(lines) + "\n"


def _resolve_script_bin(explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0 and os.path.basename(argv0) in ("mog", "panemog"):
        found = shutil.which(argv0) or (argv0 if os.path.isfile(argv0) else None)
        if found and os.access(found, os.X_OK):
            return str(Path(found).resolve())
    for candidate in (
        shutil.which("mog"),
        str(Path.home() / ".local" / "bin" / "mog"),
        shutil.which("panemog"),
        str(Path.home() / ".local" / "bin" / "panemog"),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    return "mog"


def _resolve_resume_flag(args: argparse.Namespace) -> bool:
    if getattr(args, "no_resume", False):
        return False
    has_resume = hasattr(args, "resume")
    no_resume_val = getattr(args, "no_resume", None)
    if has_resume and no_resume_val is None:
        val = getattr(args, "resume")
        return bool(val) if val is not None else True
    if has_resume:
        # Both store_true flags exist: default to True when neither was passed.
        return True
    return True


def _format_snapshot_shape(snap: dict[str, Any]) -> str:
    rows = snap.get("rows")
    if isinstance(rows, list) and rows:
        return "+".join(str(len(r)) for r in rows if isinstance(r, list)) or "-"
    return "-"


def _count_resumable(snap: dict[str, Any]) -> int:
    panes = snap.get("panes")
    if not isinstance(panes, list):
        return 0
    return sum(
        1
        for p in panes
        if isinstance(p, dict)
        and _resume_args_for_pane(str(p.get("agent") or ""), p.get("session_id"))
        is not None
    )


def _stream_on(session: str) -> bool:
    from panemog.redact import stream_redacted

    return stream_redacted(session)


def _stream_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """Copy of a snapshot with titles masked to slot labels and folders blanked.

    Slots follow reading order, which is how panes are numbered when restored.
    """
    from panemog.redact import mask_pane_record

    masked_by_id: dict[int, dict[str, Any]] = {}
    panes_out: list[Any] = []
    for idx, pane in enumerate(snap.get("panes") or [], start=1):
        if isinstance(pane, dict):
            masked = mask_pane_record(pane, slot=idx)
            masked_by_id[id(pane)] = masked
            panes_out.append(masked)
        else:
            panes_out.append(pane)
    out = dict(snap)
    if isinstance(snap.get("panes"), list):
        out["panes"] = panes_out
    if isinstance(snap.get("rows"), list):
        out["rows"] = [
            [
                masked_by_id.get(id(p), mask_pane_record(p) if isinstance(p, dict) else p)
                for p in row
            ]
            if isinstance(row, list)
            else row
            for row in snap["rows"]
        ]
    return out


def _print_snapshots_list(session: str, *, as_json: bool) -> int:
    snaps = list_snapshots(session)
    if as_json:
        if _stream_on(session):
            masked = [_stream_snapshot(s) if isinstance(s, dict) else s for s in snaps]
            print(json.dumps({"session": session, "snapshots": masked, "redacted": True}, indent=2))
            return 0
        print(json.dumps({"session": session, "snapshots": snaps}, indent=2))
        return 0
    if not snaps:
        print(f"No snapshots saved for session {session!r}.")
        return 0
    print(f"Snapshots for session {session!r}:")
    print(f"{'ID':<28} {'CREATED':<22} {'PANES':<6} {'SHAPE':<8} {'RESUMABLE'}")
    for snap in snaps:
        snap_id = str(snap.get("id") or "-")
        created = str(snap.get("created_at") or "-")
        panes = snap.get("panes")
        pane_count = len(panes) if isinstance(panes, list) else int(snap.get("pane_count") or 0)
        shape = _format_snapshot_shape(snap)
        resumable = _count_resumable(snap)
        print(f"{snap_id:<28} {created:<22} {pane_count:<6} {shape:<8} {resumable}")
    return 0


def cmd_save(args: argparse.Namespace) -> int:
    """CLI handler for ``mog save``."""
    cfg = load_config(getattr(args, "config", None))
    session = _resolve_session(args, cfg)
    as_json = bool(getattr(args, "json", False))

    if getattr(args, "list", False):
        return _print_snapshots_list(session, as_json=as_json)

    dry_run = bool(getattr(args, "dry_run", False))
    try:
        if dry_run:
            ts = time.time()
            snap_id = _allocate_snapshot_id(snapshots_dir(session), ts)
            snap = _collect_snapshot_payload(session, cfg, ts=ts, snap_id=snap_id)
        else:
            snap = capture_snapshot(session, cfg)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not snap.get("panes"):
        print(f"No open tiled panes found for session {session!r}.", file=sys.stderr)
        return 1

    redacted = _stream_on(session)
    if as_json:
        print(json.dumps({**_stream_snapshot(snap), "redacted": True} if redacted else snap, indent=2))
        return 0

    pane_count = int(snap.get("pane_count") or len(snap["panes"]))
    row_count = int(snap.get("row_count") or len(snap.get("rows") or []))
    resumable = _count_resumable(snap)
    if dry_run:
        print(
            f"Would save snapshot {snap['id']} for session {session!r} "
            f"({pane_count} panes, {row_count} rows, {resumable} resumable)"
        )
        return 0

    where = "" if redacted else f" -> {snapshots_dir(session)}"
    print(
        f"Saved snapshot {snap['id']} for session {session!r} "
        f"({pane_count} panes, {row_count} rows, {resumable} resumable){where}"
    )
    return 0


def cmd_restore(
    args: argparse.Namespace,
    *,
    script_bin: str | None = None,
) -> int:
    """CLI handler for ``mog restore``."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = _resolve_session(args, cfg)
    as_json = bool(getattr(args, "json", False))

    if getattr(args, "list", False):
        return _print_snapshots_list(session, as_json=as_json)

    which = (
        getattr(args, "snapshot", None)
        or getattr(args, "which", None)
        or getattr(args, "id", None)
        or getattr(args, "target", None)
        or "latest"
    )
    snapshot = load_snapshot(session, str(which))
    if snapshot is None:
        print(
            f"No snapshot {str(which)!r} found for session {session!r}.",
            file=sys.stderr,
        )
        return 1

    resume_sessions = _resolve_resume_flag(args)
    resolved_bin = _resolve_script_bin(script_bin)
    try:
        kdl = build_restore_kdl(
            snapshot,
            cfg,
            resume_sessions=resume_sessions,
            script_bin=resolved_bin,
            config_override=config_override,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    dry_run = bool(getattr(args, "dry_run", False))
    if dry_run:
        redacted = _stream_on(session)
        shown_kdl = kdl
        if redacted:
            from panemog.redact import STREAM_OFF_HINT

            shown_kdl = (
                f"// layout hidden in stream mode (it names folders and titles); {STREAM_OFF_HINT}\n"
            )
        if as_json:
            payload = {
                "session": session,
                "snapshot_id": str(snapshot.get("id") or str(which)),
                "resume_sessions": resume_sessions,
                "pane_count": len(snapshot.get("panes") or []),
                "kdl": shown_kdl,
            }
            if redacted:
                payload["redacted"] = True
            print(json.dumps(payload, indent=2))
        else:
            sys.stdout.write(shown_kdl)
        return 0

    try:
        zellij_bin, _ = check_zellij()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    fresh = bool(getattr(args, "fresh", False) or getattr(args, "force", False))
    existing = dict(list_sessions())
    if session in existing:
        is_exited = existing[session]
        if is_exited or fresh:
            if not is_exited:
                if os.environ.get("ZELLIJ_SESSION_NAME") == session:
                    print(
                        f"Already inside active Zellij session {session!r}; "
                        "exit it or use -s <name> to restore elsewhere.",
                        file=sys.stderr,
                    )
                    return 1
                subprocess.run(
                    [zellij_bin, "kill-session", session],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            delete_session(session)
        else:
            print(
                f"Session {session!r} is already running. "
                "Use --fresh to replace it or -s <name> to restore into a new session.",
                file=sys.stderr,
            )
            return 1

    layout_dir = state_dir() / "layouts"
    layout_path = layout_dir / f"{_safe_session(session)}-restore.kdl"
    _atomic_write_text(layout_path, kdl)

    if as_json:
        print(
            json.dumps(
                {
                    "session": session,
                    "snapshot_id": str(snapshot.get("id") or str(which)),
                    "resume_sessions": resume_sessions,
                    "layout_path": str(layout_path),
                },
                indent=2,
            )
        )

    export_config_env(config_override)
    os.execvp(
        zellij_bin,
        [
            zellij_bin,
            "--new-session-with-layout",
            str(layout_path),
            "--session",
            session,
        ],
    )
    return 0
