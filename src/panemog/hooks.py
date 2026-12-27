"""Agent lifecycle hooks (agy & Claude Code) and idempotent hook installer."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from panemog.attention import should_highlight_pane
from panemog.config import get_agent_config, load_config
from panemog import progress
from panemog.history import record_state_event
from panemog.state import delete_pane_state, load_pane_state, log, save_pane_state
from panemog.summarizer import clean_words
from panemog.timing import transition_status
from panemog.watcher import CLEAR_COMMANDS, apply_fresh_state, ensure_agy_watcher
from panemog.zellij import apply_pane_appearance, pane_focus_state, set_pane_color

CLAUDE_HOOK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "Notification",
    "Stop",
    "SessionEnd",
)

AGY_HOOK_EVENTS = ("SessionStart", "PreInvocation", "Stop")
AGY_WAITING_TOOL_MATCHER = "ask_question"
AGY_HOOK_KEY = "panemog"

# Pure UI/session slash commands that should not rename the pane task title.
# Skill and workflow slash commands (e.g. /plan, /goal, /drj-viral-scout) ARE summarized.
IGNORED_SLASH_COMMANDS = frozenset(
    {
        "/add-dir",
        "/agents",
        "/artifact",
        "/btw",
        "/changelog",
        "/clear",
        "/compact",
        "/config",
        "/context",
        "/copy",
        "/cost",
        "/credits",
        "/diff",
        "/doctor",
        "/effort",
        "/exit",
        "/export",
        "/feedback",
        "/help",
        "/hooks",
        "/ide",
        "/init",
        "/keybindings",
        "/login",
        "/logout",
        "/mcp",
        "/memory",
        "/model",
        "/new",
        "/open",
        "/permissions",
        "/plugin",
        "/plugins",
        "/quit",
        "/remote-control",
        "/rename",
        "/resume",
        "/rewind",
        "/settings",
        "/skills",
        "/stats",
        "/status",
        "/statusline",
        "/tasks",
        "/theme",
        "/todos",
        "/usage",
        "/vim",
    }
)


def _is_ignored_slash_command(prompt: str) -> bool:
    stripped = (prompt or "").strip()
    if not stripped.startswith("/"):
        return False
    cmd = stripped.split()[0].lower()
    return cmd in IGNORED_SLASH_COMMANDS


def _default_title(cfg: dict[str, Any], agent: str, cwd: str) -> str:
    agent_cfg = get_agent_config(cfg, agent)
    label = str(agent_cfg.get("label") or agent)
    if cwd:
        p = Path(cwd)
        if p != Path.home() and p.name:
            return f"{label} · {p.name}"[:24]
    return label


def _agy_db_title(conv_id: str, max_words: int = 3, max_chars: int = 24) -> str:
    """Read an optional existing conversation title from Antigravity CLI's SQLite DB."""
    if not conv_id:
        return ""
    db_path = Path.home() / ".gemini" / "antigravity-cli" / "conversation_summaries.db"
    if not db_path.is_file():
        return ""
    try:
        import sqlite3

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.2)
        try:
            row = conn.execute(
                "SELECT title FROM conversation_summaries WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()
        finally:
            conn.close()
        if row and row[0]:
            return clean_words(str(row[0]), max_words=max_words, max_chars=max_chars)
    except Exception:
        pass
    return ""


def _is_title_locked(state: dict[str, Any]) -> bool:
    return bool(state.get("title_locked") and state.get("title"))


def _should_spawn_worker(state: dict[str, Any], prompt: str) -> bool:
    if state.get("title_locked"):
        return False
    if not prompt or _is_ignored_slash_command(prompt):
        return False
    busy = state.get("busy") or 0
    if time.time() - float(busy) < 45:
        return False
    if state.get("title_source") != "llm":
        return len(prompt) >= 4
    return len(prompt) >= 15


def _task_goal(state: dict[str, Any], prompt: str) -> str:
    """The request that started the pane's current overall task (kept for titles)."""
    goal = str(state.get("goal") or "")
    if not goal and prompt and not _is_ignored_slash_command(prompt):
        goal = prompt[:600]
        state["goal"] = goal
    return goal


def _spawn_worker(panemog_cmd: str, session: str, pane_id: str) -> None:
    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    if panemog_cmd and os.path.isfile(panemog_cmd) and os.access(panemog_cmd, os.X_OK):
        cmd = [panemog_cmd, "_worker", session, pane_id]
    else:
        cmd = [sys.executable, "-m", "panemog", "_worker", session, pane_id]
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
    )


