"""Experimental Divergence mode: 128-branch A/B agent tree exploration & semantic zoom."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from panemog.agent_context import inject_command_context
from panemog.config import get_agent_config, load_config
from panemog.harnesses import get_harness_spec, uses_generic_watcher
from panemog.layout import (
    generate_balance_layout_kdl,
    kdl_escape,
    render_layout_mousebinds_kdl,
)
from panemog.state import (
    load_pane_state,
    log,
    normalize_pane_id,
    save_pane_state,
    state_dir,
)
from panemog.timing import transition_status
from panemog.watcher import ensure_agy_watcher
from panemog.worktrees import create_worktree, find_repo_root
from panemog.zellij import (
    check_zellij,
    close_pane,
    current_tab_info,
    delete_session,
    dump_screen,
    focus_pane_id,
    focused_client_pane_id,
    go_to_tab_name,
    list_panes,
    list_sessions,
    list_tabs,
    new_pane,
    new_tab,
    override_layout,
    rename_pane,
    write_bytes,
    write_chars,
)

DEFAULT_SESSION_BASE = "diverge"
DEFAULT_MAX_BRANCHES = 128
DEFAULT_MAX_DEPTH = 3
DEFAULT_MAX_LIVE = 6
DEFAULT_PANES_PER_TAB = 6
TREE_TAB_NAME = "tree"

_FENCED_BLOCK_RE = re.compile(
    r"```(?:(?P<lang>[A-Za-z0-9_-]+)[ \t]*)?\r?\n(?P<body>.*?)```",
    re.DOTALL,
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

_VALID_STATUSES = frozenset(
    {"active", "waiting_split", "paused", "split", "pruned", "crowned"}
)

_HARNESS_BADGES: dict[str, str] = {
    "agy": "AGY",
    "claude": "CC",
    "codex": "CDX",
    "opencode": "OC",
    "cursor": "CUR",
    "grok": "GRK",
}


def resolve_harness_name(agent: str, *, cfg: Mapping[str, Any] | None = None) -> str:
    """Resolve alias/executable into canonical harness name."""
    spec = get_harness_spec(agent, cfg=dict(cfg) if cfg is not None else None)
    return str(spec.get("name") or agent or "").strip().lower()


def resolve_panemog_argv(panemog_cmd: str, *subargs: str) -> list[str]:
    """Return a directly executable argv list for invoking a panemog subcommand."""
    cand = str(panemog_cmd or "").strip()
    if cand:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return [cand, *subargs]
        if "/" not in cand:
            found_bare = shutil.which(cand)
            if found_bare and os.path.isfile(found_bare) and os.access(found_bare, os.X_OK):
                return [found_bare, *subargs]
    for fallback in (
        shutil.which("mog"),
        str(Path.home() / ".local" / "bin" / "mog"),
        shutil.which("panemog"),
        str(Path.home() / ".local" / "bin" / "panemog"),
    ):
        if fallback and os.path.isfile(fallback) and os.access(fallback, os.X_OK):
            return [fallback, *subargs]
    return [sys.executable, "-m", "panemog", *subargs]


def divergence_root_dir() -> Path:
    """Return root directory for persisted Divergence runs and zoom IPC state."""
    override = os.environ.get("PANEMOG_DIVERGENCE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "share" / "panemog" / "divergence"


def _safe_component(value: str, fallback: str = "default") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (value or "").strip()).strip("._-")
    return cleaned or fallback


def run_dir(run_id: str) -> Path:
    return divergence_root_dir() / _safe_component(run_id, "run")


def run_state_path(run_id: str) -> Path:
    return run_dir(run_id) / "state.json"


def session_pointer_path(session: str) -> Path:
    return divergence_root_dir() / f"session-{_safe_component(session, 'diverge')}.json"


def zoom_ipc_path(session: str) -> Path:
    return divergence_root_dir() / f"zoom-{_safe_component(session, 'diverge')}.json"


@contextlib.contextmanager
def _locked_file(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with open(lock_path, "a+", encoding="utf-8") as lock_fp:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, sort_keys=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_run(run_id: str) -> dict[str, Any]:
    """Load a Divergence run state dictionary by ``run_id``."""
    return _read_json_safe(run_state_path(run_id))


def save_run(run: Mapping[str, Any]) -> Path:
    """Persist ``run`` atomically and refresh its session pointer."""
    run_id = str(run.get("run_id") or "").strip()
    if not run_id:
        raise ValueError("run_id is required")
    path = run_state_path(run_id)
    with _locked_file(path):
        _write_json_atomic(path, run)
    session = str(run.get("session") or "").strip()
    if session:
        ptr = session_pointer_path(session)
        with _locked_file(ptr):
            _write_json_atomic(
                ptr,
                {
                    "run_id": run_id,
                    "session": session,
                    "updated": time.time(),
                    "ended_at": run.get("ended_at"),
                },
            )
    return path


def update_run(run_id: str, mutator: Callable[[dict[str, Any]], Any]) -> tuple[dict[str, Any], Any]:
    """Lock ``run_id``'s state file across read-modify-write."""
    path = run_state_path(run_id)
    with _locked_file(path):
        run = _read_json_safe(path)
        if not run:
            raise FileNotFoundError(f"Divergence run {run_id!r} not found")
        result = mutator(run)
        _write_json_atomic(path, run)
    session = str(run.get("session") or "").strip()
    if session:
        ptr = session_pointer_path(session)
        with _locked_file(ptr):
            _write_json_atomic(
                ptr,
                {
                    "run_id": run_id,
                    "session": session,
                    "updated": time.time(),
                    "ended_at": run.get("ended_at"),
                },
            )
    return run, result


def has_active_divergence(session: str) -> bool:
    """Fast O(1) check used by hooks to skip non-divergence sessions cleanly."""
    clean = (session or "").strip()
    if not clean:
        return False
    ptr = _read_json_safe(session_pointer_path(clean))
    if not ptr:
        return False
    if ptr.get("ended_at") is not None:
        return False
    return bool(ptr.get("run_id"))


def load_session_run(session: str) -> dict[str, Any]:
    """Resolve the most recent Divergence run for ``session``."""
    clean = (session or "").strip()
    if clean:
        ptr = _read_json_safe(session_pointer_path(clean))
        rid = str(ptr.get("run_id") or "").strip()
        if rid:
            run = load_run(rid)
            if run:
                return run
    runs = list_runs(session=clean or None)
    return runs[0] if runs else {}


def list_runs(*, session: str | None = None) -> list[dict[str, Any]]:
    """List persisted Divergence runs newest-first."""
    root = divergence_root_dir()
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for child in root.iterdir():
        if not child.is_dir():
            continue
        data = _read_json_safe(child / "state.json")
        if not data or not data.get("run_id"):
            continue
        if session and str(data.get("session") or "") != session:
            continue
        found.append(data)
    found.sort(key=lambda r: float(r.get("created_at") or 0.0), reverse=True)
    return found


def child_node_id(parent_id: str, slot: str) -> str:
    """Return deterministic lineage node ID for child slot ``'A'`` or ``'B'``."""
    clean_slot = slot.strip().upper()
    if clean_slot not in ("A", "B"):
        raise ValueError(f"Invalid branch slot: {slot!r}")
    if parent_id == "root":
        return clean_slot
    return f"{parent_id}{clean_slot}"


def node_depth(node_id: str) -> int:
    """Return tree depth (`root` -> 0, `A` -> 1, `AB` -> 2)."""
    if not node_id or node_id == "root":
        return 0
    return len(node_id)


def lineage_path(nodes: Mapping[str, Mapping[str, Any]], node_id: str) -> list[str]:
    """Return ordered lineage from `root` to `node_id`."""
    chain: list[str] = []
    seen: set[str] = set()
    cur: str | None = node_id
    while cur and cur not in seen and cur in nodes:
        seen.add(cur)
        chain.append(cur)
        cur = nodes[cur].get("parent_id")
    chain.reverse()
    return chain


def children_of(nodes: Mapping[str, Mapping[str, Any]], parent_id: str) -> list[str]:
    """Return ordered `[A_child, B_child]` existing child IDs for ``parent_id``."""
    out: list[str] = []
    for slot in ("A", "B"):
        cid = child_node_id(parent_id, slot)
        if cid in nodes:
            out.append(cid)
    extra = [
        nid
        for nid, node in nodes.items()
        if node.get("parent_id") == parent_id and nid not in out
    ]
    return out + sorted(extra)


def descendant_ids(nodes: Mapping[str, Mapping[str, Any]], node_id: str) -> list[str]:
    """Return all descendant node IDs under ``node_id`` in breadth-first order."""
    out: list[str] = []
    queue = list(children_of(nodes, node_id))
    seen: set[str] = {node_id}
    while queue:
        cur = queue.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        queue.extend(children_of(nodes, cur))
    return out


def active_node_count(run: Mapping[str, Any]) -> int:
    """Return count of non-pruned nodes currently registered in ``run``."""
    nodes = run.get("nodes") or {}
    return sum(
        1
        for node in nodes.values()
        if isinstance(node, Mapping) and str(node.get("status") or "") != "pruned"
    )


