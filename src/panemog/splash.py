"""Fullscreen animated ponysay intro splash ("welcome to panemog. i love you.").

Rendered in-process by the bundled pure-Python renderer in ``panemog.ponysay``.
"""

from __future__ import annotations

import argparse
import os
import random
import re
import select
import shutil
import sys
import termios
import time
import tty
from pathlib import Path
from typing import Any, Callable, TextIO

from panemog import ponysay
from panemog.config import load_config
from panemog.state import state_dir

FPS = 24
DEFAULT_DURATION = 1.6
SKIP_HINT = "press any key"
PONYSAY_MESSAGE = "welcome to panemog. i love you."
PONYSAY_REPO_URL = "https://github.com/jcpsimmons/ponysay-rust"

_ANSI_ESC_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_TOKEN_RE = re.compile(r"(\x1b\[[0-9;?]*[ -/]*[@-~])")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESC_RE.sub("", text)


def _trim_ansi_trailing_spaces(line: str) -> str:
    parts = [p for p in _ANSI_TOKEN_RE.split(line.rstrip("\r\n")) if p]
    while parts:
        tail = parts[-1]
        if _ANSI_ESC_RE.fullmatch(tail):
            parts.pop()
            continue
        stripped = tail.rstrip(" ")
        if stripped:
            parts[-1] = stripped
            break
        parts.pop()
    return "".join(parts)


def _trim_ansi_leading_spaces(line: str, count: int) -> str:
    if count <= 0:
        return line
    rem = count
    out: list[str] = []
    for part in _ANSI_TOKEN_RE.split(line):
        if not part:
            continue
        if _ANSI_ESC_RE.fullmatch(part) or rem == 0:
            out.append(part)
            continue
        i = 0
        while i < len(part) and rem > 0 and part[i] == " ":
            i += 1
            rem -= 1
        if i < len(part):
            out.append(part[i:])
    return "".join(out)


def _truncate_ansi_visible(line: str, max_cols: int) -> str:
    if max_cols <= 0:
        return ""
    vis = 0
    out: list[str] = []
    has_ansi = False
    for part in _ANSI_TOKEN_RE.split(line):
        if not part:
            continue
        if _ANSI_ESC_RE.fullmatch(part):
            out.append(part)
            has_ansi = True
            continue
        take = max(0, min(len(part), max_cols - vis))
        if take > 0:
            out.append(part[:take])
            vis += take
        if vis >= max_cols:
            break
    joined = "".join(out)
    return f"{joined}\x1b[0m" if has_ansi else joined


def check_ponysay_bundle() -> tuple[str, str]:
    """Verify the bundled ponysay renderer and artwork load and render.

    Returns ``(source, detail)``; raises ``RuntimeError`` if the vendored
    assets are missing or broken (e.g. a wheel built without package data).
    """
    try:
        names = ponysay.list_ponies()
        if not names:
            raise RuntimeError("no pony artwork found")
        ponysay.render(PONYSAY_MESSAGE, pony="twilight", color=False)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RuntimeError(f"bundled ponysay assets are unusable: {exc}") from exc
    return "bundled", f"bundled, {len(names)} ponies"


_FIT_ATTEMPTS = 12


def _capture_ponysay(
    message: str = PONYSAY_MESSAGE,
    *,
    use_color: bool = True,
    max_cols: int | None = None,
    max_rows: int | None = None,
    pony: str | None = None,
    rng: random.Random | None = None,
) -> list[str]:
    # A random pony taller than the terminal would get clipped, and the
    # balloon (often below the pony) with it. Re-draw a few times for one that
    # fits; otherwise keep the shortest draw.
    attempts = 1 if pony is not None or not max_rows or max_rows <= 0 else _FIT_ATTEMPTS
    trimmed: list[str] = []
    for _ in range(attempts):
        try:
            raw = ponysay.render(message, pony=pony, color=use_color, rng=rng)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"ponysay render failed: {exc}") from exc
        lines = [_trim_ansi_trailing_spaces(ln) for ln in raw.splitlines()]
        while lines and not _strip_ansi(lines[0]).strip():
            lines.pop(0)
        while lines and not _strip_ansi(lines[-1]).strip():
            lines.pop()
        if lines and (not trimmed or len(lines) < len(trimmed)):
            trimmed = lines
        if trimmed and (not max_rows or max_rows <= 0 or len(trimmed) <= max_rows):
            break
    if not trimmed:
        raise RuntimeError("ponysay produced empty output")

    indents = [
        len(vis) - len(vis.lstrip(" "))
        for ln in trimmed
        for vis in (_strip_ansi(ln),)
        if vis.strip()
    ]
    min_indent = min(indents) if indents else 0
    if min_indent > 0:
        trimmed = [_trim_ansi_leading_spaces(ln, min_indent) for ln in trimmed]

    if max_rows is not None and max_rows > 0 and len(trimmed) > max_rows:
        # Keep the message visible: slide the window to the balloon if the
        # top max_rows lines would cut it off.
        start = 0
        needle = message.split()[0] if message.split() else ""
        hits = [i for i, ln in enumerate(trimmed) if needle and needle in _strip_ansi(ln)]
        if hits and hits[-1] >= max_rows:
            start = min(len(trimmed) - max_rows, max(0, hits[0] - 2))
        trimmed = trimmed[start : start + max_rows]

    out: list[str] = []
    for ln in trimmed:
        if max_cols is not None and max_cols > 0 and len(_strip_ansi(ln)) > max_cols:
            ln = _truncate_ansi_visible(ln, max_cols)
        elif use_color and "\x1b[" in ln and not ln.endswith("\x1b[0m"):
            ln = f"{ln}\x1b[0m"
        out.append(ln)
    return out


