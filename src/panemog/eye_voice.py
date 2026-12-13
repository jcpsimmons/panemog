"""Voice follows gaze: per-pane dictation driven by eye focus.

When eye focus lands on an idle agent pane, its CLI's own dictation is switched on;
when focus leaves, it is switched off with the words left unsent in the prompt.

Submitting a prompt with your eyes or voice:

* **Long blink** (eyes closed >= ``BLINK_SEND_S``): stop dictation and press Enter.
  A soft cue plays when the blink is long enough to count, and a chime when it sends
  (always audible, since your eyes are closed).
* **"send it"** at the end of the prompt: the phrase is deleted, then Enter.

Supported CLIs (both checked against their docs/binaries):

* ``agy`` (Antigravity): ``F5`` toggles dictation into the prompt.
* ``claude`` (Claude Code): hold-to-talk on ``Space`` (the default ``/voice`` mode).
  Claude detects a held key from terminal key-repeat, so panemog emulates the hold by
  sending spaces at key-repeat rate; releasing leaves the transcript unsent. Needs
  ``/voice`` enabled once (claude.ai login). If Claude is not actually recording after the
  warm-up, panemog stops and deletes the spaces it typed.

Codex and Pi have no terminal dictation, so their panes are skipped.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panemog.state import log

START_DWELL_S = 0.6
# "Send it" needs the words on screen, but both CLIs only insert the transcript when
# dictation stops. So on a pause in speech (default-mic loudness), commit: stop, let the
# text land, check it for "send it", then restart dictation in the same pane.
PAUSE_COMMIT_S = 0.9     # silence after speech that counts as a pause
SPEECH_MIN_S = 0.3       # this much speech since the last commit before a pause commits
SPEECH_OVER_FLOOR_DB = 14.0
COMMIT_SETTLE_MAX_S = 3.5  # wait at most this long for the transcript to land
STOP_GRACE_S = 0.45   # focus must stay off the dictating pane this long before stopping
RESTART_COOLDOWN_S = 2.0  # never re-start the same pane sooner than this
# Antigravity allows one live dictation stream per account and frees it a beat after F5
# stops; starting in the next pane too soon fails with "another session ... voice input".
AGY_HANDOFF_S = 2.5
AGY_BUSY_RE = re.compile(r"another session on this account is already using voice", re.I)
AGY_MAX_BUSY = 2  # give up on a pane after this many busy failures (stream held elsewhere)
ESC = (27,)
# Eyes count as deliberately closed only below this eye-openness (tracker EAR proxy,
# 0.32 = open). Looking down at the keyboard reads ~0.10-0.15, so keep well under that.
CLOSED_EAR = 0.06
# Per-user: eyes count as closed when both eyes read below this fraction of the user's
# own open-eye level (MediaPipe blink scores vary a lot by face, glasses and lighting:
# one tester's closed eyes read 0.09-0.16 with 0.27 open). Clamped to a sane band.
CLOSED_FRACTION = 0.65
CLOSED_EAR_MIN, CLOSED_EAR_MAX = 0.10, 0.20
CLOSED_FLICKER_S = 0.15  # a frame that briefly reads "open" doesn't restart the hold


class ClosedEyeDetector:
    """Decide "eyes deliberately closed" from per-sample eye openness, per user."""

    def __init__(self, window: int = 400) -> None:
        self._open: list[float] = []
        self._window = window
        self._last_closed_at = -1e9

    def threshold(self) -> float:
        if len(self._open) < 30:
            return CLOSED_EAR_MAX * 0.85
        base = sorted(self._open)[len(self._open) // 2]
        return max(CLOSED_EAR_MIN, min(CLOSED_EAR_MAX, base * CLOSED_FRACTION))

    def update(self, left_ear: float, right_ear: float, blink: bool, now: float) -> None:
        hi = max(left_ear, right_ear)
        if not blink and hi > CLOSED_EAR_MAX:
            self._open.append(hi)
            if len(self._open) > self._window:
                del self._open[: -self._window]
        if hi <= self.threshold():
            self._last_closed_at = now

    def closed(self, now: float) -> bool:
        return (now - self._last_closed_at) <= CLOSED_FLICKER_S
BLINK_ARM_S = 0.25
BLINK_SEND_S = 0.6
FINALIZE_S = 0.7
SEND_IT_RE = re.compile(r"[\s,.;:!?-]*\bsend it\b[\s.!?]*$", re.IGNORECASE)
VOICE_AGENTS = ("claude", "agy")
# Dictation is keypress-driven (F5 / held Space), so a busy agent is fine: both CLIs queue
# the prompt. Only a pane sitting on a permission prompt is skipped, where a key could
# answer it.
_BLOCKED_STATUSES = ("waiting",)

F5 = (27, 91, 49, 53, 126)  # ESC [ 1 5 ~
ENTER = (13,)
BACKSPACE = 127


_BADGE_AGENTS = (("🟠", "claude"), ("[CC]", "claude"), ("🔵", "agy"), ("[AGY]", "agy"), ("🟢", "codex"), ("[CDX]", "codex"))


def agent_status_from_title(title: str) -> tuple[str, str]:
    """Infer (agent, status) from a panemog pane title like ``🟠 ✓ voice chat``."""
    t = str(title or "")
    agent = next((a for badge, a in _BADGE_AGENTS if badge in t), "")
    if "WAIT" in t or "!" in t[:12]:
        status = "waiting"
    elif "●" in t[:8]:
        status = "working"
    elif "✓" in t[:8] or "READY" in t:
        status = "done"
    else:
        status = "idle"
    return agent, status


# Footer signatures, for when a pane's title badge is stale (agent swapped in place).
_SCREEN_SIGS = (
    ("agy", re.compile(r"Gemini \d|Orchestrator ·|enter or f5 to insert|● Live \d")),
    ("claude", re.compile(r"bypass permissions|shift\+tab to cycle\)|⏵⏵|accept edits on")),
)


def agent_from_screen(screen: str) -> str | None:
    """Which voice-capable CLI the pane is showing, judged from its last lines."""
    lines = [ln for ln in screen.splitlines() if ln.strip()]  # dumps end in blank rows
    tail = "\n".join(lines[-8:])
    hits = [name for name, rx in _SCREEN_SIGS if rx.search(tail)]
    return hits[0] if len(hits) == 1 else None


def claude_voice_enabled(settings_path: Path | None = None) -> bool:
    """True when ~/.claude/settings.json has voice dictation turned on."""
    path = settings_path or (Path.home() / ".claude" / "settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    voice = data.get("voice")
    if isinstance(voice, dict):
        return bool(voice.get("enabled")) and str(voice.get("mode") or "hold") == "hold"
    return bool(data.get("voiceEnabled"))


def ensure_claude_voice_enabled(settings_path: Path | None = None) -> bool:
    """Turn on Claude Code hold-to-talk in user settings (same as running ``/voice``).

    Only the ``voice`` / ``voiceEnabled`` keys change; the rest of the file is kept.
    Claude reloads settings live, so open sessions pick it up.
    """
    path = settings_path or (Path.home() / ".claude" / "settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return False  # never overwrite a settings file we cannot parse
    if not isinstance(data, dict):
        return False
    voice = data.get("voice") if isinstance(data.get("voice"), dict) else {}
    voice = dict(voice)
    voice["enabled"] = True
    voice["mode"] = "hold"
    data["voice"] = voice
    data["voiceEnabled"] = True
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".panemog-tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return False
    log("enabled Claude Code voice dictation (hold) in user settings")
    return True


# Claude's hold-to-talk on Space types a few warm-up spaces that can stay in the prompt.
# A modifier combo starts recording on the first keypress with no warm-up (Claude docs,
# "voice-dictation"), so panemog adds this extra binding (Space keeps working) and holds it.
CLAUDE_PTT_KEY = "meta+k"
CLAUDE_PTT_BYTES = (27, 107)  # Option+K as a terminal sends it: ESC k
SPACE_BYTES = (32,)


def ensure_claude_ptt_binding(path: Path | None = None) -> bool:
    """Make sure ``meta+k`` triggers ``voice:pushToTalk`` in Claude's Chat context.

    Adds only that one binding; never replaces a different action on the key and never
    rewrites a file it can't parse. Claude reloads keybindings live. True when usable.
    """
    path = path or (Path.home() / ".claude" / "keybindings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"bindings": []}
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not isinstance(data.setdefault("bindings", []), list):
        return False
    chat = next(
        (b for b in data["bindings"] if isinstance(b, dict) and b.get("context") == "Chat"),
        None,
    )
    if chat is None:
        chat = {"context": "Chat", "bindings": {}}
        data["bindings"].append(chat)
    keys = chat.setdefault("bindings", {})
    if not isinstance(keys, dict):
        return False
    current = keys.get(CLAUDE_PTT_KEY)
    if current == "voice:pushToTalk":
        return True
    if current is not None:
        return False  # the user bound Option+K to something else: leave it, use Space
    keys[CLAUDE_PTT_KEY] = "voice:pushToTalk"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".panemog-tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return False
    log("added Option+K push-to-talk to Claude Code keybindings (no warm-up spaces)")
    return True


def strip_send_it(line: str) -> tuple[str, int] | None:
    """If ``line`` ends with "send it", return (kept text, chars to delete)."""
    m = SEND_IT_RE.search(line.rstrip("\n"))
    if not m:
        return None
    tail = line.rstrip("\n")[m.start():]
    return line.rstrip("\n")[: m.start()], len(tail)


def find_send_it(screen: str, baseline: set[str] | frozenset[str] = frozenset()) -> int | None:
    """Return the number of chars to delete if the prompt line ends with "send it".

    Lines already on screen when dictation started (``baseline``) are ignored, so agent
    output that happens to end in "send it" never triggers a send.
    """
    lines = [ln.rstrip() for ln in screen.splitlines() if ln.strip()]
    for ln in reversed(lines[-12:]):
        if ln in baseline:
            continue
        # Strip TUI box borders around the input.
        core = ln.strip().strip("│|").rstrip()
        hit = strip_send_it(core)
        if hit is not None:
            return hit[1]
    return None


def play_voice_cue(kind: str) -> None:
    """Audible feedback that does not depend on sound mode (eyes may be closed)."""
    try:
        from panemog.atari_sfx import sfx_dir

        name = {"arm": "hover_3.wav", "sent": "ack_combo_4.wav", "on": "popup_open.wav", "off": "popup_close.wav"}.get(kind)
        if not name:
            return
        path = sfx_dir() / name
        if path.is_file():
            subprocess.Popen(
                ["afplay", "-v", "0.6", str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception:
        pass


class _HoldSpace:
    """Emulate a held key (Space, or Option+K) by writing it at key-repeat rate."""

    def __init__(
        self,
        write: Callable[..., Any],
        session: str,
        pane: str,
        interval: float = 0.033,
        key: tuple[int, ...] = SPACE_BYTES,
    ) -> None:
        self.key = key
        self._write = write
        self._session = session
        self._pane = pane
        self._interval = interval
        self._stop = threading.Event()
        self.sent = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._write(self._session, self._pane, *self.key)
            self.sent += 1
            self._stop.wait(self._interval)

    def release(self) -> int:
        self._stop.set()
        self._thread.join(timeout=1.0)
        return self.sent


class VoiceFollower:
    """Owns which pane is dictating and the blink / "send it" submit gestures."""

    def __init__(
        self,
        session: str,
        *,
        write_bytes_fn: Callable[..., Any],
        dump_screen_fn: Callable[[str, str], str | None],
        cue_fn: Callable[[str], Any] = play_voice_cue,
        claude_ready_fn: Callable[[], bool] = claude_voice_enabled,
        claude_enable_fn: Callable[[], bool] = ensure_claude_voice_enabled,
        clock: Callable[[], float] = time.monotonic,
        mic: Any = None,
        # Default off so tests never touch ~/.claude; the daemon passes the real one.
        claude_ptt_fn: Callable[[], bool] = lambda: False,
    ) -> None:
        self.session = session
        self._write = write_bytes_fn
        self._dump = dump_screen_fn
        self._cue = cue_fn
        self._claude_ready = claude_ready_fn
        self._claude_enable = claude_enable_fn
        self._clock = clock
        self.active_pane: str | None = None
        self.active_agent: str | None = None
        self._hold: _HoldSpace | None = None
        self._started_at = 0.0
        self._verified = False
        self._closed_since: float | None = None
        self._armed = False
        self._last_scan = 0.0
        self._scan_busy = False
        self._scan_result: str | None = None
        self._baseline: set[str] = set()
        self._failed_pane: str | None = None
        self._cand: str | None = None
        self._cand_since = 0.0
        self._away_since: float | None = None
        self._last_stop: dict[str, float] = {}
        self._agy_released_at = -1e9
        self._agy_busy: dict[str, int] = {}
        self.hint: str | None = None
        # Pause detection (mic: object with set_active(bool) and level() -> dBFS | None).
        self._mic = mic
        self._claude_ptt = claude_ptt_fn
        self._floor_db: float | None = None
        self._speech_s = 0.0
        self._last_voice_at = -1e9
        self._last_level_at: float | None = None
        self._commit: dict[str, Any] | None = None

    # -- driver -----------------------------------------------------------
    def _start(self, pane: str, agent: str) -> bool:
        tid = f"terminal_{pane}"
        screen0 = self._dump(self.session, tid) or ""
        seen = agent_from_screen(screen0)
        if seen and seen != agent:
            log(f"[{self.session}] pane {pane} shows {seen}, title said {agent or '?'}; using {seen}")
            agent = seen
        if agent == "agy":
            self._write(self.session, tid, *F5)
        elif agent == "claude":
            # Re-assert on every hand-off: the user may have run /voice off since.
            if not self._claude_ready():
                if self._claude_enable():
                    self.hint = "CLAUDE VOICE ON"
                if not self._claude_ready():
                    self.hint = self.hint or "CLAUDE: run /voice once"
                    return False
            try:
                ptt = bool(self._claude_ptt())
            except Exception:
                ptt = False
            self._hold = _HoldSpace(
                self._write, self.session, tid, key=CLAUDE_PTT_BYTES if ptt else SPACE_BYTES
            )
        else:
            return False
        self.active_pane, self.active_agent = pane, agent
        self._started_at = self._clock()
        self._baseline = {ln.rstrip() for ln in screen0.splitlines() if ln.strip()}
        self._scan_result = None
        self._verified = agent != "claude"
        self._speech_s = 0.0
        self._last_voice_at = -1e9
        log(f"[{self.session}] voice on -> pane {pane} ({agent})")
        return True

    def _stop(self) -> None:
        if self.active_pane is None:
            return
        tid = f"terminal_{self.active_pane}"
        if self.active_agent == "agy":
            self._write(self.session, tid, *F5)
            self._agy_released_at = self._clock()
        elif self._hold is not None:
            self._hold.release()
            self._hold = None
        log(f"[{self.session}] voice off <- pane {self.active_pane}")
        self._last_stop[self.active_pane] = self._clock()
        self.active_pane = self.active_agent = None
        self._away_since = None
        self._closed_since = None
        self._armed = False

    def stop(self) -> None:
        self._commit = None
        self._stop()
        if self._mic is not None:
            try:
                self._mic.close()
            except Exception:
                pass

    # -- pause detection -----------------------------------------------------
    def _hear(self, now: float) -> None:
        """Update speech/silence bookkeeping from the default mic's level."""
        lvl = self._mic.level() if self._mic is not None else None
        prev = self._last_level_at
        self._last_level_at = now
        if lvl is None:
            return
        # Noise floor: drops fast, rises slowly (speech can't drag it up).
        if self._floor_db is None or lvl < self._floor_db:
            self._floor_db = lvl
        else:
            self._floor_db += (lvl - self._floor_db) * 0.002
        if lvl >= max(-55.0, self._floor_db + SPEECH_OVER_FLOOR_DB):
            if prev is not None:
                self._speech_s += min(0.1, now - prev)
            self._last_voice_at = now

    def _begin_commit(self, now: float) -> None:
        pane, agent = self.active_pane, self.active_agent
        if pane is None or agent is None:
            return
        tid = f"terminal_{pane}"
        before = self._dump(self.session, tid) or ""
        baseline = set(self._baseline)
        # Stop recording without the usual pane cooldown: we restart right after.
        if agent == "agy":
            self._write(self.session, tid, *F5)
        elif self._hold is not None:
            self._hold.release()
            self._hold = None
        self.active_pane = self.active_agent = None
        self._closed_since = None
        self._armed = False
        self._commit = {"pane": pane, "agent": agent, "at": now, "before": before, "baseline": baseline}
        log(f"[{self.session}] voice pause -> commit pane {pane}")

    def _finish_commit(self, now: float, focused_pane: str | None) -> None:
        c = self._commit
        if c is None:
            return
        tid = f"terminal_{c['pane']}"
        if now - c["at"] < 0.5:
            return
        screen = self._dump(self.session, tid) or ""
        settling = re.search(r"[Tt]ranscribing|[Pp]rocessing", screen) or screen == c["before"]
        if settling and now - c["at"] < COMMIT_SETTLE_MAX_S:
            return
        self._commit = None
        n = find_send_it(screen, c["baseline"])
        if n is not None:
            self._write(self.session, tid, *([BACKSPACE] * n))
            self._write(self.session, tid, *ENTER)
            self._cue("sent")
            self._last_stop[c["pane"]] = now
            if c["agent"] == "agy":
                self._agy_released_at = now
            log(f"[{self.session}] voice sent pane {c['pane']} (said send it)")
            return
        if focused_pane == c["pane"]:
            self._start(c["pane"], c["agent"])
        else:
            self._last_stop[c["pane"]] = now
            if c["agent"] == "agy":
                self._agy_released_at = now

    def _send(self, delete_chars: int = 0) -> None:
        pane = self.active_pane
        if pane is None:
            return
        tid = f"terminal_{pane}"
        self._stop()
        self._cue("sent")

        def _finish() -> None:
            time.sleep(FINALIZE_S)  # let the CLI drop the transcript into the prompt
            if delete_chars > 0:
                self._write(self.session, tid, *([BACKSPACE] * delete_chars))
            self._write(self.session, tid, *ENTER)

        threading.Thread(target=_finish, daemon=True).start()
        log(f"[{self.session}] voice sent pane {pane}")

    # -- per-frame --------------------------------------------------------
    def tick(
        self,
        *,
        enabled: bool,
        focused_pane: str | None,
        pane_agent: dict[str, str],
        pane_status: dict[str, str],
        eyes_closed: bool,
    ) -> None:
        now = self._clock()
        sig = (enabled, focused_pane, pane_agent.get(focused_pane or "", ""), pane_status.get(focused_pane or "", ""))
        if sig != getattr(self, "_last_sig", None):
            self._last_sig = sig
            log(f"[{self.session}] voice tick enabled={sig[0]} focus={sig[1]} agent={sig[2]!r} status={sig[3]!r}")
        if not enabled:
            self._commit = None
            self._stop()
            if self._mic is not None:
                self._mic.set_active(False)
            return
        if self._mic is not None:
            self._mic.set_active(self.active_pane is not None or self._commit is not None)
        if self._commit is not None:
            self._finish_commit(now, focused_pane)
            if self._commit is not None:
                return
        if self.active_pane is not None:
            self._hear(now)
            if (
                self._speech_s >= SPEECH_MIN_S
                and now - self._last_voice_at >= PAUSE_COMMIT_S
                and (self.active_agent != "claude" or self._verified)
            ):
                self._begin_commit(now)
                return

        # Blink-to-send while dictating (gaze is frozen during a blink, so focus holds).
        if self.active_pane is not None:
            if eyes_closed:
                if self._closed_since is None:
                    self._closed_since = now
                held = now - self._closed_since
                if held >= BLINK_ARM_S and not self._armed:
                    self._armed = True
                    self._cue("arm")
                if held >= BLINK_SEND_S:
                    self._send()
                    return
            else:
                self._closed_since = None
                self._armed = False

        want = None
        if focused_pane is not None:
            agent = pane_agent.get(focused_pane, "")
            status = pane_status.get(focused_pane, "idle")
            if agent in VOICE_AGENTS and status not in _BLOCKED_STATUSES:
                want = focused_pane
        if focused_pane != self._failed_pane:
            self._failed_pane = None
        if want is not None and want == self._failed_pane:
            want = None
        if want != self._cand:
            self._cand, self._cand_since = want, now
        if self.active_pane is not None:
            if focused_pane == self.active_pane:
                # Still looking at it (even if it just went busy): keep dictating.
                self._away_since = None
            else:
                # Hysteresis: a glance across a border must not bounce dictation.
                if self._away_since is None:
                    self._away_since = now
                if now - self._away_since >= STOP_GRACE_S:
                    self._stop()
        if (
            self.active_pane is None
            and want is not None
            and now - self._cand_since >= START_DWELL_S
            and now - self._last_stop.get(want, -1e9) >= RESTART_COOLDOWN_S
            and (pane_agent[want] != "agy" or now - self._agy_released_at >= AGY_HANDOFF_S)
        ):
            self._start(want, pane_agent[want])

        if self.active_pane is None:
            return
        tid = f"terminal_{self.active_pane}"
        # Screen reads run off the gaze loop; consume the latest finished one.
        if not self._scan_busy and now - self._last_scan >= 0.5:
            self._last_scan = now
            self._scan_busy = True

            def _scan(target: str = tid) -> None:
                try:
                    self._scan_result = self._dump(self.session, target) or ""
                finally:
                    self._scan_busy = False

            threading.Thread(target=_scan, daemon=True).start()
        screen = self._scan_result
        if screen is None:
            return
        self._scan_result = None
        if not self._verified and now - self._started_at >= 1.5:
            if re.search(r"listening|keep holding|Transcribing|REC", screen):
                self._verified = True
            else:
                # Claude is not recording (voice off / not logged in): undo the typed spaces.
                hold = self._hold
                typed = hold.release() if hold is not None else 0
                if hold is not None and hold.key != SPACE_BYTES:
                    typed = 0  # Option+K types nothing
                self._hold = None
                if typed:
                    self._write(self.session, tid, *([BACKSPACE] * typed))
                self.hint = "CLAUDE VOICE NOT RECORDING"
                log(f"[{self.session}] claude voice did not start on pane {self.active_pane}; reverted")
                self._failed_pane = self.active_pane
                self.active_pane = self.active_agent = None
                return
        if self.active_agent == "agy" and any(
            AGY_BUSY_RE.search(ln) and ln.rstrip() not in self._baseline for ln in screen.splitlines()
        ):
            # Stream still held (previous pane, or a /voice live chat elsewhere): discard, retry later.
            pane = self.active_pane
            self._write(self.session, tid, *ESC)
            self._agy_busy[pane] = self._agy_busy.get(pane, 0) + 1
            log(f"[{self.session}] agy voice busy on pane {pane} (try {self._agy_busy[pane]})")
            self._last_stop[pane] = now
            self._agy_released_at = now
            self.active_pane = self.active_agent = None
            if self._agy_busy[pane] >= AGY_MAX_BUSY:
                self._failed_pane = pane
                self.hint = "AGY VOICE IN USE ELSEWHERE: ESC ANY LIVE CHAT"
            else:
                self.hint = "AGY VOICE BUSY, RETRYING"
            return
        if self.active_agent == "agy" and now - self._started_at >= 2.0:
            self._agy_busy.pop(self.active_pane, None)
        n = find_send_it(screen, self._baseline)
        if n is not None:
            self._send(delete_chars=n)
