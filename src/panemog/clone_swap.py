"""Pane cloning (`mog clone`) and in-place agent hot-swapping (`mog swap`)."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from panemog.config import format_pane_title, get_agent_config, load_config
from panemog.layout import parse_terminal_command
from panemog.state import (
    delete_pane_state,
    list_pane_states,
    normalize_pane_id,
    pane_state_path,
)
from panemog.zellij import build_new_pane_cmd, list_panes, new_pane

ACTIVE_SWAP_GUARD_STATUSES = frozenset({"working", "waiting"})


def _build_state_map(
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Index pane state dicts by normalized pane ID."""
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
            text = str(candidate).strip()
            if not text:
                continue
            norm = normalize_pane_id(text)
            if norm:
                by_id[norm] = st
    return by_id


def _parse_pane_command_details(
    terminal_command: str | None,
) -> tuple[str | None, str | None, int | None]:
    """Extract ``(agent, cwd, slot)`` flags from a pane's ``terminal_command``."""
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


def resolve_source_pane(
    session: str,
    target_pane: str | None,
    *,
    panes: Sequence[dict[str, Any]] | None = None,
    states: Mapping[str, dict[str, Any]] | Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Resolve a target or focused pane along with its agent, cwd, and saved state.

    Matches ``target_pane`` by normalized ID (``"3"`` or ``"terminal_3"``) when
    supplied, or selects the currently focused non-plugin pane otherwise.
    """
    live_panes = list_panes(session) if panes is None else list(panes)
    raw_states = list_pane_states(session) if states is None else states
    state_map = _build_state_map(raw_states)

    target_clean = str(target_pane).strip() if target_pane is not None else ""
    matched: dict[str, Any] | None = None

    if target_clean:
        want_id = normalize_pane_id(target_clean)
        for pane in live_panes:
            if pane.get("is_plugin"):
                continue
            raw_id = pane.get("id")
            if raw_id is None:
                continue
            if normalize_pane_id(raw_id) == want_id:
                matched = pane
                break
    else:
        for pane in live_panes:
            if pane.get("is_plugin") or pane.get("is_suppressed"):
                continue
            if pane.get("is_focused") and pane.get("id") is not None:
                matched = pane
                break

    if matched is None:
        return None

    pane_id = normalize_pane_id(matched["id"])
    term_id = f"terminal_{pane_id}"
    st = state_map.get(pane_id, {})

    cmd_agent, cmd_cwd, cmd_slot = _parse_pane_command_details(
        matched.get("terminal_command")
    )

    state_agent = str(st.get("agent") or "").strip()
    if state_agent == "-":
        state_agent = ""
    from panemog.machines import qualified_agent

    agent = qualified_agent(st, state_agent or cmd_agent or "agy")

    state_cwd = str(st.get("cwd") or "").strip()
    cwd = state_cwd or cmd_cwd or os.getcwd()

    return {
        "pane_id": pane_id,
        "term_id": term_id,
        "agent": agent,
        "cwd": cwd,
        "status": str(st.get("status") or "").strip(),
        "title": str(st.get("title") or matched.get("title") or ""),
        "slot": cmd_slot,
        "state": st,
        "pane": matched,
    }


def _resolve_session(args: argparse.Namespace, cfg: dict[str, Any]) -> str:
    return (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )


def _resolve_source_or_report(
    session: str,
    target_pane: str | None,
) -> tuple[dict[str, Any] | None, int]:
    try:
        source = resolve_source_pane(session, target_pane)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return None, 1

    if source is None:
        target_clean = str(target_pane).strip() if target_pane is not None else ""
        if target_clean:
            print(
                f"Pane {target_clean!r} not found in session {session!r}.",
                file=sys.stderr,
            )
        else:
            print(
                f"Could not find a focused pane in session {session!r}; pass -p/--pane.",
                file=sys.stderr,
            )
        return None, 1

    return source, 0


def _next_slot_for_pane(session: str, source_pane: Mapping[str, Any]) -> int:
    """Compute the next 1-based slot number in the source pane's tab."""
    try:
        panes = list_panes(session)
    except RuntimeError:
        return 1

    tab_id = source_pane.get("tab_id")
    tab_pos = source_pane.get("tab_position")
    if tab_id is not None:
        scoped = [p for p in panes if p.get("tab_id") == tab_id]
    elif tab_pos is not None:
        scoped = [p for p in panes if p.get("tab_position") == tab_pos]
    else:
        scoped = panes

    tiled = [
        p
        for p in scoped
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
    ]
    return len(tiled) + 1


def _build_pane_launch_spec(
    cfg: dict[str, Any],
    *,
    panemog_bin: str,
    agent: str,
    slot: int,
    cwd: str,
    config_arg: str | None,
) -> tuple[list[str], str]:
    cmd = [
        panemog_bin,
        "_pane",
        "--agent",
        agent,
        "--slot",
        str(slot),
        "--cwd",
        cwd,
    ]
    if config_arg:
        cmd.extend(["--config", str(config_arg)])
    agent_cfg = get_agent_config(cfg, agent)
    label = str(agent_cfg.get("label") or agent)
    pane_name = format_pane_title(cfg, agent, "fresh", f"{label} · {slot}")
    return cmd, pane_name


def _format_dry_run_new_pane_cmd(
    session: str,
    cmd: Sequence[str],
    **kwargs: Any,
) -> str:
    try:
        full_cmd = build_new_pane_cmd(session, cmd, **kwargs)
    except RuntimeError:
        full_cmd = build_new_pane_cmd(session, cmd, binary="zellij", **kwargs)
    return shlex.join(full_cmd)


def _configured_agents(cfg: dict[str, Any]) -> list[str]:
    agents_cfg = cfg.get("agents")
    if isinstance(agents_cfg, dict):
        names = [str(k).strip() for k in agents_cfg.keys() if str(k).strip()]
        if names:
            return names
    return ["agy", "claude", "codex"]


def _prompt_agent_choice(
    agents: list[str],
    source: Mapping[str, Any],
) -> tuple[str | None, int]:
    """Prompt interactively with a numbered agent menu."""
    menu = "  ".join(f"{idx}: {name}" for idx, name in enumerate(agents, start=1))
    print(f"Swap pane {source['pane_id']} ({source['agent']}) -> {menu}")
    try:
        raw = input(f"Select agent [1-{len(agents)}]: ")
    except (EOFError, KeyboardInterrupt):
        print("\nSwap cancelled.", file=sys.stderr)
        return None, 1

    choice = raw.strip()
    if not choice:
        print("Swap cancelled.", file=sys.stderr)
        return None, 1

    if choice.isdigit():
        idx = int(choice) - 1
        if 0 <= idx < len(agents):
            return agents[idx], 0
        print(
            f"Invalid selection {choice!r}: expected 1-{len(agents)}.",
            file=sys.stderr,
        )
        return None, 2

    if choice in agents:
        return choice, 0

    print(
        f"Unknown agent {choice!r}: expected one of {', '.join(agents)}.",
        file=sys.stderr,
    )
    return None, 2


def _stream_on(session: str) -> bool:
    from panemog.redact import stream_redacted

    return stream_redacted(session)


def _stream_dry_run_line(action: str) -> str:
    """Dry-run line for stream mode: the real command carries the pane's folder."""
    from panemog.redact import STREAM_HIDDEN, STREAM_OFF_HINT

    return f"[dry-run] Would {action} (command {STREAM_HIDDEN}; {STREAM_OFF_HINT})"


def cmd_clone(
    args: argparse.Namespace,
    *,
    panemog_bin: str,
    balance_fn: Callable[[argparse.Namespace], Any] | None = None,
) -> int:
    """Clone a pane's working directory into a new pane (optionally with another agent)."""
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    session = _resolve_session(args, cfg)
    target_pane = getattr(args, "pane", None)
    floating = bool(getattr(args, "floating", False))
    no_balance = bool(getattr(args, "no_balance", False))
    dry_run = bool(getattr(args, "dry_run", False))

    source, err_rc = _resolve_source_or_report(session, target_pane)
    if source is None:
        return err_rc

    raw_agent = getattr(args, "agent", None)
    agent = (
        raw_agent.strip()
        if isinstance(raw_agent, str) and raw_agent.strip()
        else str(source["agent"])
    )
    cwd = str(source["cwd"])
    slot = _next_slot_for_pane(session, source["pane"])
    cmd, pane_name = _build_pane_launch_spec(
        cfg,
        panemog_bin=panemog_bin,
        agent=agent,
        slot=slot,
        cwd=cwd,
        config_arg=config_arg,
    )

    if dry_run:
        if _stream_on(session):
            print(_stream_dry_run_line(f"clone pane {source['pane_id']} as {agent} in slot {slot}"))
            return 0
        print(
            _format_dry_run_new_pane_cmd(
                session,
                cmd,
                cwd=cwd,
                name=pane_name,
                floating=floating,
            )
        )
        return 0

    ok, pane_id_or_err = new_pane(
        session,
        cmd,
        cwd=cwd,
        name=pane_name,
        floating=floating,
    )
    if not ok:
        print(
            f"Failed to clone pane {source['pane_id']} as {agent} in session {session!r}: "
            f"{pane_id_or_err or 'new-pane failed'}",
            file=sys.stderr,
        )
        return 1

    kind = "floating" if floating else f"slot {slot}"
    pane_desc = pane_id_or_err or kind
    where = "" if _stream_on(session) else f" in {cwd}"
    print(f"Cloned pane {source['pane_id']} -> {agent} pane {pane_desc} ({kind}){where}")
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
            config=config_arg,
        )
        rc = balance_fn(balance_args)
        return rc if isinstance(rc, int) and not isinstance(rc, bool) else 0

    return 0