def _spawn_flasher(
    panemog_cmd: str,
    session: str,
    pane_id: str,
    token: str,
    mode: str,
    config_override: str | None = None,
) -> None:
    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    if panemog_cmd and os.path.isfile(panemog_cmd) and os.access(panemog_cmd, os.X_OK):
        cmd = [panemog_cmd, "_flash", session, pane_id, token, "--mode", mode]
    else:
        cmd = [sys.executable, "-m", "panemog", "_flash", session, pane_id, token, "--mode", mode]
    if config_override:
        cmd.extend(["--config", config_override])
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
    )


def _ensure_watcher(
    panemog_cmd: str,
    session: str,
    config_override: str | None = None,
) -> None:
    try:
        ensure_agy_watcher(panemog_cmd, session, config_override=config_override)
    except Exception as exc:
        log(f"watcher spawn error ({session}): {exc!r}")


def _clear_flash(state: dict[str, Any]) -> None:
    state.pop("flash_token", None)
    state.pop("flash_mode", None)
    state.pop("focus_source", None)


def _hook_play_cue(cue: str, cfg: dict[str, Any], **kwargs: Any) -> None:
    try:
        from panemog.atari_sfx import play_cue

        play_cue(cue, cfg, **kwargs)
    except Exception:
        pass


def _hook_play_working(session: str, cfg: dict[str, Any]) -> None:
    try:
        from panemog.atari_sfx import play_working_or_overdrive

        play_working_or_overdrive(session, cfg)
    except Exception:
        pass


def _begin_flash(state: dict[str, Any], mode: str) -> str:
    token = f"{time.time_ns()}-{os.getpid()}"
    state["flash_token"] = token
    state["flash_mode"] = mode
    state.pop("focus_source", None)
    return token


def _read_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _emit_agy_ok() -> None:
    # Antigravity CLI parses hook stdout strictly as protojson.
    sys.stdout.write("{}\n")
    sys.stdout.flush()


