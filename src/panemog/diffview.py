"""Floating worktree diff & ship overlay (`mog diff`)."""

from __future__ import annotations

import argparse
import curses
import json
import locale
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from panemog.checkouts import shared_checkouts
from panemog.config import DEFAULT_CONFIG, format_pane_title, load_config
from panemog.dashboard import (
    _cwd_basename,
    _display_width,
    _infer_from_terminal_command,
    _pad_display,
    _pane_sort_key,
    _truncate_display,
)
from panemog.gitinfo import _is_git_worktree, _parse_porcelain_v2, format_git_badge
from panemog.layout import parse_terminal_command
from panemog.redact import mask_pane_record, stream_query, stream_redacted
from panemog.sender import format_terminal_pane_id, send_to_pane
from panemog.state import list_pane_states, log, normalize_pane_id
from panemog.worktrees import (
    _resolve_main_repo_root,
    clean_worktrees,
    collect_live_cwds,
    find_repo_root,
    list_git_worktrees,
)
from panemog.zellij import focus_pane_id, list_panes

__all__ = [
    "MAX_PATCH_LINES",
    "SHIP_PROMPT",
    "build_diff_parser",
    "cmd_diff",
    "collect_pane_diffs",
    "render_diff_list_lines",
    "render_patch_lines",
    "run_diff",
]

SHIP_PROMPT = "Review changes, run tests, commit cleanly, and push if appropriate."
MAX_PATCH_LINES = 400
_MAX_UNTRACKED_BYTES = 512 * 1024

_VALID_STATUSES = frozenset({"waiting", "working", "idle", "fresh"})
_LIST_FOOTER_HINTS = (
    "[j/k] move  [d/Enter] diff  [c] commit/ship  [f] focus  "
    "[w] clean wt  [r] refresh  [q] quit"
)
_PATCH_FOOTER_HINTS = (
    "[j/k] scroll  [Space/b] page  [c] ship  [f] focus  [w] clean wt  [Esc/q] back"
)

_ANSI_RESET = "\x1b[0m"
_ANSI_CODES: dict[str, str] = {
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "cyan": "36",
    "reverse": "7",
    "add": "32",
    "del": "31",
    "hunk": "36",
    "meta": "1",
    "info": "2",
    "warn": "33",
}

_STREAM_DIFF_NOTE = "Diffs and file names are hidden in stream mode. Run `mog redact off` to show them."

_RENAME_BRACE_RE = re.compile(r"\{[^{}]*? => ([^{}]*?)\}")


def _style_ansi(text: str, role: str, *, use_ansi: bool) -> str:
    if not use_ansi or not text:
        return text
    code = _ANSI_CODES.get(role)
    if not code:
        return text
    return f"\x1b[{code}m{text}{_ANSI_RESET}"