def splash_seen_path() -> Path:
    """Return sentinel file path used when `grid.splash == "first_run"`."""
    return state_dir() / "splash_seen"


def should_play_splash(
    cfg: dict[str, Any],
    *,
    is_new_session: bool,
    no_splash: bool = False,
    is_tty: bool | None = None,
) -> bool:
    """Determine whether the intro splash should play for this launch."""
    if no_splash or os.environ.get("PANEMOG_NO_SPLASH") == "1":
        return False
    tty_ok = (sys.stdout.isatty() and sys.stdin.isatty()) if is_tty is None else is_tty
    if not tty_ok:
        return False

    raw_mode = cfg.get("grid", {}).get("splash", "new_session")
    if raw_mode is False:
        return False
    if raw_mode is True:
        mode = "always"
    else:
        mode = str(raw_mode or "new_session").strip().lower()

    if mode in ("off", "false", "0", "none"):
        return False
    if mode == "always":
        return True
    if mode == "first_run":
        return not splash_seen_path().exists()
    # Default: "new_session"
    return bool(is_new_session)


def _mark_splash_seen() -> None:
    try:
        p = splash_seen_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{time.time():.0f}\n", encoding="utf-8")
    except OSError:
        pass


def _default_key_ready(stdin_fd: int) -> bool:
    try:
        r, _, _ = select.select([stdin_fd], [], [], 0.0)
        if r:
            try:
                os.read(stdin_fd, 64)
            except OSError:
                pass
            return True
    except (OSError, ValueError):
        pass
    return False


def play_splash(
    cfg: dict[str, Any] | None = None,
    *,
    duration: float | None = None,
    static: bool = False,
    use_color: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
    key_ready_fn: Callable[[], bool] | None = None,
    stream: TextIO | None = None,
    size: tuple[int, int] | None = None,
    pony: str | None = None,
) -> bool:
    """Play (or statically print) the fullscreen animated ponysay intro splash."""
    out = stream if stream is not None else sys.stdout
    grid_cfg = (cfg or {}).get("grid", {})
    dur = (
        float(duration)
        if duration is not None
        else float(grid_cfg.get("splash_duration", DEFAULT_DURATION))
    )
    dur = max(0.1, dur)

    if size is not None:
        cols, rows = size
    else:
        tsize = shutil.get_terminal_size((100, 32))
        cols, rows = tsize.columns, tsize.lines

    pony_lines = _capture_ponysay(
        PONYSAY_MESSAGE,
        use_color=use_color,
        max_cols=max(20, cols),
        max_rows=max(8, rows - (2 if not static else 0)),
        pony=pony,
    )

    block_w = max((len(_strip_ansi(ln)) for ln in pony_lines), default=0)
    left_pad = max(0, (cols - block_w) // 2)
    prefix = " " * left_pad
    display_lines = [f"{prefix}{ln}" for ln in pony_lines]
    if not static and len(display_lines) + 2 <= rows:
        hint_pad = max(0, (cols - len(SKIP_HINT)) // 2)
        hint_str = (
            f"\x1b[38;2;120;135;165m{SKIP_HINT}\x1b[0m"
            if use_color
            else SKIP_HINT
        )
        display_lines.extend(["", f"{' ' * hint_pad}{hint_str}"])

    if static:
        out.write("\n".join(display_lines) + "\n")
        out.flush()
        if str(grid_cfg.get("splash", "")).strip().lower() == "first_run":
            _mark_splash_seen()
        return True

    total_frames = max(6, int(round(dur * FPS)))
    frame_delay = dur / total_frames

    stdin_fd: int | None = None
    orig_termios = None
    if key_ready_fn is None and sys.stdin.isatty():
        try:
            stdin_fd = sys.stdin.fileno()
            orig_termios = termios.tcgetattr(stdin_fd)
            tty.setcbreak(stdin_fd)
        except (OSError, termios.error):
            orig_termios = None
            stdin_fd = None

    top_pad = max(0, (rows - len(display_lines)) // 2)
    try:
        out.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        try:
            from panemog.atari_sfx import play_cue

            play_cue("boot", cfg)
        except Exception:
            pass
        out.flush()

        total_lines = len(display_lines)
        for idx in range(total_frames):
            if key_ready_fn is not None:
                if key_ready_fn():
                    break
            elif stdin_fd is not None and _default_key_ready(stdin_fd):
                break

            progress = 1.0 if total_frames <= 1 else idx / (total_frames - 1)
            reveal_n = max(1, min(total_lines, int(round(total_lines * min(1.0, progress / 0.40)))))
            frame_rows = ([""] * top_pad) + display_lines[:reveal_n]
            cleared = "\x1b[K\n".join(frame_rows) + "\x1b[K\x1b[J"
            out.write(f"\x1b[H{cleared}")
            out.flush()

            if idx < total_frames - 1:
                sleep_fn(frame_delay)
    except KeyboardInterrupt:
        pass
    finally:
        if orig_termios is not None and stdin_fd is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, orig_termios)
            except (OSError, termios.error):
                pass
        try:
            out.write("\x1b[0m\x1b[?25h\x1b[?1049l")
            out.flush()
        except OSError:
            pass
        if str(grid_cfg.get("splash", "")).strip().lower() == "first_run":
            _mark_splash_seen()

    return True


def cmd_splash(args: argparse.Namespace) -> int:
    """CLI handler for `mog splash`."""
    cfg = load_config(getattr(args, "config", None))
    duration = getattr(args, "duration", None)
    static = bool(getattr(args, "static", False))
    use_color = not bool(getattr(args, "no_color", False))
    try:
        play_splash(cfg, duration=duration, static=static, use_color=use_color)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
