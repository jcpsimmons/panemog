"""Multi-repo workspace blueprints (`mog template`): JSON storage and multi-CWD KDL layouts."""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from panemog.config import (
    config_path,
    export_config_env,
    format_pane_title,
    get_agent_config,
    load_config,
)
from panemog.gitinfo import get_git_info
from panemog.layout import kdl_escape, parse_terminal_command, render_layout_mousebinds_kdl
from panemog.mouse_daemon import ensure_mouse_daemon
from panemog.presets import (
    _atomic_write_text,
    _extract_pane_command_details,
    _pane_id_sort_key,
)
from panemog.splash import play_splash, should_play_splash
from panemog.state import _safe_segment, list_pane_states, normalize_pane_id, state_dir
from panemog.zellij import (
    check_zellij,
    current_tab_info,
    delete_session,
    list_panes,
    list_sessions,
    list_tabs,
    pane_display_title,
)

__all__ = [
    "templates_dir",
    "sanitize_template_name",
    "capture_live_template",
    "save_template",
    "load_template",
    "list_templates",
    "delete_template",
    "render_template_kdl",
    "launch_template",
    "cmd_template",
]

_VALID_FRAME_STYLES = ("full", "titles", "none")


def templates_dir(config_override: str | Path | None = None) -> Path:
    """Return the directory where workspace blueprint JSON files are stored."""
    env_dir = os.environ.get("PANEMOG_TEMPLATES_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return config_path(config_override).parent / "templates"


def sanitize_template_name(name: str) -> str:
    """Sanitize a template name into a safe single filename stem."""
    if not isinstance(name, str):
        raise ValueError("Template name must be a string")
    raw = name.strip()
    if not raw or raw in (".", ".."):
        raise ValueError(f"Invalid template name {name!r}")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw)
    cleaned = re.sub(r"\.{2,}", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-.")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError(f"Invalid template name {name!r}")
    return cleaned


def _display_name_for(raw_name: str, safe_stem: str) -> str:
    """Use sanitized stem when input carried path separators or parent traversal."""
    return (
        safe_stem
        if ("/" in raw_name or "\\" in raw_name or ".." in raw_name)
        else raw_name.strip()
    )


def _template_path(
    name: str,
    *,
    config_override: str | Path | None = None,
) -> Path:
    root = templates_dir(config_override)
    safe = sanitize_template_name(name)
    candidate = root / f"{safe}.json"
    abs_root = Path(os.path.abspath(root))
    abs_candidate = Path(os.path.abspath(candidate))
    if not abs_candidate.is_relative_to(abs_root) or abs_candidate.parent != abs_root:
        raise ValueError(f"Unsafe template path for {name!r}")
    return candidate


def _default_agent(cfg: dict[str, Any]) -> str:
    rows = cfg.get("grid", {}).get("rows")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, list):
                for agent in row:
                    if isinstance(agent, str) and agent.strip():
                        return agent.strip()
    return "agy"


def _normalize_pane_cwd(raw_cwd: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(raw_cwd.strip())))


