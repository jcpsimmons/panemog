"""One-command Git worktree agent spawning, listing, and safe cleanup."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panemog.config import format_pane_title, load_config
from panemog.layout import parse_terminal_command
from panemog.state import (
    list_pane_states,
    log,
    normalize_pane_id,
    save_pane_state,
)
from panemog.zellij import (
    build_new_pane_cmd,
    current_tab_info,
    extract_live_pane_ids,
    list_panes,
    list_tabs,
    new_pane,
    pane_display_title,
    rename_pane,
)


def _default_agent_from_config(cfg: dict[str, Any]) -> str:
    """Pick the first agent listed in ``cfg['grid']['rows']``, falling back to ``'agy'``."""
    rows = cfg.get("grid", {}).get("rows")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, list):
                for agent in row:
                    if isinstance(agent, str) and agent.strip():
                        return agent.strip()
    return "agy"


def _count_active_tiled_panes(session: str) -> int:
    """Return the count of non-plugin, non-floating, non-suppressed panes in the active tab."""
    try:
        tab = current_tab_info(session)
        if tab is None:
            tabs = list_tabs(session)
            tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)
        panes = list_panes(session)
    except RuntimeError:
        return 0

    tab_id = tab.get("tab_id") if tab is not None else None
    if tab_id is not None:
        tab_panes = [p for p in panes if p.get("tab_id") == tab_id]
    elif tab is not None and tab.get("position") is not None:
        pos = tab["position"]
        tab_panes = [p for p in panes if p.get("tab_position") == pos]
    else:
        tab_panes = panes

    tiled = [
        p
        for p in tab_panes
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
    ]
    if tiled:
        return len(tiled)
    if tab is not None:
        return int(tab.get("selectable_tiled_panes_count") or 0)
    return 0


def _run_git(args: list[str], *, timeout: float = 10.0) -> subprocess.CompletedProcess[str] | None:
    """Run a git command cleanly with stdin detached; return CompletedProcess or None on OS error."""
    try:
        return subprocess.run(
            ["git", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def find_repo_root(cwd: str | Path | None = None) -> Path | None:
    """Return the Git repository top-level path for ``cwd``, or ``None`` if not a repo."""
    target = str(Path(cwd).expanduser()) if cwd is not None else os.getcwd()
    res = _run_git(["-C", target, "rev-parse", "--show-toplevel"], timeout=5.0)
    if res is None or res.returncode != 0:
        return None
    out = (res.stdout or "").strip()
    return Path(out) if out else None


def sanitize_branch_dir(branch: str) -> str:
    """Convert a Git branch name into a safe single directory component."""
    raw = (branch or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw)
    cleaned = re.sub(r"\.{2,}", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-.")
    return cleaned or "worktree"


def _parse_worktree_porcelain(output: str) -> list[dict[str, Any]]:
    """Parse ``git worktree list --porcelain`` output into structured worktree dicts."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in output.splitlines():
        line = raw_line.rstrip("\r")
        if not line.strip():
            if current is not None:
                entries.append(current)
                current = None
            continue

        if line.startswith("worktree "):
            if current is not None:
                entries.append(current)
            wt_path = line[len("worktree ") :]
            current = {
                "path": Path(wt_path),
                "head": "",
                "branch": "",
                "bare": False,
                "is_main": len(entries) == 0,
            }
            continue

        if current is None:
            continue

        if line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            current["branch"] = ref.removeprefix("refs/heads/")
        elif line == "bare":
            current["bare"] = True

    if current is not None:
        entries.append(current)
    return entries


def list_git_worktrees(repo_root: Path) -> list[dict[str, Any]]:
    """Return parsed ``git -C <repo_root> worktree list --porcelain`` entries."""
    root = Path(repo_root)
    res = _run_git(["-C", str(root), "worktree", "list", "--porcelain"], timeout=5.0)
    if res is None or res.returncode != 0:
        return []
    return _parse_worktree_porcelain(res.stdout or "")


