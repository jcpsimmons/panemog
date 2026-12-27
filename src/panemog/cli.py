"""CLI entry point for panemog."""

from __future__ import annotations

import argparse
import copy
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from panemog.agent_context import (
    inject_command_context,
    install_panemog_skill,
    uninstall_panemog_skill,
)
from panemog.codex_hooks import install_codex_hooks, uninstall_codex_hooks
from panemog.config import (
    DEFAULT_CONFIG,
    DEFAULT_CONFIG_TOML,
    absolute_config_arg,
    config_path,
    export_config_env,
    get_agent_config,
    grid_rows_explicit,
    load_config,
    parse_agents_spec,
    split_target,
)
from panemog.dashboard import cmd_top, default_actions, run_dashboard
from panemog.gitinfo import format_git_badge, get_git_info
from panemog.harnesses import uses_generic_watcher
from panemog.hooks import (
    handle_hook,
    install_agy_hooks,
    install_claude_hooks,
    uninstall_agy_hooks,
    uninstall_claude_hooks,
)
from panemog.layout import (
    balanced_row_counts,
    generate_balance_layout_kdl,
    generate_layout_kdl,
    parse_terminal_command,
)
from panemog.mouse_daemon import ensure_mouse_daemon
from panemog.presets import apply_preset_to_config, validate_preset_name
from panemog.pty_redact import run_pty_redacted_proxy
from panemog.redact import (
    collect_local_redact_terms,
    is_redacted,
    mask_pane_record,
    set_redacted,
    stream_redacted,
    strip_unsafe_stream_args,
)
from panemog.splash import play_splash, should_play_splash
from panemog.templates import launch_template
from panemog.state import (
    delete_pane_state,
    list_pane_states,
    load_pane_state,
    normalize_pane_id,
    prune_stale_pane_states,
    save_pane_state,
    state_dir,
)
from panemog.timing import (
    format_elapsed,
    is_stalled,
    status_age_seconds,
    transition_status,
)
from panemog.watcher import apply_fresh_state, ensure_agy_watcher, sync_agy_clears
from panemog.zellij import (
    ZellijMissingError,
    apply_pane_appearance,
    check_zellij,
    close_pane,
    current_tab_info,
    delete_session,
    extract_live_pane_ids,
    is_grid_pane,
    focus_pane_id,
    list_panes,
    list_sessions,
    list_tabs,
    override_layout,
    rename_pane,
    set_pane_color,
    set_pane_frame_style,
    zellij_install_hint,
    tiled_terminal_panes,
)


def _resolve_panemog_bin() -> str:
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


def _cmd_init(args: argparse.Namespace) -> int:
    target = config_path(args.config)
    if target.exists() and not args.force:
        print(f"Config already exists: {target} (use --force to overwrite)")
        return 0
    from panemog.onboard import recommended_rows_for_config, render_config_toml

    rows, installed = recommended_rows_for_config(copy.deepcopy(DEFAULT_CONFIG))
    target.parent.mkdir(parents=True, exist_ok=True)
    if installed:
        target.write_text(render_config_toml(rows), encoding="utf-8")
        grid = " / ".join(" ".join(row) for row in rows)
        note = f"detected {', '.join(installed)}; grid rows: {grid}"
    else:
        target.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
        note = (
            "no supported agent found on PATH; wrote the default agy + claude grid "
            "(install one, then edit grid.rows or run `mog --agents claude:4`)"
        )
    print(f"Wrote {target} ({note})")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    """Bootstrap a usable grid without changing existing Panemog preferences."""
    from panemog.onboard import missing_grid_agents, recommended_rows_for_config, render_config_toml

    target = config_path(args.config)
    try:
        if args.template or args.preset or args.fresh:
            raise ValueError("Use mog launch for --template, --preset or --fresh")
        if args.cols is not None and not args.agents:
            raise ValueError("--cols requires --agents")
        cfg = load_config(target)
        if args.agents is not None:
            rows = parse_agents_spec(args.agents, cols=args.cols)
            args.new = True  # Never attach to an unrelated grid when trying a shared layout.
        elif grid_rows_explicit(target):
            rows = cfg["grid"]["rows"]
        else:
            rows, installed = recommended_rows_for_config(cfg)
            if not installed:
                print(_NO_AGENTS_MESSAGE, file=sys.stderr)
                return 1

        if not isinstance(rows, list) or not rows or not all(
            isinstance(row, list) and row and all(isinstance(a, str) and a.strip() for a in row)
            for row in rows
        ):
            raise ValueError("Expected grid.rows to contain non-empty rows of agent names")
        missing = missing_grid_agents(rows, cfg)
        if missing:
            print(f"Missing agents: {', '.join(missing)}. Install them or choose a grid with "
                  "mog setup --agents <installed-agent>:4.", file=sys.stderr)
            return 1
        agents = {agent for row in rows for agent in row}
        hooks = [name for name in ("claude", "codex", "agy") if name in agents]
        print("Grid: " + " / ".join(" ".join(row) for row in rows))
        print(f"Config: {'keep' if target.exists() else 'create'} {target}")
        print("Title providers: " + ", ".join(cfg["summarizer"]["providers"] or ["heuristic"]))
        print("Hooks: " + (", ".join(hooks) or "none needed"))
        if args.dry_run:
            return 0

        check_zellij()
        if not target.exists():
            starter = render_config_toml(rows)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8") as out:
                out.write(starter)
        for name in hooks:
            _cmd_install(argparse.Namespace(only=name))
        sys.stdout.flush()  # Launch replaces this process, including buffered output.
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(f"mog setup: {exc}", file=sys.stderr)
        return 1
    return _cmd_launch(args)