def live_pane_nodes(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return active/waiting/paused/crowned leaf nodes currently owning a pane."""
    nodes = run.get("nodes") or {}
    out = [
        dict(node)
        for node in nodes.values()
        if isinstance(node, Mapping)
        and str(node.get("status") or "") in ("active", "waiting_split", "paused", "crowned")
        and str(node.get("pane_id") or "").strip()
    ]
    out.sort(key=lambda n: (int(n.get("tab_index") or 1), str(n.get("node_id") or "")))
    return out


def format_branch_pane_title(node_id: str, title: str, status: str = "active") -> str:
    """Format a compact Zellij pane title with lineage coordinate & status glyph."""
    clean_title = " ".join(str(title or "Branch").split())
    if status == "crowned":
        badge = f"★{node_id}"
    elif status == "paused":
        badge = f"{node_id}⏸"
    elif status == "waiting_split":
        badge = f"{node_id}⚡"
    elif status == "pruned":
        badge = f"✕{node_id}"
    else:
        badge = node_id
    prefix = f"[{badge}] "
    max_title = max(6, 30 - len(prefix))
    if len(clean_title) > max_title:
        clean_title = clean_title[: max_title - 1].rstrip() + "…"
    return f"{prefix}{clean_title}"


_STREAM_SAFE_AGENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
# Node fields that carry prompts, model output or audit prose: dropped in stream mode.
_STREAM_NODE_TEXT = (
    "question",
    "prompt",
    "last_excerpt",
    "parent_question",
    "parent_excerpt",
    "lane_reason",
)
# Node fields that name a folder, worktree or branch: blanked in stream mode.
_STREAM_NODE_PATHS = ("cwd", "worktree_path", "worktree_branch")


def stream_view_redacted(session: str | None) -> bool:
    """Re-read stream privacy (``mog redact``) for a Divergence view; failures count as off."""
    try:
        from panemog.redact import stream_redacted

        return stream_redacted(session)
    except Exception:
        return False


def stream_node_label(node_id: str, agent: str = "") -> str:
    """Masked node title for stream mode: the node ID plus a safe agent name, nothing else."""
    clean_agent = str(agent or "").strip()
    if _STREAM_SAFE_AGENT_RE.fullmatch(clean_agent):
        return f"{node_id} · {clean_agent}"
    return str(node_id)


def mask_run_for_stream(run: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep copy of ``run`` that is safe to draw or print in stream mode.

    Node titles become ``<node id> · <agent>``; prompts, questions, excerpts and audit
    reasons are dropped; snippets become one ``hidden in stream mode`` line; folders,
    worktree paths, branches and topic names are hidden. IDs, statuses, agents, turn
    counts, tabs and pane IDs stay so every action still targets the right node.
    """
    from panemog.redact import STREAM_HIDDEN

    out: dict[str, Any] = json.loads(json.dumps(run, default=str))
    if out.get("root_cwd"):
        out["root_cwd"] = ""
    clusters = out.get("topic_clusters")
    if isinstance(clusters, dict):
        out["topic_clusters"] = {str(k): f"topic {k}" for k in clusters}
    nodes = out.get("nodes")
    if not isinstance(nodes, dict):
        return out
    for nid, node in nodes.items():
        if not isinstance(node, dict):
            continue
        had_text = any(
            str(node.get(key) or "").strip() for key in ("snippet", "last_excerpt", "prompt")
        )
        node["title"] = stream_node_label(str(nid), str(node.get("agent") or ""))
        if "snippet" in node or had_text:
            node["snippet"] = STREAM_HIDDEN if had_text else ""
        for key in _STREAM_NODE_TEXT + _STREAM_NODE_PATHS:
            if node.get(key):
                node[key] = ""
        if node.get("topic"):
            node["topic"] = f"topic {node.get('cluster_id', '?')}"
        pending = node.get("pending_split")
        if isinstance(pending, dict):
            masked_pending: dict[str, Any] = dict(pending)
            if masked_pending.get("question"):
                masked_pending["question"] = ""
            for slot in ("A", "B"):
                choice = masked_pending.get(slot)
                if isinstance(choice, dict):
                    masked_pending[slot] = {**choice, "title": f"Path {slot}", "prompt": ""}
            node["pending_split"] = masked_pending
    return out


def stream_view_run(run: Mapping[str, Any], session: str | None = None) -> tuple[bool, Mapping[str, Any]]:
    """Return ``(redacted, run to draw)``: the masked copy under stream privacy, else ``run``."""
    if not run:
        return False, run
    sess = session if session is not None else str(run.get("session") or "") or None
    if stream_view_redacted(sess):
        return True, mask_run_for_stream(run)
    return False, run


def _shown_branch_title(session: str | None, node_id: str, title: str, status: str = "active") -> str:
    """Pane title for a branch pane; under stream privacy the task title is replaced."""
    if stream_view_redacted(session):
        return format_branch_pane_title(node_id, "branch", status)
    return format_branch_pane_title(node_id, title, status)


def render_divergence_directive(
    node_id: str,
    depth: int,
    max_depth: int,
    *,
    mode: str = "idea",
) -> str:
    """Return the compact Divergence A/B split instruction appended to agent turns."""
    if depth >= max_depth:
        return (
            f"[Panemog Divergence · branch={node_id} · max depth {max_depth} reached] "
            "Synthesize this leaf cleanly and state whether it is ready to crown as the winner."
        )
    mode_hint = (
        "Keep paths distinct on design/architecture tradeoffs."
        if mode == "idea"
        else "Keep paths distinct so each branch edits cleanly in isolation."
    )
    return (
        f"[Panemog Divergence · branch={node_id} · depth={depth}/{max_depth}] "
        f"You are running inside Panemog Divergence mode. {mode_hint} "
        "ALWAYS end your reply with EXACTLY ONE fenced `mog-diverge` JSON block proposing two distinct, "
        "meaningful next directions (Path A and Path B) so Panemog can fork them in parallel:\n"
        "```mog-diverge\n"
        '{"question": "Short fork decision", "A": {"title": "2-4 word A", "prompt": "Self-contained next turn for path A"}, '
        '"B": {"title": "2-4 word B", "prompt": "Self-contained next turn for path B"}}\n'
        "```"
    )


def _try_parse_json_candidate(raw_body: str) -> dict[str, Any] | None:
    stripped = raw_body.strip()
    if not stripped:
        return None
    candidates = [stripped]
    # Tolerate soft line wraps introduced by terminal screen dumps inside JSON strings.
    collapsed = re.sub(r"\r?\n\s*", " ", stripped)
    if collapsed != stripped:
        candidates.append(collapsed)
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _clean_choice(raw_choice: Any) -> dict[str, str] | None:
    if isinstance(raw_choice, str):
        text = " ".join(raw_choice.split())
        if not text:
            return None
        title = " ".join(text.split()[:4])[:40]
        return {"title": title, "prompt": text}
    if not isinstance(raw_choice, Mapping):
        return None
    title = " ".join(str(raw_choice.get("title") or "").split())[:40]
    prompt = str(raw_choice.get("prompt") or "").strip()
    if not title and prompt:
        title = " ".join(prompt.split()[:4])[:40]
    if not title or not prompt:
        return None
    return {"title": title, "prompt": prompt}


def parse_divergence_block(text: str) -> dict[str, Any] | None:
    """Extract and validate the latest ``mog-diverge`` JSON proposal from ``text``."""
    cleaned_text = _ANSI_RE.sub("", text or "")
    matches = list(_FENCED_BLOCK_RE.finditer(cleaned_text))
    for match in reversed(matches):
        lang = (match.group("lang") or "").strip().lower()
        body = match.group("body") or ""
        if lang and lang not in ("mog-diverge", "diverge", "json"):
            continue
        obj = _try_parse_json_candidate(body)
        if not obj:
            continue
        if lang != "mog-diverge" and not (
            "A" in obj and "B" in obj and "question" in obj
        ):
            continue
        choice_a = _clean_choice(obj.get("A") or obj.get("a"))
        choice_b = _clean_choice(obj.get("B") or obj.get("b"))
        if not choice_a or not choice_b:
            continue
        question = " ".join(str(obj.get("question") or "").split())[:140]
        canonical = json.dumps(
            {"question": question, "A": choice_a, "B": choice_b},
            sort_keys=True,
        )
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        return {
            "question": question or f"{choice_a['title']} vs {choice_b['title']}",
            "A": choice_a,
            "B": choice_b,
            "fingerprint": fingerprint,
        }
    return None


def extract_latest_snippet(text: str, max_chars: int = 84) -> str:
    """Extract the most informative single-line summary from agent output."""
    cleaned = _ANSI_RE.sub("", text or "")
    cleaned = _FENCED_BLOCK_RE.sub("", cleaned)
    for raw_line in reversed(cleaned.splitlines()):
        line = " ".join(raw_line.strip().lstrip("•-*#> ").split())
        if len(line) < 4:
            continue
        if set(line) <= set("-=_~─━═│┃╔╗╚╝"):
            continue
        if len(line) <= max_chars:
            return line
        return line[: max_chars - 1].rstrip() + "…"
    return ""


def _read_last_jsonl_assistant_text(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for raw_line in reversed(lines):
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            entry = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or entry.get("type") or "").lower()
        source = str(entry.get("source") or "").lower()
        msg = entry.get("message") if isinstance(entry.get("message"), dict) else entry
        msg_role = str(msg.get("role") or role or "").lower()
        if msg_role not in ("assistant", "model", "planner_response") and source != "model":
            continue
        content = msg.get("content") or msg.get("text") or entry.get("text")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") in ("text", "output_text", None):
                    txt = item.get("text") or item.get("content") or ""
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt)
                elif isinstance(item, str) and item.strip():
                    parts.append(item)
            if parts:
                return "\n".join(parts)
    return ""


def read_latest_assistant_text(
    agent: str,
    *,
    session: str,
    pane_id: str,
    harness_session_id: str = "",
    transcript_path: str = "",
) -> str:
    """Read latest assistant turn from structured transcript or Zellij screen dump."""
    canon = resolve_harness_name(agent)
    if transcript_path:
        txt = _read_last_jsonl_assistant_text(Path(transcript_path).expanduser())
        if txt:
            return txt
    if canon == "agy" and harness_session_id:
        agy_log = (
            Path.home()
            / ".gemini"
            / "antigravity-cli"
            / "brain"
            / harness_session_id
            / ".system_generated"
            / "logs"
            / "transcript.jsonl"
        )
        txt = _read_last_jsonl_assistant_text(agy_log)
        if txt:
            return txt
    return dump_screen(session, pane_id, full=True)


def build_transcript_handoff_seed(
    agent: str,
    run: Mapping[str, Any],
    parent_node: Mapping[str, Any],
    choice_b: Mapping[str, str],
    *,
    parent_excerpt: str = "",
    max_chars: int = 2800,
) -> str:
    """Synthesize a compact context seed for harnesses forked without `--fork`."""
    nodes = run.get("nodes") or {}
    parent_id = str(parent_node.get("node_id") or "root")
    child_id = child_node_id(parent_id, "B")
    chain = lineage_path(nodes, parent_id) + [child_id]
    trail_titles = [
        f"{nid}: {nodes[nid].get('title', '')}" if nid in nodes else f"{nid}: {choice_b.get('title', '')}"
        for nid in chain
    ]
    mode = str(run.get("mode") or "idea")
    max_depth = int(run.get("max_depth") or DEFAULT_MAX_DEPTH)
    directive = render_divergence_directive(child_id, node_depth(child_id), max_depth, mode=mode)

    excerpt = _FENCED_BLOCK_RE.sub("", parent_excerpt or "").strip()
    if len(excerpt) > 900:
        excerpt = "…\n" + excerpt[-900:]

    parts = [
        f"[Panemog Divergence · Forked Branch {child_id} ({agent})]",
        f"Lineage: {' -> '.join(trail_titles)}",
    ]
    question = str(choice_b.get("question") or parent_node.get("last_question") or "").strip()
    if question:
        parts.append(f"Split question: {question}")
    if excerpt:
        parts.append(f"Parent context summary:\n{excerpt}")
    parts.append(f"Your Path B Assignment ({choice_b['title']}):\n{choice_b['prompt']}")
    parts.append(directive)
    seed = "\n\n".join(parts)
    if len(seed) <= max_chars:
        return seed
    head, tail = seed.rsplit("Your Path B Assignment", 1)
    budget = max(200, max_chars - len("Your Path B Assignment" + tail) - 32)
    return head[:budget].rstrip() + "\n…\n\nYour Path B Assignment" + tail


def build_fork_command(
    agent: str,
    *,
    parent_session_id: str,
    b_prompt: str,
    directive: str,
    handoff_seed: str,
    cfg: Mapping[str, Any] | None = None,
) -> list[str]:
    """Build the harness-accurate CLI invocation to launch Branch B."""
    canon = resolve_harness_name(agent, cfg=cfg)
    agent_cfg = get_agent_config(dict(cfg or {}), agent)
    base_cmd = list(agent_cfg.get("command") or [canon]) + list(agent_cfg.get("args") or [])
    exe = base_cmd[0] if base_cmd else canon
    combined_b = f"{b_prompt.strip()}\n\n{directive}"

    if canon == "claude":
        if parent_session_id:
            return [
                exe,
                "--resume",
                parent_session_id,
                "--fork-session",
                "--append-system-prompt",
                directive,
                b_prompt.strip(),
            ]
        return [exe, "--append-system-prompt", directive, handoff_seed]

    if canon == "codex":
        if parent_session_id:
            return [exe, "fork", parent_session_id, combined_b]
        return [exe, "fork", "--last", combined_b]

    if canon == "opencode":
        if parent_session_id:
            return [exe, "-s", parent_session_id, "--fork", "--prompt", combined_b]
        return [exe, "--prompt", handoff_seed]

    if canon == "grok":
        return [exe, "-c", "--fork-session", combined_b]

    if canon == "agy":
        return [exe, "-i", handoff_seed]

    if canon == "cursor":
        cur_exe = exe if "cursor" in os.path.basename(exe) or exe == "agent" else "cursor-agent"
        return [cur_exe, handoff_seed]

    return [*base_cmd, handoff_seed]


def _next_available_session_name(base: str, existing: Mapping[str, bool]) -> str:
    clean = _safe_component(base, DEFAULT_SESSION_BASE)
    if clean not in existing:
        return clean
    idx = 2
    while f"{clean}-{idx}" in existing:
        idx += 1
    return f"{clean}-{idx}"


