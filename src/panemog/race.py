"""Parallel Race / Best-of-N Arena (`mog race`) across isolated Git worktrees."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid

from panemog.config import format_pane_title, load_config
from panemog.diffview import _parse_numstat, _parse_status_porcelain, _read_untracked_lines
from panemog.sender import format_terminal_pane_id
from panemog.state import (
    _safe_segment,
    delete_pane_state,
    list_pane_states,
    load_pane_state,
    log,
    normalize_pane_id,
    state_dir,
)
from panemog.worktrees import (
    _resolve_main_repo_root,
    find_repo_root,
    sanitize_branch_dir,
)
from panemog.zellij import (
    build_new_pane_cmd,
    close_pane,
    dump_screen,
    extract_live_pane_ids,
    list_panes,
    new_pane,
    write_bytes,
    write_chars,
)

__all__ = [
    "build_race_parser",
    "clean_race",
    "cmd_race",
    "configure_race_parser",
    "judge_race",
    "load_race_state",
    "parse_race_agents",
    "pick_race_winner",
    "poll_pane_ready",
    "race_state_path",
    "race_status",
    "start_race",
]

DEFAULT_RACE_AGENTS = ["claude", "codex"]
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_FAILED_WORD_RE = re.compile(r"\b(\d+)\s+(?:failed|failing)\b", re.IGNORECASE)
_FAILED_EQ_RE = re.compile(r"\bfailures?=(\d+)\b", re.IGNORECASE)
_ERRORS_EQ_RE = re.compile(r"\berrors?=(\d+)\b", re.IGNORECASE)
_CARGO_FAIL_RE = re.compile(
    r"test result:\s*FAILED\.\s*\d+\s+passed;\s*(\d+)\s+failed",
    re.IGNORECASE,
)
_GO_FAIL_RE = re.compile(r"^---\s+FAIL:", re.MULTILINE)


def race_state_path(session: str) -> Path:
    """Return the JSON race state file path for ``session``."""
    safe_session = _safe_segment(session or "default")
    return state_dir() / "races" / f"{safe_session}.json"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a JSON object to ``path`` using mkstemp + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-race-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_race_state(session: str) -> dict[str, Any] | None:
    """Load the persisted race record for ``session``, or ``None`` if absent/corrupt."""
    path = race_state_path(session)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _require_race(session: str, race_id: str | None = None) -> dict[str, Any]:
    """Load the active race record for ``session`` or raise a clear ``ValueError``."""
    data = load_race_state(session)
    if not data or not isinstance(data.get("contestants"), list):
        raise ValueError(f"No active race found for session {session!r}.")
    if race_id is not None:
        wanted = str(race_id).strip()
        stored_id = str(data.get("race_id") or "").strip()
        if not wanted or stored_id != wanted:
            raise ValueError(
                f"Race {wanted!r} not found in session {session!r} "
                f"(active: {stored_id or 'none'})."
            )
    return data


def _resolve_panemog_bin_local(explicit: str | None = None) -> str:
    """Locate the ``mog`` or ``panemog`` executable without importing ``panemog.cli``."""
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


def _default_race_agents(cfg: dict[str, Any]) -> list[str]:
    """Return the first two distinct agents from ``cfg['grid']['rows']``, or ``['claude', 'codex']``."""
    distinct: list[str] = []
    rows = cfg.get("grid", {}).get("rows") if isinstance(cfg, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, list):
                continue
            for item in row:
                if isinstance(item, str) and item.strip():
                    name = item.strip()
                    if name not in distinct:
                        distinct.append(name)
                    if len(distinct) >= 2:
                        return distinct
    return list(DEFAULT_RACE_AGENTS)


def parse_race_agents(
    spec: str | list[str] | None,
    cfg: dict[str, Any],
) -> list[str]:
    """Parse an agent spec such as ``'claude,codex'`` or ``'claude:2,codex'`` into a list."""
    if spec is None or (isinstance(spec, str) and not spec.strip()):
        return _default_race_agents(cfg)

    if isinstance(spec, str):
        raw_items = [spec]
    elif isinstance(spec, list):
        if not spec:
            raise ValueError("Agent specification must include at least one agent.")
        raw_items = [str(item) for item in spec]
    else:
        raise ValueError("Agent specification must be a string, list, or None.")

    agents: list[str] = []
    for item in raw_items:
        for raw_part in item.split(","):
            part = raw_part.strip()
            if not part:
                continue
            if ":" in part:
                name, count_str = part.split(":", 1)
                name = name.strip()
                if not name:
                    raise ValueError(f"Missing agent name in {part!r}.")
                try:
                    count = int(count_str.strip())
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid agent repeat count in {part!r}."
                    ) from exc
                if count < 1:
                    raise ValueError(f"Agent count must be >= 1 for {name!r}.")
                agents.extend([name] * count)
            else:
                agents.append(part)

    if not agents:
        raise ValueError("Agent specification must include at least one agent.")
    return agents


def _run_git(
    repo_or_wt: Path | str,
    args: Sequence[str],
    *,
    timeout: float = 15.0,
) -> subprocess.CompletedProcess[str] | None:
    """Run ``git -C <repo_or_wt> ...`` with stdin detached; returns None on OS/timeout error."""
    try:
        return subprocess.run(
            ["git", "-C", str(repo_or_wt), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _race_worktree_base(repo_root: Path) -> Path:
    """Return sibling ``<repo>.worktrees`` directory for race worktrees."""
    if repo_root.name:
        return repo_root.parent / f"{repo_root.name}.worktrees"
    return Path(f"{repo_root}.worktrees")


def _contestant_branch(race_id: str, idx: int, agent: str) -> str:
    """Build sanitized contestant branch name ``mog/race-<race_id>-<idx>-<agent>``."""
    safe_id = sanitize_branch_dir(race_id)
    safe_agent = sanitize_branch_dir(agent)
    return f"mog/race-{safe_id}-{idx}-{safe_agent}"


def _contestant_worktree(repo_root: Path, race_id: str, idx: int, agent: str) -> Path:
    """Build sanitized contestant worktree path under sibling ``<repo>.worktrees``."""
    safe_id = sanitize_branch_dir(race_id)
    safe_agent = sanitize_branch_dir(agent)
    return _race_worktree_base(repo_root) / f"race-{safe_id}-{idx}-{safe_agent}"


def _build_pane_argv(
    panemog_bin: str,
    agent: str,
    slot: int,
    wt_path: Path,
    *,
    config_override: str | Path | None = None,
) -> list[str]:
    cmd = [
        panemog_bin,
        "_pane",
        "--agent",
        agent,
        "--slot",
        str(slot),
        "--cwd",
        str(wt_path),
    ]
    if config_override:
        cmd.extend(["--config", str(config_override)])
    return cmd


def _build_pane_cmd_preview(
    session: str,
    pane_argv: Sequence[str],
    wt_path: Path,
    pane_name: str,
) -> list[str]:
    try:
        return build_new_pane_cmd(
            session,
            pane_argv,
            cwd=str(wt_path),
            name=pane_name,
        )
    except RuntimeError:
        return build_new_pane_cmd(
            session,
            pane_argv,
            cwd=str(wt_path),
            name=pane_name,
            binary="zellij",
        )


def poll_pane_ready(
    session: str | None,
    pane_id: str,
    *,
    timeout: float = 3.0,
    poll_interval: float = 0.2,
    settle_seconds: float = 0.2,
    sleep_fn: Callable[[float], Any] | None = None,
) -> bool:
    """Poll until a newly spawned Zellij pane renders output or reports ready state."""
    if not pane_id or not str(pane_id).strip():
        return False
    if timeout <= 0:
        return True

    sleeper = sleep_fn or time.sleep
    term_id = format_terminal_pane_id(pane_id) or str(pane_id).strip()
    norm_id = normalize_pane_id(pane_id)
    session_name = session or "default"
    step = max(0.05, float(poll_interval))
    deadline = time.monotonic() + float(timeout)

    while True:
        screen = ""
        try:
            screen = dump_screen(session, term_id) or ""
        except RuntimeError:
            screen = ""

        stripped = screen.strip()
        if stripped:
            if settle_seconds > 0:
                remaining = max(0.0, deadline - time.monotonic())
                if remaining > 0:
                    sleeper(min(float(settle_seconds), remaining))
            return True

        st = load_pane_state(session_name, norm_id) or load_pane_state(
            session_name, term_id
        )
        status = str(st.get("status") or "").strip().lower()
        if status in ("idle", "ready", "done"):
            return True

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False

        if not st:
            try:
                live = list_panes(session)
            except RuntimeError:
                live = []
            if not live:
                return False

        sleeper(min(step, remaining))


def _rollback_started_contestants(
    session: str,
    repo_root: Path,
    created: Sequence[dict[str, Any]],
) -> None:
    """Best-effort cleanup if ``start_race`` fails partway through setup."""
    for item in created:
        pane_id = str(item.get("pane_id") or "").strip()
        if pane_id:
            try:
                close_pane(session, format_terminal_pane_id(pane_id) or pane_id)
            except Exception:
                pass
            norm = normalize_pane_id(pane_id)
            if norm:
                delete_pane_state(session, norm)
        if item.get("worktree_created"):
            wt_path = str(item.get("worktree") or "")
            branch = str(item.get("branch") or "")
            if wt_path:
                _run_git(repo_root, ["worktree", "remove", "--force", wt_path], timeout=15.0)
            if branch:
                _run_git(repo_root, ["branch", "-D", branch], timeout=10.0)
    _run_git(repo_root, ["worktree", "prune"], timeout=10.0)
    try:
        _race_worktree_base(repo_root).rmdir()
    except OSError:
        pass


def _play_cue_safe(cue: str, cfg: dict[str, Any]) -> None:
    try:
        from panemog.atari_sfx import play_cue

        play_cue(cue, cfg)
    except Exception:
        pass


def start_race(
    cfg: dict[str, Any],
    session: str,
    prompt: str,
    *,
    agents: str | list[str] | None = None,
    cwd: str | Path | None = None,
    base_ref: str = "HEAD",
    test_cmd: str = "",
    dry_run: bool = False,
    stagger_ms: float = 150,
    panemog_bin: str | None = None,
    config_override: str | Path | None = None,
    settle_timeout: float = 3.0,
    sleep_fn: Callable[[float], Any] | None = None,
) -> dict[str, Any]:
    """Create isolated worktrees, launch race agent panes, and dispatch ``prompt``."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Race prompt cannot be empty.")

    try:
        stagger_val = float(stagger_ms)
    except (TypeError, ValueError) as exc:
        raise ValueError("stagger_ms must be a non-negative number.") from exc
    if not math.isfinite(stagger_val) or stagger_val < 0:
        raise ValueError("stagger_ms must be >= 0.")

    agent_list = parse_race_agents(agents, cfg)
    start_dir = (
        Path(cwd).expanduser().resolve()
        if cwd is not None
        else Path(os.getcwd()).expanduser().resolve()
    )
    repo_root = find_repo_root(start_dir)
    if repo_root is None:
        raise ValueError(f"Not inside a Git repository: {start_dir}")
    repo_root = _resolve_main_repo_root(repo_root)

    base_ref_clean = (base_ref or "HEAD").strip() or "HEAD"
    race_id = uuid.uuid4().hex[:8]
    created_at = time.time()
    resolved_bin = _resolve_panemog_bin_local(panemog_bin)

    contestants: list[dict[str, Any]] = []
    for idx, agent in enumerate(agent_list, start=1):
        branch = _contestant_branch(race_id, idx, agent)
        wt_path = _contestant_worktree(repo_root, race_id, idx, agent)
        pane_argv = _build_pane_argv(
            resolved_bin,
            agent,
            idx,
            wt_path,
            config_override=config_override,
        )
        pane_name = format_pane_title(cfg, agent, "fresh", f"race #{idx} · {agent}")
        pane_cmd = _build_pane_cmd_preview(session, pane_argv, wt_path, pane_name)
        contestants.append(
            {
                "index": idx,
                "slot": idx,
                "agent": agent,
                "branch": branch,
                "worktree": str(wt_path),
                "pane_id": "",
                "pane_name": pane_name,
                "pane_argv": pane_argv,
                "pane_cmd": pane_cmd,
                "ready": False,
                "prompt_sent": False,
            }
        )

    if dry_run:
        return {
            "race_id": race_id,
            "session": session,
            "repo_root": str(repo_root),
            "base_ref": base_ref_clean,
            "base_commit": "",
            "prompt": prompt,
            "test_cmd": str(test_cmd or ""),
            "created_at": created_at,
            "dry_run": True,
            "contestants": [
                {
                    "index": c["index"],
                    "slot": c["slot"],
                    "agent": c["agent"],
                    "branch": c["branch"],
                    "worktree": c["worktree"],
                    "pane_id": "",
                    "pane_cmd": c["pane_cmd"],
                    "ready": False,
                    "prompt_sent": False,
                }
                for c in contestants
            ],
        }

    base_commit = ""
    rev_res = _run_git(
        repo_root,
        ["rev-parse", "--verify", "--quiet", f"{base_ref_clean}^{{commit}}"],
        timeout=5.0,
    )
    if rev_res is not None and rev_res.returncode == 0:
        cand = (rev_res.stdout or "").strip()
        if _HEX_SHA_RE.match(cand):
            base_commit = cand

    created_records: list[dict[str, Any]] = []
    try:
        for c in contestants:
            wt_path = Path(c["worktree"])
            wt_path.parent.mkdir(parents=True, exist_ok=True)
            add_res = _run_git(
                repo_root,
                ["worktree", "add", "-b", c["branch"], str(wt_path), base_ref_clean],
                timeout=30.0,
            )
            if add_res is None or add_res.returncode != 0:
                err = (
                    (add_res.stderr or add_res.stdout or "").strip()
                    if add_res is not None
                    else "git worktree add failed"
                )
                raise RuntimeError(
                    f"Failed to create race worktree {wt_path} [{c['branch']}]: {err}"
                )
            c["worktree_created"] = True
            created_records.append(c)

        for c in contestants:
            ok, pane_id_or_err = new_pane(
                session,
                c["pane_argv"],
                cwd=c["worktree"],
                name=c["pane_name"],
            )
            if not ok:
                raise RuntimeError(
                    f"Failed to spawn race pane for {c['agent']!r} in {session!r}: "
                    f"{pane_id_or_err or 'new-pane failed'}"
                )
            raw_id = (pane_id_or_err or "").strip()
            c["pane_id"] = format_terminal_pane_id(raw_id) or raw_id
    except Exception:
        _rollback_started_contestants(session, repo_root, created_records)
        raise

    sleeper = sleep_fn or time.sleep
    delay_sec = stagger_val / 1000.0
    send_targets = [c for c in contestants if c["pane_id"]]
    for pos, c in enumerate(send_targets):
        term_id = c["pane_id"]
        c["ready"] = bool(
            poll_pane_ready(
                session,
                term_id,
                timeout=settle_timeout,
                sleep_fn=sleeper,
            )
        )
        ok_chars = bool(write_chars(session, term_id, prompt))
        ok_enter = bool(write_bytes(session, term_id, 13)) if ok_chars else False
        c["prompt_sent"] = ok_chars and ok_enter
        if delay_sec > 0 and pos < len(send_targets) - 1:
            sleeper(delay_sec)

    stored_contestants = [
        {
            "index": c["index"],
            "slot": c["slot"],
            "agent": c["agent"],
            "branch": c["branch"],
            "worktree": c["worktree"],
            "pane_id": c["pane_id"],
            "ready": c["ready"],
            "prompt_sent": c["prompt_sent"],
        }
        for c in contestants
    ]
    record: dict[str, Any] = {
        "race_id": race_id,
        "session": session,
        "repo_root": str(repo_root),
        "base_ref": base_ref_clean,
        "base_commit": base_commit,
        "prompt": prompt,
        "test_cmd": str(test_cmd or ""),
        "created_at": created_at,
        "winner": None,
        "contestants": stored_contestants,
    }
    _atomic_write_json(race_state_path(session), record)
    log(
        f"[{session}] started race {race_id} with {len(stored_contestants)} contestant(s) "
        f"in {repo_root}"
    )

    _play_cue_safe("pane_add", cfg)
    if any(c["prompt_sent"] for c in stored_contestants):
        _play_cue_safe("working", cfg)

    return {**record, "dry_run": False}