def handle_agy_hook(
    payload: dict[str, Any],
    session: str,
    pane_id: str,
    cfg: dict[str, Any],
    panemog_cmd: str,
    config_override: str | None = None,
) -> dict[str, Any] | None:
    event = str(payload.get("hookEventName") or "")
    conv_id = str(payload.get("conversationId") or "")
    ws_paths = payload.get("workspacePaths") or []
    cwd = str(payload.get("cwd") or (ws_paths[0] if ws_paths else "") or "")

    _ensure_watcher(panemog_cmd, session, config_override)

    sum_cfg = cfg.get("summarizer", {})
    status_cfg = cfg.get("status", {})
    max_words = int(sum_cfg.get("max_words", 3))
    max_chars = int(sum_cfg.get("max_chars", 24))

    state = load_pane_state(session, pane_id)
    existing_conv = str(state.get("session_id") or "")
    if state.get("agent") != "agy" or (
        conv_id and existing_conv and existing_conv != conv_id
    ):
        state = {
            "pane_id": pane_id,
            "session": session,
            "agent": "agy",
            "session_id": conv_id,
            "title": "",
            "title_source": "default",
            "status": "idle",
            "cwd": cwd,
            "history": [],
        }
    elif conv_id:
        state["session_id"] = conv_id

    if cwd:
        state["cwd"] = cwd

    if event == "SessionStart":
        _clear_flash(state)
        if not _is_title_locked(state):
            db_title = _agy_db_title(conv_id, max_words=max_words, max_chars=max_chars)
            state["title"] = db_title or _default_title(cfg, "agy", cwd)
            state["title_source"] = "db" if db_title else "default"
        now = time.time()
        transition_status(state, "idle", now=now)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            "agy",
            "idle",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or ""),
        )
        return None

    if event == "PreToolUse":
        tool_name = str((payload.get("toolCall") or {}).get("name") or "")
        if tool_name and tool_name != AGY_WAITING_TOOL_MATCHER:
            return None
        now = time.time()
        transition_status(state, "waiting", now=now)
        if not state.get("title"):
            state["title"] = _default_title(cfg, "agy", cwd)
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
            "agy",
            "waiting",
            state["title"],
            cwd=str(state.get("cwd") or ""),
        )
        if flash_token:
            _spawn_flasher(
                panemog_cmd, session, pane_id, flash_token, "waiting", config_override
            )
        _hook_play_cue("waiting", cfg)
        return None

    if event == "PostToolUse":
        if state.get("status") != "waiting" and not state.get("flash_token"):
            return None
        was_waiting = state.get("status") == "waiting"
        wait_since = state.get("status_since")
        _clear_flash(state)
        now = time.time()
        transition_status(state, "working", now=now)
        if not state.get("title"):
            state["title"] = _default_title(cfg, "agy", cwd)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            "agy",
            "working",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or ""),
        )
        if was_waiting:
            record_state_event(
                session, pane_id, "agy", "waiting_resolved", state, since=wait_since, now=now, cwd=cwd
            )
        return None

    if event == "PreInvocation":
        inv_num = int(payload.get("invocationNum") or 0)
        if inv_num == 0:
            raw_prompt = str(payload.get("lastUserInput") or "").strip()
            if raw_prompt.lower() in CLEAR_COMMANDS:
                apply_fresh_state(cfg, session, pane_id, "agy", session_id="", cwd=cwd)
                _hook_play_cue("clear", cfg)
                return None
        if (
            inv_num > 0
            and state.get("status") == "working"
            and state.get("title")
            and not state.get("flash_token")
        ):
            return None

        was_waiting = state.get("status") == "waiting"
        wait_since = state.get("status_since")
        _clear_flash(state)
        now = time.time()
        transition_status(state, "working", now=now)
        if not _is_title_locked(state) and (
            not state.get("title") or state.get("title_source") in ("default", "fresh")
        ):
            db_title = _agy_db_title(conv_id, max_words=max_words, max_chars=max_chars)
            if db_title:
                state["title"] = db_title
                state["title_source"] = "db"
            elif not state.get("title") or state.get("title_source") == "fresh":
                state["title"] = _default_title(cfg, "agy", cwd)
                state["title_source"] = "default"

        spawn = False
        if inv_num == 0:
            prompt = str(payload.get("lastUserInput") or "").strip()
            history = list(state.get("history") or [])
            if _should_spawn_worker(state, prompt):
                state["job"] = {
                    "prompt": prompt[:1000],
                    "history": history[-4:],
                    "goal": _task_goal(state, prompt),
                    "title": state["title"] if state.get("title_source") == "llm" else "",
                    "cwd": cwd,
                    "session_id": conv_id,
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
            "agy",
            "working",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or ""),
        )
        if was_waiting:
            record_state_event(
                session, pane_id, "agy", "waiting_resolved", state, since=wait_since, now=now, cwd=cwd
            )
        if spawn:
            _spawn_worker(panemog_cmd, session, pane_id)
        if inv_num == 0:
            _hook_play_working(session, cfg)
            try:
                from panemog.divergence import get_divergence_context

                div_ctx = get_divergence_context(session, pane_id)
                if div_ctx:
                    return {
                        "injectSteps": [
                            {
                                "systemMessage": {
                                    "systemMessage": div_ctx,
                                }
                            }
                        ]
                    }
            except Exception:
                pass
        return None

    if event == "Stop":
        was_active = state.get("status") in ("working", "waiting")
        prev_since = state.get("status_since")
        now = time.time()
        transition_status(state, "idle", now=now)
        if not _is_title_locked(state) and state.get("title_source") not in ("llm", "db"):
            db_title = _agy_db_title(conv_id, max_words=max_words, max_chars=max_chars)
            if db_title:
                state["title"] = db_title
                state["title_source"] = "db"
        if not state.get("title"):
            state["title"] = _default_title(cfg, "agy", cwd)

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
            reset_visual = (flash_token is None) or (
                not should_highlight_pane(cfg, "done", "unfocused")
            )
            apply_pane_appearance(
                cfg,
                session,
                pane_id,
                "agy",
                "idle",
                state["title"],
                reset_if_untinted=reset_visual,
                cwd=str(state.get("cwd") or ""),
            )
        if was_active:
            record_state_event(
                session, pane_id, "agy", "turn_done", state, since=prev_since, now=now, cwd=cwd
            )
            _hook_play_cue("done", cfg, agent="agy")
            try:
                from panemog.scores import record_score_event

                record_score_event("turn_done", cfg=cfg, session=session, pane_id=pane_id)
            except Exception:
                pass
        if flash_token:
            _spawn_flasher(
                panemog_cmd, session, pane_id, flash_token, "done", config_override
            )
        try:
            from panemog.divergence import maybe_notify_divergence_stop

            maybe_notify_divergence_stop(session, pane_id, panemog_cmd, payload)
        except Exception:
            pass