def generate_diverge_layout_kdl(
    session: str,
    run_id: str,
    agent: str,
    cwd: str,
    panemog_bin: str,
    *,
    config_override: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Build a 2-tab Zellij KDL layout: ``live-1`` (root pane) and ``tree`` (zoom TUI)."""
    root_args = [
        '"diverge"',
        '"_root"',
        '"--run"',
        f'"{kdl_escape(run_id)}"',
    ]
    zoom_args = [
        '"diverge"',
        '"zoom"',
        '"--session"',
        f'"{kdl_escape(session)}"',
        '"--persistent"',
    ]
    if config_override:
        cfg_pair = ['"--config"', f'"{kdl_escape(str(config_override))}"']
        root_args.extend(cfg_pair)
        zoom_args.extend(cfg_pair)

    title = format_branch_pane_title("root", "Root exploration", "active")
    lines = [
        "layout {",
        "    default_tab_template {",
        "        children",
        '        pane size=1 borderless=true {',
        '            plugin location="compact-bar"',
        "        }",
        "    }",
        '    tab name="live-1" focus=true {',
        f'        pane name="{kdl_escape(title)}" cwd="{kdl_escape(cwd)}" command="{kdl_escape(panemog_bin)}" {{',
        f"            args {' '.join(root_args)}",
        "        }",
        "    }",
        f'    tab name="{TREE_TAB_NAME}" {{',
        f'        pane name="Divergence Tree" cwd="{kdl_escape(cwd)}" command="{kdl_escape(panemog_bin)}" {{',
        f"            args {' '.join(zoom_args)}",
        "        }",
        "    }",
        "}",
    ]
    mousebinds_lines = render_layout_mousebinds_kdl(cfg)
    if mousebinds_lines:
        lines.append("")
        lines.extend(mousebinds_lines)
    return "\n".join(lines) + "\n"


def _apply_dirty_diff_to_worktree(src_dir: Path, dst_dir: Path) -> None:
    """Copy uncommitted changes from ``src_dir`` into ``dst_dir`` cleanly."""
    try:
        diff = subprocess.run(
            ["git", "-C", str(src_dir), "diff", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if diff.returncode == 0 and diff.stdout.strip():
            subprocess.run(
                ["git", "-C", str(dst_dir), "apply", "--allow-empty", "--whitespace=nowarn", "-"],
                input=diff.stdout,
                capture_output=True,
                text=True,
                timeout=10,
            )
    except (OSError, subprocess.SubprocessError):
        pass


def _create_branch_worktree(
    run: Mapping[str, Any],
    parent_cwd: str,
    branch_node_id: str,
) -> tuple[str, str]:
    """Create an isolated git worktree when in ``code`` mode inside a git repository."""
    if str(run.get("mode") or "idea") != "code":
        return parent_cwd, ""
    src_path = Path(parent_cwd).expanduser()
    repo_root = find_repo_root(src_path)
    if repo_root is None:
        return parent_cwd, ""
    short_run = _safe_component(str(run.get("run_id") or "")[:12], "run")
    git_branch = f"diverge/{short_run}/{branch_node_id.lower()}"
    base_dir = divergence_root_dir() / _safe_component(str(run.get("run_id") or ""), "run") / "worktrees"
    try:
        wt_path, created = create_worktree(repo_root, git_branch, base_dir=base_dir)
    except Exception as exc:
        log(f"diverge worktree skipped for {branch_node_id}: {exc!r}")
        return parent_cwd, ""
    if created and src_path.resolve() != wt_path.resolve():
        _apply_dirty_diff_to_worktree(src_path, wt_path)
    return str(wt_path), git_branch


def _tab_pane_counts(session: str) -> tuple[dict[str, int], dict[int, str]]:
    tabs = list_tabs(session)
    panes = list_panes(session)
    tab_names_by_pos: dict[int, str] = {}
    counts: dict[str, int] = {}
    for tab in tabs:
        name = str(tab.get("name") or "")
        pos = tab.get("position")
        if name.startswith("live-") and pos is not None:
            tab_names_by_pos[int(pos)] = name
            counts[name] = 0
    for pane in panes:
        if pane.get("is_plugin") or pane.get("is_floating") or pane.get("is_suppressed"):
            continue
        pos = pane.get("tab_position")
        if pos is not None and int(pos) in tab_names_by_pos:
            tname = tab_names_by_pos[int(pos)]
            counts[tname] = counts.get(tname, 0) + 1
    return counts, tab_names_by_pos


def _pick_live_tab(session: str, panes_per_tab: int, run: Mapping[str, Any]) -> tuple[str, int, bool]:
    """Return ``(tab_name, tab_index, needs_new_tab)`` for spawning Branch B."""
    counts, _ = _tab_pane_counts(session)
    if counts:
        live_tabs: list[tuple[int, str]] = []
        for tname in counts:
            try:
                idx = int(tname.split("-", 1)[1])
            except (IndexError, ValueError):
                idx = 1
            live_tabs.append((idx, tname))
        live_tabs.sort()
        for idx, tname in live_tabs:
            if counts[tname] < panes_per_tab:
                return tname, idx, False
        next_idx = live_tabs[-1][0] + 1
        return f"live-{next_idx}", next_idx, True

    # Fallback purely from run state (helpful in tests or before tabs queryable)
    per_tab: dict[int, int] = {}
    for node in (run.get("nodes") or {}).values():
        if str(node.get("status") or "") not in ("pruned", "split") and str(node.get("pane_id") or ""):
            tidx = int(node.get("tab_index") or 1)
            per_tab[tidx] = per_tab.get(tidx, 0) + 1
    idx = 1
    while per_tab.get(idx, 0) >= panes_per_tab:
        idx += 1
    return f"live-{idx}", idx, idx not in per_tab


def _balance_tab(session: str, tab_name: str, cfg: Mapping[str, Any]) -> None:
    try:
        go_to_tab_name(session, tab_name)
        panes = list_panes(session)
        tabs = list_tabs(session)
        target_pos = next((t.get("position") for t in tabs if t.get("name") == tab_name), None)
        tiled = [
            p
            for p in panes
            if not p.get("is_plugin")
            and not p.get("is_floating")
            and not p.get("is_suppressed")
            and (target_pos is None or p.get("tab_position") == target_pos)
        ]
        if len(tiled) >= 2:
            compact_bar = bool(cfg.get("grid", {}).get("compact_bar", True))
            kdl = generate_balance_layout_kdl(len(tiled), compact_bar=compact_bar)
            override_layout(
                session,
                kdl,
                apply_only_to_active_tab=True,
                retain_existing_terminal_panes=True,
                retain_existing_plugin_panes=False,
            )
    except Exception:
        pass


def _resolve_node_for_pane_or_id(
    run: Mapping[str, Any],
    *,
    node_id: str | None = None,
    pane_id: str | None = None,
) -> str | None:
    nodes = run.get("nodes") or {}
    if node_id:
        clean = node_id.strip()
        if clean in nodes:
            return clean
        up = clean.upper()
        if up in nodes:
            return up
        return None
    norm = normalize_pane_id(pane_id) if pane_id else ""
    if not norm:
        session = str(run.get("session") or "")
        focused = focused_client_pane_id(session) if session else None
        norm = normalize_pane_id(focused) if focused else ""
    if not norm:
        return None
    for nid, node in nodes.items():
        if str(node.get("status") or "") in ("pruned", "split"):
            continue
        if normalize_pane_id(node.get("pane_id")) == norm:
            return nid
    return None


def _nudge_split_in_pane(session: str, pane_id: str, node: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    directive = render_divergence_directive(
        str(node.get("node_id") or "root"),
        node_depth(str(node.get("node_id") or "root")),
        int(run.get("max_depth") or DEFAULT_MAX_DEPTH),
        mode=str(run.get("mode") or "idea"),
    )
    ok = write_chars(session, pane_id, directive)
    if ok:
        write_bytes(session, pane_id, 13)
    return ok


def execute_split(
    run_id: str,
    node_id: str,
    *,
    proposal: Mapping[str, Any] | None = None,
    panemog_bin: str = "mog",
    cfg: Mapping[str, Any] | None = None,
    pane_spawner: Callable[..., tuple[bool, str]] | None = None,
    tab_spawner: Callable[..., tuple[bool, str]] | None = None,
    balancer: Callable[[str, str, Mapping[str, Any]], None] | None = None,
    ignore_live_cap: bool = False,
) -> dict[str, Any]:
    """Apply A in-place and spawn Branch B in a sibling pane for ``node_id``."""
    cfg_dict = dict(cfg) if cfg is not None else load_config()
    now = time.time()

    def _prepare(run: dict[str, Any]) -> dict[str, Any]:
        nodes = run.setdefault("nodes", {})
        parent = nodes.get(node_id)
        if not parent:
            raise KeyError(f"Unknown node {node_id!r}")
        if str(parent.get("status") or "") in ("pruned", "split", "crowned"):
            return {"skipped": f"status={parent.get('status')}"}

        depth = node_depth(node_id)
        max_depth = int(run.get("max_depth") or DEFAULT_MAX_DEPTH)
        if depth >= max_depth:
            return {"skipped": f"max_depth={max_depth}"}

        max_branches = int(run.get("max_branches") or DEFAULT_MAX_BRANCHES)
        if active_node_count(run) + 1 > max_branches:
            return {"skipped": f"max_branches={max_branches}"}

        max_live = int(run.get("max_live") or 0)
        if not ignore_live_cap and max_live > 0 and len(live_pane_nodes(run)) >= max_live:
            return {"skipped": f"max_live={max_live}"}

        eff = dict(proposal or parent.get("pending_split") or {})
        if not eff or "A" not in eff or "B" not in eff:
            return {"nudge_needed": True, "pane_id": parent.get("pane_id", "")}

        fp = str(eff.get("fingerprint") or "")
        seen_fps = list(parent.get("split_fingerprints") or [])
        if fp and fp in seen_fps:
            return {"skipped": f"duplicate_fingerprint={fp}"}

        child_a = child_node_id(node_id, "A")
        child_b = child_node_id(node_id, "B")
        if child_a in nodes or child_b in nodes:
            return {"skipped": "already_split"}

        parent_pane = str(parent.get("pane_id") or "")
        parent_tab = str(parent.get("tab_name") or "live-1")
        parent_tidx = int(parent.get("tab_index") or 1)
        parent_cwd = str(parent.get("cwd") or run.get("root_cwd") or os.getcwd())
        agent = str(parent.get("agent") or run.get("root_agent") or "agy")
        pane_st = load_pane_state(str(run.get("session") or ""), parent_pane) if parent_pane else {}
        parent_sid = str(
            parent.get("harness_session_id") or pane_st.get("session_id") or ""
        )

        choice_a = dict(eff["A"])
        choice_b = dict(eff["B"])
        question = str(eff.get("question") or "")

        if fp:
            seen_fps.append(fp)
            parent["split_fingerprints"] = seen_fps[-8:]
        parent["pending_split"] = None
        parent["status"] = "split"
        parent["question"] = question
        parent["ended_at"] = now
        parent["pane_id"] = ""

        nodes[child_a] = {
            "node_id": child_a,
            "parent_id": node_id,
            "choice_slot": "A",
            "title": choice_a["title"],
            "question": "",
            "prompt": choice_a["prompt"],
            "snippet": "",
            "pane_id": parent_pane,
            "tab_name": parent_tab,
            "tab_index": parent_tidx,
            "agent": agent,
            "harness_session_id": parent_sid,
            "cwd": parent_cwd,
            "worktree_path": str(parent.get("worktree_path") or ""),
            "worktree_branch": str(parent.get("worktree_branch") or ""),
            "status": "active",
            "created_at": now,
            "ended_at": None,
            "turn_count": 0,
            "prune_reason": "",
            "pending_split": None,
            "split_fingerprints": [],
        }
        nodes[child_b] = {
            "node_id": child_b,
            "parent_id": node_id,
            "choice_slot": "B",
            "title": choice_b["title"],
            "question": "",
            "prompt": choice_b["prompt"],
            "snippet": "",
            "pane_id": "",
            "tab_name": parent_tab,
            "tab_index": parent_tidx,
            "agent": agent,
            "harness_session_id": "",
            "parent_harness_session_id": parent_sid,
            "parent_excerpt": str(parent.get("last_excerpt") or ""),
            "parent_question": question,
            "cwd": parent_cwd,
            "worktree_path": "",
            "worktree_branch": "",
            "status": "active",
            "created_at": now,
            "ended_at": None,
            "turn_count": 0,
            "prune_reason": "",
            "pending_split": None,
            "split_fingerprints": [],
        }
        return {
            "split": True,
            "child_a": child_a,
            "child_b": child_b,
            "choice_a": choice_a,
            "choice_b": choice_b,
            "parent_pane": parent_pane,
            "parent_cwd": parent_cwd,
            "agent": agent,
            "session": str(run.get("session") or ""),
            "mode": str(run.get("mode") or "idea"),
            "max_depth": max_depth,
            "panes_per_tab": int(run.get("panes_per_tab") or DEFAULT_PANES_PER_TAB),
        }

    run, prep = update_run(run_id, _prepare)
    if prep.get("nudge_needed") and prep.get("pane_id"):
        _nudge_split_in_pane(str(run["session"]), str(prep["pane_id"]), run["nodes"][node_id], run)
        return {"nudged": True, "node_id": node_id}
    if not prep.get("split"):
        return prep

    session = prep["session"]
    child_a = prep["child_a"]
    child_b = prep["child_b"]
    parent_pane = prep["parent_pane"]
    parent_cwd = prep["parent_cwd"]

    # 1) Choice A continues in-place inside existing pane.
    if parent_pane:
        a_title = format_branch_pane_title(child_a, prep["choice_a"]["title"], "active")
        rename_pane(session, parent_pane, _shown_branch_title(session, child_a, prep["choice_a"]["title"]))
        if pane_spawner is None or "PANEMOG_STATE_DIR" in os.environ:
            a_pane_st = dict(load_pane_state(session, parent_pane) or {})
            a_pane_st["title"] = a_title
            a_pane_st["title_source"] = "manual"
            a_pane_st["title_locked"] = True
            save_pane_state(session, parent_pane, a_pane_st)
        directive_a = render_divergence_directive(
            child_a, node_depth(child_a), prep["max_depth"], mode=prep["mode"]
        )
        clean_a = " ".join(str(prep["choice_a"]["prompt"] or "").split())
        canon_a = resolve_harness_name(prep["agent"], cfg=cfg_dict)
        send_text = (
            clean_a
            if canon_a in ("agy", "claude")
            else f"{clean_a} {' '.join(directive_a.split())}".strip()
        )
        write_chars(session, parent_pane, send_text)
        if pane_spawner is None:
            time.sleep(0.12)
        write_bytes(session, parent_pane, 13)

    # 2) Choice B prepares optional worktree + sibling pane / overflow live tab.
    b_cwd, b_wt_branch = _create_branch_worktree(run, parent_cwd, child_b)
    tab_name, tab_index, needs_new_tab = _pick_live_tab(session, prep["panes_per_tab"], run)
    branch_cmd = resolve_panemog_argv(panemog_bin, "diverge", "_branch", "--run", run_id, "--node", child_b)
    b_title = _shown_branch_title(session, child_b, prep["choice_b"]["title"])

    spawn_tab = tab_spawner or new_tab
    spawn_pane = pane_spawner or new_pane

    b_pane_id = ""
    if needs_new_tab and tab_index > 1:
        ok, out = spawn_tab(session, name=tab_name, cwd=b_cwd, no_focus=True, command=branch_cmd)
        if ok:
            # Query panes in the newly created tab if stdout gave tab_id rather than pane_id.
            b_pane_id = out if out.startswith("terminal_") or out.isdigit() else ""
            if not b_pane_id:
                tabs = list_tabs(session)
                pos = next((t.get("position") for t in tabs if t.get("name") == tab_name), None)
                for p in list_panes(session):
                    if not p.get("is_plugin") and (pos is None or p.get("tab_position") == pos):
                        b_pane_id = f"terminal_{normalize_pane_id(p.get('id'))}"
                        break
    else:
        go_to_tab_name(session, tab_name)
        ok, out = spawn_pane(session, branch_cmd, cwd=b_cwd, name=b_title)
        if ok:
            b_pane_id = out.strip()

    def _finalize_b(r: dict[str, Any]) -> None:
        nb = r["nodes"].get(child_b)
        if not nb:
            return
        nb["cwd"] = b_cwd
        nb["worktree_path"] = b_cwd if b_wt_branch else ""
        nb["worktree_branch"] = b_wt_branch
        nb["tab_name"] = tab_name
        nb["tab_index"] = tab_index
        nb["pane_id"] = b_pane_id

    run, _ = update_run(run_id, _finalize_b)
    (balancer or _balance_tab)(session, tab_name, cfg_dict)
    from panemog.divergence_audit import maybe_spawn_divergence_audit

    maybe_spawn_divergence_audit(run_id, panemog_bin=panemog_bin)
    return {"split": True, "child_a": child_a, "child_b": child_b, "tab_name": tab_name, "b_pane_id": b_pane_id}


def prune_branch(
    run_id: str,
    node_id: str,
    *,
    subtree: bool = False,
    reason: str = "user_pruned",
    cfg: Mapping[str, Any] | None = None,
    pane_closer: Callable[[str, str], bool] | None = None,
) -> list[str]:
    """Prune ``node_id`` (and optionally its descendants), closing live panes cleanly."""
    cfg_dict = dict(cfg) if cfg is not None else load_config()
    now = time.time()
    closer = pane_closer or close_pane

    def _mark(run: dict[str, Any]) -> dict[str, Any]:
        nodes = run.get("nodes") or {}
        if node_id not in nodes:
            return {"pruned": [], "targets": []}
        to_prune = [node_id] + (descendant_ids(nodes, node_id) if subtree else [])
        pruned_ids: list[str] = []
        pane_targets: list[tuple[str, str]] = []
        for nid in to_prune:
            node = nodes.get(nid)
            if not node:
                continue
            st = str(node.get("status") or "")
            if st == "crowned":
                continue
            pid = str(node.get("pane_id") or "").strip()
            tname = str(node.get("tab_name") or "")
            if pid:
                pane_targets.append((pid, tname))
            if st != "pruned":
                node["status"] = "pruned"
                node["ended_at"] = now
                node["prune_reason"] = reason
                node["pane_id"] = ""
                pruned_ids.append(nid)
        return {"pruned": pruned_ids, "targets": pane_targets, "session": str(run.get("session") or "")}

    run, info = update_run(run_id, _mark)
    session = str(info.get("session") or "")
    touched_tabs: set[str] = set()
    for pid, tname in info.get("targets") or []:
        if session and pid:
            closer(session, pid)
        if tname:
            touched_tabs.add(tname)
    for tname in sorted(touched_tabs):
        _balance_tab(session, tname, cfg_dict)
    return list(info.get("pruned") or [])


def toggle_pause_branch(run_id: str, node_id: str) -> str:
    """Toggle ``paused`` splitting lock on ``node_id``."""
    def _flip(run: dict[str, Any]) -> tuple[str, str, str, str]:
        node = (run.get("nodes") or {}).get(node_id)
        if not node:
            raise KeyError(f"Unknown node {node_id!r}")
        cur = str(node.get("status") or "active")
        nxt = "active" if cur == "paused" else "paused"
        node["status"] = nxt
        return nxt, str(run.get("session") or ""), str(node.get("pane_id") or ""), str(node.get("title") or "")

    _, (nxt, session, pid, title) = update_run(run_id, _flip)
    if session and pid:
        rename_pane(session, pid, _shown_branch_title(session, node_id, title, nxt))
    return nxt


def crown_branch(
    run_id: str,
    node_id: str,
    *,
    close_losers: bool = True,
    open_graphic: bool = True,
    pane_closer: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    """Crown ``node_id`` as winning branch, close losing panes, and render traversal graph."""
    now = time.time()
    closer = pane_closer or close_pane

    def _crown(run: dict[str, Any]) -> dict[str, Any]:
        nodes = run.get("nodes") or {}
        if node_id not in nodes:
            raise KeyError(f"Unknown node {node_id!r}")
        winner = nodes[node_id]
        winner["status"] = "crowned"
        winner["ended_at"] = now
        run["crowned_node_id"] = node_id
        run["ended_at"] = now

        losers: list[str] = []
        for nid, node in nodes.items():
            if nid == node_id:
                continue
            st = str(node.get("status") or "")
            pid = str(node.get("pane_id") or "").strip()
            if st in ("active", "waiting_split", "paused"):
                if close_losers and pid:
                    losers.append(pid)
                node["status"] = "pruned"
                node["ended_at"] = now
                node["prune_reason"] = node.get("prune_reason") or "not_chosen"
                if close_losers:
                    node["pane_id"] = ""
        return {
            "session": str(run.get("session") or ""),
            "winner_pane": str(winner.get("pane_id") or ""),
            "winner_tab": str(winner.get("tab_name") or "live-1"),
            "winner_title": str(winner.get("title") or ""),
            "losers": losers,
        }

    run, info = update_run(run_id, _crown)
    session = info["session"]
    if close_losers:
        for pid in info["losers"]:
            closer(session, pid)
    if info["winner_pane"]:
        rename_pane(session, info["winner_pane"], _shown_branch_title(session, node_id, info["winner_title"], "crowned"))
        if session and info["winner_tab"]:
            go_to_tab_name(session, info["winner_tab"])
            focus_pane_id(session, info["winner_pane"])

    from panemog.divergence_render import render_and_save_run

    _, shown_run = stream_view_run(run, session or None)
    rendered = render_and_save_run(shown_run, fmt="all", open_png=open_graphic)
    return {"run": run, "rendered": rendered, "closed_losers": len(info["losers"])}


def steer_pending_split(
    run_id: str,
    node_id: str,
    *,
    prompt_a: str = "",
    prompt_b: str = "",
    title_a: str = "",
    title_b: str = "",
    question: str = "",
) -> dict[str, Any]:
    """Create or edit pending A/B fork prompts for ``node_id`` before splitting."""

    def _derive_title(prompt_text: str, fallback: str) -> str:
        clean = " ".join(prompt_text.split())
        if not clean:
            return fallback
        return " ".join(clean.split()[:4])[:40]

    def _steer(run: dict[str, Any]) -> dict[str, Any]:
        nodes = run.get("nodes") or {}
        node = nodes.get(node_id)
        if not node:
            raise KeyError(f"Unknown node {node_id!r}")
        if str(node.get("status") or "") in ("pruned", "split", "crowned"):
            raise ValueError(f"Cannot steer {node_id!r} in status {node.get('status')!r}")

        cur_prop = node.get("pending_split") if isinstance(node.get("pending_split"), Mapping) else {}
        cur_a = cur_prop.get("A") if isinstance(cur_prop.get("A"), Mapping) else {}
        cur_b = cur_prop.get("B") if isinstance(cur_prop.get("B"), Mapping) else {}

        eff_pa = prompt_a.strip() or str(cur_a.get("prompt") or "").strip()
        eff_pb = prompt_b.strip() or str(cur_b.get("prompt") or "").strip()
        if not eff_pa or not eff_pb:
            raise ValueError("Both Path A and Path B prompts are required to steer a fork.")

        eff_ta = title_a.strip() or str(cur_a.get("title") or "").strip() or _derive_title(eff_pa, "Path A")
        eff_tb = title_b.strip() or str(cur_b.get("title") or "").strip() or _derive_title(eff_pb, "Path B")
        eff_q = (
            question.strip()
            or str(cur_prop.get("question") or "").strip()
            or f"{eff_ta} vs {eff_tb}"
        )[:140]

        choice_a = {"title": eff_ta[:40], "prompt": eff_pa}
        choice_b = {"title": eff_tb[:40], "prompt": eff_pb}
        canonical = json.dumps(
            {"question": eff_q, "A": choice_a, "B": choice_b},
            sort_keys=True,
        )
        fp = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        updated_prop = {
            "question": eff_q,
            "A": choice_a,
            "B": choice_b,
            "fingerprint": fp,
        }
        node["pending_split"] = updated_prop
        node["question"] = eff_q
        if str(node.get("status") or "") == "active":
            node["status"] = "waiting_split"
        return updated_prop

    _, prop = update_run(run_id, _steer)
    return prop


def merge_branches(
    run_id: str,
    node_a_id: str,
    node_b_id: str,
    *,
    title: str = "",
    prompt: str = "",
    panemog_bin: str = "mog",
    cfg: Mapping[str, Any] | None = None,
    pane_spawner: Callable[..., tuple[bool, str]] | None = None,
    tab_spawner: Callable[..., tuple[bool, str]] | None = None,
    balancer: Callable[[str, str, Mapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Spawn a synthesis branch pane combining findings/diffs from ``node_a_id`` and ``node_b_id``."""
    cfg_dict = dict(cfg) if cfg is not None else load_config()
    now = time.time()

    def _prepare(run: dict[str, Any]) -> dict[str, Any]:
        nodes = run.setdefault("nodes", {})
        if node_a_id not in nodes:
            raise KeyError(f"Unknown node {node_a_id!r}")
        if node_b_id not in nodes:
            raise KeyError(f"Unknown node {node_b_id!r}")
        if node_a_id == node_b_id:
            raise ValueError("Choose two distinct branch nodes to merge.")

        na = nodes[node_a_id]
        nb = nodes[node_b_id]
        idx = 1
        while f"M{idx}" in nodes:
            idx += 1
        merge_id = f"M{idx}"

        chain_a = " -> ".join(lineage_path(nodes, node_a_id))
        chain_b = " -> ".join(lineage_path(nodes, node_b_id))
        summary_a = str(na.get("snippet") or na.get("last_excerpt") or na.get("prompt") or "").strip()[:500]
        summary_b = str(nb.get("snippet") or nb.get("last_excerpt") or nb.get("prompt") or "").strip()[:500]
        parts = [
            f"Synthesize Divergence branches [{node_a_id}] ({na.get('title', node_a_id)}) "
            f"and [{node_b_id}] ({nb.get('title', node_b_id)}).",
            f"Branch {node_a_id} ({chain_a}): {summary_a or 'no summary'}",
            f"Branch {node_b_id} ({chain_b}): {summary_b or 'no summary'}",
        ]
        if na.get("worktree_path") or nb.get("worktree_path"):
            parts.append(
                f"Worktrees: A={na.get('worktree_path') or na.get('cwd')} "
                f"({na.get('worktree_branch', '')}), "
                f"B={nb.get('worktree_path') or nb.get('cwd')} ({nb.get('worktree_branch', '')})"
            )
        if prompt.strip():
            parts.append(f"Synthesis goal: {prompt.strip()}")
        else:
            parts.append("Combine the strongest ideas/changes from both branches into one unified proposal.")
        synth_prompt = "\n\n".join(parts)

        m_title = title.strip()[:40] if title.strip() else f"Merge {node_a_id}+{node_b_id}"[:40]
        agent = str(na.get("agent") or nb.get("agent") or run.get("root_agent") or "agy")
        cwd = str(na.get("cwd") or nb.get("cwd") or run.get("root_cwd") or os.getcwd())
        session = str(run.get("session") or "")
        panes_per_tab = int(run.get("panes_per_tab") or DEFAULT_PANES_PER_TAB)
        tab_name, tab_index, needs_new_tab = _pick_live_tab(session, panes_per_tab, run)

        nodes[merge_id] = {
            "node_id": merge_id,
            "parent_id": node_a_id,
            "merged_from": [node_a_id, node_b_id],
            "choice_slot": "M",
            "title": m_title,
            "question": f"Synthesis of {node_a_id} + {node_b_id}",
            "prompt": synth_prompt,
            "snippet": f"Synthesizing {node_a_id} + {node_b_id}",
            "pane_id": "",
            "tab_name": tab_name,
            "tab_index": tab_index,
            "agent": agent,
            "harness_session_id": "",
            "parent_harness_session_id": "",
            "parent_excerpt": f"[{node_a_id}] {summary_a}\n[{node_b_id}] {summary_b}".strip()[:900],
            "parent_question": f"Merge {node_a_id} + {node_b_id}",
            "cwd": cwd,
            "worktree_path": "",
            "worktree_branch": "",
            "status": "active",
            "lane": "main",
            "topic": "Synthesis",
            "created_at": now,
            "ended_at": None,
            "turn_count": 0,
            "prune_reason": "",
            "pending_split": None,
            "split_fingerprints": [],
        }
        return {
            "merge_id": merge_id,
            "m_title": m_title,
            "session": session,
            "cwd": cwd,
            "tab_name": tab_name,
            "tab_index": tab_index,
            "needs_new_tab": needs_new_tab,
        }

    run, prep = update_run(run_id, _prepare)
    merge_id = prep["merge_id"]
    session = prep["session"]
    tab_name = prep["tab_name"]
    tab_index = prep["tab_index"]
    m_cwd, m_wt_branch = _create_branch_worktree(run, prep["cwd"], merge_id)
    branch_cmd = resolve_panemog_argv(panemog_bin, "diverge", "_branch", "--run", run_id, "--node", merge_id)
    m_pane_title = _shown_branch_title(session, merge_id, prep["m_title"])

    spawn_tab = tab_spawner or new_tab
    spawn_pane = pane_spawner or new_pane
    m_pane_id = ""
    if prep["needs_new_tab"] and tab_index > 1:
        ok, out = spawn_tab(session, name=tab_name, cwd=m_cwd, no_focus=True, command=branch_cmd)
        if ok:
            m_pane_id = out.strip()
    else:
        go_to_tab_name(session, tab_name)
        ok, out = spawn_pane(session, branch_cmd, cwd=m_cwd, name=m_pane_title)
        if ok:
            m_pane_id = out.strip()

    def _finalize_m(r: dict[str, Any]) -> None:
        nm = r["nodes"].get(merge_id)
        if not nm:
            return
        nm["cwd"] = m_cwd
        nm["worktree_path"] = m_cwd if m_wt_branch else ""
        nm["worktree_branch"] = m_wt_branch
        nm["tab_name"] = tab_name
        nm["tab_index"] = tab_index
        nm["pane_id"] = m_pane_id

    update_run(run_id, _finalize_m)
    (balancer or _balance_tab)(session, tab_name, cfg_dict)
    from panemog.divergence_audit import maybe_spawn_divergence_audit

    maybe_spawn_divergence_audit(run_id, panemog_bin=panemog_bin)
    return {
        "merged": True,
        "node_id": merge_id,
        "merged_from": [node_a_id, node_b_id],
        "tab_name": tab_name,
        "pane_id": m_pane_id,
    }


def _kill_divergence_procs(
    run_id: str,
    session: str,
    *,
    include_generic_agy: bool = False,
) -> int:
    """Terminate lingering divergence wrapper/watcher/agent processes safely."""
    patterns: list[str] = []
    if run_id:
        patterns.extend(
            [
                f"panemog diverge _branch --run {run_id}",
                f"panemog diverge _root --run {run_id}",
                f"panemog diverge _audit --run {run_id}",
            ]
        )
    if session:
        patterns.extend(
            [
                f"panemog diverge zoom --session {session}",
                f"panemog _watch {session}",
            ]
        )
    if include_generic_agy:
        patterns.append("Panemog Divergence")
    if not patterns:
        return 0
    killed = 0
    for sig in ("-TERM", "-KILL"):
        any_hit = False
        for pat in patterns:
            try:
                res = subprocess.run(
                    ["pkill", sig, "-f", pat],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=2,
                )
                if res.returncode == 0:
                    any_hit = True
                    killed += 1
            except (OSError, subprocess.SubprocessError):
                pass
        if sig == "-TERM" and any_hit:
            time.sleep(0.25)
        else:
            break
    return killed


def _cleanup_stale_3d_sentinel() -> None:
    path = state_dir() / "diverge_3d_active.pid"
    if not path.is_file():
        return
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
        if pid > 0:
            os.kill(pid, 0)
            return
    except (OSError, ValueError):
        pass
    try:
        path.unlink()
    except OSError:
        pass


def stop_divergence_run(
    run_id: str | None = None,
    *,
    session: str | None = None,
    stop_all: bool = False,
    kill_session: bool = True,
    session_deleter: Callable[[str], bool] | None = None,
    proc_killer: Callable[[str, str, bool], int] | None = None,
) -> dict[str, Any]:
    """Emergency killswitch: end Divergence run(s), kill Zellij session(s), and halt agents."""
    targets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if stop_all:
        for r in list_runs():
            rid = str(r.get("run_id") or "").strip()
            if rid and r.get("ended_at") is None and rid not in seen_ids:
                seen_ids.add(rid)
                targets.append(r)
        root = divergence_root_dir()
        if root.is_dir():
            for ptr_file in sorted(root.glob("session-*.json")):
                ptr = _read_json_safe(ptr_file)
                rid = str(ptr.get("run_id") or "").strip()
                if rid and ptr.get("ended_at") is None and rid not in seen_ids:
                    r = load_run(rid)
                    if r and r.get("ended_at") is None:
                        seen_ids.add(rid)
                        targets.append(r)
    elif run_id:
        r = load_run(str(run_id).strip())
        if r:
            targets.append(r)
    else:
        eff_sess = (session or "").strip()
        r = load_session_run(eff_sess) if eff_sess else {}
        if r and r.get("ended_at") is None:
            targets.append(r)
        elif not eff_sess:
            active = [item for item in list_runs() if item.get("ended_at") is None]
            if active:
                targets.append(active[0])

    now = time.time()
    stopped_runs: list[str] = []
    killed_sessions: list[str] = []
    total_killed = 0
    deleter = session_deleter or delete_session
    killer = proc_killer or (
        lambda rid, sess, gen: _kill_divergence_procs(rid, sess, include_generic_agy=gen)
    )

    for r in targets:
        rid = str(r.get("run_id") or "").strip()
        if not rid:
            continue
        target_sess = str(r.get("session") or session or "").strip()

        def _mark_ended(doc: dict[str, Any]) -> None:
            if doc.get("ended_at") is None:
                doc["ended_at"] = now
            for node in (doc.get("nodes") or {}).values():
                if not isinstance(node, dict):
                    continue
                if str(node.get("status") or "") != "crowned" and node.get("pane_id"):
                    node["pane_id"] = ""

        try:
            update_run(rid, _mark_ended)
        except FileNotFoundError:
            pass
        stopped_runs.append(rid)

        if kill_session and target_sess:
            if deleter(target_sess) and target_sess not in killed_sessions:
                killed_sessions.append(target_sess)

        total_killed += int(killer(rid, target_sess, bool(stop_all or len(targets) == 1)) or 0)

    if kill_session and not targets and stop_all:
        active_sess = [s for s, _ in list_sessions() if s.startswith(DEFAULT_SESSION_BASE)]
        for s in active_sess:
            if deleter(s) and s not in killed_sessions:
                killed_sessions.append(s)

    if kill_session:
        _cleanup_stale_3d_sentinel()

    return {
        "stopped_runs": stopped_runs,
        "killed_sessions": killed_sessions,
        "procs_signaled": total_killed,
    }


def focus_branch_node(run: Mapping[str, Any], node_id: str) -> bool:
    """Jump Zellij to the tab & pane of ``node_id``."""
    node = (run.get("nodes") or {}).get(node_id)
    if not node:
        return False
    session = str(run.get("session") or "")
    pid = str(node.get("pane_id") or "").strip()
    tab_name = str(node.get("tab_name") or "").strip()
    if tab_name:
        go_to_tab_name(session, tab_name)
    if pid:
        return focus_pane_id(session, pid)
    return bool(tab_name)


def request_zoom_out(session: str, *, level: int | None = None, selected_node: str = "") -> bool:
    """Signal the persistent ``tree`` tab TUI and switch Zellij to it."""
    clean = (session or "").strip()
    if not clean:
        return False
    path = zoom_ipc_path(clean)
    prev = _read_json_safe(path)
    cur_level = int(prev.get("zoom_level") or 3)
    if level is None:
        tab = current_tab_info(clean)
        if tab and str(tab.get("name") or "") != TREE_TAB_NAME:
            next_level = 3
        else:
            next_level = 1 if cur_level == 3 else (2 if cur_level == 1 else 3)
    else:
        next_level = max(1, min(3, int(level)))

    payload = {
        "zoom_level": next_level,
        "selected_node": selected_node,
        "ts": time.time(),
    }
    with _locked_file(path):
        _write_json_atomic(path, payload)
    return go_to_tab_name(clean, TREE_TAB_NAME)


def handle_divergence_stop(
    session: str,
    pane_id: str,
    *,
    transcript_path: str = "",
    panemog_bin: str = "mog",
    cfg: Mapping[str, Any] | None = None,
    assistant_text: str | None = None,
) -> dict[str, Any] | None:
    """Process turn completion for an active Divergence pane; auto-fork when appropriate."""
    run = load_session_run(session)
    if not run or run.get("ended_at") is not None:
        return None
    node_id = _resolve_node_for_pane_or_id(run, pane_id=pane_id)
    if not node_id:
        return None
    node = run["nodes"][node_id]
    agent = str(node.get("agent") or run.get("root_agent") or "agy")
    pane_st = load_pane_state(session, pane_id)
    sid = str(pane_st.get("session_id") or node.get("harness_session_id") or "")

    text = (
        assistant_text
        if assistant_text is not None
        else read_latest_assistant_text(
            agent,
            session=session,
            pane_id=pane_id,
            harness_session_id=sid,
            transcript_path=transcript_path,
        )
    )
    proposal = parse_divergence_block(text)
    snippet = extract_latest_snippet(text)

    def _record_turn(r: dict[str, Any]) -> tuple[bool, str, str, bool]:
        cur = r["nodes"].get(node_id)
        if not cur:
            return False, "missing", "", False
        cur["turn_count"] = int(cur.get("turn_count") or 0) + 1
        if sid:
            cur["harness_session_id"] = sid
        if snippet:
            cur["snippet"] = snippet
        if text:
            cur["last_excerpt"] = text[-1200:]
        if not proposal:
            return False, str(cur.get("status") or "active"), str(cur.get("title") or ""), False
        fp = proposal["fingerprint"]
        if fp in list(cur.get("split_fingerprints") or []):
            return False, str(cur.get("status") or "active"), str(cur.get("title") or ""), False
        cur["pending_split"] = proposal
        cur["question"] = proposal["question"]
        if str(cur.get("status") or "") == "paused":
            return False, "paused", str(cur.get("title") or ""), False
        auto_ok = bool(r.get("auto_fork", False))
        max_live = int(r.get("max_live") or 0)
        live_now = len(live_pane_nodes(r))
        live_capped = bool(auto_ok and max_live > 0 and live_now >= max_live)
        if auto_ok and not live_capped:
            return True, "auto_split", str(cur.get("title") or ""), False
        cur["status"] = "waiting_split"
        return False, "waiting_split", str(cur.get("title") or ""), live_capped

    run, (should_split, new_status, title, live_capped) = update_run(str(run["run_id"]), _record_turn)
    if new_status == "waiting_split" and pane_id:
        rename_pane(session, pane_id, _shown_branch_title(session, node_id, title, "waiting_split"))
    if should_split and proposal:
        return execute_split(str(run["run_id"]), node_id, proposal=proposal, panemog_bin=panemog_bin, cfg=cfg)
    from panemog.divergence_audit import maybe_spawn_divergence_audit

    maybe_spawn_divergence_audit(str(run["run_id"]), panemog_bin=panemog_bin)
    out_res: dict[str, Any] = {"node_id": node_id, "status": new_status, "proposal": bool(proposal)}
    if live_capped:
        out_res["live_cap_reached"] = True
    return out_res


def maybe_notify_divergence_stop(
    session: str,
    pane_id: str,
    panemog_cmd: str,
    payload: Mapping[str, Any] | None = None,
) -> bool:
    """Spawn background Divergence Stop handler if ``session`` has an active run."""
    if not pane_id or not has_active_divergence(session):
        return False
    cmd = resolve_panemog_argv(
        panemog_cmd,
        "diverge",
        "_on-stop",
        "-s",
        session,
        "-p",
        pane_id,
    )
    tpath = str(
        (payload or {}).get("transcript_path")
        or (payload or {}).get("transcriptPath")
        or ""
    ).strip()
    if tpath:
        cmd.extend(["--transcript", tpath])
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except OSError as exc:
        log(f"diverge _on-stop spawn failed: {exc!r}")
        return False


def get_divergence_context(session: str, pane_id: str) -> str:
    """Return Divergence directive for active Divergence panes on turn start."""
    if not pane_id or not has_active_divergence(session):
        return ""
    run = load_session_run(session)
    if not run or run.get("ended_at") is not None:
        return ""
    node_id = _resolve_node_for_pane_or_id(run, pane_id=pane_id)
    if not node_id:
        return ""
    node = run["nodes"][node_id]
    if str(node.get("status") or "") in ("paused", "pruned", "crowned", "split"):
        return ""
    return render_divergence_directive(
        node_id,
        node_depth(node_id),
        int(run.get("max_depth") or DEFAULT_MAX_DEPTH),
        mode=str(run.get("mode") or "idea"),
    )


get_claude_divergence_context = get_divergence_context


def _exec_harness_in_pane(
    agent: str,
    cmd_list: list[str],
    *,
    session: str,
    pane_id: str,
    cwd: str,
    title: str,
    cfg: Mapping[str, Any],
    node_id: str,
) -> int:
    exe = shutil.which(cmd_list[0])
    if not exe:
        print(f"[panemog] {cmd_list[0]!r} not found on PATH.", file=sys.stderr)
        return 127
    cmd_list = [exe, *cmd_list[1:]]
    if pane_id:
        now = time.time()
        st: dict[str, Any] = {
            "pane_id": pane_id,
            "session": session,
            "agent": agent,
            "session_id": "",
            "title": title,
            "title_source": "manual",
            "title_locked": True,
            "cwd": cwd,
            "history": [],
            "updated": now,
        }
        transition_status(st, "working", now=now)
        save_pane_state(session, pane_id, st)
        rename_pane(
            session,
            pane_id,
            format_branch_pane_title(node_id, "branch") if stream_view_redacted(session) else title,
        )
    if agent == "agy" or uses_generic_watcher(agent, cfg):
        ensure_agy_watcher("mog", session)

    cmd_list, ctx_env = inject_command_context(agent, cmd_list, session=session, pane_id=pane_id, cfg=cfg)
    ctx_env["PANEMOG_DIVERGE_NODE"] = node_id
    ctx_env["PANEMOG_DIVERGE_SESSION"] = session
    os.chdir(cwd)
    os.environ.update(ctx_env)
    rc = 0
    try:
        rc = subprocess.call(cmd_list)
    except KeyboardInterrupt:
        rc = 130
    if bool(cfg.get("grid", {}).get("shell_on_exit", True)):
        shell = os.environ.get("SHELL") or "/bin/zsh"
        os.execvp(shell, [shell])
    return rc


def _cmd_internal_root(args: argparse.Namespace, *, panemog_bin: str) -> int:
    run = load_run(args.run)
    if not run:
        print(f"Divergence run {args.run!r} not found.", file=sys.stderr)
        return 1
    session = str(run["session"])
    pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    root_node = run["nodes"]["root"]
    agent = str(root_node.get("agent") or run.get("root_agent") or "agy")
    cwd = str(root_node.get("cwd") or run.get("root_cwd") or os.getcwd())
    initial_prompt = str(root_node.get("prompt") or "").strip()
    cfg = load_config(getattr(args, "config", None))

    if pane_id:
        update_run(
            run["run_id"],
            lambda r: r["nodes"]["root"].__setitem__("pane_id", pane_id),
        )

    directive = render_divergence_directive(
        "root", 0, int(run.get("max_depth") or DEFAULT_MAX_DEPTH), mode=str(run.get("mode") or "idea")
    )
    canon = resolve_harness_name(agent, cfg=cfg)
    agent_cfg = get_agent_config(cfg, agent)
    cmd_list = list(agent_cfg.get("command") or [canon]) + list(agent_cfg.get("args") or [])
    if canon == "claude":
        cmd_list.extend(["--append-system-prompt", directive])
        if initial_prompt:
            cmd_list.append(initial_prompt)
    elif initial_prompt:
        full_prompt = f"{initial_prompt}\n\n{directive}"
        if canon == "agy":
            cmd_list.extend(["-i", full_prompt])
        elif canon == "opencode":
            cmd_list.extend(["--prompt", full_prompt])
        else:
            cmd_list.append(full_prompt)

    title = format_branch_pane_title("root", str(root_node.get("title") or "Root"), "active")
    return _exec_harness_in_pane(
        agent,
        cmd_list,
        session=session,
        pane_id=pane_id,
        cwd=cwd,
        title=title,
        cfg=cfg,
        node_id="root",
    )


def _cmd_internal_branch(args: argparse.Namespace, *, panemog_bin: str) -> int:
    run = load_run(args.run)
    if not run:
        print(f"Divergence run {args.run!r} not found.", file=sys.stderr)
        return 1
    node_id = str(args.node)
    node = (run.get("nodes") or {}).get(node_id)
    if not node:
        print(f"Divergence node {node_id!r} not found.", file=sys.stderr)
        return 1
    session = str(run["session"])
    pane_id = os.environ.get("ZELLIJ_PANE_ID", "").strip()
    if pane_id:
        def _bind_pane(r: dict[str, Any]) -> None:
            if node_id in r.get("nodes", {}):
                r["nodes"][node_id]["pane_id"] = pane_id

        run, _ = update_run(run["run_id"], _bind_pane)
        node = run["nodes"][node_id]

    agent = str(node.get("agent") or run.get("root_agent") or "agy")
    cwd = str(node.get("cwd") or run.get("root_cwd") or os.getcwd())
    cfg = load_config(getattr(args, "config", None))
    directive = render_divergence_directive(
        node_id,
        node_depth(node_id),
        int(run.get("max_depth") or DEFAULT_MAX_DEPTH),
        mode=str(run.get("mode") or "idea"),
    )
    parent_id = str(node.get("parent_id") or "root")
    parent_node = (run.get("nodes") or {}).get(parent_id) or {}
    handoff = build_transcript_handoff_seed(
        agent,
        run,
        parent_node,
        {"title": str(node.get("title") or ""), "prompt": str(node.get("prompt") or ""), "question": str(node.get("parent_question") or "")},
        parent_excerpt=str(node.get("parent_excerpt") or ""),
    )
    cmd_list = build_fork_command(
        agent,
        parent_session_id=str(node.get("parent_harness_session_id") or ""),
        b_prompt=str(node.get("prompt") or ""),
        directive=directive,
        handoff_seed=handoff,
        cfg=cfg,
    )
    title = format_branch_pane_title(node_id, str(node.get("title") or node_id), "active")
    return _exec_harness_in_pane(
        agent,
        cmd_list,
        session=session,
        pane_id=pane_id,
        cwd=cwd,
        title=title,
        cfg=cfg,
        node_id=node_id,
    )


def _cmd_start(args: argparse.Namespace, *, panemog_bin: str) -> int:
    cfg = load_config(getattr(args, "config", None))
    agent = (getattr(args, "agent", None) or "").strip() or "agy"
    prompt_parts = getattr(args, "prompt", None) or []
    initial_prompt = " ".join(str(p) for p in prompt_parts).strip()
    cwd = str(Path(getattr(args, "cwd", None) or os.getcwd()).expanduser().resolve())
    mode = "code" if bool(getattr(args, "code", False)) else str(getattr(args, "mode", None) or "idea")
    auto_fork = bool(getattr(args, "auto", False)) and not bool(getattr(args, "gated", False))
    max_branches = max(2, int(getattr(args, "max_branches", DEFAULT_MAX_BRANCHES) or DEFAULT_MAX_BRANCHES))
    max_depth = max(1, int(getattr(args, "max_depth", DEFAULT_MAX_DEPTH) or DEFAULT_MAX_DEPTH))
    max_live = max(2, int(getattr(args, "max_live", DEFAULT_MAX_LIVE) or DEFAULT_MAX_LIVE))
    panes_per_tab = max(2, int(getattr(args, "panes_per_tab", DEFAULT_PANES_PER_TAB) or DEFAULT_PANES_PER_TAB))

    base_session = (getattr(args, "session", None) or "").strip() or DEFAULT_SESSION_BASE
    existing = dict(list_sessions()) if not getattr(args, "dry_run", False) else {}
    session = (
        base_session
        if getattr(args, "session", None)
        else _next_available_session_name(base_session, existing)
    )
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now = time.time()
    title = " ".join(initial_prompt.split()[:4])[:36] if initial_prompt else f"{agent} root"
    run_doc: dict[str, Any] = {
        "run_id": run_id,
        "session": session,
        "mode": mode,
        "auto_fork": auto_fork,
        "max_branches": max_branches,
        "max_depth": max_depth,
        "max_live": max_live,
        "panes_per_tab": panes_per_tab,
        "root_agent": agent,
        "root_cwd": cwd,
        "created_at": now,
        "ended_at": None,
        "crowned_node_id": "",
        "nodes": {
            "root": {
                "node_id": "root",
                "parent_id": None,
                "choice_slot": None,
                "title": title,
                "question": "",
                "prompt": initial_prompt,
                "snippet": "",
                "pane_id": "",
                "tab_name": "live-1",
                "tab_index": 1,
                "agent": agent,
                "harness_session_id": "",
                "cwd": cwd,
                "worktree_path": "",
                "worktree_branch": "",
                "status": "active",
                "created_at": now,
                "ended_at": None,
                "turn_count": 0,
                "prune_reason": "",
                "pending_split": None,
                "split_fingerprints": [],
            }
        },
    }

    kdl = generate_diverge_layout_kdl(
        session,
        run_id,
        agent,
        cwd,
        panemog_bin,
        config_override=getattr(args, "config", None),
        cfg=cfg,
    )
    if getattr(args, "dry_run", False):
        sys.stdout.write(kdl)
        return 0

    zellij_bin, _ = check_zellij()
    save_run(run_doc)
    if session in existing and existing[session]:
        delete_session(session)

    layout_dir = state_dir() / "layouts"
    layout_dir.mkdir(parents=True, exist_ok=True)
    layout_path = layout_dir / f"{_safe_component(session, 'diverge')}.kdl"
    layout_path.write_text(kdl, encoding="utf-8")

    env = os.environ.copy()
    # Allow launching a clean separate Zellij session even when invoked inside an existing Zellij pane.
    env.pop("ZELLIJ", None)
    env.pop("ZELLIJ_SESSION_NAME", None)
    env.pop("ZELLIJ_PANE_ID", None)
    os.execvpe(
        zellij_bin,
        [zellij_bin, "--new-session-with-layout", str(layout_path), "--session", session],
        env,
    )
    return 0


def _resolve_active_run_and_node(args: argparse.Namespace) -> tuple[dict[str, Any], str]:
    session = (
        (getattr(args, "session", None) or "").strip()
        or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
    )
    run_id = (getattr(args, "run", None) or "").strip()
    run = load_run(run_id) if run_id else load_session_run(session)
    if not run:
        return {}, ""
    nid = _resolve_node_for_pane_or_id(
        run,
        node_id=getattr(args, "node", None),
        pane_id=getattr(args, "pane", None) or os.environ.get("ZELLIJ_PANE_ID"),
    )
    return run, nid or ""


def configure_diverge_parser(parser: argparse.ArgumentParser) -> None:
    """Attach CLI arguments & subcommands for ``mog diverge``."""
    sub = parser.add_subparsers(dest="diverge_action", metavar="<action>")

    p_start = sub.add_parser("start", help="Launch a new isolated Divergence session")
    p_start.add_argument("agent", nargs="?", default="agy", help="Starting agent harness (default: agy)")
    p_start.add_argument("prompt", nargs="*", help="Optional starting prompt")
    p_start.add_argument("--mode", choices=["idea", "code"], default="idea")
    p_start.add_argument("--code", action="store_true", help="Isolate Branch B edits in git worktrees")
    p_start.add_argument("--idea", action="store_true", help="Share cwd across branches (default)")
    p_start.add_argument("--auto", action="store_true", help="Auto-fork immediately on A/B output (opt-in; subject to --max-depth and --max-live)")
    p_start.add_argument("--gated", action="store_true", help="Require [y] / Alt+Shift+Y before forking B (default)")
    p_start.add_argument("--max-branches", type=int, default=DEFAULT_MAX_BRANCHES)
    p_start.add_argument("--max-depth", type=int, default=DEFAULT_MAX_DEPTH)
    p_start.add_argument("--max-live", type=int, default=DEFAULT_MAX_LIVE, help="Max concurrent live branch panes before auto-fork pauses (default: 6)")
    p_start.add_argument("--panes-per-tab", type=int, default=DEFAULT_PANES_PER_TAB)
    p_start.add_argument("-s", "--session", help="Session name (default: diverge[-N])")
    p_start.add_argument("--cwd", help="Starting working directory")
    p_start.add_argument("--dry-run", action="store_true", help="Print Zellij KDL layout and exit")
    p_start.add_argument("--config", default=argparse.SUPPRESS)

    p_zoom = sub.add_parser("zoom", help="Open interactive 3-level Semantic Zoom TUI (L1 Cards / L2 Tree / L3 3D)")
    p_zoom.add_argument("-s", "--session")
    p_zoom.add_argument("--level", type=int, choices=[1, 2, 3], default=3)
    p_zoom.add_argument("--persistent", action="store_true")
    p_zoom.add_argument("--renderer", choices=["ansi", "hd", "auto"], default="ansi", help="3D view renderer backend (default: ansi)")
    p_zoom.add_argument("--config", default=argparse.SUPPRESS)

    p_3d = sub.add_parser("3d", help="Launch 3D ASCII/Braille Decision Tree view (try --demo!)")
    p_3d.add_argument("-s", "--session")
    p_3d.add_argument("--demo", action="store_true", help="Preview a rich 31-node demo decision tree")
    p_3d.add_argument("--nodes", type=int, default=31, help="Number of demo nodes (with --demo, up to 128)")
    p_3d.add_argument("--static", action="store_true", help="Print a single 3D ANSI frame and exit")
    p_3d.add_argument("--renderer", choices=["ansi", "hd", "auto"], default="ansi", help="3D view renderer backend (default: ansi)")
    p_3d.add_argument("--png", default="", help="Render an HD 3D PNG frame to PATH and exit")
    p_3d.add_argument("--width", type=int, default=100)
    p_3d.add_argument("--height", type=int, default=26)
    p_3d.add_argument("--no-color", action="store_true")
    p_3d.add_argument("--config", default=argparse.SUPPRESS)

    p_zout = sub.add_parser("zoom-out", help="Switch active tab to the zoomed-out 3D/Tree/Card view")
    p_zout.add_argument("-s", "--session")
    p_zout.add_argument("-p", "--pane")
    p_zout.add_argument("--level", type=int, choices=[1, 2, 3])
    p_zout.add_argument("--config", default=argparse.SUPPRESS)

    for action_name, help_text in (
        ("split", "Accept pending A/B split or request one from focused branch"),
        ("prune", "Prune focused/specified branch pane"),
        ("crown", "Crown focused branch winner & render traversal graph"),
        ("pause", "Toggle auto-fork lock on focused branch"),
    ):
        p = sub.add_parser(action_name, help=help_text)
        p.add_argument("-s", "--session")
        p.add_argument("-r", "--run")
        p.add_argument("-n", "--node")
        p.add_argument("-p", "--pane")
        if action_name == "split":
            p.add_argument("--force", action="store_true", help="Bypass --max-live concurrency cap")
        if action_name == "prune":
            p.add_argument("--subtree", action="store_true", help="Also prune all descendants")
        if action_name == "crown":
            p.add_argument("--keep-losers", action="store_true", help="Leave losing panes open")
            p.add_argument("--no-open", action="store_true", help="Do not open PNG in Preview")
        p.add_argument("--config", default=argparse.SUPPRESS)

    p_stop_run = sub.add_parser("stop", help="Emergency killswitch: end Divergence run, kill session, and stop all branch agents")
    p_stop_run.add_argument("-s", "--session", help="Target Divergence session name")
    p_stop_run.add_argument("-r", "--run", help="Target Divergence run ID")
    p_stop_run.add_argument("--all", action="store_true", help="Stop all active Divergence runs & sessions")
    p_stop_run.add_argument("--keep-session", action="store_true", help="Mark run ended without killing Zellij session")
    p_stop_run.add_argument("--json", action="store_true")
    p_stop_run.add_argument("--config", default=argparse.SUPPRESS)

    p_steer = sub.add_parser("steer", help="Edit or define Path A/B prompts before forking a branch")
    p_steer.add_argument("-s", "--session")
    p_steer.add_argument("-r", "--run")
    p_steer.add_argument("-n", "--node")
    p_steer.add_argument("-p", "--pane")
    p_steer.add_argument("--a", default="", help="Override Path A prompt")
    p_steer.add_argument("--b", default="", help="Override Path B prompt")
    p_steer.add_argument("--title-a", default="", help="Override Path A title")
    p_steer.add_argument("--title-b", default="", help="Override Path B title")
    p_steer.add_argument("--question", default="", help="Override fork question")
    p_steer.add_argument("--split", action="store_true", help="Fork immediately after updating prompts")
    p_steer.add_argument("--json", action="store_true")
    p_steer.add_argument("--config", default=argparse.SUPPRESS)

    p_merge = sub.add_parser("merge", help="Synthesize two branch nodes into a new merged branch pane")
    p_merge.add_argument("node_a", help="First branch node ID (e.g. A)")
    p_merge.add_argument("node_b", help="Second branch node ID (e.g. B)")
    p_merge.add_argument("-s", "--session")
    p_merge.add_argument("-r", "--run")
    p_merge.add_argument("--title", default="", help="Custom synthesis branch title")
    p_merge.add_argument("--prompt", default="", help="Additional synthesis goal")
    p_merge.add_argument("--json", action="store_true")
    p_merge.add_argument("--config", default=argparse.SUPPRESS)

    p_graph = sub.add_parser("graph", help="Render ANSI + Murphy Terminal SVG/PNG traversal tree")
    p_graph.add_argument("run_id", nargs="?", help="Run ID (default: current session's latest)")
    p_graph.add_argument("-s", "--session")
    p_graph.add_argument("--format", choices=["all", "ansi", "svg", "png"], default="all")
    p_graph.add_argument("--open", action="store_true", help="Open generated PNG")
    p_graph.add_argument("--no-color", action="store_true")
    p_graph.add_argument("--config", default=argparse.SUPPRESS)

    p_status = sub.add_parser("status", help="Inspect current Divergence run state")
    p_status.add_argument("-s", "--session")
    p_status.add_argument("-r", "--run")
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument("--config", default=argparse.SUPPRESS)

    p_list = sub.add_parser("list", help="List persisted Divergence runs")
    p_list.add_argument("--json", action="store_true")
    p_list.add_argument("--config", default=argparse.SUPPRESS)

    p_clean = sub.add_parser("clean", help="Clean Divergence worktrees or archived runs")
    p_clean.add_argument("run_id", nargs="?")
    p_clean.add_argument("--worktrees", action="store_true", help="Remove pruned git worktrees for run")
    p_clean.add_argument("--config", default=argparse.SUPPRESS)

    p_audit = sub.add_parser("audit", help="Classify main train vs tangents & topic clusters via lite model")
    p_audit.add_argument("run_id", nargs="?", help="Run ID (default: active session run)")
    p_audit.add_argument("-s", "--session")
    p_audit.add_argument("-r", "--run")
    p_audit.add_argument("--agent", help="Harness CLI for lite audit (claude, agy, codex, opencode, cursor, grok)")
    p_audit.add_argument("--model", help="Override lite model name")
    p_audit.add_argument("--heuristic", action="store_true", help="Use deterministic local classification without LLM call")
    p_audit.add_argument("--force", action="store_true", help="Re-audit even if tree fingerprint is unchanged")
    p_audit.add_argument("--json", action="store_true")
    p_audit.add_argument("--config", default=argparse.SUPPRESS)

    p_root = sub.add_parser("_root", help=argparse.SUPPRESS)
    p_root.add_argument("--run", required=True)
    p_root.add_argument("--config", default=argparse.SUPPRESS)

    p_branch = sub.add_parser("_branch", help=argparse.SUPPRESS)
    p_branch.add_argument("--run", required=True)
    p_branch.add_argument("--node", required=True)
    p_branch.add_argument("--config", default=argparse.SUPPRESS)

    p_stop = sub.add_parser("_on-stop", help=argparse.SUPPRESS)
    p_stop.add_argument("-s", "--session", required=True)
    p_stop.add_argument("-p", "--pane", required=True)
    p_stop.add_argument("--transcript", default="")
    p_stop.add_argument("--config", default=argparse.SUPPRESS)

    p_iaudit = sub.add_parser("_audit", help=argparse.SUPPRESS)
    p_iaudit.add_argument("--run", required=True)
    p_iaudit.add_argument("--force", action="store_true")
    p_iaudit.add_argument("--config", default=argparse.SUPPRESS)


def cmd_diverge(args: argparse.Namespace, *, panemog_bin: str = "mog") -> int:
    """Dispatch `mog diverge ...` subcommands."""
    action = getattr(args, "diverge_action", None) or "start"

    if action == "start":
        return _cmd_start(args, panemog_bin=panemog_bin)
    if action == "_root":
        return _cmd_internal_root(args, panemog_bin=panemog_bin)
    if action == "_branch":
        return _cmd_internal_branch(args, panemog_bin=panemog_bin)
    if action == "_on-stop":
        handle_divergence_stop(
            args.session,
            args.pane,
            transcript_path=getattr(args, "transcript", "") or "",
            panemog_bin=panemog_bin,
            cfg=load_config(getattr(args, "config", None)),
        )
        return 0
    if action == "_audit":
        from panemog.divergence_audit import audit_divergence_run

        try:
            audit_divergence_run(args.run, force=bool(getattr(args, "force", False)))
        except Exception:
            pass
        return 0
    if action == "audit":
        from panemog.divergence_audit import audit_divergence_run

        run_id = (getattr(args, "run_id", None) or getattr(args, "run", None) or "").strip()
        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        run_data = load_run(run_id) if run_id else load_session_run(session)
        if not run_data:
            print("Error: No matching Divergence run found to audit.", file=sys.stderr)
            return 1
        res = audit_divergence_run(
            str(run_data["run_id"]),
            agent=getattr(args, "agent", None),
            model=getattr(args, "model", None),
            use_llm=not bool(getattr(args, "heuristic", False)),
            force=bool(getattr(args, "force", False)),
        )
        if stream_view_redacted(str(run_data.get("session") or "") or session or None):
            res = {
                **res,
                "clusters": {str(k): f"topic {k}" for k in (res.get("clusters") or {})},
                "redacted": True,
            }
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps(res, indent=2) + "\n")
        else:
            topics = ", ".join(f"{k}:{v}" for k, v in (res.get("clusters") or {}).items())
            print(f"Audited {res['run_id']} ({res.get('audit_source')}) — Topics: {topics}")
        return 0

    if action == "zoom":
        from panemog.divergence_zoom import run_zoom_tui

        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        if not session:
            print("Error: --session is required outside Zellij.", file=sys.stderr)
            return 2
        return run_zoom_tui(
            session,
            initial_level=int(getattr(args, "level", 3) or 3),
            persistent=bool(getattr(args, "persistent", False)),
            panemog_bin=panemog_bin,
            render_mode=str(getattr(args, "renderer", "ansi") or "ansi"),
        )

    if action == "3d":
        from panemog.divergence_3d import make_demo_run, render_3d_ansi
        from panemog.divergence_3d_gfx import render_3d_png
        from panemog.divergence_zoom import run_zoom_tui

        use_demo = bool(getattr(args, "demo", False))
        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        demo = make_demo_run(int(getattr(args, "nodes", 31) or 31)) if use_demo else None
        png_out = str(getattr(args, "png", "") or "").strip()
        if png_out:
            run_data = demo if demo is not None else load_session_run(session)
            if not run_data:
                print("Error: No active Divergence run found (try `mog diverge 3d --demo --png <path>`).", file=sys.stderr)
                return 1
            if demo is None:
                _, run_data = stream_view_run(run_data)
            cols_req = int(getattr(args, "width", 100) or 100)
            rows_req = int(getattr(args, "height", 26) or 26)
            if cols_req == 100 and rows_req == 26:
                px_w, px_h, eff_cols, eff_rows = 1280, 720, 120, 34
            else:
                eff_cols, eff_rows = max(48, cols_req), max(14, rows_req)
                px_w, px_h = max(640, eff_cols * 11), max(360, eff_rows * 22)
            res = render_3d_png(
                run_data,
                px_w=px_w,
                px_h=px_h,
                cols=eff_cols,
                rows=eff_rows,
                out_path=png_out,
            )
            if res is None:
                print("Error: HD native rasterizer failed or unavailable on this platform.", file=sys.stderr)
                return 1
            print(str(Path(png_out).expanduser()))
            return 0
        if getattr(args, "static", False):
            run_data = demo if demo is not None else load_session_run(session)
            if not run_data:
                print("Error: No active Divergence run found (try `mog diverge 3d --demo --static`).", file=sys.stderr)
                return 1
            if demo is None:
                _, run_data = stream_view_run(run_data)
            print(
                render_3d_ansi(
                    run_data,
                    width=int(getattr(args, "width", 100) or 100),
                    height=int(getattr(args, "height", 26) or 26),
                    color=not bool(getattr(args, "no_color", False)),
                )
            )
            return 0
        if demo is None and not session:
            print("Error: --session is required outside Zellij (or pass --demo).", file=sys.stderr)
            return 2
        return run_zoom_tui(
            session or "diverge-demo",
            initial_level=3,
            persistent=False,
            panemog_bin=panemog_bin,
            demo_run=demo,
            render_mode=str(getattr(args, "renderer", "ansi") or "ansi"),
        )

    if action == "zoom-out":
        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        run = load_session_run(session)
        nid = _resolve_node_for_pane_or_id(
            run, pane_id=getattr(args, "pane", None) or os.environ.get("ZELLIJ_PANE_ID")
        ) if run else ""
        ok = request_zoom_out(session, level=getattr(args, "level", None), selected_node=nid or "")
        return 0 if ok else 1

    if action == "list":
        runs = list_runs()
        if getattr(args, "json", False):
            shown_runs: list[Any] = []
            for r in runs:
                redacted_r, shown_r = stream_view_run(r)
                shown_runs.append({**shown_r, "redacted": True} if redacted_r else shown_r)
            sys.stdout.write(json.dumps(shown_runs, indent=2) + "\n")
            return 0
        if not runs:
            print("No Divergence runs found.")
            return 0
        for r in runs:
            nodes = r.get("nodes") or {}
            live = len(live_pane_nodes(r))
            winner = r.get("crowned_node_id") or "-"
            print(
                f"{r['run_id']}  sess={r.get('session')}  mode={r.get('mode')}  "
                f"nodes={len(nodes)}  live={live}  winner={winner}"
            )
        return 0

    if action == "graph":
        run_id = (getattr(args, "run_id", None) or "").strip()
        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        run = load_run(run_id) if run_id else load_session_run(session)
        if not run:
            print("Error: No Divergence run found to render.", file=sys.stderr)
            return 1
        from panemog.divergence_render import render_and_save_run

        _, shown = stream_view_run(run)
        res = render_and_save_run(
            shown,
            fmt=str(getattr(args, "format", "all") or "all"),
            open_png=bool(getattr(args, "open", False)),
            color=not bool(getattr(args, "no_color", False)),
        )
        if res.get("ansi"):
            print(res["ansi"])
        if res.get("svg_path"):
            print(f"SVG: {res['svg_path']}")
        if res.get("png_path"):
            print(f"PNG: {res['png_path']}")
        return 0

    if action == "clean":
        run_id = (getattr(args, "run_id", None) or "").strip()
        session = os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        run = load_run(run_id) if run_id else load_session_run(session)
        if not run:
            print("No matching Divergence run found.")
            return 0
        removed = 0
        if getattr(args, "worktrees", False):
            repo_root = find_repo_root(run.get("root_cwd"))
            if repo_root:
                for node in (run.get("nodes") or {}).values():
                    wt = str(node.get("worktree_path") or "").strip()
                    if wt and str(node.get("status") or "") == "pruned":
                        res_rm = subprocess.run(
                            ["git", "-C", str(repo_root), "worktree", "remove", "--force", wt],
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            text=True,
                            timeout=10,
                        )
                        if res_rm.returncode == 0:
                            removed += 1
        print(f"Cleaned Divergence run {run['run_id']} (worktrees removed: {removed}).")
        return 0

    if action == "stop":
        stop_all = bool(getattr(args, "all", False))
        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        run_id = (getattr(args, "run", None) or "").strip() or None
        res = stop_divergence_run(
            run_id=run_id,
            session=None if stop_all else (session or None),
            stop_all=stop_all,
            kill_session=not bool(getattr(args, "keep_session", False)),
        )
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps(res, indent=2) + "\n")
        elif res["stopped_runs"] or res["killed_sessions"]:
            print(
                f"Stopped {len(res['stopped_runs'])} run(s), "
                f"killed session(s): {', '.join(res['killed_sessions']) or '(none)'}"
            )
        else:
            print("No active Divergence run found to stop.")
            return 1 if not stop_all else 0
        return 0

    if action == "merge":
        session = (getattr(args, "session", None) or "").strip() or os.environ.get("ZELLIJ_SESSION_NAME", "").strip()
        run_id_arg = (getattr(args, "run", None) or "").strip()
        run = load_run(run_id_arg) if run_id_arg else load_session_run(session)
        if not run:
            print("Error: No active Divergence run found.", file=sys.stderr)
            return 1
        res = merge_branches(
            str(run["run_id"]),
            str(args.node_a),
            str(args.node_b),
            title=str(getattr(args, "title", "") or ""),
            prompt=str(getattr(args, "prompt", "") or ""),
            panemog_bin=panemog_bin,
        )
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps(res, indent=2) + "\n")
        else:
            print(f"Merged {args.node_a} + {args.node_b} -> [{res['node_id']}] ({res.get('tab_name', '')})")
        return 0

    run, nid = _resolve_active_run_and_node(args)
    if not run:
        print("Error: No active Divergence run found.", file=sys.stderr)
        return 1

    redacted_view, shown_run = stream_view_run(run)
    if action == "status":
        if getattr(args, "json", False):
            payload = {**shown_run, "redacted": True} if redacted_view else shown_run
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            return 0
        from panemog.divergence_render import render_tree_ansi

        print(render_tree_ansi(shown_run, color=sys.stdout.isatty()))
        return 0

    if not nid:
        print("Error: Could not resolve target branch node (pass --node or run inside a branch pane).", file=sys.stderr)
        return 1

    if action == "steer":
        prop = steer_pending_split(
            str(run["run_id"]),
            nid,
            prompt_a=str(getattr(args, "a", "") or ""),
            prompt_b=str(getattr(args, "b", "") or ""),
            title_a=str(getattr(args, "title_a", "") or ""),
            title_b=str(getattr(args, "title_b", "") or ""),
            question=str(getattr(args, "question", "") or ""),
        )
        out_obj: dict[str, Any] = {"steered": nid, "pending_split": prop}
        if getattr(args, "split", False):
            out_obj["split_result"] = execute_split(
                str(run["run_id"]),
                nid,
                proposal=prop,
                panemog_bin=panemog_bin,
            )
        if redacted_view:
            # Prompts were typed on the command line; do not echo them or their titles.
            out_obj["pending_split"] = {
                **{k: v for k, v in prop.items() if k not in ("question", "A", "B")},
                "question": "",
                "A": {"title": "Path A", "prompt": ""},
                "B": {"title": "Path B", "prompt": ""},
            }
            out_obj["redacted"] = True
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps(out_obj, indent=2) + "\n")
        else:
            shown_prop = out_obj["pending_split"]
            print(f"Steered [{nid}]: A='{shown_prop['A']['title']}' | B='{shown_prop['B']['title']}'")
        return 0

    if action == "split":
        res = execute_split(
            run["run_id"],
            nid,
            panemog_bin=panemog_bin,
            ignore_live_cap=bool(getattr(args, "force", False)),
        )
        print(json.dumps(res))
        return 0
    if action == "prune":
        pruned = prune_branch(run["run_id"], nid, subtree=bool(getattr(args, "subtree", False)))
        print(f"Pruned: {', '.join(pruned) if pruned else '(none)'}")
        return 0
    if action == "pause":
        nxt = toggle_pause_branch(run["run_id"], nid)
        print(f"Branch {nid}: {nxt}")
        return 0
    if action == "crown":
        res = crown_branch(
            run["run_id"],
            nid,
            close_losers=not bool(getattr(args, "keep_losers", False)),
            open_graphic=not bool(getattr(args, "no_open", False)),
        )
        png_path = (res.get("rendered") or {}).get("png_path", "")
        print(f"Crowned {nid}! Closed {res['closed_losers']} losing panes. Graph: {png_path}")
        return 0

    return 2