def _cmd_install(args: argparse.Namespace) -> int:
    panemog_bin = _resolve_panemog_bin()
    targets = [args.only] if args.only else ["agy", "claude", "codex"]
    if "claude" in targets:
        p = install_claude_hooks(panemog_bin)
        print(f"Installed Claude Code hooks -> {p}")
    if "agy" in targets:
        p = install_agy_hooks(panemog_bin)
        print(f"Installed Antigravity CLI hooks -> {p}")
    if "codex" in targets:
        p = install_codex_hooks(panemog_bin)
        print(f"Installed Codex CLI hooks -> {p}")
    if not args.only:
        try:
            skill_path = install_panemog_skill()
            print(f"Installed panemog agent skill -> {skill_path}")
        except OSError:
            pass
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    targets = [args.only] if args.only else ["agy", "claude", "codex"]
    if "claude" in targets:
        p = uninstall_claude_hooks()
        if p:
            print(f"Removed panemog hooks from {p}")
    if "agy" in targets:
        p = uninstall_agy_hooks()
        if p:
            print(f"Removed panemog hooks from {p}")
    if "codex" in targets:
        p = uninstall_codex_hooks()
        if p:
            print(f"Removed panemog hooks from {p}")
    if not args.only:
        try:
            removed_skill = uninstall_panemog_skill()
            if removed_skill:
                print(f"Removed panemog agent skill -> {removed_skill}")
        except OSError:
            pass
    return 0


def _infer_cwd_from_command(cmd: str | None) -> str:
    parsed = parse_terminal_command(cmd)
    if not parsed:
        return ""
    _, args = parsed
    i = 0
    while i < len(args) - 1:
        if args[i] == "--cwd":
            return args[i + 1]
        i += 1
    return ""


def _build_status_row(
    cfg: dict[str, Any],
    pane_id: str,
    st: dict[str, Any],
    fallback_title: str = "",
    *,
    now: float,
    fallback_cwd: str = "",
    git_cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    age_sec = status_age_seconds(st, now=now) if st else None
    cwd = str(st.get("cwd") or fallback_cwd or "")
    git_info = get_git_info(cwd, cache=git_cache) if cwd else None
    return {
        "pane_id": pane_id,
        "agent": st.get("agent", "-"),
        "status": st.get("status", "-"),
        "age": format_elapsed(age_sec) if age_sec is not None else "-",
        "age_seconds": round(age_sec, 1) if age_sec is not None else None,
        "stalled": is_stalled(cfg, st, now=now) if st else False,
        "title": st.get("title") or fallback_title,
        "cwd": cwd,
        "git": git_info,
    }


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    session = args.session or os.environ.get("ZELLIJ_SESSION_NAME") or cfg["grid"]["session"]
    if getattr(args, "watch", False):
        return run_dashboard(
            session,
            cfg,
            interval=float(getattr(args, "interval", 1.0)),
            once=bool(getattr(args, "once", False)),
            keep_open=bool(getattr(args, "keep_open", False)),
            actions=default_actions(session, config_override=args.config),
        )
    panes = list_panes(session)
    live_ids = extract_live_pane_ids(panes)
    if live_ids:
        prune_stale_pane_states(session, live_ids)
    states = {str(s.get("pane_id")): s for s in list_pane_states(session)}
    now = time.time()
    git_cache: dict[str, Any] = {}

    rows: list[dict[str, Any]] = []
    if panes:
        for p in panes:
            if p.get("is_plugin"):
                continue
            pid = str(p.get("id", ""))
            st = states.get(pid) or states.get(f"terminal_{pid}") or {}
            if not is_grid_pane(p, st):
                continue
            fallback_cwd = _infer_cwd_from_command(p.get("terminal_command"))
            rows.append(
                _build_status_row(
                    cfg,
                    pid,
                    st,
                    str(p.get("title", "")),
                    now=now,
                    fallback_cwd=fallback_cwd,
                    git_cache=git_cache,
                )
            )
    else:
        for pid, st in sorted(states.items()):
            rows.append(_build_status_row(cfg, pid, st, now=now, git_cache=git_cache))

    redacted = stream_redacted(session)
    if redacted:
        rows = [
            mask_pane_record(r, slot=(states.get(r["pane_id"]) or states.get(f"terminal_{r['pane_id']}") or {}).get("slot"))
            for r in rows
        ]

    if args.json:
        payload: dict[str, Any] = {"session": session, "panes": rows}
        if redacted:
            payload["redacted"] = True
        print(json.dumps(payload, indent=2))
        return 0

    if not rows:
        print(f"No panes found for session {session!r}.")
        return 0

    stall_glyph = str(cfg.get("status", {}).get("stall_glyph") or "⏳")
    branch_badges = [format_git_badge(r.get("git")) or "-" for r in rows]
    branch_col_w = max(8, min(24, max((len(b) for b in branch_badges), default=1) + 2))
    print(f"Session: {session}")
    print(
        f"{'PANE':<12} {'AGENT':<8} {'STATUS':<9} {'AGE':<11} "
        f"{'TITLE':<26} {'BRANCH':<{branch_col_w}} {'CWD'}"
    )
    for r, badge in zip(rows, branch_badges):
        age_cell = f"{r['age']} {stall_glyph}" if r["stalled"] else str(r["age"])
        if len(badge) >= branch_col_w:
            badge_cell = badge[: branch_col_w - 2] + "…"
        else:
            badge_cell = badge
        print(
            f"{r['pane_id']:<12} {r['agent']:<8} {r['status']:<9} {age_cell:<11} "
            f"{str(r['title'])[:25]:<26} {badge_cell:<{branch_col_w}} {r['cwd']}"
        )
    return 0


def _inspect_active_tab(
    session: str | None,
) -> tuple[
    list[dict[str, Any]],
    int,
    list[tuple[str, int]],
    list[tuple[str, int]],
    int | None,
]:
    """Return ``(tiled_terminals, pane_count, top_bars, bottom_bars, tab_id)``."""
    tab = current_tab_info(session)
    if tab is None:
        tabs = list_tabs(session)
        tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)

    tab_id = tab.get("tab_id") if tab is not None else None
    panes = list_panes(session)
    if tab_id is not None:
        tab_panes = [p for p in panes if p.get("tab_id") == tab_id]
    elif tab is not None and tab.get("position") is not None:
        pos = tab["position"]
        tab_panes = [p for p in panes if p.get("tab_position") == pos]
    else:
        tab_panes = panes

    tiled_terminals = tiled_terminal_panes(session, tab_panes)
    # Keep reading order (top-to-bottom, left-to-right) so panes stay put visually.
    tiled_terminals.sort(
        key=lambda p: (
            int(p.get("pane_y") or 0),
            int(p.get("pane_x") or 0),
            int(p.get("id") or 0),
        )
    )
    pane_count = len(tiled_terminals)
    if pane_count == 0 and tab is not None:
        pane_count = int(tab.get("selectable_tiled_panes_count") or 0)

    min_term_y = min((int(p.get("pane_y") or 0) for p in tiled_terminals), default=0)
    bar_plugins = [
        p
        for p in tab_panes
        if p.get("is_plugin")
        and not p.get("is_floating")
        and not p.get("is_suppressed")
        and p.get("plugin_url")
        and (
            p.get("is_selectable") is False
            or (
                int(p.get("pane_rows") or 0) <= 2
                and str(p.get("plugin_url")).endswith(
                    ("tab-bar", "status-bar", "compact-bar")
                )
            )
        )
    ]
    bar_plugins.sort(key=lambda p: int(p.get("pane_y") or 0))

    top_bars: list[tuple[str, int]] = []
    bottom_bars: list[tuple[str, int]] = []
    for p in bar_plugins:
        url = str(p["plugin_url"])
        size = max(1, int(p.get("pane_rows") or 1))
        pane_y = int(p.get("pane_y") or 0)
        if pane_y == 0 or (tiled_terminals and pane_y < min_term_y):
            top_bars.append((url, size))
        else:
            bottom_bars.append((url, size))

    return tiled_terminals, pane_count, top_bars, bottom_bars, tab_id