def handle_claude_hook(
    payload: dict[str, Any],
    event_arg: str | None,
    session: str,
    pane_id: str,
    cfg: dict[str, Any],
    panemog_cmd: str,
    config_override: str | None = None,
) -> None:
    event = event_arg or str(payload.get("hook_event_name") or "")
    sid = str(payload.get("session_id") or "")
    cwd = str(payload.get("cwd") or "")

    # Fork panes: a /fork copy runs in a pre-started Claude background process whose
    # ZELLIJ_* env is whoever started it. Route its events to the pane showing it.
    from panemog import forks

    session, pane_id = forks.resolve_hook_target(sid, session, pane_id)
    if event == "SessionStart" and sid and str(payload.get("source") or "").strip().lower() == "fork":
        if forks.handle_claude_fork(
            cfg, session, pane_id, sid, cwd, panemog_cmd, config_override,
            transcript_path=str(payload.get("transcript_path") or ""),
        ):
            return
    elif sid and not forks.is_registered(sid):
        if os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
            return  # a headless `claude -p` helper run inside this pane: not the pane's agent
        known = str(load_pane_state(session, pane_id).get("session_id") or "")
        if known and known != sid and forks.hook_from_background_session():
            return  # an unshown background copy: never let it overwrite this pane

    sum_cfg = cfg.get("summarizer", {})
    status_cfg = cfg.get("status", {})
    max_words = int(sum_cfg.get("max_words", 3))
    max_chars = int(sum_cfg.get("max_chars", 24))

    if event == "SessionEnd":
        reason = str(payload.get("reason") or "").strip().lower()
        if reason == "clear":
            apply_fresh_state(cfg, session, pane_id, "claude", session_id="", cwd=cwd)
            _hook_play_cue("clear", cfg)
            return
        set_pane_color(session, pane_id, reset=True)
        delete_pane_state(session, pane_id)
        return

    state = load_pane_state(session, pane_id)
    existing_sid = str(state.get("session_id") or "")
    if state.get("agent") != "claude" or (sid and existing_sid and existing_sid != sid):
        state = {
            "pane_id": pane_id,
            "session": session,
            "agent": "claude",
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
        str(payload.get("session_title") or ""),
        max_words=max_words,
        max_chars=max_chars,
    )

    if event == "SessionStart":
        source = str(payload.get("source") or "").strip().lower()
        if source == "clear":
            apply_fresh_state(cfg, session, pane_id, "claude", session_id=sid, cwd=cwd)
            _hook_play_cue("clear", cfg)
            return
        if source == "startup" and not session_title and not _is_title_locked(state):
            if state.get("status") == "fresh" and state.get("title"):
                now = time.time()
                state["session_id"] = sid
                transition_status(state, "fresh", now=now)
                state["updated"] = now
                save_pane_state(session, pane_id, state)
                apply_pane_appearance(
                    cfg,
                    session,
                    pane_id,
                    "claude",
                    "fresh",
                    state["title"],
                    reset_if_untinted=True,
                    cwd=str(state.get("cwd") or ""),
                )
                return
            apply_fresh_state(cfg, session, pane_id, "claude", session_id=sid, cwd=cwd)
            return
        _clear_flash(state)
        # A chat resumed into its own pane (mog yoink, forks) keeps the title it came with.
        same_chat = source == "compact" or (source == "resume" and not session_title and existing_sid == sid)
        if not _is_title_locked(state) and not (
            same_chat
            and state.get("title")
            and state.get("title_source") in ("llm", "session")
        ):
            state["title"] = session_title or _default_title(cfg, "claude", cwd)
            state["title_source"] = "session" if session_title else "default"
        now = time.time()
        transition_status(state, "idle", now=now)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            "claude",
            "idle",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or ""),
        )
        return

    if event == "UserPromptSubmit":
        prompt = str(payload.get("prompt") or "").strip()
        if prompt.lower() == "/clear":
            apply_fresh_state(cfg, session, pane_id, "claude", session_id="", cwd=cwd)
            _hook_play_cue("clear", cfg)
            return
        was_waiting = state.get("status") == "waiting"
        wait_since = state.get("status_since")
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
                state["title"] = _default_title(cfg, "claude", cwd)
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
            "claude",
            "working",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or ""),
        )
        if was_waiting:
            record_state_event(
                session, pane_id, "claude", "waiting_resolved", state, since=wait_since, now=now, cwd=cwd
            )
        if spawn:
            _spawn_worker(panemog_cmd, session, pane_id)
        _hook_play_working(session, cfg)
        try:
            from panemog.divergence import get_claude_divergence_context

            div_ctx = get_claude_divergence_context(session, pane_id)
            if div_ctx:
                sys.stdout.write(
                    json.dumps(
                        {
                            "hookSpecificOutput": {
                                "hookEventName": "UserPromptSubmit",
                                "additionalContext": div_ctx,
                            }
                        }
                    )
                    + "\n"
                )
                sys.stdout.flush()
        except Exception:
            pass
        return

    if event in ("PreToolUse", "PostToolUse"):
        progress_changed = progress.update_state(state, str(payload.get("transcript_path") or ""))
        if state.get("status") == "working" and state.get("title") and not state.get("flash_token"):
            if progress_changed:
                save_pane_state(session, pane_id, state)
                apply_pane_appearance(
                    cfg, session, pane_id, "claude", "working", state["title"],
                    cwd=str(state.get("cwd") or ""),
                )
            return
        was_waiting = state.get("status") == "waiting"
        wait_since = state.get("status_since")
        _clear_flash(state)
        now = time.time()
        transition_status(state, "working", now=now)
        if not state.get("title"):
            state["title"] = session_title or _default_title(cfg, "claude", cwd)
        state["updated"] = now
        save_pane_state(session, pane_id, state)
        apply_pane_appearance(
            cfg,
            session,
            pane_id,
            "claude",
            "working",
            state["title"],
            reset_if_untinted=True,
            cwd=str(state.get("cwd") or ""),
        )
        if was_waiting:
            record_state_event(
                session, pane_id, "claude", "waiting_resolved", state, since=wait_since, now=now, cwd=cwd
            )
        return

    if event == "PermissionRequest":
        now = time.time()
        transition_status(state, "waiting", now=now)
        if not state.get("title"):
            state["title"] = session_title or _default_title(cfg, "claude", cwd)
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
            "claude",
            "waiting",
            state["title"],
            cwd=str(state.get("cwd") or ""),
        )
        if flash_token:
            _spawn_flasher(
                panemog_cmd, session, pane_id, flash_token, "waiting", config_override
            )
        _hook_play_cue("waiting", cfg)
        return

    if event == "Notification":
        ntype = str(payload.get("notification_type") or "")
        if ntype not in ("permission_prompt", "elicitation_dialog"):
            return
        now = time.time()
        transition_status(state, "waiting", now=now)
        if not state.get("title"):
            state["title"] = session_title or _default_title(cfg, "claude", cwd)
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
            "claude",
            "waiting",
            state["title"],
            cwd=str(state.get("cwd") or ""),
        )
        if flash_token:
            _spawn_flasher(
                panemog_cmd, session, pane_id, flash_token, "waiting", config_override
            )
        _hook_play_cue("waiting", cfg)
        return

    if event == "Stop":
        was_active = state.get("status") in ("working", "waiting")
        prev_since = state.get("status_since")
        progress.clear(state)
        now = time.time()
        transition_status(state, "idle", now=now)
        if not state.get("title"):
            state["title"] = session_title or _default_title(cfg, "claude", cwd)
        preserve_done_flash = (
            not was_active
            and state.get("flash_mode") == "done"
            and bool(state.get("flash_token"))
        )
        flash_token = None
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
            reset_visual = (flash_token is None) or (
                not should_highlight_pane(cfg, "done", "unfocused")
            )
            apply_pane_appearance(
                cfg,
                session,
                pane_id,
                "claude",
                "idle",
                state["title"],
                reset_if_untinted=reset_visual,
                cwd=str(state.get("cwd") or ""),
            )
        if was_active:
            record_state_event(
                session, pane_id, "claude", "turn_done", state, since=prev_since, now=now, cwd=cwd
            )
            _hook_play_cue("done", cfg, agent="claude")
            try:
                from panemog.scores import record_score_event

                record_score_event("turn_done", cfg=cfg, session=session, pane_id=pane_id)
            except Exception:
                pass
        if flash_token:
            _spawn_flasher(
                panemog_cmd, session, pane_id, flash_token, "done", config_override
            )
        try:
            from panemog.divergence import maybe_notify_divergence_stop

            maybe_notify_divergence_stop(session, pane_id, panemog_cmd, payload)
        except Exception:
            pass


