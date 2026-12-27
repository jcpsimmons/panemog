"""List the Claude Code, Codex and agy chats saved on one machine, as JSON lines.

`mog find` runs this file locally and pipes the same source to ``python3 -`` over SSH, so
it must stay self-contained, standard library only, and valid on Python 3.8+. It reads
each CLI's own prompt history and title store, never whole transcripts.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import sys

BODY_MAX = 20000  # characters of prompt text kept per chat, newest first
TITLE_RE = re.compile(rb'"(?:aiTitle|customTitle)":"((?:[^"\\]|\\.)*)"')


def _lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def _rows(path, sql):
    if not os.path.isfile(path):
        return []
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f"), uri=True, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql)]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def _add(chats, agent, sid, text, when, cwd=""):
    if not sid:
        return
    c = chats.setdefault(
        sid, {"agent": agent, "id": sid, "cwd": "", "title": "", "updated": 0.0, "prompts": []}
    )
    if cwd and not c["cwd"]:
        c["cwd"] = cwd
    c["updated"] = max(c["updated"], when)
    c["typed"] = c.get("typed") or when > 0
    text = " ".join(str(text or "").split())
    if text and not text.startswith("/"):
        c["prompts"].append(text[:2000])


def _tail_title(path):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 65536))
            found = TITLE_RE.findall(f.read())
    except OSError:
        return ""
    if not found:
        return ""
    try:
        return str(json.loads(b'"' + found[-1] + b'"'))
    except ValueError:
        return ""


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


def scan_claude(base):
    chats = {}
    for r in _lines(os.path.join(base, "history.jsonl")):
        _add(chats, "claude", r.get("sessionId"), r.get("display"), float(r.get("timestamp") or 0) / 1000, r.get("project"))
    # Claude Code deletes old transcripts; a chat without one cannot be resumed.
    files = {os.path.basename(p)[:-6]: p for p in glob.glob(os.path.join(base, "projects", "*", "*.jsonl"))}
    live = set()
    for p in glob.glob(os.path.join(base, "sessions", "*.json")):
        for r in _lines(p):
            if _alive(r.get("pid")):
                live.add(r.get("sessionId"))
    out = []
    for sid, c in chats.items():
        if sid in files:
            c["title"] = _tail_title(files[sid])
            c["live"] = sid in live
            out.append(c)
    return out


def scan_codex(base):
    chats = {}
    for r in _lines(os.path.join(base, "history.jsonl")):
        _add(chats, "codex", r.get("session_id"), r.get("text"), float(r.get("ts") or 0))
    dbs = sorted(glob.glob(os.path.join(base, "state_*.sqlite")), key=os.path.getmtime)
    out = []
    for t in _rows(dbs[-1], "SELECT * FROM threads WHERE archived = 0") if dbs else []:
        source = str(t.get("source") or "")
        if "subagent" in source or source == "exec":
            continue
        first = t.get("first_user_message") or t.get("title")
        if not first and t["id"] not in chats:
            continue
        if t["id"] not in chats:
            _add(chats, "codex", t["id"], first, 0.0)
        c = chats[t["id"]]
        c["cwd"] = str(t.get("cwd") or "")
        c["title"] = str(t.get("name") or t.get("title") or "")
        c["updated"] = max(c["updated"], float(t.get("updated_at") or 0))
        out.append(c)
    return out


def scan_agy(base):
    chats = {}
    for r in _lines(os.path.join(base, "history.jsonl")):
        _add(chats, "agy", r.get("conversationId"), r.get("display"), float(r.get("timestamp") or 0) / 1000, r.get("workspace"))
    rows = _rows(
        os.path.join(base, "conversation_summaries.db"),
        "SELECT conversation_id, title, preview FROM conversation_summaries",
    )
    names = {r["conversation_id"]: r["title"] or r["preview"] for r in rows}
    out = []
    for sid, c in chats.items():
        if os.path.exists(os.path.join(base, "conversations", sid + ".db")):
            c["title"] = str(names.get(sid) or "")
            out.append(c)
    return out


def scan():
    home = os.path.expanduser("~")
    chats = scan_claude(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude"))
    chats += scan_codex(os.environ.get("CODEX_HOME") or os.path.join(home, ".codex"))
    chats += scan_agy(os.path.join(home, ".gemini", "antigravity-cli"))
    for c in chats:
        prompts = c.pop("prompts")
        c["title"] = " ".join((c["title"] or (prompts[0] if prompts else "")).split())[:120]
        c["body"] = "\n".join(reversed(prompts))[:BODY_MAX]
        c["live"] = bool(c.get("live"))
        c["typed"] = bool(c.get("typed"))
        c["gone"] = bool(c["cwd"]) and not os.path.isdir(c["cwd"])
    return chats


if __name__ == "__main__":
    for chat in scan():
        sys.stdout.write(json.dumps(chat) + "\n")
    sys.stdout.write('{"done": true}\n')  # a cut-off stream must not replace a good index
