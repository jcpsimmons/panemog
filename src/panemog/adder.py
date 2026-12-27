"""Spawn a new agent pane in the active Zellij tab and auto-balance the grid."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panemog.config import format_pane_title, get_agent_config, load_config, split_target
from panemog.worktrees import spawn_worktree_pane
from panemog.zellij import (
    build_new_pane_cmd,
    current_tab_info,
    list_panes,
    list_tabs,
    new_pane,
    tiled_terminal_panes,
)


def default_agent_from_config(cfg: dict[str, Any]) -> str:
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
    """Return the count of non-plugin, non-floating panes in the active tab."""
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

    tiled = tiled_terminal_panes(session, tab_panes)
    if tiled:
        return len(tiled)
    if tab is not None:
        return int(tab.get("selectable_tiled_panes_count") or 0)
    return 0


def build_agent_pane(
    cfg: dict[str, Any],
    agent: str,
    slot: int,
    cwd: str,
    *,
    panemog_bin: str,
    config_arg: str | None = None,
    remote_cwd: str | None = None,
    first_prompt: str = "",
) -> tuple[list[str], str]:
    """Return ``(command, pane name)`` for a pane running ``agent`` (or ``agent@machine``)."""
    cmd = [panemog_bin, "_pane", "--agent", agent, "--slot", str(slot), "--cwd", cwd]
    if remote_cwd is not None:
        cmd.append(f"--remote-cwd={remote_cwd}")
    if first_prompt:
        cmd.extend(["--first-prompt", first_prompt])
    if config_arg:
        cmd.extend(["--config", str(config_arg)])
    label = str(get_agent_config(cfg, agent).get("label") or agent)
    return cmd, format_pane_title(cfg, agent, "fresh", f"{label} · {slot}")


def spawn_agent_pane(
    cfg: dict[str, Any],
    session: str,
    agent: str,
    *,
    cwd: str,
    config_arg: str | None = None,
    remote_cwd: str | None = None,
    first_prompt: str = "",
    extra: list[str] | None = None,
) -> tuple[bool, str]:
    """Open one agent pane and rebalance. Returns ``(ok, pane id or error)``."""
    from panemog.cli import _cmd_balance, _resolve_panemog_bin

    slot = _count_active_tiled_panes(session) + 1
    cmd, name = build_agent_pane(
        cfg, agent, slot, cwd, panemog_bin=_resolve_panemog_bin(), config_arg=config_arg,
        remote_cwd=remote_cwd, first_prompt=first_prompt,
    )
    ok, result = new_pane(session, [*cmd, *(extra or [])], cwd=cwd, name=name)
    if not ok or not result:
        return False, str(result or "new-pane failed")
    import contextlib
    import io

    with contextlib.redirect_stdout(io.StringIO()):
        _cmd_balance(
            argparse.Namespace(session=session, rows=None, cols=None, dry_run=False, config=config_arg)
        )
    return True, str(result)


def exec_agent_pane(
    cfg: dict[str, Any],
    agent: str,
    *,
    cwd: str,
    config_arg: str | None = None,
    remote_cwd: str | None = None,
    first_prompt: str = "",
    extra: list[str] | None = None,
) -> str:
    """Replace this process with ``agent``, in the current pane. Returns an error if it can't."""
    from panemog.cli import _resolve_panemog_bin
    from panemog.state import load_pane_state

    session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    pane = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    slot = int((load_pane_state(session, pane) if session and pane else {}).get("slot") or 1)
    cmd, _ = build_agent_pane(
        cfg, agent, slot, cwd, panemog_bin=_resolve_panemog_bin(), config_arg=config_arg,
        remote_cwd=remote_cwd, first_prompt=first_prompt,
    )
    cmd += extra or []
    sys.stdout.flush()
    try:
        os.chdir(cwd)
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        return f"Could not start {agent}: {exc.strerror or exc}"


def cmd_add(
    args: argparse.Namespace,
    *,
    panemog_bin: str,
    balance_fn: Callable[[argparse.Namespace], Any],
) -> int:
    """Spawn a new agent pane in the active tab and optionally auto-balance the grid."""
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)

    raw_agent = getattr(args, "agent", None)
    agent = (
        raw_agent.strip()
        if isinstance(raw_agent, str) and raw_agent.strip()
        else default_agent_from_config(cfg)
    )
    session = (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    raw_cwd = getattr(args, "cwd", None)
    cwd = str(Path(raw_cwd if raw_cwd else os.getcwd()).expanduser().resolve())
    direction = getattr(args, "direction", None)
    floating = bool(getattr(args, "floating", False))
    no_balance = bool(getattr(args, "no_balance", False))
    dry_run = bool(getattr(args, "dry_run", False))

    base_agent, machine = split_target(agent)
    if machine:
        from panemog.machines import MachineError, remote_agent_command

        try:
            remote_agent_command(cfg, machine, base_agent)
        except MachineError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if getattr(args, "worktree", None) is not None:
            print("Error: --worktree only works for agents on this machine.", file=sys.stderr)
            return 2

    worktree_branch = getattr(args, "worktree", None)
    if worktree_branch is not None:
        clean_branch = str(worktree_branch).strip()
        if not clean_branch:
            print("Error: --worktree branch name cannot be empty.", file=sys.stderr)
            return 2
        return spawn_worktree_pane(
            cfg,
            session,
            clean_branch,
            agent,
            cwd=cwd,
            base_ref=getattr(args, "base_ref", None),
            direction=direction,
            floating=floating,
            no_balance=no_balance,
            dry_run=dry_run,
            panemog_bin=panemog_bin,
            balance_fn=balance_fn,
            config_override=config_arg,
        )

    slot = _count_active_tiled_panes(session) + 1
    cmd, pane_name = build_agent_pane(cfg, agent, slot, cwd, panemog_bin=panemog_bin, config_arg=config_arg)

    if dry_run:
        try:
            full_cmd = build_new_pane_cmd(
                session,
                cmd,
                cwd=cwd,
                name=pane_name,
                direction=direction,
                floating=floating,
            )
        except RuntimeError:
            full_cmd = build_new_pane_cmd(
                session,
                cmd,
                cwd=cwd,
                name=pane_name,
                direction=direction,
                floating=floating,
                binary="zellij",
            )
        from panemog.redact import STREAM_HIDDEN, STREAM_OFF_HINT, stream_redacted

        if stream_redacted(session):
            # The command carries --cwd; print what would happen without the folder.
            print(f"[dry-run] Would add {agent} pane in slot {slot} (command {STREAM_HIDDEN}; {STREAM_OFF_HINT})")
            return 0
        print(shlex.join(full_cmd))
        return 0

    ok, pane_id_or_err = new_pane(
        session,
        cmd,
        cwd=cwd,
        name=pane_name,
        direction=direction,
        floating=floating,
    )
    if not ok:
        print(
            f"Failed to add {agent} pane in session {session!r}: "
            f"{pane_id_or_err or 'new-pane failed'}",
            file=sys.stderr,
        )
        return 1

    kind = "floating" if floating else f"slot {slot}"
    pane_desc = pane_id_or_err or kind
    print(f"Added {agent} pane {pane_desc} ({kind})")
    try:
        from panemog.atari_sfx import play_cue

        play_cue("pane_add", cfg)
    except Exception:
        pass

    if not floating and not no_balance:
        balance_args = argparse.Namespace(
            session=session,
            rows=None,
            cols=None,
            dry_run=False,
            config=config_arg,
        )
        rc = balance_fn(balance_args)
        return rc if isinstance(rc, int) and not isinstance(rc, bool) else 0

    return 0