def _collect_worktree_diffstats(wt_path: Path, diff_ref: str) -> dict[str, Any]:
    """Collect ``files_changed``, ``insertions``, ``deletions``, and ``dirty`` for a worktree."""
    if not str(wt_path).strip():
        return {
            "files_changed": 0,
            "insertions": 0,
            "deletions": 0,
            "dirty": False,
        }

    numstat_res = _run_git(wt_path, ["diff", "--numstat", diff_ref], timeout=10.0)
    numstat_map = (
        _parse_numstat(numstat_res.stdout or "")
        if numstat_res is not None and numstat_res.returncode == 0
        else {}
    )

    status_res = _run_git(wt_path, ["status", "--porcelain"], timeout=10.0)
    status_entries = (
        _parse_status_porcelain(status_res.stdout or "")
        if status_res is not None and status_res.returncode == 0
        else []
    )

    changed_paths: set[str] = set(numstat_map.keys())
    insertions = sum(ins for ins, _ in numstat_map.values())
    deletions = sum(dels for _, dels in numstat_map.values())

    for st_code, rel_path in status_entries:
        if rel_path in changed_paths:
            continue
        changed_paths.add(rel_path)
        if st_code == "??":
            lines = _read_untracked_lines(wt_path, rel_path)
            if lines is not None:
                insertions += len(lines)

    return {
        "files_changed": len(changed_paths),
        "insertions": insertions,
        "deletions": deletions,
        "dirty": bool(status_entries),
    }