def _run_git(
    repo_root: Path,
    args: list[str],
    *,
    timeout: float = 5.0,
) -> subprocess.CompletedProcess[str] | None:
    """Run a git command in ``repo_root`` with stdin detached and UTF-8 safe decoding."""
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _unquote_git_path(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        inner = text[1:-1]
        out: list[str] = []
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                escapes = {
                    "n": "\n",
                    "t": "\t",
                    "r": "\r",
                    "\\": "\\",
                    '"': '"',
                }
                if nxt in escapes:
                    out.append(escapes[nxt])
                    i += 2
                    continue
                if nxt.isdigit() and i + 3 < len(inner):
                    oct_str = inner[i + 1 : i + 4]
                    if all("0" <= c <= "7" for c in oct_str):
                        out.append(chr(int(oct_str, 8)))
                        i += 4
                        continue
            out.append(ch)
            i += 1
        return "".join(out)
    return text


def _split_rename_arrow(rest: str) -> str:
    in_quotes = False
    escaped = False
    for idx in range(len(rest) - 3):
        ch = rest[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            continue
        if not in_quotes and rest[idx : idx + 4] == " -> ":
            return rest[idx + 4 :]
    return rest


def _normalize_porcelain_status(xy: str) -> str:
    if xy == "??":
        return "??"
    if xy == "!!":
        return "!!"
    x, y = xy[0], xy[1]
    if "U" in xy or xy in ("AA", "DD"):
        return "U"
    if x in ("A", "R", "C"):
        return "D" if y == "D" else x
    if y != " ":
        return y
    if x != " ":
        return x
    return "M"


def _parse_status_porcelain(output: str) -> list[tuple[str, str]]:
    """Parse ``git status --porcelain`` output into ``[(status, path), ...]``."""
    entries: list[tuple[str, str]] = []
    for raw_line in output.splitlines():
        line = raw_line.rstrip("\r\n")
        if len(line) < 4:
            continue
        xy = line[:2]
        if xy == "!!":
            continue
        rest = line[3:]
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            rest = _split_rename_arrow(rest)
        path = _unquote_git_path(rest)
        if path:
            entries.append((_normalize_porcelain_status(xy), path))
    return entries


def _normalize_numstat_path(raw_path: str) -> str:
    """Resolve git numstat rename notation (e.g. ``sub/{old => new}``) to destination path."""
    path = _unquote_git_path(raw_path)
    had_leading_slash = path.startswith("/")
    if "{" in path and " => " in path:
        path = _RENAME_BRACE_RE.sub(r"\1", path)
        while "//" in path:
            path = path.replace("//", "/")
        if not had_leading_slash and path.startswith("/"):
            path = path.lstrip("/")
    elif " => " in path:
        path = path.split(" => ", 1)[1]
    return _unquote_git_path(path)


def _parse_numstat(output: str) -> dict[str, tuple[int, int]]:
    """Parse ``git diff --numstat`` output into ``{path: (ins, del)}``."""
    stats: dict[str, tuple[int, int]] = {}
    for raw_line in output.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        ins_raw, del_raw, raw_path = parts
        try:
            ins_val = 0 if ins_raw == "-" else int(ins_raw)
        except ValueError:
            ins_val = 0
        try:
            del_val = 0 if del_raw == "-" else int(del_raw)
        except ValueError:
            del_val = 0
        norm_path = _normalize_numstat_path(raw_path)
        if norm_path:
            prev_ins, prev_del = stats.get(norm_path, (0, 0))
            stats[norm_path] = (prev_ins + ins_val, prev_del + del_val)
    return stats


def _read_untracked_lines(repo_root: Path, rel_path: str) -> list[str] | None:
    """Return text lines of an untracked regular file, or None if missing/binary/dir."""
    if rel_path.endswith("/"):
        return None
    candidate = repo_root / rel_path
    try:
        if not candidate.is_file() or candidate.is_symlink():
            return None
        size = candidate.stat().st_size
        if size > _MAX_UNTRACKED_BYTES:
            return None
        raw = candidate.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace").splitlines()


def _synthesize_untracked_patch(
    rel_path: str,
    lines: list[str],
    budget: int,
) -> list[str]:
    if budget <= 0:
        return []
    header = [
        f"diff --git a/{rel_path} b/{rel_path}",
        "new file mode 100644",
        "--- /dev/null",
        f"+++ b/{rel_path}",
        f"@@ -0,0 +1,{len(lines)} @@",
    ]
    block = header + [f"+{ln}" for ln in lines]
    return block[:budget]


def _collect_numstat_map(repo_root: Path) -> dict[str, tuple[int, int]]:
    head_res = _run_git(repo_root, ["diff", "--numstat", "HEAD"])
    if head_res is not None and head_res.returncode == 0:
        return _parse_numstat(head_res.stdout or "")

    merged: dict[str, tuple[int, int]] = {}
    for extra in (["diff", "--cached", "--numstat"], ["diff", "--numstat"]):
        res = _run_git(repo_root, extra)
        if res is not None and res.returncode == 0:
            for path, (ins_v, del_v) in _parse_numstat(res.stdout or "").items():
                prev_i, prev_d = merged.get(path, (0, 0))
                merged[path] = (prev_i + ins_v, prev_d + del_v)
    return merged


def _collect_raw_patch(repo_root: Path) -> str:
    head_res = _run_git(repo_root, ["diff", "--no-color", "HEAD"])
    if head_res is not None and head_res.returncode == 0:
        return head_res.stdout or ""

    chunks: list[str] = []
    for extra in (["diff", "--no-color", "--cached"], ["diff", "--no-color"]):
        res = _run_git(repo_root, extra)
        if res is not None and res.returncode == 0 and (res.stdout or "").strip():
            chunks.append((res.stdout or "").rstrip("\n"))
    return "\n".join(chunks)


def _collect_files_and_untracked(
    resolved_root: Path,
    status_entries: list[tuple[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Build file stat dicts and cached untracked line lists for ``resolved_root``."""
    files: list[dict[str, Any]] = []
    untracked_cache: dict[str, list[str]] = {}
    if not status_entries:
        return files, untracked_cache

    numstat_map = _collect_numstat_map(resolved_root)
    seen_paths: set[str] = set()
    for st_code, rel_path in status_entries:
        seen_paths.add(rel_path)
        if rel_path in numstat_map:
            ins_v, del_v = numstat_map[rel_path]
        elif st_code == "??":
            lines = _read_untracked_lines(resolved_root, rel_path)
            if lines is not None:
                untracked_cache[rel_path] = lines
                ins_v, del_v = len(lines), 0
            else:
                ins_v, del_v = 0, 0
        else:
            ins_v, del_v = 0, 0
        files.append(
            {
                "path": rel_path,
                "ins": ins_v,
                "del": del_v,
                "status": st_code,
            }
        )

    for extra_path, (ins_v, del_v) in numstat_map.items():
        if extra_path not in seen_paths:
            files.append(
                {
                    "path": extra_path,
                    "ins": ins_v,
                    "del": del_v,
                    "status": "M",
                }
            )
    return files, untracked_cache


def _collect_repo_diff_info(
    repo_root: Path,
    *,
    max_patch_lines: int = MAX_PATCH_LINES,
) -> dict[str, Any]:
    """Collect git branch, worktree status, file stats, and bounded patch for ``repo_root``."""
    resolved_root = repo_root.resolve()
    main_root = _resolve_main_repo_root(resolved_root)
    is_wt = _is_git_worktree(str(resolved_root))

    branch = ""
    ahead = 0
    behind = 0
    v2_res = _run_git(resolved_root, ["status", "--porcelain=v2", "--branch"])
    if v2_res is not None and v2_res.returncode == 0:
        v2_info = _parse_porcelain_v2(v2_res.stdout or "", is_worktree=is_wt)
        if v2_info:
            branch = str(v2_info.get("branch") or "")
            ahead = int(v2_info.get("ahead") or 0)
            behind = int(v2_info.get("behind") or 0)

    if not branch:
        br_res = _run_git(resolved_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        if br_res is not None and br_res.returncode == 0:
            branch = (br_res.stdout or "").strip()

    porcelain_res = _run_git(resolved_root, ["status", "--porcelain"])
    status_entries = (
        _parse_status_porcelain(porcelain_res.stdout or "")
        if porcelain_res is not None and porcelain_res.returncode == 0
        else []
    )

    files, untracked_cache = _collect_files_and_untracked(resolved_root, status_entries)
    insertions = sum(int(f["ins"]) for f in files)
    deletions = sum(int(f["del"]) for f in files)

    raw_patch = _collect_raw_patch(resolved_root) if files else ""
    patch_lines = raw_patch.splitlines() if raw_patch else []

    if files and max_patch_lines > 0:
        for f_entry in files:
            if f_entry["status"] != "??":
                continue
            u_lines = untracked_cache.get(f_entry["path"])
            if u_lines is None:
                continue
            synth = _synthesize_untracked_patch(
                f_entry["path"],
                u_lines,
                max_patch_lines + 1,
            )
            if synth:
                patch_lines.extend(synth)

    patch_total_lines = len(patch_lines)
    limit = max(0, int(max_patch_lines))
    patch_truncated = patch_total_lines > limit
    bounded_patch = "\n".join(patch_lines[:limit]) if limit > 0 else ""

    return {
        "repo_root": str(resolved_root),
        "main_repo_root": str(main_root),
        "branch": branch or "-",
        "ahead": ahead,
        "behind": behind,
        "is_worktree": bool(is_wt),
        "dirty": len(files) > 0,
        "dirty_files": len(files),
        "files": files,
        "insertions": insertions,
        "deletions": deletions,
        "patch": bounded_patch,
        "patch_truncated": patch_truncated,
        "patch_total_lines": patch_total_lines,
    }


def _infer_cwd_from_cmd(cmd: str | None) -> tuple[str, str]:
    agent, cwd = _infer_from_terminal_command(cmd)
    if cwd:
        return agent, cwd
    parsed = parse_terminal_command(cmd)
    if not parsed:
        return agent, ""
    _, cmd_args = parsed
    for tok in cmd_args:
        if tok.startswith("--cwd="):
            val = tok.split("=", 1)[1]
            if val:
                return agent, val
    return agent, ""


def _numeric_pane_id(pane_id: str) -> tuple[int, str]:
    try:
        return (int(pane_id), pane_id)
    except (TypeError, ValueError):
        return (sys.maxsize, pane_id)


def _filter_self_popup(
    panes: list[dict[str, Any]],
    states_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    self_pid = normalize_pane_id(os.environ.get("ZELLIJ_PANE_ID", ""))
    if not self_pid:
        return panes
    filtered: list[dict[str, Any]] = []
    for p in panes:
        pid = normalize_pane_id(p.get("id", "")) if p.get("id") is not None else ""
        cmd = str(p.get("terminal_command") or "")
        is_self = (
            bool(pid)
            and pid == self_pid
            and bool(p.get("is_floating"))
            and pid not in states_by_id
            and "diff" in cmd
        )
        if not is_self:
            filtered.append(p)
    return filtered


def _is_pane_id_target(target: str) -> bool:
    s = target.strip()
    if s.isdigit():
        return True
    return s.startswith("terminal_") and s[len("terminal_") :].isdigit()


def _matches_pane_filter(item: dict[str, Any], pane_filter: str) -> bool:
    needle = pane_filter.strip()
    if not needle:
        return True
    if _is_pane_id_target(needle):
        return normalize_pane_id(item.get("pane_id") or "") == normalize_pane_id(needle)
    lower = needle.lower()
    return any(
        lower in str(item.get(field) or "").lower()
        for field in ("pane_id", "term_id", "title", "branch", "cwd_name")
    )


def collect_pane_diffs(
    session: str,
    cfg: dict[str, Any] | None = None,
    *,
    dirty_only: bool = False,
    pane_filter: str | None = None,
    max_patch_lines: int = MAX_PATCH_LINES,
) -> list[dict[str, Any]]:
    """Collect git repository and diff summaries for panes in ``session``."""
    effective_cfg = cfg if cfg is not None else DEFAULT_CONFIG
    raw_states = list_pane_states(session)
    states_by_id: dict[str, dict[str, Any]] = {}
    for st in raw_states:
        if not isinstance(st, dict):
            continue
        pid = normalize_pane_id(str(st.get("pane_id") or ""))
        if pid:
            states_by_id[pid] = st

    try:
        raw_panes = list_panes(session)
    except RuntimeError:
        if not raw_states:
            raise
        raw_panes = []

    sources: list[tuple[str, str, dict[str, Any], dict[str, Any] | None]] = []
    if raw_panes:
        live_panes = [
            p
            for p in _filter_self_popup(raw_panes, states_by_id)
            if not p.get("is_plugin")
            and not p.get("is_suppressed")
            and p.get("id") is not None
        ]
        live_panes.sort(key=_pane_sort_key)
        seen_ids: set[str] = set()
        for pane in live_panes:
            pid = normalize_pane_id(pane.get("id"))
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            sources.append((pid, f"terminal_{pid}", states_by_id.get(pid, {}), pane))
    else:
        sorted_states = sorted(
            (st for st in raw_states if isinstance(st, dict) and st.get("pane_id") is not None),
            key=lambda s: _numeric_pane_id(normalize_pane_id(str(s.get("pane_id") or ""))),
        )
        seen_ids = set()
        for st in sorted_states:
            pid = normalize_pane_id(str(st.get("pane_id") or ""))
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            sources.append((pid, f"terminal_{pid}", st, None))

    repo_cache: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    agent_roots: dict[str, str] = {}

    for pid, term_id, st, pane in sources:
        cmd_agent, cmd_cwd = _infer_cwd_from_cmd(
            pane.get("terminal_command") if pane else None
        )
        if st.get("machine"):
            continue  # its files are on another machine, not in the local folder
        cwd = str(st.get("cwd") or (pane.get("cwd") if pane else "") or cmd_cwd or "").strip()
        if not cwd:
            continue

        repo_root = find_repo_root(cwd)
        if repo_root is None:
            continue

        cache_key = str(repo_root.resolve())
        git_data = repo_cache.get(cache_key)
        if git_data is None:
            git_data = _collect_repo_diff_info(
                repo_root, max_patch_lines=max_patch_lines
            )
            repo_cache[cache_key] = git_data

        agent = str(st.get("agent") or cmd_agent or "").strip()
        status = str(st.get("status") or "").strip()
        pane_title = str(pane.get("title") or "") if pane else ""
        title = str(st.get("title") or pane_title or _cwd_basename(cwd)).strip()
        is_focused = bool(pane.get("is_focused", False)) if pane else bool(st.get("is_focused", False))

        if agent and status in _VALID_STATUSES:
            formatted_title = format_pane_title(effective_cfg, agent, status, title)
        else:
            formatted_title = title

        item: dict[str, Any] = {
            "pane_id": pid,
            "term_id": term_id,
            "agent": agent,
            "status": status,
            "title": title,
            "formatted_title": formatted_title,
            "cwd": cwd,
            "cwd_name": _cwd_basename(cwd),
            "is_focused": is_focused,
            "repo_root": git_data["repo_root"],
            "main_repo_root": git_data["main_repo_root"],
            "branch": git_data["branch"],
            "ahead": git_data["ahead"],
            "behind": git_data["behind"],
            "is_worktree": git_data["is_worktree"],
            "dirty": git_data["dirty"],
            "dirty_files": git_data["dirty_files"],
            "files": [dict(f) for f in git_data["files"]],
            "insertions": git_data["insertions"],
            "deletions": git_data["deletions"],
            "patch": git_data["patch"],
            "patch_truncated": git_data["patch_truncated"],
            "patch_total_lines": git_data["patch_total_lines"],
        }

        if pane is not None and agent and agent != "-":
            agent_roots[pid] = cache_key
        if dirty_only and item["dirty_files"] <= 0:
            continue
        if pane_filter and not _matches_pane_filter(item, pane_filter):
            continue
        results.append(item)

    # Include peers hidden by -p so inspecting a single pane still warns.
    peers = shared_checkouts(agent_roots, resolved_roots=True)
    for item in results:
        item["shared_with"] = peers.get(item["pane_id"], [])
    return results


def stream_diff_items(
    session: str,
    cfg: dict[str, Any] | None,
    items: list[dict[str, Any]],
    redacted: bool,
) -> list[dict[str, Any]]:
    """Return display copies of diff items for stream privacy: slot labels and counts only.

    Titles become the pane header mask; folders, repo paths, branches, file names and
    patches are dropped. Counts (files, insertions, deletions, ahead, behind) stay.
    """
    if not redacted:
        return items
    try:
        slots = {
            normalize_pane_id(str(st.get("pane_id") or "")): st.get("slot")
            for st in list_pane_states(session)
            if isinstance(st, dict)
        }
    except Exception:
        slots = {}
    return [
        mask_pane_record(it, slot=slots.get(normalize_pane_id(str(it.get("pane_id") or ""))), cfg=cfg)
        for it in items
    ]


def _format_branch_meta(item: dict[str, Any]) -> str:
    branch_info = {
        "branch": item.get("branch") or "-",
        "dirty": False,
        "ahead": item.get("ahead") or 0,
        "behind": item.get("behind") or 0,
    }
    badge = format_git_badge(branch_info) or str(item.get("branch") or "-")
    if item.get("is_worktree"):
        return f"[wt] {badge}"
    return badge


def _format_stats_parts(item: dict[str, Any]) -> tuple[str, str, str]:
    dirty_files = int(item.get("dirty_files") or 0)
    if dirty_files <= 0:
        return "clean", "", ""
    noun = "file" if dirty_files == 1 else "files"
    ins = int(item.get("insertions") or 0)
    dels = int(item.get("deletions") or 0)
    return f"{dirty_files} {noun}", f"+{ins}", f"-{dels}"


def _format_card_header(
    item: dict[str, Any],
    idx: int,
    *,
    selected: bool,
    width: int,
    use_ansi: bool,
    redacted: bool = False,
) -> tuple[str, str]:
    marker = ">" if selected else " "
    left_plain = f"{marker} {idx + 1}. "

    title = str(item.get("formatted_title") or item.get("title") or item.get("cwd_name") or "-")
    branch_meta = _format_branch_meta(item)
    files_lbl, ins_lbl, del_lbl = _format_stats_parts(item)
    pane_lbl = f"pane {item.get('pane_id', '-')}"

    if files_lbl == "clean":
        stats_plain = "clean"
        stats_ansi = _style_ansi("clean", "dim", use_ansi=use_ansi)
    else:
        stats_plain = f"{files_lbl} {ins_lbl} {del_lbl}"
        stats_ansi = (
            f"{files_lbl} "
            f"{_style_ansi(ins_lbl, 'add', use_ansi=use_ansi)} "
            f"{_style_ansi(del_lbl, 'del', use_ansi=use_ansi)}"
        )

    focus_plain = " · focused" if item.get("is_focused") else ""
    branch_role = "warn" if item.get("is_worktree") else "cyan"
    if redacted:
        # No branch in stream mode; keep the worktree marker since it names nothing.
        branch_meta = "[wt]" if item.get("is_worktree") else ""
    branch_plain = f" · {branch_meta}" if branch_meta else ""
    meta_plain = f"{branch_plain} · {stats_plain} · {pane_lbl}{focus_plain}"
    meta_ansi = (
        (f" · {_style_ansi(branch_meta, branch_role, use_ansi=use_ansi)}" if branch_meta else "")
        + f" · {stats_ansi} · {_style_ansi(pane_lbl, 'dim', use_ansi=use_ansi)}"
        f"{_style_ansi(focus_plain, 'cyan', use_ansi=use_ansi)}"
    )

    avail_title = width - _display_width(left_plain) - _display_width(meta_plain)
    if avail_title >= 8:
        trunc_title = _truncate_display(title, avail_title)
        plain_line = _truncate_display(f"{left_plain}{trunc_title}{meta_plain}", width)
        if use_ansi:
            title_styled = _style_ansi(trunc_title, "bold", use_ansi=selected)
            ansi_line = f"{left_plain}{title_styled}{meta_ansi}"
        else:
            ansi_line = plain_line
        return plain_line, ansi_line

    plain_line = _truncate_display(f"{left_plain}{title}{meta_plain}", width)
    if not use_ansi:
        return plain_line, plain_line
    # Fall back to truncating plain_line so ANSI width stays within bounds.
    return plain_line, _style_ansi(plain_line, "bold", use_ansi=selected)


def _format_file_entry(
    file_entry: dict[str, Any],
    *,
    width: int,
    use_ansi: bool,
) -> tuple[str, str]:
    st = str(file_entry.get("status") or "M")
    path = str(file_entry.get("path") or "")
    ins = int(file_entry.get("ins") or 0)
    dels = int(file_entry.get("del") or 0)

    prefix_plain = "     "
    st_plain = _pad_display(st, 2)
    ins_plain = f"+{ins}"
    del_plain = f"-{dels}"
    right_plain = f"  {ins_plain} {del_plain}"

    avail_path = max(8, width - _display_width(prefix_plain) - _display_width(st_plain) - 2 - _display_width(right_plain))
    path_plain = _truncate_display(path, avail_path)

    full_plain = _truncate_display(
        f"{prefix_plain}{st_plain}  {path_plain}{right_plain}",
        width,
    )
    if not use_ansi:
        return full_plain, full_plain

    if _display_width(f"{prefix_plain}{st_plain}  {path_plain}{right_plain}") > width:
        return full_plain, full_plain

    st_role = (
        "add"
        if st in ("A", "??")
        else ("del" if st == "D" else ("warn" if st in ("M", "R", "C", "U") else "dim"))
    )
    ansi_line = (
        f"{prefix_plain}"
        f"{_style_ansi(st_plain, st_role, use_ansi=True)}  "
        f"{path_plain}  "
        f"{_style_ansi(ins_plain, 'add', use_ansi=True)} "
        f"{_style_ansi(del_plain, 'del', use_ansi=True)}"
    )
    return full_plain, ansi_line


def _build_diff_list_layout(
    session: str,
    items: list[dict[str, Any]],
    *,
    selected: int = 0,
    width: int = 100,
    use_ansi: bool = True,
    dirty_only: bool = False,
    max_files: int = 5,
    status_msg: str = "",
    redacted: bool = False,
) -> tuple[
    list[tuple[str, str]],
    list[tuple[str, str, str]],
    list[tuple[int, int]],
    set[int],
    list[tuple[str, str]],
]:
    width = max(1, int(width))
    dirty_panes = sum(1 for i in items if int(i.get("dirty_files") or 0) > 0)
    total_ins = sum(int(i.get("insertions") or 0) for i in items)
    total_del = sum(int(i.get("deletions") or 0) for i in items)
    pane_word = "pane" if len(items) == 1 else "panes"
    mode_tag = " [dirty-only]" if dirty_only else ""
    sess_part = f" · {session}" if session else ""

    raw_header = (
        f"panemog diff{sess_part} · {len(items)} {pane_word} "
        f"({dirty_panes} dirty, +{total_ins} -{total_del}){mode_tag}"
    )
    header_plain = _truncate_display(raw_header, width)
    if use_ansi and _display_width(raw_header) <= width:
        header_ansi = (
            _style_ansi(f"panemog diff{sess_part}", "bold", use_ansi=True)
            + f" · {len(items)} {pane_word} ({dirty_panes} dirty, "
            + _style_ansi(f"+{total_ins}", "add", use_ansi=True)
            + " "
            + _style_ansi(f"-{total_del}", "del", use_ansi=True)
            + f"){mode_tag}"
        )
    else:
        header_ansi = _style_ansi(header_plain, "bold", use_ansi=use_ansi)
    header_lines = [(header_plain, header_ansi)]
    if redacted:
        note = _truncate_display(f"  {_STREAM_DIFF_NOTE}", width)
        header_lines.append((note, _style_ansi(note, "warn", use_ansi=use_ansi)))

    body_lines: list[tuple[str, str, str]] = []
    card_spans: list[tuple[int, int]] = []
    card_header_indices: set[int] = set()

    if not items:
        empty_msg = (
            "  All clear — no dirty git worktrees."
            if dirty_only
            else "  No git repositories found in session panes."
        )
        body_lines.append(("", "", "normal"))
        trunc_empty = _truncate_display(empty_msg, width)
        body_lines.append((trunc_empty, _style_ansi(trunc_empty, "dim", use_ansi=use_ansi), "dim"))
        body_lines.append(("", "", "normal"))
    else:
        sel_idx = max(0, min(selected, len(items) - 1))
        file_cap = max(0, int(max_files))
        for idx, item in enumerate(items):
            body_lines.append(("", "", "normal"))
            card_start = len(body_lines)
            card_header_indices.add(card_start)
            h_plain, h_ansi = _format_card_header(
                item,
                idx,
                selected=(idx == sel_idx),
                width=width,
                use_ansi=use_ansi,
                redacted=redacted,
            )
            body_lines.append((h_plain, h_ansi, "card_header"))

            if item.get("shared_with"):
                peers = ", ".join(item["shared_with"])
                noun = "pane" if len(item["shared_with"]) == 1 else "panes"
                warning = _truncate_display(
                    f"     ! shared checkout with {noun} {peers} | mog wt <branch>", width
                )
                body_lines.append((warning, _style_ansi(warning, "warn", use_ansi=use_ansi), "warn"))

            raw_files = [] if redacted else (item.get("files") or [])
            if isinstance(raw_files, list) and raw_files and file_cap > 0:
                for f_entry in raw_files[:file_cap]:
                    if not isinstance(f_entry, dict):
                        continue
                    f_plain, f_ansi = _format_file_entry(
                        f_entry, width=width, use_ansi=use_ansi
                    )
                    st = str(f_entry.get("status") or "M")
                    role = (
                        "add"
                        if st in ("A", "??")
                        else ("del" if st == "D" else ("warn" if st in ("M", "R", "C", "U") else "normal"))
                    )
                    body_lines.append((f_plain, f_ansi, role))
                if len(raw_files) > file_cap:
                    extra = len(raw_files) - file_cap
                    more_plain = _truncate_display(
                        f"     … and {extra} more file(s) (d/Enter for diff)",
                        width,
                    )
                    body_lines.append(
                        (more_plain, _style_ansi(more_plain, "dim", use_ansi=use_ansi), "dim")
                    )

            card_spans.append((card_start, len(body_lines)))
        body_lines.append(("", "", "normal"))

    footer_lines: list[tuple[str, str]] = []
    if status_msg:
        st_plain = _truncate_display(f"  {status_msg}", width)
        footer_lines.append((st_plain, _style_ansi(st_plain, "warn", use_ansi=use_ansi)))
    hint_plain = _truncate_display(_LIST_FOOTER_HINTS, width)
    footer_lines.append((hint_plain, _style_ansi(hint_plain, "dim", use_ansi=use_ansi)))

    return header_lines, body_lines, card_spans, card_header_indices, footer_lines


def render_diff_list_lines(
    session: str | list[dict[str, Any]],
    items: list[dict[str, Any]] | None = None,
    *,
    selected: int = 0,
    width: int = 100,
    plain: bool = False,
    ansi: bool | None = None,
    dirty_only: bool = False,
    max_files: int = 5,
    status_msg: str = "",
    redacted: bool = False,
) -> list[str]:
    """Render ANSI or plain terminal lines for the diff & worktree list view.

    With ``redacted`` pass items from :func:`stream_diff_items`; file lists and
    branches are left out and a note says how to turn stream mode off.
    """
    if isinstance(session, list):
        resolved_session = ""
        resolved_items = session
    else:
        resolved_session = str(session or "")
        resolved_items = list(items or [])

    use_ansi = (not plain) if ansi is None else (bool(ansi) and not plain)
    header_lines, body_lines, _, _, footer_lines = _build_diff_list_layout(
        resolved_session,
        resolved_items,
        selected=selected,
        width=width,
        use_ansi=use_ansi,
        dirty_only=dirty_only,
        max_files=max_files,
        status_msg=status_msg,
        redacted=redacted,
    )
    idx = 1 if use_ansi else 0
    return (
        [h[idx] for h in header_lines]
        + [b[idx] for b in body_lines]
        + [f[idx] for f in footer_lines]
    )


def _classify_patch_line(line: str) -> str:
    if line.startswith(
        (
            "diff --git ",
            "index ",
            "--- ",
            "+++ ",
            "new file mode",
            "deleted file mode",
            "rename from ",
            "rename to ",
            "similarity index",
        )
    ):
        return "meta"
    if line.startswith("@@"):
        return "hunk"
    if line.startswith("+"):
        return "add"
    if line.startswith("-"):
        return "del"
    return "normal"


def _build_patch_layout(
    item: dict[str, Any] | str,
    *,
    scroll: int = 0,
    height: int | None = None,
    width: int = 100,
    use_ansi: bool = True,
    status_msg: str = "",
    redacted: bool = False,
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]], list[tuple[str, str]], int, int]:
    width = max(1, int(width))
    entry: dict[str, Any] = (
        {"patch": item} if isinstance(item, str) else dict(item or {})
    )

    pane_id = str(entry.get("pane_id") or "").strip()
    title = str(
        entry.get("formatted_title")
        or entry.get("title")
        or entry.get("cwd_name")
        or ""
    ).strip()
    branch = str(entry.get("branch") or "").strip()
    ins = int(entry.get("insertions") or 0)
    dels = int(entry.get("deletions") or 0)

    head_parts = ["diff"]
    if pane_id:
        head_parts.append(f"pane {pane_id}")
    if title:
        head_parts.append(title)
    if branch:
        head_parts.append(f"[wt] {branch}" if entry.get("is_worktree") else branch)
    head_plain = _truncate_display(f"{' · '.join(head_parts)} (+{ins} -{dels})", width)
    header_lines = [(head_plain, _style_ansi(head_plain, "bold", use_ansi=use_ansi))]

    all_body: list[tuple[str, str, str]] = []
    patch_text = "" if redacted else str(entry.get("patch") or "")
    if redacted:
        note = _truncate_display(f"  {_STREAM_DIFF_NOTE}", width)
        all_body.append((note, _style_ansi(note, "warn", use_ansi=use_ansi), "warn"))
    elif patch_text.strip():
        for raw_ln in patch_text.splitlines():
            expanded = raw_ln.replace("\t", "    ")
            role = _classify_patch_line(expanded)
            trunc = _truncate_display(expanded, width)
            styled = _style_ansi(trunc, role, use_ansi=use_ansi) if role != "normal" else trunc
            all_body.append((trunc, styled, role))
        if entry.get("patch_truncated"):
            total_l = int(entry.get("patch_total_lines") or len(all_body))
            note = _truncate_display(
                f"... (patch preview truncated: showing {len(all_body)} of {total_l} lines)",
                width,
            )
            all_body.append((note, _style_ansi(note, "info", use_ansi=use_ansi), "info"))
    else:
        raw_files = entry.get("files") or []
        if isinstance(raw_files, list) and raw_files:
            for f_entry in raw_files:
                if isinstance(f_entry, dict):
                    f_plain, f_ansi = _format_file_entry(
                        f_entry, width=width, use_ansi=use_ansi
                    )
                    all_body.append((f_plain, f_ansi, "normal"))
            msg = _truncate_display("  (no unified text diff available)", width)
            all_body.append((msg, _style_ansi(msg, "dim", use_ansi=use_ansi), "dim"))
        else:
            msg = _truncate_display("  (working tree clean — no changes)", width)
            all_body.append((msg, _style_ansi(msg, "dim", use_ansi=use_ansi), "dim"))

    total_body = len(all_body)
    footer_count = (1 if status_msg else 0) + 1

    if height is not None:
        avail_body = max(0, int(height) - len(header_lines) - footer_count)
        max_scroll = max(0, total_body - avail_body)
        clamped_scroll = max(0, min(int(scroll), max_scroll))
        visible_body = all_body[clamped_scroll : clamped_scroll + avail_body]
    else:
        max_scroll = max(0, total_body - 1) if total_body else 0
        clamped_scroll = max(0, min(int(scroll), max_scroll)) if scroll > 0 else 0
        visible_body = all_body[clamped_scroll:]

    footer_lines: list[tuple[str, str]] = []
    if status_msg:
        st_plain = _truncate_display(f"  {status_msg}", width)
        footer_lines.append((st_plain, _style_ansi(st_plain, "warn", use_ansi=use_ansi)))

    if total_body > 0 and visible_body:
        start_ln = clamped_scroll + 1
        end_ln = clamped_scroll + len(visible_body)
        hint_raw = f"[{start_ln}-{end_ln}/{total_body}]  {_PATCH_FOOTER_HINTS}"
    else:
        hint_raw = _PATCH_FOOTER_HINTS
    hint_plain = _truncate_display(hint_raw, width)
    footer_lines.append((hint_plain, _style_ansi(hint_plain, "dim", use_ansi=use_ansi)))

    return header_lines, visible_body, footer_lines, clamped_scroll, max_scroll


def render_patch_lines(
    item: dict[str, Any] | str,
    *,
    scroll: int = 0,
    height: int | None = None,
    width: int = 100,
    plain: bool = False,
    ansi: bool | None = None,
    status_msg: str = "",
    redacted: bool = False,
) -> list[str]:
    """Render ANSI-colorized or plain unified diff lines for a pane item."""
    use_ansi = (not plain) if ansi is None else (bool(ansi) and not plain)
    header_lines, visible_body, footer_lines, _, _ = _build_patch_layout(
        item,
        scroll=scroll,
        height=height,
        width=width,
        use_ansi=use_ansi,
        status_msg=status_msg,
        redacted=redacted,
    )
    idx = 1 if use_ansi else 0
    return (
        [h[idx] for h in header_lines]
        + [b[idx] for b in visible_body]
        + [f[idx] for f in footer_lines]
    )


def _target_term_id(item: dict[str, Any]) -> str:
    term_id = str(item.get("term_id") or "").strip()
    if term_id:
        return term_id
    return format_terminal_pane_id(item.get("pane_id"))


def _item_label(item: dict[str, Any]) -> str:
    return str(
        item.get("title")
        or item.get("branch")
        or item.get("pane_id")
        or _target_term_id(item)
    )


def _send_ship_prompt(
    session: str, item: dict[str, Any], *, label: str | None = None
) -> tuple[bool, str]:
    term_id = _target_term_id(item)
    if not term_id:
        return False, "Missing target pane ID"
    label = label or _item_label(item)
    try:
        ok = bool(send_to_pane(session, term_id, SHIP_PROMPT))
    except Exception as exc:
        return False, f"Error sending ship prompt to {label}: {exc}"
    if ok:
        return True, f"Sent review/commit prompt to {label}"
    return False, f"Failed to send ship prompt to {label}"


def _focus_selected_pane(
    session: str, item: dict[str, Any], *, label: str | None = None
) -> tuple[bool, str]:
    term_id = _target_term_id(item)
    if not term_id:
        return False, "Missing target pane ID"
    label = label or _item_label(item)
    try:
        ok = focus_pane_id(session, term_id)
    except Exception as exc:
        return False, f"Error focusing {label}: {exc}"
    if ok is False:
        return False, f"Failed to focus {label}"
    return True, f"Focused {label}"


def _resolve_main_branch(main_root: Path) -> str:
    for wt in list_git_worktrees(main_root):
        if wt.get("is_main") and wt.get("branch"):
            return str(wt["branch"])
    for candidate in ("master", "main"):
        res = _run_git(main_root, ["show-ref", "--verify", "--quiet", f"refs/heads/{candidate}"])
        if res is not None and res.returncode == 0:
            return candidate
    res = _run_git(main_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if res is not None and res.returncode == 0:
        br = (res.stdout or "").strip()
        if br and br != "HEAD":
            return br
    return "master"


def _is_worktree_merged(
    main_root: Path,
    wt_root: Path,
    branch: str,
) -> bool:
    main_branch = _resolve_main_branch(main_root)
    if branch and branch != "-" and not branch.startswith("detached"):
        if branch == main_branch:
            return True
        res = _run_git(main_root, ["merge-base", "--is-ancestor", branch, main_branch])
        if res is not None and res.returncode == 0:
            return True

    head_res = _run_git(wt_root, ["rev-parse", "HEAD"])
    if head_res is not None and head_res.returncode == 0:
        wt_head = (head_res.stdout or "").strip()
        if wt_head:
            anc = _run_git(main_root, ["merge-base", "--is-ancestor", wt_head, main_branch])
            return anc is not None and anc.returncode == 0
    return False


def _clean_merged_worktree(
    session: str,
    item: dict[str, Any],
    items: list[dict[str, Any]],
) -> tuple[bool, str]:
    raw_wt = str(item.get("repo_root") or item.get("cwd") or "").strip()
    raw_main = str(item.get("main_repo_root") or "").strip()
    if not raw_wt and not raw_main:
        return False, "No git repository for selected pane"

    wt_path = Path(raw_wt or raw_main).expanduser()
    if raw_main:
        main_path = Path(raw_main).expanduser()
    else:
        main_path = _resolve_main_repo_root(wt_path)

    branch = str(item.get("branch") or "-")
    is_wt = bool(item.get("is_worktree"))
    dirty_files = int(item.get("dirty_files") or 0)

    if is_wt and dirty_files > 0:
        return False, f"Worktree '{branch}' has uncommitted changes"

    try:
        live_cwds = collect_live_cwds(session)
    except RuntimeError:
        live_cwds = {
            str(Path(str(it["cwd"])).expanduser().resolve())
            for it in items
            if it.get("cwd")
        }

    effective_live = set(live_cwds)
    if is_wt:
        wt_exists = wt_path.exists() and main_path.exists()
        if wt_exists and not _is_worktree_merged(main_path, wt_path, branch):
            # Still allow cleaning other idle merged/clean worktrees if any exist.
            try:
                idle_cleaned = clean_worktrees(main_path, effective_live, dry_run=False)
            except Exception as exc:
                return False, f"Error cleaning worktrees: {exc}"
            if idle_cleaned:
                names = ", ".join(str(c.get("branch") or c.get("path")) for c in idle_cleaned)
                return True, f"Cleaned {len(idle_cleaned)} idle worktree(s): {names}"
            return False, f"Worktree '{branch}' has unmerged commits"

        try:
            wt_resolved = wt_path.resolve()
        except OSError:
            wt_resolved = wt_path
        kept: set[str] = set()
        for raw_cwd in effective_live:
            try:
                p = Path(raw_cwd).expanduser().resolve()
                if p == wt_resolved or p.is_relative_to(wt_resolved):
                    continue
            except OSError:
                pass
            kept.add(raw_cwd)
        effective_live = kept

    try:
        cleaned = clean_worktrees(main_path, effective_live, dry_run=False)
    except Exception as exc:
        return False, f"Error cleaning worktrees: {exc}"

    if not cleaned:
        return False, "No clean merged worktrees to remove"

    names = ", ".join(str(c.get("branch") or c.get("path")) for c in cleaned)
    return True, f"Cleaned {len(cleaned)} worktree(s): {names}"


def _init_curses_colors() -> dict[str, int]:
    """Initialize curses color pairs safely; return style-to-attr mapping."""
    attrs: dict[str, int] = {}
    try:
        if not curses.has_colors():
            return attrs
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK
        curses.init_pair(1, curses.COLOR_GREEN, bg)
        curses.init_pair(2, curses.COLOR_RED, bg)
        curses.init_pair(3, curses.COLOR_CYAN, bg)
        curses.init_pair(4, curses.COLOR_YELLOW, bg)
        attrs["add"] = curses.color_pair(1)
        attrs["del"] = curses.color_pair(2)
        attrs["hunk"] = curses.color_pair(3)
        attrs["cyan"] = curses.color_pair(3)
        attrs["warn"] = curses.color_pair(4)
    except curses.error:
        return {}
    return attrs


def _render_curses_rows(
    stdscr: Any,
    display: list[tuple[str, int]],
    max_y: int,
) -> None:
    """Write pre-attributed rows to ``stdscr`` safely and refresh."""
    for y, (line_plain, attr) in enumerate(display[:max_y]):
        try:
            if attr != curses.A_NORMAL:
                stdscr.addstr(y, 0, line_plain, attr)
            else:
                stdscr.addstr(y, 0, line_plain)
        except curses.error:
            pass
    stdscr.refresh()


def _draw_list_frame(
    stdscr: Any,
    session: str,
    items: list[dict[str, Any]],
    *,
    selected: int,
    scroll_top: int,
    dirty_only: bool,
    status_msg: str,
    color_attrs: dict[str, int],
    redacted: bool = False,
) -> int:
    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()
    if max_y <= 0:
        stdscr.refresh()
        return 0

    draw_width = max(1, max_x - 1)
    header_lines, body_lines, card_spans, card_header_indices, footer_lines = (
        _build_diff_list_layout(
            session,
            items,
            selected=selected,
            width=draw_width,
            use_ansi=False,
            dirty_only=dirty_only,
            status_msg=status_msg,
            redacted=redacted,
        )
    )

    avail_body = max(0, max_y - len(header_lines) - len(footer_lines))
    next_scroll = max(0, scroll_top)
    if items and card_spans and avail_body > 0:
        sel_idx = max(0, min(selected, len(card_spans) - 1))
        sel_start, sel_end = card_spans[sel_idx]
        if sel_end > next_scroll + avail_body:
            next_scroll = sel_end - avail_body
        if sel_start < next_scroll:
            next_scroll = sel_start
        max_scroll = max(0, len(body_lines) - avail_body)
        next_scroll = max(0, min(next_scroll, max_scroll))
    else:
        next_scroll = 0

    selected_header_idx = (
        card_spans[max(0, min(selected, len(card_spans) - 1))][0]
        if items and card_spans
        else -1
    )

    display: list[tuple[str, int]] = []
    for line_plain, _ in header_lines[:max_y]:
        display.append((line_plain, curses.A_BOLD))

    visible_body = body_lines[next_scroll : next_scroll + avail_body]
    for offset, (line_plain, _, role) in enumerate(visible_body):
        abs_idx = next_scroll + offset
        if abs_idx == selected_header_idx:
            attr = curses.A_REVERSE | curses.A_BOLD
        elif abs_idx in card_header_indices:
            attr = curses.A_BOLD
        elif role == "dim":
            attr = curses.A_DIM
        elif role in color_attrs:
            attr = color_attrs[role]
        else:
            attr = curses.A_NORMAL
        display.append((line_plain, attr))

    for idx, (line_plain, _) in enumerate(footer_lines):
        is_hint = idx == len(footer_lines) - 1
        attr = curses.A_DIM if is_hint else (color_attrs.get("warn", 0) | curses.A_BOLD)
        display.append((line_plain, attr))

    _render_curses_rows(stdscr, display, max_y)
    return next_scroll


def _draw_patch_frame(
    stdscr: Any,
    item: dict[str, Any],
    *,
    scroll: int,
    status_msg: str,
    color_attrs: dict[str, int],
    redacted: bool = False,
) -> tuple[int, int, int]:
    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()
    if max_y <= 0:
        stdscr.refresh()
        return 0, 0, 1

    draw_width = max(1, max_x - 1)
    header_lines, visible_body, footer_lines, clamped_scroll, max_scroll = (
        _build_patch_layout(
            item,
            scroll=scroll,
            height=max_y,
            width=draw_width,
            use_ansi=False,
            status_msg=status_msg,
            redacted=redacted,
        )
    )

    display: list[tuple[str, int]] = []
    for line_plain, _ in header_lines[:max_y]:
        display.append((line_plain, curses.A_BOLD))

    for line_plain, _, role in visible_body:
        if role == "meta":
            attr = curses.A_BOLD
        elif role in ("dim", "info"):
            attr = curses.A_DIM
        elif role in color_attrs:
            attr = color_attrs[role]
        else:
            attr = curses.A_NORMAL
        display.append((line_plain, attr))

    for idx, (line_plain, _) in enumerate(footer_lines):
        is_hint = idx == len(footer_lines) - 1
        attr = curses.A_DIM if is_hint else (color_attrs.get("warn", 0) | curses.A_BOLD)
        display.append((line_plain, attr))

    _render_curses_rows(stdscr, display, max_y)
    avail_body = max(1, max_y - len(header_lines) - len(footer_lines))
    return clamped_scroll, max_scroll, avail_body


def _handle_patch_key(
    ch: int,
    *,
    patch_scroll: int,
    max_patch_scroll: int,
    page_lines: int,
) -> tuple[str, int, str, bool]:
    """Handle navigation keys while inside the patch viewer."""
    if ch in (27, ord("q"), ord("Q"), ord("h"), curses.KEY_LEFT, curses.KEY_BACKSPACE, 127, 8):
        return "list", patch_scroll, "", True
    if ch in (ord("j"), curses.KEY_DOWN):
        return "patch", min(max_patch_scroll, patch_scroll + 1), "", True
    if ch in (ord("k"), curses.KEY_UP):
        return "patch", max(0, patch_scroll - 1), "", True
    if ch in (ord(" "), curses.KEY_NPAGE, 4):
        return "patch", min(max_patch_scroll, patch_scroll + max(1, page_lines // 2)), "", True
    if ch in (ord("b"), ord("B"), curses.KEY_PPAGE, 21):
        return "patch", max(0, patch_scroll - max(1, page_lines // 2)), "", True
    if ch in (ord("g"), curses.KEY_HOME):
        return "patch", 0, "", True
    if ch in (ord("G"), curses.KEY_END):
        return "patch", max_patch_scroll, "", True
    return "patch", patch_scroll, "", False


def _handle_list_key(
    ch: int,
    items: list[dict[str, Any]],
    *,
    selected: int,
    dirty_only_state: bool,
) -> tuple[bool, str, int, int, bool, bool, str, bool]:
    """Handle navigation/filter keys while in the diff list view."""
    if ch in (ord("q"), ord("Q"), 27):
        return True, "list", selected, 0, dirty_only_state, False, "", True
    if ch in (ord("j"), curses.KEY_DOWN):
        next_sel = min(len(items) - 1, selected + 1) if items else 0
        return False, "list", next_sel, 0, dirty_only_state, False, "", True
    if ch in (ord("k"), curses.KEY_UP):
        next_sel = max(0, selected - 1) if items else 0
        return False, "list", next_sel, 0, dirty_only_state, False, "", True
    if ord("1") <= ch <= ord("9"):
        idx = ch - ord("1")
        if 0 <= idx < len(items):
            return False, "list", idx, 0, dirty_only_state, False, "", True
        return False, "list", selected, 0, dirty_only_state, False, f"No pane #{idx + 1}", True
    if ch in (ord("d"), ord("D"), 10, 13, curses.KEY_ENTER):
        if items and 0 <= selected < len(items):
            return False, "patch", selected, 0, dirty_only_state, False, "", True
        return False, "list", selected, 0, dirty_only_state, False, "No pane selected", True
    if ch in (ord("a"), ord("A")):
        next_dirty = not dirty_only_state
        msg = "Showing dirty panes only" if next_dirty else "Showing all git panes"
        return False, "list", selected, 0, next_dirty, True, msg, True
    return False, "list", selected, 0, dirty_only_state, False, "", False


def _sync_selection(
    items: list[dict[str, Any]],
    prev_pane_id: Any,
    selected: int,
) -> int:
    if prev_pane_id is not None:
        for idx, it in enumerate(items):
            if it.get("pane_id") == prev_pane_id:
                return idx
    return max(0, min(selected, len(items) - 1)) if items else 0


def _curses_loop(
    stdscr: Any,
    session: str,
    cfg: dict[str, Any],
    *,
    dirty_only: bool = False,
    pane_filter: str | None = None,
    interval: float = 2.0,
) -> int:
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    color_attrs = _init_curses_colors()
    stdscr.keypad(True)
    if hasattr(stdscr, "timeout"):
        stdscr.timeout(max(50, int(interval * 1000)))

    selected = 0
    list_scroll = 0
    patch_scroll = 0
    view_mode = "list"
    dirty_only_state = bool(dirty_only)
    status_msg = ""
    items: list[dict[str, Any]] = []
    need_refresh = True

    while True:
        if need_refresh:
            prev_id = items[selected].get("pane_id") if items and 0 <= selected < len(items) else None
            items = collect_pane_diffs(
                session,
                cfg,
                dirty_only=dirty_only_state,
                pane_filter=pane_filter,
            )
            selected = _sync_selection(items, prev_id, selected)
            need_refresh = False

        selected = max(0, min(selected, len(items) - 1)) if items else 0
        if not items and view_mode == "patch":
            view_mode = "list"
        # Re-read stream privacy every frame; keys below act on the real `items`.
        redacted = stream_redacted(session)
        shown = stream_diff_items(session, cfg, items, redacted)

        if view_mode == "patch" and items:
            patch_scroll, max_patch_scroll, page_lines = _draw_patch_frame(
                stdscr,
                shown[selected],
                scroll=patch_scroll,
                status_msg=status_msg,
                color_attrs=color_attrs,
                redacted=redacted,
            )
        else:
            max_patch_scroll, page_lines = 0, 10
            list_scroll = _draw_list_frame(
                stdscr,
                session,
                shown,
                selected=selected,
                scroll_top=list_scroll,
                dirty_only=dirty_only_state,
                status_msg=status_msg,
                color_attrs=color_attrs,
                redacted=redacted,
            )

        ch = stdscr.getch()
        if ch == -1:
            need_refresh = True
            continue
        if ch == curses.KEY_RESIZE:
            continue

        if view_mode == "patch":
            view_mode, patch_scroll, status_msg, handled = _handle_patch_key(
                ch,
                patch_scroll=patch_scroll,
                max_patch_scroll=max_patch_scroll,
                page_lines=page_lines,
            )
            if handled:
                continue
        else:
            should_quit, view_mode, selected, patch_scroll, dirty_only_state, need_refresh, status_msg, handled = _handle_list_key(
                ch,
                items,
                selected=selected,
                dirty_only_state=dirty_only_state,
            )
            if should_quit:
                return 0
            if handled:
                continue

        if ch in (ord("c"), ord("C")):
            if items and 0 <= selected < len(items):
                _, status_msg = _send_ship_prompt(
                    session, items[selected], label=_item_label(shown[selected])
                )
            else:
                status_msg = "No pane selected"
        elif ch in (ord("f"), ord("F")):
            if items and 0 <= selected < len(items):
                ok, status_msg = _focus_selected_pane(
                    session, items[selected], label=_item_label(shown[selected])
                )
                if ok:
                    return 0
            else:
                status_msg = "No pane selected"
        elif ch in (ord("w"), ord("W")):
            if items and 0 <= selected < len(items):
                cleaned_ok, status_msg = _clean_merged_worktree(
                    session, items[selected], items
                )
                if stream_redacted(session):
                    # The real message names branches and paths.
                    status_msg = (
                        "Cleaned merged worktree(s)" if cleaned_ok else "Worktree not cleaned"
                    )
                if cleaned_ok:
                    need_refresh = True
            else:
                status_msg = "No pane selected"
        elif ch in (ord("r"), ord("R")):
            status_msg = "Refreshed diffs"
            need_refresh = True


def run_diff(
    session: str,
    cfg: dict[str, Any] | None = None,
    *,
    dirty_only: bool = False,
    plain: bool = False,
    once: bool = False,
    pane_filter: str | None = None,
    interval: float = 2.0,
) -> int:
    """Run the interactive diff overlay, or print a snapshot when ``plain``/``once``/non-TTY."""
    effective_cfg = cfg if cfg is not None else DEFAULT_CONFIG
    is_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if plain or once or not is_tty:
        items = collect_pane_diffs(
            session,
            effective_cfg,
            dirty_only=dirty_only,
            pane_filter=pane_filter,
        )
        redacted = stream_redacted(session)
        items = stream_diff_items(session, effective_cfg, items, redacted)
        cols = shutil.get_terminal_size(fallback=(100, 24)).columns
        width = max(40, cols)
        use_plain = bool(plain or not sys.stdout.isatty())
        lines = render_diff_list_lines(
            session,
            items,
            selected=0,
            width=width,
            plain=use_plain,
            dirty_only=dirty_only,
            redacted=redacted,
        )
        if pane_filter and len(items) == 1:
            patch_lines = render_patch_lines(
                items[0],
                width=width,
                plain=use_plain,
                redacted=redacted,
            )
            lines = lines + [""] + patch_lines
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        return 0

    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    try:
        from panemog.atari_sfx import play_cue

        play_cue("popup_open", effective_cfg)
    except Exception:
        pass

    try:
        return int(
            curses.wrapper(
                lambda stdscr: _curses_loop(
                    stdscr,
                    session,
                    effective_cfg,
                    dirty_only=dirty_only,
                    pane_filter=pane_filter,
                    interval=interval,
                )
            )
        )
    finally:
        try:
            from panemog.atari_sfx import play_cue

            play_cue("popup_close", effective_cfg)
        except Exception:
            pass


def build_diff_parser() -> argparse.ArgumentParser:
    """Build standalone ArgumentParser for ``mog diff``."""
    parser = argparse.ArgumentParser(
        prog="mog diff",
        description="Floating worktree diff & ship overlay",
    )
    parser.add_argument(
        "--dirty-only",
        action="store_true",
        help="Show only panes with uncommitted changes",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Print plain text snapshot without ANSI escapes or TUI",
    )
    parser.add_argument("--json", action="store_true", help="Output diff summary as JSON")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Print one snapshot and exit",
    )
    parser.add_argument("-s", "--session", help="Zellij session name")
    parser.add_argument("-p", "--pane", help="Filter by pane ID, title, or branch")
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Refresh interval in seconds (default: 2.0)",
    )
    parser.add_argument("--config", help="Path to config.toml")
    return parser


def cmd_diff(args: argparse.Namespace) -> int:
    """CLI handler for ``mog diff``."""
    config_override = getattr(args, "config", None)
    cfg = load_config(config_override)
    session = (
        str(getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(cfg.get("grid", {}).get("session") or "panemog")
    )
    dirty_only = bool(getattr(args, "dirty_only", False))
    plain = bool(getattr(args, "plain", False))
    as_json = bool(getattr(args, "json", False))
    once = bool(getattr(args, "once", False))
    raw_pane = getattr(args, "pane", None)
    pane_filter = str(raw_pane).strip() or None if raw_pane is not None else None
    interval = float(getattr(args, "interval", 2.0))

    try:
        if as_json:
            items = collect_pane_diffs(
                session,
                cfg,
                dirty_only=dirty_only,
                pane_filter=pane_filter,
            )
            redacted = stream_redacted(session)
            items = stream_diff_items(session, cfg, items, redacted)
            payload: dict[str, Any] = {
                "session": session,
                "dirty_only": dirty_only,
                "pane": stream_query(pane_filter) if redacted and pane_filter else pane_filter,
                "counts": {
                    "panes": len(items),
                    "dirty": sum(1 for i in items if int(i.get("dirty_files") or 0) > 0),
                    "worktrees": sum(1 for i in items if i.get("is_worktree")),
                    "files": sum(int(i.get("dirty_files") or 0) for i in items),
                    "insertions": sum(int(i.get("insertions") or 0) for i in items),
                    "deletions": sum(int(i.get("deletions") or 0) for i in items),
                },
                "panes": items,
            }
            if redacted:
                payload["redacted"] = True
            print(json.dumps(payload, indent=2))
            return 0

        return run_diff(
            session,
            cfg,
            dirty_only=dirty_only,
            plain=plain,
            once=once,
            pane_filter=pane_filter,
            interval=interval,
        )
    except RuntimeError as exc:
        log(f"diff error: {exc!r}")
        print(f"Error: {exc}", file=sys.stderr)
        return 1
