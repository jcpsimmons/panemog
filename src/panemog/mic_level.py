"""Default-mic loudness for voice-follows-gaze pause detection.

A tiny Swift helper (assets/mic_level.swift) prints the input level in dBFS every ~50 ms.
Loudness only: no audio is stored, sent or transcribed. It runs only while a pane is
dictating, and stops a few seconds after dictation ends.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from panemog.state import log

MIC_SOURCE_PATH = Path(__file__).resolve().parent / "assets" / "mic_level.swift"
IDLE_STOP_S = 5.0  # keep the meter through quick commit/restart cycles and pane hops


def mic_binary_path() -> Path:
    return Path.home() / ".cache" / "panemog" / "bin" / "panemog-mic-level"


def ensure_mic_binary(source: Path = MIC_SOURCE_PATH) -> Path | None:
    """Compile the meter if missing or stale (hash-stamped, like the pet overlay)."""
    try:
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
    except OSError as exc:
        log(f"mic meter source missing: {exc!r}")
        return None
    bin_path = mic_binary_path()
    stamp = bin_path.with_suffix(".sha256")
    try:
        if bin_path.is_file() and stamp.is_file() and stamp.read_text().strip() == digest:
            return bin_path
    except OSError:
        pass
    swiftc = shutil.which("swiftc") or ("/usr/bin/swiftc" if os.path.exists("/usr/bin/swiftc") else None)
    if not swiftc:
        log("mic meter skipped: swiftc not found")
        return None
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=bin_path.parent, prefix=".tmp-mic-")
    os.close(fd)
    try:
        res = subprocess.run(
            [swiftc, "-O", str(source), "-o", tmp],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
        )
        if res.returncode != 0:
            log(f"mic meter compile failed: {(res.stderr or res.stdout)[:300]}")
            os.unlink(tmp)
            return None
        os.chmod(tmp, 0o755)
        os.replace(tmp, bin_path)
        stamp.write_text(digest + "\n")
        return bin_path
    except Exception as exc:
        log(f"mic meter compile error: {exc!r}")
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return None


class MicLevelMonitor:
    """Start/stop the meter on demand and expose the latest level."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._level: float | None = None
        self._level_at = 0.0
        self._want_since_off: float | None = None
        self._failed_until = 0.0
        self._lock = threading.Lock()

    def level(self) -> float | None:
        """Latest dBFS, or None when the meter isn't running or has gone quiet."""
        with self._lock:
            if self._level is None or time.monotonic() - self._level_at > 0.4:
                return None
            return self._level

    def set_active(self, active: bool) -> None:
        now = time.monotonic()
        if active:
            self._want_since_off = None
            if self._proc is None or self._proc.poll() is not None:
                self._spawn(now)
            return
        if self._proc is None:
            return
        if self._want_since_off is None:
            self._want_since_off = now
        elif now - self._want_since_off >= IDLE_STOP_S:
            self.close()

    def _spawn(self, now: float) -> None:
        if now < self._failed_until:
            return
        binary = ensure_mic_binary()
        if binary is None:
            self._failed_until = now + 300.0
            return
        try:
            self._proc = subprocess.Popen(
                [str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        except OSError as exc:
            log(f"mic meter spawn failed: {exc!r}")
            self._failed_until = now + 60.0
            return
        proc = self._proc
        threading.Thread(target=self._read, args=(proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("ERR"):
                log(f"mic meter: {line}")
                self._failed_until = time.monotonic() + 60.0
                continue
            try:
                val = float(line)
            except ValueError:
                continue
            with self._lock:
                self._level, self._level_at = val, time.monotonic()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        self._want_since_off = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
