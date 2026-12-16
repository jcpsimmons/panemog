"""Build an anonymous simulator link locally from the launch grid."""

from __future__ import annotations

import argparse
from itertools import groupby
import os
import re
import subprocess
import sys

from panemog.config import grid_rows_explicit, load_config, parse_agents_spec

_AGENTS = ("claude", "codex", "agy", "grok", "cursor", "opencode")


def share_url(rows: list[list[str]], cols: int | None = None) -> str:
    if not isinstance(rows, list) or not rows or any(
        not isinstance(row, list) or not row for row in rows
    ):
        raise ValueError("Expected nonempty grid rows.")
    if cols is None:
        cols = max(map(len, rows))
        if any(len(row) != cols for row in rows[:-1]):
            print(f"mog share: Reflowing uneven rows into {cols} columns.", file=sys.stderr)
    if not 1 <= cols <= 6:
        raise ValueError("Choose 1-6 columns.")
    flat = [
        "cursor" if agent in ("agent", "cursor-agent") else agent
        for row in rows for agent in row
    ]
    if len(flat) > 12:
        raise ValueError("Share at most 12 panes.")
    if any(name not in _AGENTS for name in flat):
        raise ValueError("Only built-in agents can be shared. Try --agents claude:2,codex:2.")
    groups = ",".join(f"{name}:{len(list(group))}" for name, group in groupby(flat))
    return f"https://panemog.pdl.wtf/play#agents={groups}&cols={min(cols, len(flat))}"


def _active_rows(cfg: dict) -> list[list[str]]:
    session = os.environ.get("ZELLIJ_SESSION_NAME")
    if not session:
        return []
    from panemog.presets import snapshot_active_tab

    try:
        return snapshot_active_tab(session, cfg, agents_only=True)["rows"]
    except (OSError, RuntimeError, subprocess.SubprocessError):
        print("mog share: Cannot read active tab. Using launch settings.", file=sys.stderr)
        return []


def cmd_share(args: argparse.Namespace) -> int:
    try:
        if args.agents is not None:
            # Bound counts before parse_agents_spec expands them into individual slots.
            parts = args.agents.split(",")
            if len(parts) > 12 or any(
                not re.fullmatch(r"[a-z-]+(?:\s*:\s*[1-9][0-9]?)?", part.strip())
                for part in parts
            ):
                raise ValueError("Use --agents claude:4,codex:2 or a similar grid of up to 12 panes.")
            rows = parse_agents_spec(args.agents)
        else:
            cfg = load_config(args.config)
            rows = _active_rows(cfg)
            if not rows and grid_rows_explicit(args.config):
                rows = cfg["grid"]["rows"]
            elif not rows:
                from panemog.onboard import recommended_rows_for_config

                rows, _ = recommended_rows_for_config(cfg)
        url = share_url(rows, args.cols)
    except (ValueError, OSError) as exc:
        print(f"mog share: {exc}", file=sys.stderr)
        return 2
    print(url)
    return 0