def _build_pane_maps(
    session: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], bool]:
    """Return ``(live_by_id, state_by_id, zellij_reachable)``."""
    live_by_id: dict[str, dict[str, Any]] = {}
    reachable = False
    try:
        panes = list_panes(session)
        reachable = bool(panes)
        for pane in panes:
            if pane.get("is_plugin") or pane.get("is_suppressed"):
                continue
            raw_id = pane.get("id")
            if raw_id is None:
                continue
            norm = normalize_pane_id(raw_id)
            if norm:
                live_by_id[norm] = pane
    except RuntimeError:
        reachable = False

    state_by_id: dict[str, dict[str, Any]] = {}
    for st in list_pane_states(session):
        if not isinstance(st, dict):
            continue
        norm = normalize_pane_id(st.get("pane_id") or "")
        if norm:
            state_by_id[norm] = st
    return live_by_id, state_by_id, reachable


def race_status(
    cfg: dict[str, Any],
    session: str,
    *,
    race_id: str | None = None,
) -> dict[str, Any]:
    """Return live pane status, git diffstats, and stored judge results for a race."""
    del cfg  # Signature parity with other race operations.
    race = _require_race(session, race_id=race_id)
    live_by_id, state_by_id, zellij_reachable = _build_pane_maps(session)
    diff_ref = str(race.get("base_commit") or race.get("base_ref") or "HEAD")

    rows: list[dict[str, Any]] = []
    for idx, c in enumerate(race["contestants"], start=1):
        slot_index = int(c.get("index") or idx)
        raw_pane_id = str(c.get("pane_id") or "").strip()
        norm_id = normalize_pane_id(raw_pane_id) if raw_pane_id else ""
        st = state_by_id.get(norm_id, {}) if norm_id else {}
        live_pane = live_by_id.get(norm_id) if norm_id else None

        if not raw_pane_id:
            pane_status = "-"
        elif st.get("status"):
            if zellij_reachable and live_pane is None:
                pane_status = "closed"
            else:
                pane_status = str(st["status"])
        elif zellij_reachable:
            pane_status = "alive" if live_pane is not None else "closed"
        else:
            pane_status = "-"

        wt_str = str(c.get("worktree") or "")
        stats = _collect_worktree_diffstats(Path(wt_str), diff_ref)
        judge = c.get("judge") if isinstance(c.get("judge"), dict) else {}

        rows.append(
            {
                "index": slot_index,
                "agent": str(c.get("agent") or "-"),
                "pane_id": raw_pane_id,
                "branch": str(c.get("branch") or ""),
                "worktree": wt_str,
                "pane_status": pane_status,
                "files_changed": stats["files_changed"],
                "insertions": stats["insertions"],
                "deletions": stats["deletions"],
                "dirty": stats["dirty"],
                "judge_ok": judge.get("ok"),
                "judge_rc": judge.get("returncode"),
                "judge_ms": judge.get("duration_ms"),
            }
        )

    return {
        "race_id": race["race_id"],
        "session": str(race.get("session") or session),
        "repo_root": str(race.get("repo_root") or ""),
        "base_ref": str(race.get("base_ref") or "HEAD"),
        "prompt": str(race.get("prompt") or ""),
        "test_cmd": str(race.get("test_cmd") or ""),
        "created_at": race.get("created_at"),
        "winner": race.get("winner"),
        "contestants": rows,
    }


