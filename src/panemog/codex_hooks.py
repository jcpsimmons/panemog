"""Codex CLI lifecycle hooks and idempotent hooks.json installer."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from panemog import progress
from panemog.history import record_state_event
from panemog.hooks import (
    _begin_flash,
    _clear_flash,
    _default_title,
    _hook_play_cue,
    _hook_play_working,
    _is_ignored_slash_command,
    _is_title_locked,
    _should_spawn_worker,
    _spawn_flasher,
    _spawn_worker,
    _task_goal,
)
from panemog.state import delete_pane_state, load_pane_state, save_pane_state
from panemog.summarizer import clean_words
from panemog.timing import transition_status
from panemog.watcher import CLEAR_COMMANDS, apply_fresh_state
from panemog.zellij import apply_pane_appearance, pane_focus_state, set_pane_color

CODEX_HOOK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "Notification",
    "Stop",
    "SessionEnd",
)

_AGENT = "codex"
_CODEX_HOOK_CMD_RE = re.compile(r"\b(mog|panemog)\b.*\bhook\s+codex\b")

_EVENT_ALIASES: dict[str, str] = {
    "sessionstart": "SessionStart",
    "session_start": "SessionStart",
    "userpromptsubmit": "UserPromptSubmit",
    "user_prompt_submit": "UserPromptSubmit",
    "pretooluse": "PreToolUse",
    "pre_tool_use": "PreToolUse",
    "posttooluse": "PostToolUse",
    "post_tool_use": "PostToolUse",
    "permissionrequest": "PermissionRequest",
    "permission_request": "PermissionRequest",
    "notification": "Notification",
    "stop": "Stop",
    "sessionend": "SessionEnd",
    "session_end": "SessionEnd",
}


def codex_hooks_path(codex_dir: Path | None = None) -> Path:
    """Resolve Codex CLI hooks.json path from explicit dir, CODEX_HOME, or ~/.codex."""
    if codex_dir is not None:
        return Path(codex_dir).expanduser() / "hooks.json"
    env_dir = os.environ.get("CODEX_HOME", "").strip()
    base = Path(env_dir).expanduser() if env_dir else (Path.home() / ".codex")
    return base / "hooks.json"


def _is_panemog_codex_command(command: str) -> bool:
    return bool(_CODEX_HOOK_CMD_RE.search(command))


def _strip_panemog_codex_entries(entries: Any) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            if _is_panemog_codex_command(str(entry.get("command") or "")):
                continue
            cleaned.append(entry)
            continue
        kept = [
            h
            for h in inner
            if not (
                isinstance(h, dict)
                and _is_panemog_codex_command(str(h.get("command") or ""))
            )
        ]
        if kept:
            updated = dict(entry)
            updated["hooks"] = kept
            cleaned.append(updated)
    return cleaned


def _write_json_0600(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2) + "\n"
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-hooks-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def _read_hooks_json(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    loaded = json.loads(raw)
    return loaded if isinstance(loaded, dict) else {}


def install_codex_hooks(panemog_bin: str, codex_dir: Path | None = None) -> Path:
    """Idempotently install panemog hooks into Codex CLI hooks.json."""
    hooks_path = codex_hooks_path(codex_dir)
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    if hooks_path.is_file():
        shutil.copy2(hooks_path, hooks_path.with_name("hooks.json.bak-panemog"))
        data = _read_hooks_json(hooks_path)
    else:
        data = {}

    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks

    for event in CODEX_HOOK_EVENTS:
        kept = _strip_panemog_codex_entries(hooks.get(event))
        kept.append(
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f'"{panemog_bin}" hook codex {event}',
                        "timeout": 5,
                    }
                ]
            }
        )
        hooks[event] = kept

    _write_json_0600(hooks_path, data)
    return hooks_path


def uninstall_codex_hooks(codex_dir: Path | None = None) -> Path | None:
    """Remove panemog codex hooks from hooks.json while preserving all others."""
    hooks_path = codex_hooks_path(codex_dir)
    if not hooks_path.is_file():
        return None
    data = _read_hooks_json(hooks_path)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks.keys()):
            kept = _strip_panemog_codex_entries(hooks.get(event))
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event, None)
    _write_json_0600(hooks_path, data)
    return hooks_path


def _first_str(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = payload.get(key)
        if val is not None:
            text = str(val)
            if text:
                return text
    return ""


def _normalize_event(raw_event: str) -> str:
    stripped = raw_event.strip()
    if stripped in CODEX_HOOK_EVENTS:
        return stripped
    return _EVENT_ALIASES.get(stripped.lower(), stripped)


def _enter_waiting(
    state: dict[str, Any],
    session_title: str,
    cfg: dict[str, Any],
    session: str,
    pane_id: str,
    cwd: str,
    panemog_cmd: str,
    config_override: str | None,
) -> None:
    status_cfg = cfg.get("status", {})
    now = time.time()
    transition_status(state, "waiting", now=now)
    if not state.get("title"):
        state["title"] = session_title or _default_title(cfg, _AGENT, cwd)
    flash_token = (
        _begin_flash(state, "waiting")
        if status_cfg.get("flash_on_waiting", True)
        else None
    )
    if not flash_token:
        _clear_flash(state)
    state["updated"] = now
    save_pane_state(session, pane_id, state)
    apply_pane_appearance(
        cfg,
        session,
        pane_id,
        _AGENT,
        "waiting",
        state["title"],
        cwd=str(state.get("cwd") or cwd),
    )
    if flash_token:
        _spawn_flasher(
            panemog_cmd, session, pane_id, flash_token, "waiting", config_override
        )
    _hook_play_cue("waiting", cfg)


def handle_codex_hook(
    payload: dict[str, Any],
    event_arg: str | None,
    session: str,
    pane_id: str,
    cfg: dict[str, Any],
    panemog_cmd: str,
    config_override: str | None = None,
) -> None:
    """Handle a Codex CLI lifecycle hook event with full Claude Code parity."""
    if not isinstance(payload, dict):
        payload = {}

    raw_event = event_arg or _first_str(
        payload, "hook_event_name", "hookEventName", "event", "eventName"
    )
    event = _normalize_event(raw_event)
    sid = _first_str(
        payload,
        "session_id",
        "sessionId",
        "thread_id",
        "threadId",
        "conversation_id",
        "conversationId",
    )
    cwd = _first_str(payload, "cwd", "working_directory", "workingDirectory")
    if not cwd:
        ws_paths = payload.get("workspace_paths") or payload.get("workspacePaths")
        if isinstance(ws_paths, list) and ws_paths:
            cwd = str(ws_paths[0] or "")

    sum_cfg = cfg.get("summarizer", {})
    status_cfg = cfg.get("status", {})
    max_words = int(sum_cfg.get("max_words", 3))
    max_chars = int(sum_cfg.get("max_chars", 24))

    if event == "SessionEnd":
        reason = _first_str(payload, "reason", "end_reason", "endReason").strip().lower()
        if reason == "clear":
            apply_fresh_state(cfg, session, pane_id, _AGENT, session_id="", cwd=cwd)
            _hook_play_cue("clear", cfg)
            return
        set_pane_color(session, pane_id, reset=True)
        delete_pane_state(session, pane_id)
        return

    state = load_pane_state(session, pane_id)
    existing_sid = str(state.get("session_id") or "")
    if state.get("agent") != _AGENT or (sid and existing_sid and existing_sid != sid):
        state = {
            "pane_id": pane_id,
            "session": session,
            "agent": _AGENT,
            "session_id": sid,
            "title": "",
            "title_source": "default",
            "status": "idle",
            "cwd": cwd,
            "history": [],
        }
    elif sid:
        state["session_id"] = sid

    if cwd:
        state["cwd"] = cwd

    session_title = clean_words(
        _first_str(payload, "session_title", "sessionTitle", "title"),
        max_words=max_words,
        max_chars=max_chars,
    )

    if event == "SessionStart":
        source = _first_str(payload, "source", "start_source", "startSource").strip().lower()
        if source == "clear":
            apply_fresh_state(cfg, session, pane_id, _AGENT, session_id=sid, cwd=cwd)
            _hook_play_cue("clear", cfg)
            return
        if source == "startup" and not session_title and not _is_title_locked(state):
            if state.get("status") == "fresh" and state.get("title"):
                now = time.time()
                transition_status(state, "fresh", now=now)
                state["session_id"] = sid
                state["updated"] = now
                save_pane_state(session, pane_id, state)
                apply_pane_appearance(
                    cfg,
                    session,
                    pane_id,
                    _AGENT,
                    "fresh",
                    state["title"],
                    reset_if_untinted=True,
                    cwd=str(state.get("cwd") or cwd),
                )
                return
            apply_fresh_state(cfg, session, pane_id, _AGENT, session_id=sid, cwd=cwd)
            return
        _clear_flash(state)
        if not _is_title_locked(state) and not (
            source == "compact"
            and state.get("title")
            and state.get("title_source") in ("llm", "session")
        ):
            state["title"] = session_title or _default_title(cfg, _AGENT, cwd)
            state["title_source"] = "session" if session_title else "default"
        now = time.time()
        transition_status(state, "idle", now=now)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            _AGENT,
            "idle",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or cwd),
        )
        return

    if event == "UserPromptSubmit":
        prompt = _first_str(
            payload,
            "prompt",
            "lastUserInput",
            "last_user_input",
            "userPrompt",
            "user_prompt",
            "input",
        ).strip()
        if prompt.lower() in CLEAR_COMMANDS:
            apply_fresh_state(cfg, session, pane_id, _AGENT, session_id="", cwd=cwd)
            _hook_play_cue("clear", cfg)
            return
        was_waiting = state.get("status") == "waiting"
        wait_since = state.get("status_since")
        was_alert = was_waiting or bool(state.get("flash_token"))
        _clear_flash(state)
        progress.clear(state)
        now = time.time()
        transition_status(state, "working", now=now)
        if not _is_title_locked(state) and (
            not state.get("title") or state.get("title_source") in ("default", "fresh")
        ):
            if session_title:
                state["title"] = session_title
                state["title_source"] = "session"
            elif not state.get("title") or state.get("title_source") == "fresh":
                state["title"] = _default_title(cfg, _AGENT, cwd)
                state["title_source"] = "default"

        history = list(state.get("history") or [])
        spawn = False
        if _should_spawn_worker(state, prompt):
            state["job"] = {
                "prompt": prompt[:1000],
                "history": history[-4:],
                "goal": _task_goal(state, prompt),
                "title": state["title"] if state.get("title_source") == "llm" else "",
                "cwd": cwd,
                "session_id": sid,
            }
            state["busy"] = now
            spawn = True
        if prompt and not _is_ignored_slash_command(prompt):
            state["history"] = (history + [prompt[:300]])[-4:]

        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            _AGENT,
            "working",
            state["title"],
            reset_if_untinted=was_alert,
            cwd=str(state.get("cwd") or cwd),
        )
        if was_waiting:
            record_state_event(
                session, pane_id, _AGENT, "waiting_resolved", state, since=wait_since, now=now, cwd=cwd
            )
        if spawn:
            _spawn_worker(panemog_cmd, session, pane_id)
        _hook_play_working(session, cfg)
        return

    if event in ("PreToolUse", "PostToolUse"):
        progress_changed = progress.update_state(state, _first_str(payload, "transcript_path", "transcriptPath"))
        if (
            state.get("status") == "working"
            and state.get("title")
            and not state.get("flash_token")
        ):
            if progress_changed:
                save_pane_state(session, pane_id, state)
                apply_pane_appearance(
                    cfg, session, pane_id, _AGENT, "working", state["title"],
                    cwd=str(state.get("cwd") or cwd),
                )
            return
        was_waiting = state.get("status") == "waiting"
        wait_since = state.get("status_since")
        was_alert = was_waiting or bool(state.get("flash_token"))
        _clear_flash(state)
        now = time.time()
        transition_status(state, "working", now=now)
        if not state.get("title"):
            state["title"] = session_title or _default_title(cfg, _AGENT, cwd)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            _AGENT,
            "working",
            state["title"],
            reset_if_untinted=was_alert,
            cwd=str(state.get("cwd") or cwd),
        )
        if was_waiting:
            record_state_event(
                session, pane_id, _AGENT, "waiting_resolved", state, since=wait_since, now=now, cwd=cwd
            )
        return

    if event == "PermissionRequest":
        _enter_waiting(
            state, session_title, cfg, session, pane_id, cwd, panemog_cmd, config_override
        )
        return

    if event == "Notification":
        ntype = _first_str(
            payload, "notification_type", "notificationType", "type"
        ).strip().lower()
        if ntype not in ("permission_prompt", "elicitation_dialog"):
            return
        _enter_waiting(
            state, session_title, cfg, session, pane_id, cwd, panemog_cmd, config_override
        )
        return

    if event == "Stop":
        was_active = state.get("status") in ("working", "waiting")
        prev_since = state.get("status_since")
        was_alert = state.get("status") == "waiting" or bool(state.get("flash_token"))
        progress.clear(state)
        now = time.time()
        transition_status(state, "idle", now=now)
        if not state.get("title"):
            state["title"] = session_title or _default_title(cfg, _AGENT, cwd)
        preserve_done_flash = (
            not was_active
            and state.get("flash_mode") == "done"
            and bool(state.get("flash_token"))
        )
        flash_token: str | None = None
        if (
            was_active
            and status_cfg.get("flash_on_done", True)
            and pane_focus_state(session, pane_id) == "unfocused"
        ):
            flash_token = _begin_flash(state, "done")
        elif not preserve_done_flash:
            _clear_flash(state)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        if not preserve_done_flash:
            apply_pane_appearance(
                cfg,
                session,
                pane_id,
                _AGENT,
                "idle",
                state["title"],
                reset_if_untinted=was_alert and not flash_token,
                cwd=str(state.get("cwd") or cwd),
            )
        if was_active:
            record_state_event(
                session, pane_id, _AGENT, "turn_done", state, since=prev_since, now=now, cwd=cwd
            )
            _hook_play_cue("done", cfg, agent=_AGENT)
        if flash_token:
            _spawn_flasher(
                panemog_cmd, session, pane_id, flash_token, "done", config_override
            )
        try:
            from panemog.divergence import maybe_notify_divergence_stop

            maybe_notify_divergence_stop(session, pane_id, panemog_cmd, payload)
        except Exception:
            pass