def _launch_cwd_options(pane: dict[str, Any]) -> list[str | None]:
    """Folders a command pane may have been started in, likeliest first.

    Zellij matches on the start folder but only reports the current one. ``mog`` starts
    its panes in their ``--cwd``; panes from an older layout file were given none.
    """
    parsed = parse_terminal_command(pane.get("terminal_command"))
    if parsed is None:
        return [None]
    args = parsed[1]
    flag = None
    if "_pane" in args and "--cwd" in args[:-1]:
        flag = args[args.index("--cwd") + 1]
    current = pane.get("pane_cwd")
    order = [flag, None, current] if flag else [current, None]
    return list(dict.fromkeys(c or None for c in order))


def _cmd_balance(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    session = args.session or os.environ.get("ZELLIJ_SESSION_NAME") or cfg["grid"]["session"]
    check_zellij()

    tiled_terminals, pane_count, top_bars, bottom_bars, tab_id = _inspect_active_tab(session)
    if pane_count < 1:
        print(f"No tiled panes found in active tab for session {session!r}.", file=sys.stderr)
        return 1

    try:
        row_counts = balanced_row_counts(pane_count, rows=args.rows, cols=args.cols)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    pane_commands = (
        [parse_terminal_command(p.get("terminal_command")) for p in tiled_terminals]
        if tiled_terminals
        else None
    )
    cwd_options = [_launch_cwd_options(p) for p in tiled_terminals]
    tries = [0] * len(tiled_terminals)

    def build_layout() -> str:
        return generate_balance_layout_kdl(
            row_counts,
            pane_commands=pane_commands,
            pane_cwds=[opts[min(tries[i], len(opts) - 1)] for i, opts in enumerate(cwd_options)],
            top_bars=top_bars,
            bottom_bars=bottom_bars,
        )

    kdl = build_layout()
    if args.dry_run:
        sys.stdout.write(kdl)
        return 0

    if getattr(args, "stream", False):
        set_redacted(True, session=session)

    if getattr(args, "no_agent_context", False):
        os.environ["PANEMOG_AGENT_CONTEXT"] = "0"

    before_ids = {p.get("id") for p in tiled_terminals if p.get("id") is not None}
    focused_id = next(
        (p.get("id") for p in tiled_terminals if p.get("is_focused") and p.get("id") is not None),
        None,
    )

    while True:
        ok, err = override_layout(
            session,
            kdl,
            apply_only_to_active_tab=True,
            retain_existing_terminal_panes=True,
            retain_existing_plugin_panes=False,
        )
        if not ok:
            print(
                f"Failed to balance session {session!r}: {err or 'override-layout failed'}",
                file=sys.stderr,
            )
            return 1
        if not before_ids:
            break

        # A slot Zellij could not match to its running pane opened a duplicate. Close the
        # duplicates, then lay the grid out again with another start folder for those slots,
        # because closing them alone leaves holes.
        strays = [
            p
            for p in list_panes(session)
            if (tab_id is None or p.get("tab_id") == tab_id)
            and not p.get("is_plugin")
            and not p.get("is_floating")
            and not p.get("is_suppressed")
            and p.get("id") is not None
            and p.get("id") not in before_ids
        ]
        for p in strays:
            close_pane(session, f"terminal_{p['id']}")
        missed = {p.get("terminal_command") for p in strays if p.get("terminal_command")}
        retry = False
        for i, p in enumerate(tiled_terminals):
            if p.get("terminal_command") in missed and tries[i] + 1 < len(cwd_options[i]):
                tries[i] += 1
                retry = True
        if not retry:
            break
        kdl = build_layout()

    if focused_id is not None:
        focus_pane_id(session, f"terminal_{focused_id}")

    shape = " + ".join(str(c) for c in row_counts)
    noun = "pane" if pane_count == 1 else "panes"
    print(f"Balanced {pane_count} {noun} -> {shape}")
    return 0


def _cmd_refresh(args: argparse.Namespace) -> int:
    """Re-apply current config titles and color/tint settings to all open panes."""
    cfg = load_config(args.config)
    if args.tint:
        cfg["grid"]["pane_tint"] = True
    elif args.no_tint:
        cfg["grid"]["pane_tint"] = False

    session = args.session or os.environ.get("ZELLIJ_SESSION_NAME") or cfg["grid"]["session"]
    check_zellij()

    panes = list_panes(session)
    if not panes:
        print(f"No open panes found for session {session!r}.", file=sys.stderr)
        return 1

    live_ids = extract_live_pane_ids(panes)
    if live_ids:
        prune_stale_pane_states(session, live_ids)
    sync_agy_clears(session, cfg)
    states = {str(s.get("pane_id")): s for s in list_pane_states(session)}
    if any(st.get("agent") == "agy" for st in states.values()):
        ensure_agy_watcher(_resolve_panemog_bin(), session, config_override=args.config)
    pane_tint = bool(cfg.get("grid", {}).get("pane_tint", False))
    updated = 0

    for p in panes:
        if p.get("is_plugin") or p.get("is_suppressed"):
            continue
        raw_id = p.get("id")
        if raw_id is None:
            continue
        pid_str = str(raw_id)
        term_id = f"terminal_{pid_str}"
        st = states.get(pid_str) or states.get(term_id)
        if not is_grid_pane(p, st):
            continue
        if st:
            apply_pane_appearance(
                cfg,
                session,
                term_id,
                str(st.get("agent") or "claude"),
                str(st.get("status") or "idle"),
                str(st.get("title") or ""),
                reset_if_untinted=True,
                stalled=is_stalled(cfg, st),
                cwd=str(st.get("cwd") or _infer_cwd_from_command(p.get("terminal_command"))),
            )
            updated += 1
        elif not pane_tint:
            set_pane_color(session, term_id, reset=True)
            updated += 1

    mode_desc = "tinted" if pane_tint else "native terminal colors"
    noun = "pane" if updated == 1 else "panes"
    print(f"Refreshed {updated} {noun} ({mode_desc})")
    return 0


def _prepare_zsh_autolaunch(
    cmd_list: list[str],
    panemog_bin: str,
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[dict[str, str], Path]:
    """Create a self-cleaning ZDOTDIR shim that runs `cmd_list` as an interactive zsh job.

    Running the agent inside interactive zsh gives full POSIX job control (Ctrl+Z,
    `jobs`, `fg`, `bg`) while keeping the user's normal `~/.zshrc` and dropping right
    back to the prompt when the agent exits.
    """
    zdot_root = state_dir() / "zdot"
    zdot_root.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="mog-", dir=zdot_root))

    orig_zdot = os.environ.get("ZDOTDIR", "")
    real_dir = orig_zdot or str(Path.home())
    q_real = shlex.quote(real_dir)
    q_tmp = shlex.quote(str(tmp_dir))

    for fname in (".zshenv", ".zprofile", ".zlogin"):
        (tmp_dir / fname).write_text(
            f'[[ -f {q_real}/{fname} ]] && source {q_real}/{fname}\n',
            encoding="utf-8",
        )

    (tmp_dir / ".zshrc").write_text(
        f"""if [[ -n "${{PANEMOG_ORIG_ZDOTDIR:-}}" ]]; then
  export ZDOTDIR="$PANEMOG_ORIG_ZDOTDIR"
else
  unset ZDOTDIR
fi
[[ -f {q_real}/.zshrc ]] && source {q_real}/.zshrc
rm -rf {q_tmp} 2>/dev/null

_panemog_pane_exit_check() {{
  if (( ${{#jobstates}} == 0 )); then
    precmd_functions=(${{precmd_functions:#_panemog_pane_exit_check}})
    unset -f _panemog_pane_exit_check 2>/dev/null
    if [[ -n "${{PANEMOG_EXIT_BIN:-}}" && -n "${{ZELLIJ_PANE_ID:-}}" ]]; then
      "$PANEMOG_EXIT_BIN" _pane-exit >/dev/null 2>&1 &!
    fi
  fi
}}

_panemog_autolaunch() {{
  zle -D zle-line-init 2>/dev/null
  if [[ -n "${{_PANEMOG_ORIG_LINE_INIT:-}}" ]]; then
    zle -N zle-line-init "$_PANEMOG_ORIG_LINE_INIT"
    unset _PANEMOG_ORIG_LINE_INIT
  fi
  local cmd="$PANEMOG_LAUNCH_CMD"
  unset PANEMOG_LAUNCH_CMD
  if [[ -n "$cmd" ]]; then
    precmd_functions+=(_panemog_pane_exit_check)
    BUFFER="$cmd"
    zle accept-line
  fi
}}

if (( $+widgets[zle-line-init] )); then
  _PANEMOG_ORIG_LINE_INIT="${{widgets[zle-line-init]#user:}}"
fi
zle -N zle-line-init _panemog_autolaunch
""",
        encoding="utf-8",
    )

    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    env["ZDOTDIR"] = str(tmp_dir)
    if orig_zdot:
        env["PANEMOG_ORIG_ZDOTDIR"] = orig_zdot
    else:
        env.pop("PANEMOG_ORIG_ZDOTDIR", None)
    env["PANEMOG_LAUNCH_CMD"] = shlex.join(cmd_list)
    env["PANEMOG_EXIT_BIN"] = panemog_bin
    return env, tmp_dir