def cmd_swap(
    args: argparse.Namespace,
    *,
    panemog_bin: str,
) -> int:
    """Hot-swap a pane's running agent in place while preserving its working directory."""
    config_arg = getattr(args, "config", None)
    cfg = load_config(config_arg)
    session = _resolve_session(args, cfg)
    target_pane = getattr(args, "pane", None)
    force = bool(getattr(args, "force", False))
    dry_run = bool(getattr(args, "dry_run", False))

    source, err_rc = _resolve_source_or_report(session, target_pane)
    if source is None:
        return err_rc

    status = str(source.get("status") or "").strip().lower()
    if status in ACTIVE_SWAP_GUARD_STATUSES and not force and not dry_run:
        print(
            f"Refusing to swap pane {source['pane_id']} ({source['agent']}) while status is "
            f"{status!r}; pass --force to replace it anyway.",
            file=sys.stderr,
        )
        return 2

    raw_agent = getattr(args, "agent", None)
    if isinstance(raw_agent, str) and raw_agent.strip():
        new_agent = raw_agent.strip()
    else:
        agents = _configured_agents(cfg)
        if not sys.stdin.isatty():
            print(
                "Error: agent argument is required in non-interactive mode "
                f"(configured: {', '.join(agents)}).",
                file=sys.stderr,
            )
            return 2
        chosen_agent, prompt_rc = _prompt_agent_choice(agents, source)
        if chosen_agent is None:
            return prompt_rc
        new_agent = chosen_agent

    pane_id = str(source["pane_id"])
    term_id = str(source["term_id"])
    cwd = str(source["cwd"])
    slot = int(source.get("slot") or 1)
    cmd, pane_name = _build_pane_launch_spec(
        cfg,
        panemog_bin=panemog_bin,
        agent=new_agent,
        slot=slot,
        cwd=cwd,
        config_arg=config_arg,
    )

    if dry_run and _stream_on(session):
        print(_stream_dry_run_line(f"swap pane {pane_id} to {new_agent}"))
        return 0
    if dry_run:
        print(
            _format_dry_run_new_pane_cmd(
                session,
                cmd,
                cwd=cwd,
                name=pane_name,
                in_place=True,
                close_replaced_pane=True,
                pane_id=term_id,
            )
        )
        return 0

    ok, pane_id_or_err = new_pane(
        session,
        cmd,
        cwd=cwd,
        name=pane_name,
        in_place=True,
        close_replaced_pane=True,
        pane_id=term_id,
    )
    if not ok:
        print(
            f"Failed to swap pane {pane_id} to {new_agent} in session {session!r}: "
            f"{pane_id_or_err or 'new-pane failed'}",
            file=sys.stderr,
        )
        return 1

    source_state = source.get("state") or {}
    state_key = str(source_state.get("pane_id") or "").strip() or pane_id
    delete_pane_state(session, state_key)
    alt_key = term_id if state_key == pane_id else pane_id
    if alt_key != state_key and pane_state_path(session, alt_key).is_file():
        delete_pane_state(session, alt_key)

    new_desc = pane_id_or_err or term_id
    print(f"Swapped pane {pane_id} ({source['agent']} -> {new_agent}) -> {new_desc}")
    try:
        from panemog.atari_sfx import play_cue

        play_cue("pane_add", cfg)
    except Exception:
        pass
    return 0