def _tail_lines(text: str, limit: int = 20) -> str:
    if not text:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-limit:]) if limit > 0 else ""


def _coerce_output_text(val: str | bytes | None) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return val


def _extract_failed_count(
    returncode: int,
    stdout_text: str,
    stderr_text: str,
    *,
    timed_out: bool,
) -> int | None:
    if returncode == 0 and not timed_out:
        return 0
    combined = f"{stdout_text}\n{stderr_text}"

    eq_fail = _FAILED_EQ_RE.findall(combined)
    eq_err = _ERRORS_EQ_RE.findall(combined)
    if eq_fail or eq_err:
        return sum(int(x) for x in eq_fail) + sum(int(x) for x in eq_err)

    cargo_matches = _CARGO_FAIL_RE.findall(combined)
    if cargo_matches:
        return int(cargo_matches[-1])

    word_matches = _FAILED_WORD_RE.findall(combined)
    if word_matches:
        return int(word_matches[-1])

    go_fails = _GO_FAIL_RE.findall(combined)
    if go_fails:
        return len(go_fails)

    return None


def _judge_rank_key(entry: dict[str, Any]) -> tuple[int, int, int, float, int]:
    ok_rank = 0 if entry["ok"] else 1
    timeout_rank = 1 if entry["timed_out"] else 0
    failed = entry["failed_count"]
    if entry["ok"]:
        fail_rank = 0
    elif failed is not None:
        fail_rank = int(failed)
    else:
        fail_rank = 10**9 + abs(int(entry["returncode"]))
    return (
        ok_rank,
        timeout_rank,
        fail_rank,
        float(entry["duration_ms"]),
        int(entry["index"]),
    )


