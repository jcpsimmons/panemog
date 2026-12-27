"""Thin wrapper around the Zellij CLI for pane renaming, tinting, and queries."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from typing import Any

from panemog.config import format_pane_title, get_agent_config
from panemog.gitinfo import pane_title_with_git
from panemog.state import log, normalize_pane_id


class ZellijMissingError(RuntimeError):
    """Raised when the zellij binary is not on PATH (the CLI prints an install hint)."""


def zellij_install_hint() -> str:
    """Return the one-line install hint for the current platform."""
    import sys

    if sys.platform == "darwin":
        return "Install it with: brew install zellij (or see https://zellij.dev)"
    return "Install it from https://zellij.dev"


def find_zellij() -> str | None:
    """Locate the zellij binary on PATH."""
    import shutil

    return shutil.which("zellij")


def check_zellij() -> tuple[str, str]:
    """Return (binary_path, version_string) or raise RuntimeError if missing."""
    binary = find_zellij()
    if not binary:
        raise ZellijMissingError(
            "zellij binary not found on PATH. Install Zellij (https://zellij.dev) first."
        )
    res = subprocess.run(
        [binary, "--version"], capture_output=True, text=True, timeout=5
    )
    version = (res.stdout or res.stderr or "").strip()
    return binary, version


def _base_cmd(session: str | None) -> list[str]:
    binary = find_zellij()
    if not binary:
        raise ZellijMissingError("zellij binary not found")
    cmd = [binary]
    if session:
        cmd.extend(["--session", session])
    return cmd


def _run_quiet(cmd: list[str], timeout: float = 2.0) -> bool:
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            log(f"zellij cmd failed rc={res.returncode}: {' '.join(cmd)} :: {err}")
            return False
        return True
    except Exception as exc:
        log(f"zellij cmd error: {' '.join(cmd)} :: {exc!r}")
        return False


def rename_pane(session: str | None, pane_id: str, title: str) -> bool:
    """Rename a specific Zellij pane."""
    cmd = _base_cmd(session) + ["action", "rename-pane", "-p", str(pane_id), title]
    return _run_quiet(cmd)


def set_pane_color(
    session: str | None,
    pane_id: str,
    bg: str = "",
    fg: str = "",
    reset: bool = False,
) -> bool:
    """Set or reset a Zellij pane's foreground/background color."""
    cmd = _base_cmd(session) + ["action", "set-pane-color", "-p", str(pane_id)]
    if reset:
        cmd.append("--reset")
        return _run_quiet(cmd)
    if bg:
        cmd.extend(["--bg", bg])
    if fg:
        cmd.extend(["--fg", fg])
    if not bg and not fg:
        return True
    return _run_quiet(cmd)


def set_pane_frame_style(session: str | None, style: str) -> bool:
    """Apply Zellij pane frame style ('full', 'titles', or 'none')."""
    if style not in ("full", "titles", "none"):
        return False
    cmd = _base_cmd(session) + ["action", "set-pane-frame-style", style]
    return _run_quiet(cmd)


def set_session_theme_mode(session: str | None, mode: str) -> bool:
    """Switch live Zellij session theme polarity (``light`` or ``dark``)."""
    if mode == "light":
        action = "set-light-theme"
    elif mode == "dark":
        action = "set-dark-theme"
    else:
        return False
    cmd = _base_cmd(session) + ["action", action]
    return _run_quiet(cmd)


