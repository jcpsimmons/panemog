"""Interactive 3-level Semantic Zoom TUI for Divergence mode (Raw-TTY SGR 1006 Mouse + 3D/2D/Cards)."""

from __future__ import annotations

import ctypes
import os
import re
import select
import shutil
import signal
import sys
import termios
import time
import tty
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from panemog.divergence import (
    _read_json_safe,
    children_of,
    crown_branch,
    execute_split,
    focus_branch_node,
    live_pane_nodes,
    load_session_run,
    merge_branches,
    node_depth,
    prune_branch,
    steer_pending_split,
    stop_divergence_run,
    stream_view_run,
    toggle_pause_branch,
    zoom_ipc_path,
)
from panemog.divergence_3d import (
    Camera3D,
    base_tree_target,
    compute_3d_tree_coords,
    format_ansi_frame,
    render_3d_frame,
)
from panemog.divergence_3d_gfx import (
    Native3DRasterClient,
    build_3d_scene_payload,
    clear_kitty_graphics,
    detect_3d_gfx_protocol,
    ensure_3d_raster_binary,
    get_terminal_pixel_size,
)
from panemog.state import state_dir
from panemog.zellij import go_to_tab_name

STATUS_GLYPHS: dict[str, str] = {
    "active": "•",
    "waiting_split": "»",
    "paused": "■",
    "split": "♦",
    "pruned": "x",
    "crowned": "*",
}

_FOOTER_TEXT = (
    "[Wheel] Zoom/Scroll  [Click] Open  [1/2/3] Cards/Tree/3D  [x/X] Prune  "
    "[w] Crown  [y] Split  [l] Lock  [Space] Fold  [p] Pruned  [K] Stop  [q] Back"
)

_SGR_MOUSE_RE = re.compile(rb"^\x1b\[<(\d+);(\d+);(\d+)([Mm])")
_SEQ_KEYS: tuple[tuple[bytes, str], ...] = (
    (b"\x1b[A", "UP"),
    (b"\x1b[B", "DOWN"),
    (b"\x1b[C", "RIGHT"),
    (b"\x1b[D", "LEFT"),
    (b"\x1b[Z", "BTAB"),
    (b"\x1bOA", "UP"),
    (b"\x1bOB", "DOWN"),
    (b"\x1bOC", "RIGHT"),
    (b"\x1bOD", "LEFT"),
)


def _clamp_text(text: str, width: int) -> str:
    if width <= 0:
        return ""
    s = " ".join(str(text or "").split())
    if len(s) <= width:
        return s
    if width == 1:
        return s[:1]
    return s[: width - 1] + "…"


def _node_matches_filter(node: Mapping[str, Any], query: str) -> bool:
    if not query:
        return True
    q = query.strip().lower()
    if not q:
        return True
    haystack = " ".join(
        [
            str(node.get("node_id") or ""),
            str(node.get("title") or ""),
            str(node.get("question") or ""),
            str(node.get("snippet") or ""),
            str(node.get("agent") or ""),
        ]
    ).lower()
    return q in haystack


def build_tree_rows(
    run: Mapping[str, Any],
    *,
    show_pruned: bool = True,
    collapsed: set[str] | None = None,
    filter_query: str = "",
) -> list[dict[str, Any]]:
    """Flatten ``run['nodes']`` into depth-first display rows with Unicode tree prefixes."""
    nodes = run.get("nodes") or {}
    if "root" not in nodes:
        return []
    folded = collapsed or set()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    query = filter_query.strip()

    def _has_matching_descendant(nid: str) -> bool:
        for cid in children_of(nodes, nid):
            cnode = nodes.get(cid) or {}
            if not show_pruned and str(cnode.get("status") or "") == "pruned":
                continue
            if _node_matches_filter(cnode, query) or _has_matching_descendant(cid):
                return True
        return False

    def _walk(nid: str, prefix: str, is_last: bool, is_root: bool) -> None:
        if nid in seen or nid not in nodes:
            return
        seen.add(nid)
        node = nodes[nid]
        status = str(node.get("status") or "active")
        if not show_pruned and status == "pruned":
            return
        if query and not _node_matches_filter(node, query) and not _has_matching_descendant(nid):
            return

        kids = [
            cid
            for cid in children_of(nodes, nid)
            if cid in nodes and (show_pruned or str(nodes[cid].get("status") or "") != "pruned")
        ]
        if query:
            kids = [
                cid
                for cid in kids
                if _node_matches_filter(nodes[cid], query) or _has_matching_descendant(cid)
            ]

        branch = "" if is_root else (prefix + ("└── " if is_last else "├── "))
        next_prefix = "" if is_root else (prefix + ("    " if is_last else "│   "))
        fold_marker = "+" if (nid in folded and kids) else ("-" if kids else " ")

        rows.append(
            {
                "node_id": nid,
                "depth": node_depth(nid),
                "branch_prefix": branch,
                "fold_marker": fold_marker,
                "has_children": bool(kids),
                "collapsed": nid in folded,
                "status": status,
                "glyph": STATUS_GLYPHS.get(status, "•"),
                "title": str(node.get("title") or nid),
                "agent": str(node.get("agent") or ""),
                "turn_count": int(node.get("turn_count") or 0),
                "snippet": str(node.get("snippet") or ""),
                "question": str(node.get("question") or ""),
                "pane_id": str(node.get("pane_id") or ""),
                "tab_name": str(node.get("tab_name") or ""),
                "prune_reason": str(node.get("prune_reason") or ""),
            }
        )

        if nid in folded:
            return
        for idx, cid in enumerate(kids):
            _walk(cid, next_prefix, idx == len(kids) - 1, False)

    _walk("root", "", True, True)
    return rows


def build_card_grid_layout(
    nodes: Sequence[Mapping[str, Any]],
    width: int,
    height: int,
    *,
    scroll_row: int = 0,
) -> dict[str, Any]:
    """Compute responsive Level-1 summary cards layout for active Divergence panes."""
    eff_w = max(40, width)
    eff_h = max(12, height)
    usable_h = max(6, eff_h - 4)

    cols = 4 if eff_w >= 144 else (3 if eff_w >= 96 else (2 if eff_w >= 56 else 1))
    gap_x = 1
    card_w = max(20, (eff_w - gap_x * (cols + 1)) // cols)
    card_h = 5
    rows_per_page = max(1, usable_h // (card_h + 1))

    total = len(nodes)
    total_grid_rows = max(1, (total + cols - 1) // cols)
    max_scroll = max(0, total_grid_rows - rows_per_page)
    eff_scroll = max(0, min(scroll_row, max_scroll))

    cards: list[dict[str, Any]] = []
    start_idx = eff_scroll * cols
    end_idx = min(total, start_idx + rows_per_page * cols)
    for vis_idx, item in enumerate(nodes[start_idx:end_idx]):
        r = vis_idx // cols
        c = vis_idx % cols
        x = gap_x + c * (card_w + gap_x)
        y = 2 + r * (card_h + 1)
        if y + card_h > eff_h - 2:
            break
        cards.append(
            {
                "node_id": str(item.get("node_id") or ""),
                "x": x,
                "y": y,
                "w": card_w,
                "h": card_h,
                "title": str(item.get("title") or item.get("node_id") or ""),
                "status": str(item.get("status") or "active"),
                "agent": str(item.get("agent") or ""),
                "turn_count": int(item.get("turn_count") or 0),
                "snippet": str(item.get("snippet") or item.get("prompt") or ""),
                "tab_name": str(item.get("tab_name") or ""),
                "pane_id": str(item.get("pane_id") or ""),
            }
        )

    return {
        "cols": cols,
        "card_w": card_w,
        "card_h": card_h,
        "rows_per_page": rows_per_page,
        "total_grid_rows": total_grid_rows,
        "scroll_row": eff_scroll,
        "max_scroll": max_scroll,
        "cards": cards,
    }


def _card_source_nodes(run: Mapping[str, Any], filter_query: str = "") -> list[dict[str, Any]]:
    live = live_pane_nodes(run)
    if not live:
        nodes = run.get("nodes") or {}
        live = [
            dict(n)
            for n in nodes.values()
            if isinstance(n, Mapping) and str(n.get("status") or "") not in ("split", "pruned")
        ]
    if filter_query.strip():
        live = [n for n in live if _node_matches_filter(n, filter_query)]
    return live


def hit_test(hit_rects: Mapping[tuple[int, int, int, int], str], col: int, row: int) -> str | None:
    """Return node ID whose screen rectangle ``(x, y, w, h)`` contains ``(col, row)``."""
    for (x, y, w, h), nid in hit_rects.items():
        if x <= col < x + w and y <= row < y + h:
            return nid
    return None


def _overlay_str(buf: list[list[str]], x: int, y: int, text: str) -> None:
    if y < 0 or y >= len(buf):
        return
    row = buf[y]
    for i, ch in enumerate(text):
        px = x + i
        if 0 <= px < len(row):
            row[px] = ch


def render_zoom_frame_lines(
    run: Mapping[str, Any],
    *,
    level: int = 1,
    width: int = 100,
    height: int = 30,
    selected_id: str = "",
    scroll_y: int = 0,
    show_pruned: bool = True,
    collapsed: set[str] | None = None,
    filter_query: str = "",
    filter_mode: bool = False,
    status_banner: str = "",
) -> tuple[list[str], dict[tuple[int, int, int, int], str]]:
    """Render Level 1 (Card Grid) or Level 2 (128-Node Decision Tree) lines & click hit rects."""
    w = max(40, width)
    h = max(12, height)
    buf = [[" " for _ in range(w)] for _ in range(h)]
    hit_rects: dict[tuple[int, int, int, int], str] = {}

    nodes = run.get("nodes") or {}
    live_count = len(live_pane_nodes(run))
    total_count = len(nodes)
    max_branches = int(run.get("max_branches") or 128)
    session = str(run.get("session") or "diverge")
    mode_tag = str(run.get("mode") or "idea").upper()
    level_label = "L1: CARD GRID" if level == 1 else "L2: DECISION TREE"

    header = (
        f" PANEMOG // DIVERGENCE [{level_label}]  sess={session}  mode={mode_tag}  "
        f"live={live_count}  total={total_count}/{max_branches}"
    )
    if filter_query.strip():
        header += f"  filter=/{filter_query.strip()}/"
    _overlay_str(buf, 0, 0, _clamp_text(header, w).ljust(w))
    _overlay_str(buf, 0, 1, "─" * w)

    if level == 1:
        source = _card_source_nodes(run, filter_query=filter_query)
        layout = build_card_grid_layout(source, w, h, scroll_row=scroll_y)
        cards = layout["cards"]
        if not cards:
            _overlay_str(buf, 2, 3, _clamp_text("No active branch cards match filter. Press [2] or [3].", w - 4))
        for card in cards:
            cid = card["node_id"]
            cx, cy, cw, ch = card["x"], card["y"], card["w"], card["h"]
            sel = cid == selected_id
            glyph = STATUS_GLYPHS.get(card["status"], "•")
            tl, tr, bl, br, hz, vt = ("╔", "╗", "╚", "╝", "═", "║") if sel else ("╭", "╮", "╰", "╯", "─", "│")
            top_label = f"[{cid}] {card['title']}"
            top_bar = tl + " " + _clamp_text(top_label, cw - 4) + " "
            top_bar += hz * max(0, cw - 1 - len(top_bar)) + tr
            _overlay_str(buf, cx, cy, top_bar[:cw])

            meta = f"{glyph} {card['status']} · {card['agent']} · t{card['turn_count']}"
            if card["tab_name"]:
                meta += f" · {card['tab_name']}"
            line1 = f"{vt} " + _clamp_text(meta, cw - 4).ljust(cw - 4) + f" {vt}"
            _overlay_str(buf, cx, cy + 1, line1[:cw])

            snip = card["snippet"] or "(awaiting agent response)"
            line2 = f"{vt} " + _clamp_text(snip, cw - 4).ljust(cw - 4) + f" {vt}"
            _overlay_str(buf, cx, cy + 2, line2[:cw])

            qhint = "Click/Enter: Dive  x: Prune" if sel else ""
            line3 = f"{vt} " + _clamp_text(qhint, cw - 4).ljust(cw - 4) + f" {vt}"
            _overlay_str(buf, cx, cy + 3, line3[:cw])

            bot_bar = bl + hz * max(0, cw - 2) + br
            _overlay_str(buf, cx, cy + 4, bot_bar[:cw])
            hit_rects[(cx, cy, cw, ch)] = cid
    else:
        rows = build_tree_rows(
            run,
            show_pruned=show_pruned,
            collapsed=collapsed,
            filter_query=filter_query,
        )
        body_h = max(1, h - 4)
        eff_scroll = max(0, min(scroll_y, max(0, len(rows) - body_h)))
        for idx, row in enumerate(rows[eff_scroll : eff_scroll + body_h]):
            y = 2 + idx
            nid = row["node_id"]
            sel_mark = "► " if nid == selected_id else "  "
            fold = f"({row['fold_marker']})" if row["has_children"] else "   "
            meta = f" [{row['agent']} t{row['turn_count']}]"
            if row["status"] == "pruned" and row["prune_reason"]:
                meta += f" ({row['prune_reason']})"
            elif row["snippet"]:
                meta += f" - {row['snippet']}"
            text = (
                f"{sel_mark}{row['branch_prefix']}{row['glyph']} {fold} "
                f"[{nid}] {row['title']}{meta}"
            )
            _overlay_str(buf, 0, y, _clamp_text(text, w - 1))
            hit_rects[(0, y, w, 1)] = nid

    banner_line = f"/{filter_query}▌" if filter_mode else (status_banner or "─" * w)
    _overlay_str(buf, 0, h - 2, _clamp_text(banner_line, w).ljust(w))
    _overlay_str(buf, 0, h - 1, _clamp_text(_FOOTER_TEXT, w).ljust(w))
    return ["".join(r) for r in buf], hit_rects


def _is_incomplete_csi(buf: bytes) -> bool:
    if not buf.startswith(b"\x1b"):
        return False
    if len(buf) == 1:
        return True
    if buf[1:2] in (b"[", b"O"):
        for b in buf[2:]:
            if 0x40 <= b <= 0x7E:
                return False
        return len(buf) < 32
    return False


def parse_input_events(data: bytes) -> tuple[list[dict[str, Any]], bytes]:
    """Decode raw TTY input into structured SGR 1006 mouse & key events + leftover bytes."""
    events: list[dict[str, Any]] = []
    idx = 0
    n = len(data)
    while idx < n:
        ch = data[idx]
        if ch == 0x1B:
            rem = data[idx:]
            m = _SGR_MOUSE_RE.match(rem)
            if m:
                cb = int(m.group(1))
                cx = int(m.group(2))
                cy = int(m.group(3))
                rel = m.group(4) == b"m"
                events.append(
                    {
                        "type": "mouse",
                        "cb": cb,
                        "col": max(0, cx - 1),
                        "row": max(0, cy - 1),
                        "release": rel,
                    }
                )
                idx += m.end()
                continue
            matched_seq = False
            for seq, name in _SEQ_KEYS:
                if rem.startswith(seq):
                    events.append({"type": "key", "key": name})
                    idx += len(seq)
                    matched_seq = True
                    break
            if matched_seq:
                continue
            if _is_incomplete_csi(rem):
                return events, rem
            if rem.startswith(b"\x1b["):
                end_i = 2
                while end_i < len(rem) and not (0x40 <= rem[end_i] <= 0x7E):
                    end_i += 1
                if end_i < len(rem):
                    idx += end_i + 1
                    continue
            events.append({"type": "key", "key": "ESC"})
            idx += 1
            continue

        if ch in (10, 13):
            events.append({"type": "key", "key": "ENTER"})
            idx += 1
            continue
        if ch == 9:
            events.append({"type": "key", "key": "TAB"})
            idx += 1
            continue
        if ch == 3:
            events.append({"type": "key", "key": "CTRL_C"})
            idx += 1
            continue
        if ch in (127, 8):
            events.append({"type": "key", "key": "BACKSPACE"})
            idx += 1
            continue

        if ch < 0x80:
            events.append({"type": "key", "key": chr(ch)})
            idx += 1
        else:
            seq_len = 2 if (ch & 0xE0) == 0xC0 else (3 if (ch & 0xF0) == 0xE0 else 4)
            if idx + seq_len > n:
                return events, data[idx:]
            try:
                decoded = data[idx : idx + seq_len].decode("utf-8")
                events.append({"type": "key", "key": decoded})
            except UnicodeDecodeError:
                pass
            idx += seq_len
    return events, b""


class ZoomController:
    """Testable state & Blender-style 3D input controller for Divergence Semantic Zoom."""

    def __init__(self, *, initial_level: int = 3, render_mode: str = "ansi") -> None:
        self.level: int = initial_level if initial_level in (1, 2, 3) else 3
        req_mode = str(render_mode or "ansi").lower()
        if req_mode in ("hd", "ansi"):
            self.render_mode: str = req_mode
        else:
            self.render_mode = "hd" if detect_3d_gfx_protocol() in ("kitty", "osc1337") else "ansi"
        self.cam: Camera3D = Camera3D()
        self.auto_orbit: bool = False
        self.show_inspector: bool = True
        self.color_mode: str = "auto"
        self.tangent_mode: str = "all"
        self.show_pruned: bool = True
        self.collapsed: set[str] = set()
        self.filter_query: str = ""
        self.filter_mode: bool = False
        self.steer_mode: str = ""  # "", "a", "b"
        self.steer_node_id: str = ""
        self.steer_buf: str = ""
        self.steer_prompt_a: str = ""
        self.steer_prompt_b: str = ""
        self.merge_anchor_id: str = ""
        self.merge_pair: tuple[str, str] | None = None
        self.selected_id: str = ""
        self.hovered_id: str = ""
        self.scroll_y: int = 0
        self.status_banner: str = ""
        self.drag_mode: str = ""  # "", "orbit", "pan"
        self.drag_last: tuple[int, int] = (0, 0)
        self.drag_total: int = 0
        self.drag_down_node: str = ""
        self.last_drag_delta: tuple[int, int] = (0, 0)
        self.drag_last_ts: float = 0.0
        self.last_sgr_pan_ts: float = 0.0

    def apply_ipc(self, ipc: Mapping[str, Any]) -> None:
        req = int(ipc.get("zoom_level") or self.level)
        self.level = req if req in (1, 2, 3) else 3
        self.scroll_y = 0
        if ipc.get("selected_node"):
            self.selected_id = str(ipc["selected_node"])

    def ordered_ids(self, run: Mapping[str, Any]) -> list[str]:
        if self.level == 1:
            return [c["node_id"] for c in _card_source_nodes(run, filter_query=self.filter_query)]
        return [
            r["node_id"]
            for r in build_tree_rows(
                run,
                show_pruned=self.show_pruned,
                collapsed=self.collapsed,
                filter_query=self.filter_query,
            )
        ]

    def ensure_selected(self, ordered: Sequence[str]) -> None:
        if ordered and self.selected_id not in ordered:
            self.selected_id = ordered[0]

    def _cycle_selected(self, ordered: Sequence[str], delta: int) -> None:
        if not ordered:
            return
        idx = ordered.index(self.selected_id) if self.selected_id in ordered else 0
        self.selected_id = ordered[(idx + delta) % len(ordered)]

    def handle_event(
        self,
        ev: Mapping[str, Any],
        run: Mapping[str, Any],
        hit_rects: Mapping[tuple[int, int, int, int], str],
        ordered: Sequence[str],
        height: int,
        *,
        now: float | None = None,
    ) -> str:
        """Process one decoded input event; return action string or empty string."""
        t = time.monotonic() if now is None else now
        if ev.get("type") == "mouse":
            return self._handle_mouse(ev, hit_rects, ordered, height, t)
        if ev.get("type") == "key":
            return self._handle_key(str(ev.get("key") or ""), run, ordered, height)
        return ""

    def _handle_mouse(
        self,
        ev: Mapping[str, Any],
        hit_rects: Mapping[tuple[int, int, int, int], str],
        ordered: Sequence[str],
        height: int,
        now: float,
    ) -> str:
        cb = int(ev.get("cb") or 0)
        col = int(ev.get("col") or 0)
        row = int(ev.get("row") or 0)
        release = bool(ev.get("release"))

        is_wheel = bool(cb & 64)
        base_btn = cb & 3
        is_motion = bool(cb & 32)
        shift = bool(cb & 4)
        alt = bool(cb & 8)
        pan_mod = shift or alt
        clicked_id = hit_test(hit_rects, col, row)

        if is_wheel:
            wheel_down = base_btn == 1
            if self.level == 3:
                self.cam.cancel_motion()
                self.status_banner = ""
                if wheel_down:
                    self.cam.zoom_out(1)
                else:
                    self.cam.zoom_in(1)
                return ""
            if wheel_down:
                max_scr = max(0, len(ordered) - max(1, height - 4))
                self.scroll_y = min(max_scr, self.scroll_y + 2)
            else:
                self.scroll_y = max(0, self.scroll_y - 2)
            return ""

        # Pure hover motion (SGR 1003h reports base_btn==3 when no button is held)
        if not release and is_motion and base_btn == 3:
            self.hovered_id = clicked_id or ""
            return ""

        if self.level != 3:
            if not release and not is_motion and base_btn == 0 and clicked_id:
                was_same = clicked_id == self.selected_id
                self.selected_id = clicked_id
                return "dive" if was_same else ""
            return ""

        # Level 3 (3D Hologram) Blender-style controls:
        if not release and not is_motion and base_btn == 0:
            self.cam.cancel_motion()
            self.drag_mode = "pan" if pan_mod else "orbit"
            self.drag_last = (col, row)
            self.drag_total = 0
            self.last_drag_delta = (0, 0)
            self.drag_last_ts = now
            self.drag_down_node = clicked_id or ""
            self.status_banner = ""
            if clicked_id:
                self.selected_id = clicked_id
            return ""

        if not release and not is_motion and base_btn in (1, 2):
            self.cam.cancel_motion()
            self.drag_mode = "pan"
            self.drag_last = (col, row)
            self.drag_total = 0
            self.last_drag_delta = (0, 0)
            self.drag_last_ts = now
            self.drag_down_node = ""
            self.status_banner = ""
            return ""

        if not release and is_motion:
            if base_btn in (1, 2):
                if self.drag_mode != "pan" or (now - self.drag_last_ts) > 0.35:
                    self.drag_mode = "pan"
                    self.drag_last = (col, row)
                    self.drag_total = 0
                    self.drag_last_ts = now
                    return ""
                dx = col - self.drag_last[0]
                dy = row - self.drag_last[1]
                self.drag_last = (col, row)
                self.drag_total += abs(dx) + abs(dy)
                self.drag_last_ts = now
                if dx or dy:
                    self.auto_orbit = False
                    self.last_sgr_pan_ts = now
                    self.cam.pan(dx, dy)
                return ""

            if base_btn == 0:
                if self.drag_mode not in ("orbit", "pan"):
                    self.drag_mode = "pan" if pan_mod else "orbit"
                    self.drag_last = (col, row)
                    self.drag_total = 0
                    self.last_drag_delta = (0, 0)
                    self.drag_last_ts = now
                    return ""
                dx = col - self.drag_last[0]
                dy = row - self.drag_last[1]
                self.drag_last = (col, row)
                self.drag_total += abs(dx) + abs(dy)
                self.drag_last_ts = now
                if dx or dy:
                    self.auto_orbit = False
                    if pan_mod or self.drag_mode == "pan":
                        self.last_sgr_pan_ts = now
                        self.last_drag_delta = (0, 0)
                        self.cam.pan(dx, dy)
                    else:
                        self.last_drag_delta = (dx, dy)
                        self.cam.orbit(dx, dy)
                return ""
            return ""

        if release:
            was_click = self.drag_total <= 1
            mode = self.drag_mode
            down_node = self.drag_down_node
            ldx, ldy = self.last_drag_delta
            self.drag_mode = ""
            self.drag_down_node = ""
            self.last_drag_delta = (0, 0)
            if base_btn == 0 and mode in ("orbit", "pan", "") and was_click:
                target = down_node or clicked_id
                if target:
                    self.selected_id = target
                    return "dive"
            elif base_btn == 0 and mode == "orbit" and not was_click and (ldx or ldy):
                self.cam.add_orbit_inertia(ldx, ldy)
            return ""

        return ""

    def _handle_key(self, key: str, run: Mapping[str, Any], ordered: Sequence[str], height: int) -> str:
        if self.filter_mode:
            if key == "ENTER":
                self.filter_mode = False
                return ""
            if key == "ESC":
                self.filter_query = ""
                self.filter_mode = False
                return ""
            if key == "BACKSPACE":
                self.filter_query = self.filter_query[:-1]
                return ""
            if len(key) == 1 and key.isprintable():
                self.filter_query += key
            return ""

        if self.steer_mode:
            if key == "ESC":
                self.steer_mode = ""
                self.steer_node_id = ""
                self.steer_buf = ""
                self.steer_prompt_a = ""
                self.steer_prompt_b = ""
                self.status_banner = "Steer cancelled"
                return ""
            if key == "BACKSPACE":
                self.steer_buf = self.steer_buf[:-1]
                return ""
            if key == "ENTER":
                nodes = run.get("nodes") or {}
                snode = nodes.get(self.steer_node_id) or {}
                pending = snode.get("pending_split") if isinstance(snode.get("pending_split"), Mapping) else {}
                if self.steer_mode == "a":
                    self.steer_prompt_a = self.steer_buf.strip()
                    cur_b = pending.get("B") if isinstance(pending.get("B"), Mapping) else {}
                    self.steer_buf = str(cur_b.get("prompt") or "")
                    self.steer_mode = "b"
                    return ""
                self.steer_prompt_b = self.steer_buf.strip()
                self.steer_mode = ""
                self.steer_buf = ""
                return "steer_save"
            if len(key) == 1 and key.isprintable():
                self.steer_buf += key
            return ""

        if key == "CTRL_C":
            return "quit"
        if key == "ESC" and self.merge_anchor_id:
            self.merge_anchor_id = ""
            self.status_banner = "Merge cancelled"
            return ""
        if key in ("q", "ESC"):
            if self.filter_query:
                self.filter_query = ""
                return ""
            return "back"

        if key == "1":
            self.level = 1
            self.scroll_y = 0
            self.status_banner = ""
            return ""
        if key == "2":
            self.level = 2
            self.scroll_y = 0
            self.status_banner = ""
            return ""
        if key == "3":
            self.level = 3
            self.scroll_y = 0
            self.status_banner = ""
            return ""

        if key in ("r", "R") and self.level == 3:
            self.cam.reset()
            self.auto_orbit = False
            self.status_banner = "Camera reset"
            return ""

        if key in ("f", "F") and self.level == 3:
            target_id = self.hovered_id or self.selected_id
            coords = compute_3d_tree_coords(run)
            if target_id and target_id in coords:
                self.selected_id = target_id
                self.auto_orbit = False
                self.cam.frame_world_point(coords[target_id], base_tree_target(coords))
                self.status_banner = f"Framing [{target_id}]"
            return ""

        if self.level == 3:
            if key in ("LEFT", "a", "A"):
                self.auto_orbit = False
                self.cam.orbit(-2.5, 0.0)
                return ""
            if key in ("RIGHT", "d", "D"):
                self.auto_orbit = False
                self.cam.orbit(2.5, 0.0)
                return ""
            if key in ("UP", "e", "E"):
                self.auto_orbit = False
                self.cam.orbit(0.0, -2.5)
                return ""
            if key in ("DOWN", "c", "C"):
                self.auto_orbit = False
                self.cam.orbit(0.0, 2.5)
                return ""
            if key in ("+", "="):
                self.cam.zoom_in(1)
                return ""
            if key in ("-", "_"):
                self.cam.zoom_out(1)
                return ""
            if key == "o":
                self.auto_orbit = not self.auto_orbit
                return ""
            if key in ("i", "I"):
                self.show_inspector = not self.show_inspector
                self.status_banner = "Inspector shown" if self.show_inspector else "Inspector hidden"
                return ""
            if key in ("v", "V"):
                self.render_mode = "ansi" if self.render_mode == "hd" else "hd"
                self.status_banner = (
                    "Renderer: HD (KGP)" if self.render_mode == "hd" else "Renderer: ANSI"
                )
                return ""
            if key in ("t", "T"):
                cycle = {"all": "dim", "dim": "hide", "hide": "all"}
                self.tangent_mode = cycle.get(self.tangent_mode, "all")
                labels = {
                    "all": "Tangents: visible",
                    "dim": "Tangents: dimmed",
                    "hide": "Tangents: hidden (main-only)",
                }
                self.status_banner = labels[self.tangent_mode]
                return ""
            if key in ("m", "M"):
                self.color_mode = "status" if self.color_mode in ("auto", "lane") else "lane"
                self.status_banner = (
                    "Color mode: status" if self.color_mode == "status" else "Color mode: lane + topic"
                )
                return ""
        if key == "K" or (key == "k" and self.level == 3):
            return "stop_run"
        if key in ("u", "U") and self.level == 3:
            return "audit"

        if key in ("TAB", "n"):
            self._cycle_selected(ordered, 1)
            return ""
        if key in ("BTAB", "N"):
            self._cycle_selected(ordered, -1)
            return ""

        if key in ("DOWN", "j") and self.level != 3 and ordered:
            idx = ordered.index(self.selected_id) if self.selected_id in ordered else 0
            idx = min(len(ordered) - 1, idx + 1)
            self.selected_id = ordered[idx]
            if self.level == 2 and idx >= self.scroll_y + max(1, height - 4):
                self.scroll_y = idx - max(1, height - 5)
            return ""
        if key in ("UP", "k") and self.level != 3 and ordered and key != "k":
            idx = ordered.index(self.selected_id) if self.selected_id in ordered else 0
            idx = max(0, idx - 1)
            self.selected_id = ordered[idx]
            if self.level == 2 and idx < self.scroll_y:
                self.scroll_y = idx
            return ""
        if key == "LEFT" and self.level != 3:
            self._cycle_selected(ordered, -1)
            return ""
        if key == "RIGHT" and self.level != 3:
            self._cycle_selected(ordered, 1)
            return ""
        if key in ("+", "=") and self.level == 2:
            self.level = 1
            self.scroll_y = 0
            return ""
        if key == "-" and self.level == 1:
            self.level = 2
            self.scroll_y = 0
            return ""

        if key == "ENTER" and self.selected_id:
            return "dive"
        if key == "x" and self.selected_id:
            return "prune"
        if key == "X" and self.selected_id:
            return "prune_subtree"
        if key == "y" and self.selected_id:
            return "split"
        if key in ("s", "S") and self.selected_id:
            snode = (run.get("nodes") or {}).get(self.selected_id) or {}
            if str(snode.get("status") or "") not in ("pruned", "split", "crowned"):
                pending = snode.get("pending_split") if isinstance(snode.get("pending_split"), Mapping) else {}
                cur_a = pending.get("A") if isinstance(pending.get("A"), Mapping) else {}
                self.steer_node_id = self.selected_id
                self.steer_buf = str(cur_a.get("prompt") or "")
                self.steer_prompt_a = ""
                self.steer_prompt_b = ""
                self.steer_mode = "a"
            return ""
        if key in ("b", "B") and self.selected_id:
            if not self.merge_anchor_id:
                self.merge_anchor_id = self.selected_id
                self.status_banner = f"Merge anchor [{self.selected_id}] - pick 2nd branch & press [b] (Esc cancels)"
                return ""
            if self.merge_anchor_id == self.selected_id:
                self.merge_anchor_id = ""
                self.status_banner = "Merge cancelled"
                return ""
            self.merge_pair = (self.merge_anchor_id, self.selected_id)
            self.merge_anchor_id = ""
            return "merge"
        if key == "w" and self.selected_id:
            return "crown"
        if key == "l" and self.selected_id:
            return "pause"
        if key == " " and self.selected_id and self.level == 2:
            if self.selected_id in self.collapsed:
                self.collapsed.remove(self.selected_id)
            else:
                self.collapsed.add(self.selected_id)
            return ""
        if key == "p":
            self.show_pruned = not self.show_pruned
            return ""
        if key == "g":
            return "graph"
        if key == "/":
            self.filter_mode = True
            return ""
        return ""


def _render_2d_ansi_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    n = len(lines)
    for idx, line in enumerate(lines):
        if idx in (0, n - 1):
            out.append(f"\x1b[1;38;2;0;255;245m{line}\x1b[0m")
        elif "*" in line or "»" in line:
            out.append(f"\x1b[1;38;2;245;197;66m{line}\x1b[0m")
        elif " x " in line or "(x)" in line:
            out.append(f"\x1b[38;2;217;75;90m{line}\x1b[0m")
        elif "■" in line:
            out.append(f"\x1b[38;2;183;140;255m{line}\x1b[0m")
        elif "►" in line or "╔" in line or "║" in line:
            out.append(f"\x1b[1;38;2;56;242;184m{line}\x1b[0m")
        else:
            out.append(line)
    return out


def _render_2d_ansi(lines: list[str]) -> str:
    return "\r\n".join(_render_2d_ansi_lines(lines))


def format_positioned_frame(
    ansi_lines: Sequence[str],
    *,
    clear_screen: bool = False,
) -> str:
    """Render ANSI rows with DECAWM disabled and explicit row positioning (zero scrolling)."""
    parts: list[str] = ["\x1b[?2026h\x1b[?7l"]
    if clear_screen:
        parts.append("\x1b[2J")
    for idx, line in enumerate(ansi_lines, start=1):
        parts.append(f"\x1b[{idx};1H\x1b[0m\x1b[2K{line}\x1b[0m")
    parts.append("\x1b[?2026l")
    return "".join(parts)


def active_3d_sentinel_path() -> Path:
    """Return PID sentinel path indicating the 3D Divergence TUI is actively open."""
    return state_dir() / "diverge_3d_active.pid"


def is_diverge_3d_active() -> bool:
    """Return True when a live 3D Divergence TUI process holds the sentinel PID."""
    path = active_3d_sentinel_path()
    if not path.is_file():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _write_active_3d_sentinel() -> None:
    try:
        path = active_3d_sentinel_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{os.getpid()}\n", encoding="utf-8")
    except OSError:
        pass


def _clear_active_3d_sentinel() -> None:
    try:
        path = active_3d_sentinel_path()
        if path.is_file() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def _default_macos_mmb_reader() -> tuple[bool, float, float]:
    """Query macOS CoreGraphics Button 3 (Middle Mouse) pressed state & global cursor coordinates."""
    if sys.platform != "darwin":
        return False, 0.0, 0.0
    cg = getattr(_default_macos_mmb_reader, "_cg", None)
    cf = getattr(_default_macos_mmb_reader, "_cf", None)
    if cg is None:
        cg_lib = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        cg_lib.CGEventSourceButtonState.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cg_lib.CGEventSourceButtonState.restype = ctypes.c_bool
        cg_lib.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg_lib.CGEventCreate.restype = ctypes.c_void_p
        cg_lib.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg_lib.CGEventGetLocation.restype = _CGPoint
        cf_lib = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        cf_lib.CFRelease.argtypes = [ctypes.c_void_p]
        cf_lib.CFRelease.restype = None
        _default_macos_mmb_reader._cg = cg_lib  # type: ignore[attr-defined]
        _default_macos_mmb_reader._cf = cf_lib  # type: ignore[attr-defined]
        cg, cf = cg_lib, cf_lib

    held = bool(cg.CGEventSourceButtonState(1, 2))
    if not held:
        return False, 0.0, 0.0
    ev = cg.CGEventCreate(None)
    if not ev:
        return True, 0.0, 0.0
    try:
        pt = cg.CGEventGetLocation(ev)
        return True, float(pt.x), float(pt.y)
    finally:
        if cf is not None:
            cf.CFRelease(ev)


class MacOSMiddleButtonTracker:
    """Polls native macOS Mouse Button 3 (Scroll Wheel Click) state & delta in cell units."""

    def __init__(
        self,
        *,
        reader: Callable[[], tuple[bool, float, float]] | None = None,
        cell_px_w: float = 9.0,
        cell_px_h: float = 18.0,
    ) -> None:
        self._reader = reader or _default_macos_mmb_reader
        self._cell_w = max(1.0, float(cell_px_w))
        self._cell_h = max(1.0, float(cell_px_h))
        self._held: bool = False
        self._last_pos: tuple[float, float] | None = None

    def poll(self) -> tuple[bool, float, float]:
        try:
            held, x, y = self._reader()
        except Exception:
            self._held = False
            self._last_pos = None
            return False, 0.0, 0.0
        if not held:
            self._held = False
            self._last_pos = None
            return False, 0.0, 0.0
        if not self._held or self._last_pos is None:
            self._held = True
            self._last_pos = (x, y)
            return True, 0.0, 0.0
        dx = (x - self._last_pos[0]) / self._cell_w
        dy = (y - self._last_pos[1]) / self._cell_h
        self._last_pos = (x, y)
        return True, dx, dy


def run_zoom_tui(
    session: str,
    *,
    initial_level: int = 3,
    persistent: bool = False,
    panemog_bin: str = "mog",
    demo_run: Mapping[str, Any] | None = None,
    render_mode: str = "ansi",
) -> int:
    """Launch the raw-TTY SGR-1006 Mouse + Truecolor ANSI / optional HD KGP Semantic Zoom TUI."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return 0

    stdin_fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(stdin_fd)
    local_demo = dict(demo_run) if demo_run is not None else None
    ctrl = ZoomController(initial_level=initial_level, render_mode=render_mode)
    gfx_proto = detect_3d_gfx_protocol()
    raster_bin = ensure_3d_raster_binary() if ctrl.render_mode == "hd" else None
    if str(render_mode).lower() == "auto" and (gfx_proto not in ("kitty", "osc1337") or raster_bin is None):
        ctrl.render_mode = "ansi"
    elif ctrl.render_mode == "hd" and raster_bin is None:
        ctrl.render_mode = "ansi"
    hd_client: Native3DRasterClient | None = None
    kgp_active = False
    hd_settle_pending = False
    hd_settle_deadline = 0.0
    coords_cache_key: tuple[int, int, str] | None = None
    coords_cache_val: tuple[dict[str, tuple[float, float, float]], tuple[float, float, float], float] | None = None

    mmb = MacOSMiddleButtonTracker()
    ipc_path = zoom_ipc_path(session)
    last_ipc_ts = 0.0
    buf = b""
    dirty = True
    force_clear = True
    last_dims = (0, 0)
    last_level = ctrl.level
    winch_triggered = False
    prev_winch: Any = None
    has_winch = hasattr(signal, "SIGWINCH")
    if has_winch:
        def _on_winch(_signum: int, _frame: Any) -> None:
            nonlocal winch_triggered
            winch_triggered = True

        try:
            prev_winch = signal.signal(signal.SIGWINCH, _on_winch)
        except ValueError:
            has_winch = False
    mmb_held = False
    cam_moving = False
    anim_start = time.monotonic()
    last_tick = anim_start
    last_pulse_draw = anim_start
    hit_rects: dict[tuple[int, int, int, int], str] = {}
    ordered: list[str] = []
    run: Mapping[str, Any] = {}
    raw_run: Mapping[str, Any] = {}

    def _write(s: str) -> None:
        sys.stdout.write(s)
        sys.stdout.flush()

    def _clear_gfx_if_needed(*, clear_screen: bool = True) -> None:
        nonlocal kgp_active
        if kgp_active:
            _write(clear_kitty_graphics() + ("\x1b[2J\x1b[H" if clear_screen else ""))
            kgp_active = False

    try:
        _write_active_3d_sentinel()
        tty.setraw(stdin_fd)
        _write("\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h")

        while True:
            now_t = time.monotonic()
            dt = max(0.001, min(0.15, now_t - last_tick))
            last_tick = now_t

            if local_demo is None:
                ipc = _read_json_safe(ipc_path)
                ipc_ts = float(ipc.get("ts") or 0.0)
                if ipc_ts > last_ipc_ts:
                    last_ipc_ts = ipc_ts
                    ctrl.apply_ipc(ipc)
                    dirty = True

            raw_run = local_demo if local_demo is not None else load_session_run(session)
            # Re-read stream privacy every frame: draw, filter and steer from the masked
            # copy; actions below still use IDs (and `raw_run` for pane focus).
            # The demo tree is sample data and is never masked.
            run = raw_run if local_demo is not None else stream_view_run(raw_run, session)[1]
            term = shutil.get_terminal_size((100, 30))
            w = max(48, term.columns)
            h = max(14, term.lines)
            if (w, h) != last_dims or winch_triggered or ctrl.level != last_level:
                last_dims = (w, h)
                last_level = ctrl.level
                winch_triggered = False
                force_clear = True
                dirty = True

            is_moving = bool(mmb_held or ctrl.drag_mode or ctrl.auto_orbit)
            if ctrl.level == 3:
                cam_moving = ctrl.cam.step(dt)
                is_moving = is_moving or cam_moving
                if cam_moving:
                    dirty = True
                if hd_settle_pending and not is_moving and now_t >= hd_settle_deadline:
                    hd_settle_pending = False
                    dirty = True
                pulse_interval = 0.16 if ctrl.render_mode == "hd" else 0.085
                if (now_t - last_pulse_draw) >= pulse_interval:
                    last_pulse_draw = now_t
                    dirty = True
            else:
                cam_moving = False
                is_moving = False

            if not run:
                if dirty:
                    _clear_gfx_if_needed(clear_screen=False)
                    _write(
                        format_positioned_frame(
                            [f"Waiting for active Divergence run in '{session}'..."],
                            clear_screen=force_clear,
                        )
                    )
                    force_clear = False
                    dirty = False
                try:
                    r, _, _ = select.select([stdin_fd], [], [], 0.25)
                except InterruptedError:
                    continue
                if r:
                    chunk = os.read(stdin_fd, 4096)
                    evs, buf = parse_input_events(buf + chunk)
                    for ev in evs:
                        if ev.get("key") in ("q", "ESC", "CTRL_C") and not persistent:
                            return 0
                continue

            ordered = ctrl.ordered_ids(run)
            ctrl.ensure_selected(ordered)

            if dirty:
                if ctrl.steer_mode:
                    banner_txt = f"Steer [{ctrl.steer_node_id}] Path {ctrl.steer_mode.upper()}: {ctrl.steer_buf}▌"
                elif ctrl.filter_mode:
                    banner_txt = f"Filter: /{ctrl.filter_query}▌"
                else:
                    banner_txt = ctrl.status_banner
                if ctrl.level == 3 and ctrl.render_mode == "hd":
                    if raster_bin is None:
                        raster_bin = ensure_3d_raster_binary()
                    if raster_bin is not None and hd_client is None:
                        hd_client = Native3DRasterClient(raster_bin)
                    hd_seq_res: tuple[str, dict[tuple[int, int, int, int], str]] | None = None
                    if hd_client is not None and hd_client.available:
                        ckey = (id(run), len(run.get("nodes") or {}), str(run.get("updated_at") or ""))
                        if ckey != coords_cache_key or coords_cache_val is None:
                            coords = compute_3d_tree_coords(run)
                            ys = [c[1] for c in coords.values()]
                            btgt = base_tree_target(coords)
                            fy = (max(ys) + 1.25) if ys else 2.0
                            coords_cache_key = ckey
                            coords_cache_val = (coords, btgt, fy)

                        px_w, px_h = get_terminal_pixel_size(stdin_fd, cols=w, rows=h)
                        if is_moving:
                            px_w = max(640, int(px_w * 0.75))
                            px_h = max(360, int(px_h * 0.75))
                            hd_settle_pending = True
                            hd_settle_deadline = now_t + 0.095
                        target_proto = "osc1337" if gfx_proto == "osc1337" else "kitty"
                        payload = build_3d_scene_payload(
                            run,
                            px_w=px_w,
                            px_h=px_h,
                            cols=w,
                            rows=h,
                            yaw=ctrl.cam.yaw,
                            pitch=ctrl.cam.pitch,
                            cam_dist=ctrl.cam.cam_dist,
                            pan=ctrl.cam.pan_tuple,
                            selected_id=ctrl.selected_id,
                            hovered_id=ctrl.hovered_id,
                            anim_phase=now_t - anim_start,
                            show_pruned=ctrl.show_pruned,
                            auto_orbit=ctrl.auto_orbit,
                            filter_query=ctrl.filter_query,
                            status_banner=banner_txt,
                            show_inspector=ctrl.show_inspector,
                            encode_protocol=target_proto,
                            coords_cache=coords_cache_val,
                        )
                        hd_seq_res = hd_client.render_frame_encoded(payload)

                    if hd_seq_res is not None:
                        seq, hit_rects = hd_seq_res
                        clear_prefix = "\x1b[2J" if (force_clear or not kgp_active) else ""
                        kgp_active = True
                        force_clear = False
                        _write(f"\x1b[?2026h{clear_prefix}\x1b[H{seq}\x1b[?2026l")
                        dirty = False
                    else:
                        ctrl.render_mode = "ansi"
                        ctrl.status_banner = "HD renderer unavailable; using ANSI"
                        banner_txt = ctrl.status_banner

                if dirty:
                    _clear_gfx_if_needed(clear_screen=True)
                    if ctrl.level == 3:
                        lines, tag_grid, hit_rects = render_3d_frame(
                            run,
                            width=w,
                            height=h,
                            yaw=ctrl.cam.yaw,
                            pitch=ctrl.cam.pitch,
                            cam_dist=ctrl.cam.cam_dist,
                            pan=ctrl.cam.pan_tuple,
                            selected_id=ctrl.selected_id,
                            hovered_id=ctrl.hovered_id,
                            anim_phase=now_t - anim_start,
                            show_pruned=ctrl.show_pruned,
                            auto_orbit=ctrl.auto_orbit,
                            filter_query=ctrl.filter_query,
                            status_banner=banner_txt,
                            show_inspector=ctrl.show_inspector,
                            color_mode=ctrl.color_mode,
                            tangent_mode=ctrl.tangent_mode,
                        )
                        ansi_rows = format_ansi_frame(lines, tag_grid, color=True).split("\n")
                    else:
                        lines, hit_rects = render_zoom_frame_lines(
                            run,
                            level=ctrl.level,
                            width=w,
                            height=h,
                            selected_id=ctrl.selected_id,
                            scroll_y=ctrl.scroll_y,
                            show_pruned=ctrl.show_pruned,
                            collapsed=ctrl.collapsed,
                            filter_query=ctrl.filter_query,
                            filter_mode=ctrl.filter_mode,
                            status_banner=ctrl.status_banner,
                        )
                        ansi_rows = _render_2d_ansi_lines(lines)

                    _write(format_positioned_frame(ansi_rows, clear_screen=force_clear))
                    force_clear = False
                    dirty = False

            wait_s = 0.016 if (mmb_held or ctrl.drag_mode or cam_moving) else (0.035 if ctrl.level == 3 else 0.18)
            try:
                ready, _, _ = select.select([stdin_fd], [], [], wait_s)
            except InterruptedError:
                continue

            if ctrl.level == 3:
                mmb_held, mdx, mdy = mmb.poll()
                if mmb_held and (abs(mdx) > 1e-6 or abs(mdy) > 1e-6):
                    if (time.monotonic() - ctrl.last_sgr_pan_ts) > 0.12:
                        ctrl.auto_orbit = False
                        ctrl.cam.cancel_motion()
                        ctrl.status_banner = ""
                        ctrl.cam.pan(mdx, mdy)
                        dirty = True

            if not ready:
                if ctrl.level == 3 and ctrl.auto_orbit and not mmb_held:
                    ctrl.cam.orbit(1.1, 0.0)
                    dirty = True
                continue

            chunk = os.read(stdin_fd, 4096)
            if not chunk:
                continue
            for _ in range(8):
                r_more, _, _ = select.select([stdin_fd], [], [], 0.0)
                if not r_more:
                    break
                more_chunk = os.read(stdin_fd, 4096)
                if not more_chunk:
                    break
                chunk += more_chunk
            evs, buf = parse_input_events(buf + chunk)
            for ev in evs:
                prev_hover = ctrl.hovered_id
                action = ctrl.handle_event(ev, run, hit_rects, ordered, h)
                if not (ev.get("type") == "mouse" and (int(ev.get("cb") or 0) & 35) == 35 and ctrl.hovered_id == prev_hover):
                    dirty = True
                if action == "quit":
                    return 0
                if action == "back":
                    if persistent and local_demo is None:
                        target_tab = str(
                            (run.get("nodes") or {}).get(ctrl.selected_id, {}).get("tab_name") or "live-1"
                        )
                        go_to_tab_name(session, target_tab)
                    else:
                        return 0
                elif action == "dive" and ctrl.selected_id:
                    if local_demo is None:
                        focus_branch_node(raw_run, ctrl.selected_id)
                        if not persistent:
                            return 0
                    else:
                        ninfo = (local_demo.get("nodes") or {}).get(ctrl.selected_id) or {}
                        ctrl.status_banner = (
                            f"▶ Opened [{ctrl.selected_id}] {ninfo.get('title', '')} "
                            f"(live mode jumps to {ninfo.get('tab_name', 'live-1')} · {ninfo.get('pane_id', '')})"
                        )
                elif action == "prune" and ctrl.selected_id:
                    if local_demo is not None:
                        local_demo["nodes"][ctrl.selected_id]["status"] = "pruned"
                    else:
                        prune_branch(run["run_id"], ctrl.selected_id, subtree=False)
                elif action == "prune_subtree" and ctrl.selected_id:
                    if local_demo is not None:
                        local_demo["nodes"][ctrl.selected_id]["status"] = "pruned"
                    else:
                        prune_branch(run["run_id"], ctrl.selected_id, subtree=True)
                elif action == "split" and ctrl.selected_id and local_demo is None:
                    execute_split(run["run_id"], ctrl.selected_id, panemog_bin=panemog_bin)
                elif action == "steer_save" and ctrl.steer_node_id:
                    nid_st = ctrl.steer_node_id
                    pa = ctrl.steer_prompt_a
                    pb = ctrl.steer_prompt_b
                    if pa and pb:
                        if local_demo is not None:
                            nref = (local_demo.get("nodes") or {}).get(nid_st)
                            if isinstance(nref, dict):
                                ta = " ".join(pa.split()[:4])[:40]
                                tb = " ".join(pb.split()[:4])[:40]
                                nref["pending_split"] = {
                                    "question": f"{ta} vs {tb}",
                                    "A": {"title": ta, "prompt": pa},
                                    "B": {"title": tb, "prompt": pb},
                                }
                                if nref.get("status") == "active":
                                    nref["status"] = "waiting_split"
                            ctrl.status_banner = f"Steered [{nid_st}] (demo) - press [y] to fork"
                        else:
                            steer_pending_split(run["run_id"], nid_st, prompt_a=pa, prompt_b=pb)
                            ctrl.status_banner = f"Steered [{nid_st}] - press [y] to fork"
                    else:
                        ctrl.status_banner = "Steer skipped: both Path A and Path B prompts required"
                elif action == "merge" and ctrl.merge_pair:
                    na_id, nb_id = ctrl.merge_pair
                    ctrl.merge_pair = None
                    if local_demo is not None:
                        demo_nodes = local_demo.setdefault("nodes", {})
                        m_idx = 1
                        while f"M{m_idx}" in demo_nodes:
                            m_idx += 1
                        mid = f"M{m_idx}"
                        demo_nodes[mid] = {
                            "node_id": mid,
                            "parent_id": na_id,
                            "merged_from": [na_id, nb_id],
                            "choice_slot": "M",
                            "title": f"Merge {na_id}+{nb_id}",
                            "status": "active",
                            "lane": "main",
                            "cluster_id": 0,
                            "topic": "Synthesis",
                            "snippet": f"Synthesizing {na_id} and {nb_id}",
                            "agent": "agy",
                            "turn_count": 1,
                        }
                        ctrl.selected_id = mid
                        ctrl.status_banner = f"Merged [{na_id}+{nb_id}] -> [{mid}] (demo)"
                    else:
                        mres = merge_branches(run["run_id"], na_id, nb_id, panemog_bin=panemog_bin)
                        ctrl.selected_id = mres["node_id"]
                        ctrl.status_banner = f"Merged [{na_id}+{nb_id}] -> [{mres['node_id']}]"
                elif action == "crown" and ctrl.selected_id:
                    if local_demo is not None:
                        for n in local_demo["nodes"].values():
                            if n.get("status") == "crowned":
                                n["status"] = "active"
                        local_demo["nodes"][ctrl.selected_id]["status"] = "crowned"
                        local_demo["crowned_node_id"] = ctrl.selected_id
                    else:
                        crown_branch(run["run_id"], ctrl.selected_id, close_losers=True, open_graphic=True)
                elif action == "pause" and ctrl.selected_id and local_demo is None:
                    toggle_pause_branch(run["run_id"], ctrl.selected_id)
                elif action == "stop_run":
                    if local_demo is not None:
                        ctrl.status_banner = "Killswitch triggered (demo preview)"
                    else:
                        stop_divergence_run(str(run.get("run_id") or ""), session=session)
                        return 0
                elif action == "graph":
                    from panemog.divergence_render import render_and_save_run

                    res = render_and_save_run(run, fmt="all", open_png=True)
                    ctrl.status_banner = f"Saved PNG -> {res.get('png_path', '')}"
                elif action == "audit":
                    from panemog.divergence_audit import heuristic_audit_run, maybe_spawn_divergence_audit

                    if local_demo is not None:
                        res_aud = heuristic_audit_run(local_demo)
                        local_demo["topic_clusters"] = res_aud["clusters"]
                        for n_id, meta in res_aud["nodes"].items():
                            if n_id in local_demo.get("nodes", {}):
                                local_demo["nodes"][n_id].update(meta)
                        ctrl.color_mode = "lane"
                        ctrl.status_banner = "Demo tree audited (local)"
                    else:
                        maybe_spawn_divergence_audit(str(run.get("run_id") or ""), panemog_bin=panemog_bin, force=True)
                        ctrl.color_mode = "lane"
                        ctrl.status_banner = "Auditing tree lanes & topics..."
    except KeyboardInterrupt:
        return 0
    finally:
        if has_winch and prev_winch is not None:
            try:
                signal.signal(signal.SIGWINCH, prev_winch)
            except Exception:
                pass
        _clear_active_3d_sentinel()
        if hd_client is not None:
            hd_client.close()
        try:
            _clear_gfx_if_needed(clear_screen=False)
            _write("\x1b[?1006l\x1b[?1003l\x1b[?1002l\x1b[?1000l\x1b[?25h\x1b[?7h\x1b[?1049l")
        except Exception:
            pass
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_attrs)
