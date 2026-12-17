"""Background 1-3 word task title summarizer with multi-provider fallback."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from panemog.config import load_config
from panemog.history import record_event
from panemog.state import load_pane_state, log, save_pane_state
from panemog.timing import is_stalled
from panemog.zellij import apply_pane_appearance

STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "can",
    "could",
    "do",
    "for",
    "from",
    "help",
    "hey",
    "hi",
    "how",
    "i",
    "in",
    "into",
    "is",
    "it",
    "let",
    "lets",
    "me",
    "my",
    "need",
    "of",
    "on",
    "or",
    "our",
    "please",
    "should",
    "so",
    "some",
    "that",
    "the",
    "this",
    "to",
    "up",
    "us",
    "want",
    "we",
    "with",
    "would",
    "you",
    "your",
}

INITIAL_PROMPT = """Name the specific task from this user request in 1 to {max_words} lowercase words.
Rules:
- Reply with ONLY those 1 to {max_words} words, nothing else.
- No quotes, no punctuation, no markdown, no filler words.
- Examples: "wezterm tab titles", "pharmacist call mvp", "stripe webhook fix"

Workspace: {cwd_name}
User request: {prompt}"""

SHIFT_PROMPT = """You maintain a 1 to {max_words} word terminal pane label that names the OVERALL task of a coding assistant session, so the user can still see the main job while the assistant handles side questions and tangents.

Current label: {title}

Request that started this task:
{goal}

Recent user requests (oldest first):
{history}

Newest user request:
{prompt}

Keep the label unless the newest request starts a completely separate project that replaces the original task. Side questions, tangents, tweaks, follow-ups, approvals, bug fixes, extra features, and anything that serves the original task are NOT a new task.