def _cmd_pane_start(args: argparse.Namespace) -> int:
    if os.environ.get("PANEMOG_CHILD"):
        return 0
    pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    if not pane_id:
        return 0
    cfg = load_config(args.config)
    session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or cfg["grid"]["session"]
    cwd = args.cwd or os.getcwd()
    apply_fresh_state(cfg, session, pane_id, args.agent, session_id="", cwd=cwd)
    if args.agent == "agy":
        ensure_agy_watcher(_resolve_panemog_bin(), session, config_override=args.config)
    return 0


def _cmd_pane_exit(args: argparse.Namespace) -> int:
    pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    if not pane_id:
        return 0
    cfg = load_config(args.config)
    session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or cfg["grid"]["session"]
    if pane_id:
        set_pane_color(session, pane_id, reset=True)
        delete_pane_state(session, pane_id)
    shell = os.environ.get("SHELL") or "/bin/zsh"
    rename_pane(session, pane_id, os.path.basename(shell))
    return 0


def _leave_pane(cfg: dict[str, Any], session: str, pane_id: str, rc: int, *, shell: bool = True) -> int:
    """Drop the pane's agent state and, when configured, hand the pane to a shell."""
    if pane_id:
        set_pane_color(session, pane_id, reset=True)
        delete_pane_state(session, pane_id)
    if shell and cfg.get("grid", {}).get("shell_on_exit", True):
        shell_bin = os.environ.get("SHELL") or "/bin/zsh"
        if pane_id:
            rename_pane(session, pane_id, os.path.basename(shell_bin))
        os.execvp(shell_bin, [shell_bin])
    return rc


