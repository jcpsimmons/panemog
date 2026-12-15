"""Interactive first-run onboarding and agent-assisted self-healing (`mog onboard`)."""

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
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from panemog import codex_hooks, doctor, hooks, zellij_setup
from panemog.config import DEFAULT_CONFIG, DEFAULT_CONFIG_TOML, config_path, load_config
from panemog.mouse_clear import setup_wezterm_config

try:
    from panemog.terminals import detect_terminal as _terminals_detect_terminal
except ImportError:
    _terminals_detect_terminal = None

PROBED_BINARIES: tuple[str, ...] = (
    "zellij",
    "wezterm",
    "ghostty",
    "kitty",
    "agy",
    "claude",
    "codex",
    "opencode",
    "cursor-agent",
    "agent",
    "grok",
    "git",
    "gh",
    "tailscale",
)

AGENT_PRIORITY: tuple[str, ...] = (
    "claude",
    "agy",
    "codex",
    "grok",
    "opencode",
    "cursor",
)

_GRID_AGENT_ORDER: tuple[str, ...] = (
    "agy",
    "claude",
    "codex",
    "grok",
    "opencode",
    "cursor-agent",
    "agent",
)

_HEAL_PROMPT_FLAGS: dict[str, tuple[str, ...]] = {
    "claude": ("-p",),
    "agy": ("--print",),
    "codex": ("exec",),
    "grok": ("-p",),
    "opencode": ("run",),
    "cursor-agent": ("-p",),
    "agent": ("-p",),
}

_PROVIDER_ENV_VARS: dict[str, str] = getattr(
    doctor,
    "_PROVIDER_ENV_VARS",
    {
        "openrouter": "OPENROUTER_API_KEY",
        "ai_gateway": "AI_GATEWAY_API_KEY",
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
    },
)


def _load_config_safe(config_override: str | None = None) -> tuple[dict[str, Any], str | None]:
    """Load config with fallback to defaults if missing or malformed."""
    try:
        return load_config(config_override), None
    except Exception as exc:
        return copy.deepcopy(DEFAULT_CONFIG), str(exc)