def list_sessions() -> list[tuple[str, bool]]:
    """Return list of (session_name, is_exited) from `zellij list-sessions`."""
    binary = find_zellij()
    if not binary:
        return []
    res = subprocess.run(
        [binary, "list-sessions", "--no-formatting"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if res.returncode != 0:
        return []
    sessions: list[tuple[str, bool]] = []
    for raw in (res.stdout or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        name = line.split()[0]
        is_exited = "(EXITED" in line
        sessions.append((name, is_exited))
    return sessions


def delete_session(session: str) -> bool:
    """Delete an exited or active Zellij session cleanly."""
    binary = find_zellij()
    if not binary:
        return False
    return _run_quiet([binary, "delete-session", "--force", session], timeout=5.0)


def list_panes(session: str | None) -> list[dict[str, Any]]:
    """Query `zellij action list-panes -a -j` and return parsed pane objects."""
    cmd = _base_cmd(session) + ["action", "list-panes", "-a", "-j"]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            return []
        data = json.loads(res.stdout or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


_normalize_pane_id = normalize_pane_id


def is_grid_pane(pane: dict[str, Any], state: Any = None) -> bool:
    """Return False for plugins and for floating panes with no agent (shells, popups).

    A floating agent (``mog add -f``) still counts: it has saved pane state, or runs
    ``mog _pane`` before its first state is written.
    """
    if pane.get("is_plugin"):
        return False
    if not pane.get("is_floating") or state:
        return True
    return "_pane" in str(pane.get("terminal_command") or "").split()


def extract_live_pane_ids(panes: list[dict[str, Any]]) -> set[str]:
    """Return normalized IDs of non-plugin panes from `list_panes` output."""
    ids: set[str] = set()
    for p in panes:
        if p.get("is_plugin"):
            continue
        raw_id = p.get("id")
        if raw_id is None:
            continue
        norm = normalize_pane_id(raw_id)
        if norm:
            ids.add(norm)
    return ids


_normalize_pane_id = normalize_pane_id


def pane_focus_state(session: str | None, pane_id: str) -> str:
    """Return ``'focused'``, ``'unfocused'``, ``'missing'``, or ``'unknown'``."""
    panes = list_panes(session)
    if not panes:
        return "unknown"
    target = _normalize_pane_id(pane_id)
    for p in panes:
        if p.get("is_plugin"):
            continue
        if _normalize_pane_id(p.get("id", "")) == target:
            return "focused" if p.get("is_focused") else "unfocused"
    return "missing"


def current_tab_info(session: str | None) -> dict[str, Any] | None:
    """Query `zellij action current-tab-info -j` and return the active tab object."""
    cmd = _base_cmd(session) + ["action", "current-tab-info", "-j"]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout or "{}")
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def list_tabs(session: str | None) -> list[dict[str, Any]]:
    """Query `zellij action list-tabs -j` and return parsed tab objects."""
    try:
        cmd = _base_cmd(session) + ["action", "list-tabs", "-j"]
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            return []
        data = json.loads(res.stdout or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


def new_tab(
    session: str | None,
    *,
    name: str | None = None,
    layout_string: str | None = None,
    cwd: str | None = None,
    no_focus: bool = False,
    command: Sequence[str] | None = None,
) -> tuple[bool, str]:
    """Open a new Zellij tab via ``zellij action new-tab``."""
    try:
        cmd = _base_cmd(session)
    except RuntimeError as exc:
        return False, str(exc)
    cmd.extend(["action", "new-tab"])
    if name:
        cmd.extend(["--name", str(name)])
    if layout_string:
        cmd.extend(["--layout-string", str(layout_string)])
    if cwd:
        cmd.extend(["--cwd", str(cwd)])
    if no_focus:
        cmd.append("--no-focus")
    if command:
        cmd.append("--")
        cmd.extend(str(c) for c in command)
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if res.returncode != 0:
            msg = err or out or f"exit code {res.returncode}"
            log(f"zellij new-tab failed rc={res.returncode}: {msg}")
            return False, msg
        return True, out
    except Exception as exc:
        log(f"zellij new-tab error: {exc!r}")
        return False, str(exc)


def go_to_tab_name(
    session: str | None,
    name: str,
    *,
    create: bool = False,
) -> bool:
    """Switch focus to the named Zellij tab."""
    if not str(name or "").strip():
        return False
    cmd = _base_cmd(session) + ["action", "go-to-tab-name"]
    if create:
        cmd.append("--create")
    cmd.append(str(name))
    return _run_quiet(cmd)


def focused_client_pane_id(session: str | None) -> str | None:
    """Return normalized pane ID focused by the primary client via `list-clients`."""
    try:
        cmd = _base_cmd(session) + ["action", "list-clients"]
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if res.returncode != 0:
            return None
        for line in (res.stdout or "").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("CLIENT_ID"):
                continue
            cols = stripped.split()
            if len(cols) < 2:
                continue
            raw_id = cols[1]
            if raw_id.startswith("terminal_") or raw_id.isdigit():
                norm = normalize_pane_id(raw_id)
                if norm:
                    return norm
        return None
    except Exception:
        return None


def close_pane(session: str | None, pane_id: str) -> bool:
    """Close a specific Zellij pane by ID (e.g. ``terminal_8``)."""
    cmd = _base_cmd(session) + ["action", "close-pane", "-p", str(pane_id)]
    return _run_quiet(cmd)


def set_pane_border_style(
    session: str | None,
    pane_id: str,
    border_style: str,
) -> bool:
    """Change a pane's native Zellij border line style (e.g. ``heavy``, ``single``)."""
    cmd = _base_cmd(session) + [
        "action",
        "set-pane-border-style",
        "-p",
        str(pane_id),
        "--border-style",
        str(border_style),
    ]
    return _run_quiet(cmd)


def focus_pane_id(session: str | None, pane_id: str) -> bool:
    """Focus a specific Zellij pane by ID (e.g. ``terminal_0``)."""
    cmd = _base_cmd(session) + ["action", "focus-pane-id", str(pane_id)]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if res.returncode == 0:
            return True
        err = (res.stderr or "").strip()
        if "already focused" in err.lower():
            return True
        log(f"zellij cmd failed rc={res.returncode}: {' '.join(cmd)} :: {err}")
        return False
    except Exception as exc:
        log(f"zellij cmd error: {' '.join(cmd)} :: {exc!r}")
        return False


def toggle_fullscreen(session: str | None, pane_id: str | None = None) -> bool:
    """Toggle fullscreen on the focused pane or a specific Zellij pane."""
    cmd = _base_cmd(session) + ["action", "toggle-fullscreen"]
    if pane_id is not None and str(pane_id).strip():
        cmd.extend(["-p", str(pane_id).strip()])
    return _run_quiet(cmd)


def build_new_pane_cmd(
    session: str | None,
    command: Sequence[str] | None = None,
    *,
    cwd: str | None = None,
    name: str | None = None,
    direction: str | None = None,
    floating: bool = False,
    close_on_exit: bool = False,
    in_place: bool = False,
    close_replaced_pane: bool = False,
    pane_id: str | None = None,
    x: str | int | None = None,
    y: str | int | None = None,
    width: str | int | None = None,
    height: str | int | None = None,
    borderless: bool | None = None,
    pinned: bool | None = None,
    blocking: bool = False,
    binary: str | None = None,
) -> list[str]:
    """Build the ``zellij action new-pane`` command list."""
    if binary is None:
        cmd = _base_cmd(session)
    else:
        cmd = [binary]
        if session:
            cmd.extend(["--session", session])
    cmd.extend(["action", "new-pane"])
    if cwd:
        cmd.extend(["--cwd", str(cwd)])
    if name:
        cmd.extend(["--name", name])
    if direction:
        cmd.extend(["--direction", direction])
    if floating:
        cmd.append("--floating")
    if close_on_exit:
        cmd.append("--close-on-exit")
    if in_place:
        cmd.append("--in-place")
    if close_replaced_pane:
        cmd.append("--close-replaced-pane")
    if pane_id is not None and str(pane_id).strip():
        cmd.extend(["--pane-id", str(pane_id).strip()])
    if x is not None:
        cmd.extend(["--x", str(x)])
    if y is not None:
        cmd.extend(["--y", str(y)])
    if width is not None:
        cmd.extend(["--width", str(width)])
    if height is not None:
        cmd.extend(["--height", str(height)])
    if borderless is not None:
        cmd.extend(["--borderless", "true" if borderless else "false"])
    if pinned is not None:
        cmd.extend(["--pinned", "true" if pinned else "false"])
    if blocking:
        cmd.append("--blocking")
    if command:
        cmd.append("--")
        cmd.extend(str(c) for c in command)
    return cmd


def new_pane(
    session: str | None,
    command: Sequence[str] | None = None,
    *,
    cwd: str | None = None,
    name: str | None = None,
    direction: str | None = None,
    floating: bool = False,
    close_on_exit: bool = False,
    in_place: bool = False,
    close_replaced_pane: bool = False,
    pane_id: str | None = None,
    x: str | int | None = None,
    y: str | int | None = None,
    width: str | int | None = None,
    height: str | int | None = None,
    borderless: bool | None = None,
    pinned: bool | None = None,
    blocking: bool = False,
) -> tuple[bool, str]:
    """Open a new Zellij pane via ``zellij action new-pane``.

    Captures stdout (e.g. ``terminal_12``) and returns ``(ok, pane_id_or_err)``.
    """
    try:
        cmd = build_new_pane_cmd(
            session,
            command,
            cwd=cwd,
            name=name,
            direction=direction,
            floating=floating,
            close_on_exit=close_on_exit,
            in_place=in_place,
            close_replaced_pane=close_replaced_pane,
            pane_id=pane_id,
            x=x,
            y=y,
            width=width,
            height=height,
            borderless=borderless,
            pinned=pinned,
            blocking=blocking,
        )
    except RuntimeError as exc:
        return False, str(exc)

    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if res.returncode != 0:
            msg = err or out or f"exit code {res.returncode}"
            log(f"zellij new-pane failed rc={res.returncode}: {msg}")
            return False, msg
        return True, out
    except Exception as exc:
        log(f"zellij new-pane error: {exc!r}")
        return False, str(exc)


def write_chars(session: str | None, pane_id: str, text: str) -> bool:
    """Write literal characters to a specific Zellij pane."""
    cmd = _base_cmd(session) + ["action", "write-chars", "-p", str(pane_id), text]
    return _run_quiet(cmd)


def send_keys(session: str | None, pane_id: str, *keys: str) -> bool:
    """Send key presses to a specific Zellij pane."""
    if not keys:
        return True
    cmd = _base_cmd(session) + [
        "action",
        "send-keys",
        "-p",
        str(pane_id),
        *[str(k) for k in keys],
    ]
    return _run_quiet(cmd)


def write_bytes(session: str | None, pane_id: str, *byte_vals: int) -> bool:
    """Write raw byte values to a specific Zellij pane."""
    if not byte_vals:
        return True
    cmd = _base_cmd(session) + [
        "action",
        "write",
        "-p",
        str(pane_id),
        *[str(int(b)) for b in byte_vals],
    ]
    return _run_quiet(cmd)


def dump_screen(
    session: str | None,
    pane_id: str | None = None,
    *,
    full: bool = False,
    ansi: bool = False,
) -> str:
    """Dump viewport or scrollback contents of a Zellij pane via `dump-screen`."""
    try:
        cmd = _base_cmd(session) + ["action", "dump-screen"]
    except RuntimeError as exc:
        log(f"zellij dump-screen error: {exc!r}")
        return ""
    if pane_id is not None and str(pane_id).strip():
        cmd.extend(["-p", str(pane_id).strip()])
    if full:
        cmd.append("-f")
    if ansi:
        cmd.append("-a")
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            log(f"zellij dump-screen failed rc={res.returncode}: {' '.join(cmd)} :: {err}")
            return ""
        return res.stdout or ""
    except Exception as exc:
        log(f"zellij dump-screen error: {exc!r}")
        return ""


def _stack_sizes(layout_kdl: str) -> list[int]:
    """Number of panes in each stack of the live tabs in a ``dump-layout`` result."""
    sizes: list[int] = []
    depth = 0
    open_stacks: list[tuple[int, int]] = []  # (depth of the children, index into sizes)
    for raw in layout_kdl.splitlines():
        line = raw.strip()
        if line.startswith(("new_tab_template", "swap_tiled_layout", "swap_floating_layout")):
            break
        if line == "}":
            depth -= 1
            if open_stacks and depth < open_stacks[-1][0]:
                open_stacks.pop()
            continue
        if open_stacks and depth == open_stacks[-1][0] and re.match(r"pane(\s|$)", line):
            sizes[open_stacks[-1][1]] += 1
        if line.endswith("{"):
            depth += 1
            if re.match(r"pane\s(?:.*\s)?stacked=true(\s|$)", line):
                sizes.append(0)
                open_stacks.append((depth, len(sizes) - 1))
    return sizes


def tiled_terminal_panes(session: str | None, tab_panes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tiled terminals of one tab, including the collapsed members of a stack.

    Zellij 0.46.1 marks both a stack's collapsed panes and a pane hidden behind an
    in-place one as suppressed. Only the layout dump tells them apart: panes that share
    a position are a stack when the dump holds a stack of that size.
    """
    tiled = [p for p in tab_panes if not p.get("is_plugin") and not p.get("is_floating")]
    if not any(p.get("is_suppressed") for p in tiled):
        return tiled
    try:
        res = subprocess.run(
            _base_cmd(session) + ["action", "dump-layout"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
        )
        sizes = _stack_sizes(res.stdout or "") if res.returncode == 0 else []
    except Exception as exc:
        log(f"zellij dump-layout error: {exc!r}")
        sizes = []
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for p in tiled:
        key = tuple(p.get(k) for k in ("pane_x", "pane_y", "pane_columns", "pane_rows"))
        groups.setdefault(key, []).append(p)
    stacked: set[int] = set()
    for group in groups.values():
        if len(group) > 1 and len(group) in sizes:
            sizes.remove(len(group))
            stacked.update(id(p) for p in group)
    return [p for p in tiled if not p.get("is_suppressed") or id(p) in stacked]


def override_layout(
    session: str | None,
    layout_kdl: str,
    *,
    apply_only_to_active_tab: bool = True,
    retain_existing_terminal_panes: bool = True,
    retain_existing_plugin_panes: bool = False,
) -> tuple[bool, str]:
    """Apply a KDL layout string to a running Zellij session via `override-layout`."""
    cmd = _base_cmd(session) + ["action", "override-layout"]
    if apply_only_to_active_tab:
        cmd.append("--apply-only-to-active-tab")
    if retain_existing_terminal_panes:
        cmd.append("--retain-existing-terminal-panes")
    if retain_existing_plugin_panes:
        cmd.append("--retain-existing-plugin-panes")
    cmd.extend(["--layout-string", layout_kdl])

    def run() -> tuple[subprocess.CompletedProcess[str], str]:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        return res, (res.stderr or "").strip()

    try:
        res, err = run()
        if res.returncode != 0 and apply_only_to_active_tab and "No active tab found" in err:
            # Zellij 0.46.1 rejects the active-tab flag from the command line. Without the flag
            # it closes every tab the layout doesn't list, so only do that with a single tab.
            if len(list_tabs(session)) != 1:
                return False, "this Zellij version can only rebalance a session that has one tab"
            cmd.remove("--apply-only-to-active-tab")
            res, err = run()
        if res.returncode != 0:
            log(f"zellij override-layout failed rc={res.returncode}: {err}")
            return False, err
        return True, err
    except Exception as exc:
        log(f"zellij override-layout error: {exc!r}")
        return False, str(exc)


def pane_redaction(
    session: str | None,
    pane_id: str,
    slot: int | str | None = None,
) -> tuple[bool, int | str | None]:
    """Return ``(redacted, slot)`` for a pane header, re-reading stream privacy state.

    When redacted and ``slot`` is None, the slot comes from saved pane state, falling
    back to ``pane_id``. A failed redaction read counts as not redacted.
    """
    redacted = False
    try:
        from panemog.redact import is_redacted

        redacted = is_redacted(session)
    except Exception:
        redacted = False
    effective_slot: int | str | None = slot
    if effective_slot is None and redacted and session:
        try:
            from panemog.state import load_pane_state

            norm_id = normalize_pane_id(pane_id)
            st = (
                load_pane_state(session, pane_id)
                or (load_pane_state(session, norm_id) if norm_id else {})
            )
            if st.get("slot") is not None:
                effective_slot = st["slot"]
        except Exception:
            effective_slot = None
    if effective_slot is None:
        effective_slot = pane_id
    return redacted, effective_slot


def pane_display_title(
    cfg: dict[str, Any],
    session: str | None,
    pane_id: str,
    agent_name: str,
    task_title: str,
    *,
    cwd: str = "",
    slot: int | str | None = None,
) -> str:
    """Return the task text for a pane header: masked under stream privacy, else with git badge."""
    redacted, effective_slot = pane_redaction(session, pane_id, slot)
    if redacted:
        from panemog.redact import redact_title

        return redact_title(task_title, slot=effective_slot, agent=agent_name)
    machine = ""
    if session and cfg.get("machines"):
        from panemog.state import load_pane_state

        machine = str(load_pane_state(session, pane_id).get("machine") or "")
    if machine:
        tag = f"@{machine}"
        return task_title if tag in task_title else f"{task_title} {tag}".strip()
    return pane_title_with_git(cfg, task_title, cwd) if cwd else task_title


def format_resting_pane_title(
    cfg: dict[str, Any],
    session: str | None,
    pane_id: str,
    agent_name: str,
    status: str,
    task_title: str,
    *,
    stalled: bool = False,
    cwd: str = "",
    slot: int | str | None = None,
) -> str:
    """Format a pane's resting header, honoring stream privacy (``mog redact``).

    While working, the agent's latest progress line rides along: ``fix auth ▰▰▰▱▱ 60% ~2m``.
    """
    display = pane_display_title(cfg, session, pane_id, agent_name, task_title, cwd=cwd, slot=slot)
    if status == "working" and session and cfg.get("grid", {}).get("progress_in_title", True):
        try:
            from panemog.progress import suffix
            from panemog.state import load_pane_state

            extra = suffix(load_pane_state(session, pane_id))
            if extra:
                display = f"{display} {extra}" if display else extra
        except Exception:
            pass
    return format_pane_title(
        cfg,
        agent_name,
        status,
        display,
        stalled=stalled,
    )


def apply_pane_appearance(
    cfg: dict[str, Any],
    session: str | None,
    pane_id: str,
    agent_name: str,
    status: str,
    task_title: str,
    *,
    reset_if_untinted: bool = False,
    stalled: bool = False,
    cwd: str = "",
    slot: int | str | None = None,
) -> None:
    """Update both the Zellij pane title and optional color tint for the given pane."""
    if not pane_id:
        return
    formatted = format_resting_pane_title(
        cfg,
        session,
        pane_id,
        agent_name,
        status,
        task_title,
        stalled=stalled,
        cwd=cwd,
        slot=slot,
    )
    rename_pane(session, pane_id, formatted)

    if not cfg.get("grid", {}).get("pane_tint", False):
        if reset_if_untinted:
            set_pane_color(session, pane_id, reset=True)
        return

    if status == "fresh":
        set_pane_color(session, pane_id, reset=True)
        return

    agent_cfg = get_agent_config(cfg, agent_name)
    status_cfg = cfg.get("status", {})
    if status == "waiting":
        bg = status_cfg.get("waiting_bg", "") or agent_cfg.get("idle_bg", "")
        fg = status_cfg.get("waiting_fg", "") or agent_cfg.get("fg", "")
    elif status == "working":
        bg = agent_cfg.get("working_bg", "") or agent_cfg.get("idle_bg", "")
        fg = agent_cfg.get("fg", "")
    else:
        bg = agent_cfg.get("idle_bg", "")
        fg = agent_cfg.get("fg", "")
    if reset_if_untinted and not fg:
        set_pane_color(session, pane_id, reset=True)
        if not bg:
            return
    set_pane_color(session, pane_id, bg=bg, fg=fg)