def handle_hook(agent: str, event_arg: str | None = None, config_override: str | None = None) -> int:
    """Entry point for `panemog hook <agy|claude|codex> [event]`."""
    try:
        if os.environ.get("PANEMOG_CHILD"):
            if agent == "agy":
                _emit_agy_ok()
            return 0

        pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
        if not pane_id:
            if agent == "agy":
                _emit_agy_ok()
            return 0

        session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip() or "default"
        payload = _read_stdin_json()
        cfg = load_config(config_override)
        panemog_cmd = sys.argv[0] if sys.argv else "panemog"

        if agent == "agy":
            agy_resp = handle_agy_hook(
                payload, session, pane_id, cfg, panemog_cmd, config_override=config_override
            )
            if agy_resp:
                sys.stdout.write(json.dumps(agy_resp) + "\n")
                sys.stdout.flush()
            else:
                _emit_agy_ok()
            return 0
        elif agent == "claude":
            handle_claude_hook(
                payload,
                event_arg,
                session,
                pane_id,
                cfg,
                panemog_cmd,
                config_override=config_override,
            )
        elif agent == "codex":
            from panemog.codex_hooks import handle_codex_hook

            handle_codex_hook(
                payload,
                event_arg,
                session,
                pane_id,
                cfg,
                panemog_cmd,
                config_override=config_override,
            )
    except Exception as exc:
        log(f"hook error ({agent}): {exc!r}")
        if agent == "agy":
            _emit_agy_ok()
    return 0