def _cmd_pane(args: argparse.Namespace) -> int:
    export_config_env(args.config)  # the agent's hooks and workers inherit it
    cfg = load_config(args.config)
    agent_name = args.agent
    agent_cfg = get_agent_config(cfg, agent_name)
    session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or cfg["grid"]["session"]
    pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    cwd = args.cwd or os.getcwd()
    base_agent, machine = split_target(agent_name)
    remote_cwd = ""
    if machine:
        from panemog.machines import MachineError, remote_dir

        agent_name = base_agent
        remote_cwd = getattr(args, "remote_cwd", None)
        if remote_cwd is None:
            try:
                remote_cwd = remote_dir(cfg, machine, cwd)
            except MachineError:
                remote_cwd = ""  # `mog _remote` prints the config problem in the pane

    if args.frame_style and pane_id:
        set_pane_frame_style(session, args.frame_style)

    if pane_id:
        norm_id = normalize_pane_id(pane_id)
        existing = (
            load_pane_state(session, pane_id)
            or (load_pane_state(session, norm_id) if norm_id else {})
            or (load_pane_state(session, f"terminal_{norm_id}") if norm_id else {})
        )
        locked = bool(existing.get("title_locked") and existing.get("title"))
        label = str(agent_cfg.get("label") or agent_name)
        resume_id = str(getattr(args, "resume", None) or getattr(args, "attach", None) or "")
        initial_title = (
            str(existing["title"]) if locked
            else (str(getattr(args, "title", None) or "") or f"{label} · {args.slot}")
        )
        now = time.time()
        pane_state: dict[str, Any] = {
            "pane_id": pane_id,
            "session": session,
            "slot": args.slot,
            "agent": agent_name,
            "session_id": resume_id,
            "title": initial_title,
            "title_source": (
                str(existing.get("title_source") or "manual") if locked
                else ("session" if resume_id else "fresh")
            ),
            "cwd": "" if machine else cwd,
            "history": [],
            "updated": now,
        }
        if machine:
            pane_state.update(machine=machine, remote_cwd=remote_cwd)
        model, effort = getattr(args, "model", "") or "", getattr(args, "effort", "") or ""
        if model or effort:
            pane_state.update(model=model, effort=effort)
        if locked:
            pane_state["title_locked"] = True
        status0 = "idle" if resume_id else "fresh"
        transition_status(pane_state, status0, now=now)
        save_pane_state(session, pane_id, pane_state)
        if resume_id and agent_name == "claude":
            from panemog.forks import register_session_pane

            register_session_pane(session, resume_id, pane_id)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            agent_name,
            status0,
            initial_title,
            reset_if_untinted=True,
            cwd=cwd,
            slot=args.slot,
        )
        if machine or agent_name == "agy" or uses_generic_watcher(agent_name, cfg):
            ensure_agy_watcher(_resolve_panemog_bin(), session, config_override=args.config)

    if getattr(args, "take", None):
        from panemog.yoink import take_over

        taken = take_over(agent_name, args.take, str(args.resume or ""), now=bool(args.take_now))
        if taken is None:
            return _leave_pane(cfg, session, pane_id, 1)
        if taken != args.resume:  # the old tab switched chats while this pane waited
            args.resume = taken
            if pane_id:
                pane_state["session_id"] = taken
                save_pane_state(session, pane_id, pane_state)

    redacted = is_redacted(session)
    cmd_list = list(agent_cfg.get("command") or [agent_name]) + list(
        agent_cfg.get("args") or []
    )
    if redacted:
        cmd_list = strip_unsafe_stream_args(cmd_list)
    if getattr(args, "carry", None):
        from panemog.yoink import merge_carry

        cmd_list = merge_carry(cmd_list, args.carry)
    from panemog.machines import with_model

    launch = (str(getattr(args, "model", "") or ""), str(getattr(args, "effort", "") or ""))
    resume_arg = str(getattr(args, "resume", None) or "")
    if not machine:
        cmd_list = with_model(agent_name, cmd_list, *launch)
    if machine:
        resume_arg = ""
        cmd_list = [
            _resolve_panemog_bin(), "_remote", "--machine", machine, "--agent", agent_name,
            f"--dir={remote_cwd}",
        ]
        if getattr(args, "first_prompt", None):
            cmd_list += ["--first-prompt", args.first_prompt]
        if getattr(args, "resume", None):
            cmd_list += ["--resume", args.resume]
        for flag, value in zip(("--model", "--effort"), launch):
            if value:
                cmd_list += [flag, value]
        if args.config:
            cmd_list += ["--config", args.config]
    if resume_arg and agent_name in ("claude", "agy"):
        cmd_list += ["--resume", resume_arg]
    elif resume_arg and agent_name == "codex":
        cmd_list += ["resume", resume_arg]
    orig_cmd = cmd_list[0]
    exe = shutil.which(orig_cmd)
    rc = 0
    ran_shell_proxy = False
    if not exe:
        print(f"[panemog] {orig_cmd!r} not found on PATH.", file=sys.stderr)
        rc = 127
    else:
        cmd_list[0] = exe
        cmd_list, ctx_env = inject_command_context(
            "" if machine else agent_name,
            cmd_list,
            session=session,
            pane_id=pane_id,
            cfg=cfg,
            no_flag=bool(getattr(args, "no_agent_context", False)),
        )
        if getattr(args, "first_prompt", None) and not machine:
            from panemog.machines import first_prompt_args, take_first_prompt

            cmd_list += first_prompt_args(agent_name, take_first_prompt(args.first_prompt), cmd_list)
        if machine:
            ctx_env["PANEMOG_REMOTE_CWD"] = remote_cwd
        attach_id = str(getattr(args, "attach", None) or "")
        if attach_id and agent_name == "claude":
            # A running background session (a /fork copy) opens with `claude attach`;
            # `--resume` plus extra flags is refused while it runs.
            cmd_list = [cmd_list[0], "attach", attach_id[:8]]  # attach takes the short ID
        os.chdir(cwd)
        shell_on_exit = bool(cfg.get("grid", {}).get("shell_on_exit", True))
        shell = os.environ.get("SHELL") or "/bin/zsh"
        extra_terms = collect_local_redact_terms(cfg) if redacted else []
        use_pty_proxy = redacted and sys.stdin.isatty() and sys.stdout.isatty()
        if (
            shell_on_exit
            and os.path.basename(shell) == "zsh"
            and os.path.isfile(shell)
            and os.access(shell, os.X_OK)
        ):
            launch_cmd = list(cmd_list)
            if redacted and shutil.which(orig_cmd) == exe:
                launch_cmd[0] = orig_cmd
            env, _ = _prepare_zsh_autolaunch(launch_cmd, _resolve_panemog_bin(), extra_env=ctx_env)
            if use_pty_proxy:
                rc = run_pty_redacted_proxy(
                    [shell, "-i"],
                    env=env,
                    session=session,
                    extra_terms=extra_terms,
                )
                ran_shell_proxy = True
            else:
                os.execvpe(shell, [shell, "-i"], env)
        else:
            prev_env = {k: os.environ.get(k) for k in ctx_env}
            os.environ.update(ctx_env)
            try:
                if use_pty_proxy:
                    rc = run_pty_redacted_proxy(
                        cmd_list,
                        env=os.environ.copy(),
                        session=session,
                        extra_terms=extra_terms,
                    )
                else:
                    rc = subprocess.call(cmd_list)
            except KeyboardInterrupt:
                rc = 130
            finally:
                for k, orig_val in prev_env.items():
                    if orig_val is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = orig_val

    return _leave_pane(cfg, session, pane_id, rc, shell=not ran_shell_proxy)


