"""Idempotent Zellij UX & keybind installer for ``~/.config/zellij/config.kdl``."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

from panemog.layout import kdl_escape

BLOCK_START = "// >>> panemog >>>"
BLOCK_END = "// <<< panemog <<<"

_KEYBIND_SPECS: tuple[tuple[str, str | tuple[str, ...]], ...] = (
    ("Alt Shift n", "next"),
    ("Alt Shift f", "focus"),
    ("Alt Shift i", "inbox"),
    ("Alt Shift t", "top"),
    ("Alt Shift b", "balance"),
    ("Alt Shift a", "add"),
    ("Alt Shift x", "close"),
    ("Alt Shift m", "blast"),
    ("Alt Shift o", "route"),
    ("Alt Shift d", "diff"),
    ("Alt Shift r", ("redact", "toggle")),
    ("Alt Shift s", ("sound", "toggle")),
    ("Alt Shift g", ("pet", "game", "toggle")),
    ("Alt Shift e", ("eye", "off")),
    ("Alt Shift c", ("eye", "calibrate", "--if-active")),
    ("Alt Shift k", ("diverge", "prune")),
    ("Alt Shift y", ("diverge", "split")),
    ("Alt Shift w", ("diverge", "crown")),
    ("Alt Shift l", ("diverge", "pause")),
    ("Alt Shift v", ("diverge", "zoom-out")),
    ("Ctrl Shift k", ("diverge", "stop")),
)


def default_zellij_config_path(override: str | Path | None = None) -> Path:
    """Resolve Zellij's ``config.kdl`` path.

    Precedence: explicit ``override`` -> ``$ZELLIJ_CONFIG_FILE`` ->
    ``$ZELLIJ_CONFIG_DIR/config.kdl`` -> ``~/.config/zellij/config.kdl``.
    """
    if override is not None and str(override).strip():
        return Path(override).expanduser()
    env_file = os.environ.get("ZELLIJ_CONFIG_FILE", "").strip()
    if env_file:
        return Path(env_file).expanduser()
    env_dir = os.environ.get("ZELLIJ_CONFIG_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser() / "config.kdl"
    return Path.home() / ".config" / "zellij" / "config.kdl"


def render_zellij_block(
    panemog_bin: str,
    *,
    disable_hover: bool = True,
    keys: bool = True,
    enable_kitty_graphics: bool | None = None,
    eye_theme: bool | None = None,
    eye_theme_switch: bool | None = None,
) -> str:
    """Render the delimited panemog KDL configuration block."""
    eff_kitty = (disable_hover or keys) if enable_kitty_graphics is None else enable_kitty_graphics
    eff_theme = (disable_hover or keys) if eye_theme is None else eye_theme
    eff_switch = eff_theme if eye_theme_switch is None else eye_theme_switch
    if not disable_hover and not keys and not eff_kitty and not eff_theme:
        return ""

    lines: list[str] = [BLOCK_START]
    if disable_hover:
        lines.append("mouse_hover_effects false")
    if eff_kitty:
        lines.append("support_kitty_graphics_protocol true")
    if eff_theme:
        lines.extend(
            [
                "themes {",
                "    panemog_eye {",
                "        text_unselected {",
                "            base 15",
                "            background 0",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        text_selected {",
                "            base 15",
                "            background 8",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        ribbon_unselected {",
                "            base 0",
                "            background 7",
                "            emphasis_0 1",
                "            emphasis_1 15",
                "            emphasis_2 4",
                "            emphasis_3 5",
                "        }",
                "        ribbon_hover {",
                "            base 0",
                "            background 15",
                "            emphasis_0 1",
                "            emphasis_1 8",
                "            emphasis_2 4",
                "            emphasis_3 5",
                "        }",
                "        ribbon_selected {",
                "            base 0",
                "            background 255 62 181",
                "            emphasis_0 1",
                "            emphasis_1 9",
                "            emphasis_2 5",
                "            emphasis_3 4",
                "        }",
                "        table_title {",
                "            base 255 62 181",
                "            background 0",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        table_cell_unselected {",
                "            base 15",
                "            background 0",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        table_cell_selected {",
                "            base 15",
                "            background 8",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        list_unselected {",
                "            base 15",
                "            background 0",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        list_selected {",
                "            base 15",
                "            background 8",
                "            emphasis_0 9",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        frame_selected {",
                "            base 255 62 181",
                "            background 0",
                "            emphasis_0 255 62 181",
                "            emphasis_1 0 240 255",
                "            emphasis_2 255 120 200",
                "            emphasis_3 255 190 0",
                "        }",
                "        frame_highlight {",
                "            base 255 62 181",
                "            background 0",
                "            emphasis_0 5",
                "            emphasis_1 9",
                "            emphasis_2 9",
                "            emphasis_3 9",
                "        }",
                "        frame_unselected {",
                "            base 8",
                "            background 0",
                "            emphasis_0 8",
                "            emphasis_1 6",
                "            emphasis_2 2",
                "            emphasis_3 5",
                "        }",
                "        exit_code_success {",
                "            base 2",
                "            background 0",
                "            emphasis_0 6",
                "            emphasis_1 0",
                "            emphasis_2 5",
                "            emphasis_3 4",
                "        }",
                "        exit_code_error {",
                "            base 1",
                "            background 0",
                "            emphasis_0 3",
                "            emphasis_1 0",
                "            emphasis_2 0",
                "            emphasis_3 0",
                "        }",
                "        multiplayer_user_colors {",
                "            player_1 5",
                "            player_2 4",
                "            player_3 0",
                "            player_4 3",
                "            player_5 6",
                "            player_6 0",
                "            player_7 1",
                "            player_8 0",
                "            player_9 0",
                "            player_10 0",
                "        }",
                "    }",
                "}",
            ]
        )
        if eff_switch:
            lines.append('theme_dark "default"')
            lines.append('theme_light "panemog_eye"')
            lines.append('explicit_theme_hue "dark"')
    if keys:
        escaped_bin = kdl_escape(panemog_bin or "mog")
        lines.append("keybinds {")
        lines.append('    shared_except "locked" {')
        for key, subcmd in _KEYBIND_SPECS:
            args_tuple = (subcmd,) if isinstance(subcmd, str) else subcmd
            args_str = " ".join(f'"{kdl_escape(part)}"' for part in args_tuple)
            lines.append(
                f'        bind "{key}" {{ Run "{escaped_bin}" {args_str} '
                "{ floating true; close_on_exit true; }; }"
            )
        lines.append("    }")
        lines.append("}")
    lines.append(BLOCK_END)
    return "\n".join(lines) + "\n"


def _strip_managed_block(content: str) -> tuple[str, bool]:
    """Remove any ``BLOCK_START ... BLOCK_END`` sections, returning ``(cleaned, removed)``."""
    lines = content.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    start_idx: int | None = None

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if start_idx is None:
            if stripped == BLOCK_START:
                start_idx = idx
        elif stripped == BLOCK_END:
            spans.append((start_idx, idx))
            start_idx = None

    if not spans:
        return content, False

    result = list(lines)
    for start, end in reversed(spans):
        before = result[:start]
        after = result[end + 1 :]
        if not before:
            while after and not after[0].strip():
                after.pop(0)
        elif not after:
            while before and not before[-1].strip():
                before.pop()
        elif before[-1].strip() == "" and after[0].strip() == "":
            after.pop(0)
        result = before + after

    cleaned = "".join(result)
    if cleaned and not cleaned.endswith("\n"):
        cleaned += "\n"
    return cleaned, True


def _strip_kdl_comments_and_strings(text: str) -> str:
    """Strip KDL ``//`` and nested ``/* ... */`` comments and blank string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    comment_depth = 0
    in_string = False

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if comment_depth > 0:
            if ch == "/" and nxt == "*":
                comment_depth += 1
                i += 2
            elif ch == "*" and nxt == "/":
                comment_depth -= 1
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == '"':
                in_string = False
                out.append('"')
                i += 1
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
            continue

        if ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            comment_depth = 1
            i += 2
            continue
        if ch == '"':
            in_string = True
            out.append('"')
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _has_uncommented_mouse_hover_false(text: str) -> bool:
    """Return True if KDL ``text`` already sets ``mouse_hover_effects false``."""
    return _has_kdl_statement(text, r"^mouse_hover_effects\s+false(?:\s|$)")


def _has_kitty_graphics_setting(text: str) -> bool:
    """Return True if KDL ``text`` already sets ``support_kitty_graphics_protocol``."""
    return _has_kdl_statement(text, r"^support_kitty_graphics_protocol\s+(?:true|false)(?:\s|$)")


def _has_theme_setting(text: str) -> bool:
    """Return True if KDL ``text`` already configures a custom ``theme`` or ``theme_light``."""
    return _has_kdl_statement(text, r"^(?:theme|theme_light)\s+")


def _has_kdl_statement(text: str, pattern: str) -> bool:
    cleaned = _strip_kdl_comments_and_strings(text)
    skip_next = False
    for raw_line in cleaned.splitlines():
        for part in raw_line.split(";"):
            stmt = part.strip()
            if not stmt:
                continue
            if stmt == "/-":
                skip_next = True
                continue
            if stmt.startswith("/-"):
                skip_next = False
                continue
            if skip_next:
                skip_next = False
                continue
            if re.match(pattern, stmt):
                return True
    return False


def _atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    """Atomically write UTF-8 text to ``path`` via a same-directory temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_path, mode if mode is not None else 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def install_zellij_config(
    panemog_bin: str,
    *,
    config_file: str | Path | None = None,
    disable_hover: bool = True,
    keys: bool = True,
    dry_run: bool = False,
) -> tuple[Path, str]:
    """Idempotently install the panemog block into Zellij's ``config.kdl``.

    Returns ``(target_path, rendered_block)``.
    """
    target = default_zellij_config_path(config_file)
    existed = target.is_file()
    existing = target.read_text(encoding="utf-8") if existed else ""
    existing_mode = stat.S_IMODE(target.stat().st_mode) if existed else None

    base_text, _ = _strip_managed_block(existing)
    emit_hover = disable_hover and not _has_uncommented_mouse_hover_false(base_text)
    emit_kitty = (emit_hover or keys) and not _has_kitty_graphics_setting(base_text)
    emit_theme = bool(emit_hover or keys)
    emit_theme_switch = emit_theme and not _has_theme_setting(base_text)
    rendered_block = render_zellij_block(
        panemog_bin,
        disable_hover=emit_hover,
        keys=keys,
        enable_kitty_graphics=emit_kitty,
        eye_theme=emit_theme,
        eye_theme_switch=emit_theme_switch,
    )

    if rendered_block:
        if base_text.strip():
            updated = base_text.rstrip("\n") + "\n\n" + rendered_block
        else:
            updated = rendered_block
    else:
        updated = base_text

    if not dry_run and (existed or updated):
        if existed:
            backup = target.with_name(f"{target.name}.bak-panemog")
            if updated != existing or not backup.exists():
                shutil.copy2(target, backup)
        if not existed or updated != existing:
            _atomic_write_text(target, updated, mode=existing_mode)

    return target, rendered_block


def uninstall_zellij_config(
    *,
    config_file: str | Path | None = None,
    dry_run: bool = False,
) -> tuple[Path | None, bool]:
    """Remove the managed panemog block from Zellij's ``config.kdl``.

    Returns ``(target_path_or_none, removed)``.
    """
    target = default_zellij_config_path(config_file)
    if not target.is_file():
        return None, False

    existing = target.read_text(encoding="utf-8")
    cleaned, removed = _strip_managed_block(existing)
    if removed and not dry_run:
        existing_mode = stat.S_IMODE(target.stat().st_mode)
        _atomic_write_text(target, cleaned, mode=existing_mode)
    return target, removed


def cmd_setup_zellij(args: Any, *, panemog_bin: str) -> int:
    """CLI handler for ``mog setup-zellij``."""
    config_file = getattr(args, "config_file", None)
    no_keys = bool(getattr(args, "no_keys", False))
    keep_hover = bool(getattr(args, "keep_hover", False))
    dry_run = bool(getattr(args, "dry_run", False))
    uninstall = bool(getattr(args, "uninstall", False))

    if uninstall:
        target, removed = uninstall_zellij_config(
            config_file=config_file,
            dry_run=dry_run,
        )
        if target is None:
            resolved = default_zellij_config_path(config_file)
            print(f"No Zellij config found at {resolved}")
            return 0
        if not removed:
            print(f"No panemog block found in {target}")
            return 0
        prefix = "[dry-run] Would remove" if dry_run else "Removed"
        print(f"{prefix} panemog block from {target}")
        return 0

    target, block = install_zellij_config(
        panemog_bin,
        config_file=config_file,
        disable_hover=not keep_hover,
        keys=not no_keys,
        dry_run=dry_run,
    )
    if dry_run:
        if block:
            sys.stdout.write(block)
        else:
            print(f"[dry-run] Nothing to add to {target}")
        return 0

    if block:
        print(f"Configured Zellij -> {target}")
    else:
        print(f"Zellij config already covers requested settings -> {target}")
    return 0
