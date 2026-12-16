"""Detect agent panes sharing one Git working directory."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path


def _checkout_root(cwd: str) -> Path | None:
    """Find the closest checkout without spawning git on every dashboard tick."""
    if not cwd:
        return None
    try:
        path = Path(cwd).expanduser().resolve(strict=True)
        if not path.is_dir():
            return None
        for directory in (path, *path.parents):
            marker = directory / ".git"
            if marker.is_file():
                # Linked worktrees and submodules use a gitfile. Its parent
                # identifies this checkout, even when Git objects are shared.
                with marker.open("rb") as f:
                    return directory if f.read(8) == b"gitdir: " else None
            if marker.is_dir():
                return directory if (marker / "HEAD").is_file() else None
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def shared_checkouts(
    pane_cwds: Mapping[str, str], *, resolved_roots: bool = False
) -> dict[str, list[str]]:
    """Map each sharing pane to its peers, preserving pane order.

    The diff collector already has canonical checkout roots from Git.
    """
    groups: dict[Path, list[str]] = defaultdict(list)
    roots: dict[str, Path | None] = {}
    for pid, cwd in pane_cwds.items():
        if not cwd:
            continue
        if cwd not in roots:
            roots[cwd] = Path(cwd) if resolved_roots else _checkout_root(cwd)
        root = roots[cwd]
        if root is not None:
            groups[root].append(pid)
    return {
        pid: [other for other in group if other != pid]
        for group in groups.values()
        if len(group) > 1
        for pid in group
    }
