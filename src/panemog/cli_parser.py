"""Argument parser for the `mog` CLI.

Kept separate from `panemog.cli` so hot paths (agent hooks, background workers)
can dispatch without building this parser or importing every command module.
"""

from __future__ import annotations

import argparse

from panemog import __version__

FUN_COMMANDS: dict[str, str] = {
    "pet": "Aura-farming pixel mascot dashing to cooked panes",
    "vibe": "Ambient Synthworld synth loop daemon (swells when 4+ panes are locked in)",
    "scores": "Arcade high-score cabinet and terminal SMV leaderboard",
    "konami": "Neon wireframe tunnel Easter egg for maximum terminal aura",
    "cart": "Export a shareable Atari cartridge PNG / ANSI flex card for your terminal SMV",
}


def build_parser() -> argparse.ArgumentParser:
    """Build the full `mog` argument parser (imports per-command configure hooks lazily)."""
    from panemog.cartridge import configure_cart_parser
    from panemog.divergence import configure_diverge_parser
    from panemog.navigator import VALID_STATUSES
    from panemog.onboard import configure_onboard_parser
    from panemog.eye import configure_eye_parser, configure_hidden_eye_parser
    from panemog.pet import configure_hidden_pet_parser, configure_pet_parser
    from panemog.race import configure_race_parser
    from panemog.relay import configure_relay_parser
    from panemog.scores import configure_scores_parser
    from panemog.vibe import configure_hidden_vibe_parser, configure_vibe_parser
    from panemog.web_cockpit import configure_serve_parser

    parser = argparse.ArgumentParser(
        prog="mog",
        description="Gigachad 6-up Zellij grid for AI coding agents. Live task titles, flashing attention cues, zero glowie bloat.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"panemog {__version__}")

    # Top-level launch flags so bare `mog` and `mog --agents ...` work directly.
    parser.add_argument("-s", "--session", help="Zellij session name (default from config)")
    parser.add_argument("--agents", help="Agent grid spec, e.g. agy:3,claude:3")
    parser.add_argument("--cols", type=int, help="Number of columns per row")
    parser.add_argument("-C", "--cwd", help="Working directory for all panes")
    parser.add_argument(
        "--slot-cwd",
        action="append",
        help="Per-slot working directory (repeatable, in slot order)",
    )
    parser.add_argument("-N", "--new", action="store_true", help="Launch a new independent session (e.g. panemog-2) instead of attaching")
    parser.add_argument("--fresh", action="store_true", help="Replace any existing session")
    parser.add_argument("--dry-run", action="store_true", help="Print generated KDL layout and exit")
    parser.add_argument("--tint", action="store_true", help="Enable subtle pane background tinting")
    parser.add_argument("--no-tint", action="store_true", help="Keep native terminal color scheme (default)")
    parser.add_argument("--config", help="Path to config.toml")
    parser.add_argument("--preset", help="Launch a saved workspace preset by name")
    parser.add_argument("--template", help="Launch a saved multi-repo template blueprint")
    parser.add_argument("--no-splash", action="store_true", help="Skip the fullscreen intro splash")
    parser.add_argument(
        "--stream",
        "--redact",
        dest="stream",
        action="store_true",
        help="Launch in livestream privacy mode (redacts pane titles, live terminal PII/secrets, and disables --remote-control)",
    )
    parser.add_argument(
        "--no-agent-context",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable automatic panemog context pointer for launched agents",
    )

    sub = parser.add_subparsers(dest="subcommand", metavar="<command>")

    p_launch = sub.add_parser("launch", help="Launch or attach to the Zellij grid")
    # Every launch flag defaults to SUPPRESS so `mog --agents X launch` keeps the
    # top-level values instead of the subparser resetting them to None/False.
    S = argparse.SUPPRESS
    p_launch.add_argument("-s", "--session", default=S, help="Zellij session name (default from config)")
    p_launch.add_argument("--agents", default=S, help="Agent grid spec, e.g. agy:3,claude:3")
    p_launch.add_argument("--cols", type=int, default=S, help="Number of columns per row")
    p_launch.add_argument("-C", "--cwd", default=S, help="Working directory for all panes")
    p_launch.add_argument("--slot-cwd", action="append", default=S, help="Per-slot working directory (repeatable, in slot order)")
    p_launch.add_argument("-N", "--new", action="store_true", default=argparse.SUPPRESS, help="Launch a new independent session (e.g. panemog-2) instead of attaching")
    p_launch.add_argument("--fresh", action="store_true", default=S, help="Replace any existing session")
    p_launch.add_argument("--dry-run", action="store_true", default=S, help="Print generated KDL layout and exit")
    p_launch.add_argument("--tint", action="store_true", default=S, help="Enable subtle pane background tinting")
    p_launch.add_argument("--no-tint", action="store_true", default=S, help="Keep native terminal color scheme (default)")
    p_launch.add_argument("--config", default=S, help="Path to config.toml")
    p_launch.add_argument("--preset", default=argparse.SUPPRESS, help="Launch a saved workspace preset by name")
    p_launch.add_argument("--template", default=argparse.SUPPRESS, help="Launch a saved multi-repo template blueprint")
    p_launch.add_argument("--no-splash", action="store_true", default=argparse.SUPPRESS, help="Skip the fullscreen intro splash")
    p_launch.add_argument(
        "--stream",
        "--redact",
        dest="stream",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Launch in livestream privacy mode (redacts pane titles, live terminal PII/secrets, and disables --remote-control)",
    )
    p_launch.add_argument("--no-agent-context", action="store_true", default=argparse.SUPPRESS, help="Disable automatic panemog context pointer")

    setup = sub.add_parser("setup", help="Detect agents, set up hooks and launch the grid")
    setup.add_argument("--agents", default=S, help="Choose a grid, e.g. claude:4,codex:2")
    setup.add_argument("--cols", type=int, default=S, help="Columns for --agents")
    setup.add_argument("--config", default=S, help="Path to config.toml")
    setup.add_argument("--dry-run", action="store_true", default=S, help="Preview setup without writing or launching")

    p_init = sub.add_parser("init", help="Write default ~/.config/panemog/config.toml")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.toml")
    p_init.add_argument("--config", help="Target config path")

    p_install = sub.add_parser("install", help="Install agent hooks for agy, claude, and codex")
    p_install.add_argument("--only", choices=["agy", "claude", "codex"])

    p_uninstall = sub.add_parser("uninstall", help="Remove panemog hooks")
    p_uninstall.add_argument("--only", choices=["agy", "claude", "codex"])

    p_status = sub.add_parser("status", help="Show active grid panes and task titles")
    p_status.add_argument("-s", "--session", default=argparse.SUPPRESS)
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument(
        "-w", "--watch", action="store_true", help="Watch panes in a live TUI dashboard"
    )
    p_status.add_argument(
        "--interval", type=float, default=1.0, help="Watch refresh interval in seconds"
    )
    p_status.add_argument(
        "--once", action="store_true", help="Render one dashboard snapshot and exit"
    )
    p_status.add_argument(
        "--keep-open", action="store_true", help="Stay open after focusing a pane"
    )
    p_status.add_argument("--config", default=argparse.SUPPRESS)

    p_top = sub.add_parser(
        "top",
        help="Live interactive TUI command deck so you keep frame across all panes",
    )
    p_top.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_top.add_argument(
        "--interval", type=float, default=1.0, help="Refresh interval in seconds (default: 1.0)"
    )
    p_top.add_argument(
        "--once", action="store_true", help="Render one snapshot and exit"
    )
    p_top.add_argument(
        "--keep-open", action="store_true", help="Stay open after focusing a pane"
    )
    p_top.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_inbox = sub.add_parser(
        "inbox",
        help="Floating triage inbox for cooked, waiting, and ready panes",
    )
    p_inbox.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_inbox.add_argument(
        "--waiting-only",
        action="store_true",
        help="Include only waiting and flashing-ready panes (exclude plain idle panes)",
    )
    p_inbox.add_argument(
        "--once",
        action="store_true",
        help="Print one inbox snapshot and exit",
    )
    p_inbox.add_argument(
        "--json",
        action="store_true",
        help="Output inbox items as JSON",
    )
    p_inbox.add_argument(
        "--interval",
        type=float,
        default=1.5,
        help="Refresh interval in seconds (default: 1.5)",
    )
    p_inbox.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_share = sub.add_parser(
        "share",
        help="Print a simulator link for your active or configured grid with zero session data",
    )
    p_share.add_argument("--agents", default=S, help="Override grid, e.g. claude:4,codex:2")
    p_share.add_argument("--cols", type=int, default=S, help="Reflow the preview into 1-6 columns")
    p_share.add_argument("--config", default=S, help="Path to config.toml")

    p_balance = sub.add_parser(
        "balance",
        help="Fix chopped pane geometry and snap open panes into clean rows",
    )
    p_balance.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_balance.add_argument("--rows", type=int, help="Force number of balanced rows")
    p_balance.add_argument("--cols", type=int, default=argparse.SUPPRESS, help="Max columns per row")
    p_balance.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print generated KDL layout without applying",
    )
    p_balance.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_add = sub.add_parser(
        "add",
        help="Spawn a new agent pane in the active tab and auto-balance the grid",
    )
    p_add.add_argument(
        "agent",
        nargs="?",
        help="Agent to launch, or agent@machine (default: first agent in config grid.rows)",
    )
    p_add.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_add.add_argument("-C", "--cwd", default=argparse.SUPPRESS, help="Working directory for the new pane")
    p_add.add_argument(
        "-d",
        "--direction",
        choices=["right", "down"],
        help="Split direction for the new pane",
    )
    p_add.add_argument(
        "-f",
        "--floating",
        action="store_true",
        help="Open as a floating pane (skips grid balance)",
    )
    p_add.add_argument(
        "--no-balance",
        action="store_true",
        help="Do not auto-balance the grid after spawning",
    )
    p_add.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the zellij action new-pane command without running",
    )
    p_add.add_argument(
        "-w",
        "--worktree",
        metavar="BRANCH",
        help="Create or reuse a Git worktree for BRANCH and launch the pane there",
    )
    p_add.add_argument(
        "--base",
        dest="base_ref",
        help="Base Git ref when creating a new branch with --worktree",
    )
    p_add.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_find = sub.add_parser(
        "find",
        help="Search every agent chat on every machine and resume one",
    )
    p_find.add_argument("words", nargs="*", help="Words from the chat, its folder, agent or machine (default: most recent)")
    p_find.add_argument("-o", "--open", type=int, metavar="N", help="Resume result N without asking")
    p_find.add_argument("-n", "--limit", type=int, default=8, help="How many results to show (default: 8)")
    p_find.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Resume in a pane of this Zellij session")
    p_find.add_argument("--refresh", action="store_true", help="Rescan every machine before searching")
    p_find.add_argument("--stop", action="store_true", help="Stop the background index")
    p_find.add_argument("--json", action="store_true", help="Print results as JSON")
    p_find.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_yoink = sub.add_parser(
        "yoink",
        help="Move agent chats from loose terminal tabs into the grid",
    )
    p_yoink.add_argument(
        "match",
        nargs="*",
        help="Only chats whose agent, title, tty or folder contains one of these words",
    )
    p_yoink.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session to move them into (created if missing)")
    p_yoink.add_argument("-N", "--new", action="store_true", default=argparse.SUPPRESS, help="Start a new session holding only these chats")
    p_yoink.add_argument("--now", action="store_true", help="Interrupt chats that are mid-turn instead of waiting for them")
    p_yoink.add_argument("--min-panes", type=int, metavar="N", help="Fill the grid with fresh agents up to N panes (default 6, 0 for none)")
    p_yoink.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="List the chats and what would happen, then exit")
    p_yoink.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_wt = sub.add_parser(
        "wt",
        aliases=["worktree"],
        help="Spawn an agent pane in a Git worktree, list worktrees, or clean idle ones",
    )
    p_wt.add_argument(
        "action_or_branch",
        nargs="?",
        metavar="BRANCH|list|clean|new",
        help="Action ('list', 'clean', 'new') or branch name to spawn",
    )
    p_wt.add_argument(
        "extra",
        nargs="*",
        metavar="ARG",
        help="Agent name (shorthand) or branch and agent (for 'new')",
    )
    p_wt.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_wt.add_argument("-C", "--cwd", default=argparse.SUPPRESS, help="Repository path / working directory")
    p_wt.add_argument("--base", dest="base_ref", help="Base Git ref for creating a new branch")
    p_wt.add_argument(
        "-f",
        "--floating",
        action="store_true",
        help="Open as a floating pane (skips grid balance)",
    )
    p_wt.add_argument(
        "--no-balance",
        action="store_true",
        help="Do not auto-balance the grid after spawning",
    )
    p_wt.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview planned command or clean targets without applying",
    )
    p_wt.add_argument("--json", action="store_true", help="Output JSON (for list/clean)")
    p_wt.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Confirm removing clean idle worktrees without prompting",
    )
    p_wt.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_clone = sub.add_parser(
        "clone",
        help="Clone a pane's working directory into a new agent pane",
    )
    p_clone.add_argument(
        "agent",
        nargs="?",
        help="Agent name to launch (default: same agent as source pane)",
    )
    p_clone.add_argument(
        "-p",
        "--pane",
        help="Source Zellij pane ID (e.g. 3 or terminal_3; default: focused pane)",
    )
    p_clone.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_clone.add_argument(
        "-f",
        "--floating",
        action="store_true",
        help="Open as a floating pane (skips grid balance)",
    )
    p_clone.add_argument(
        "--no-balance",
        action="store_true",
        help="Do not auto-balance the grid after cloning",
    )
    p_clone.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the zellij action new-pane command without running",
    )
    p_clone.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_swap = sub.add_parser(
        "swap",
        help="Hot-swap a mid agent in place while keeping its cwd",
    )
    p_swap.add_argument(
        "agent",
        nargs="?",
        help="Replacement agent name (prompts interactively if omitted in a TTY)",
    )
    p_swap.add_argument(
        "-p",
        "--pane",
        help="Target Zellij pane ID (e.g. 3 or terminal_3; default: focused pane)",
    )
    p_swap.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_swap.add_argument(
        "--force",
        action="store_true",
        help="Swap even if the target pane is currently working or waiting",
    )
    p_swap.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the zellij action new-pane command without running",
    )
    p_swap.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_close = sub.add_parser(
        "close",
        help="Close fresh or targeted panes cleanly and rebalance the grid",
    )
    p_close.add_argument(
        "target",
        nargs="?",
        help="Target pane ID (3 or terminal_3) or title substring",
    )
    p_close.add_argument(
        "--fresh",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Sweep all fresh (○ new session) panes",
    )
    p_close.add_argument(
        "--current",
        action="store_true",
        help="Close the currently focused non-plugin pane",
    )
    p_close.add_argument(
        "--force",
        action="store_true",
        help="Allow closing active working or waiting panes",
    )
    p_close.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Confirm closing multiple non-fresh panes",
    )
    p_close.add_argument(
        "--no-balance",
        action="store_true",
        help="Do not auto-balance remaining tiled panes after closing",
    )
    p_close.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview matched panes without closing",
    )
    p_close.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON",
    )
    p_close.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    p_close.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )

    p_refresh = sub.add_parser(
        "refresh",
        help="Re-apply titles and color settings (resets tint when pane_tint is off)",
    )
    p_refresh.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_refresh.add_argument("--tint", action="store_true", default=argparse.SUPPRESS)
    p_refresh.add_argument("--no-tint", action="store_true", default=argparse.SUPPRESS)
    p_refresh.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_next = sub.add_parser(
        "next",
        help="Snap straight to the next pane holding up the show",
    )
    p_next.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_next.add_argument(
        "--status",
        choices=list(VALID_STATUSES),
        help="Cycle only panes with this status",
    )
    p_next.add_argument(
        "--all",
        action="store_true",
        help="Include working and fresh panes when cycling",
    )
    p_next.add_argument(
        "--list",
        action="store_true",
        help="Print ranked candidate panes without focusing",
    )
    p_next.add_argument("--json", action="store_true", help="Output JSON")
    p_next.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_focus = sub.add_parser(
        "focus",
        help="Fuzzy-jump to any pane (interactive popup when no query given)",
    )
    p_focus.add_argument(
        "query",
        nargs="*",
        help="Optional fuzzy query (pane ID, title, agent, or folder)",
    )
    p_focus.add_argument(
        "-z",
        "--zoom",
        action="store_true",
        help="Toggle fullscreen zoom on the focused pane",
    )
    p_focus.add_argument(
        "--list",
        action="store_true",
        help="Print ranked matching panes without focusing",
    )
    p_focus.add_argument("--json", action="store_true", help="Output JSON")
    p_focus.add_argument(
        "-s", "--session", default=argparse.SUPPRESS, help="Zellij session name"
    )
    p_focus.add_argument(
        "--config", default=argparse.SUPPRESS, help="Path to config.toml"
    )

    p_zoom = sub.add_parser(
        "zoom",
        help="Fuzzy-jump to any pane and toggle fullscreen zoom",
    )
    p_zoom.add_argument(
        "query",
        nargs="*",
        help="Optional fuzzy query (pane ID, title, agent, or folder)",
    )
    p_zoom.add_argument(
        "--list",
        action="store_true",
        help="Print ranked matching panes without focusing",
    )
    p_zoom.add_argument("--json", action="store_true", help="Output JSON")
    p_zoom.add_argument(
        "-s", "--session", default=argparse.SUPPRESS, help="Zellij session name"
    )
    p_zoom.add_argument(
        "--config", default=argparse.SUPPRESS, help="Path to config.toml"
    )

    p_rename = sub.add_parser(
        "rename",
        aliases=["pin"],
        help="Lock a manual title on a pane so auto-summarizer won't overwrite it",
    )
    p_rename.add_argument("title", nargs="*", help="Manual pane title")
    p_rename.add_argument(
        "-u",
        "--unlock",
        action="store_true",
        help="Unlock pane title and resume auto-summarizer",
    )
    p_rename.add_argument(
        "-p",
        "--pane",
        help="Target Zellij pane ID (defaults to ZELLIJ_PANE_ID or focused pane)",
    )
    p_rename.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_rename.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_unpin = sub.add_parser(
        "unpin",
        help="Unlock a pane's manual title so auto-summarizer resumes",
    )
    p_unpin.set_defaults(unlock=True, title=[])
    p_unpin.add_argument(
        "-p",
        "--pane",
        help="Target Zellij pane ID (defaults to ZELLIJ_PANE_ID or focused pane)",
    )
    p_unpin.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_unpin.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_doctor = sub.add_parser(
        "doctor",
        help="Check whether Zellij, hooks, watcher, and config are holding frame or cooked",
    )
    p_doctor.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_doctor.add_argument(
        "--fix",
        action="store_true",
        help="Start missing agy watcher and prune orphaned pane states",
    )
    p_doctor.add_argument("--json", action="store_true", help="Output JSON report")
    p_doctor.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_history = sub.add_parser(
        "history",
        help="Show timestamped session activity log and sprint replay summary",
    )
    p_history.add_argument(
        "--today",
        action="store_true",
        help="Show activity since local midnight today with summary",
    )
    p_history.add_argument(
        "--since",
        help="Show activity since time spec (e.g. today, yesterday, 30m, 2h, 1d, 7d)",
    )
    p_history.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Filter by Zellij session name",
    )
    p_history.add_argument(
        "-p",
        "--pane",
        help="Filter by pane ID (e.g. 3 or terminal_3)",
    )
    p_history.add_argument(
        "--agent",
        help="Filter by agent name (e.g. agy, claude, codex)",
    )
    p_history.add_argument(
        "--summary",
        action="store_true",
        help="Include sprint summary footer",
    )
    p_history.add_argument(
        "--limit",
        type=int,
        default=40,
        help="Maximum number of recent events to show (default: 40)",
    )
    p_history.add_argument(
        "--json",
        action="store_true",
        help="Output JSON report",
    )
    p_history.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )

    p_send = sub.add_parser(
        "send",
        help="Send text or a command to targeted or filtered Zellij panes",
    )
    p_send.add_argument(
        "target",
        nargs="?",
        help="Target pane ID (3 or terminal_3), title substring, status, or 'all'",
    )
    p_send.add_argument(
        "text",
        nargs="*",
        help="Text or command to send (alternative to -m/--message)",
    )
    p_send.add_argument(
        "-m",
        "--message",
        "--text",
        dest="message",
        help="Text or command to send",
    )
    p_send.add_argument(
        "--status",
        choices=["working", "idle", "waiting", "fresh"],
        help="Filter target panes by agent status",
    )
    p_send.add_argument(
        "--idle",
        action="store_true",
        help="Target idle panes (shorthand for --status idle)",
    )
    p_send.add_argument(
        "--agent",
        help="Filter target panes by agent name (e.g. agy, claude, codex)",
    )
    p_send.add_argument(
        "--all",
        action="store_true",
        help="Target all panes (requires --yes unless --dry-run)",
    )
    p_send.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Confirm sending when targeting all panes",
    )
    p_send.add_argument(
        "--no-enter",
        action="store_true",
        help="Write text without pressing Enter",
    )
    p_send.add_argument(
        "--exclude-self",
        action="store_true",
        help="Skip the current pane ($ZELLIJ_PANE_ID)",
    )
    p_send.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview matched panes without sending",
    )
    p_send.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON",
    )
    p_send.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    p_send.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )

    p_peek = sub.add_parser(
        "peek",
        help="Peek at the trimmed scrollback tail of a pane without switching focus",
    )
    p_peek.add_argument(
        "target",
        nargs="?",
        help="Target pane ID (3 or terminal_3) or title substring",
    )
    p_peek.add_argument(
        "-n",
        "--lines",
        type=int,
        default=15,
        help="Number of trailing lines to show (default: 15)",
    )
    p_peek.add_argument(
        "--full",
        action="store_true",
        help="Capture full scrollback instead of viewport only",
    )
    p_peek.add_argument(
        "--ansi",
        action="store_true",
        help="Preserve ANSI colors and styling",
    )
    p_peek.add_argument("--json", action="store_true", help="Output JSON")
    p_peek.add_argument(
        "--wait",
        action="store_true",
        help="Wait for q or Enter before closing (for floating popup usage)",
    )
    p_peek.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    p_peek.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )

    p_digest = sub.add_parser(
        "digest",
        help="Show a compact multi-pane tail digest for waiting, ready, and idle panes",
    )
    p_digest.add_argument(
        "--all",
        action="store_true",
        help="Include all non-plugin panes (working, fresh, and untracked)",
    )
    p_digest.add_argument(
        "-n",
        "--lines",
        type=int,
        default=4,
        help="Number of trailing lines per pane (default: 4)",
    )
    p_digest.add_argument(
        "--summarize",
        action="store_true",
        help="Include a concise 1-line summary alongside each pane tail",
    )
    p_digest.add_argument("--json", action="store_true", help="Output JSON")
    p_digest.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    p_digest.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )

    p_completion = sub.add_parser("completion", help="Print shell completion script (zsh)")
    p_completion.add_argument("shell", choices=["zsh"], help="Target shell")

    p_splash = sub.add_parser(
        "splash",
        help="Preview the fullscreen animated ponysay intro splash for max aura",
    )
    p_splash.add_argument("--duration", type=float, help="Animation duration in seconds")
    p_splash.add_argument("--static", action="store_true", help="Print final frame once and exit")
    p_splash.add_argument("--no-color", action="store_true", help="Disable ANSI color escapes")
    p_splash.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_setup_zellij = sub.add_parser(
        "setup-zellij",
        help="Configure ~/.config/zellij/config.kdl with panemog UX defaults and keybinds",
    )
    p_setup_zellij.add_argument(
        "--config-file",
        help="Path to Zellij config.kdl (default: ~/.config/zellij/config.kdl)",
    )
    p_setup_zellij.add_argument(
        "--no-keys",
        action="store_true",
        help="Skip installing Alt+Shift keybindings",
    )
    p_setup_zellij.add_argument(
        "--keep-hover",
        action="store_true",
        help="Keep Zellij default mouse_hover_effects instead of setting false",
    )
    p_setup_zellij.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print planned config block without modifying config.kdl",
    )
    p_setup_zellij.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove the panemog block from Zellij config.kdl",
    )

    def _add_mouse_at_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--col", type=int, help="0-based terminal column")
        sp.add_argument("--row", type=int, help="0-based terminal row")
        sp.add_argument(
            "--from-cursor",
            action="store_true",
            help="Resolve target cell from current macOS mouse cursor and WezTerm window",
        )
        sp.add_argument("--cols", type=int, help="Terminal viewport columns")
        sp.add_argument("--rows", type=int, help="Terminal viewport rows")
        sp.add_argument("--pane-px", help="Pane pixel dimensions WxH")
        sp.add_argument("--win-px", help="Window pixel dimensions WxH")
        sp.add_argument("--dpi", type=float, help="Display DPI (e.g. 144)")
        sp.add_argument("--tab-bar", help="Whether WezTerm tab bar is visible (0|1)")
        sp.add_argument("--tab-bar-bottom", help="Whether WezTerm tab bar is at bottom (0|1)")
        sp.add_argument("--title", help="Pane title string (used to infer session)")
        sp.add_argument("--pid", type=int, help="Optional window/pane process ID")
        sp.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
        sp.add_argument(
            "--dry-run",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Resolve target pane without applying action",
        )
        sp.add_argument("--json", action="store_true", help="Output JSON")
        sp.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_clear_at = sub.add_parser(
        "clear-at",
        help="Send /clear (or custom command) to the agent pane at cell or cursor position",
    )
    _add_mouse_at_args(p_clear_at)
    p_clear_at.add_argument("--command", default="/clear", help="Command to send (default: /clear)")
    p_clear_at.add_argument(
        "--any",
        action="store_true",
        help="Allow targeting non-agent panes (shells, popups)",
    )
    p_clear_at.add_argument(
        "--no-clear-line",
        action="store_true",
        help="Skip sending Ctrl+U before writing the command",
    )

    p_zoom_at = sub.add_parser(
        "zoom-at",
        help="Focus the Zellij pane at a cell or cursor position and toggle fullscreen zoom",
    )
    _add_mouse_at_args(p_zoom_at)

    p_clone_at = sub.add_parser(
        "clone-at",
        help="Clone the agent pane at a cell or cursor position into a new pane",
    )
    _add_mouse_at_args(p_clone_at)
    p_clone_at.add_argument("--agent", help="Override agent to launch in cloned pane")
    p_clone_at.add_argument("-f", "--floating", action="store_true", help="Open cloned pane floating")
    p_clone_at.add_argument("--no-balance", action="store_true", help="Skip auto-balance")

    p_setup_wezterm = sub.add_parser(
        "setup-wezterm",
        help="Install right-click /clear mouse binding into ~/.wezterm.lua",
    )
    p_setup_wezterm.add_argument(
        "--path",
        help="Path to WezTerm config (default: ~/.wezterm.lua)",
    )
    p_setup_wezterm.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview changes without modifying ~/.wezterm.lua",
    )
    p_setup_wezterm.add_argument(
        "--remove",
        action="store_true",
        help="Remove the panemog right-click block from ~/.wezterm.lua",
    )
    p_setup_wezterm.add_argument(
        "--print",
        action="store_true",
        dest="print_block",
        help="Print the WezTerm Lua snippet and exit",
    )
    p_setup_wezterm.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_mouse = sub.add_parser(
        "mouse",
        help="Manage hover-to-focus and Wispr Flow dictation auto-enter daemon",
    )
    p_mouse.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=[
            "status",
            "start",
            "stop",
            "on",
            "off",
            "hover-on",
            "hover-off",
            "wispr-on",
            "wispr-off",
        ],
        help="Daemon action (default: status)",
    )
    p_mouse.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_mouse.add_argument("--json", action="store_true", help="Output JSON")
    p_mouse.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_preset = sub.add_parser("preset", help="Save, inspect, delete, or run workspace presets")
    p_preset.set_defaults(_preset_parser=p_preset)
    preset_sub = p_preset.add_subparsers(dest="preset_action")

    p_preset_save = preset_sub.add_parser("save", help="Save active tab layout as a preset")
    p_preset_save.add_argument("name", help="Preset name ([A-Za-z0-9_-]+)")
    p_preset_save.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_preset_save.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")
    p_preset_save.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print preset TOML without writing config.toml",
    )

    p_preset_list = preset_sub.add_parser("list", help="List saved workspace presets")
    p_preset_list.add_argument("--json", action="store_true", help="Output JSON")
    p_preset_list.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_preset_show = preset_sub.add_parser("show", help="Show a saved workspace preset")
    p_preset_show.add_argument("name", help="Preset name")
    p_preset_show.add_argument("--json", action="store_true", help="Output JSON")
    p_preset_show.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_preset_delete = preset_sub.add_parser("delete", help="Delete a saved workspace preset")
    p_preset_delete.add_argument("name", help="Preset name")
    p_preset_delete.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_preset_run = preset_sub.add_parser("run", help="Launch a saved workspace preset")
    p_preset_run.add_argument("name", help="Preset name")
    p_preset_run.add_argument(
        "--fresh", action="store_true", default=argparse.SUPPRESS, help="Replace any existing session"
    )
    p_preset_run.add_argument(
        "--dry-run", action="store_true", default=argparse.SUPPRESS, help="Print generated KDL layout and exit"
    )
    p_preset_run.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_preset_run.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_alert = sub.add_parser(
        "alert",
        help="Inspect or test focus-aware sound and spoken alerts",
    )
    p_alert.set_defaults(_alert_parser=p_alert)
    alert_sub = p_alert.add_subparsers(dest="alert_action")

    p_alert_status = alert_sub.add_parser(
        "status",
        help="Show [alerts] configuration, DND state, and resolved sound paths",
    )
    p_alert_status.add_argument("--json", action="store_true", help="Output JSON")
    p_alert_status.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_alert_test = alert_sub.add_parser(
        "test",
        help="Test sound and/or spoken alerts immediately",
    )
    p_alert_test.add_argument(
        "--mode",
        choices=["waiting", "done"],
        default="waiting",
        help="Alert mode to test (default: waiting)",
    )
    p_alert_test.add_argument("--sound", action="store_true", help="Test sound alert")
    p_alert_test.add_argument("--speak", action="store_true", help="Test spoken alert")
    p_alert_test.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_sound = sub.add_parser(
        "sound",
        help="Toggle or test maximalist Atari 2600 SFX mode (on/off)",
    )
    p_sound.set_defaults(_sound_parser=p_sound)
    p_sound.add_argument(
        "sound_action",
        nargs="?",
        choices=["on", "off", "toggle", "status", "test"],
        help="Sound action: on, off, toggle, status, or test",
    )
    p_sound.add_argument("cue", nargs="?", help="Cue name for 'mog sound test [cue]'")
    p_sound.add_argument("--slot", type=int, help="Slot 1-6 for hover cue test")
    p_sound.add_argument("--agent", help="Agent name (agy/claude/codex) for done cue test")
    p_sound.add_argument("--combo", type=int, help="Combo tier 1-4 for ack_combo test")
    p_sound.add_argument("--volume", type=float, help="Override playback volume multiplier")
    p_sound.add_argument("--json", action="store_true", help="Output JSON")
    p_sound.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_blast = sub.add_parser(
        "blast",
        help="Broadcast one prompt across panes instead of babysitting tabs",
    )
    p_blast.add_argument("-p", "--prompt", help="Prompt text to broadcast")
    p_blast.add_argument("--all", action="store_true", help="Target all open agent panes")
    p_blast.add_argument("--idle", action="store_true", help="Target only idle/done panes")
    p_blast.add_argument("--fresh", action="store_true", help="Target only fresh panes")
    p_blast.add_argument("--agent", help="Filter by agent name (e.g. claude, codex, agy)")
    p_blast.add_argument("--panes", help="Comma-separated target pane IDs or titles")
    p_blast.add_argument("--exclude", help="Comma-separated pane IDs to exclude")
    p_blast.add_argument("--no-enter", action="store_true", help="Write without pressing Enter")
    p_blast.add_argument(
        "--stagger-ms",
        type=float,
        default=100,
        help="Delay in milliseconds between pane sends (default: 100)",
    )
    p_blast.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Preview targets without sending")
    p_blast.add_argument("--json", action="store_true", help="Output JSON")
    p_blast.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_blast.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_diff = sub.add_parser(
        "diff",
        help="Floating worktree diff & ship overlay",
    )
    p_diff.add_argument("--dirty-only", action="store_true", help="Show only dirty repos")
    p_diff.add_argument("--plain", action="store_true", help="Print plain snapshot without TUI")
    p_diff.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    p_diff.add_argument("--interval", type=float, default=2.0, help="Refresh interval seconds")
    p_diff.add_argument("-p", "--pane", help="Filter by pane ID, title, or branch")
    p_diff.add_argument("--json", action="store_true", help="Output JSON")
    p_diff.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_diff.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_relay = sub.add_parser(
        "relay",
        help="Relay output (and optional git diff) from one pane to another",
    )
    configure_relay_parser(p_relay)

    p_context = sub.add_parser(
        "context",
        help="Show per-pane context-window fill percentage, tokens, and idle heat aging",
    )
    p_context.add_argument("-p", "--pane", help="Filter by pane ID or title")
    p_context.add_argument("--agent", help="Filter by agent name")
    p_context.add_argument("--json", action="store_true", help="Output JSON")
    p_context.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_context.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_template = sub.add_parser(
        "template",
        help="Save, load, list, inspect, or delete multi-repo workspace blueprints",
    )
    p_template.set_defaults(_template_parser=p_template)
    tpl_sub = p_template.add_subparsers(dest="template_action")

    def _add_tpl_common(sp: argparse.ArgumentParser, *, need_name: bool = True) -> None:
        if need_name:
            sp.add_argument("name", help="Template blueprint name")
        sp.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
        sp.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Preview without applying")
        sp.add_argument("--json", action="store_true", help="Output JSON")
        sp.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_tpl_save = tpl_sub.add_parser("save", help="Save active grid as a template blueprint")
    _add_tpl_common(p_tpl_save)

    p_tpl_load = tpl_sub.add_parser("load", help="Launch a saved template blueprint")
    _add_tpl_common(p_tpl_load)
    p_tpl_load.add_argument("--fresh", action="store_true", default=argparse.SUPPRESS, help="Replace existing session")
    p_tpl_load.add_argument("-N", "--new", action="store_true", default=argparse.SUPPRESS, help="Launch new independent session")
    p_tpl_load.add_argument("--no-splash", action="store_true", default=argparse.SUPPRESS, help="Skip intro splash")

    p_tpl_run = tpl_sub.add_parser("run", help="Alias for 'template load'")
    _add_tpl_common(p_tpl_run)
    p_tpl_run.add_argument("--fresh", action="store_true", default=argparse.SUPPRESS, help="Replace existing session")
    p_tpl_run.add_argument("-N", "--new", action="store_true", default=argparse.SUPPRESS, help="Launch new independent session")
    p_tpl_run.add_argument("--no-splash", action="store_true", default=argparse.SUPPRESS, help="Skip intro splash")

    p_tpl_list = tpl_sub.add_parser("list", help="List saved template blueprints")
    _add_tpl_common(p_tpl_list, need_name=False)

    p_tpl_show = tpl_sub.add_parser("show", help="Show a saved template blueprint")
    _add_tpl_common(p_tpl_show)

    p_tpl_del = tpl_sub.add_parser("delete", help="Delete a saved template blueprint")
    _add_tpl_common(p_tpl_del)

    p_route = sub.add_parser(
        "route",
        help="Label a task with a small local model and send it to the right agent and machine",
    )
    p_route.add_argument("task", nargs="*", help="The task (asks for it when left out)")
    p_route.add_argument("--to", metavar="TARGET", help="Skip the rules and use this agent or agent@machine")
    p_route.add_argument("-y", "--yes", action="store_true", help="Send without asking")
    p_route.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Show the pick without sending")
    p_route.add_argument("--new-pane", action="store_true", help="Open a new pane instead of using this one")
    p_route.add_argument("--check", action="store_true", help="Test the rules, the model and every machine")
    p_route.add_argument("--example", action="store_true", help="Print an example router.toml")
    p_route.add_argument("-C", "--cwd", default=argparse.SUPPRESS, help="Folder the task is about (default: current)")
    p_route.add_argument("--json", action="store_true", help="Output JSON")
    p_route.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_route.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_queue = sub.add_parser(
        "queue",
        help="Auto-pilot per-pane prompt queue (fires when pane settles to idle/done)",
    )
    p_queue.set_defaults(_queue_parser=p_queue)
    q_sub = p_queue.add_subparsers(dest="queue_action")

    p_q_add = q_sub.add_parser("add", help="Queue a follow-up prompt onto a pane")
    p_q_add.add_argument("target", help="Pane ID or title substring")
    p_q_add.add_argument("prompt", nargs="+", help="Follow-up prompt text")
    p_q_add.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_q_add.add_argument("--json", action="store_true", help="Output JSON")
    p_q_add.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_q_list = q_sub.add_parser("list", help="List queued prompts")
    p_q_list.add_argument("target", nargs="?", help="Optional pane ID or title")
    p_q_list.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_q_list.add_argument("--json", action="store_true", help="Output JSON")
    p_q_list.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_q_clear = q_sub.add_parser("clear", help="Clear queued prompts")
    p_q_clear.add_argument("target", nargs="?", help="Optional pane ID or title")
    p_q_clear.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_q_clear.add_argument("--json", action="store_true", help="Output JSON")
    p_q_clear.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    for q_act, q_help in (
        ("pause", "Pause auto-dispatch for a pane queue"),
        ("resume", "Resume auto-dispatch for a pane queue"),
        ("next", "Dispatch next queued prompt immediately"),
    ):
        p_q_act = q_sub.add_parser(q_act, help=q_help)
        p_q_act.add_argument("target", help="Pane ID or title substring")
        p_q_act.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
        p_q_act.add_argument("--json", action="store_true", help="Output JSON")
        p_q_act.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_redact = sub.add_parser(
        "redact",
        help="Toggle livestream privacy mode (masks repo/branch/tokens/secrets against glowies)",
    )
    p_redact.add_argument(
        "action",
        nargs="?",
        choices=["on", "off", "toggle", "status"],
        default="status",
        help="Privacy mode action (default: status)",
    )
    p_redact.add_argument("--global", dest="global_scope", action="store_true", help="Apply globally across sessions")
    p_redact.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_redact.add_argument("--json", action="store_true", help="Output JSON")
    p_redact.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_save = sub.add_parser(
        "save",
        help="Capture a recovery checkpoint snapshot of the live grid",
    )
    p_save.add_argument("--list", action="store_true", help="List saved snapshots")
    p_save.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Preview without saving")
    p_save.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_save.add_argument("--json", action="store_true", help="Output JSON")
    p_save.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_restore = sub.add_parser(
        "restore",
        help="Rehydrate the grid from the latest (or named) snapshot checkpoint",
    )
    p_restore.add_argument("snapshot", nargs="?", default="latest", help="Snapshot ID or 'latest'")
    p_restore.add_argument("--list", action="store_true", help="List available snapshots")
    p_restore.add_argument("--resume", action="store_true", default=argparse.SUPPRESS, help="Resume saved Claude/Codex sessions (default)")
    p_restore.add_argument("--no-resume", action="store_true", help="Open fresh panes in saved CWDs without resuming")
    p_restore.add_argument("--fresh", action="store_true", default=argparse.SUPPRESS, help="Replace existing live session")
    p_restore.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Print generated restore KDL without launching")
    p_restore.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Zellij session name")
    p_restore.add_argument("--json", action="store_true", help="Output JSON")
    p_restore.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_harnesses = sub.add_parser(
        "harnesses",
        help="List supported AI coding harnesses, install paths, and watcher modes",
    )
    p_harnesses.add_argument("--json", action="store_true", help="Output JSON")
    p_harnesses.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_race = sub.add_parser(
        "race",
        help="Pit agents in parallel worktrees, judge who ratioed who, and merge the winner",
    )
    configure_race_parser(p_race)

    p_diverge = sub.add_parser(
        "diverge",
        help="Experimental 128-branch A/B Teletext 3D tree where paths fight until one mogs",
    )
    configure_diverge_parser(p_diverge)

    p_setup_terminal = sub.add_parser(
        "setup-terminal",
        help="Configure terminal emulator (WezTerm, Ghostty, Kitty, iTerm2) for panemog",
    )
    p_setup_terminal.add_argument(
        "--terminal",
        default="auto",
        help="Target terminal emulator (auto, wezterm, ghostty, kitty, iterm2)",
    )
    p_setup_terminal.add_argument("--config", default=argparse.SUPPRESS, help="Path to terminal config file")
    p_setup_terminal.add_argument("--path", default=argparse.SUPPRESS, help="Explicit terminal config path")
    p_setup_terminal.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Preview without writing")
    p_setup_terminal.add_argument("--check", action="store_true", help="Check terminal config without editing")
    p_setup_terminal.add_argument("--json", action="store_true", help="Output JSON")

    p_onboard = sub.add_parser(
        "onboard",
        help="Guided redpill setup wizard and agent-assisted self-healing",
    )
    configure_onboard_parser(p_onboard)

    p_serve = sub.add_parser(
        "serve",
        help="Start localhost/Tailscale companion web cockpit server",
    )
    configure_serve_parser(p_serve)

    p_ctx_inject = sub.add_parser(
        "context-inject",
        help="Inspect or toggle automatic zero-bloat panemog agent context injection",
    )
    p_ctx_inject.add_argument(
        "context_action",
        nargs="?",
        choices=["status", "on", "off"],
        default="status",
        help="Action (default: status)",
    )
    p_ctx_inject.add_argument("--skill", action="store_true", help="Install managed ~/.agents/skills/panemog/SKILL.md")
    p_ctx_inject.add_argument("--uninstall-skill", action="store_true", help="Remove managed panemog SKILL.md")
    p_ctx_inject.add_argument("--force", action="store_true", help="Overwrite unmanaged skill file when installing")
    p_ctx_inject.add_argument("--json", action="store_true", help="Output JSON")
    p_ctx_inject.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_help = sub.add_parser(
        "help",
        help="Show CLI help or compact LLM cheat sheet (`mog help --agent`)",
    )
    p_help.add_argument("topic", nargs="?", help="Optional subcommand name")
    p_help.add_argument("--agent", action="store_true", help="Print compact grouped cheat sheet for AI agents")
    p_help.add_argument("--json", action="store_true", help="Output JSON (with --agent)")
    p_help.add_argument("-s", "--session", default=argparse.SUPPRESS, help="Session hint")
    p_help.add_argument("--pane", help="Pane ID hint")

    p_scores = sub.add_parser(
        "scores",
        help=argparse.SUPPRESS, description="Arcade high-score cabinet and terminal SMV leaderboard",
    )
    configure_scores_parser(p_scores)

    p_pet = sub.add_parser(
        "pet",
        help=argparse.SUPPRESS, description="Aura-farming pixel mascot dashing to cooked panes",
    )
    configure_pet_parser(p_pet)

    p_eye = sub.add_parser(
        "eye",
        help="[experimental] Eye gaze: look at a pane to focus it, voice follows gaze",
        description=(
            "Eye gaze pane focus (UniGaze, runs locally). Subcommands: status, focus, eyes, follow, "
            "off, toggle, calibrate, voice, setup, engine, cameras, tracks, export, topbar."
        ),
    )
    configure_eye_parser(p_eye)

    p_vibe = sub.add_parser(
        "vibe",
        help=argparse.SUPPRESS, description="Ambient Synthworld synth loop daemon (swells when 4+ panes are locked in)",
    )
    configure_vibe_parser(p_vibe)

    p_konami = sub.add_parser(
        "konami",
        help=argparse.SUPPRESS, description="Neon wireframe tunnel Easter egg for maximum terminal aura",
    )
    p_konami.add_argument("--duration", type=float, default=None, help="Tunnel duration in seconds")
    p_konami.add_argument("--static", action="store_true", help="Print single frame and exit")
    p_konami.add_argument("--no-color", action="store_true", help="Disable ANSI color escapes")
    p_konami.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")

    p_cart = sub.add_parser(
        "cart",
        help=argparse.SUPPRESS, description="Export a shareable Atari cartridge PNG / ANSI flex card for your terminal SMV",
    )
    configure_cart_parser(p_cart)

    sub.add_parser(
        "fun",
        help="Aura-farming extras: pet, vibe, scores, konami, cart (run `mog fun` to list)",
        add_help=False,
    )

    p_hook = sub.add_parser("hook", help=argparse.SUPPRESS)
    p_hook.add_argument("agent", choices=["agy", "claude", "codex"])
    p_hook.add_argument("event", nargs="?")
    p_hook.add_argument("--config")

    p_pane = sub.add_parser("_pane", help=argparse.SUPPRESS)
    p_pane.add_argument("--agent", required=True)
    p_pane.add_argument("--slot", type=int, default=1)
    p_pane.add_argument("--cwd")
    p_pane.add_argument("--frame-style")
    p_pane.add_argument("--config")
    p_pane.add_argument("--no-agent-context", action="store_true", default=argparse.SUPPRESS)
    p_pane.add_argument("--resume", default=None, help=argparse.SUPPRESS)
    p_pane.add_argument("--attach", default=None, help=argparse.SUPPRESS)
    p_pane.add_argument("--title", default=None, help=argparse.SUPPRESS)
    p_pane.add_argument("--remote-cwd", default=None, help=argparse.SUPPRESS)
    p_pane.add_argument("--first-prompt", default=None, help=argparse.SUPPRESS)
    p_pane.add_argument("--model", default="", help=argparse.SUPPRESS)
    p_pane.add_argument("--effort", default="", help=argparse.SUPPRESS)

    p_pane.add_argument("--take", default=None, help=argparse.SUPPRESS)
    p_pane.add_argument("--take-now", action="store_true", help=argparse.SUPPRESS)
    p_pane.add_argument("--carry", default=None, help=argparse.SUPPRESS)

    p_remote = sub.add_parser("_remote", help=argparse.SUPPRESS)
    p_remote.add_argument("--machine", required=True)
    p_remote.add_argument("--agent", required=True)
    p_remote.add_argument("--dir", default="")
    p_remote.add_argument("--first-prompt", default=None)
    p_remote.add_argument("--model", default="")
    p_remote.add_argument("--effort", default="")
    p_remote.add_argument("--resume", default=None)
    p_remote.add_argument("--config")

    p_index = sub.add_parser("_index", help=argparse.SUPPRESS)
    p_index.add_argument("--config")

    p_fork = sub.add_parser("_fork-pane", help=argparse.SUPPRESS)
    p_fork.add_argument("--session", default="")
    p_fork.add_argument("--source-pane", default="")
    p_fork.add_argument("--transcript", default="")
    p_fork.add_argument("--agent", required=True)
    p_fork.add_argument("--resume", required=True)
    p_fork.add_argument("--cwd", required=True)
    p_fork.add_argument("--title", default="")
    p_fork.add_argument("--config")

    p_pane_start = sub.add_parser("_pane-start", help=argparse.SUPPRESS)
    p_pane_start.add_argument("agent")
    p_pane_start.add_argument("--cwd")
    p_pane_start.add_argument("--config")

    p_pane_exit = sub.add_parser("_pane-exit", help=argparse.SUPPRESS)
    p_pane_exit.add_argument("--config")

    p_worker = sub.add_parser("_worker", help=argparse.SUPPRESS)
    p_worker.add_argument("session")
    p_worker.add_argument("pane_id")
    p_worker.add_argument("--config")

    p_flash = sub.add_parser("_flash", help=argparse.SUPPRESS)
    p_flash.add_argument("session")
    p_flash.add_argument("pane_id")
    p_flash.add_argument("token")
    p_flash.add_argument("--mode", choices=["waiting", "done"], default="waiting")
    p_flash.add_argument("--config")

    p_watch = sub.add_parser("_watch", help=argparse.SUPPRESS)
    p_watch.add_argument("session")
    p_watch.add_argument("--config")

    p_hidden_mouse = sub.add_parser("_mouse", help=argparse.SUPPRESS)
    p_hidden_mouse.add_argument("session")
    p_hidden_mouse.add_argument("--config")

    p_hidden_pet = sub.add_parser("_pet", help=argparse.SUPPRESS)
    configure_hidden_pet_parser(p_hidden_pet)

    p_hidden_eye = sub.add_parser("_eye", help=argparse.SUPPRESS)
    configure_hidden_eye_parser(p_hidden_eye)

    p_hidden_vibe = sub.add_parser("_vibe", help=argparse.SUPPRESS)
    configure_hidden_vibe_parser(p_hidden_vibe)

    return parser
