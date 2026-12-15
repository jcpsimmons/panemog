"""Detached background pane-title flasher for waiting/ready agent panes."""

from __future__ import annotations

import time
from typing import Any, Callable

from panemog.alerts import trigger_alert
from panemog.attention import apply_attention_visual, attention_style, should_highlight_pane
from panemog.config import format_flash_title, format_pane_title, load_config
from panemog.state import load_pane_state, log, save_pane_state
from panemog.timing import is_stalled, send_macos_notification
from panemog.zellij import (
    format_resting_pane_title,
    pane_display_title,
    pane_focus_state,
    rename_pane,
)


def run_flasher(
    session: str,
    pane_id: str,
    token: str,
    mode: str = "waiting",
    config_override: str | None = None,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> None:
    """Alternate a pane's Zellij title and attention visual until answered or focused.

    Exits immediately when:
    - Pane state disappears or ``flash_token`` changes (another hook fired)
    - The pane disappears from Zellij
    - ``mode == "done"`` and the user focuses the pane
    - ``flash_max_seconds`` elapses (restores resting title and color before exiting)
    """
    cfg = load_config(config_override)
    status_cfg = cfg.get("status", {})
    interval = max(0.2, float(status_cfg.get("flash_interval", 0.7)))
    max_seconds = float(status_cfg.get("flash_max_seconds", 300))
    try:
        notify_after = float(status_cfg.get("notify_on_waiting_seconds", 0) or 0)
    except (TypeError, ValueError):
        notify_after = 0.0

    style = attention_style(cfg)
    clear_on_focus = bool(status_cfg.get("attention_clear_on_focus", True))

    started = monotonic_fn()
    tick = 0
    notified = False
    alert_triggered = False
    visual_active = False
    cleared_visual_on_focus = False
    ever_highlighted = False
    last_agent = "claude"
    last_status = "waiting" if mode == "waiting" else "idle"

    def _clear_visual(agent_name: str, status: str) -> None:
        nonlocal visual_active
        apply_attention_visual(
            cfg,
            session,
            pane_id,
            mode,
            active=False,
            agent_name=agent_name,
            status=status,
        )
        visual_active = False

    def _restore_and_clear(st: dict[str, Any], *, reset_visual: bool) -> None:
        agent = str(st.get("agent") or last_agent)
        status = str(st.get("status") or ("waiting" if mode == "waiting" else "idle"))
        title = str(st.get("title") or "")
        resting = format_resting_pane_title(
            cfg,
            session,
            pane_id,
            agent,
            status,
            title,
            stalled=is_stalled(cfg, st),
            cwd=str(st.get("cwd") or ""),
            slot=st.get("slot"),
        )
        rename_pane(session, pane_id, resting)
        if reset_visual:
            _clear_visual(agent, status)
        latest = load_pane_state(session, pane_id)
        if latest and latest.get("flash_token") == token:
            latest.pop("flash_token", None)
            latest.pop("flash_mode", None)
            latest.pop("focus_source", None)
            try:
                save_pane_state(session, pane_id, latest)
            except OSError:
                pass

    def _handle_token_mismatch(st: dict[str, Any] | None) -> None:
        nonlocal visual_active
        if not visual_active:
            return
        # If another flasher took over with a fresh token, let it own pane color.
        if st and st.get("flash_token"):
            visual_active = False
            return
        cur_agent = str((st or {}).get("agent") or last_agent)
        cur_status = str((st or {}).get("status") or last_status)
        _clear_visual(cur_agent, cur_status)

    try:
        while True:
            st = load_pane_state(session, pane_id)
            if not st or st.get("flash_token") != token:
                _handle_token_mismatch(st)
                return

            last_agent = str(st.get("agent") or last_agent)
            last_status = str(st.get("status") or ("waiting" if mode == "waiting" else "idle"))

            focus = pane_focus_state(session, pane_id)
            if focus == "missing":
                visual_active = False
                return
            if focus == "unfocused" and st.get("focus_source") == "hover":
                st.pop("focus_source", None)
                try:
                    save_pane_state(session, pane_id, st)
                except OSError:
                    pass
            hover_only = (
                mode == "done"
                and focus == "focused"
                and st.get("focus_source") == "hover"
            )
            if mode == "done" and focus == "focused" and not hover_only:
                _restore_and_clear(
                    st, reset_visual=visual_active or style not in ("none", "title")
                )
                return

            elapsed = monotonic_fn() - started
            if (
                mode == "waiting"
                and not notified
                and notify_after > 0
                and elapsed >= notify_after
            ):
                agent = str(st.get("agent") or "claude")
                title = pane_display_title(
                    cfg, session, pane_id, agent, str(st.get("title") or ""),
                    slot=st.get("slot"),
                )
                send_macos_notification("panemog: waiting", f"{agent}: {title}")
                notified = True

            if max_seconds > 0 and elapsed >= max_seconds:
                _restore_and_clear(st, reset_visual=visual_active)
                return

            latest = load_pane_state(session, pane_id)
            if not latest or latest.get("flash_token") != token:
                _handle_token_mismatch(latest)
                return
            st = latest

            agent = str(st.get("agent") or "claude")
            status = str(st.get("status") or ("waiting" if mode == "waiting" else "idle"))
            title = str(st.get("title") or "")
            last_agent = agent
            last_status = status

            if not alert_triggered:
                trigger_alert(
                    cfg,
                    session,
                    pane_id,
                    mode,
                    agent=agent,
                    title=title,
                    is_focused=(focus == "focused"),
                )
                alert_triggered = True

            effective_focus = (
                "unfocused"
                if (
                    mode == "done"
                    and focus == "focused"
                    and st.get("focus_source") == "hover"
                )
                else focus
            )
            if mode == "waiting" and focus == "focused" and clear_on_focus:
                if visual_active:
                    _clear_visual(agent, status)
                    cleared_visual_on_focus = True
                elif ever_highlighted:
                    cleared_visual_on_focus = True
            elif not cleared_visual_on_focus and should_highlight_pane(cfg, mode, effective_focus):
                if style == "pulse":
                    if tick % 2 == 0:
                        applied = apply_attention_visual(
                            cfg,
                            session,
                            pane_id,
                            mode,
                            active=True,
                            agent_name=agent,
                            status=status,
                        )
                        if applied is not False:
                            visual_active = True
                            ever_highlighted = True
                    elif visual_active:
                        _clear_visual(agent, status)
                elif not visual_active:
                    applied = apply_attention_visual(
                        cfg,
                        session,
                        pane_id,
                        mode,
                        active=True,
                        agent_name=agent,
                        status=status,
                    )
                    if applied is not False:
                        visual_active = True
                        ever_highlighted = True

            display_title = pane_display_title(
                cfg, session, pane_id, agent, title,
                cwd=str(st.get("cwd") or ""), slot=st.get("slot"),
            )
            if tick % 2 == 0:
                frame = format_flash_title(cfg, agent, mode, display_title)
            else:
                frame = format_pane_title(
                    cfg, agent, status, display_title, stalled=is_stalled(cfg, st)
                )

            rename_pane(session, pane_id, frame)
            tick += 1
            sleep_fn(interval)
    except Exception as exc:
        log(f"[{session}:{pane_id}] flasher error: {exc!r}")
    finally:
        if visual_active:
            try:
                _clear_visual(last_agent, last_status)
            except Exception:
                pass