def _index_pane_states(
    session: str,
    states: list[dict[str, Any]] | dict[Any, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    raw_items: list[tuple[str | None, dict[str, Any]]] = []
    if states is None:
        raw_items = [
            (None, item)
            for item in list_pane_states(session)
            if isinstance(item, dict)
        ]
    elif isinstance(states, dict):
        raw_items = [
            (str(key), item)
            for key, item in states.items()
            if isinstance(item, dict)
        ]
    else:
        raw_items = [
            (None, item)
            for item in states
            if isinstance(item, dict)
        ]

    indexed: dict[str, dict[str, Any]] = {}
    for key_hint, st in raw_items:
        candidates = [c for c in (key_hint, st.get("pane_id")) if c is not None]
        for raw_pid in candidates:
            pid_str = str(raw_pid)
            norm = normalize_pane_id(pid_str)
            indexed.setdefault(pid_str, st)
            if norm:
                indexed.setdefault(norm, st)
                indexed.setdefault(f"terminal_{norm}", st)
    return indexed


def _filter_panes_by_tab_key(
    panes: list[dict[str, Any]],
    key: str,
) -> list[dict[str, Any]] | None:
    values = {p.get(key) for p in panes if p.get(key) is not None}
    if len(values) <= 1:
        return None
    active_val = next(
        (p.get(key) for p in panes if p.get("is_focused") and p.get(key) is not None),
        None,
    )
    if active_val is None:
        active_val = min(values, key=lambda x: str(x))
    return [p for p in panes if p.get(key) == active_val]


def _active_tab_panes(
    session: str,
    panes: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if panes is None:
        tab = current_tab_info(session)
        if tab is None:
            tabs = list_tabs(session)
            tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)
        all_panes = list_panes(session)
        if tab is not None and tab.get("tab_id") is not None:
            return [p for p in all_panes if p.get("tab_id") == tab["tab_id"]]
        if tab is not None and tab.get("position") is not None:
            return [p for p in all_panes if p.get("tab_position") == tab["position"]]
        return all_panes

    for key in ("tab_id", "tab_position"):
        filtered = _filter_panes_by_tab_key(panes, key)
        if filtered is not None:
            return filtered
    return list(panes)


def _infer_pane_agent_and_cwd(
    cfg: dict[str, Any],
    pane: dict[str, Any],
    state: dict[str, Any],
    fallback_cwd: str,
) -> tuple[str, str]:
    term_cmd = pane.get("terminal_command")
    cmd_agent, cmd_cwd = _extract_pane_command_details(term_cmd)
    if cmd_agent is None and term_cmd:
        parsed = parse_terminal_command(term_cmd)
        if parsed and Path(parsed[0]).name in cfg.get("agents", {}):
            cmd_agent = Path(parsed[0]).name

    raw_state_agent = str(state.get("agent") or "").strip()
    state_agent = raw_state_agent if raw_state_agent and raw_state_agent != "-" else None
    from panemog.machines import qualified_agent

    agent = qualified_agent(state, state_agent or cmd_agent or _default_agent(cfg))

    state_cwd = (
        str(state["cwd"]).strip()
        if isinstance(state.get("cwd"), str) and state["cwd"].strip()
        else None
    )
    pane_cwd = (
        str(pane["cwd"]).strip()
        if isinstance(pane.get("cwd"), str) and pane["cwd"].strip()
        else None
    )
    return agent, state_cwd or cmd_cwd or pane_cwd or fallback_cwd


def _extract_git_hints(
    cwd: str,
    state: dict[str, Any],
    git_cache: dict[str, Any],
) -> tuple[str, bool]:
    git_info = get_git_info(cwd, cache=git_cache) if cwd else None
    if git_info:
        return (
            str(git_info.get("branch") or "").strip(),
            bool(git_info.get("is_worktree", False)),
        )

    branch = str(state.get("branch") or "").strip()
    raw_wt = state.get("worktree") if "worktree" in state else state.get("is_worktree")
    if isinstance(raw_wt, str):
        wt_clean = raw_wt.strip()
        return (branch or wt_clean), bool(wt_clean)
    return branch, bool(raw_wt)


def capture_live_template(
    session: str,
    cfg: dict[str, Any],
    *,
    name: str,
    panes: list[dict[str, Any]] | None = None,
    states: list[dict[str, Any]] | dict[Any, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Capture active tab panes and saved states into a multi-repo template spec."""
    safe = sanitize_template_name(name)
    display_name = _display_name_for(name, safe)
    resolved_session = (
        (session or "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    tab_panes = _active_tab_panes(resolved_session, panes)
    terminals = [
        p
        for p in tab_panes
        if not p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
    ]
    state_map = _index_pane_states(resolved_session, states)
    fallback_cwd = os.getcwd()
    git_cache: dict[str, Any] = {}

    by_y: dict[int, list[dict[str, Any]]] = {}
    for pane in terminals:
        by_y.setdefault(int(pane.get("pane_y") or 0), []).append(pane)

    rows: list[list[dict[str, Any]]] = []
    for y in sorted(by_y):
        row_panes = sorted(
            by_y[y],
            key=lambda p: (int(p.get("pane_x") or 0), _pane_id_sort_key(p.get("id"))),
        )
        row_specs: list[dict[str, Any]] = []
        for pane in row_panes:
            raw_id = pane.get("id")
            st: dict[str, Any] = {}
            if raw_id is not None:
                pid_str = str(raw_id)
                norm = normalize_pane_id(pid_str)
                st = (
                    state_map.get(pid_str)
                    or state_map.get(f"terminal_{norm}")
                    or state_map.get(norm)
                    or {}
                )

            agent, cwd = _infer_pane_agent_and_cwd(cfg, pane, st, fallback_cwd)
            title = str(st.get("title") or pane.get("title") or "").strip()
            branch, is_worktree = _extract_git_hints(cwd, st, git_cache)
            row_specs.append(
                {
                    "agent": agent,
                    "cwd": cwd,
                    "branch": branch,
                    "worktree": is_worktree,
                    "title": title,
                }
            )
        rows.append(row_specs)

    grid_cfg = cfg.get("grid", {})
    return {
        "name": display_name,
        "version": 1,
        "session": resolved_session,
        "frame_style": str(grid_cfg.get("frame_style", "full")),
        "pane_tint": bool(grid_cfg.get("pane_tint", False)),
        "compact_bar": bool(grid_cfg.get("compact_bar", True)),
        "rows": rows,
    }


def save_template(
    name: str,
    spec: dict[str, Any],
    *,
    config_override: str | Path | None = None,
) -> Path:
    """Atomically persist a workspace template spec as JSON under ``templates_dir()``."""
    if not isinstance(spec, dict):
        raise ValueError("Template spec must be a dictionary")
    target = _template_path(name, config_override=config_override)
    payload = copy.deepcopy(spec)
    payload["name"] = _display_name_for(name, target.stem)
    content = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    _atomic_write_text(target, content)
    return target


def load_template(
    name: str,
    *,
    config_override: str | Path | None = None,
) -> dict[str, Any]:
    """Load a saved workspace template JSON dict by name."""
    target = _template_path(name, config_override=config_override)
    if not target.is_file():
        raise FileNotFoundError(f"Template {name!r} not found at {target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Corrupt template JSON in {target}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Invalid template payload in {target}: expected JSON object")
    data.setdefault("name", target.stem)
    return data


def list_templates(
    *,
    config_override: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return all valid saved template dictionaries sorted by name."""
    root = templates_dir(config_override)
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        if path.name.startswith("."):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        entry = dict(data)
        entry.setdefault("name", path.stem)
        items.append(entry)
    items.sort(key=lambda item: str(item.get("name") or "").lower())
    return items


def delete_template(
    name: str,
    *,
    config_override: str | Path | None = None,
) -> bool:
    """Delete a saved template JSON file by name. Returns True if removed."""
    target = _template_path(name, config_override=config_override)
    if not target.is_file():
        return False
    target.unlink()
    return True


def _normalize_pane_entry(
    raw_pane: Any,
    cfg: dict[str, Any],
    default_cwd: str,
) -> dict[str, str]:
    default_agent = _default_agent(cfg)
    if isinstance(raw_pane, str):
        return {"agent": raw_pane.strip() or default_agent, "cwd": default_cwd, "title": ""}
    if not isinstance(raw_pane, dict):
        raise ValueError(f"Invalid pane specification {raw_pane!r}; expected dict or str")

    agent = str(raw_pane.get("agent") or default_agent).strip() or default_agent
    raw_cwd = str(raw_pane.get("cwd") or "").strip()
    cwd = _normalize_pane_cwd(raw_cwd) if raw_cwd else default_cwd
    title = str(raw_pane.get("title") or "").replace("\r", " ").replace("\n", " ").strip()
    return {"agent": agent, "cwd": cwd, "title": title}


def _build_pane_args(
    agent_name: str,
    slot: int,
    pane_cwd: str,
    frame_style: str,
    config_override: str | Path | None = None,
) -> list[str]:
    arg_parts = [
        '"_pane"',
        '"--agent"',
        f'"{kdl_escape(agent_name)}"',
        '"--slot"',
        f'"{slot}"',
        '"--cwd"',
        f'"{kdl_escape(pane_cwd)}"',
    ]
    if slot == 1 and frame_style in _VALID_FRAME_STYLES:
        arg_parts.extend(['"--frame-style"', f'"{kdl_escape(frame_style)}"'])
    if config_override:
        arg_parts.extend(['"--config"', f'"{kdl_escape(str(config_override))}"'])
    return arg_parts


def render_template_kdl(
    spec: dict[str, Any],
    cfg: dict[str, Any],
    *,
    session_name: str,
    script_bin: str = "mog",
    config_override: str | Path | None = None,
) -> str:
    """Render a multi-CWD Zellij KDL layout from a template specification."""
    if not isinstance(spec, dict):
        raise ValueError("Template spec must be a dictionary")

    raw_rows = spec.get("rows")
    if (
        not isinstance(raw_rows, list)
        or not raw_rows
        or any(not isinstance(row, list) or not row for row in raw_rows)
    ):
        raise ValueError("Template 'rows' must be a non-empty list of non-empty pane lists")

    grid_cfg = cfg.get("grid", {})
    compact_bar = (
        bool(spec["compact_bar"])
        if "compact_bar" in spec and spec["compact_bar"] is not None
        else bool(grid_cfg.get("compact_bar", True))
    )
    frame_style = str(spec.get("frame_style") or grid_cfg.get("frame_style") or "full")
    raw_default_cwd = str(spec.get("cwd") or "").strip()
    default_cwd = _normalize_pane_cwd(raw_default_cwd) if raw_default_cwd else os.getcwd()

    normalized_rows = [
        [_normalize_pane_entry(pane, cfg, default_cwd) for pane in row]
        for row in raw_rows
    ]

    lines: list[str] = ["layout {"]
    safe_session_comment = (
        str(session_name or "").replace("\r", " ").replace("\n", " ").strip()
    )
    if safe_session_comment:
        lines.append(f"    // session: {safe_session_comment}")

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

    def _emit_row(row_panes: list[dict[str, str]], indent: str, slot_start: int) -> int:
        slot = slot_start
        for pane_spec in row_panes:
            agent_name = pane_spec["agent"]
            pane_cwd = pane_spec["cwd"]
            agent_cfg = get_agent_config(cfg, agent_name)
            label = str(agent_cfg.get("label") or agent_name)
            task_title = pane_spec["title"] or f"{label} · {slot}"
            pane_title = format_pane_title(
                cfg,
                agent_name,
                "",
                pane_display_title(cfg, session_name, "", agent_name, task_title, slot=slot),
            )
            arg_parts = _build_pane_args(
                agent_name, slot, pane_cwd, frame_style, config_override
            )

            lines.append(
                f'{indent}pane name="{kdl_escape(pane_title)}" '
                f'command="{kdl_escape(script_bin)}" {{'
            )
            lines.append(f'{indent}    cwd "{kdl_escape(pane_cwd)}"')
            lines.append(f"{indent}    args {' '.join(arg_parts)}")
            lines.append(f"{indent}}}")
            slot += 1
        return slot

    slot = 1
    if len(normalized_rows) == 1:
        if len(normalized_rows[0]) == 1:
            _emit_row(normalized_rows[0], "    ", slot)
        else:
            lines.append('    pane split_direction="vertical" {')
            _emit_row(normalized_rows[0], "        ", slot)
            lines.append("    }")
    else:
        lines.append('    pane split_direction="horizontal" {')
        for row in normalized_rows:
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


def _resolve_script_bin() -> str:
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
    return argv0 or "mog"


def _next_available_session_name(base: str, existing: dict[str, bool]) -> str:
    if base not in existing:
        return base
    idx = 2
    while f"{base}-{idx}" in existing:
        idx += 1
    return f"{base}-{idx}"


def _apply_template_grid_overrides(
    cfg: dict[str, Any],
    spec: dict[str, Any],
) -> dict[str, Any]:
    effective = copy.deepcopy(cfg)
    grid = effective.setdefault("grid", {})
    if "pane_tint" in spec and spec["pane_tint"] is not None:
        grid["pane_tint"] = bool(spec["pane_tint"])
    if spec.get("frame_style") in _VALID_FRAME_STYLES:
        grid["frame_style"] = str(spec["frame_style"])
    if "compact_bar" in spec and spec["compact_bar"] is not None:
        grid["compact_bar"] = bool(spec["compact_bar"])
    return effective


def _resolve_target_session(
    spec: dict[str, Any],
    cfg: dict[str, Any],
    session: str | None,
) -> str:
    return (
        (session or "").strip()
        or str(spec.get("session") or "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )


def _layout_path_for_session(session_name: str) -> Path:
    safe_name = _safe_segment(session_name) or "panemog"
    return state_dir() / "layouts" / f"{safe_name}.kdl"


def _prepare_template_launch(
    name: str,
    cfg: dict[str, Any],
    *,
    session: str | None = None,
    script_bin: str | None = None,
    config_override: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str, str, str, int]:
    """Load template, resolve session/overrides, and render KDL or return an error code."""
    try:
        spec = load_template(name, config_override=config_override)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return {}, {}, "", "", "", 2
    except FileNotFoundError:
        print(f"Template {name!r} not found.", file=sys.stderr)
        return {}, {}, "", "", "", 1

    effective_cfg = _apply_template_grid_overrides(cfg, spec)
    target_session = _resolve_target_session(spec, effective_cfg, session)
    resolved_bin = script_bin or _resolve_script_bin()
    try:
        kdl = render_template_kdl(
            spec,
            effective_cfg,
            session_name=target_session,
            script_bin=resolved_bin,
            config_override=config_override,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return {}, {}, "", "", "", 2
    return spec, effective_cfg, target_session, resolved_bin, kdl, 0


def launch_template(
    name: str,
    cfg: dict[str, Any],
    *,
    session: str | None = None,
    dry_run: bool = False,
    fresh: bool = False,
    new: bool = False,
    no_splash: bool = False,
    script_bin: str | None = None,
    config_override: str | Path | None = None,
) -> int:
    """Generate a multi-CWD KDL layout from a template and launch or attach to Zellij."""
    spec, effective_cfg, target_session, resolved_bin, kdl, err_rc = (
        _prepare_template_launch(
            name,
            cfg,
            session=session,
            script_bin=script_bin,
            config_override=config_override,
        )
    )
    if err_rc != 0:
        return err_rc

    layout_path = _layout_path_for_session(target_session)
    if dry_run:
        cmd_preview = shlex.join(
            [
                "zellij",
                "--new-session-with-layout",
                str(layout_path),
                "--session",
                target_session,
            ]
        )
        sys.stdout.write(_stream_layout_note() if _stream_on(target_session, cfg) else kdl)
        sys.stdout.write(f"// cmd: {cmd_preview}\n")
        return 0

    try:
        zellij_bin, _ = check_zellij()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    existing = dict(list_sessions())
    if new:
        target_session = _next_available_session_name(target_session, existing)
        layout_path = _layout_path_for_session(target_session)
        kdl = render_template_kdl(
            spec,
            effective_cfg,
            session_name=target_session,
            script_bin=resolved_bin,
            config_override=config_override,
        )

    is_new_session = (
        (target_session not in existing)
        or bool(existing[target_session])
        or bool(fresh)
    )
    if should_play_splash(effective_cfg, is_new_session=is_new_session, no_splash=no_splash):
        try:
            play_splash(effective_cfg)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if target_session in existing:
        is_exited = existing[target_session]
        if is_exited or fresh:
            if not is_exited:
                subprocess.run(
                    [zellij_bin, "kill-session", target_session],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            delete_session(target_session)
        else:
            if os.environ.get("ZELLIJ_SESSION_NAME") == target_session:
                print(
                    f"Already inside Zellij session {target_session!r}. "
                    "Use '--new' or '-s <name>' to start another grid.",
                    file=sys.stderr,
                )
                return 1
            ensure_mouse_daemon(target_session, config_path=config_override, cfg=effective_cfg)
            os.execvp(zellij_bin, [zellij_bin, "attach", target_session])
            return 0

    _atomic_write_text(layout_path, kdl)
    ensure_mouse_daemon(target_session, config_path=config_override, cfg=effective_cfg)
    export_config_env(config_override)
    os.execvp(
        zellij_bin,
        [
            zellij_bin,
            "--new-session-with-layout",
            str(layout_path),
            "--session",
            target_session,
        ],
    )
    return 0


def _template_summary(spec: dict[str, Any]) -> tuple[str, int, str, str]:
    rows = spec.get("rows") or []
    if not isinstance(rows, list):
        return "-", 0, "-", "-"
    shape = "+".join(str(len(r)) for r in rows if isinstance(r, list)) or "-"
    panes = sum(len(r) for r in rows if isinstance(r, list))
    seen_agents: list[str] = []
    seen_repos: list[str] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        for item in row:
            agent = str(item.get("agent") if isinstance(item, dict) else item or "").strip()
            cwd = str(item.get("cwd") or "").strip() if isinstance(item, dict) else ""
            if agent and agent not in seen_agents:
                seen_agents.append(agent)
            if cwd:
                repo = Path(cwd.rstrip("/\\")).name or cwd
                if repo not in seen_repos:
                    seen_repos.append(repo)
    return (
        shape,
        panes,
        ", ".join(seen_agents) if seen_agents else "-",
        ", ".join(seen_repos) if seen_repos else "-",
    )


def _format_template_show(spec: dict[str, Any]) -> str:
    shape, panes, _, _ = _template_summary(spec)
    lines = [
        f"Template: {spec.get('name', '-')}",
        f"Session:  {spec.get('session') or '-'}",
        f"Layout:   {shape} ({panes} panes)",
    ]
    slot = 1
    for r_idx, row in enumerate(spec.get("rows") or [], start=1):
        lines.append(f"Row {r_idx}:")
        if not isinstance(row, list):
            continue
        for item in row:
            if isinstance(item, dict):
                agent = str(item.get("agent") or "-")
                cwd = str(item.get("cwd") or "-")
                branch = str(item.get("branch") or "").strip()
                wt = bool(item.get("worktree"))
                title = str(item.get("title") or "").strip()
            else:
                agent, cwd, branch, wt, title = str(item), "-", "", False, ""
            parts = [f"  [{slot}] {agent:<8} {cwd}"]
            if branch:
                parts.append(f"[{branch} (wt)]" if wt else f"[{branch}]")
            if title:
                parts.append(f"- {title}")
            lines.append(" ".join(parts))
            slot += 1
    return "\n".join(lines) + "\n"


def _stream_on(session: str | None, cfg: dict[str, Any] | None = None) -> bool:
    """Stream privacy for template views: given session, then $ZELLIJ_SESSION_NAME, then config."""
    from panemog.redact import stream_redacted

    if cfg is None:
        cfg = load_config(None)
    resolved = (
        (session or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str((cfg or {}).get("grid", {}).get("session") or "panemog")
    )
    return stream_redacted(resolved)


def _stream_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Copy of a template spec with folders, branches and titles masked; agents and shape stay."""
    from panemog.redact import STREAM_HIDDEN, stream_label

    out = dict(spec)
    rows_out: list[Any] = []
    slot = 1
    for row in spec.get("rows") or []:
        if not isinstance(row, list):
            rows_out.append(row)
            continue
        new_row: list[Any] = []
        for item in row:
            if isinstance(item, dict):
                masked = dict(item)
                if masked.get("cwd"):
                    masked["cwd"] = STREAM_HIDDEN
                if masked.get("branch"):
                    masked["branch"] = ""
                if masked.get("title"):
                    masked["title"] = stream_label(slot=slot, agent=str(item.get("agent") or ""))
                new_row.append(masked)
            else:
                new_row.append(item)
            slot += 1
        rows_out.append(new_row)
    if isinstance(spec.get("rows"), list):
        out["rows"] = rows_out
    return out


def _stream_layout_note() -> str:
    from panemog.redact import STREAM_OFF_HINT

    return f"// layout hidden in stream mode (it names folders and titles); {STREAM_OFF_HINT}\n"


def _require_template_name(args: argparse.Namespace) -> tuple[str | None, int]:
    raw_name = getattr(args, "name", None)
    try:
        sanitize_template_name(raw_name)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return None, 2
    return raw_name, 0


def _cmd_template_list(
    *,
    cfg_override: str | None,
    use_json: bool,
    session: str | None = None,
) -> int:
    templates = list_templates(config_override=cfg_override)
    redacted = _stream_on(session, load_config(cfg_override))
    if redacted:
        templates = [_stream_spec(t) if isinstance(t, dict) else t for t in templates]
    if use_json:
        payload: dict[str, Any] = {"templates": templates}
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0
    if not templates:
        print("No templates saved.")
        return 0
    print(f"{'NAME':<16} {'SESSION':<14} {'SHAPE':<8} {'PANES':<6} {'AGENTS':<18} {'REPOS'}")
    for tpl in templates:
        name = str(tpl.get("name") or "-")
        sess = str(tpl.get("session") or "-")
        shape, panes, agents, repos = _template_summary(tpl)
        print(f"{name:<16} {sess:<14} {shape:<8} {panes:<6} {agents:<18} {repos}")
    return 0


def _cmd_template_show(
    args: argparse.Namespace,
    *,
    cfg_override: str | None,
    use_json: bool,
    dry_run: bool,
) -> int:
    raw_name, name_rc = _require_template_name(args)
    if raw_name is None:
        return name_rc
    if dry_run and not use_json:
        cfg = load_config(cfg_override)
        _, _, _, _, kdl, err_rc = _prepare_template_launch(
            raw_name,
            cfg,
            session=getattr(args, "session", None),
            config_override=cfg_override,
        )
        if err_rc != 0:
            return err_rc
        if _stream_on(getattr(args, "session", None), cfg):
            sys.stdout.write(_stream_layout_note())
            return 0
        sys.stdout.write(kdl)
        return 0

    try:
        spec = load_template(raw_name, config_override=cfg_override)
    except FileNotFoundError:
        print(f"Template {raw_name!r} not found.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    redacted = _stream_on(getattr(args, "session", None), load_config(cfg_override))
    if redacted:
        spec = _stream_spec(spec)
    if use_json:
        print(json.dumps({**spec, "redacted": True} if redacted else spec, indent=2))
        return 0
    sys.stdout.write(_format_template_show(spec))
    return 0


def _cmd_template_save(
    args: argparse.Namespace,
    *,
    cfg_override: str | None,
    use_json: bool,
    dry_run: bool,
) -> int:
    raw_name, name_rc = _require_template_name(args)
    if raw_name is None:
        return name_rc

    cfg = load_config(cfg_override)
    session = (
        getattr(args, "session", None)
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or cfg["grid"]["session"]
    )
    try:
        spec = capture_live_template(session, cfg, name=raw_name)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not spec.get("rows"):
        print(
            f"No open tiled panes found in active tab for session {session!r}.",
            file=sys.stderr,
        )
        return 1

    redacted = _stream_on(session, cfg)
    shown = _stream_spec(spec) if redacted else spec
    extra: dict[str, Any] = {"redacted": True} if redacted else {}
    if dry_run:
        payload: Any = {"dry_run": True, "template": shown, **extra} if use_json else shown
        print(json.dumps(payload, indent=2))
        return 0

    path = save_template(raw_name, spec, config_override=cfg_override)
    if use_json:
        print(json.dumps({"path": str(path), "template": shown, **extra}, indent=2))
        return 0
    _, pane_count, _, _ = _template_summary(spec)
    row_count = len(spec["rows"])
    print(f"Saved template {spec['name']!r} ({pane_count} panes, {row_count} rows) -> {path}")
    return 0


def _cmd_template_load(
    args: argparse.Namespace,
    *,
    cfg_override: str | None,
    use_json: bool,
    dry_run: bool,
) -> int:
    raw_name, name_rc = _require_template_name(args)
    if raw_name is None:
        return name_rc

    cfg = load_config(cfg_override)
    if use_json and dry_run:
        spec, _, target_session, _, kdl, err_rc = _prepare_template_launch(
            raw_name,
            cfg,
            session=getattr(args, "session", None),
            config_override=cfg_override,
        )
        if err_rc != 0:
            return err_rc
        layout_path = _layout_path_for_session(target_session)
        redacted = _stream_on(target_session, cfg)
        payload = {
            "name": spec.get("name", raw_name),
            "session": target_session,
            "dry_run": True,
            "kdl": _stream_layout_note() if redacted else kdl,
            "command": [
                "zellij",
                "--new-session-with-layout",
                str(layout_path),
                "--session",
                target_session,
            ],
        }
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0

    return launch_template(
        raw_name,
        cfg,
        session=getattr(args, "session", None),
        dry_run=dry_run,
        fresh=bool(getattr(args, "fresh", False)),
        new=bool(getattr(args, "new", False)),
        no_splash=bool(getattr(args, "no_splash", False)),
        config_override=cfg_override,
    )


def _cmd_template_delete(
    args: argparse.Namespace,
    *,
    cfg_override: str | None,
    use_json: bool,
    dry_run: bool,
) -> int:
    raw_name, name_rc = _require_template_name(args)
    if raw_name is None:
        return name_rc

    target = _template_path(raw_name, config_override=cfg_override)
    if dry_run:
        if not target.is_file():
            print(f"Template {raw_name!r} not found.", file=sys.stderr)
            return 1
        if use_json:
            print(
                json.dumps(
                    {"name": raw_name, "path": str(target), "dry_run": True, "deleted": False},
                    indent=2,
                )
            )
        else:
            print(f"[dry-run] Would delete template {raw_name!r} ({target})")
        return 0

    if not delete_template(raw_name, config_override=cfg_override):
        print(f"Template {raw_name!r} not found.", file=sys.stderr)
        return 1
    if use_json:
        print(json.dumps({"name": raw_name, "deleted": True}, indent=2))
    else:
        print(f"Deleted template {raw_name!r}")
    return 0


def cmd_template(args: argparse.Namespace) -> int:
    """Dispatch ``mog template <save|load|list|show|delete>`` actions."""
    action = getattr(args, "template_action", None) or getattr(args, "action", None)
    if not action:
        template_parser = getattr(args, "_template_parser", None)
        if template_parser is not None:
            template_parser.print_help()
        else:
            print(
                "Usage: mog template {save,load,list,show,delete} ...",
                file=sys.stderr,
            )
        return 2

    cfg_override = getattr(args, "config", None)
    use_json = bool(getattr(args, "json", False))
    dry_run = bool(getattr(args, "dry_run", False))

    if action == "list":
        return _cmd_template_list(
            cfg_override=cfg_override,
            use_json=use_json,
            session=getattr(args, "session", None),
        )
    if action == "show":
        return _cmd_template_show(
            args, cfg_override=cfg_override, use_json=use_json, dry_run=dry_run
        )
    if action == "save":
        return _cmd_template_save(
            args, cfg_override=cfg_override, use_json=use_json, dry_run=dry_run
        )
    if action in ("load", "run"):
        return _cmd_template_load(
            args, cfg_override=cfg_override, use_json=use_json, dry_run=dry_run
        )
    if action == "delete":
        return _cmd_template_delete(
            args, cfg_override=cfg_override, use_json=use_json, dry_run=dry_run
        )

    print(f"Unknown template action: {action!r}", file=sys.stderr)
    return 2