def _claude_settings_path(claude_dir: Path | None = None) -> Path:
    if claude_dir is not None:
        return claude_dir / "settings.json"
    env_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(env_dir).expanduser() if env_dir else (Path.home() / ".claude")
    return base / "settings.json"


def _agy_hooks_path(gemini_dir: Path | None = None) -> Path:
    if gemini_dir is not None:
        return gemini_dir / "config" / "hooks.json"
    env_dir = os.environ.get("GEMINI_CONFIG_DIR")
    base = Path(env_dir).expanduser() if env_dir else (Path.home() / ".gemini" / "config")
    return base / "hooks.json"


def _is_panemog_claude_command(command: str) -> bool:
    return bool(re.search(r"\b(mog|panemog)\b.*\bhook\s+claude\b", command))


def _strip_panemog_entries(entries: Any) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            cleaned.append(entry)
            continue
        kept = [
            h
            for h in inner
            if not (isinstance(h, dict) and _is_panemog_claude_command(str(h.get("command") or "")))
        ]
        if kept:
            updated = dict(entry)
            updated["hooks"] = kept
            cleaned.append(updated)
    return cleaned


def install_claude_hooks(panemog_bin: str, claude_dir: Path | None = None) -> Path:
    """Idempotently install panemog hooks into Claude Code settings.json."""
    settings_path = _claude_settings_path(claude_dir)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if settings_path.is_file():
        import shutil

        shutil.copy2(settings_path, settings_path.with_name("settings.json.bak-panemog"))
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    else:
        data = {}

    hooks = data.setdefault("hooks", {})
    for event in CLAUDE_HOOK_EVENTS:
        kept = _strip_panemog_entries(hooks.get(event))
        kept.append(
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f'"{panemog_bin}" hook claude {event}',
                        "timeout": 5,
                    }
                ]
            }
        )
        hooks[event] = kept

    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(settings_path, 0o600)
    return settings_path


def uninstall_claude_hooks(claude_dir: Path | None = None) -> Path | None:
    """Remove panemog hooks from Claude Code settings.json while keeping all others."""
    settings_path = _claude_settings_path(claude_dir)
    if not settings_path.is_file():
        return None
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks.keys()):
            kept = _strip_panemog_entries(hooks.get(event))
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event, None)
    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(settings_path, 0o600)
    return settings_path


def install_agy_hooks(panemog_bin: str, gemini_dir: Path | None = None) -> Path:
    """Idempotently install panemog hooks into Antigravity CLI hooks.json."""
    hooks_path = _agy_hooks_path(gemini_dir)
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    if hooks_path.is_file():
        import shutil

        shutil.copy2(hooks_path, hooks_path.with_name("hooks.json.bak-panemog"))
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
    else:
        data = {}

    cmd = f'"{panemog_bin}" hook agy'
    agy_entry: dict[str, Any] = {
        event: [{"type": "command", "command": cmd, "timeout": 5}]
        for event in AGY_HOOK_EVENTS
    }
    agy_entry["PreToolUse"] = [
        {
            "matcher": AGY_WAITING_TOOL_MATCHER,
            "hooks": [{"type": "command", "command": cmd, "timeout": 5}],
        }
    ]
    agy_entry["PostToolUse"] = [
        {
            "matcher": AGY_WAITING_TOOL_MATCHER,
            "hooks": [{"type": "command", "command": cmd, "timeout": 5}],
        }
    ]
    data[AGY_HOOK_KEY] = agy_entry
    hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return hooks_path


def uninstall_agy_hooks(gemini_dir: Path | None = None) -> Path | None:
    """Remove panemog hooks from Antigravity CLI hooks.json while keeping others."""
    hooks_path = _agy_hooks_path(gemini_dir)
    if not hooks_path.is_file():
        return None
    data = json.loads(hooks_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and AGY_HOOK_KEY in data:
        data.pop(AGY_HOOK_KEY, None)
        hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return hooks_path
