"""Atomic per-pane state persistence and debug logging."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def state_dir() -> Path:
    """Return the root cache/state directory for panemog."""
    env_dir = os.environ.get("PANEMOG_STATE_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".cache" / "panemog"


def _safe_segment(value: str) -> str:
    cleaned = "".join(c for c in value if c.isalnum() or c in "-_.")
    return cleaned or "default"


def pane_state_path(session: str, pane_id: str) -> Path:
    """Return the JSON state file path for a specific session + pane ID."""
    return (
        state_dir()
        / "panes"
        / _safe_segment(session or "default")
        / f"{_safe_segment(pane_id)}.json"
    )


def load_pane_state(session: str, pane_id: str) -> dict[str, Any]:
    """Load state for a pane; returns empty dict if missing or corrupt."""
    path = pane_state_path(session, pane_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_pane_state(session: str, pane_id: str, state: dict[str, Any]) -> None:
    """Atomically write pane state JSON to disk."""
    machine = os.environ.get("PANEMOG_MACHINE")
    if machine and normalize_pane_id(pane_id) == normalize_pane_id(os.environ.get("ZELLIJ_PANE_ID", "")):
        # A hook replayed from a remote pane: handlers that rebuild state keep where it runs.
        state.setdefault("machine", machine)
        state.setdefault("remote_cwd", os.environ.get("PANEMOG_REMOTE_CWD", ""))
    path = pane_state_path(session, pane_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    import tempfile

    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def delete_pane_state(session: str, pane_id: str) -> None:
    """Delete a pane's state file if present."""
    try:
        pane_state_path(session, pane_id).unlink()
    except OSError:
        pass


def normalize_pane_id(pane_id: str | int) -> str:
    """Normalize a Zellij pane ID by stripping an optional ``terminal_`` prefix."""
    raw = str(pane_id).strip()
    if raw.startswith("terminal_"):
        return raw[len("terminal_") :]
    return raw


def _stale_pane_files(
    session: str, live_pane_ids: set[str] | list[str]
) -> list[tuple[str, Path]]:
    """Return ``(pane_id, path)`` pairs for saved state files not in ``live_pane_ids``."""
    normalized_live = {
        norm
        for pid in live_pane_ids
        if (norm := normalize_pane_id(pid))
    }
    if not normalized_live:
        return []

    session_dir = state_dir() / "panes" / _safe_segment(session or "default")
    if not session_dir.is_dir():
        return []

    stale: list[tuple[str, Path]] = []
    for path in sorted(session_dir.glob("*.json")):
        raw_id = ""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_id = str(data.get("pane_id") or "").strip()
        except (OSError, ValueError):
            raw_id = ""
        pane_id = raw_id or path.stem
        if normalize_pane_id(pane_id) not in normalized_live:
            stale.append((pane_id, path))
    return stale


def list_stale_pane_states(
    session: str, live_pane_ids: set[str] | list[str]
) -> list[str]:
    """Return pane IDs for orphaned state files not present in ``live_pane_ids``."""
    return [pane_id for pane_id, _ in _stale_pane_files(session, live_pane_ids)]


def prune_stale_pane_states(
    session: str, live_pane_ids: set[str] | list[str]
) -> list[str]:
    """Remove orphaned pane state JSON files not in ``live_pane_ids``.

    Normalizes ``terminal_`` prefixes on both sides and becomes a no-op when
    ``live_pane_ids`` is empty so a transient empty ``list_panes()`` result
    never wipes valid pane states.
    """
    pruned: list[str] = []
    for pane_id, path in _stale_pane_files(session, live_pane_ids):
        try:
            path.unlink()
            pruned.append(pane_id)
            log(f"[{session or 'default'}] pruned stale pane state {pane_id!r}")
        except OSError:
            pass
    return pruned


def list_pane_states(session: str | None = None) -> list[dict[str, Any]]:
    """List saved pane state dicts, optionally filtered to one session."""
    root = state_dir() / "panes"
    if not root.is_dir():
        return []
    dirs = [root / _safe_segment(session)] if session else sorted(root.iterdir())
    results: list[dict[str, Any]] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    results.append(data)
            except (OSError, ValueError):
                pass
    return results


def log(msg: str) -> None:
    """Append a timestamped diagnostic line to the panemog log file."""
    try:
        root = state_dir()
        root.mkdir(parents=True, exist_ok=True)
        with (root / "log").open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass
