"""Atari 2600 Cartridge shareable PNG & ANSI Flex Card (`mog cart`).

Pure Python 3.11+ standard library implementation (zero Pillow/PIL deps):
- Built-in RFC 2083 PNG decoder (`decode_png_rgba`) and encoder (`encode_png_rgba`)
- Crisp 5x7 pixel bitmap font (`_FONT_5X7`) scaled smoothly at 1x-5x
- 680x860 Atari-2600-shaped Synthworld cartridge compositor with real Gigachad portrait
- Colorful terminal half-block ANSI flex card + Kitty / OSC 1337 inline image support
"""

from __future__ import annotations

import argparse
import base64
import functools
import importlib.resources
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from panemog.config import get_agent_config, load_config
from panemog.layout import parse_terminal_command
from panemog.peek import _build_state_map
from panemog.redact import is_redacted, redact_text, redact_title
from panemog.state import list_pane_states, normalize_pane_id, state_dir
from panemog.timing import format_elapsed, is_stalled, status_age_seconds
from panemog.zellij import is_grid_pane, list_panes

try:
    from panemog.history import read_history, summarize_history
except Exception:  # pragma: no cover - optional fallback
    read_history = None  # type: ignore[assignment]
    summarize_history = None  # type: ignore[assignment]

try:
    from panemog.terminals import detect_terminal, encode_kitty_image
except Exception:  # pragma: no cover - optional fallback
    detect_terminal = None  # type: ignore[assignment]
    encode_kitty_image = None  # type: ignore[assignment]

__all__ = [
    "CARTRIDGE_HEIGHT",
    "CARTRIDGE_WIDTH",
    "FOOTER_TAG",
    "LABEL_HEIGHT",
    "LABEL_WIDTH",
    "_FONT_5X7",
    "collect_cartridge_stats",
    "cmd_cart",
    "configure_cart_parser",
    "decode_png_rgba",
    "encode_png_rgba",
    "render_cartridge_ansi",
    "render_cartridge_png",
]

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CARTRIDGE_WIDTH = 680
CARTRIDGE_HEIGHT = 860
LABEL_WIDTH = 616
LABEL_HEIGHT = 680
FOOTER_TAG = "SYNTHWORLD EDITION // panemog.pdl.wtf"

_ADAM7_PASSES: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)

_COLOR_CHANNELS: dict[int, int] = {
    0: 1,  # Grayscale
    2: 3,  # RGB
    3: 1,  # Indexed palette
    4: 2,  # Grayscale + Alpha
    6: 4,  # RGBA
}

_VALID_BIT_DEPTHS: dict[int, frozenset[int]] = {
    0: frozenset({1, 2, 4, 8, 16}),
    2: frozenset({8, 16}),
    3: frozenset({1, 2, 4, 8}),
    4: frozenset({8, 16}),
    6: frozenset({8, 16}),
}

_STATUS_PRIORITY: dict[str, int] = {
    "waiting": 0,
    "working": 1,
    "idle": 2,
    "fresh": 3,
}

_STATUS_COLORS: dict[str, tuple[int, int, int]] = {
    "waiting": (255, 216, 102),
    "working": (57, 255, 136),
    "idle": (51, 243, 255),
    "fresh": (146, 158, 184),
}

_INLINE_IMAGE_TERMS = frozenset({"WezTerm", "iTerm.app", "Hyper", "mintty"})

# Crisp 5x7 pixel bitmap font covering A-Z, a-z, 0-9, and punctuation.
_FONT_5X7: dict[str, tuple[str, ...]] = {
    " ": (".....", ".....", ".....", ".....", ".....", ".....", "....."),
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".####", "#....", "#....", "#....", "#....", "#....", ".####"),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".####", "#....", "#....", "#..##", "#...#", "#...#", ".####"),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": (".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "J": ("..###", "...#.", "...#.", "...#.", "#..#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "a": (".....", ".....", ".###.", "....#", ".####", "#...#", ".####"),
    "b": ("#....", "#....", "####.", "#...#", "#...#", "#...#", "####."),
    "c": (".....", ".....", ".####", "#....", "#....", "#....", ".####"),
    "d": ("....#", "....#", ".####", "#...#", "#...#", "#...#", ".####"),
    "e": (".....", ".....", ".###.", "#...#", "#####", "#....", ".####"),
    "f": ("..##.", ".#..#", ".#...", "###..", ".#...", ".#...", ".#..."),
    "g": (".....", ".....", ".####", "#...#", ".####", "....#", ".###."),
    "h": ("#....", "#....", "####.", "#...#", "#...#", "#...#", "#...#"),
    "i": ("..#..", ".....", ".##..", "..#..", "..#..", "..#..", ".###."),
    "j": ("..#..", ".....", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "k": ("#....", "#....", "#..#.", "#.#..", "##...", "#.#..", "#..#."),
    "l": (".##..", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "m": (".....", ".....", "##.#.", "#.#.#", "#.#.#", "#.#.#", "#...#"),
    "n": (".....", ".....", "####.", "#...#", "#...#", "#...#", "#...#"),
    "o": (".....", ".....", ".###.", "#...#", "#...#", "#...#", ".###."),
    "p": (".....", ".....", "####.", "#...#", "#...#", "####.", "#...."),
    "q": (".....", ".....", ".####", "#...#", "#...#", ".####", "....#"),
    "r": (".....", ".....", "#.###", "##...", "#....", "#....", "#...."),
    "s": (".....", ".....", ".####", "#....", ".###.", "....#", "####."),
    "t": (".#...", ".#...", "####.", ".#...", ".#...", ".#..#", "..##."),
    "u": (".....", ".....", "#...#", "#...#", "#...#", "#..##", ".##.#"),
    "v": (".....", ".....", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "w": (".....", ".....", "#...#", "#...#", "#.#.#", "#.#.#", ".#.#."),
    "x": (".....", ".....", "#...#", ".#.#.", "..#..", ".#.#.", "#...#"),
    "y": (".....", ".....", "#...#", "#...#", ".####", "....#", ".###."),
    "z": (".....", ".....", "#####", "...#.", "..#..", ".#...", "#####"),
    "0": (".###.", "#..##", "#.#.#", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####"),
    "3": ("####.", "....#", "....#", ".###.", "....#", "....#", "####."),
    "4": ("#...#", "#...#", "#...#", "#####", "....#", "....#", "....#"),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": (".###.", "#....", "#....", "####.", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."),
    ":": (".....", "..#..", "..#..", ".....", "..#..", "..#..", "....."),
    "/": ("....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."),
    ".": (".....", ".....", ".....", ".....", ".....", "..##.", "..##."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    "+": (".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    "!": ("..#..", "..#..", "..#..", "..#..", "..#..", ".....", "..#.."),
    "%": ("##..#", "##.#.", "..#..", ".#...", "#.##.", "#..##", "....."),
    "#": (".#.#.", ".#.#.", "#####", ".#.#.", "#####", ".#.#.", ".#.#."),
    "@": (".###.", "#...#", "#.###", "#.#.#", "#.###", "#....", ".###."),
    "(": ("...#.", "..#..", ".#...", ".#...", ".#...", "..#..", "...#."),
    ")": (".#...", "..#..", "...#.", "...#.", "...#.", "..#..", ".#..."),
    "|": ("..#..", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "*": (".....", "#.#.#", ".###.", "#####", ".###.", "#.#.#", "....."),
    "_": (".....", ".....", ".....", ".....", ".....", ".....", "#####"),
    ",": (".....", ".....", ".....", ".....", ".....", "..#..", ".#..."),
    ";": (".....", "..#..", "..#..", ".....", "..#..", "..#..", ".#..."),
    "?": (".###.", "#...#", "....#", "..##.", "..#..", ".....", "..#.."),
    "'": ("..#..", "..#..", ".#...", ".....", ".....", ".....", "....."),
    '"': (".#.#.", ".#.#.", ".....", ".....", ".....", ".....", "....."),
    "[": (".###.", ".#...", ".#...", ".#...", ".#...", ".#...", ".###."),
    "]": (".###.", "...#.", "...#.", "...#.", "...#.", "...#.", ".###."),
    "=": (".....", ".....", "#####", ".....", "#####", ".....", "....."),
    "<": ("....#", "..##.", "##...", "##...", "..##.", "....#", "....."),
    ">": ("#....", ".##..", "...##", "...##", ".##..", "#....", "....."),
    "&": (".##..", "#..#.", "#.#..", ".#...", "#.#.#", "#..#.", ".##.#"),
    "~": (".....", ".....", ".#.#.", "#.#.#", ".....", ".....", "....."),
    "^": ("..#..", ".#.#.", "#...#", ".....", ".....", ".....", "....."),
    "\\": ("#....", ".#...", ".#...", "..#..", "...#.", "...#.", "....#"),
    "·": (".....", ".....", ".....", "..#..", ".....", ".....", "....."),
}

_GLYPH_OFFSETS: dict[str, tuple[tuple[int, int], ...]] = {
    ch: tuple(
        (dx, dy)
        for dy, row in enumerate(rows)
        for dx, px in enumerate(row)
        if px == "#"
    )
    for ch, rows in _FONT_5X7.items()
}

_CHAR_FALLBACKS: dict[str, str] = {
    "·": "·",
    "—": "-",
    "–": "-",
    "•": "·",
    "●": "*",
    "○": "o",
    "✓": "+",
    "✔": "+",
    "⏳": "!",
    "❄": "*",
    "…": ".",
    "\t": " ",
    "\n": " ",
    "\r": " ",
}


def _paeth_predictor(a: int, b: int, c: int) -> int:
    """RFC 2083 PNG Paeth filter predictor."""
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_scanlines(
    raw: memoryview,
    offset: int,
    width: int,
    height: int,
    bpp: int,
    row_bytes: int,
) -> tuple[bytearray, int]:
    """Reconstruct ``height`` filtered PNG scanlines starting at ``offset``."""
    needed = height * (row_bytes + 1)
    if offset + needed > len(raw):
        raise ValueError("Truncated PNG image data")

    out = bytearray(height * row_bytes)
    prev = bytearray(row_bytes)
    pos = offset

    for y in range(height):
        ftype = raw[pos]
        pos += 1
        row = bytearray(raw[pos : pos + row_bytes])
        pos += row_bytes

        if ftype == 0:
            pass
        elif ftype == 1:
            for i in range(bpp, row_bytes):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(row_bytes):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(row_bytes):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(row_bytes):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth_predictor(a, b, c)) & 0xFF
        else:
            raise ValueError(f"Unsupported PNG scanline filter type: {ftype}")

        out[y * row_bytes : (y + 1) * row_bytes] = row
        prev = row

    return out, pos


def _unpack_subbyte_samples(
    row: bytes | bytearray | memoryview,
    width: int,
    bit_depth: int,
) -> list[int]:
    """Unpack 1-, 2-, or 4-bit PNG samples from a single scanline."""
    samples: list[int] = []
    mask = (1 << bit_depth) - 1
    per_byte = 8 // bit_depth
    for byte_val in row:
        for shift_idx in range(per_byte - 1, -1, -1):
            if len(samples) >= width:
                return samples
            samples.append((byte_val >> (shift_idx * bit_depth)) & mask)
    return samples


def _decode_scanline_to_rgba_pixels(
    scanlines: bytearray,
    width: int,
    height: int,
    *,
    color_type: int,
    bit_depth: int,
    row_bytes: int,
    palette: bytes,
    trns: bytes,
) -> bytearray:
    """Convert unfiltered PNG scanline samples into packed 8-bit RGBA bytes."""
    out = bytearray(width * height * 4)

    gray_key: int | None = None
    rgb_key: tuple[int, int, int] | None = None
    if color_type == 0 and len(trns) >= 2:
        raw_k = struct.unpack(">H", trns[:2])[0]
        gray_key = raw_k >> 8 if bit_depth == 16 else raw_k
    elif color_type == 2 and len(trns) >= 6:
        rk, gk, bk = struct.unpack(">HHH", trns[:6])
        if bit_depth == 16:
            rgb_key = (rk >> 8, gk >> 8, bk >> 8)
        else:
            rgb_key = (rk, gk, bk)

    if color_type == 6 and bit_depth == 8:
        out[:] = scanlines
        return out

    if color_type == 4 and bit_depth == 8:
        for idx in range(width * height):
            lum = scanlines[idx * 2]
            alpha = scanlines[idx * 2 + 1]
            o = idx * 4
            out[o] = lum
            out[o + 1] = lum
            out[o + 2] = lum
            out[o + 3] = alpha
        return out

    if color_type == 2 and bit_depth == 8:
        for idx in range(width * height):
            s = idx * 3
            r = scanlines[s]
            g = scanlines[s + 1]
            b = scanlines[s + 2]
            o = idx * 4
            out[o] = r
            out[o + 1] = g
            out[o + 2] = b
            out[o + 3] = 0 if rgb_key == (r, g, b) else 255
        return out

    if color_type == 6 and bit_depth == 16:
        for idx in range(width * height):
            s = idx * 8
            o = idx * 4
            out[o] = scanlines[s]
            out[o + 1] = scanlines[s + 2]
            out[o + 2] = scanlines[s + 4]
            out[o + 3] = scanlines[s + 6]
        return out

    if color_type == 4 and bit_depth == 16:
        for idx in range(width * height):
            s = idx * 4
            lum = scanlines[s]
            o = idx * 4
            out[o] = lum
            out[o + 1] = lum
            out[o + 2] = lum
            out[o + 3] = scanlines[s + 2]
        return out

    if color_type == 2 and bit_depth == 16:
        for idx in range(width * height):
            s = idx * 6
            r = scanlines[s]
            g = scanlines[s + 2]
            b = scanlines[s + 4]
            o = idx * 4
            out[o] = r
            out[o + 1] = g
            out[o + 2] = b
            out[o + 3] = 0 if rgb_key == (r, g, b) else 255
        return out

    if color_type == 0:
        if bit_depth == 16:
            for idx in range(width * height):
                lum = scanlines[idx * 2]
                o = idx * 4
                out[o] = lum
                out[o + 1] = lum
                out[o + 2] = lum
                out[o + 3] = 0 if gray_key == lum else 255
            return out
        if bit_depth == 8:
            for idx in range(width * height):
                lum = scanlines[idx]
                o = idx * 4
                out[o] = lum
                out[o + 1] = lum
                out[o + 2] = lum
                out[o + 3] = 0 if gray_key == lum else 255
            return out
        max_val = (1 << bit_depth) - 1
        mv = memoryview(scanlines)
        for y in range(height):
            samples = _unpack_subbyte_samples(
                mv[y * row_bytes : (y + 1) * row_bytes], width, bit_depth
            )
            for x, sample in enumerate(samples):
                lum = (sample * 255) // max_val
                o = (y * width + x) * 4
                out[o] = lum
                out[o + 1] = lum
                out[o + 2] = lum
                out[o + 3] = 0 if gray_key == sample else 255
        return out

    if color_type == 3:
        if not palette or len(palette) % 3 != 0:
            raise ValueError("Indexed PNG missing valid PLTE chunk")
        num_entries = len(palette) // 3
        mv = memoryview(scanlines)
        for y in range(height):
            if bit_depth == 8:
                indices = list(mv[y * row_bytes : (y + 1) * row_bytes][:width])
            else:
                indices = _unpack_subbyte_samples(
                    mv[y * row_bytes : (y + 1) * row_bytes], width, bit_depth
                )
            for x, idx_val in enumerate(indices):
                if idx_val >= num_entries:
                    raise ValueError(f"Palette index {idx_val} out of range")
                p = idx_val * 3
                o = (y * width + x) * 4
                out[o] = palette[p]
                out[o + 1] = palette[p + 1]
                out[o + 2] = palette[p + 2]
                out[o + 3] = trns[idx_val] if idx_val < len(trns) else 255
        return out

    raise ValueError(f"Unsupported PNG color_type={color_type}, bit_depth={bit_depth}")


def decode_png_rgba(data: bytes) -> tuple[int, int, bytes]:
    """Decode a PNG byte stream into ``(width, height, rgba_bytes)`` using stdlib only.

    Supports color types 0 (G), 2 (RGB), 3 (PLTE), 4 (YA / grayscale+alpha), and
    6 (RGBA), bit depths 1/2/4/8/16, all 5 PNG scanline filters (0..4), and
    standard or Adam7-interlaced streams.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ValueError("PNG data must be bytes-like")
    buf = memoryview(data)
    if len(buf) < 8 or bytes(buf[:8]) != PNG_SIGNATURE:
        raise ValueError("Invalid PNG signature")

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    saw_ihdr = False
    saw_iend = False
    palette = b""
    trns = b""
    idat_chunks: list[bytes] = []

    while pos < len(buf):
        if pos + 12 > len(buf):
            raise ValueError("Truncated PNG chunk header")
        length, ctype = struct.unpack(">I4s", buf[pos : pos + 8])
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > len(buf):
            raise ValueError(f"Truncated PNG chunk {ctype!r}")
        chunk_data = bytes(buf[data_start:data_end])
        expected_crc = struct.unpack(">I", buf[data_end : data_end + 4])[0]
        actual_crc = zlib.crc32(ctype + chunk_data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ValueError(f"PNG CRC mismatch in chunk {ctype!r}")
        pos = data_end + 4

        if not saw_ihdr:
            if ctype != b"IHDR" or length != 13:
                raise ValueError("First PNG chunk must be a 13-byte IHDR")
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
            if width <= 0 or height <= 0:
                raise ValueError(f"Invalid PNG dimensions: {width}x{height}")
            if color_type not in _VALID_BIT_DEPTHS or bit_depth not in _VALID_BIT_DEPTHS[color_type]:
                raise ValueError(
                    f"Unsupported PNG format: color_type={color_type}, bit_depth={bit_depth}"
                )
            if comp != 0 or flt != 0 or interlace not in (0, 1):
                raise ValueError("Unsupported PNG compression/filter/interlace mode")
            saw_ihdr = True
            continue

        if ctype == b"PLTE":
            palette = chunk_data
        elif ctype == b"tRNS":
            trns = chunk_data
        elif ctype == b"IDAT":
            idat_chunks.append(chunk_data)
        elif ctype == b"IEND":
            saw_iend = True
            break

    if not saw_ihdr or not saw_iend or not idat_chunks:
        raise ValueError("Incomplete PNG stream")

    try:
        raw = zlib.decompress(b"".join(idat_chunks))
    except zlib.error as exc:
        raise ValueError(f"Corrupt PNG IDAT zlib payload: {exc}") from exc

    channels = _COLOR_CHANNELS[color_type]
    bpp = max(1, (channels * bit_depth + 7) // 8)
    raw_mv = memoryview(raw)

    if interlace == 0:
        row_bytes = (width * channels * bit_depth + 7) // 8
        scanlines, _ = _unfilter_scanlines(raw_mv, 0, width, height, bpp, row_bytes)
        rgba = _decode_scanline_to_rgba_pixels(
            scanlines,
            width,
            height,
            color_type=color_type,
            bit_depth=bit_depth,
            row_bytes=row_bytes,
            palette=palette,
            trns=trns,
        )
        return width, height, bytes(rgba)

    # Interlace == 1 (Adam7)
    rgba_full = bytearray(width * height * 4)
    offset = 0
    for x0, y0, dx, dy in _ADAM7_PASSES:
        pw = (width - x0 + dx - 1) // dx if width > x0 else 0
        ph = (height - y0 + dy - 1) // dy if height > y0 else 0
        if pw <= 0 or ph <= 0:
            continue
        row_bytes = (pw * channels * bit_depth + 7) // 8
        scanlines, offset = _unfilter_scanlines(raw_mv, offset, pw, ph, bpp, row_bytes)
        pass_rgba = _decode_scanline_to_rgba_pixels(
            scanlines,
            pw,
            ph,
            color_type=color_type,
            bit_depth=bit_depth,
            row_bytes=row_bytes,
            palette=palette,
            trns=trns,
        )
        for py in range(ph):
            dst_y = y0 + py * dy
            for px in range(pw):
                dst_x = x0 + px * dx
                src_o = (py * pw + px) * 4
                dst_o = (dst_y * width + dst_x) * 4
                rgba_full[dst_o : dst_o + 4] = pass_rgba[src_o : src_o + 4]
    return width, height, bytes(rgba_full)


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def _resolve_filter_code(filter_type: int | str) -> int:
    if isinstance(filter_type, int):
        if filter_type in (0, 1, 2, 3, 4):
            return filter_type
        raise ValueError(f"Unsupported PNG filter_type: {filter_type}")
    name = str(filter_type).strip().lower()
    mapping = {"none": 0, "sub": 1, "up": 2, "avg": 3, "average": 3, "paeth": 4}
    if name not in mapping:
        raise ValueError(f"Unsupported PNG filter_type: {filter_type!r}")
    return mapping[name]


def encode_png_rgba(
    width: int,
    height: int,
    rgba: bytes | bytearray | memoryview,
    *,
    filter_type: int | str = "none",
    compress_level: int = 6,
) -> bytes:
    """Encode an 8-bit RGBA pixel buffer into a valid PNG byte stream using stdlib only."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid PNG dimensions: {width}x{height}")
    stride = width * 4
    expected_len = stride * height
    mv = memoryview(rgba)
    if len(mv) != expected_len:
        raise ValueError(
            f"Expected {expected_len} RGBA bytes for {width}x{height}, got {len(mv)}"
        )

    fcode = _resolve_filter_code(filter_type)
    raw = bytearray(height * (stride + 1))

    if fcode == 0:
        for y in range(height):
            dst = y * (stride + 1)
            raw[dst] = 0
            raw[dst + 1 : dst + 1 + stride] = mv[y * stride : (y + 1) * stride]
    elif fcode == 1:
        for y in range(height):
            row = mv[y * stride : (y + 1) * stride]
            dst = y * (stride + 1)
            raw[dst] = 1
            raw[dst + 1 : dst + 5] = row[:4]
            for i in range(4, stride):
                raw[dst + 1 + i] = (row[i] - row[i - 4]) & 0xFF
    elif fcode == 2:
        prev: bytes | memoryview = bytes(stride)
        for y in range(height):
            row = mv[y * stride : (y + 1) * stride]
            dst = y * (stride + 1)
            raw[dst] = 2
            for i in range(stride):
                raw[dst + 1 + i] = (row[i] - prev[i]) & 0xFF
            prev = row
    elif fcode == 3:
        prev = bytes(stride)
        for y in range(height):
            row = mv[y * stride : (y + 1) * stride]
            dst = y * (stride + 1)
            raw[dst] = 3
            for i in range(stride):
                a = row[i - 4] if i >= 4 else 0
                raw[dst + 1 + i] = (row[i] - ((a + prev[i]) >> 1)) & 0xFF
            prev = row
    else:  # fcode == 4 (Paeth)
        prev = bytes(stride)
        for y in range(height):
            row = mv[y * stride : (y + 1) * stride]
            dst = y * (stride + 1)
            raw[dst] = 4
            for i in range(stride):
                a = row[i - 4] if i >= 4 else 0
                b = prev[i]
                c = prev[i - 4] if i >= 4 else 0
                raw[dst + 1 + i] = (row[i] - _paeth_predictor(a, b, c)) & 0xFF
            prev = row

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(raw), level=max(0, min(9, int(compress_level))))
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _load_gigachad_png_bytes() -> bytes | None:
    """Load packaged masked Gigachad PNG bytes without importing terminal side effects."""
    try:
        data = importlib.resources.files("panemog").joinpath("assets/gigachad.png").read_bytes()
        if data:
            return data
    except (FileNotFoundError, ModuleNotFoundError, OSError, TypeError):
        pass
    fallback = Path(__file__).resolve().parent / "assets" / "gigachad.png"
    try:
        return fallback.read_bytes()
    except OSError:
        return None


@functools.lru_cache(maxsize=1)
def _cached_gigachad_rgba() -> tuple[int, int, bytes] | None:
    raw = _load_gigachad_png_bytes()
    if not raw:
        return None
    try:
        return decode_png_rgba(raw)
    except ValueError:
        return None


def _pane_id_sort_key(raw_id: Any) -> tuple[int, int | str]:
    norm = normalize_pane_id(raw_id if raw_id is not None else "")
    if norm.isdigit():
        return (0, int(norm))
    return (1, norm)


def _parse_pane_cmd(terminal_command: str | None) -> tuple[str | None, str | None, int | None]:
    parsed = parse_terminal_command(terminal_command)
    if not parsed:
        return None, None, None
    _, cmd_args = parsed
    agent: str | None = None
    cwd: str | None = None
    slot: int | None = None
    i = 0
    while i < len(cmd_args):
        tok = cmd_args[i]
        if tok == "--agent" and i + 1 < len(cmd_args):
            agent = cmd_args[i + 1].strip() or None
            i += 2
        elif tok.startswith("--agent="):
            agent = tok.split("=", 1)[1].strip() or None
            i += 1
        elif tok == "--cwd" and i + 1 < len(cmd_args):
            cwd = cmd_args[i + 1] or None
            i += 2
        elif tok.startswith("--cwd="):
            cwd = tok.split("=", 1)[1] or None
            i += 1
        elif tok == "--slot" and i + 1 < len(cmd_args):
            raw_slot = cmd_args[i + 1].strip()
            if raw_slot.isdigit() and int(raw_slot) >= 1:
                slot = int(raw_slot)
            i += 2
        elif tok.startswith("--slot="):
            raw_slot = tok.split("=", 1)[1].strip()
            if raw_slot.isdigit() and int(raw_slot) >= 1:
                slot = int(raw_slot)
            i += 1
        else:
            i += 1
    return agent, cwd, slot


def _sanitize_initials(raw: str | None, *, fallback: str = "MOG") -> str:
    cleaned = "".join(ch for ch in str(raw or "").upper() if ch.isalnum())
    return (cleaned[:3] or fallback)[:3]


def _rank_for_score(score: int) -> str:
    if score >= 100_000:
        return "GIGACHAD"
    if score >= 50_000:
        return "OVERLORD"
    if score >= 25_000:
        return "SIGMA"
    if score >= 10_000:
        return "CHAD"
    if score >= 2_500:
        return "MID"
    if score >= 1:
        return "NORMIE"
    return "COOKED"


def _read_scores_json(session: str) -> tuple[str | None, int | None, str | None]:
    """Read optional ``state_dir()/scores.json`` defensively inside try/except."""
    scores_path = state_dir() / "scores.json"
    try:
        if not scores_path.is_file():
            return None, None, None
        raw = json.loads(scores_path.read_text(encoding="utf-8"))
    except Exception:
        return None, None, None

    def _pick_int(obj: Mapping[str, Any], keys: tuple[str, ...]) -> int | None:
        for k in keys:
            val = obj.get(k)
            if val is not None and not isinstance(val, bool):
                try:
                    num = int(float(val))
                    if num >= 0:
                        return num
                except (TypeError, ValueError):
                    continue
        return None

    def _pick_str(obj: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
        for k in keys:
            val = obj.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None

    best_entry: Mapping[str, Any] | None = None
    if isinstance(raw, list):
        candidates = [item for item in raw if isinstance(item, Mapping)]
        if candidates:
            best_entry = max(
                candidates,
                key=lambda item: _pick_int(item, ("high_score", "score", "points")) or 0,
            )
    elif isinstance(raw, Mapping):
        sessions_map = raw.get("sessions")
        if isinstance(sessions_map, Mapping) and isinstance(sessions_map.get(session), Mapping):
            best_entry = sessions_map[session]
        else:
            for list_key in ("entries", "high_scores", "scores", "leaderboard"):
                seq = raw.get(list_key)
                if isinstance(seq, list):
                    candidates = [item for item in seq if isinstance(item, Mapping)]
                    if candidates:
                        best_entry = max(
                            candidates,
                            key=lambda item: _pick_int(item, ("high_score", "score", "points")) or 0,
                        )
                        break
            if best_entry is None:
                best_entry = raw

    if not isinstance(best_entry, Mapping):
        return None, None, None

    init_val = _pick_str(best_entry, ("initials", "player", "name", "handle"))
    score_val = _pick_int(best_entry, ("high_score", "best_score", "score", "total_score", "points"))
    rank_val = _pick_str(best_entry, ("rank", "tier", "title"))
    return init_val, score_val, rank_val


def _clean_display_title(text: str) -> str:
    """Strip emojis/control chars so titles look crisp in pixel and ANSI layouts."""
    cleaned_chars: list[str] = []
    for ch in str(text or ""):
        if ch in _CHAR_FALLBACKS:
            cleaned_chars.append(_CHAR_FALLBACKS[ch])
        elif 32 <= ord(ch) < 127:
            cleaned_chars.append(ch)
        else:
            cleaned_chars.append(" ")
    return " ".join("".join(cleaned_chars).split())


def collect_cartridge_stats(
    session: str | None = None,
    cfg: dict[str, Any] | None = None,
    *,
    initials: str | None = None,
    score_override: int | None = None,
    rank_override: str | None = None,
    redact: bool | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Collect live session roster, top 3 pane tasks, and high-score stats for ``mog cart``."""
    effective_cfg = cfg if isinstance(cfg, dict) else load_config()
    resolved_session = (
        (str(session).strip() if session else "")
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        or str(effective_cfg.get("grid", {}).get("session") or "panemog")
    )
    now_ts = time.time() if now is None else float(now)

    if redact is not None:
        redacted = bool(redact)
    else:
        try:
            redacted = bool(is_redacted(resolved_session))
        except Exception:
            redacted = False

    try:
        raw_panes = list_panes(resolved_session)
    except Exception:
        raw_panes = []

    try:
        raw_states = list_pane_states(resolved_session)
    except Exception:
        raw_states = []

    state_map = _build_state_map(raw_states)
    live_panes = [
        p
        for p in raw_panes
        if isinstance(p, dict)
        and not p.get("is_plugin")
        and not p.get("is_suppressed")
        and p.get("id") is not None
        and is_grid_pane(p, state_map.get(normalize_pane_id(p.get("id"))))
    ]
    live_panes.sort(
        key=lambda p: (
            int(p.get("pane_y") or 0),
            int(p.get("pane_x") or 0),
            _pane_id_sort_key(p.get("id")),
        )
    )

    counts: dict[str, int] = {
        "total": 0,
        "working": 0,
        "waiting": 0,
        "idle": 0,
        "fresh": 0,
        "stalled": 0,
    }
    roster: dict[str, int] = {}
    pane_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _append_pane_entry(
        pane_id: str,
        st: Mapping[str, Any],
        pane_obj: Mapping[str, Any] | None,
        fallback_slot: int,
    ) -> None:
        cmd_agent, cmd_cwd, cmd_slot = _parse_pane_cmd(
            pane_obj.get("terminal_command") if pane_obj else None
        )
        agent = str(st.get("agent") or cmd_agent or "agent").strip().lower()
        raw_status = str(st.get("status") or "").strip().lower()
        if raw_status == "done":
            raw_status = "idle"
        status = raw_status if raw_status in ("working", "waiting", "idle", "fresh") else (
            "fresh" if cmd_agent else "idle"
        )
        slot = st.get("slot") or cmd_slot or fallback_slot
        agent_cfg = get_agent_config(effective_cfg, agent)
        badge = str(agent_cfg.get("ascii_badge") or agent[:3].upper())

        age_sec = status_age_seconds(dict(st), now=now_ts) if st else None
        age_str = format_elapsed(age_sec) if age_sec is not None else "-"
        stalled = is_stalled(effective_cfg, dict(st), now=now_ts) if st else False

        raw_title = str(
            st.get("title") or (pane_obj.get("title") if pane_obj else "") or ""
        ).strip()
        raw_cwd = str(st.get("cwd") or cmd_cwd or "").strip()

        if redacted:
            display_title = redact_title(raw_title, slot=slot, agent=agent)
            display_cwd = ""
        else:
            display_title = raw_title or f"{agent} · {slot}"
            display_cwd = raw_cwd

        counts["total"] += 1
        counts[status] += 1
        if stalled:
            counts["stalled"] += 1
        roster[agent] = roster.get(agent, 0) + 1

        pane_items.append(
            {
                "pane_id": pane_id,
                "slot": slot,
                "agent": agent,
                "badge": badge,
                "status": status,
                "title": display_title,
                "clean_title": _clean_display_title(display_title),
                "cwd": display_cwd,
                "age": age_str,
                "stalled": stalled,
            }
        )

    if live_panes:
        for idx, pane in enumerate(live_panes, start=1):
            pane_id = normalize_pane_id(pane.get("id"))
            if not pane_id or pane_id in seen_ids:
                continue
            seen_ids.add(pane_id)
            st = state_map.get(pane_id, {})
            _append_pane_entry(pane_id, st, pane, idx)
    else:
        for idx, pane_id in enumerate(sorted(state_map, key=_pane_id_sort_key), start=1):
            _append_pane_entry(pane_id, state_map[pane_id], None, idx)

    def _pane_rank_key(item: dict[str, Any]) -> tuple[int, int, int, int | str]:
        prio = _STATUS_PRIORITY.get(item["status"], 4)
        low_title = item["clean_title"].lower()
        placeholder = 1 if (not low_title or low_title == "new session") else 0
        slot_num = item["slot"] if isinstance(item["slot"], int) else 999
        return (prio, placeholder, slot_num, _pane_id_sort_key(item["pane_id"]))

    top_panes = sorted(pane_items, key=_pane_rank_key)[:3]

    roster_parts: list[str] = []
    for ag_name, ag_count in sorted(roster.items(), key=lambda kv: (-kv[1], kv[0])):
        badge = str(get_agent_config(effective_cfg, ag_name).get("ascii_badge") or ag_name[:3].upper())
        roster_parts.append(f"{badge}:{ag_count}")
    roster_text = " ".join(roster_parts) if roster_parts else "STANDBY"

    turns_completed = 0
    total_active_seconds = 0.0
    if read_history is not None and summarize_history is not None:
        try:
            events = read_history(session=resolved_session, limit=500)
            hist_summary = summarize_history(events)
            turns_completed = int(hist_summary.get("turns_completed") or 0)
            total_active_seconds = float(hist_summary.get("total_active_seconds") or 0.0)
        except Exception:
            pass

    file_initials, file_score, file_rank = _read_scores_json(resolved_session)

    if initials:
        resolved_initials = _sanitize_initials(initials)
    elif file_initials:
        resolved_initials = _sanitize_initials(file_initials)
    elif redacted:
        resolved_initials = "MOG"
    else:
        env_init = os.environ.get("PANEMOG_INITIALS") or os.environ.get("USER") or "MOG"
        resolved_initials = _sanitize_initials(env_init)

    computed_score = (
        (turns_completed * 250)
        + (counts["total"] * 500)
        + (counts["working"] * 300)
        + (counts["idle"] * 150)
    )
    if score_override is not None:
        high_score = max(0, int(score_override))
    elif file_score is not None:
        high_score = max(0, int(file_score))
    else:
        high_score = computed_score

    if rank_override and str(rank_override).strip():
        resolved_rank = _clean_display_title(str(rank_override).strip()).upper()
    elif file_rank and str(file_rank).strip():
        resolved_rank = _clean_display_title(str(file_rank).strip()).upper()
    else:
        resolved_rank = _rank_for_score(high_score)

    safe_session = redact_text(resolved_session) if redacted else resolved_session

    return {
        "session": safe_session,
        "initials": resolved_initials,
        "high_score": high_score,
        "rank": resolved_rank,
        "redacted": redacted,
        "counts": counts,
        "roster": roster,
        "roster_text": roster_text,
        "top_panes": top_panes,
        "panes": pane_items,
        "history": {
            "turns_completed": turns_completed,
            "active_seconds": round(total_active_seconds, 2),
        },
        "footer": FOOTER_TAG,
        "generated_at": round(now_ts, 3),
    }


# ---------------------------------------------------------------------------
# Fast Pure-Python RGBA Rasterizer & Compositor
# ---------------------------------------------------------------------------


def _lerp_rgb(
    c1: tuple[int, int, int], c2: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    t_clamped = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t_clamped)),
        int(round(c1[1] + (c2[1] - c1[1]) * t_clamped)),
        int(round(c1[2] + (c2[2] - c1[2]) * t_clamped)),
    )


def _fill_rect(
    buf: bytearray,
    w: int,
    h: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    rgba: tuple[int, int, int, int],
) -> None:
    rx0 = max(0, x0)
    ry0 = max(0, y0)
    rx1 = min(w, x1)
    ry1 = min(h, y1)
    span = rx1 - rx0
    if span <= 0 or ry0 >= ry1:
        return
    row_bytes = bytes(rgba) * span
    stride = w * 4
    for y in range(ry0, ry1):
        start = y * stride + rx0 * 4
        buf[start : start + span * 4] = row_bytes


def _fill_rounded_rect(
    buf: bytearray,
    w: int,
    h: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    radius: int,
    rgba: tuple[int, int, int, int],
    *,
    bottom_radius: int | None = None,
) -> None:
    ry0 = max(0, y0)
    ry1 = min(h, y1)
    if ry0 >= ry1 or x0 >= x1:
        return
    r_top = max(0, min(radius, (x1 - x0) // 2, (y1 - y0) // 2))
    r_bot = r_top if bottom_radius is None else max(0, min(bottom_radius, (x1 - x0) // 2, (y1 - y0) // 2))
    px = bytes(rgba)
    stride = w * 4

    for y in range(ry0, ry1):
        inset = 0
        if r_top > 0 and y < y0 + r_top:
            dy = (y0 + r_top) - y - 0.5
            dx = math.sqrt(max(0.0, r_top * r_top - dy * dy))
            inset = max(0, int(math.ceil(r_top - dx)))
        elif r_bot > 0 and y >= y1 - r_bot:
            dy = y - (y1 - r_bot) + 0.5
            dx = math.sqrt(max(0.0, r_bot * r_bot - dy * dy))
            inset = max(0, int(math.ceil(r_bot - dx)))

        sx0 = max(0, x0 + inset)
        sx1 = min(w, x1 - inset)
        span = sx1 - sx0
        if span > 0:
            start = y * stride + sx0 * 4
            buf[start : start + span * 4] = px * span


def _stroke_rect(
    buf: bytearray,
    w: int,
    h: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    thickness: int,
    rgba: tuple[int, int, int, int],
) -> None:
    t = max(1, thickness)
    _fill_rect(buf, w, h, x0, y0, x1, y0 + t, rgba)
    _fill_rect(buf, w, h, x0, y1 - t, x1, y1, rgba)
    _fill_rect(buf, w, h, x0, y0 + t, x0 + t, y1 - t, rgba)
    _fill_rect(buf, w, h, x1 - t, y0 + t, x1, y1 - t, rgba)


def _blend_pixel(
    buf: bytearray,
    w: int,
    h: int,
    x: int,
    y: int,
    r: int,
    g: int,
    b: int,
    a: int,
) -> None:
    if not (0 <= x < w and 0 <= y < h) or a <= 0:
        return
    idx = (y * w + x) * 4
    if a >= 255:
        buf[idx] = r
        buf[idx + 1] = g
        buf[idx + 2] = b
        buf[idx + 3] = 255
        return
    inv = 255 - a
    buf[idx] = (r * a + buf[idx] * inv + 127) // 255
    buf[idx + 1] = (g * a + buf[idx + 1] * inv + 127) // 255
    buf[idx + 2] = (b * a + buf[idx + 2] * inv + 127) // 255
    buf[idx + 3] = min(255, buf[idx + 3] + ((a * (255 - buf[idx + 3]) + 127) // 255))


def _draw_line_clipped(
    buf: bytearray,
    w: int,
    h: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    rgba: tuple[int, int, int, int],
    *,
    clip: tuple[int, int, int, int],
    thickness: int = 1,
) -> None:
    cx0, cy0, cx1, cy1 = clip
    dx = x1 - x0
    dy = y1 - y0
    steps = max(1, int(max(abs(dx), abs(dy))))
    r, g, b, a = rgba
    half = thickness // 2
    for step in range(steps + 1):
        t = step / steps
        px = int(round(x0 + dx * t))
        py = int(round(y0 + dy * t))
        if cx0 <= px < cx1 and cy0 <= py < cy1:
            if thickness == 1 and a == 255:
                idx = (py * w + px) * 4
                buf[idx] = r
                buf[idx + 1] = g
                buf[idx + 2] = b
                buf[idx + 3] = 255
            else:
                for ox in range(-half, half + 1):
                    qx = px + ox
                    if cx0 <= qx < cx1:
                        _blend_pixel(buf, w, h, qx, py, r, g, b, a)


def _measure_text_px(text: str, scale: int) -> int:
    if not text:
        return 0
    return (len(text) * 6 - 1) * max(1, scale)


def _draw_text(
    buf: bytearray,
    w: int,
    h: int,
    x: int,
    y: int,
    text: str,
    *,
    color: tuple[int, int, int, int],
    scale: int = 2,
    shadow: tuple[int, int, int, int] | None = None,
    max_width: int | None = None,
) -> int:
    """Draw crisp scaled 5x7 pixel-font text and return rendered pixel width."""
    sc = max(1, int(scale))
    cleaned = _clean_display_title(text)
    if max_width is not None and max_width > 0:
        max_chars = max(1, (max_width + sc) // (6 * sc))
        if len(cleaned) > max_chars:
            cleaned = (cleaned[: max(1, max_chars - 2)] + "..") if max_chars >= 3 else cleaned[:max_chars]

    stride = w * 4
    cursor_x = x

    def _blit_pass(ox: int, oy: int, rgba: tuple[int, int, int, int]) -> None:
        cx = cursor_x + ox
        px_block = bytes(rgba) * sc
        r, g, b, a = rgba
        opaque = a >= 255
        for ch in cleaned:
            offsets = _GLYPH_OFFSETS.get(ch)
            if offsets is None:
                offsets = _GLYPH_OFFSETS.get(ch.upper(), _GLYPH_OFFSETS["?"])
            for gx, gy in offsets:
                px0 = cx + gx * sc
                py0 = y + oy + gy * sc
                if px0 + sc <= 0 or px0 >= w or py0 + sc <= 0 or py0 >= h:
                    continue
                if opaque and 0 <= px0 and px0 + sc <= w:
                    for sy in range(max(0, py0), min(h, py0 + sc)):
                        idx = sy * stride + px0 * 4
                        buf[idx : idx + sc * 4] = px_block
                else:
                    for sy in range(py0, py0 + sc):
                        for sx in range(px0, px0 + sc):
                            _blend_pixel(buf, w, h, sx, sy, r, g, b, a)
            cx += 6 * sc

    if shadow is not None:
        off = max(1, sc // 2)
        _blit_pass(off, off, shadow)
    _blit_pass(0, 0, color)
    return _measure_text_px(cleaned, sc)


def _draw_centered_text(
    buf: bytearray,
    w: int,
    h: int,
    center_x: int,
    y: int,
    text: str,
    *,
    color: tuple[int, int, int, int],
    scale: int = 2,
    shadow: tuple[int, int, int, int] | None = None,
    max_width: int | None = None,
) -> None:
    cleaned = _clean_display_title(text)
    sc = max(1, int(scale))
    if max_width is not None and max_width > 0:
        max_chars = max(1, (max_width + sc) // (6 * sc))
        if len(cleaned) > max_chars:
            cleaned = (cleaned[: max(1, max_chars - 2)] + "..") if max_chars >= 3 else cleaned[:max_chars]
    text_w = _measure_text_px(cleaned, sc)
    _draw_text(
        buf,
        w,
        h,
        center_x - text_w // 2,
        y,
        cleaned,
        color=color,
        scale=sc,
        shadow=shadow,
    )


def _sample_rgba_bilinear(
    src: bytes | bytearray,
    sw: int,
    sh: int,
    fx: float,
    fy: float,
) -> tuple[int, int, int, int]:
    x0 = max(0, min(sw - 1, int(fx)))
    y0 = max(0, min(sh - 1, int(fy)))
    x1 = min(sw - 1, x0 + 1)
    y1 = min(sh - 1, y0 + 1)
    tx = fx - x0
    ty = fy - y0
    w00 = (1.0 - tx) * (1.0 - ty)
    w10 = tx * (1.0 - ty)
    w01 = (1.0 - tx) * ty
    w11 = tx * ty

    i00 = (y0 * sw + x0) * 4
    i10 = (y0 * sw + x1) * 4
    i01 = (y1 * sw + x0) * 4
    i11 = (y1 * sw + x1) * 4

    r = int(round(src[i00] * w00 + src[i10] * w10 + src[i01] * w01 + src[i11] * w11))
    g = int(round(src[i00 + 1] * w00 + src[i10 + 1] * w10 + src[i01 + 1] * w01 + src[i11 + 1] * w11))
    b = int(round(src[i00 + 2] * w00 + src[i10 + 2] * w10 + src[i01 + 2] * w01 + src[i11 + 2] * w11))
    a = int(round(src[i00 + 3] * w00 + src[i10 + 3] * w10 + src[i01 + 3] * w01 + src[i11 + 3] * w11))
    return (
        max(0, min(255, r)),
        max(0, min(255, g)),
        max(0, min(255, b)),
        max(0, min(255, a)),
    )


def _composite_gigachad_portrait(
    buf: bytearray,
    cw: int,
    ch: int,
    src_rgba: bytes,
    sw: int,
    sh: int,
    *,
    dst_x: int,
    dst_y: int,
    dst_w: int,
    dst_h: int,
    clip: tuple[int, int, int, int],
) -> None:
    """Scale & composite the decoded Gigachad portrait with Synthworld cyan/magenta rim aura."""
    cx0, cy0, cx1, cy1 = clip
    scaled = bytearray(dst_w * dst_h * 4)
    for py in range(dst_h):
        fy = ((py + 0.5) * sh / dst_h) - 0.5
        for px in range(dst_w):
            fx = ((px + 0.5) * sw / dst_w) - 0.5
            r, g, b, a = _sample_rgba_bilinear(src_rgba, sw, sh, fx, fy)
            idx = (py * dst_w + px) * 4
            scaled[idx] = r
            scaled[idx + 1] = g
            scaled[idx + 2] = b
            scaled[idx + 3] = a

    # Pass 1: Neon cyan left-rim & magenta right-rim aura behind portrait alpha.
    for py in range(dst_h):
        dy = dst_y + py
        if not (cy0 <= dy < cy1):
            continue
        for px in range(dst_w):
            dx = dst_x + px
            if not (cx0 <= dx < cx1):
                continue
            alpha = scaled[(py * dst_w + px) * 4 + 3]
            if alpha <= 24:
                continue
            # Fade out any asset-crop boundary on the lower-right shoulder.
            edge_fade = 1.0
            if py > int(dst_h * 0.62) and px > dst_w - 16:
                edge_fade = max(0.0, (dst_w - 1 - px) / 15.0)
            rim_alpha = int((alpha * 115 * edge_fade) // 255)
            if rim_alpha <= 0:
                continue
            if cx0 <= dx - 5 < cx1 and px > 4:
                _blend_pixel(buf, cw, ch, dx - 5, dy, 51, 243, 255, rim_alpha)
            if cx0 <= dx + 5 < cx1 and px < dst_w - 8:
                _blend_pixel(buf, cw, ch, dx + 5, dy, 255, 46, 151, rim_alpha)

    # Pass 2: Studio-graded Gigachad portrait with cool metallic highlights.
    for py in range(dst_h):
        dy = dst_y + py
        if not (cy0 <= dy < cy1):
            continue
        edge_bias_t = 1.0 - (py / max(1, dst_h - 1))
        for px in range(dst_w):
            dx = dst_x + px
            if not (cx0 <= dx < cx1):
                continue
            s = (py * dst_w + px) * 4
            alpha = scaled[s + 3]
            if alpha <= 0:
                continue
            if py > int(dst_h * 0.62) and px > dst_w - 16:
                alpha = int(alpha * max(0.0, (dst_w - 1 - px) / 15.0))
                if alpha <= 0:
                    continue
            lum = scaled[s]
            # Cool studio silver-slate contrast curve + faint edge-tint.
            x_ratio = px / max(1, dst_w - 1)
            r = min(255, max(0, int(lum * 0.94 + 12 + (12 if x_ratio > 0.68 else 0))))
            g = min(255, max(0, int(lum * 0.98 + 14 + (6 * edge_bias_t))))
            b = min(255, max(0, int(lum * 1.06 + 22 + (14 if x_ratio < 0.32 else 0))))
            _blend_pixel(buf, cw, ch, dx, dy, r, g, b, alpha)


def _draw_artwork_stage(
    buf: bytearray,
    w: int,
    h: int,
    gigachad: tuple[int, int, bytes] | None,
) -> None:
    """Render the Synthwave horizon sky, striped sun, 3D grid floor, Gigachad & CRT scanlines."""
    sx0, sy0, sx1, sy1 = 44, 190, 636, 486
    horizon_y = 364
    clip = (sx0, sy0, sx1, sy1)
    stage_w = sx1 - sx0
    stride = w * 4

    # 1. Sky vertical gradient
    sky_top = (10, 5, 22)
    sky_mid = (29, 11, 56)
    sky_bot = (104, 18, 92)
    sky_h = horizon_y - sy0
    for y in range(sy0, horizon_y):
        t = (y - sy0) / max(1, sky_h - 1)
        if t < 0.55:
            col = _lerp_rgb(sky_top, sky_mid, t / 0.55)
        else:
            col = _lerp_rgb(sky_mid, sky_bot, (t - 0.55) / 0.45)
        row_bytes = bytes((col[0], col[1], col[2], 255)) * stage_w
        start = y * stride + sx0 * 4
        buf[start : start + stage_w * 4] = row_bytes

    # 2. Retro pixel stars in upper sky
    for idx in range(44):
        stx = sx0 + 14 + ((idx * 137 + 29) % (stage_w - 28))
        sty = sy0 + 10 + ((idx * 73 + 17) % 128)
        bright = 150 + (idx * 31) % 105
        if idx % 5 == 0:
            col_star = (51, 243, 255, 220)
        elif idx % 7 == 0:
            col_star = (255, 216, 102, 210)
        else:
            col_star = (bright, bright, 255, 190)
        _blend_pixel(buf, w, h, stx, sty, *col_star)
        if idx % 6 == 0:
            _blend_pixel(buf, w, h, stx + 1, sty, col_star[0], col_star[1], col_star[2], 120)

    # 3. Striped Synthwave Horizon Sun centered behind Gigachad
    sun_cx = 340
    sun_cy = 342
    sun_r = 114
    sun_top_col = (255, 232, 118)
    sun_mid_col = (255, 128, 64)
    sun_bot_col = (255, 46, 151)
    for y in range(max(sy0, sun_cy - sun_r), min(horizon_y, sun_cy + sun_r)):
        # Classic outrun horizontal slice cutouts in the lower half of the sun.
        if y > 304:
            slice_phase = (y - 304) % 12
            cut_height = 2 + ((y - 304) // 14)
            if slice_phase < cut_height:
                continue
        dy = y - sun_cy
        half_chord = int(math.sqrt(max(0.0, sun_r * sun_r - dy * dy)))
        if half_chord <= 0:
            continue
        t = (y - (sun_cy - sun_r)) / max(1, 2 * sun_r)
        scol = _lerp_rgb(sun_top_col, sun_mid_col, t / 0.55) if t < 0.55 else _lerp_rgb(sun_mid_col, sun_bot_col, (t - 0.55) / 0.45)
        lx0 = max(sx0, sun_cx - half_chord)
        lx1 = min(sx1, sun_cx + half_chord)
        span = lx1 - lx0
        if span > 0:
            start = y * stride + lx0 * 4
            buf[start : start + span * 4] = bytes((scol[0], scol[1], scol[2], 255)) * span

    # 4. 3D Perspective Synthwave Grid Floor (y = 364 .. 486)
    floor_h = sy1 - horizon_y
    for y in range(horizon_y, sy1):
        t = (y - horizon_y) / max(1, floor_h - 1)
        fcol = _lerp_rgb((28, 7, 46), (8, 5, 18), t)
        start = y * stride + sx0 * 4
        buf[start : start + stage_w * 4] = bytes((fcol[0], fcol[1], fcol[2], 255)) * stage_w

    # Bright horizon glow line
    _fill_rect(buf, w, h, sx0, horizon_y - 1, sx1, horizon_y + 2, (255, 46, 151, 255))
    _fill_rect(buf, w, h, sx0, horizon_y, sx1, horizon_y + 1, (51, 243, 255, 255))

    # Perspective radial lines converging toward vanishing point above horizon
    vp_x = 340.0
    vp_y = 336.0
    bottom_y = float(sy1)
    for idx, x_off in enumerate(
        (-980, -740, -540, -390, -270, -175, -100, -34, 34, 100, 175, 270, 390, 540, 740, 980)
    ):
        # Compute intersection with horizon_y so lines start cleanly on the floor.
        bx = vp_x + x_off
        frac = (horizon_y - vp_y) / (bottom_y - vp_y)
        hx = vp_x + x_off * frac
        is_center_rail = abs(x_off) <= 100
        line_col = (51, 243, 255, 220) if is_center_rail else (255, 46, 151, 215)
        _draw_line_clipped(buf, w, h, hx, float(horizon_y), bx, bottom_y, line_col, clip=clip)

    # Exponentially spaced horizontal grid lines
    grid_rows = (368, 373, 379, 386, 395, 407, 422, 440, 462, 484)
    for row_idx, gy in enumerate(grid_rows):
        row_col = (51, 243, 255, 220) if row_idx % 3 == 2 else (255, 46, 151, 235)
        _fill_rect(buf, w, h, sx0, gy, sx1, gy + 1, row_col)
        if gy + 1 < sy1:
            _fill_rect(buf, w, h, sx0, gy + 1, sx1, gy + 2, (row_col[0], row_col[1], row_col[2], 70))

    # 5. Composite real Gigachad studio portrait
    if gigachad is not None:
        gw, gh, grgba = gigachad
        target_h = 282
        target_w = max(1, int(round(gw * (target_h / gh))))
        _composite_gigachad_portrait(
            buf,
            w,
            h,
            grgba,
            gw,
            gh,
            dst_x=340 - target_w // 2,
            dst_y=sy1 - target_h,
            dst_w=target_w,
            dst_h=target_h,
            clip=clip,
        )
    else:
        # Clean geometric fallback silhouette if asset PNG is absent in an isolated test
        _fill_rounded_rect(buf, w, h, 265, 240, 415, 486, 48, (205, 218, 238, 235))

    # 6. Subtle CRT scanlines across the artwork stage
    for y in range(sy0, sy1, 3):
        row_base = y * stride
        for x in range(sx0, sx1):
            i = row_base + x * 4
            buf[i] = (buf[i] * 214) >> 8
            buf[i + 1] = (buf[i + 1] * 214) >> 8
            buf[i + 2] = (buf[i + 2] * 214) >> 8

    # Crisp neon inner stage border
    _stroke_rect(buf, w, h, sx0, sy0, sx1, sy1, 2, (51, 243, 255, 240))


def _draw_cartridge_shell(buf: bytearray, w: int, h: int) -> None:
    """Draw the rounded matte-charcoal Atari-2600 casing, grip ribs, and ROM slot."""
    # Outer dark outline + bevelled metallic rim + matte-charcoal body (#14161D)
    _fill_rounded_rect(buf, w, h, 10, 8, 670, 852, 28, (9, 10, 14, 255), bottom_radius=18)
    _fill_rounded_rect(buf, w, h, 13, 11, 667, 849, 26, (58, 66, 88, 255), bottom_radius=16)
    _fill_rounded_rect(buf, w, h, 16, 14, 665, 847, 24, (20, 22, 29, 255), bottom_radius=14)

    # Subtle side bevel shadow & recessed handle channels
    _fill_rect(buf, w, h, 18, 124, 24, 774, (12, 13, 18, 255))
    _fill_rect(buf, w, h, 656, 124, 662, 774, (12, 13, 18, 255))

    # Top ribbed grip grooves (≡≡≡)
    for rib_idx in range(6):
        ry = 24 + rib_idx * 11
        _fill_rect(buf, w, h, 42, ry, 638, ry + 2, (42, 48, 64, 255))
        _fill_rect(buf, w, h, 42, ry + 2, 638, ry + 5, (25, 28, 38, 255))
        _fill_rect(buf, w, h, 42, ry + 5, 638, ry + 9, (9, 10, 14, 255))
    # Center subtle grip emblem recess
    _fill_rounded_rect(buf, w, h, 244, 22, 436, 89, 6, (16, 18, 25, 255))
    _stroke_rect(buf, w, h, 244, 22, 436, 89, 1, (44, 50, 68, 255))
    _draw_centered_text(
        buf,
        w,
        h,
        340,
        49,
        "=== 6-UP ===",
        color=(90, 104, 132, 255),
        scale=2,
        shadow=(7, 8, 12, 255),
    )

    # Bottom cartridge lip & ROM edge connector cavity with gold PCB pins
    _fill_rect(buf, w, h, 32, 796, 648, 800, (36, 42, 56, 255))
    _fill_rounded_rect(buf, w, h, 96, 814, 584, 845, 6, (7, 8, 12, 255))
    _stroke_rect(buf, w, h, 96, 814, 584, 845, 1, (38, 44, 58, 255))
    for pin_x in range(118, 562, 18):
        _fill_rect(buf, w, h, pin_x, 822, pin_x + 9, 841, (212, 168, 72, 255))
        _fill_rect(buf, w, h, pin_x + 2, 822, pin_x + 5, 841, (255, 216, 102, 255))


def _draw_label_frame(buf: bytearray, w: int, h: int) -> None:
    """Draw the 616x680 Synthworld label frame (x=32..648, y=104..784)."""
    lx0, ly0, lx1, ly1 = 32, 104, 32 + LABEL_WIDTH, 104 + LABEL_HEIGHT  # 648, 784
    _fill_rect(buf, w, h, lx0 - 2, ly0 - 2, lx1 + 2, ly1 + 2, (6, 7, 11, 255))
    _fill_rect(buf, w, h, lx0, ly0, lx1, ly1, (11, 13, 22, 255))

    # Multi-tone Synthworld neon outer borders: gold -> magenta -> cyan
    _stroke_rect(buf, w, h, lx0, ly0, lx1, ly1, 2, (255, 216, 102, 255))
    _stroke_rect(buf, w, h, lx0 + 4, ly0 + 4, lx1 - 4, ly1 - 4, 2, (255, 46, 151, 255))
    _stroke_rect(buf, w, h, lx0 + 8, ly0 + 8, lx1 - 8, ly1 - 8, 1, (51, 243, 255, 230))

    # Corner neon accent pips
    for cx, cy in ((lx0, ly0), (lx1 - 12, ly0), (lx0, ly1 - 12), (lx1 - 12, ly1 - 12)):
        _fill_rect(buf, w, h, cx, cy, cx + 12, cy + 12, (255, 216, 102, 255))
        _fill_rect(buf, w, h, cx + 3, cy + 3, cx + 9, cy + 9, (51, 243, 255, 255))


def _draw_chrome_header_badge(buf: bytearray, w: int, h: int) -> None:
    """Draw the beveled metallic chrome ``PANEMOG 6-UP`` header badge."""
    bx0, by0, bx1, by1 = 44, 116, 636, 182
    bw = bx1 - bx0
    bh = by1 - by0
    stride = w * 4

    for y in range(by0, by1):
        t = (y - by0) / max(1, bh - 1)
        if t < 0.42:
            col = _lerp_rgb((236, 242, 252), (120, 136, 166), t / 0.42)
        elif t < 0.54:
            col = _lerp_rgb((36, 44, 68), (58, 72, 104), (t - 0.42) / 0.12)
        else:
            col = _lerp_rgb((150, 170, 202), (96, 112, 144), (t - 0.54) / 0.46)
        start = y * stride + bx0 * 4
        buf[start : start + bw * 4] = bytes((col[0], col[1], col[2], 255)) * bw

    # Beveled metallic edge highlights
    _fill_rect(buf, w, h, bx0, by0, bx1, by0 + 2, (255, 255, 255, 255))
    _fill_rect(buf, w, h, bx0, by1 - 2, bx1, by1, (22, 26, 38, 255))
    _fill_rect(buf, w, h, bx0, by0, bx0 + 2, by1, (224, 234, 248, 255))
    _fill_rect(buf, w, h, bx1 - 2, by0, bx1, by1, (28, 34, 48, 255))

    # Flanking Atari neon speed stripes
    for idx, scol in enumerate(((255, 46, 151, 255), (255, 216, 102, 255), (51, 243, 255, 255))):
        sy = by0 + 17 + idx * 12
        _fill_rect(buf, w, h, bx0 + 16, sy, bx0 + 132, sy + 6, scol)
        _fill_rect(buf, w, h, bx1 - 132, sy, bx1 - 16, sy + 6, scol)

    # Dark crisp inset pill behind chrome wordmark so contrast is huge
    _fill_rounded_rect(buf, w, h, 142, by0 + 8, 538, by1 - 8, 6, (12, 16, 28, 235))
    _stroke_rect(buf, w, h, 142, by0 + 8, 538, by1 - 8, 2, (51, 243, 255, 255))

    _draw_centered_text(
        buf,
        w,
        h,
        340,
        by0 + 16,
        "PANEMOG 6-UP",
        color=(255, 248, 230, 255),
        scale=5,
        shadow=(255, 46, 151, 255),
    )


def _draw_telemetry_plate(buf: bytearray, w: int, h: int, stats: dict[str, Any]) -> None:
    """Stamp session name, player initials, rank, and high-score on the cartridge plate."""
    px0, py0, px1, py1 = 44, 492, 636, 576
    _fill_rect(buf, w, h, px0, py0, px1, py1, (13, 16, 27, 255))
    _fill_rect(buf, w, h, px0, py0, px1, py0 + 2, (255, 216, 102, 255))
    _fill_rect(buf, w, h, px0, py1 - 2, px1, py1, (51, 243, 255, 255))
    _fill_rect(buf, w, h, px0, py0 + 2, px0 + 2, py1 - 2, (46, 56, 82, 255))
    _fill_rect(buf, w, h, px1 - 2, py0 + 2, px1, py1 - 2, (46, 56, 82, 255))

    # Divider between left session/player telemetry and right HI-SCORE block
    _fill_rect(buf, w, h, 414, py0 + 10, 416, py1 - 10, (52, 62, 92, 255))

    sess = str(stats.get("session") or "panemog")
    initials = str(stats.get("initials") or "MOG")
    rank = str(stats.get("rank") or "COOKED")
    high_score = max(0, int(stats.get("high_score") or 0))
    redacted = bool(stats.get("redacted", False))

    # Row 1 left: SESSION
    _draw_text(
        buf,
        w,
        h,
        58,
        504,
        "SESSION:",
        color=(51, 243, 255, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
    )
    _draw_text(
        buf,
        w,
        h,
        158,
        504,
        sess,
        color=(244, 248, 255, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
        max_width=158 if redacted else 244,
    )
    if redacted:
        _fill_rect(buf, w, h, 324, 501, 404, 521, (255, 216, 102, 255))
        _draw_centered_text(
            buf, w, h, 364, 504, "PRIV", color=(14, 16, 24, 255), scale=2
        )

    # Row 2 left: PLAYER + RANK
    _draw_text(
        buf,
        w,
        h,
        58,
        538,
        "PLY:",
        color=(255, 46, 151, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
    )
    _draw_text(
        buf,
        w,
        h,
        108,
        538,
        initials,
        color=(255, 216, 102, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
        max_width=44,
    )
    _draw_text(
        buf,
        w,
        h,
        168,
        538,
        "RNK:",
        color=(51, 243, 255, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
    )
    _draw_text(
        buf,
        w,
        h,
        218,
        538,
        rank,
        color=(236, 242, 255, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
        max_width=184,
    )

    # Right block: HI-SCORE
    _draw_centered_text(
        buf,
        w,
        h,
        525,
        502,
        "HI-SCORE",
        color=(51, 243, 255, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
    )
    score_str = f"{high_score:06d}" if high_score < 1_000_000 else f"{high_score}"
    _draw_centered_text(
        buf,
        w,
        h,
        525,
        532,
        score_str,
        color=(255, 216, 102, 255),
        scale=3,
        shadow=(88, 36, 12, 255),
        max_width=200,
    )


def _draw_roster_and_tasks(buf: bytearray, w: int, h: int, stats: dict[str, Any]) -> None:
    """Stamp active agent roster, status counts, and top 3 pane tasks."""
    hx0, hy0, hx1, hy1 = 44, 582, 636, 742
    _fill_rect(buf, w, h, hx0, hy0, hx1, hy1, (9, 12, 20, 255))
    _stroke_rect(buf, w, h, hx0, hy0, hx1, hy1, 1, (42, 50, 76, 255))

    counts = stats.get("counts") or {}
    wrk = int(counts.get("working") or 0)
    wait = int(counts.get("waiting") or 0)
    idle = int(counts.get("idle") or 0) + int(counts.get("fresh") or 0)
    roster_text = str(stats.get("roster_text") or "STANDBY")

    # Header strip: status pips + roster summary
    strip_y = 594
    cx = 58
    for label, count_val, col in (
        ("WRK", wrk, (57, 255, 136)),
        ("WAIT", wait, (255, 216, 102)),
        ("IDLE", idle, (51, 243, 255)),
    ):
        _fill_rect(buf, w, h, cx, strip_y + 2, cx + 10, strip_y + 12, (*col, 255))
        cx += 16
        txt = f"{label}:{count_val}"
        tw = _draw_text(
            buf, w, h, cx, strip_y, txt, color=(*col, 255), scale=2, shadow=(5, 6, 10, 255)
        )
        cx += tw + 18

    roster_label = f"ROSTER {roster_text}"
    r_sc = 2
    rw = _measure_text_px(_clean_display_title(roster_label), r_sc)
    max_rw = max(120, 624 - cx - 8)
    _draw_text(
        buf,
        w,
        h,
        max(cx + 8, 624 - min(rw, max_rw)),
        strip_y,
        roster_label,
        color=(255, 118, 198, 255),
        scale=2,
        shadow=(5, 6, 10, 255),
        max_width=max_rw,
    )

    # Horizontal divider
    _fill_rect(buf, w, h, hx0 + 8, 618, hx1 - 8, 620, (36, 44, 68, 255))

    # Top 3 pane task rows
    top_panes = list(stats.get("top_panes") or [])[:3]
    for row_idx in range(3):
        ry0 = 626 + row_idx * 36
        ry1 = ry0 + 30
        row_bg = (14, 18, 30, 255) if row_idx % 2 == 0 else (11, 14, 24, 255)
        _fill_rect(buf, w, h, hx0 + 8, ry0, hx1 - 8, ry1, row_bg)

        if row_idx < len(top_panes):
            pane = top_panes[row_idx]
            status = str(pane.get("status") or "idle")
            st_col = _STATUS_COLORS.get(status, (146, 158, 184))
            badge = str(pane.get("badge") or "AG")[:4]
            title = str(pane.get("clean_title") or pane.get("title") or "work")
            age = str(pane.get("age") or "-")
            st_tag = {
                "working": "WRK",
                "waiting": "WAIT",
                "idle": "IDLE",
                "fresh": "FRSH",
            }.get(status, "IDLE")

            _fill_rect(buf, w, h, hx0 + 12, ry0 + 4, hx0 + 17, ry1 - 4, (*st_col, 255))
            _draw_text(
                buf,
                w,
                h,
                hx0 + 25,
                ry0 + 8,
                f"[{badge}]",
                color=(51, 243, 255, 255),
                scale=2,
                shadow=(5, 6, 10, 255),
            )
            _draw_text(
                buf,
                w,
                h,
                hx0 + 102,
                ry0 + 8,
                title,
                color=(236, 242, 255, 255),
                scale=2,
                shadow=(5, 6, 10, 255),
                max_width=342,
            )
            right_label = f"{st_tag} {age}" if age and age != "-" else st_tag
            right_w = _measure_text_px(_clean_display_title(right_label), 2)
            _draw_text(
                buf,
                w,
                h,
                hx1 - 18 - min(right_w, 128),
                ry0 + 8,
                right_label,
                color=(*st_col, 255),
                scale=2,
                shadow=(5, 6, 10, 255),
                max_width=128,
            )
        else:
            _fill_rect(buf, w, h, hx0 + 12, ry0 + 4, hx0 + 17, ry1 - 4, (44, 52, 74, 255))
            _draw_text(
                buf,
                w,
                h,
                hx0 + 25,
                ry0 + 8,
                f"[--] SLOT {row_idx + 1} // READY FOR AGENT LAUNCH",
                color=(78, 90, 118, 255),
                scale=2,
            )


def _draw_footer_plate(buf: bytearray, w: int, h: int, footer_text: str) -> None:
    """Stamp the neon rule and ``SYNTHWORLD EDITION // panemog.pdl.wtf`` footer tag."""
    fx0, fx1 = 44, 636
    # Tri-color gradient rule
    _fill_rect(buf, w, h, fx0, 747, 240, 749, (255, 46, 151, 255))
    _fill_rect(buf, w, h, 240, 747, 440, 749, (255, 216, 102, 255))
    _fill_rect(buf, w, h, 440, 747, fx1, 749, (51, 243, 255, 255))

    _draw_centered_text(
        buf,
        w,
        h,
        340,
        757,
        footer_text,
        color=(255, 216, 102, 255),
        scale=2,
        shadow=(6, 8, 14, 255),
        max_width=576,
    )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-cart-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def render_cartridge_png(
    stats: dict[str, Any] | None = None,
    *,
    session: str | None = None,
    cfg: dict[str, Any] | None = None,
    gigachad_png: bytes | None = None,
    output_path: str | Path | None = None,
) -> bytes:
    """Render a 680x860 Atari-2600-cartridge-shaped RGBA PNG and return its bytes."""
    resolved_stats = stats if stats is not None else collect_cartridge_stats(session=session, cfg=cfg)

    if gigachad_png is not None:
        gigachad = decode_png_rgba(gigachad_png)
    else:
        gigachad = _cached_gigachad_rgba()

    w, h = CARTRIDGE_WIDTH, CARTRIDGE_HEIGHT
    buf = bytearray(w * h * 4)

    _draw_cartridge_shell(buf, w, h)
    _draw_label_frame(buf, w, h)
    _draw_chrome_header_badge(buf, w, h)
    _draw_artwork_stage(buf, w, h, gigachad)
    _draw_telemetry_plate(buf, w, h, resolved_stats)
    _draw_roster_and_tasks(buf, w, h, resolved_stats)
    _draw_footer_plate(
        buf,
        w,
        h,
        str(resolved_stats.get("footer") or FOOTER_TAG),
    )

    png_bytes = encode_png_rgba(w, h, buf, filter_type="none", compress_level=6)
    if output_path is not None:
        _atomic_write_bytes(Path(output_path).expanduser(), png_bytes)
    return png_bytes


# ---------------------------------------------------------------------------
# Terminal Half-Block ANSI Card + Inline Image Support
# ---------------------------------------------------------------------------


def _detect_inline_protocol(
    *, use_color: bool = True, env: Mapping[str, str] | None = None
) -> str | None:
    e = os.environ if env is None else env
    if not use_color or e.get("PANEMOG_CART_IMAGE") == "0":
        return None
    if any(e.get(k) for k in ("ZELLIJ", "TMUX", "STY")):
        return None
    if e.get("PANEMOG_CART_IMAGE") == "1":
        return "osc1337"
    if e.get("TERM_PROGRAM") in _INLINE_IMAGE_TERMS or any(
        bool(e.get(k)) for k in ("WEZTERM_PANE", "WEZTERM_EXECUTABLE", "ITERM_SESSION_ID")
    ):
        return "osc1337"
    if detect_terminal is not None:
        try:
            proto = str(detect_terminal(e).get("image_protocol") or "halfblock")
            if proto in ("kitty", "osc1337"):
                return proto
        except Exception:
            pass
    return None


def _inline_image_sequence(
    png_bytes: bytes,
    protocol: str,
    *,
    cols: int = 34,
    rows: int = 22,
) -> str:
    if protocol == "kitty" and encode_kitty_image is not None:
        return encode_kitty_image(png_bytes, cols=cols, rows=rows)
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return (
        f"\x1b]1337;File=name=bW9nbXV4LWNhcnQucG5n;size={len(png_bytes)};"
        f"width={cols};height={rows};preserveAspectRatio=1;inline=1:{b64}\x07"
    )


def _sample_halfblock_art(
    art_cols: int,
    art_pixel_rows: int,
    *,
    gigachad: tuple[int, int, bytes] | None,
    use_color: bool,
) -> list[str]:
    """Render a compact Synthwave + Gigachad half-block portrait banner."""
    horizon_px = int(art_pixel_rows * 0.58)
    px_buf: list[list[tuple[int, int, int]]] = []
    for py in range(art_pixel_rows):
        row: list[tuple[int, int, int]] = []
        for px in range(art_cols):
            if py < horizon_px:
                t = py / max(1, horizon_px - 1)
                col = _lerp_rgb((14, 8, 34), (108, 22, 96), t)
                dx = px - art_cols / 2.0
                dy = (py - horizon_px * 0.85) * 1.15
                if dx * dx + dy * dy <= (art_cols * 0.25) ** 2 and (py < horizon_px - 3 or py % 2 == 0):
                    col = _lerp_rgb((255, 224, 110), (255, 58, 152), t)
            else:
                t = (py - horizon_px) / max(1, art_pixel_rows - horizon_px - 1)
                col = _lerp_rgb((36, 10, 58), (12, 8, 24), t)
                if py == horizon_px or py % 3 == 0 or abs(px - art_cols // 2) in (2, 7, 13):
                    col = _lerp_rgb(col, (255, 46, 151), 0.55)
            row.append(col)
        px_buf.append(row)

    if gigachad is not None:
        gw, gh, grgba = gigachad
        draw_h = art_pixel_rows
        draw_w = min(art_cols, max(10, int(round(draw_h * (gw / gh) * 1.15))))
        x0 = (art_cols - draw_w) // 2
        for py in range(draw_h):
            sy = min(gh - 1, int((py + 0.5) * gh / draw_h))
            for lx in range(draw_w):
                sx = min(gw - 1, int((lx + 0.5) * gw / draw_w))
                s = (sy * gw + sx) * 4
                alpha = grgba[s + 3]
                if alpha < 48:
                    continue
                lum = grgba[s]
                fg_r = min(255, int(lum * 0.96 + 14))
                fg_g = min(255, int(lum * 1.0 + 16))
                fg_b = min(255, int(lum * 1.07 + 22))
                a_t = alpha / 255.0
                bg_r, bg_g, bg_b = px_buf[py][x0 + lx]
                px_buf[py][x0 + lx] = (
                    int(fg_r * a_t + bg_r * (1 - a_t)),
                    int(fg_g * a_t + bg_g * (1 - a_t)),
                    int(fg_b * a_t + bg_b * (1 - a_t)),
                )

    lines: list[str] = []
    if not use_color:
        ramp = " .:-=+*#%@"
        for row_idx in range(0, art_pixel_rows, 2):
            chars = []
            for px in range(art_cols):
                r1, g1, b1 = px_buf[row_idx][px]
                r2, g2, b2 = px_buf[min(art_pixel_rows - 1, row_idx + 1)][px]
                lum = ((r1 + r2) * 0.299 + (g1 + g2) * 0.587 + (b1 + b2) * 0.114) / 2.0
                chars.append(ramp[min(len(ramp) - 1, int(lum * len(ramp) / 256))])
            lines.append("".join(chars))
        return lines

    for row_idx in range(0, art_pixel_rows, 2):
        parts: list[str] = []
        for px in range(art_cols):
            tr, tg, tb = px_buf[row_idx][px]
            br, bg, bb = px_buf[min(art_pixel_rows - 1, row_idx + 1)][px]
            parts.append(f"\x1b[38;2;{tr};{tg};{tb};48;2;{br};{bg};{bb}m▀")
        parts.append("\x1b[0m")
        lines.append("".join(parts))
    return lines


def _fit_box_line(inner: str, inner_w: int) -> str:
    clean = inner[:inner_w]
    return clean + (" " * max(0, inner_w - len(clean)))


def render_cartridge_ansi(
    stats: dict[str, Any],
    *,
    png_bytes: bytes | None = None,
    use_color: bool = True,
    inline_image: bool | None = None,
    cols: int = 56,
    env: Mapping[str, str] | None = None,
) -> str:
    """Render a colorful terminal half-block Atari cartridge flex card (plus inline image if supported)."""
    width = max(44, min(72, int(cols)))
    inner_w = width - 4

    gigachad = _cached_gigachad_rgba()
    art_cols = min(38, inner_w - 4)
    art_rows = _sample_halfblock_art(art_cols, 20, gigachad=gigachad, use_color=use_color)

    sess = _clean_display_title(str(stats.get("session") or "panemog"))
    initials = str(stats.get("initials") or "MOG")
    rank = str(stats.get("rank") or "COOKED")
    high_score = max(0, int(stats.get("high_score") or 0))
    counts = stats.get("counts") or {}
    wrk = int(counts.get("working") or 0)
    wait = int(counts.get("waiting") or 0)
    idle = int(counts.get("idle") or 0) + int(counts.get("fresh") or 0)
    roster_text = _clean_display_title(str(stats.get("roster_text") or "STANDBY"))
    top_panes = list(stats.get("top_panes") or [])[:3]
    redacted = bool(stats.get("redacted", False))
    footer = str(stats.get("footer") or FOOTER_TAG)

    c_shell = "\x1b[38;2;120;132;160m" if use_color else ""
    c_gold = "\x1b[1;38;2;255;216;102m" if use_color else ""
    c_cyan = "\x1b[1;38;2;51;243;255m" if use_color else ""
    c_mag = "\x1b[1;38;2;255;46;151m" if use_color else ""
    c_green = "\x1b[1;38;2;57;255;136m" if use_color else ""
    c_white = "\x1b[38;2;238;244;255m" if use_color else ""
    c_dim = "\x1b[38;2;130;142;172m" if use_color else ""
    rst = "\x1b[0m" if use_color else ""

    def _center_plain(txt: str) -> str:
        t = txt[:inner_w]
        left = max(0, (inner_w - len(t)) // 2)
        return (" " * left) + t + (" " * max(0, inner_w - len(t) - left))

    def _box(content: str, color: str = "") -> str:
        if color:
            return f"{c_mag}║{rst} {color}{content}{rst} {c_mag}║{rst}"
        return f"{c_mag}║{rst} {content} {c_mag}║{rst}"

    lines: list[str] = []
    grip = ("≡" * (inner_w - 4)).center(inner_w)
    lines.append(f"{c_shell}╭{'─' * (width - 2)}╮{rst}")
    lines.append(f"{c_shell}│{rst} {c_dim}{grip}{rst} {c_shell}│{rst}")
    lines.append(f"{c_mag}╠{'═' * (width - 2)}╣{rst}")
    lines.append(_box(_center_plain("PANEMOG 6-UP // ATARI CARTRIDGE"), c_gold))
    lines.append(f"{c_cyan}╟{'─' * (width - 2)}╢{rst}")

    art_pad_l = max(0, (inner_w - art_cols) // 2)
    art_pad_r = max(0, inner_w - art_cols - art_pad_l)
    for art_line in art_rows:
        lines.append(_box((" " * art_pad_l) + art_line + (" " * art_pad_r)))

    lines.append(f"{c_cyan}╟{'─' * (width - 2)}╢{rst}")
    score_txt = f"HI-SCORE {high_score:06d}"
    left_sess = f"SESSION: {sess}" + (" [PRIV]" if redacted else "")
    gap1 = max(1, inner_w - len(left_sess) - len(score_txt))
    line_s = f"{c_cyan}{left_sess[: max(1, inner_w - len(score_txt) - 1)]}{rst}{' ' * gap1}{c_gold}{score_txt}{rst}"
    lines.append(_box(line_s))

    ply_txt = f"PLY: {initials}   RANK: {rank}"
    lines.append(_box(_fit_box_line(ply_txt, inner_w), c_white))
    status_line = f"WRK:{wrk}  WAIT:{wait}  IDLE:{idle}  ROSTER: {roster_text}"
    lines.append(_box(_fit_box_line(status_line, inner_w), c_green))
    lines.append(f"{c_shell}╟{'─' * (width - 2)}╢{rst}")

    for idx in range(3):
        if idx < len(top_panes):
            p = top_panes[idx]
            badge = str(p.get("badge") or "AG")[:4]
            st_code = {"working": "WRK", "waiting": "WAIT", "idle": "IDLE", "fresh": "FRSH"}.get(
                str(p.get("status") or "idle"), "IDLE"
            )
            age = str(p.get("age") or "-")
            right = f"{st_code} {age}" if age and age != "-" else st_code
            title_room = max(8, inner_w - len(badge) - len(right) - 5)
            title = _clean_display_title(str(p.get("clean_title") or p.get("title") or "work"))[:title_room]
            row_plain = f"[{badge}] {title}"
            row_pad = max(1, inner_w - len(row_plain) - len(right))
            st_col = c_gold if st_code == "WAIT" else (c_green if st_code == "WRK" else c_cyan)
            row_colored = f"{c_cyan}[{badge}]{rst} {c_white}{title}{rst}{' ' * row_pad}{st_col}{right}{rst}"
            lines.append(_box(row_colored))
        else:
            lines.append(_box(_fit_box_line(f"[--] SLOT {idx + 1} // READY FOR AGENT LAUNCH", inner_w), c_dim))

    lines.append(f"{c_mag}╠{'═' * (width - 2)}╣{rst}")
    lines.append(_box(_center_plain(footer), c_gold))
    lines.append(f"{c_shell}╰{'─' * (width - 2)}╯{rst}")
    card_text = "\n".join(lines)

    proto: str | None = None
    if inline_image is True:
        proto = _detect_inline_protocol(use_color=use_color, env=env) or "osc1337"
    elif inline_image is None:
        proto = _detect_inline_protocol(use_color=use_color, env=env)

    if proto and use_color:
        img_bytes = png_bytes if png_bytes is not None else render_cartridge_png(stats)
        seq = _inline_image_sequence(img_bytes, proto)
        return f"{seq}\n{card_text}"
    return card_text


# ---------------------------------------------------------------------------
# CLI Parser & Command Entrypoint
# ---------------------------------------------------------------------------


def default_cartridge_path(*, now: float | None = None) -> Path:
    """Return the default PNG output path under ``~/.cache/panemog/cards/``."""
    ts = int(time.time() if now is None else now)
    return state_dir() / "cards" / f"panemog-cart-{ts}.png"


def configure_cart_parser(parser: argparse.ArgumentParser) -> None:
    """Attach CLI flags for ``mog cart``."""
    parser.add_argument(
        "-s",
        "--session",
        default=argparse.SUPPRESS,
        help="Zellij session name",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output PNG path (default: ~/.cache/panemog/cards/panemog-cart-<ts>.png; '-' for stdout)",
    )
    parser.add_argument(
        "--ansi",
        action="store_true",
        help="Print colorful terminal half-block cartridge card (+ inline image when supported)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open generated PNG using macOS open (or xdg-open on Linux)",
    )
    parser.add_argument(
        "--initials",
        default=None,
        help="Override 1-3 character arcade player initials",
    )
    redact_group = parser.add_mutually_exclusive_group()
    redact_group.add_argument(
        "--redact",
        action="store_true",
        default=None,
        help="Mask pane titles and private paths for livestreaming",
    )
    redact_group.add_argument(
        "--no-redact",
        dest="redact",
        action="store_false",
        help="Force unredacted pane titles on this card",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color escapes in --ansi output",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--config", default=argparse.SUPPRESS, help="Path to config.toml")


def _open_file_native(path: Path) -> bool:
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    if not shutil.which(opener):
        return False
    try:
        res = subprocess.run(
            [opener, str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def cmd_cart(args: argparse.Namespace) -> int:
    """CLI handler for ``mog cart``."""
    cfg = load_config(getattr(args, "config", None))
    session_arg = getattr(args, "session", None)
    initials_arg = getattr(args, "initials", None)
    redact_arg = getattr(args, "redact", None)
    ansi_mode = bool(getattr(args, "ansi", False))
    open_flag = bool(getattr(args, "open", False))
    no_color = bool(getattr(args, "no_color", False))
    use_json = bool(getattr(args, "json", False))
    output_arg = getattr(args, "output", None)

    stats = collect_cartridge_stats(
        session=session_arg,
        cfg=cfg,
        initials=initials_arg,
        redact=redact_arg,
    )

    try:
        from panemog.atari_sfx import play_cue

        play_cue("popup_open", cfg)
    except Exception:
        pass

    write_stdout_png = str(output_arg or "").strip() == "-"
    should_write_png = bool(output_arg) or open_flag or not ansi_mode

    out_path: Path | None = None
    png_bytes: bytes | None = None

    if should_write_png:
        if write_stdout_png:
            png_bytes = render_cartridge_png(stats)
            if not use_json and not ansi_mode:
                sys.stdout.buffer.write(png_bytes)
                sys.stdout.buffer.flush()
                return 0
        else:
            out_path = (
                Path(str(output_arg)).expanduser()
                if output_arg
                else default_cartridge_path()
            )
            png_bytes = render_cartridge_png(stats, output_path=out_path)

    ansi_card = ""
    if ansi_mode:
        ansi_card = render_cartridge_ansi(
            stats,
            png_bytes=png_bytes,
            use_color=not no_color,
        )

    opened = False
    if open_flag and out_path is not None:
        opened = _open_file_native(out_path)

    if use_json:
        payload: dict[str, Any] = {
            "ok": True,
            "session": stats["session"],
            "output": "-" if write_stdout_png else (str(out_path) if out_path is not None else None),
            "width": CARTRIDGE_WIDTH,
            "height": CARTRIDGE_HEIGHT,
            "bytes": len(png_bytes) if png_bytes is not None else 0,
            "redacted": bool(stats["redacted"]),
            "opened": opened,
            "stats": stats,
        }
        if ansi_mode:
            payload["ansi"] = ansi_card
        print(json.dumps(payload, indent=2))
        return 0

    if ansi_mode:
        print(ansi_card)
        if out_path is not None:
            print(f"Saved cartridge PNG: {out_path}")
        return 0

    if out_path is not None:
        print(f"Saved cartridge PNG: {out_path}")
    return 0