Reply with ONLY one line and nothing else:
KEEP
or
NEW: <1 to {max_words} lowercase words, no punctuation>"""


def clean_words(raw: str, max_words: int = 3, max_chars: int = 24) -> str:
    """Normalize a raw title string to <= max_words lowercase words within max_chars."""
    text = raw.strip().strip("\"'`*_[]()<>")
    text = re.sub(r"[^\w\s-]", " ", text.lower())
    words = [w for w in text.split() if w]
    if not words:
        return ""
    picked: list[str] = []
    for w in words[:max_words]:
        candidate = " ".join(picked + [w])
        if len(candidate) <= max_chars or not picked:
            picked.append(w)
        else:
            break
    result = " ".join(picked)
    if len(result) > max_chars:
        result = result[:max_chars].rstrip("- ")
    return result


def parse_summary_reply(
    raw: str,
    has_existing_title: bool,
    max_words: int = 3,
    max_chars: int = 24,
) -> str | None:
    """Parse an LLM reply. Returns new title, or None if topic should be kept."""
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    if not lines:
        return None
    line = lines[0]
    upper = line.rstrip(".!?:;").strip().upper()
    if has_existing_title:
        if upper == "KEEP" or upper.startswith("KEEP ") or upper.startswith("KEEP:"):
            return None
        if upper.startswith("NEW:"):
            line = line[4:].strip()
        elif upper.startswith("NEW "):
            line = line[4:].strip()
    else:
        if upper.startswith("NEW:"):
            line = line[4:].strip()
    cleaned = clean_words(line, max_words=max_words, max_chars=max_chars)
    return cleaned or None


def heuristic_title(prompt: str, cwd: str = "", max_words: int = 3, max_chars: int = 24) -> str:
    """Offline fallback extracting up to max_words meaningful tokens from prompt."""
    tokens = re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", (prompt or "").lower())
    meaningful = [t for t in tokens if t not in STOPWORDS and len(t) > 1]
    if not meaningful:
        meaningful = tokens
    if not meaningful and cwd:
        return clean_words(Path(cwd).name, max_words=max_words, max_chars=max_chars)
    return clean_words(" ".join(meaningful[:max_words]), max_words=max_words, max_chars=max_chars)


def _call_openai_compat(
    url: str,
    api_key: str,
    model: str,
    prompt: str,
    timeout: float = 6.0,
) -> str | None:
    if not url or not model:
        return None
    endpoint = url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 20,
            "temperature": 0.1,
        }
    ).encode("utf-8")
    import urllib.request

    req = urllib.request.Request(endpoint, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (data["choices"][0]["message"]["content"] or "").strip()


def _call_anthropic(api_key: str, model: str, prompt: str, timeout: float = 8.0) -> str | None:
    if not api_key or not model:
        return None
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 20,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    import urllib.request

    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    blocks = data.get("content") or []
    for block in blocks:
        if isinstance(block, dict) and block.get("text"):
            return str(block["text"]).strip()
    return None


def _which(name: str) -> str | None:
    import shutil  # deferred: shutil is slow to import on the hook path

    return shutil.which(name)


def _find_claude_bin() -> str | None:
    for candidate in (
        _which("claude"),
        str(Path.home() / ".local" / "bin" / "claude"),
        "/opt/homebrew/bin/claude",
        "/usr/local/bin/claude",
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _call_claude_cli(prompt: str, timeout: float = 25.0) -> str | None:
    claude = _find_claude_bin()
    if not claude:
        return None
    env = os.environ.copy()
    env["PANEMOG_CHILD"] = "1"
    env["CC_AUTO_RETITLE_CHILD"] = "1"
    env.pop("ZELLIJ_PANE_ID", None)
    env.pop("ZELLIJ_SESSION_NAME", None)
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        res = subprocess.run(
            [
                claude,
                "-p",
                "--model",
                "haiku",
                "--no-session-persistence",
                "--setting-sources",
                "",
                "--strict-mcp-config",
                "--tools",
                "",
                "--",
                prompt,
            ],
            cwd=tmpdir,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    if res.returncode != 0:
        return None
    return (res.stdout or "").strip() or None


def summarize_with_providers(
    cfg: dict[str, Any],
    prompt_text: str,
    existing_title: str,
    history: list[str],
    cwd: str,
    goal: str = "",
) -> tuple[str | None, str]:
    """Run configured summarizer providers in order. Returns (new_title, source)."""
    sum_cfg = cfg.get("summarizer", {})
    max_words = int(sum_cfg.get("max_words", 3))
    max_chars = int(sum_cfg.get("max_chars", 24))
    providers: list[str] = list(sum_cfg.get("providers") or ["heuristic"])

    has_existing = bool(existing_title)
    if has_existing:
        hist_text = "\n".join(f"- {h}" for h in history) or "(none)"
        ask = SHIFT_PROMPT.format(
            max_words=max_words,
            title=existing_title,
            history=hist_text,
            prompt=prompt_text,
            goal=goal or (history[0] if history else "(unknown)"),
        )
    else:
        cwd_name = Path(cwd).name if cwd else "workspace"
        ask = INITIAL_PROMPT.format(
            max_words=max_words,
            cwd_name=cwd_name,
            prompt=prompt_text,
        )

    for provider in providers:
        try:
            raw: str | None = None
            source = "llm"
            if provider == "custom":
                url = str(sum_cfg.get("custom_base_url", "")).strip()
                model = str(sum_cfg.get("custom_model", "")).strip()
                key_env = str(sum_cfg.get("custom_api_key_env", "")).strip()
                key = os.environ.get(key_env, "") if key_env else ""
                if url and model:
                    raw = _call_openai_compat(url, key, model, ask, timeout=8.0)
            elif provider == "openrouter":
                key = os.environ.get("OPENROUTER_API_KEY", "")
                if key:
                    raw = _call_openai_compat(
                        "https://openrouter.ai/api/v1/chat/completions",
                        key,
                        str(sum_cfg.get("openrouter_model", "google/gemini-2.5-flash-lite")),
                        ask,
                        timeout=6.0,
                    )
            elif provider == "ai_gateway":
                key = os.environ.get("AI_GATEWAY_API_KEY", "")
                if key:
                    raw = _call_openai_compat(
                        "https://ai-gateway.vercel.sh/v1/chat/completions",
                        key,
                        str(sum_cfg.get("ai_gateway_model", "anthropic/claude-haiku-4.5")),
                        ask,
                        timeout=8.0,
                    )
            elif provider == "openai":
                key = os.environ.get("OPENAI_API_KEY", "")
                if key:
                    raw = _call_openai_compat(
                        "https://api.openai.com/v1/chat/completions",
                        key,
                        str(sum_cfg.get("openai_model", "gpt-4o-mini")),
                        ask,
                        timeout=6.0,
                    )
            elif provider == "anthropic":
                key = os.environ.get("ANTHROPIC_API_KEY", "")
                if key:
                    raw = _call_anthropic(
                        key,
                        str(sum_cfg.get("anthropic_model", "claude-haiku-4-5")),
                        ask,
                        timeout=8.0,
                    )
            elif provider == "claude_cli":
                raw = _call_claude_cli(ask, timeout=25.0)
            elif provider == "heuristic":
                source = "heuristic"
                if has_existing:
                    return None, "heuristic"
                title = heuristic_title(prompt_text, cwd=cwd, max_words=max_words, max_chars=max_chars)
                return (title or None), source

            if raw:
                parsed = parse_summary_reply(
                    raw,
                    has_existing_title=has_existing,
                    max_words=max_words,
                    max_chars=max_chars,
                )
                return parsed, source
        except Exception as exc:
            log(f"summarizer {provider} failed: {exc!r}")
            continue

    return None, "none"


def run_worker(session: str, pane_id: str, config_override: str | None = None) -> None:
    """Background worker entry point: summarizes pending job and updates pane title."""
    state = load_pane_state(session, pane_id)
    job = state.get("job")
    try:
        if state.get("title_locked") or not isinstance(job, dict):
            return
        cfg = load_config(config_override)
        existing_title = str(job.get("title") or "")
        new_title, source = summarize_with_providers(
            cfg=cfg,
            prompt_text=str(job.get("prompt") or ""),
            existing_title=existing_title,
            history=list(job.get("history") or []),
            cwd=str(job.get("cwd") or ""),
            goal=str(job.get("goal") or ""),
        )
        if not new_title or new_title == existing_title:
            return

        fresh = load_pane_state(session, pane_id)
        if not fresh or fresh.get("session_id") != job.get("session_id"):
            return
        if fresh.get("title_locked"):
            return

        now = time.time()
        if existing_title:
            fresh["goal"] = str(job.get("prompt") or "")[:600]  # a genuinely new task starts here
        fresh["title"] = new_title
        fresh["title_source"] = source
        fresh["updated"] = now
        save_pane_state(session, pane_id, fresh)

        if not fresh.get("flash_token"):
            try:
                from panemog.retro_fx import animate_glitch_title

                animate_glitch_title(
                    session,
                    pane_id,
                    cfg,
                    agent_name=str(fresh.get("agent") or "claude"),
                    status=str(fresh.get("status") or "working"),
                    task_title=new_title,
                    stalled=is_stalled(cfg, fresh),
                    cwd=str(fresh.get("cwd") or ""),
                )
            except Exception:
                pass
            apply_pane_appearance(
                cfg=cfg,
                session=session,
                pane_id=pane_id,
                agent_name=str(fresh.get("agent") or "claude"),
                status=str(fresh.get("status") or "working"),
                task_title=new_title,
                stalled=is_stalled(cfg, fresh),
                cwd=str(fresh.get("cwd") or ""),
            )
        record_event(
            session,
            pane_id,
            str(fresh.get("agent") or "claude"),
            "title_set",
            title=new_title,
            cwd=str(fresh.get("cwd") or job.get("cwd") or ""),
            ts=now,
        )
        log(f"[{session}:{pane_id}] {fresh.get('agent')} title -> {new_title!r} ({source})")
    except Exception as exc:
        log(f"[{session}:{pane_id}] worker error: {exc!r}")
    finally:
        fresh = load_pane_state(session, pane_id)
        if fresh and (not isinstance(job, dict) or fresh.get("session_id") == job.get("session_id")):
            fresh.pop("busy", None)
            fresh["job"] = None
            try:
                save_pane_state(session, pane_id, fresh)
            except OSError:
                pass