def target_worktree_path(
    repo_root: Path,
    branch: str,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Compute the default target directory for a worktree of ``branch``."""
    root = Path(repo_root)
    wt_root = (
        Path(base_dir).expanduser()
        if base_dir is not None
        else root.parent / f"{root.name}-wt"
    )
    return wt_root / sanitize_branch_dir(branch)


def _resolve_main_repo_root(repo_root: Path) -> Path:
    """When invoked inside a linked worktree, resolve the main worktree path."""
    if not (repo_root / ".git").is_file():
        return repo_root
    worktrees = list_git_worktrees(repo_root)
    for wt in worktrees:
        if wt.get("is_main") and wt.get("path"):
            return Path(wt["path"])
    return repo_root


def create_worktree(
    repo_root: Path,
    branch: str,
    *,
    base_dir: Path | None = None,
    base_ref: str | None = None,
) -> tuple[Path, bool]:
    """Create or reuse a Git worktree for ``branch`` and return ``(path, created)``."""
    clean_branch = (branch or "").strip()
    if not clean_branch:
        raise ValueError("Branch name cannot be empty")

    root = Path(repo_root)
    target = target_worktree_path(root, clean_branch, base_dir=base_dir)

    if target.exists():
        if (target / ".git").exists():
            return target, False
        target_resolved = target.resolve()
        for wt in list_git_worktrees(root):
            wt_path = Path(wt["path"])
            wt_resolved = wt_path.resolve() if wt_path.exists() else wt_path
            if wt_resolved == target_resolved:
                return target, False
        if target.is_dir() and any(target.iterdir()):
            raise RuntimeError(
                f"Target path {target} already exists and is not a git worktree"
            )

    if root.exists() or (base_dir is not None and Path(base_dir).expanduser().parent.exists()):
        target.parent.mkdir(parents=True, exist_ok=True)

    ref_res = _run_git(
        ["-C", str(root), "show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"],
        timeout=5.0,
    )
    branch_exists = ref_res is not None and ref_res.returncode == 0

    if branch_exists:
        add_args = ["-C", str(root), "worktree", "add", str(target), clean_branch]
    else:
        add_args = ["-C", str(root), "worktree", "add", "-b", clean_branch, str(target)]
        if base_ref and str(base_ref).strip():
            add_args.append(str(base_ref).strip())

    add_res = _run_git(add_args, timeout=30.0)
    if add_res is None:
        raise RuntimeError("Failed to execute git worktree add")

    if add_res.returncode != 0:
        err_text = (add_res.stderr or add_res.stdout or "").strip()
        if "missing but already registered worktree" in err_text:
            _run_git(["-C", str(root), "worktree", "prune"], timeout=10.0)
            add_res = _run_git(add_args, timeout=30.0)
            if add_res is not None and add_res.returncode == 0:
                return target, True
            err_text = (
                (add_res.stderr or add_res.stdout or "").strip()
                if add_res is not None
                else err_text
            )
        raise RuntimeError(err_text or f"git worktree add failed for {clean_branch!r}")

    return target, True


def isolate_pane(
    session: str, row: dict[str, Any], config_override: str | None, panemog_bin: str
) -> str:
    """Overlay a fresh agent in a new checkout, keeping the original pane intact."""
    from uuid import uuid4

    from panemog.clone_swap import _build_pane_launch_spec
    from panemog.queue import load_queues

    pid = row["pane_id"]
    if not row.get("shared_with") or row["status"] not in {"fresh", "idle", "done"}:
        return "Select an idle agent in a shared checkout."
    if _stream_on(session) or not row.get("cwd"):
        return "Worktree unavailable in this view"

    def ready() -> bool:
        live = any(
            not p.get("is_plugin") and not p.get("is_suppressed")
            and normalize_pane_id(str(p.get("id"))) == pid
            for p in list_panes(session)
        )
        state = next((st for st in list_pane_states(session)
                      if normalize_pane_id(str(st.get("pane_id"))) == pid), None)
        return bool(live and state and all(
            state.get(key) == row.get(key) for key in ("updated", "cwd", "agent", "status")
        ) and not load_queues(session)["panes"].get(pid, {}).get("items"))

    branch = f"mog/pane-{pid}-{uuid4().hex[:8]}"
    try:
        if not ready():
            return "Pane changed or has queued prompts. Check it first."
        cfg = load_config(config_override)
        root = find_repo_root(row["cwd"])
        if root is None:
            return "Could not find the checkout."
        head = _run_git(["-C", str(root), "rev-parse", "--verify", "HEAD"])
        if not head or head.returncode:
            return "Commit the first revision before creating a worktree."
        path, created = create_worktree(
            _resolve_main_repo_root(root), branch, base_ref=head.stdout.strip()
        )
        if not created:
            return "Worktree already exists. Try again."
        cmd, name = _build_pane_launch_spec(
            cfg, panemog_bin=panemog_bin, agent=row["agent"], slot=int(row.get("slot") or 1),
            cwd=str(path), config_arg=config_override,
        )
        if ready() and not _stream_on(session):
            ok, _ = new_pane(
                session, cmd, cwd=str(path), name=name, in_place=True,
                pane_id=row["term_id"], close_on_exit=True,
            )
            if ok:
                return "Fresh worktree open. Close it to return to the original pane."
        return "Worktree created but pane unchanged. See mog wt list."
    except (OSError, RuntimeError, ValueError, KeyError):
        return "Could not open a new pane. Check mog wt list."


def spawn_worktree_pane(
    cfg: dict[str, Any],
    session: str,
    branch: str,
    agent: str | None = None,
    *,
    cwd: str | Path | None = None,
    base_ref: str | None = None,
    base_dir: str | Path | None = None,
    direction: str | None = None,
    floating: bool = False,
    no_balance: bool = False,
    dry_run: bool = False,
    panemog_bin: str = "mog",
    balance_fn: Callable[[argparse.Namespace], Any] | None = None,
    config_override: str | None = None,
) -> int:
    """Create/reuse a Git worktree for ``branch``, spawn an agent pane, lock its title, and balance."""
    clean_branch = (branch or "").strip()
    if not clean_branch:
        print("Error: Branch name cannot be empty.", file=sys.stderr)
        return 2

    agent_name = (
        agent.strip()
        if isinstance(agent, str) and agent.strip()
        else _default_agent_from_config(cfg)
    )
    start_dir = (
        Path(cwd).expanduser().resolve()
        if cwd is not None
        else Path(os.getcwd()).expanduser().resolve()
    )

    repo_root = find_repo_root(start_dir)
    if repo_root is None:
        where = _stream_hidden() if _stream_on(session) else str(start_dir)
        print(f"Error: Not inside a Git repository: {where}", file=sys.stderr)
        return 1
    repo_root = _resolve_main_repo_root(repo_root)

    slot = _count_active_tiled_panes(session) + 1
    pane_name = format_pane_title(
        cfg,
        agent_name,
        "fresh",
        pane_display_title(cfg, session, "", agent_name, clean_branch, slot=slot),
    )

    if dry_run:
        wt_path = target_worktree_path(repo_root, clean_branch, base_dir=base_dir)
        wt_cwd_str = str(wt_path)
        cmd = [
            panemog_bin,
            "_pane",
            "--agent",
            agent_name,
            "--slot",
            str(slot),
            "--cwd",
            wt_cwd_str,
        ]
        if config_override:
            cmd.extend(["--config", str(config_override)])
        try:
            full_cmd = build_new_pane_cmd(
                session,
                cmd,
                cwd=wt_cwd_str,
                name=pane_name,
                direction=direction,
                floating=floating,
            )
        except RuntimeError:
            full_cmd = build_new_pane_cmd(
                session,
                cmd,
                cwd=wt_cwd_str,
                name=pane_name,
                direction=direction,
                floating=floating,
                binary="zellij",
            )
        if _stream_on(session):
            from panemog.redact import STREAM_OFF_HINT

            print(f"[dry-run] Would add {agent_name} worktree pane in slot {slot} (command {_stream_hidden()}; {STREAM_OFF_HINT})")
            return 0
        print(shlex.join(full_cmd))
        return 0

    try:
        wt_path, created = create_worktree(
            repo_root,
            clean_branch,
            base_dir=base_dir,
            base_ref=base_ref,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    wt_cwd_str = str(wt_path)
    cmd = [
        panemog_bin,
        "_pane",
        "--agent",
        agent_name,
        "--slot",
        str(slot),
        "--cwd",
        wt_cwd_str,
    ]
    if config_override:
        cmd.extend(["--config", str(config_override)])

    ok, pane_id_or_err = new_pane(
        session,
        cmd,
        cwd=wt_cwd_str,
        name=pane_name,
        direction=direction,
        floating=floating,
    )
    if not ok:
        print(
            f"Failed to add {agent_name} worktree pane in session {session!r}: "
            f"{pane_id_or_err or 'new-pane failed'}",
            file=sys.stderr,
        )
        return 1

    raw_pane_id = (pane_id_or_err or "").strip()
    if raw_pane_id:
        state_pane_id = normalize_pane_id(raw_pane_id) or raw_pane_id
        now = time.time()
        locked_state: dict[str, Any] = {
            "pane_id": state_pane_id,
            "session": session,
            "agent": agent_name,
            "session_id": "",
            "title": clean_branch,
            "title_locked": True,
            "title_source": "manual",
            "status": "fresh",
            "status_since": now,
            "cwd": wt_cwd_str,
            "history": [],
            "updated": now,
        }
        save_pane_state(session, state_pane_id, locked_state)
        rename_pane(session, raw_pane_id, pane_name)
        log(f"[{session}:{state_pane_id}] worktree pane locked title -> {clean_branch!r} ({wt_cwd_str})")

    wt_status = "created" if created else "reused"
    kind = "floating" if floating else f"slot {slot}"
    pane_desc = raw_pane_id or kind
    if _stream_on(session):
        print(f"Added {agent_name} pane {pane_desc} ({kind}) in {wt_status} worktree")
    else:
        print(
            f"Added {agent_name} pane {pane_desc} ({kind}) in {wt_status} worktree "
            f"{wt_path} [{clean_branch}]"
        )
    try:
        from panemog.atari_sfx import play_cue

        play_cue("pane_add", cfg)
    except Exception:
        pass

    if not floating and not no_balance and balance_fn is not None:
        balance_args = argparse.Namespace(
            session=session,
            rows=None,
            cols=None,
            dry_run=False,
            config=config_override,
        )
        rc = balance_fn(balance_args)
        return rc if isinstance(rc, int) and not isinstance(rc, bool) else 0

    return 0


def collect_live_cwds(session: str) -> set[str]:
    """Collect resolved working directories for currently live panes in ``session``."""
    live_cwds: set[str] = set()
    panes: list[dict[str, Any]] = []
    panes_queried = False
    try:
        panes = list_panes(session)
        panes_queried = True
    except RuntimeError:
        panes_queried = False

    live_ids = extract_live_pane_ids(panes) if panes else set()
    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_suppressed"):
            continue
        raw_pane_cwd = pane.get("cwd")
        if isinstance(raw_pane_cwd, str) and raw_pane_cwd.strip():
            live_cwds.add(str(Path(raw_pane_cwd).expanduser().resolve()))
        parsed = parse_terminal_command(pane.get("terminal_command"))
        if parsed:
            _, cmd_args = parsed
            i = 0
            while i < len(cmd_args):
                tok = cmd_args[i]
                if tok == "--cwd" and i + 1 < len(cmd_args) and cmd_args[i + 1]:
                    live_cwds.add(str(Path(cmd_args[i + 1]).expanduser().resolve()))
                    i += 2
                elif tok.startswith("--cwd="):
                    val = tok.split("=", 1)[1]
                    if val:
                        live_cwds.add(str(Path(val).expanduser().resolve()))
                    i += 1
                else:
                    i += 1

    for st in list_pane_states(session):
        pid = normalize_pane_id(st.get("pane_id") or "")
        if panes_queried and panes and pid not in live_ids:
            continue
        raw_cwd = st.get("cwd")
        if isinstance(raw_cwd, str) and raw_cwd.strip():
            live_cwds.add(str(Path(raw_cwd).expanduser().resolve()))

    return live_cwds


def clean_worktrees(
    repo_root: Path,
    live_cwds: set[str],
    *,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Find and optionally remove clean non-main worktrees not in ``live_cwds``."""
    root = Path(repo_root)
    resolved_live_paths: list[Path] = [
        Path(raw).expanduser().resolve()
        for raw in live_cwds
        if isinstance(raw, str) and raw.strip()
    ]
    resolved_live_strs = {str(p) for p in resolved_live_paths}

    results: list[dict[str, Any]] = []
    removed_any = False

    for wt in list_git_worktrees(root):
        if wt.get("is_main") or wt.get("bare"):
            continue
        wt_path = Path(wt["path"])
        wt_resolved = wt_path.resolve()

        in_use = str(wt_resolved) in resolved_live_strs or any(
            live_p.is_relative_to(wt_resolved) for live_p in resolved_live_paths
        )
        if in_use:
            continue

        status_res = _run_git(["-C", str(wt_path), "status", "--porcelain"], timeout=10.0)
        if status_res is None or status_res.returncode != 0:
            continue
        if (status_res.stdout or "").strip():
            continue

        info: dict[str, Any] = {
            "path": wt_path,
            "branch": str(wt.get("branch") or ""),
            "head": str(wt.get("head") or ""),
            "removed": False,
        }
        if dry_run:
            results.append(info)
            continue

        rm_res = _run_git(["-C", str(root), "worktree", "remove", str(wt_path)], timeout=20.0)
        if rm_res is not None and rm_res.returncode == 0:
            info["removed"] = True
            removed_any = True
            results.append(info)

    if not dry_run and removed_any:
        _run_git(["-C", str(root), "worktree", "prune"], timeout=10.0)

    return results


def _resolve_wt_action(
    args: argparse.Namespace,
) -> tuple[str, str | None, str | None, str | None]:
    """Parse ``cmd_wt`` args into ``(action, branch, agent, error_msg)``."""
    explicit_action = getattr(args, "action", None)
    explicit_branch = getattr(args, "branch", None)
    explicit_agent = getattr(args, "agent", None)
    action_or_branch = getattr(args, "action_or_branch", None)
    extra = [str(x) for x in (getattr(args, "extra", None) or [])]

    if explicit_action is not None:
        action = str(explicit_action).strip().lower()
        if action not in ("list", "clean", "new"):
            return action, None, None, f"Unknown worktree action: {action!r}"
        if action == "new":
            branch = explicit_branch or (extra[0] if extra else None)
            agent = explicit_agent or (extra[1] if len(extra) > 1 else None)
            return "new", branch, agent, None
        return action, None, None, None

    if action_or_branch is not None:
        first = str(action_or_branch).strip()
        if not first:
            return "new", None, None, "Branch name cannot be empty."
        if first == "list":
            if extra:
                return "list", None, None, f"Unexpected arguments for 'wt list': {' '.join(extra)}"
            return "list", None, None, None
        if first == "clean":
            if extra:
                return "clean", None, None, f"Unexpected arguments for 'wt clean': {' '.join(extra)}"
            return "clean", None, None, None
        if first == "new":
            if len(extra) > 2:
                return "new", None, None, "Usage: mog wt new <branch> [agent]"
            branch = extra[0] if len(extra) >= 1 else explicit_branch
            agent = extra[1] if len(extra) >= 2 else explicit_agent
            return "new", branch, agent, None
        if len(extra) > 1:
            return "new", None, None, "Usage: mog wt <branch> [agent]"
        agent = extra[0] if extra else explicit_agent
        return "new", first, agent, None

    if explicit_branch is not None:
        branch = str(explicit_branch).strip()
        if not branch:
            return "new", None, None, "Branch name cannot be empty."
        return "new", branch, explicit_agent, None

    return "prompt", None, None, None


def _stream_on(session: str) -> bool:
    from panemog.redact import stream_redacted

    return stream_redacted(session)


def _stream_hidden() -> str:
    from panemog.redact import STREAM_HIDDEN

    return STREAM_HIDDEN


def _cmd_wt_list(repo_root: Path, *, use_json: bool, redacted: bool = False) -> int:
    worktrees = list_git_worktrees(repo_root)
    if use_json:
        payload: dict[str, Any] = {
            "repo_root": "" if redacted else str(repo_root),
            "worktrees": [
                {
                    "path": "" if redacted else str(wt["path"]),
                    "head": wt["head"],
                    "branch": "" if redacted and wt["branch"] else wt["branch"],
                    "bare": wt["bare"],
                    "is_main": wt["is_main"],
                }
                for wt in worktrees
            ],
        }
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0

    if redacted:
        # Branch names and paths name client work; keep counts, roles and short SHAs.
        noun = "worktree" if len(worktrees) == 1 else "worktrees"
        print(f"{len(worktrees)} {noun} (repository, branches and paths {_stream_hidden()})")
        if worktrees:
            print(f"{'HEAD':<9} {'ROLE'}")
        for wt in worktrees:
            role = "main" if wt["is_main"] else "wt"
            head_disp = wt["head"][:7] if wt["head"] else "-"
            print(f"{head_disp:<9} {role}")
        return 0

    if not worktrees:
        print(f"No worktrees found for {repo_root}.")
        return 0

    print(f"Repository: {repo_root}")
    print(f"{'BRANCH':<26} {'HEAD':<9} {'ROLE':<6} {'PATH'}")
    for wt in worktrees:
        role = "main" if wt["is_main"] else "wt"
        branch_disp = wt["branch"] or ("(bare)" if wt["bare"] else "(detached)")
        head_disp = wt["head"][:7] if wt["head"] else "-"
        print(f"{branch_disp[:25]:<26} {head_disp:<9} {role:<6} {wt['path']}")
    return 0


def _clean_entries(items: list[dict[str, Any]], *, removed: bool | None, redacted: bool) -> list[dict[str, Any]]:
    return [
        {
            "path": "" if redacted else str(c["path"]),
            "branch": "" if redacted and c["branch"] else c["branch"],
            "head": c["head"],
            "removed": bool(c.get("removed", True)) if removed is None else removed,
        }
        for c in items
    ]


def _clean_line(c: dict[str, Any], redacted: bool) -> str:
    if redacted:
        return f"worktree {str(c.get('head') or '')[:7] or '-'}"
    b = c["branch"] or "(detached)"
    return f"worktree {c['path']} [{b}]"


def _cmd_wt_clean(
    repo_root: Path,
    session: str,
    *,
    dry_run: bool,
    yes: bool,
    use_json: bool,
) -> int:
    live_cwds = collect_live_cwds(session)
    candidates = clean_worktrees(repo_root, live_cwds, dry_run=True)
    redacted = _stream_on(session)
    shown_root = "" if redacted else str(repo_root)
    extra: dict[str, Any] = {"redacted": True} if redacted else {}

    if not candidates:
        if use_json:
            print(
                json.dumps(
                    {"repo_root": shown_root, "dry_run": dry_run, "cleaned": [], **extra},
                    indent=2,
                )
            )
        else:
            print("No idle clean worktrees to remove.")
        return 0

    if dry_run:
        if use_json:
            print(
                json.dumps(
                    {
                        "repo_root": shown_root,
                        "dry_run": True,
                        "cleaned": _clean_entries(candidates, removed=False, redacted=redacted),
                        **extra,
                    },
                    indent=2,
                )
            )
        else:
            for c in candidates:
                print(f"[dry-run] Would remove {_clean_line(c, redacted)}")
        return 0

    if not yes:
        noun = "worktree" if len(candidates) == 1 else "worktrees"
        if sys.stdin.isatty():
            for c in candidates:
                print(f"  {_clean_line(c, redacted)[len('worktree '):]}")
            try:
                answer = (
                    input(f"Remove {len(candidates)} clean idle {noun}? [y/N]: ")
                    .strip()
                    .lower()
                )
            except (EOFError, KeyboardInterrupt):
                print("\nAborted.")
                return 130
            if answer not in ("y", "yes"):
                print("Aborted.")
                return 0
        else:
            print(
                f"Pass --yes to remove {len(candidates)} clean idle {noun} "
                f"(or --dry-run to preview).",
                file=sys.stderr,
            )
            return 2

    cleaned = clean_worktrees(repo_root, live_cwds, dry_run=False)
    if use_json:
        print(
            json.dumps(
                {
                    "repo_root": shown_root,
                    "dry_run": False,
                    "cleaned": _clean_entries(cleaned, removed=None, redacted=redacted),
                    **extra,
                },
                indent=2,
            )
        )
    else:
        for c in cleaned:
            print(f"Removed {_clean_line(c, redacted)}")
    return 0


def cmd_wt(
    args: argparse.Namespace,
    *,
    panemog_bin: str,
    balance_fn: Callable[[argparse.Namespace], Any] | None = None,
) -> int:
    """CLI handler for ``mog wt`` (``list``, ``clean``, ``new``, or ``<branch>``)."""
    action, branch, agent, parse_err = _resolve_wt_action(args)
    if parse_err:
        print(f"Error: {parse_err}", file=sys.stderr)
        return 2

    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    session = (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    raw_cwd = getattr(args, "cwd", None)
    start_dir = Path(raw_cwd if raw_cwd else os.getcwd()).expanduser().resolve()

    if action in ("list", "clean"):
        repo_root = find_repo_root(start_dir)
        if repo_root is None:
            where = _stream_hidden() if _stream_on(session) else str(start_dir)
            print(f"Error: Not inside a Git repository: {where}", file=sys.stderr)
            return 1
        repo_root = _resolve_main_repo_root(repo_root)
        use_json = bool(getattr(args, "json", False))
        if action == "list":
            return _cmd_wt_list(repo_root, use_json=use_json, redacted=_stream_on(session))
        return _cmd_wt_clean(
            repo_root,
            session,
            dry_run=bool(getattr(args, "dry_run", False)),
            yes=bool(getattr(args, "yes", False)),
            use_json=use_json,
        )

    if not branch:
        if sys.stdin.isatty():
            default_agent = _default_agent_from_config(cfg)
            try:
                branch_input = input("Branch name: ").strip()
                if not branch_input:
                    print("Error: Branch name cannot be empty.", file=sys.stderr)
                    return 2
                agent_input = input(f"Agent [{default_agent}]: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("", file=sys.stderr)
                return 130
            branch = branch_input
            agent = agent_input or default_agent
        else:
            print(
                "Error: branch name required (usage: mog wt <branch> [agent] | list | clean).",
                file=sys.stderr,
            )
            return 2

    return spawn_worktree_pane(
        cfg,
        session,
        branch,
        agent,
        cwd=start_dir,
        base_ref=getattr(args, "base_ref", None),
        floating=bool(getattr(args, "floating", False)),
        no_balance=bool(getattr(args, "no_balance", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        panemog_bin=panemog_bin,
        balance_fn=balance_fn,
        config_override=config_arg,
    )