def _next_available_session_name(base: str, existing: dict[str, bool]) -> str:
    """Return ``base`` if unused, else the first ``<base>-<N>`` not in ``existing``."""
    if base not in existing:
        return base
    idx = 2
    while f"{base}-{idx}" in existing:
        idx += 1
    return f"{base}-{idx}"


_NO_AGENTS_MESSAGE = (
    "No supported coding agent found on PATH (looked for claude, agy, codex, grok, opencode, cursor-agent).\n"
    "Install one (e.g. `npm i -g @anthropic-ai/claude-code`), then run `mog` again, "
    "or run `mog onboard` for guided setup."
)


def _warn_missing_agents(cfg: dict[str, Any]) -> None:
    """Note on stderr which configured agents are missing; the grid still launches as configured."""
    from panemog.onboard import missing_grid_agents

    missing = missing_grid_agents(cfg["grid"]["rows"], cfg)
    if not missing:
        return
    names = ", ".join(repr(name) for name in missing)
    print(
        f"Note: {names} not found on PATH; those panes will exit immediately. "
        "Launch only what you have with `mog --agents claude:4`, or edit grid.rows in your config.",
        file=sys.stderr,
    )


def _cmd_launch(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    template_name = getattr(args, "template", None)
    if template_name:
        return launch_template(
            str(template_name),
            cfg,
            session=getattr(args, "session", None),
            dry_run=bool(getattr(args, "dry_run", False)),
            fresh=bool(getattr(args, "fresh", False)),
            new=bool(getattr(args, "new", False)),
            no_splash=bool(getattr(args, "no_splash", False)),
            config_override=args.config,
        )

    preset_cwds: list[str] | None = None
    preset_session: str | None = None
    preset_name = getattr(args, "preset", None)
    if preset_name:
        try:
            validate_preset_name(preset_name)
            cfg, preset_cwds, preset_session = apply_preset_to_config(cfg, preset_name)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        except KeyError:
            print(f"Preset {preset_name!r} not found.", file=sys.stderr)
            return 1

    auto_rows = not (args.agents or preset_name or grid_rows_explicit(args.config))
    installed_agents: list[str] = []
    if auto_rows:
        from panemog.onboard import recommended_rows_for_config

        rows, installed_agents = recommended_rows_for_config(cfg)
        if installed_agents:
            cfg["grid"]["rows"] = rows

    if args.agents:
        cfg["grid"]["rows"] = parse_agents_spec(args.agents, cols=args.cols)
    elif args.cols:
        flat = [a for row in cfg["grid"]["rows"] for a in row]
        cfg["grid"]["rows"] = [
            flat[i : i + args.cols] for i in range(0, len(flat), args.cols)
        ]
    if args.tint:
        cfg["grid"]["pane_tint"] = True
    elif args.no_tint:
        cfg["grid"]["pane_tint"] = False

    session = args.session or preset_session or cfg["grid"]["session"]
    panemog_bin = _resolve_panemog_bin()
    slot_cwds = args.slot_cwd or preset_cwds or None
    kdl = generate_layout_kdl(cfg, panemog_bin=panemog_bin, cwd=args.cwd, slot_cwds=slot_cwds, config_override=args.config)

    if args.dry_run:
        if auto_rows and not installed_agents:
            print(_NO_AGENTS_MESSAGE, file=sys.stderr)
        sys.stdout.write(kdl)
        return 0

    if getattr(args, "stream", False):
        set_redacted(True, session=session)

    if getattr(args, "no_agent_context", False):
        os.environ["PANEMOG_AGENT_CONTEXT"] = "0"

    zellij_bin, _ = check_zellij()

    existing = dict(list_sessions())
    if getattr(args, "new", False):
        session = _next_available_session_name(session, existing)
    is_new_session = (session not in existing) or bool(existing[session]) or bool(args.fresh)
    if is_new_session:
        if auto_rows and not installed_agents:
            print(_NO_AGENTS_MESSAGE, file=sys.stderr)
            return 1
        if not auto_rows:
            _warn_missing_agents(cfg)
    if should_play_splash(
        cfg,
        is_new_session=is_new_session,
        no_splash=bool(getattr(args, "no_splash", False)),
    ):
        try:
            play_splash(cfg)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if session in existing:
        is_exited = existing[session]
        if is_exited or args.fresh:
            if not is_exited:
                subprocess.run(
                    [zellij_bin, "kill-session", session],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            delete_session(session)
        else:
            if os.environ.get("ZELLIJ_SESSION_NAME") == session:
                print(
                    f"Already inside Zellij session {session!r}. "
                    "Use 'mog --new' or 'mog -s <name>' to start another grid.",
                    file=sys.stderr,
                )
                return 1
            ensure_mouse_daemon(session, config_path=args.config, cfg=cfg)
            os.execvp(zellij_bin, [zellij_bin, "attach", session])
            return 0

    _lazy("panemog.find", "ensure_indexer")(cfg, args.config)
    layout_dir = state_dir() / "layouts"
    layout_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c for c in session if c.isalnum() or c in "-_.") or "panemog"
    layout_path = layout_dir / f"{safe_name}.kdl"
    layout_path.write_text(kdl, encoding="utf-8")

    ensure_mouse_daemon(session, config_path=args.config, cfg=cfg)
    export_config_env(args.config)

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


def _build_parser() -> argparse.ArgumentParser:
    from panemog.cli_parser import build_parser

    return build_parser()


# Commands whose handler takes only `args`, imported on first use.
_SIMPLE_COMMANDS: dict[str, tuple[str, str]] = {
    "share": ("panemog.share", "cmd_share"),
    "inbox": ("panemog.inbox", "cmd_inbox"),
    "next": ("panemog.navigator", "cmd_next"),
    "focus": ("panemog.focus", "cmd_focus"),
    "zoom": ("panemog.focus", "cmd_zoom"),
    "rename": ("panemog.renamer", "cmd_rename"),
    "pin": ("panemog.renamer", "cmd_rename"),
    "unpin": ("panemog.renamer", "cmd_rename"),
    "doctor": ("panemog.doctor", "cmd_doctor"),
    "history": ("panemog.history", "cmd_history"),
    "send": ("panemog.sender", "cmd_send"),
    "peek": ("panemog.peek", "cmd_peek"),
    "digest": ("panemog.peek", "cmd_digest"),
    "splash": ("panemog.splash", "cmd_splash"),
    "clear-at": ("panemog.mouse_clear", "cmd_clear_at"),
    "zoom-at": ("panemog.mouse_actions", "cmd_zoom_at"),
    "setup-wezterm": ("panemog.mouse_clear", "cmd_setup_wezterm"),
    "mouse": ("panemog.mouse_daemon", "cmd_mouse"),
    "alert": ("panemog.alerts", "cmd_alert"),
    "sound": ("panemog.atari_sfx", "cmd_sound"),
    "blast": ("panemog.blast", "cmd_blast"),
    "diff": ("panemog.diffview", "cmd_diff"),
    "relay": ("panemog.relay", "cmd_relay"),
    "route": ("panemog.router", "cmd_route"),
    "find": ("panemog.find", "cmd_find"),
    "_index": ("panemog.find", "cmd__index"),
    "_remote": ("panemog.machines", "cmd_remote"),
    "context": ("panemog.context_meter", "cmd_context"),
    "template": ("panemog.templates", "cmd_template"),
    "queue": ("panemog.queue", "cmd_queue"),
    "redact": ("panemog.redact", "cmd_redact"),
    "save": ("panemog.snapshots", "cmd_save"),
    "harnesses": ("panemog.harnesses", "cmd_harnesses"),
    "race": ("panemog.race", "cmd_race"),
    "setup-terminal": ("panemog.terminals", "cmd_setup_terminal"),
    "serve": ("panemog.web_cockpit", "cmd_serve"),
    "context-inject": ("panemog.agent_context", "cmd_context_inject"),
    "scores": ("panemog.scores", "cmd_scores"),
    "pet": ("panemog.pet", "cmd_pet"),
    "eye": ("panemog.eye", "cmd_eye"),
    "konami": ("panemog.konami", "cmd_konami"),
    "cart": ("panemog.cartridge", "cmd_cart"),
    "_mouse": ("panemog.mouse_daemon", "cmd__mouse"),
    "_pet": ("panemog.pet", "cmd__pet"),
    "_eye": ("panemog.eye", "cmd__eye"),
    "_vibe": ("panemog.vibe", "cmd__vibe"),
}


def _lazy(module: str, name: str) -> Any:
    import importlib

    return getattr(importlib.import_module(module), name)


def _cmd_fun(rest: list[str]) -> int:
    from panemog.cli_parser import FUN_COMMANDS

    if not rest or rest[0] in ("-h", "--help", "help"):
        print("usage: mog fun <toy> [args...]   (each also works as `mog <toy>`)\n")
        print("toys:")
        for name, desc in FUN_COMMANDS.items():
            print(f"  {name:<8} {desc}")
        return 0
    if rest[0] not in FUN_COMMANDS:
        print(f"mog fun: unknown toy {rest[0]!r} (choose from: {', '.join(FUN_COMMANDS)})", file=sys.stderr)
        return 2
    return main(rest)


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except ZellijMissingError:
        print("Error: zellij not found on PATH.", file=sys.stderr)
        print(zellij_install_hint(), file=sys.stderr)
        return 1


def _main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    from panemog.entry import fast_path as _fast_path

    fast = _fast_path(raw)
    if fast is not None:
        return fast
    if raw and raw[0] == "fun":
        return _cmd_fun(raw[1:])

    parser = _build_parser()
    args = parser.parse_args(raw)
    cmd = args.subcommand
    if getattr(args, "config", None):
        args.config = absolute_config_arg(args.config)

    if cmd in _SIMPLE_COMMANDS:
        return _lazy(*_SIMPLE_COMMANDS[cmd])(args)
    if cmd in (None, "launch"):
        return _cmd_launch(args)
    if cmd == "setup":
        return _cmd_setup(args)
    if cmd == "init":
        return _cmd_init(args)
    if cmd == "install":
        return _cmd_install(args)
    if cmd == "uninstall":
        return _cmd_uninstall(args)
    if cmd == "status":
        return _cmd_status(args)
    if cmd == "top":
        return cmd_top(args)
    if cmd == "balance":
        return _cmd_balance(args)
    if cmd == "add":
        return _lazy("panemog.adder", "cmd_add")(args, panemog_bin=_resolve_panemog_bin(), balance_fn=_cmd_balance)
    if cmd == "yoink":
        return _lazy("panemog.yoink", "cmd_yoink")(args, panemog_bin=_resolve_panemog_bin(), balance_fn=_cmd_balance)
    if cmd in ("wt", "worktree"):
        return _lazy("panemog.worktrees", "cmd_wt")(args, panemog_bin=_resolve_panemog_bin(), balance_fn=_cmd_balance)
    if cmd == "clone":
        return _lazy("panemog.clone_swap", "cmd_clone")(args, panemog_bin=_resolve_panemog_bin(), balance_fn=_cmd_balance)
    if cmd == "swap":
        return _lazy("panemog.clone_swap", "cmd_swap")(args, panemog_bin=_resolve_panemog_bin())
    if cmd == "close":
        return _lazy("panemog.closer", "cmd_close")(args, balance_fn=_cmd_balance)
    if cmd == "refresh":
        return _cmd_refresh(args)
    if cmd == "completion":
        from panemog.completion import render_completion

        sys.stdout.write(render_completion(args.shell))
        return 0
    if cmd == "setup-zellij":
        return _lazy("panemog.zellij_setup", "cmd_setup_zellij")(args, panemog_bin=_resolve_panemog_bin())
    if cmd == "clone-at":
        return _lazy("panemog.mouse_actions", "cmd_clone_at")(args, panemog_bin=_resolve_panemog_bin(), balance_fn=_cmd_balance)
    if cmd == "preset":
        return _lazy("panemog.presets", "cmd_preset")(args, launch_fn=_cmd_launch)
    if cmd == "restore":
        return _lazy("panemog.snapshots", "cmd_restore")(args, script_bin=_resolve_panemog_bin())
    if cmd == "onboard":
        return _lazy("panemog.onboard", "cmd_onboard")(args, panemog_bin=_resolve_panemog_bin())
    if cmd == "vibe":
        return _lazy("panemog.vibe", "cmd_vibe")(args, panemog_bin=_resolve_panemog_bin())
    if cmd == "diverge":
        return _lazy("panemog.divergence", "cmd_diverge")(args, panemog_bin=_resolve_panemog_bin())
    if cmd == "help":
        if getattr(args, "agent", False):
            return _lazy("panemog.agent_context", "cmd_help_agent")(args)
        topic = getattr(args, "topic", None)
        if topic:
            try:
                parser.parse_args([str(topic), "--help"])
            except SystemExit as exc:
                return int(exc.code or 0)
        parser.print_help()
        return 0
    if cmd == "hook":
        return handle_hook(args.agent, args.event, config_override=args.config)
    if cmd == "_fork-pane":
        return _lazy("panemog.forks", "cmd_fork_pane")(args, panemog_bin=_resolve_panemog_bin(), balance_fn=_cmd_balance)
    if cmd == "_pane":
        return _cmd_pane(args)
    if cmd == "_pane-start":
        return _cmd_pane_start(args)
    if cmd == "_pane-exit":
        return _cmd_pane_exit(args)
    if cmd in ("_worker", "_flash", "_watch"):
        return _fast_path(raw) or 0
    parser.print_help()
    return 2