def _resolve_panemog_bin(
    explicit: str | None = None,
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> str:
    """Resolve the `mog` / `panemog` executable path cleanly."""
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    which = which_fn or shutil.which
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0 and os.path.basename(argv0) in ("mog", "panemog"):
        found = which(argv0) or (argv0 if os.path.isfile(argv0) else None)
        if found and os.access(found, os.X_OK):
            return str(Path(found).resolve())
    for name in ("mog", "panemog"):
        candidate = which(name)
        if candidate:
            return candidate
    if which_fn is None:
        for local_name in ("mog", "panemog"):
            candidate_path = Path.home() / ".local" / "bin" / local_name
            if candidate_path.is_file() and os.access(candidate_path, os.X_OK):
                return str(candidate_path.resolve())
    return "mog"


def _detect_terminal_fallback() -> str:
    """Detect the active terminal emulator from standard environment variables."""
    term_program = os.environ.get("TERM_PROGRAM", "").strip()
    term_lower = term_program.lower()

    if "wezterm" in term_lower:
        return "wezterm"
    if "ghostty" in term_lower:
        return "ghostty"
    if "kitty" in term_lower:
        return "kitty"
    if "iterm" in term_lower:
        return "iterm2"
    if term_lower == "apple_terminal" or "terminal.app" in term_lower:
        return "apple_terminal"
    if "alacritty" in term_lower:
        return "alacritty"
    if "vscode" in term_lower:
        return "vscode"

    if os.environ.get("GHOSTTY_RESOURCES_DIR", "").strip():
        return "ghostty"
    if os.environ.get("KITTY_WINDOW_ID", "").strip():
        return "kitty"
    if (
        os.environ.get("WEZTERM_EXECUTABLE", "").strip()
        or os.environ.get("WEZTERM_PANE", "").strip()
    ):
        return "wezterm"
    if os.environ.get("ITERM_SESSION_ID", "").strip():
        return "iterm2"
    if os.environ.get("TERM", "").strip().lower() == "xterm-kitty":
        return "kitty"
    if term_program:
        return term_lower
    return "unknown"


def _detect_terminal() -> str:
    """Detect terminal emulator, preferring `panemog.terminals.detect_terminal` when present."""
    detector = None
    mod = sys.modules.get("panemog.terminals")
    if mod is not None:
        detector = getattr(mod, "detect_terminal", None)
    if detector is None:
        detector = _terminals_detect_terminal
    if detector is None:
        try:
            from panemog.terminals import detect_terminal as detector
        except ImportError:
            detector = None

    if detector is not None:
        try:
            res = detector()
            if isinstance(res, str) and res.strip():
                return res.strip()
            if isinstance(res, dict):
                for key in ("name", "terminal", "id", "emulator"):
                    val = res.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            name_attr = getattr(res, "name", None)
            if isinstance(name_attr, str) and name_attr.strip():
                return name_attr.strip()
        except Exception:
            pass
    return _detect_terminal_fallback()


def _detect_shell() -> str:
    """Return the active shell name (or 'unknown')."""
    raw = os.environ.get("SHELL", "").strip()
    if not raw:
        return "unknown"
    return Path(raw).name or raw


def _detect_summarizer_readiness(
    cfg: dict[str, Any],
    binaries: dict[str, str | None],
) -> dict[str, Any]:
    """Inspect configured and available summarizer providers without exposing secret values."""
    sum_cfg = cfg.get("summarizer", {}) if isinstance(cfg, dict) else {}
    configured_raw = sum_cfg.get("providers") or [
        "openrouter",
        "ai_gateway",
        "openai",
        "anthropic",
        "claude_cli",
        "heuristic",
    ]
    configured_providers = [str(p) for p in configured_raw]

    custom_url = str(sum_cfg.get("custom_base_url") or "").strip()
    custom_model = str(sum_cfg.get("custom_model") or "").strip()
    custom_key_env = str(sum_cfg.get("custom_api_key_env") or "").strip()

    env_vars_set: list[str] = [
        env_name
        for env_name in _PROVIDER_ENV_VARS.values()
        if os.environ.get(env_name, "").strip()
    ]
    if custom_key_env and os.environ.get(custom_key_env, "").strip():
        if custom_key_env not in env_vars_set:
            env_vars_set.append(custom_key_env)

    def _is_provider_ready(provider: str) -> bool:
        if provider in _PROVIDER_ENV_VARS:
            return bool(os.environ.get(_PROVIDER_ENV_VARS[provider], "").strip())
        if provider == "claude_cli":
            return bool(binaries.get("claude"))
        if provider == "custom":
            has_key = (
                True
                if not custom_key_env
                else bool(os.environ.get(custom_key_env, "").strip())
            )
            return bool(custom_url and custom_model and has_key)
        if provider == "heuristic":
            return True
        return False

    ready_configured = [p for p in configured_providers if _is_provider_ready(p)]
    if not ready_configured:
        ready_configured = ["heuristic"]

    all_standard = (
        "openrouter",
        "ai_gateway",
        "openai",
        "anthropic",
        "claude_cli",
        "custom",
        "heuristic",
    )
    available = [p for p in all_standard if _is_provider_ready(p)]
    active = ready_configured[0]
    has_llm = any(p != "heuristic" for p in ready_configured)

    return {
        "active": active,
        "ready": ready_configured,
        "available": available,
        "providers": configured_providers,
        "env_vars_set": env_vars_set,
        "claude_bin": bool(binaries.get("claude")),
        "heuristic_fallback": True,
        "has_llm": has_llm,
    }


def recommend_grid_rows(installed_agents: Sequence[str]) -> list[list[str]]:
    """Recommend balanced `grid.rows` for the detected installed agents."""
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in installed_agents:
        name = str(raw).strip()
        if not name:
            continue
        if name == "agent" and "cursor-agent" in seen:
            continue
        if name == "cursor-agent" and "agent" in seen:
            deduped = ["cursor-agent" if item == "agent" else item for item in deduped]
            seen.discard("agent")
            seen.add("cursor-agent")
            continue
        if name not in seen:
            seen.add(name)
            deduped.append(name)

    count = len(deduped)
    if count == 0:
        return [list(row) for row in DEFAULT_CONFIG["grid"]["rows"]]
    if count == 1:
        a = deduped[0]
        return [[a, a], [a, a]]
    if count == 2:
        a, b = deduped
        return [[a, a, a], [b, b, b]]
    if count == 3:
        return [list(deduped), list(deduped)]
    if count == 4:
        return [deduped[:2], deduped[2:4]]
    if count == 5:
        return [deduped[:2], deduped[2:5]]
    return [deduped[:3], deduped[3:6]]


def discover_environment(
    cfg: dict[str, Any] | None = None,
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Probe OS, shell, terminal emulator, binaries, summarizer readiness, and grid defaults."""
    which = which_fn or shutil.which
    active_cfg = cfg if cfg is not None else _load_config_safe()[0]

    binaries: dict[str, str | None] = {name: which(name) for name in PROBED_BINARIES}
    installed_binaries = [name for name, path in binaries.items() if path]
    installed_agents = [name for name in _GRID_AGENT_ORDER if binaries.get(name)]
    # Avoid treating both cursor-agent and agent as two distinct grid agents.
    if "cursor-agent" in installed_agents and "agent" in installed_agents:
        installed_agents = [a for a in installed_agents if a != "agent"]

    summarizer = _detect_summarizer_readiness(active_cfg, binaries)
    recommended_rows = recommend_grid_rows(installed_agents)

    return {
        "os": sys.platform,
        "shell": _detect_shell(),
        "terminal": _detect_terminal(),
        "binaries": binaries,
        "installed_binaries": installed_binaries,
        "installed_agents": installed_agents,
        "summarizer": summarizer,
        "recommended_rows": recommended_rows,
    }


def recommended_rows_for_config(
    cfg: dict[str, Any],
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> tuple[list[list[str]], list[str]]:
    """Return ``(rows, installed_agents)`` for first launch, honoring custom agent commands."""
    which = which_fn or shutil.which
    env = discover_environment(cfg, which_fn=which)
    installed: list[str] = list(env["installed_agents"])
    for name in _GRID_AGENT_ORDER:
        if name == "agent" or name in installed:
            continue
        if _is_agent_installed(name, cfg, which):
            installed.append(name)
    installed.sort(key=_GRID_AGENT_ORDER.index)
    return recommend_grid_rows(installed), installed


def missing_grid_agents(
    rows: Sequence[Sequence[str]],
    cfg: dict[str, Any],
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Return distinct agent names in ``rows`` whose command is not on PATH, in grid order."""
    which = which_fn or shutil.which
    missing: list[str] = []
    for row in rows:
        for name in row:
            if name not in missing and not _is_agent_installed(name, cfg, which):
                missing.append(name)
    return missing


def _agent_binary_candidates(
    agent_name: str,
    cfg: dict[str, Any] | None = None,
) -> tuple[str, ...]:
    norm = agent_name.strip().lower()
    if norm == "cursor":
        candidates: list[str] = ["cursor-agent", "agent"]
    else:
        candidates = [agent_name.strip()]

    if isinstance(cfg, dict):
        agents_cfg = cfg.get("agents")
        if isinstance(agents_cfg, dict):
            entry = agents_cfg.get(agent_name.strip()) or agents_cfg.get(norm)
            if isinstance(entry, dict):
                cmd = entry.get("command")
                if isinstance(cmd, list) and cmd and isinstance(cmd[0], str) and cmd[0].strip():
                    custom_bin = cmd[0].strip()
                    if custom_bin not in candidates:
                        candidates.insert(0, custom_bin)
    return tuple(candidates)


def _is_agent_installed(
    agent_name: str,
    cfg: dict[str, Any] | None,
    which: Callable[[str], str | None],
) -> bool:
    return any(bool(which(candidate)) for candidate in _agent_binary_candidates(agent_name, cfg))


def select_preferred_agent(
    cfg: dict[str, Any] | None = None,
    *,
    preferred: str | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> str | None:
    """Select an installed agent CLI, respecting `preferred` then `cfg.grid.rows` then defaults."""
    which = which_fn or shutil.which

    if preferred is not None:
        pref_clean = preferred.strip()
        if pref_clean and _is_agent_installed(pref_clean, cfg, which):
            return pref_clean.lower() if pref_clean.lower() in AGENT_PRIORITY else pref_clean

    candidates: list[str] = []
    seen: set[str] = set()

    if isinstance(cfg, dict):
        rows = (cfg.get("grid") or {}).get("rows") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, list):
                    continue
                for item in row:
                    if isinstance(item, str) and item.strip():
                        name = item.strip()
                        key = name.lower()
                        if key not in seen:
                            seen.add(key)
                            candidates.append(name)

    for fallback in AGENT_PRIORITY:
        if fallback not in seen:
            seen.add(fallback)
            candidates.append(fallback)

    for candidate in candidates:
        if _is_agent_installed(candidate, cfg, which):
            return candidate
    return None


def build_agent_heal_command(
    agent_name: str,
    prompt: str,
    cfg: dict[str, Any] | None = None,
    *,
    which_fn: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Build a single-turn non-interactive command list to run a heal prompt via `agent_name`."""
    raw = (agent_name or "").strip()
    if not raw or "\n" in raw or "\r" in raw:
        raise ValueError(f"Invalid agent name: {agent_name!r}")

    which = which_fn or shutil.which
    norm = raw.lower()

    if norm == "cursor":
        if which("cursor-agent"):
            binary = "cursor-agent"
        elif which("agent"):
            binary = "agent"
        else:
            binary = "cursor-agent"
        return [binary, "-p", prompt]

    binary = raw
    if isinstance(cfg, dict):
        agents_cfg = cfg.get("agents")
        if isinstance(agents_cfg, dict):
            entry = agents_cfg.get(raw) or agents_cfg.get(norm)
            if isinstance(entry, dict):
                cmd = entry.get("command")
                if isinstance(cmd, list) and cmd and isinstance(cmd[0], str) and cmd[0].strip():
                    binary = cmd[0].strip()

    flags = _HEAL_PROMPT_FLAGS.get(norm, ("-p",))
    return [binary, *flags, prompt]


def build_heal_prompt(
    doctor_report: dict[str, Any],
    env_info: dict[str, Any] | None = None,
) -> str:
    """Build a concise, safe remediation prompt for an installed coding agent."""
    info = env_info if env_info is not None else discover_environment()
    session = str(doctor_report.get("session") or "panemog")
    checks = doctor_report.get("checks") or []

    issues = [
        c
        for c in checks
        if isinstance(c, dict) and str(c.get("status", "")).lower() in ("fail", "warn")
    ]
    # Surface FAIL items before WARN items for immediate clarity.
    issues.sort(key=lambda c: 0 if str(c.get("status", "")).lower() == "fail" else 1)

    if issues:
        issue_lines = "\n".join(
            f"- [{str(c.get('status', 'warn')).upper()}] {c.get('name', 'unknown')}: "
            f"{c.get('detail', '')}"
            for c in issues
        )
    else:
        issue_lines = "- No failing or warning checks were reported."

    binaries = info.get("binaries")
    if isinstance(binaries, dict):
        installed_bins = [name for name, path in binaries.items() if path]
    else:
        installed_bins = list(info.get("installed_binaries") or [])

    os_name = str(info.get("os") or sys.platform)
    shell_name = str(info.get("shell") or _detect_shell())
    terminal_name = str(info.get("terminal") or _detect_terminal())
    bins_text = ", ".join(installed_bins) if installed_bins else "none detected"

    doctor_cmd = "mog doctor" if session == "panemog" else f"mog doctor -s {shlex.quote(session)}"
    confirm_hint = (
        f"`{doctor_cmd}`" if session == "panemog" else f"`{doctor_cmd}` (or `mog doctor`)"
    )

    return (
        "Help onboard and self-heal this `panemog` (`mog`) installation.\n"
        f"Diagnose and fix ONLY the [FAIL] and [WARN] checks below, then run {confirm_hint} "
        "to confirm.\n\n"
        f"Remaining issues (session: {session}):\n"
        f"{issue_lines}\n\n"
        "Detected environment:\n"
        f"- OS: {os_name}\n"
        f"- Shell: {shell_name}\n"
        f"- Terminal emulator: {terminal_name}\n"
        f"- Installed binaries: {bins_text}\n\n"
        "Relevant configuration files (inspect before editing; preserve existing user settings):\n"
        "- panemog config: ~/.config/panemog/config.toml\n"
        "- Zellij config: ~/.config/zellij/config.kdl\n"
        "- WezTerm config: ~/.wezterm.lua\n"
        "- Hook configs: ~/.claude/settings.json, ~/.gemini/config/hooks.json, ~/.codex/hooks.json\n\n"
        "Instructions:\n"
        "1. Fix only the failing or warning checks listed above; do not alter unrelated settings or passing checks.\n"
        "2. Prefer built-in `mog` remediation commands when applicable "
        "(`mog install`, `mog setup-zellij`, `mog setup-wezterm`, `mog doctor --fix`).\n"
        "3. Never inspect, print, or commit secret environment variable values or API keys.\n"
        f"4. Finish by running `{doctor_cmd}` to verify the checks pass."
    )


def render_config_toml(recommended_rows: list[list[str]]) -> str:
    """Render starter `config.toml` from `DEFAULT_CONFIG_TOML` with tailored `grid.rows`."""
    row_lines = ["rows = ["]
    for row in recommended_rows:
        encoded = ", ".join(json.dumps(str(agent)) for agent in row)
        row_lines.append(f"  [{encoded}],")
    row_lines.append("]")
    replacement = "\n".join(row_lines)

    updated, count = re.subn(
        r"(?ms)^rows\s*=\s*\[.*?^\]",
        replacement,
        DEFAULT_CONFIG_TOML,
        count=1,
    )
    if count == 0:
        return DEFAULT_CONFIG_TOML
    # Verify generated TOML parses cleanly before ever returning/writing it.
    tomllib.loads(updated)
    return updated


def _confirm(
    prompt: str,
    *,
    default: bool,
    input_fn: Callable[[str], str] | None,
    print_fn: Callable[[str], None],
) -> bool:
    """Prompt the user for a `[Y/n]` or `[y/N]` answer safely."""
    suffix = " [Y/n] " if default else " [y/N] "
    if input_fn is None:
        if not getattr(sys.stdin, "isatty", lambda: False)():
            print_fn(f"{prompt}{suffix}({'yes' if default else 'no'}, non-interactive)")
            return default
        reader: Callable[[str], str] = input
    else:
        reader = input_fn

    try:
        answer = reader(f"{prompt}{suffix}")
    except EOFError:
        return default
    cleaned = str(answer or "").strip().lower()
    if not cleaned:
        return default
    if cleaned in ("y", "yes"):
        return True
    if cleaned in ("n", "no"):
        return False
    return default


def _run_installers(
    env_info: dict[str, Any],
    panemog_bin: str,
    *,
    dry_run: bool,
    emit: Callable[[str], None],
) -> dict[str, dict[str, Any]]:
    """Run idempotent panemog hook, Zellij, and applicable terminal installers safely."""
    results: dict[str, dict[str, Any]] = {}

    if dry_run:
        results["claude_hooks"] = {
            "status": "dry_run",
            "path": str(hooks._claude_settings_path()),
        }
        results["agy_hooks"] = {
            "status": "dry_run",
            "path": str(hooks._agy_hooks_path()),
        }
        results["codex_hooks"] = {
            "status": "dry_run",
            "path": str(codex_hooks.codex_hooks_path()),
        }
        emit(f"  [dry-run] Would install Claude hooks -> {results['claude_hooks']['path']}")
        emit(f"  [dry-run] Would install Agy hooks -> {results['agy_hooks']['path']}")
        emit(f"  [dry-run] Would install Codex hooks -> {results['codex_hooks']['path']}")
    else:
        for key, label, fn in (
            ("claude_hooks", "Claude hooks", hooks.install_claude_hooks),
            ("agy_hooks", "Agy hooks", hooks.install_agy_hooks),
            ("codex_hooks", "Codex hooks", codex_hooks.install_codex_hooks),
        ):
            try:
                installed_path = fn(panemog_bin)
                results[key] = {"status": "ok", "path": str(installed_path)}
                emit(f"  Installed {label} -> {installed_path}")
            except Exception as exc:
                results[key] = {"status": "error", "detail": str(exc)}
                emit(f"  [WARN] Failed to install {label}: {exc}")

    try:
        target_kdl, block = zellij_setup.install_zellij_config(panemog_bin, dry_run=dry_run)
        if dry_run:
            results["zellij"] = {
                "status": "dry_run",
                "path": str(target_kdl),
                "has_changes": bool(block),
            }
            emit(f"  [dry-run] Would configure Zellij -> {target_kdl}")
        else:
            results["zellij"] = {
                "status": "ok",
                "path": str(target_kdl),
                "has_changes": bool(block),
            }
            emit(f"  Configured Zellij -> {target_kdl}")
    except Exception as exc:
        results["zellij"] = {"status": "error", "detail": str(exc)}
        emit(f"  [WARN] Failed to configure Zellij: {exc}")

    wezterm_path = Path.home() / ".wezterm.lua"
    binaries = env_info.get("binaries") or {}
    wezterm_applicable = (
        env_info.get("terminal") == "wezterm"
        or bool(binaries.get("wezterm"))
        or wezterm_path.is_file()
    )
    if wezterm_applicable:
        try:
            changed, message = setup_wezterm_config(
                wezterm_path,
                mog_bin=panemog_bin,
                dry_run=dry_run,
            )
            results["wezterm"] = {
                "status": "dry_run" if dry_run else "ok",
                "path": str(wezterm_path),
                "changed": bool(changed),
                "detail": message,
            }
            emit(f"  {message.splitlines()[0]}")
        except Exception as exc:
            results["wezterm"] = {"status": "error", "path": str(wezterm_path), "detail": str(exc)}
            emit(f"  [WARN] Failed to configure WezTerm: {exc}")
    else:
        results["wezterm"] = {
            "status": "skipped",
            "detail": f"Not applicable (terminal={env_info.get('terminal', 'unknown')})",
        }

    return results


def _emit_env_summary(env_info: dict[str, Any], emit: Callable[[str], None]) -> None:
    agents = env_info.get("installed_agents") or []
    bins = env_info.get("installed_binaries") or []
    summarizer = env_info.get("summarizer") or {}
    ready_list = ", ".join(summarizer.get("ready") or ["heuristic"])
    emit("Environment:")
    emit(
        f"  OS / Shell / Terminal: {env_info.get('os')} / "
        f"{env_info.get('shell')} / {env_info.get('terminal')}"
    )
    emit(f"  Agents installed: {', '.join(agents) if agents else 'none'}")
    emit(f"  Binaries found: {', '.join(bins) if bins else 'none'}")
    emit(f"  Summarizer: {summarizer.get('active', 'heuristic')} (ready: {ready_list})")
    emit(f"  Recommended grid: {json.dumps(env_info.get('recommended_rows'))}")


def _emit_doctor_summary(report: dict[str, Any], emit: Callable[[str], None]) -> None:
    checks = report.get("checks") or []
    emit("Doctor:")
    for item in checks:
        badge = f"[{str(item.get('status', 'ok')).upper()}]"
        name = str(item.get("name", ""))
        detail = str(item.get("detail", ""))
        emit(f"  {badge:<6} {name:<15} {detail}")
    ok_n = sum(1 for c in checks if c.get("status") == "ok")
    warn_n = sum(1 for c in checks if c.get("status") == "warn")
    fail_n = sum(1 for c in checks if c.get("status") == "fail")
    emit(f"  Summary: {ok_n} ok, {warn_n} warn, {fail_n} fail")


def run_onboard(
    input_fn: Callable[[str], str] | None = None,
    print_fn: Callable[[str], None] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    yes: bool = False,
    heal: bool = False,
    preferred_agent: str | None = None,
    session: str | None = None,
    config_override: str | None = None,
    dry_run: bool = False,
    panemog_bin: str | None = None,
    heal_timeout: float = 120.0,
) -> dict[str, Any]:
    """Run interactive onboarding, setup installers, doctor diagnostics, and optional agent self-heal."""
    emit: Callable[[str], None] = print_fn if print_fn is not None else print
    resolved_bin = _resolve_panemog_bin(panemog_bin, which_fn=which_fn)

    cfg, cfg_error = _load_config_safe(config_override)
    active_session = (
        session
        or os.environ.get("ZELLIJ_SESSION_NAME")
        or (cfg.get("grid") or {}).get("session")
        or "panemog"
    )
    emit(f"panemog onboard (session: {active_session})")

    # Step 1: Discover environment & report clearly.
    env_info = discover_environment(cfg, which_fn=which_fn)
    _emit_env_summary(env_info, emit)

    # Step 2: Optionally write ~/.config/panemog/config.toml if missing.
    cfg_path = config_path(config_override)
    config_written = False
    config_action = "existing"
    if cfg_path.exists():
        if cfg_error:
            config_action = "error"
            emit(f"Config: existing with parse error at {cfg_path}: {cfg_error}")
        else:
            emit(f"Config: existing ({cfg_path})")
    else:
        starter_toml = render_config_toml(env_info["recommended_rows"])
        if dry_run:
            config_action = "would_write"
            emit(f"Config: [dry-run] would write starter config -> {cfg_path}")
            cfg = copy.deepcopy(cfg)
            cfg.setdefault("grid", {})["rows"] = copy.deepcopy(env_info["recommended_rows"])
        else:
            should_write = (
                True
                if yes
                else _confirm(
                    f"Write starter config to {cfg_path}?",
                    default=True,
                    input_fn=input_fn,
                    print_fn=emit,
                )
            )
            if should_write:
                try:
                    zellij_setup._atomic_write_text(cfg_path, starter_toml, mode=0o644)
                    config_written = True
                    config_action = "written"
                    cfg, cfg_error = _load_config_safe(str(cfg_path))
                    emit(f"Config: wrote starter config -> {cfg_path}")
                except Exception as exc:
                    config_action = "error"
                    emit(f"Config: [WARN] failed to write {cfg_path}: {exc}")
            else:
                config_action = "skipped"
                emit(f"Config: skipped creating {cfg_path}")

    # Step 3: Run safe installers (hooks, codex_hooks, zellij_setup, wezterm if applicable).
    emit("Installers:")
    installs = _run_installers(env_info, resolved_bin, dry_run=dry_run, emit=emit)

    # Step 4: Run doctor diagnostics (keep dry_run side-effect free).
    doctor_report = doctor.run_doctor(
        cfg,
        active_session,
        fix=not dry_run,
        config_override=config_override,
        panemog_bin=resolved_bin,
    )
    _emit_doctor_summary(doctor_report, emit)

    issues = [
        c
        for c in (doctor_report.get("checks") or [])
        if str(c.get("status", "")).lower() in ("warn", "fail")
    ]

    # Step 5: Self-heal remaining warnings/failures via preferred agent if requested/confirmed.
    heal_status = "not_needed"
    heal_agent: str | None = None
    heal_prompt: str | None = None
    heal_cmd: list[str] | None = None
    heal_returncode: int | None = None
    heal_stdout: str | None = None
    heal_stderr: str | None = None

    if issues:
        candidate_agent = select_preferred_agent(
            cfg,
            preferred=preferred_agent,
            which_fn=which_fn,
        )
        should_heal = False
        if heal:
            should_heal = True
        elif dry_run:
            heal_status = "skipped"
            emit(
                f"Self-heal: {len(issues)} issue(s) remain "
                "(pass `--heal` to preview or run agent remediation)."
            )
        elif yes:
            heal_status = "skipped"
            if candidate_agent:
                emit(
                    f"Self-heal: {len(issues)} issue(s) remain; "
                    f"run `mog onboard --heal` to remediate with {candidate_agent}."
                )
            else:
                emit(
                    f"Self-heal: {len(issues)} issue(s) remain and no supported coding agent CLI was found."
                )
        else:
            if candidate_agent:
                should_heal = _confirm(
                    f"Found {len(issues)} issue(s). Launch {candidate_agent} to diagnose and self-heal?",
                    default=False,
                    input_fn=input_fn,
                    print_fn=emit,
                )
                if not should_heal:
                    heal_status = "skipped"
            else:
                heal_status = "no_agent"
                emit(
                    f"Self-heal: {len(issues)} issue(s) remain, but no supported coding agent CLI "
                    "(claude, agy, codex, grok, opencode, cursor-agent) was found on PATH."
                )

        if should_heal:
            if candidate_agent is None:
                heal_status = "no_agent"
                emit(
                    "Self-heal: No supported coding agent CLI found on PATH "
                    "(checked claude, agy, codex, grok, opencode, cursor-agent/agent). "
                    "Fix remaining items manually and run `mog doctor`."
                )
            else:
                if preferred_agent and candidate_agent.lower() != preferred_agent.strip().lower():
                    emit(
                        f"Self-heal: requested agent {preferred_agent!r} not installed; "
                        f"using {candidate_agent!r}."
                    )
                heal_agent = candidate_agent
                heal_prompt = build_heal_prompt(doctor_report, env_info)
                heal_cmd = build_agent_heal_command(
                    candidate_agent,
                    heal_prompt,
                    cfg,
                    which_fn=which_fn,
                )
                if dry_run:
                    heal_status = "dry_run"
                    emit(f"Self-heal: [dry-run] would invoke `{heal_cmd[0]}` ({candidate_agent})")
                else:
                    emit(f"Self-heal: launching {candidate_agent}...")
                    child_env = os.environ.copy()
                    child_env["PANEMOG_CHILD"] = "1"
                    try:
                        proc = subprocess.run(
                            heal_cmd,
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            text=True,
                            timeout=heal_timeout,
                            check=False,
                            env=child_env,
                        )
                        heal_returncode = proc.returncode
                        heal_stdout = proc.stdout or ""
                        heal_stderr = proc.stderr or ""
                        if heal_stdout.strip():
                            for line in heal_stdout.splitlines():
                                emit(line)
                        if heal_stderr.strip():
                            for line in heal_stderr.splitlines():
                                emit(f"[stderr] {line}")
                        heal_status = "ran" if proc.returncode == 0 else "failed"
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        heal_status = "error"
                        heal_stderr = str(exc)
                        emit(f"Self-heal: [WARN] failed to execute {heal_cmd[0]}: {exc}")
    else:
        emit("Self-heal: skipped (all doctor checks ok)")

    overall_ok = bool(doctor_report.get("ok"))
    if heal_status in ("failed", "error"):
        overall_ok = False
    elif heal_status == "ran" and heal_returncode == 0:
        overall_ok = True

    return {
        "ok": overall_ok,
        "session": active_session,
        "config_path": str(cfg_path),
        "config_written": config_written,
        "config_action": config_action,
        "env": env_info,
        "installs": installs,
        "doctor": doctor_report,
        "issues_remaining": len(issues),
        "heal_status": heal_status,
        "heal_agent": heal_agent,
        "heal_prompt": heal_prompt,
        "heal_cmd": heal_cmd,
        "heal_returncode": heal_returncode,
        "heal_stdout": heal_stdout,
        "heal_stderr": heal_stderr,
    }


def configure_onboard_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Register CLI flags for `mog onboard` on `parser`."""
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Accept defaults non-interactively (write missing starter config without prompting)",
    )
    parser.add_argument(
        "--heal",
        action="store_true",
        help="Automatically invoke an installed coding agent to fix remaining doctor warnings/failures",
    )
    parser.add_argument(
        "--agent",
        default=None,
        help="Preferred agent CLI for self-healing (claude, agy, codex, grok, opencode, cursor)",
    )
    parser.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    parser.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.toml",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview config, installers, doctor checks, and heal command without making changes",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON onboarding report",
    )
    return parser


def cmd_onboard(args: argparse.Namespace, *, panemog_bin: str | None = None) -> int:
    """CLI handler for `mog onboard`."""
    use_json = bool(getattr(args, "json", False))
    dry_run = bool(getattr(args, "dry_run", False))
    heal = bool(getattr(args, "heal", False))

    result = run_onboard(
        print_fn=(lambda _line: None) if use_json else print,
        yes=bool(getattr(args, "yes", False)),
        heal=heal,
        preferred_agent=getattr(args, "agent", None),
        session=getattr(args, "session", None),
        config_override=getattr(args, "config", None),
        dry_run=dry_run,
        panemog_bin=panemog_bin,
    )

    if use_json:
        print(json.dumps(result, indent=2))

    heal_status = result.get("heal_status")
    if heal_status in ("failed", "error"):
        return 1
    if heal and heal_status == "no_agent" and not dry_run:
        return 1
    if dry_run:
        return 0
    return 0 if result.get("ok") else 1