def judge_race(
    cfg: dict[str, Any],
    session: str,
    *,
    race_id: str | None = None,
    test_cmd: str | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Run ``test_cmd`` inside each contestant's worktree, save judge results, and rank them."""
    race = _require_race(session, race_id=race_id)
    override_cmd = str(test_cmd).strip() if test_cmd is not None else ""
    cmd = override_cmd or str(race.get("test_cmd") or "").strip()
    if not cmd:
        raise ValueError("No test command configured. Pass --test <cmd> or set one on start.")

    try:
        timeout_val = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout must be a positive number.") from exc
    if not math.isfinite(timeout_val) or timeout_val <= 0:
        raise ValueError("timeout must be > 0.")

    shell_bin = "/bin/zsh" if os.path.isfile("/bin/zsh") else (os.environ.get("SHELL") or "/bin/sh")
    diff_ref = str(race.get("base_commit") or race.get("base_ref") or "HEAD")
    judged_at = time.time()

    results: list[dict[str, Any]] = []
    for idx, c in enumerate(race["contestants"], start=1):
        slot_index = int(c.get("index") or idx)
        wt_cwd = str(c.get("worktree") or "")

        t0 = time.monotonic()
        timed_out = False
        try:
            proc = subprocess.run(
                [shell_bin, "-lc", cmd],
                cwd=wt_cwd or None,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_val,
            )
            rc = int(proc.returncode)
            stdout_text = proc.stdout or ""
            stderr_text = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            rc = 124
            stdout_text = _coerce_output_text(exc.stdout)
            stderr_text = _coerce_output_text(exc.stderr)
            if not stderr_text.strip():
                stderr_text = f"Command timed out after {timeout_val}s"
        except OSError as exc:
            rc = 127
            stdout_text = ""
            stderr_text = str(exc)

        duration_ms = round((time.monotonic() - t0) * 1000.0, 1)
        ok = (rc == 0) and not timed_out
        failed_count = _extract_failed_count(
            rc, stdout_text, stderr_text, timed_out=timed_out
        )
        stdout_tail = _tail_lines(stdout_text, 20)
        stderr_tail = _tail_lines(stderr_text, 20)

        short_res = _run_git(wt_cwd, ["diff", "--shortstat", diff_ref], timeout=10.0)
        diff_shortstat = (
            (short_res.stdout or "").strip()
            if short_res is not None and short_res.returncode == 0
            else ""
        )

        judge_record = {
            "ok": ok,
            "returncode": rc,
            "duration_ms": duration_ms,
            "failed_count": failed_count,
            "timed_out": timed_out,
            "stdout_tail": stdout_tail,
            "stderr_tail": stderr_tail,
            "diff_shortstat": diff_shortstat,
            "test_cmd": cmd,
            "judged_at": judged_at,
        }
        c["judge"] = judge_record

        results.append(
            {
                "index": slot_index,
                "agent": str(c.get("agent") or "-"),
                "pane_id": str(c.get("pane_id") or ""),
                "branch": str(c.get("branch") or ""),
                "worktree": wt_cwd,
                **judge_record,
            }
        )

    ranked = sorted(results, key=_judge_rank_key)
    for rank_num, entry in enumerate(ranked, start=1):
        entry["rank"] = rank_num

    if not race.get("test_cmd"):
        race["test_cmd"] = cmd
    race["last_judged_at"] = judged_at
    _atomic_write_json(race_state_path(session), race)

    any_passed = any(r["ok"] for r in ranked)
    _play_cue_safe("overdrive" if any_passed else "waiting", cfg)

    return {
        "race_id": race["race_id"],
        "session": str(race.get("session") or session),
        "test_cmd": cmd,
        "any_passed": any_passed,
        "recommended_winner": ranked[0] if ranked and ranked[0]["ok"] else None,
        "ranked": ranked,
        "contestants": ranked,
    }


def _resolve_winner_contestant(
    race: dict[str, Any],
    winner: str,
) -> dict[str, Any]:
    """Resolve ``winner`` by 1-based index, ``pane_id``, branch, or unique agent name."""
    selector = str(winner or "").strip()
    if not selector:
        raise ValueError("Winner selector cannot be empty.")

    contestants: list[dict[str, Any]] = list(race.get("contestants") or [])
    if not contestants:
        raise ValueError(f"Race {race.get('race_id')!r} has no contestants.")

    if selector.isascii() and selector.isdigit():
        wanted_idx = int(selector)
        for c in contestants:
            if int(c.get("index") or 0) == wanted_idx:
                return c

    norm_selector = normalize_pane_id(selector)
    if norm_selector:
        pane_matches = [
            c
            for c in contestants
            if str(c.get("pane_id") or "").strip()
            and normalize_pane_id(c["pane_id"]) == norm_selector
        ]
        if len(pane_matches) == 1:
            return pane_matches[0]
        if len(pane_matches) > 1:
            raise ValueError(f"Ambiguous pane selector {winner!r}.")

    branch_matches = [
        c for c in contestants if str(c.get("branch") or "").strip() == selector
    ]
    if len(branch_matches) == 1:
        return branch_matches[0]

    lower_sel = selector.lower()
    agent_matches = [
        c
        for c in contestants
        if str(c.get("agent") or "").strip().lower() == lower_sel
    ]
    if len(agent_matches) == 1:
        return agent_matches[0]
    if len(agent_matches) > 1:
        indices = [int(c.get("index") or 0) for c in agent_matches]
        raise ValueError(
            f"Ambiguous winner agent {winner!r}: matches contestants {indices}. "
            "Specify contestant index or pane_id."
        )

    raise ValueError(
        f"Winner {winner!r} did not match any contestant in race {race.get('race_id')!r}."
    )


def _close_race_pane_safe(session: str, pane_id: str) -> bool:
    """Close a race pane if present and remove its saved pane state."""
    if not pane_id:
        return False
    term_id = format_terminal_pane_id(pane_id) or pane_id
    norm_id = normalize_pane_id(pane_id)
    try:
        closed = bool(close_pane(session, term_id))
    except RuntimeError:
        closed = False
    if closed and norm_id:
        delete_pane_state(session, norm_id)
    return closed


def _remove_worktree_and_branch(
    repo_root: Path,
    wt_path: Path,
    branch: str,
    *,
    force: bool,
) -> tuple[bool, bool, str | None, bool]:
    """Remove a git worktree and optionally delete its branch.

    Returns ``(worktree_removed, branch_deleted, error_msg, branch_kept_unmerged)``.
    """
    wt_args = ["worktree", "remove"]
    if force:
        wt_args.append("--force")
    wt_args.append(str(wt_path))

    wt_removed = False
    error_msg: str | None = None
    rm_res = _run_git(repo_root, wt_args, timeout=20.0)
    if rm_res is not None and rm_res.returncode == 0:
        wt_removed = True
    elif not wt_path.exists():
        wt_removed = True
    else:
        err = (
            (rm_res.stderr or rm_res.stdout or "").strip()
            if rm_res is not None
            else "git worktree remove failed"
        )
        error_msg = err or f"Failed to remove worktree {wt_path}"

    branch_deleted = False
    branch_kept_unmerged = False
    if branch and wt_removed:
        br_flag = "-D" if force else "-d"
        br_res = _run_git(repo_root, ["branch", br_flag, branch], timeout=10.0)
        if br_res is not None and br_res.returncode == 0:
            branch_deleted = True
        elif br_res is not None:
            br_err = (br_res.stderr or br_res.stdout or "").strip()
            if "not fully merged" in br_err.lower():
                branch_kept_unmerged = True

    return wt_removed, branch_deleted, error_msg, branch_kept_unmerged


def pick_race_winner(
    cfg: dict[str, Any],
    session: str,
    winner: str,
    *,
    race_id: str | None = None,
    clean_losers: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge the winning contestant branch cleanly into ``repo_root`` and optionally clean losers."""
    del cfg
    race = _require_race(session, race_id=race_id)
    repo_root = Path(str(race["repo_root"]))
    winner_c = _resolve_winner_contestant(race, winner)
    winner_idx = int(winner_c.get("index") or 1)
    winner_agent = str(winner_c.get("agent") or "agent")
    winner_branch = str(winner_c.get("branch") or "")
    winner_wt = str(winner_c.get("worktree") or "")

    status_res = _run_git(repo_root, ["status", "--porcelain"], timeout=10.0)
    if status_res is None or status_res.returncode != 0:
        err = (
            (status_res.stderr or status_res.stdout or "").strip()
            if status_res is not None
            else "git status failed"
        )
        raise RuntimeError(f"Failed to check repository cleanliness in {repo_root}: {err}")
    is_dirty = bool((status_res.stdout or "").strip())

    wt_status_res = _run_git(winner_wt, ["status", "--porcelain"], timeout=10.0)
    winner_dirty = bool(
        wt_status_res is not None
        and wt_status_res.returncode == 0
        and (wt_status_res.stdout or "").strip()
    )

    merge_msg = (
        f"Merge panemog race winner {winner_agent} "
        f"(race {race['race_id']}, slot {winner_idx})"
    )

    if dry_run:
        losers_preview = [
            {
                "index": int(c.get("index") or 0),
                "agent": str(c.get("agent") or ""),
                "branch": str(c.get("branch") or ""),
                "worktree": str(c.get("worktree") or ""),
                "pane_id": str(c.get("pane_id") or ""),
            }
            for c in race["contestants"]
            if int(c.get("index") or 0) != winner_idx
        ]
        return {
            "race_id": race["race_id"],
            "session": session,
            "repo_root": str(repo_root),
            "dry_run": True,
            "merged": False,
            "merge_commit": "",
            "merge_message": merge_msg,
            "repo_dirty": is_dirty,
            "winner": {
                "index": winner_idx,
                "agent": winner_agent,
                "pane_id": str(winner_c.get("pane_id") or ""),
                "branch": winner_branch,
                "worktree": winner_wt,
                "dirty": winner_dirty,
            },
            "cleaned_losers": losers_preview if clean_losers else [],
        }

    if is_dirty:
        raise RuntimeError(
            f"Repository {repo_root} has uncommitted changes; commit or stash before merging {winner_branch!r}."
        )

    merge_res = _run_git(
        repo_root,
        ["merge", "--no-ff", winner_branch, "-m", merge_msg],
        timeout=30.0,
    )
    if merge_res is None or merge_res.returncode != 0:
        err = (
            (merge_res.stderr or merge_res.stdout or "").strip()
            if merge_res is not None
            else "git merge failed"
        )
        raise RuntimeError(f"git merge --no-ff {winner_branch!r} failed: {err}")

    rev_res = _run_git(repo_root, ["rev-parse", "--short", "HEAD"], timeout=5.0)
    merge_commit = (
        (rev_res.stdout or "").strip()
        if rev_res is not None and rev_res.returncode == 0
        else ""
    )

    cleaned_losers: list[dict[str, Any]] = []
    if clean_losers:
        for c in race["contestants"]:
            if int(c.get("index") or 0) == winner_idx:
                continue
            loser_pane = str(c.get("pane_id") or "")
            loser_wt = Path(str(c.get("worktree") or ""))
            loser_branch = str(c.get("branch") or "")
            pane_closed = _close_race_pane_safe(session, loser_pane)
            wt_removed, br_deleted, err_msg, _ = _remove_worktree_and_branch(
                repo_root,
                loser_wt,
                loser_branch,
                force=True,
            )
            cleaned_losers.append(
                {
                    "index": int(c.get("index") or 0),
                    "agent": str(c.get("agent") or ""),
                    "pane_id": loser_pane,
                    "branch": loser_branch,
                    "worktree": str(loser_wt),
                    "pane_closed": pane_closed,
                    "worktree_removed": wt_removed,
                    "branch_deleted": br_deleted,
                    "error": err_msg,
                }
            )
        _run_git(repo_root, ["worktree", "prune"], timeout=10.0)
        try:
            _race_worktree_base(repo_root).rmdir()
        except OSError:
            pass

    race["winner"] = winner_idx
    race["winner_branch"] = winner_branch
    _atomic_write_json(race_state_path(session), race)
    log(f"[{session}] merged race {race['race_id']} winner slot {winner_idx} ({winner_branch})")

    return {
        "race_id": race["race_id"],
        "session": session,
        "repo_root": str(repo_root),
        "dry_run": False,
        "merged": True,
        "merge_commit": merge_commit,
        "merge_message": merge_msg,
        "repo_dirty": False,
        "winner": {
            "index": winner_idx,
            "agent": winner_agent,
            "pane_id": str(winner_c.get("pane_id") or ""),
            "branch": winner_branch,
            "worktree": winner_wt,
            "dirty": winner_dirty,
        },
        "cleaned_losers": cleaned_losers,
    }


def clean_race(
    cfg: dict[str, Any],
    session: str,
    *,
    race_id: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Close live race panes, remove race worktrees/branches, and delete the race record."""
    del cfg
    race = _require_race(session, race_id=race_id)
    repo_root = Path(str(race["repo_root"]))

    live_ids: set[str] | None = None
    try:
        panes = list_panes(session)
        live_ids = extract_live_pane_ids(panes) if panes else set()
    except RuntimeError:
        live_ids = None

    cleaned_items: list[dict[str, Any]] = []
    errors: list[str] = []
    all_worktrees_removed = True

    for idx, c in enumerate(race["contestants"], start=1):
        pane_id = str(c.get("pane_id") or "").strip()
        norm_id = normalize_pane_id(pane_id) if pane_id else ""
        pane_closed = False
        if pane_id and (live_ids is None or norm_id in live_ids):
            pane_closed = _close_race_pane_safe(session, pane_id)

        wt_path = Path(str(c.get("worktree") or ""))
        branch = str(c.get("branch") or "")
        wt_removed, br_deleted, err_msg, kept_unmerged = _remove_worktree_and_branch(
            repo_root,
            wt_path,
            branch,
            force=force,
        )
        if not wt_removed:
            all_worktrees_removed = False
        if err_msg:
            errors.append(err_msg)

        cleaned_items.append(
            {
                "index": int(c.get("index") or idx),
                "agent": str(c.get("agent") or ""),
                "pane_id": pane_id,
                "branch": branch,
                "worktree": str(wt_path),
                "pane_closed": pane_closed,
                "worktree_removed": wt_removed,
                "branch_deleted": br_deleted,
                "branch_kept_unmerged": kept_unmerged,
                "error": err_msg,
            }
        )

    _run_git(repo_root, ["worktree", "prune"], timeout=10.0)
    try:
        _race_worktree_base(repo_root).rmdir()
    except OSError:
        pass

    record_removed = False
    if all_worktrees_removed or force:
        try:
            race_state_path(session).unlink(missing_ok=True)
            record_removed = True
        except OSError as exc:
            errors.append(str(exc))

    return {
        "race_id": race["race_id"],
        "session": session,
        "repo_root": str(repo_root),
        "force": force,
        "record_removed": record_removed,
        "contestants": cleaned_items,
        "errors": errors,
    }


def configure_race_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Attach ``mog race`` arguments onto ``parser``."""
    parser.add_argument(
        "action_or_prompt",
        nargs="?",
        metavar="PROMPT|status|judge|pick|clean",
        help="Prompt to race, or subcommand ('status', 'judge', 'pick', 'clean')",
    )
    parser.add_argument(
        "extra",
        nargs="*",
        metavar="ARG",
        help="Winner selector for 'pick', or remaining prompt words",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        default=None,
        help="Prompt text to broadcast to race contestants",
    )
    parser.add_argument(
        "-a",
        "--agents",
        default=None,
        help="Comma-separated agent spec (e.g. 'claude,codex,agy' or 'claude:2,codex')",
    )
    parser.add_argument(
        "-C",
        "--cwd",
        default=argparse.SUPPRESS,
        help="Repository path / working directory",
    )
    parser.add_argument(
        "--base",
        "--base-ref",
        dest="base_ref",
        default="HEAD",
        help="Base Git ref to branch race worktrees from (default: HEAD)",
    )
    parser.add_argument(
        "-t",
        "--test",
        "--test-cmd",
        dest="test_cmd",
        default=None,
        help="Verification command to run during 'judge' (stored on start)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Timeout in seconds per contestant during 'judge' (default: 120)",
    )
    parser.add_argument(
        "--stagger-ms",
        type=float,
        default=150.0,
        help="Delay in ms between prompt sends (default: 150)",
    )
    parser.add_argument(
        "--race-id",
        default=None,
        help="Explicit race ID to inspect, judge, pick, or clean",
    )
    parser.add_argument(
        "--clean-losers",
        action="store_true",
        help="Close losing panes and remove losing worktrees/branches after 'pick'",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Force remove dirty worktrees and unmerged branches during 'clean'",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview planned worktrees, panes, or merge without applying",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument(
        "-s", "--session", default=argparse.SUPPRESS, help="Zellij session name"
    )
    parser.add_argument(
        "--config", default=argparse.SUPPRESS, help="Path to config.toml"
    )
    return parser


def build_race_parser() -> argparse.ArgumentParser:
    """Build a standalone parser matching ``mog race`` arguments."""
    parser = argparse.ArgumentParser(prog="mog race")
    return configure_race_parser(parser)


def _resolve_race_action(
    args: argparse.Namespace,
) -> tuple[str, str | None, str | None, str | None]:
    """Resolve ``cmd_race`` args into ``(action, prompt, winner, error_msg)``."""
    explicit_action = getattr(args, "race_action", None) or getattr(args, "action", None)
    raw_prompt_flag = getattr(args, "prompt", None)
    raw_winner_flag = getattr(args, "winner", None)
    first = getattr(args, "action_or_prompt", None)
    if first is None:
        first = getattr(args, "target", None)
    extra = [str(x) for x in (getattr(args, "extra", None) or [])]

    if explicit_action is not None:
        act = str(explicit_action).strip().lower()
        if act not in ("start", "status", "judge", "pick", "clean"):
            return act, None, None, f"Unknown race action: {act!r}"
        if act == "start":
            prompt_text = raw_prompt_flag if raw_prompt_flag is not None else (
                " ".join([str(first), *extra]) if first is not None else ""
            )
            if not str(prompt_text).strip():
                return "start", None, None, "Race prompt cannot be empty."
            return "start", str(prompt_text), None, None
        if act == "pick":
            winner = raw_winner_flag or (extra[0] if extra else first)
            if not winner or not str(winner).strip():
                return "pick", None, None, "Usage: mog race pick <winner>"
            return "pick", None, str(winner).strip(), None
        return act, None, None, None

    if first is not None:
        first_str = str(first)
        first_lower = first_str.strip().lower()
        if first_lower in ("status", "judge", "clean"):
            if extra:
                return (
                    first_lower,
                    None,
                    None,
                    f"Unexpected arguments for 'race {first_lower}': {' '.join(extra)}",
                )
            return first_lower, None, None, None
        if first_lower == "pick":
            winner = raw_winner_flag or (extra[0] if len(extra) == 1 else None)
            if not winner or len(extra) > 1 or not str(winner).strip():
                return "pick", None, None, "Usage: mog race pick <winner>"
            return "pick", None, str(winner).strip(), None
        if raw_prompt_flag is not None:
            return "start", None, None, "Cannot combine positional prompt with --prompt."
        prompt_text = " ".join([first_str, *extra]) if extra else first_str
        if not prompt_text.strip():
            return "start", None, None, "Race prompt cannot be empty."
        return "start", prompt_text, None, None

    if raw_prompt_flag is not None:
        if not str(raw_prompt_flag).strip():
            return "start", None, None, "Race prompt cannot be empty."
        return "start", str(raw_prompt_flag), None, None

    return (
        "help",
        None,
        None,
        "Usage: mog race <prompt> | status | judge | pick <winner> | clean",
    )


# Race result keys that name a repo, worktree, branch or prompt, or carry test output.
_STREAM_BLANK_KEYS = frozenset(
    {"repo_root", "worktree", "branch", "winner_branch", "cwd", "base_root"}
)
_STREAM_HIDE_KEYS = frozenset({"prompt", "stdout_tail", "stderr_tail", "merge_message"})


def _stream_mask_race(value: Any) -> Any:
    """Return a stream-safe copy of a race result: no paths, branches, prompt or test output.

    Counts, agents, pane IDs, verdicts and timings stay. The race on disk is untouched.
    """
    from panemog.redact import STREAM_HIDDEN

    if isinstance(value, list):
        return [_stream_mask_race(v) for v in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, val in value.items():
        if key in _STREAM_BLANK_KEYS and isinstance(val, str):
            out[key] = ""
        elif key in _STREAM_HIDE_KEYS and isinstance(val, str):
            out[key] = STREAM_HIDDEN if val else val
        elif key == "errors" and isinstance(val, list):
            out[key] = [STREAM_HIDDEN for _ in val]
        else:
            out[key] = _stream_mask_race(val)
    return out


def _emit_race_result(
    res: dict[str, Any],
    printer: Callable[[dict[str, Any]], None],
    *,
    session: str,
    as_json: bool,
) -> None:
    from panemog.redact import stream_redacted

    if stream_redacted(session):
        res = {**_stream_mask_race(res), "redacted": True} if as_json else _stream_mask_race(res)
    if as_json:
        print(json.dumps(res, indent=2))
    else:
        printer(res)


def _emit_error(session: str, msg: str, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"session": session, "ok": False, "error": msg}, indent=2))
    else:
        print(f"Error: {msg}", file=sys.stderr)


def _print_start_human(result: dict[str, Any]) -> None:
    prefix = "[dry-run] Would start" if result.get("dry_run") else "Started"
    print(
        f"{prefix} race {result['race_id']} in session {result['session']!r} "
        f"({len(result['contestants'])} contestants)"
    )
    for c in result["contestants"]:
        pane_part = f" -> {c['pane_id']}" if c.get("pane_id") else ""
        wt_part = f" ({c['worktree']})" if c["worktree"] else ""
        print(f"  [{c['index']}] {c['agent']:<8} {c['branch'] or '-'}{pane_part}{wt_part}")


def _print_status_human(status: dict[str, Any]) -> None:
    print(
        f"Race {status['race_id']} (session={status['session']}, base={status['base_ref']})"
    )
    if status.get("prompt"):
        print(f"Prompt: {status['prompt']}")
    print(
        f"{'#':<3} {'AGENT':<8} {'PANE':<12} {'STATUS':<9} "
        f"{'DIFF':<16} {'JUDGE':<14} {'BRANCH'}"
    )
    for c in status["contestants"]:
        diff_str = f"{c['files_changed']}f +{c['insertions']}/-{c['deletions']}"
        if c["judge_ok"] is True:
            judge_str = f"PASS ({c['judge_ms']}ms)"
        elif c["judge_ok"] is False:
            judge_str = f"FAIL rc={c['judge_rc']}"
        else:
            judge_str = "-"
        pane_disp = c["pane_id"] or "-"
        print(
            f"{c['index']:<3} {c['agent']:<8} {pane_disp:<12} {c['pane_status']:<9} "
            f"{diff_str:<16} {judge_str:<14} {c['branch'] or '-'}"
        )


def _print_judge_human(result: dict[str, Any]) -> None:
    print(f"Judge results for race {result['race_id']} ({result['test_cmd']}):")
    for r in result["ranked"]:
        verdict = "PASS" if r["ok"] else f"FAIL(rc={r['returncode']})"
        stat = f" · {r['diff_shortstat']}" if r.get("diff_shortstat") else ""
        print(
            f"  #{r['rank']} [{r['index']}] {r['agent']:<8} {verdict:<12} "
            f"{r['duration_ms']}ms{stat}"
        )
    rec = result.get("recommended_winner")
    if rec:
        others_failed = any(
            not r["ok"] for r in result["ranked"] if r["index"] != rec["index"]
        )
        verdict_note = "(mogged the field)" if others_failed else "(clean frame)"
        branch_part = f" ({rec['branch']})" if rec.get("branch") else ""
        print(f"Recommended winner: [{rec['index']}] {rec['agent']}{branch_part} {verdict_note}")


def _print_pick_human(result: dict[str, Any]) -> None:
    w = result["winner"]
    if result.get("dry_run"):
        dirty_note = " (WARNING: repo has uncommitted changes)" if result.get("repo_dirty") else ""
        branch_part = f" ({w['branch']})" if w["branch"] else ""
        into_part = f" into {result['repo_root']}" if result["repo_root"] else ""
        print(
            f"[dry-run] Would merge winner [{w['index']}] {w['agent']}"
            f"{branch_part}{into_part}{dirty_note}"
        )
        for loser in result.get("cleaned_losers") or []:
            loser_branch = f" {loser['branch']}" if loser["branch"] else ""
            print(f"[dry-run] Would clean loser [{loser['index']}]{loser_branch}")
        return

    commit_part = f" [{result['merge_commit']}]" if result.get("merge_commit") else ""
    branch_part = f" ({w['branch']})" if w["branch"] else ""
    print(f"Merged race winner [{w['index']}] {w['agent']}{branch_part}{commit_part}")
    if w.get("dirty"):
        wt_note = f" {w['worktree']}" if w["worktree"] else ""
        print(
            f"Note: winner worktree{wt_note} still has uncommitted changes.",
            file=sys.stderr,
        )
    if result.get("cleaned_losers"):
        print(f"Cleaned {len(result['cleaned_losers'])} losing contestant(s).")


def _print_clean_human(result: dict[str, Any]) -> None:
    for item in result["contestants"]:
        parts = []
        if item["pane_closed"]:
            parts.append("pane closed")
        if item["worktree_removed"]:
            parts.append("worktree removed")
        if item["branch_deleted"]:
            parts.append("branch deleted")
        elif item.get("branch_kept_unmerged"):
            parts.append("branch kept (unmerged)")
        detail = ", ".join(parts) if parts else "unchanged"
        print(f"  [{item['index']}] {item['agent']}: {detail}")
    if result.get("record_removed"):
        print(f"Cleaned race {result['race_id']}.")
    for err in result.get("errors") or []:
        print(f"Warning: {err}", file=sys.stderr)


def cmd_race(args: argparse.Namespace) -> int:
    """CLI handler for ``mog race``."""
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    session = (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    as_json = bool(getattr(args, "json", False))
    dry_run = bool(getattr(args, "dry_run", False))
    race_id = getattr(args, "race_id", None)

    action, prompt_text, winner, parse_err = _resolve_race_action(args)
    if parse_err:
        _emit_error(session, parse_err, as_json=as_json)
        return 2

    try:
        if action == "start":
            raw_agents = getattr(args, "agents", None)
            if raw_agents is not None and isinstance(raw_agents, str) and not raw_agents.strip():
                raise ValueError("Agent specification cannot be empty.")
            res = start_race(
                cfg,
                session,
                str(prompt_text),
                agents=raw_agents,
                cwd=getattr(args, "cwd", None),
                base_ref=str(getattr(args, "base_ref", "HEAD") or "HEAD"),
                test_cmd=str(getattr(args, "test_cmd", None) or ""),
                dry_run=dry_run,
                stagger_ms=getattr(args, "stagger_ms", 150),
                config_override=config_arg,
            )
            _emit_race_result(res, _print_start_human, session=session, as_json=as_json)
            return 0

        if action == "status":
            res = race_status(cfg, session, race_id=race_id)
            _emit_race_result(res, _print_status_human, session=session, as_json=as_json)
            return 0

        if action == "judge":
            res = judge_race(
                cfg,
                session,
                race_id=race_id,
                test_cmd=getattr(args, "test_cmd", None),
                timeout=getattr(args, "timeout", 120.0),
            )
            _emit_race_result(res, _print_judge_human, session=session, as_json=as_json)
            return 0 if res.get("any_passed") else 1

        if action == "pick":
            res = pick_race_winner(
                cfg,
                session,
                str(winner),
                race_id=race_id,
                clean_losers=bool(getattr(args, "clean_losers", False)),
                dry_run=dry_run,
            )
            _emit_race_result(res, _print_pick_human, session=session, as_json=as_json)
            return 0

        if action == "clean":
            res = clean_race(
                cfg,
                session,
                race_id=race_id,
                force=bool(getattr(args, "force", False)),
            )
            _emit_race_result(res, _print_clean_human, session=session, as_json=as_json)
            return 1 if res.get("errors") else 0
    except ValueError as exc:
        _emit_error(session, str(exc), as_json=as_json)
        return 2
    except RuntimeError as exc:
        _emit_error(session, str(exc), as_json=as_json)
        return 1

    return 2
