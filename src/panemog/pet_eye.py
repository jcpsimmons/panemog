"""Camera eye-tracking bridge, session recorder, and animation exporters for CyberPet."""

from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import html
import json
import math
import os
import select
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - non-POSIX fallback
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

from panemog.state import _safe_segment, log, state_dir

SOTA_TRACKER_SOURCE_PATH = Path(__file__).resolve().parent / "assets" / "pet_eye_sota.py"
UNIGAZE_ONNX_BUILDER_PATH = Path(__file__).resolve().parent / "assets" / "unigaze_onnx.py"
# Pinned MediaPipe face landmarker (version 1; "latest" currently serves the same bytes).
SOTA_FACE_LANDMARKER_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)
SOTA_FACE_LANDMARKER_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
SOTA_FACE_LANDMARKER_SIZE = 3_758_596
# UniGaze checkpoints (MG-NC-RAI-2.0, non-commercial) pinned to a Hugging Face commit.
UNIGAZE_HF_REVISION = "d3f8335cd4b7d249adbc32389986ce49b52f6f72"
UNIGAZE_LICENSE_URL = "https://huggingface.co/UniGaze/UniGaze-models/blob/main/LICENSE.txt"
UNIGAZE_MODELS: dict[str, dict[str, Any]] = {
    "unigaze_b16": {
        "file": "unigaze_b16_joint.safetensors",
        "sha256": "2580d707b1395840ecabe7906e2cb35705f38c4ddb0be9c3c38ebb2d5546ffb8",
        "size": 346_000_000,
        "label": "UniGaze-B (default)",
    },
    "unigaze_l16": {
        "file": "unigaze_l16_joint.safetensors",
        "sha256": "bec5e71a47960f4aa3d901682671b75d500e38d80f5f84ebf3e093bffb60e3c3",
        "size": 1_217_000_000,
        "label": "UniGaze-L",
    },
    "unigaze_h14": {
        "file": "unigaze_h14_joint.safetensors",
        "sha256": "a336e7234738e9a9517fc6af7a9bc69cee16958388ad648d48c0f6b0df42ac8f",
        "size": 2_528_000_000,
        "label": "UniGaze-H (most accurate, ~7x compute)",
    },
}
DEFAULT_UNIGAZE_MODEL = "unigaze_b16"
# Legacy "auto"/"sota"/"vision" values are accepted and mapped to the single neural engine.
EYE_ENGINES: tuple[str, ...] = ("unigaze",)
EYE_MODES: tuple[str, ...] = ("off", "eyes", "follow", "focus")
EXPORT_FORMATS: tuple[str, ...] = ("json", "csv", "svg", "blender", "ae", "all")
EYE_CALIBRATION_DISCLAIMER = (
    "FULLSCREEN MODE ONLY — Terminal must be fullscreen to calibrate"
)

DEFAULT_EYE_CONFIG: dict[str, Any] = {
    "mode": "off",
    "engine": "unigaze",
    "model": DEFAULT_UNIGAZE_MODEL,
    "record": True,
    "camera": "",
    "fps": 24.0,
    "flip_x": False,
    "flip_y": False,
    "cal_x": 0.0,
    "cal_y": 0.0,
    "gain_x": 1.25,
    "gain_y": 1.25,
    "cal_affine": None,
    "cal_model": None,
    "cal_anchors": [],
    "voice": True,
    "updated_at": 0.0,
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _atomic_write_text(path: Path, text: str, prefix: str = ".tmp-eye-") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=prefix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _eye_cache_base(cache_dir: Path | str | None = None) -> Path:
    if cache_dir is not None:
        return Path(cache_dir)
    return Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "panemog"


def sota_venv_dir(cache_dir: Path | str | None = None) -> Path:
    """Return the isolated uv virtualenv path for the neural eye tracker."""
    return _eye_cache_base(cache_dir) / "eye-venv"


def sota_models_dir(cache_dir: Path | str | None = None) -> Path:
    """Return the cached models directory for MediaPipe + UniGaze weights."""
    return _eye_cache_base(cache_dir) / "eye-models"


def _model_name(model: str | None) -> str:
    name = str(model or DEFAULT_UNIGAZE_MODEL).strip().lower()
    return name if name in UNIGAZE_MODELS else DEFAULT_UNIGAZE_MODEL


def sota_runtime_status(cache_dir: Path | str | None = None, model: str | None = None) -> dict[str, Any]:
    """Check whether the eye-tracker venv, script, and model weights exist."""
    name = _model_name(model)
    venv_dir = sota_venv_dir(cache_dir)
    venv_py = venv_dir / "bin" / "python"
    models_dir = sota_models_dir(cache_dir)
    landmarker_path = models_dir / "face_landmarker.task"
    gaze_onnx_path = models_dir / f"{name}.onnx"
    gaze_data_path = models_dir / f"{name}.onnx.data"
    venv_ok = venv_py.is_file() and os.access(venv_py, os.X_OK)
    script_ok = SOTA_TRACKER_SOURCE_PATH.is_file()
    landmarker_ok = landmarker_path.is_file() and landmarker_path.stat().st_size > 100_000
    gaze_onnx_ok = (
        gaze_onnx_path.is_file()
        and gaze_data_path.is_file()
        and gaze_data_path.stat().st_size > 1_000_000
    )
    return {
        "ready": bool(venv_ok and script_ok and landmarker_ok and gaze_onnx_ok),
        "model": name,
        "venv_python": str(venv_py),
        "venv_ok": venv_ok,
        "script_path": str(SOTA_TRACKER_SOURCE_PATH),
        "script_ok": script_ok,
        "models_dir": str(models_dir),
        "landmarker_ok": landmarker_ok,
        "gaze_onnx_ok": gaze_onnx_ok,
    }


def eye_download_plan(cache_dir: Path | str | None = None, model: str | None = None) -> dict[str, Any]:
    """Describe what a first-time setup still needs to fetch (for the consent prompt)."""
    name = _model_name(model)
    st = sota_runtime_status(cache_dir, name)
    spec = UNIGAZE_MODELS[name]
    weights_mb = 0 if st["gaze_onnx_ok"] else round(spec["size"] / 1e6)
    runtime_mb = 0 if st["venv_ok"] else 250
    return {
        "model": name,
        "label": spec["label"],
        "weights_mb": weights_mb,
        "runtime_mb": runtime_mb,
        "total_mb": weights_mb + runtime_mb + (0 if st["landmarker_ok"] else 4),
        "disk_mb": (round(spec["size"] / 1e6) if weights_mb else 0) + (700 if runtime_mb else 0),
        "license_url": UNIGAZE_LICENSE_URL,
        "ready": st["ready"],
    }


def _find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    for cand in (Path.home() / ".local" / "bin" / "uv", Path("/opt/homebrew/bin/uv")):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _fmt_eta(seconds: float) -> str:
    if seconds != seconds or seconds < 0 or seconds > 359_999:
        return "--:--"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


class EyeSetupProgress:
    """Single-line terminal progress bar with transfer rate and ETA (plain log lines off-TTY)."""

    def __init__(self, stream: Any = None, *, total_steps: int = 5, width: int = 28) -> None:
        self.stream = stream if stream is not None else sys.stderr
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.total_steps = total_steps
        self.width = width
        self.step = 0
        self.label = ""
        self._t0 = time.monotonic()
        self._last_draw = 0.0
        self._last_pct_logged = -1
        self._rate = 0.0
        self._rate_t = 0.0
        self._rate_b = 0

    def begin(self, label: str) -> None:
        self.step += 1
        self.label = label
        self._t0 = time.monotonic()
        self._rate = 0.0
        self._rate_t = self._t0
        self._rate_b = 0
        self._last_pct_logged = -1
        self._write(f"[{self.step}/{self.total_steps}] {label}", final=not self.tty)

    def bytes(self, done: int, total: int) -> None:
        now = time.monotonic()
        if now - self._rate_t >= 0.5:
            inst = (done - self._rate_b) / max(1e-3, now - self._rate_t)
            self._rate = inst if self._rate <= 0 else 0.7 * self._rate + 0.3 * inst
            self._rate_t, self._rate_b = now, done
        if now - self._last_draw < 0.1 and done < total:
            return
        self._last_draw = now
        frac = (done / total) if total > 0 else 0.0
        pct = int(frac * 100)
        eta = _fmt_eta((total - done) / self._rate) if self._rate > 0 else "--:--"
        rate = f"{self._rate / 1e6:5.1f} MB/s" if self._rate > 0 else "  ... MB/s"
        if self.tty:
            filled = int(frac * self.width)
            bar = "█" * filled + "░" * (self.width - filled)
            self._write(
                f"[{self.step}/{self.total_steps}] {self.label}  {bar} {pct:3d}%  "
                f"{done / 1e6:,.0f}/{total / 1e6:,.0f} MB  {rate}  ETA {eta}"
            )
        elif pct // 10 > self._last_pct_logged // 10 or done >= total:
            self._last_pct_logged = pct
            self._write(f"  {pct}% {done / 1e6:,.0f}/{total / 1e6:,.0f} MB {rate.strip()} ETA {eta}", final=True)

    def spin(self, detail: str = "") -> None:
        if not self.tty:
            return
        now = time.monotonic()
        if now - self._last_draw < 0.12:
            return
        self._last_draw = now
        frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
        ch = frames[int((now - self._t0) * 10) % len(frames)]
        extra = f"  {detail}" if detail else ""
        self._write(f"[{self.step}/{self.total_steps}] {self.label}  {ch} {_fmt_eta(now - self._t0)} elapsed{extra}")

    def done(self, note: str = "ok") -> None:
        took = _fmt_eta(time.monotonic() - self._t0)
        self._write(f"[{self.step}/{self.total_steps}] {self.label}  ✓ {note} ({took})", final=True)

    def _write(self, text: str, *, final: bool = False) -> None:
        try:
            if self.tty:
                cols = shutil.get_terminal_size((100, 20)).columns
                self.stream.write("\r\x1b[2K" + text[: max(20, cols - 1)] + ("\n" if final else ""))
            else:
                self.stream.write(text + "\n")
            self.stream.flush()
        except Exception:
            pass


def _sha256_file(path: Path, chunk: int = 4 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _download_file(
    url: str,
    dest: Path,
    *,
    sha256: str | None = None,
    expected_size: int = 0,
    progress: Callable[[int, int], None] | None = None,
    timeout: float = 60.0,
    retries: int = 4,
) -> None:
    """Resumable download to ``dest`` via ``dest.part`` with optional SHA-256 pin.

    A partial file survives interruptions and is resumed with an HTTP Range request.
    The final file is only moved into place once its hash matches.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    attempt = 0
    while True:
        have = part.stat().st_size if part.is_file() else 0
        headers = {"User-Agent": "panemog/1.0"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if have and status != 206:
                    have = 0  # server ignored Range: restart
                length = int(resp.headers.get("Content-Length") or 0)
                total = (have + length) if length else (expected_size or 0)
                with part.open("ab" if have else "wb") as out:
                    done = have
                    while True:
                        buf = resp.read(1 << 20)
                        if not buf:
                            break
                        out.write(buf)
                        done += len(buf)
                        if progress is not None:
                            progress(done, max(total, done))
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and have:  # already complete
                break
            attempt += 1
            if attempt > retries or exc.code in (401, 403, 404):
                raise
            time.sleep(min(8.0, 1.5 * attempt))
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            attempt += 1
            if attempt > retries:
                raise
            time.sleep(min(8.0, 1.5 * attempt))
    if sha256:
        got = _sha256_file(part)
        if got != sha256:
            try:
                part.unlink()
            except OSError:
                pass
            raise ValueError(f"checksum mismatch for {dest.name}: got {got[:12]}…, want {sha256[:12]}…")
    os.replace(part, dest)


def _run_with_spinner(
    cmd: list[str], progress: EyeSetupProgress | None, *, timeout: float
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    t0 = time.monotonic()
    while True:
        try:
            out, err = proc.communicate(timeout=0.12)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            if time.monotonic() - t0 > timeout:
                proc.kill()
                out, err = proc.communicate()
                return subprocess.CompletedProcess(cmd, 124, out, (err or "") + "\ntimeout")
            if progress is not None:
                progress.spin()


def setup_sota_eye_runtime(
    cache_dir: Path | str | None = None,
    *,
    force: bool = False,
    model: str | None = None,
    progress: EyeSetupProgress | None = None,
) -> dict[str, Any]:
    """Provision the eye-tracking runtime: venv, MediaPipe, UniGaze weights -> ONNX, self-test.

    Every download is pinned by SHA-256 and resumable. The UniGaze checkpoint comes from the
    official Hugging Face repo and is converted to ONNX locally (never redistributed).
    """
    name = _model_name(model)
    spec = UNIGAZE_MODELS[name]
    uv_bin = _find_uv()
    if not uv_bin:
        return {"ok": False, "error": "uv_not_found"}
    for src in (SOTA_TRACKER_SOURCE_PATH, UNIGAZE_ONNX_BUILDER_PATH):
        if not src.is_file():
            return {"ok": False, "error": f"missing_script:{src}"}

    venv_dir = sota_venv_dir(cache_dir)
    venv_py = venv_dir / "bin" / "python"
    models_dir = sota_models_dir(cache_dir)
    landmarker_path = models_dir / "face_landmarker.task"
    weights_path = models_dir / spec["file"]
    onnx_path = models_dir / f"{name}.onnx"
    status = sota_runtime_status(cache_dir, name)

    # 1. Python runtime
    if progress:
        progress.begin("Python runtime (MediaPipe, ONNX Runtime, OpenCV)")
    if force or not status["venv_ok"]:
        venv_args = [uv_bin, "venv", "--python", "3.12", str(venv_dir)]
        if force:
            venv_args.insert(2, "--clear")
        res = _run_with_spinner(venv_args, progress, timeout=180)
        if res.returncode != 0:
            return {"ok": False, "error": f"uv_venv_failed:{(res.stderr or res.stdout).strip()[:300]}"}
    imp_check_code = "import mediapipe, onnxruntime, onnx, cv2, numpy" + (
        ", AVFoundation" if sys.platform == "darwin" else ""
    )
    check_imp = subprocess.run(
        [str(venv_py), "-c", imp_check_code], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
    )
    if force or check_imp.returncode != 0:
        pkgs = ["mediapipe", "onnxruntime", "onnx", "opencv-python-headless", "numpy"]
        if sys.platform == "darwin":
            pkgs.append("pyobjc-framework-AVFoundation")
        res = _run_with_spinner([uv_bin, "pip", "install", "--python", str(venv_py), *pkgs], progress, timeout=900)
        if res.returncode != 0:
            return {"ok": False, "error": f"uv_pip_failed:{(res.stderr or res.stdout).strip()[:300]}"}
    if progress:
        progress.done()

    # 2. Face landmarker
    if progress:
        progress.begin("Face landmarker (MediaPipe, 4 MB)")
    if force or not status["landmarker_ok"] or _sha256_file(landmarker_path) != SOTA_FACE_LANDMARKER_SHA256:
        try:
            _download_file(
                SOTA_FACE_LANDMARKER_URL,
                landmarker_path,
                sha256=SOTA_FACE_LANDMARKER_SHA256,
                expected_size=SOTA_FACE_LANDMARKER_SIZE,
                progress=progress.bytes if progress else None,
            )
        except Exception as exc:
            return {"ok": False, "error": f"download_failed:face_landmarker:{exc}"}
    if progress:
        progress.done()

    # 3. UniGaze weights from Hugging Face
    need_model = force or not status["gaze_onnx_ok"]
    if progress:
        progress.begin(f"{spec['label']} weights (Hugging Face)")
    if need_model and not (weights_path.is_file() and _sha256_file(weights_path) == spec["sha256"]):
        url = f"https://huggingface.co/UniGaze/UniGaze-models/resolve/{UNIGAZE_HF_REVISION}/{spec['file']}"
        try:
            _download_file(
                url,
                weights_path,
                sha256=spec["sha256"],
                expected_size=int(spec["size"]),
                progress=progress.bytes if progress else None,
            )
        except Exception as exc:
            return {"ok": False, "error": f"download_failed:{spec['file']}:{exc}"}
    if progress:
        progress.done("verified" if need_model else "cached")

    # 4. Local ONNX build
    if progress:
        progress.begin("Building ONNX graph locally")
    if need_model:
        res = _run_with_spinner(
            [str(venv_py), str(UNIGAZE_ONNX_BUILDER_PATH), str(weights_path), str(onnx_path)], progress, timeout=900
        )
        if res.returncode != 0:
            return {"ok": False, "error": f"onnx_build_failed:{(res.stderr or res.stdout).strip()[-300:]}"}
        try:
            weights_path.unlink()  # ONNX sidecar holds the same tensors; re-downloadable on demand
        except OSError:
            pass
    if progress:
        progress.done()

    # 5. Self-test
    if progress:
        progress.begin("Self-test")
    test_res = _run_with_spinner(
        [str(venv_py), str(SOTA_TRACKER_SOURCE_PATH), "--self-test", "--models-dir", str(models_dir), "--model", name],
        progress,
        timeout=180,
    )
    if test_res.returncode != 0:
        err = (test_res.stderr or test_res.stdout or "").strip()[-300:]
        return {"ok": False, "error": f"self_test_failed:{err}"}
    try:
        parsed = json.loads((test_res.stdout or "").strip().splitlines()[-1])
    except Exception:
        parsed = {"ok": True}
    if progress:
        progress.done(f"{parsed.get('infer_ms', '?')} ms/frame on CPU")
    # Drop artifacts from the retired L2CS / Apple Vision engines.
    for stale in (models_dir / "resnet34_gaze.onnx", _eye_cache_base(cache_dir) / "bin" / "panemog-eye-tracker"):
        try:
            stale.unlink()
        except OSError:
            pass
    parsed["venv_python"] = str(venv_py)
    parsed["models_dir"] = str(models_dir)
    parsed["model"] = name
    return parsed


def eye_tracker_cmd(eye_cfg: dict[str, Any], cache_dir: Path | str | None = None) -> list[str]:
    """Full argv for the neural tracker honouring fps/camera/model config, or [] if not installed."""
    prefix, _eng = resolve_eye_tracker_cmd(eye_cfg, cache_dir)
    if not prefix:
        return []
    cmd = list(prefix) + ["--fps", str(float(eye_cfg.get("fps") or 24.0))]
    cam = str(eye_cfg.get("camera") or "").strip()
    if cam:
        cmd.extend(["--camera", cam])
    for key, flag in (("hfov", "--hfov"), ("screen_w_mm", "--screen-w-mm"), ("screen_h_mm", "--screen-h-mm"), ("cam_offset_mm", "--cam-offset-mm")):
        val = eye_cfg.get(key)
        if val:
            cmd.extend([flag, str(float(val))])
    return cmd


def resolve_eye_tracker_cmd(
    eye_cfg: dict[str, Any],
    cache_dir: Path | str | None = None,
    **_legacy: Any,
) -> tuple[list[str], str]:
    """Resolve the tracker argv prefix (without fps/camera) and engine name; [] when not installed."""
    name = _model_name(eye_cfg.get("model"))
    status = sota_runtime_status(cache_dir, name)
    if not status["ready"]:
        return ([], "unigaze")
    return (
        [
            status["venv_python"],
            status["script_path"],
            "--models-dir",
            status["models_dir"],
            "--model",
            name,
        ],
        "unigaze",
    )


def list_cameras(
    cache_dir: Path | str | None = None,
    *,
    timeout: float = 20.0,
) -> list[dict[str, Any]]:
    """Return available video capture devices via the neural tracker's AVFoundation helper."""
    status = sota_runtime_status(cache_dir)
    if not status["venv_ok"] or not status["script_ok"]:
        return []
    try:
        res = subprocess.run(
            [status["venv_python"], status["script_path"], "--list-cameras"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if res.returncode != 0:
            return []
        data = json.loads((res.stdout or "").strip() or "[]")
        return data if isinstance(data, list) else []
    except Exception as exc:
        log(f"list_cameras failed: {exc!r}")
        return []


def eye_config_path(session: str, base_dir: Path | str | None = None) -> Path:
    """Return per-session eye-tracking configuration file path."""
    root = Path(base_dir) if base_dir is not None else state_dir()
    return root / "pet" / f"{_safe_segment(session)}.eye.json"


def eye_boot_status_path(session: str, base_dir: Path | str | None = None) -> Path:
    root = Path(base_dir) if base_dir is not None else state_dir()
    return root / "pet" / f"{_safe_segment(session)}.eye.boot.json"


def write_eye_boot_status(session: str, status: dict[str, Any], base_dir: Path | str | None = None) -> None:
    """Publish the tracker warm-up state (daemon -> topbar)."""
    try:
        path = eye_boot_status_path(session, base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(status) + "\n")
    except OSError:
        pass


def read_eye_boot_status(session: str, base_dir: Path | str | None = None) -> dict[str, Any]:
    try:
        raw = json.loads(eye_boot_status_path(session, base_dir).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def eye_notice_path(session: str, base_dir: Path | str | None = None) -> Path:
    root = Path(base_dir) if base_dir is not None else state_dir()
    return root / "pet" / f"{_safe_segment(session)}.eye.notice.json"


def write_eye_notice(
    session: str, text: str, ttl: float = 3.0, base_dir: Path | str | None = None
) -> None:
    """Publish a short eye notice (daemon/CLI -> topbar), shown for ``ttl`` seconds."""
    try:
        path = eye_notice_path(session, base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"text": str(text)[:60], "until_wall_ts": round(time.time() + max(0.5, float(ttl)), 2)}
        _atomic_write_text(path, json.dumps(payload) + "\n")
    except OSError:
        pass


def read_eye_notice(
    session: str, base_dir: Path | str | None = None, *, now: float | None = None
) -> str | None:
    """Return the active eye notice text, or None once it has expired."""
    try:
        raw = json.loads(eye_notice_path(session, base_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    wall = time.time() if now is None else float(now)
    if float(raw.get("until_wall_ts") or 0.0) < wall:
        return None
    text = str(raw.get("text") or "").strip()
    return text or None


def eye_gaze_path(session: str, base_dir: Path | str | None = None) -> Path:
    root = Path(base_dir) if base_dir is not None else state_dir()
    return root / "pet" / f"{_safe_segment(session)}.eye.gaze.json"


def write_eye_gaze(session: str, gaze: dict[str, Any], base_dir: Path | str | None = None) -> None:
    """Share the latest calibrated gaze (eye daemon -> pet, for eyes/follow modes)."""
    try:
        path = eye_gaze_path(session, base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(gaze) + "\n")
    except OSError:
        pass


def read_eye_gaze(
    session: str,
    base_dir: Path | str | None = None,
    *,
    max_age: float = 0.5,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Return the shared gaze sample if it is fresher than ``max_age`` seconds (wall clock)."""
    try:
        raw = json.loads(eye_gaze_path(session, base_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    wall = time.time() if now is None else float(now)
    if wall - float(raw.get("ts") or 0.0) > max_age:
        return None
    return raw


def load_pet_eye_config(session: str, base_dir: Path | str | None = None) -> dict[str, Any]:
    """Load persisted per-session eye-tracking settings merged with defaults."""
    cfg = dict(DEFAULT_EYE_CONFIG)
    path = eye_config_path(session, base_dir)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    if cfg.get("mode") not in EYE_MODES:
        cfg["mode"] = "off"
    cfg["engine"] = "unigaze"
    cfg["model"] = _model_name(cfg.get("model"))
    cfg["record"] = bool(cfg.get("record", True))
    cfg["camera"] = str(cfg.get("camera") or "")
    cfg["fps"] = _clamp(float(cfg.get("fps", 15.0) or 15.0), 2.0, 60.0)
    cfg["flip_x"] = bool(cfg.get("flip_x", False))
    cfg["flip_y"] = bool(cfg.get("flip_y", False))
    cfg["cal_x"] = _clamp(float(cfg.get("cal_x", 0.0) or 0.0), -1.0, 1.0)
    cfg["cal_y"] = _clamp(float(cfg.get("cal_y", 0.0) or 0.0), -1.0, 1.0)
    cfg["gain_x"] = _clamp(float(cfg.get("gain_x", 1.25) or 1.25), 0.2, 4.0)
    cfg["gain_y"] = _clamp(float(cfg.get("gain_y", 1.25) or 1.25), 0.2, 4.0)
    raw_aff = cfg.get("cal_affine")
    if isinstance(raw_aff, (list, tuple)) and len(raw_aff) == 6:
        try:
            parsed = [float(v) for v in raw_aff]
            cfg["cal_affine"] = parsed if all(math.isfinite(v) for v in parsed) else None
        except (TypeError, ValueError):
            cfg["cal_affine"] = None
    else:
        cfg["cal_affine"] = None

    raw_model = cfg.get("cal_model")
    if (
        isinstance(raw_model, dict)
        and isinstance(raw_model.get("wx"), (list, tuple))
        and isinstance(raw_model.get("wy"), (list, tuple))
        and len(raw_model["wx"]) >= 7
        and len(raw_model["wx"]) == len(raw_model["wy"])
    ):
        try:
            wx = [float(v) for v in raw_model["wx"]]
            wy = [float(v) for v in raw_model["wy"]]
            if all(math.isfinite(v) for v in wx + wy):
                cfg["cal_model"] = {"wx": wx, "wy": wy}
            else:
                cfg["cal_model"] = None
        except (TypeError, ValueError):
            cfg["cal_model"] = None
    else:
        cfg["cal_model"] = None

    raw_anchors = cfg.get("cal_anchors")
    clean_anchors: list[dict[str, Any]] = []
    if isinstance(raw_anchors, list):
        for item in raw_anchors:
            if not isinstance(item, dict):
                continue
            rf = item.get("features")
            if not isinstance(rf, (list, tuple)) or len(rf) < 6:
                continue
            try:
                feats = [float(v) for v in rf]
                tnx = _clamp(float(item.get("nx", 0.5)), 0.0, 1.0)
                tny = _clamp(float(item.get("ny", 0.5)), 0.0, 1.0)
                if all(math.isfinite(v) for v in feats):
                    clean_anchors.append({"features": feats, "nx": tnx, "ny": tny})
            except (TypeError, ValueError):
                continue
    cfg["cal_anchors"] = clean_anchors
    return cfg


def save_pet_eye_config(
    session: str,
    cfg: dict[str, Any],
    base_dir: Path | str | None = None,
) -> Path:
    """Atomically persist per-session eye-tracking configuration."""
    merged = dict(DEFAULT_EYE_CONFIG)
    merged.update(cfg)
    if merged.get("mode") not in EYE_MODES:
        merged["mode"] = "off"
    merged["engine"] = "unigaze"
    merged["model"] = _model_name(merged.get("model"))
    merged["updated_at"] = round(time.time(), 3)
    path = eye_config_path(session, base_dir)
    _atomic_write_text(path, json.dumps(merged, indent=2, sort_keys=True) + "\n")
    return path


_CAL_KEYS = ("cal_x", "cal_y", "cal_affine", "cal_model", "cal_anchors")


def _save_eye_calibration(session: str, eye_cfg: dict[str, Any], base_dir: Path | str | None = None) -> Path:
    """Persist only the calibration fields onto the live config.

    Calibration runs for ~30 s from a config snapshot; writing the whole snapshot back
    would clobber anything changed meanwhile (e.g. eye mode turned on mid-calibration).
    """
    live = load_pet_eye_config(session, base_dir)
    for key in _CAL_KEYS:
        if key in eye_cfg:
            live[key] = eye_cfg[key]
    return save_pet_eye_config(session, live, base_dir)


def eye_is_calibrated(eye_cfg: dict[str, Any]) -> bool:
    """True when the config holds any fitted gaze calibration."""
    return bool(eye_cfg.get("cal_model") or eye_cfg.get("cal_affine") or eye_cfg.get("cal_anchors"))


class GazeCursorFilter:
    """Fixation/saccade-aware 2-D cursor filter for a gaze reticle.

    Eyes alternate between fixations (tiny tremor/noise) and saccades (fast jumps), so one
    low-pass filter must trade jitter against lag. Following the I-VT split (Salvucci &
    Goldberg 2000) and saccade-aware smoothing for gaze pointing (Kumar et al. 2008):

    * Fixation: heavy exponential smoothing (time constant ``fix_tau``), so the reticle sits
      still on a pane.
    * Mid-size drift / smooth pursuit: the gain rises with distance, so it glides.
    * Saccade: a jump beyond ``jump`` (screen fraction) confirmed by ``confirm`` consecutive
      samples snaps to their mean at once; a lone outlier is ignored.
    """

    def __init__(
        self,
        *,
        jump: float = 0.07,
        confirm: int = 2,
        fix_tau: float = 0.22,
        move_tau: float = 0.05,
    ) -> None:
        self.jump = max(1e-3, float(jump))
        self.confirm = max(1, int(confirm))
        self.fix_tau = max(1e-3, float(fix_tau))
        self.move_tau = max(1e-3, float(move_tau))
        self.reset()

    def reset(self) -> None:
        self.x: float | None = None
        self.y: float | None = None
        self._t: float | None = None
        self._pending: list[tuple[float, float]] = []

    def step(self, zx: float, zy: float, t: float) -> tuple[float, float]:
        if self.x is None or self.y is None or self._t is None:
            self.x, self.y, self._t = float(zx), float(zy), float(t)
            return self.x, self.y
        dt = max(1e-3, min(0.25, float(t) - self._t))
        self._t = float(t)
        d = math.hypot(zx - self.x, zy - self.y)
        if d >= self.jump:
            self._pending.append((float(zx), float(zy)))
            if len(self._pending) >= self.confirm:
                pts = self._pending[-self.confirm :]
                # Saccade only if the confirming samples agree with each other.
                cx = sum(p[0] for p in pts) / len(pts)
                cy = sum(p[1] for p in pts) / len(pts)
                spread = max(math.hypot(p[0] - cx, p[1] - cy) for p in pts)
                if spread < self.jump * 0.75:
                    self.x, self.y = cx, cy
                    self._pending = []
                else:
                    self._pending = self._pending[-1:]
            return self.x, self.y
        self._pending = []
        # Gain ramps from fixation smoothing (small d) to near-direct motion (d ~ jump).
        r = min(1.0, d / self.jump)
        tau = self.fix_tau + (self.move_tau - self.fix_tau) * (r * r)
        a = 1.0 - math.exp(-dt / tau)
        self.x += (zx - self.x) * a
        self.y += (zy - self.y) * a
        return self.x, self.y


class OneEuroFilter:
    """Adaptive low-pass filter: steady at fixation, responsive on fast saccades."""

    def __init__(
        self,
        min_cutoff: float = 0.9,
        beta: float = 1.8,
        d_cutoff: float = 1.0,
    ) -> None:
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self._x_prev: float | None = None
        self._dx_prev: float = 0.0
        self._t_prev: float | None = None

    def reset(self) -> None:
        """Reset filter history (e.g., after calibration or mode change)."""
        self._x_prev = None
        self._dx_prev = 0.0
        self._t_prev = None

    @staticmethod
    def _alpha(dt: float, cutoff: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(1e-4, cutoff))
        return 1.0 / (1.0 + tau / dt)

    def filter(self, x: float, t: float | None = None) -> float:
        """Filter one scalar measurement ``x`` at timestamp ``t`` (seconds)."""
        val = float(x)
        now = float(t if t is not None else time.monotonic())
        if self._x_prev is None or self._t_prev is None:
            self._x_prev = val
            self._dx_prev = 0.0
            self._t_prev = now
            return val
        dt = max(1e-3, min(0.5, now - self._t_prev))
        self._t_prev = now

        dx = (val - self._x_prev) / dt
        a_d = self._alpha(dt, self.d_cutoff)
        dx_hat = a_d * dx + (1.0 - a_d) * self._dx_prev
        self._dx_prev = dx_hat

        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a_x = self._alpha(dt, cutoff)
        x_hat = a_x * val + (1.0 - a_x) * self._x_prev
        self._x_prev = x_hat
        return x_hat


class KalmanFilter2D:
    """2-D damped constant-velocity Kalman filter with adaptive saccade snap."""

    def __init__(
        self,
        process_noise: float = 0.45,
        meas_noise: float = 0.012,
        saccade_jump: float = 0.14,
        meas_noise_y: float | None = None,
    ) -> None:
        self.process_noise = max(1e-4, float(process_noise))
        self.meas_noise = max(1e-5, float(meas_noise))
        self.meas_noise_y = (
            self.meas_noise if meas_noise_y is None else max(1e-5, float(meas_noise_y))
        )
        self.saccade_jump = max(0.01, float(saccade_jump))
        self._t_prev: float | None = None
        # Per-axis state: [pos, vel] and 2x2 covariance
        self._x: list[float] | None = None
        self._px: list[list[float]] = [[1.0, 0.0], [0.0, 1.0]]
        self._y: list[float] | None = None
        self._py: list[list[float]] = [[1.0, 0.0], [0.0, 1.0]]

    def reset(self) -> None:
        self._t_prev = None
        self._x = None
        self._y = None
        self._px = [[1.0, 0.0], [0.0, 1.0]]
        self._py = [[1.0, 0.0], [0.0, 1.0]]

    def _step_axis(
        self,
        state: list[float],
        cov: list[list[float]],
        z: float,
        dt: float,
        r_eff: float,
    ) -> float:
        damp = 0.85
        pos = state[0] + dt * state[1]
        vel = state[1] * damp

        # Predicted covariance F P F^T + Q
        p00 = cov[0][0] + dt * (cov[1][0] + cov[0][1] + dt * cov[1][1])
        p01 = damp * (cov[0][1] + dt * cov[1][1])
        p10 = damp * (cov[1][0] + dt * cov[1][1])
        p11 = damp * damp * cov[1][1]

        q_pos = self.process_noise * (dt ** 3) * 0.25
        q_cross = self.process_noise * (dt ** 2) * 0.5
        q_vel = self.process_noise * dt
        p00 += q_pos
        p01 += q_cross
        p10 += q_cross
        p11 += q_vel

        s = max(1e-9, p00 + r_eff)
        k0 = p00 / s
        k1 = p10 / s
        innov = z - pos
        state[0] = pos + k0 * innov
        state[1] = vel + k1 * innov

        cov[0][0] = (1.0 - k0) * p00
        cov[0][1] = (1.0 - k0) * p01
        cov[1][0] = p10 - k1 * p00
        cov[1][1] = p11 - k1 * p01
        return state[0]

    def filter(self, zx: float, zy: float, t: float | None = None) -> tuple[float, float]:
        now = float(t if t is not None else time.monotonic())
        mx = float(zx)
        my = float(zy)
        if self._x is None or self._y is None or self._t_prev is None:
            self._x = [mx, 0.0]
            self._y = [my, 0.0]
            self._px = [[0.01, 0.0], [0.0, 0.1]]
            self._py = [[0.01, 0.0], [0.0, 0.1]]
            self._t_prev = now
            return (mx, my)

        dt = max(1e-3, min(0.5, now - self._t_prev))
        self._t_prev = now
        jump = math.hypot(mx - self._x[0], my - self._y[0])
        scale = 0.08 if jump >= self.saccade_jump else 1.0
        r_eff_x = self.meas_noise * scale
        r_eff_y = self.meas_noise_y * scale
        fx = self._step_axis(self._x, self._px, mx, dt, r_eff_x)
        fy = self._step_axis(self._y, self._py, my, dt, r_eff_y)
        return (fx, fy)


class GazeStabilizer:
    """Anisotropic 3/5-frame median + Kalman + 2-frame I-VT saccade gate + elliptical deadband."""

    def __init__(
        self,
        deadband_radius: float = 0.052,
        ivt_vel_thresh: float = 0.65,
        process_noise: float = 0.22,
        meas_noise: float = 0.025,
        saccade_jump: float = 0.18,
        *,
        deadband_y: float | None = None,
        meas_noise_y: float | None = None,
        y_median_window: int = 5,
    ) -> None:
        self.deadband_radius = max(0.0, float(deadband_radius))
        self.deadband_y = (
            max(self.deadband_radius, self.deadband_radius * 1.38)
            if deadband_y is None
            else max(0.0, float(deadband_y))
        )
        self.y_median_window = max(3, int(y_median_window))
        self.ivt_vel_thresh = max(0.01, float(ivt_vel_thresh))
        eff_meas_y = (float(meas_noise) * 2.2) if meas_noise_y is None else float(meas_noise_y)
        self.kalman = KalmanFilter2D(
            process_noise=process_noise,
            meas_noise=meas_noise,
            meas_noise_y=eff_meas_y,
            saccade_jump=saccade_jump,
        )
        self._anchor: tuple[float, float] | None = None
        self._prev_med: tuple[float, float] | None = None
        self._prev_t: float | None = None
        self._buf_x: list[float] = []
        self._buf_y: list[float] = []
        self._saccade_streak: int = 0

    def reset(self) -> None:
        self.kalman.reset()
        self._anchor = None
        self._prev_med = None
        self._prev_t = None
        self._buf_x.clear()
        self._buf_y.clear()
        self._saccade_streak = 0

    @staticmethod
    def _median(buf: list[float]) -> float:
        s = sorted(buf)
        mid = len(s) // 2
        if len(s) % 2 == 0:
            return (s[mid - 1] + s[mid]) * 0.5
        return s[mid]

    def step(self, raw_nx: float, raw_ny: float, t: float | None = None) -> tuple[float, float]:
        now = float(t if t is not None else time.monotonic())
        rx = _clamp(float(raw_nx), 0.0, 1.0)
        ry = _clamp(float(raw_ny), 0.0, 1.0)

        self._buf_x.append(rx)
        self._buf_y.append(ry)
        if len(self._buf_x) > 3:
            del self._buf_x[:-3]
        if len(self._buf_y) > self.y_median_window:
            del self._buf_y[: -self.y_median_window]
        mx = self._median(self._buf_x)
        my = self._median(self._buf_y)

        kx, ky = self.kalman.filter(mx, my, now)
        kx = _clamp(kx, 0.0, 1.0)
        ky = _clamp(ky, 0.0, 1.0)

        speed = 0.0
        if self._prev_med is not None and self._prev_t is not None:
            dt = max(1e-3, now - self._prev_t)
            speed = math.hypot(mx - self._prev_med[0], my - self._prev_med[1]) / dt
        self._prev_med = (mx, my)
        self._prev_t = now

        if speed >= self.ivt_vel_thresh:
            self._saccade_streak += 1
        else:
            self._saccade_streak = 0

        if self._anchor is None:
            outside_deadband = True
        elif self.deadband_radius > 0.0 and self.deadband_y > 0.0:
            outside_deadband = (
                math.hypot(
                    (kx - self._anchor[0]) / self.deadband_radius,
                    (ky - self._anchor[1]) / self.deadband_y,
                )
                > 1.0
            )
        else:
            outside_deadband = (
                math.hypot(kx - self._anchor[0], ky - self._anchor[1]) > self.deadband_radius
            )

        if self._anchor is None or self._saccade_streak >= 2 or outside_deadband:
            self._anchor = (kx, ky)

        return self._anchor


def _apply_feature_flips(
    features: Sequence[float],
    flip_x: bool,
    flip_y: bool,
) -> list[float]:
    n = 8 if len(features) >= 8 else 6
    f = [float(v) for v in features[:n]]
    if flip_x:
        f[0] = -f[0]
        f[2] = -f[2]
        f[4] = -f[4]
        if n >= 8:
            f[7] = -f[7]
    if flip_y:
        f[1] = -f[1]
        f[3] = -f[3]
        f[5] = -f[5]
    return f


def expand_eye_features(
    features: Sequence[float],
    *,
    flip_x: bool = False,
    flip_y: bool = False,
) -> list[float]:
    """Flip raw features and expand SOTA 10-D->15-D (Y-curvature/corner terms) or Vision 6-D/8-D->10-D."""
    if len(features) >= 10:
        f = [float(v) for v in features[:10]]
        if flip_x:
            for idx in (0, 2, 4, 6, 8):
                f[idx] = -f[idx]
        if flip_y:
            for idx in (1, 3, 5, 7, 9):
                f[idx] = -f[idx]
        # 5 quadratic Y-curvature & X*Y corner-coupling features for SOTA 10-D input
        f.extend(
            (
                f[1] * f[1],
                f[5] * f[5],
                f[7] * f[7],
                f[0] * f[1],
                f[4] * f[5],
            )
        )
        return f
    f = _apply_feature_flips(features, flip_x, flip_y)
    if len(f) >= 8:
        f.append(f[2] * f[6])
        f.append(f[3] * f[6])
    return f


def apply_calibration(
    raw_gaze_x: float,
    raw_gaze_y: float,
    cfg: dict[str, Any],
    *,
    features: Sequence[float] | None = None,
) -> tuple[float, float, float, float]:
    """Apply flip and 6-D/10-D ridge model, 2-D affine, or single-point calibration."""
    flip_x = bool(cfg.get("flip_x"))
    flip_y = bool(cfg.get("flip_y"))
    model = cfg.get("cal_model")
    if (
        features is not None
        and len(features) >= 6
        and isinstance(model, dict)
        and isinstance(model.get("wx"), (list, tuple))
        and isinstance(model.get("wy"), (list, tuple))
        and len(model["wx"]) >= 7
        and len(model["wx"]) == len(model["wy"])
    ):
        fv = expand_eye_features(features, flip_x=flip_x, flip_y=flip_y)
        need_d = len(model["wx"]) - 1
        if len(fv) < need_d and len(fv) >= 6:
            need_d = 6
        if len(fv) >= need_d:
            wx = [float(v) for v in model["wx"]]
            wy = [float(v) for v in model["wy"]]
            nx = _clamp(wx[0] + sum(wx[j + 1] * fv[j] for j in range(need_d)), 0.0, 1.0)
            ny = _clamp(wy[0] + sum(wy[j + 1] * fv[j] for j in range(need_d)), 0.0, 1.0)
            gx = _clamp(nx * 2.0 - 1.0, -1.0, 1.0)
            gy = _clamp(1.0 - ny * 2.0, -1.0, 1.0)
            return gx, gy, nx, ny

    rx = -float(raw_gaze_x) if flip_x else float(raw_gaze_x)
    ry = -float(raw_gaze_y) if flip_y else float(raw_gaze_y)
    aff = cfg.get("cal_affine")
    if isinstance(aff, (list, tuple)) and len(aff) == 6:
        a0, a1, a2, b0, b1, b2 = (float(v) for v in aff)
        nx = _clamp(a0 + a1 * rx + a2 * ry, 0.0, 1.0)
        ny = _clamp(b0 + b1 * rx + b2 * ry, 0.0, 1.0)
        gx = _clamp(nx * 2.0 - 1.0, -1.0, 1.0)
        gy = _clamp(1.0 - ny * 2.0, -1.0, 1.0)
        return gx, gy, nx, ny

    cal_x = float(cfg.get("cal_x", 0.0) or 0.0)
    cal_y = float(cfg.get("cal_y", 0.0) or 0.0)
    gain_x = float(cfg.get("gain_x", 1.25) or 1.25)
    gain_y = float(cfg.get("gain_y", 1.25) or 1.25)

    gx = _clamp((rx - cal_x) * gain_x, -1.0, 1.0)
    gy = _clamp((ry - cal_y) * gain_y, -1.0, 1.0)
    nx = _clamp((gx + 1.0) * 0.5, 0.0, 1.0)
    ny = _clamp((1.0 - gy) * 0.5, 0.0, 1.0)
    return gx, gy, nx, ny


def _solve_linear_nxn(mat: list[list[float]], rhs: list[float]) -> list[float]:
    """Solve an N x N linear system using Gaussian elimination with partial pivoting."""
    n = len(rhs)
    a = [list(row) for row in mat]
    b = list(rhs)
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if piv != col:
            a[col], a[piv] = a[piv], a[col]
            b[col], b[piv] = b[piv], b[col]
        diag = a[col][col]
        if abs(diag) < 1e-12:
            a[col][col] = 1e-12 if diag >= 0 else -1e-12
            diag = a[col][col]
        for r in range(col + 1, n):
            factor = a[r][col] / diag
            for c in range(col, n):
                a[r][c] -= factor * a[col][c]
            b[r] -= factor * b[col]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = b[r] - sum(a[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / a[r][r]
    return x


def fit_feature_calibration(
    pairs: Sequence[tuple[Sequence[float], float, float]],
    *,
    ridge: float = 0.25,
    weights: Sequence[float] | None = None,
) -> tuple[dict[str, list[float]], float]:
    """Fit standardized weighted N-D ridge regression ``features -> (nx, ny)``."""
    if not pairs:
        return ({"wx": [0.5] + [0.0] * 6, "wy": [0.5] + [0.0] * 6}, 0.0)

    d = min(len(p[0]) for p in pairs)
    if d < 1:
        return ({"wx": [0.5], "wy": [0.5]}, 0.0)

    sample_w = (
        [max(1e-3, float(weights[i])) for i in range(len(pairs))]
        if weights is not None and len(weights) == len(pairs)
        else [1.0] * len(pairs)
    )
    w_sum = max(1e-6, sum(sample_w))

    r_val = max(1e-4, float(ridge))
    means = [0.0] * d
    stds = [1.0] * d
    penalties = [r_val] * d
    for j in range(d):
        m = sum(sample_w[idx] * float(pairs[idx][0][j]) for idx in range(len(pairs))) / w_sum
        means[j] = m
        var = sum(sample_w[idx] * ((float(pairs[idx][0][j]) - m) ** 2) for idx in range(len(pairs))) / w_sum
        raw_std = math.sqrt(var)
        if j in (0, 1):
            stds[j] = max(0.10, raw_std)
            penalties[j] = r_val
        elif j >= 10:
            stds[j] = max(0.015, raw_std)
            penalties[j] = r_val * (2.0 if raw_std >= 0.008 else 25.0)
        elif raw_std >= 0.06:
            stds[j] = max(0.08, raw_std)
            penalties[j] = r_val
        else:
            stds[j] = max(0.25, raw_std)
            penalties[j] = r_val * 25.0

    dim = d + 1
    ztz = [[0.0] * dim for _ in range(dim)]
    ztx = [0.0] * dim
    zty = [0.0] * dim
    for idx, (feats, tnx, tny) in enumerate(pairs):
        wi = sample_w[idx]
        z = [1.0] + [(float(feats[j]) - means[j]) / stds[j] for j in range(d)]
        for i in range(dim):
            zi_w = wi * z[i]
            for k in range(dim):
                ztz[i][k] += zi_w * z[k]
            ztx[i] += zi_w * float(tnx)
            zty[i] += zi_w * float(tny)

    if d == 15:
        x_prim = {0, 2, 4, 6, 8}
        y_prim = {1, 3, 5, 7, 9}
        y_quad = {10, 11, 12}
        xy_quad = {13, 14}
        ztz_x = [list(row) for row in ztz]
        ztz_y = [list(row) for row in ztz]
        for j in range(d):
            base_pen = penalties[j]
            if j in x_prim:
                px_pen = base_pen
            elif j in xy_quad:
                px_pen = base_pen * 3.0
            else:
                px_pen = base_pen * 8.0
            if j in y_prim:
                py_pen = base_pen
            elif j in y_quad:
                py_pen = base_pen * 3.0
            elif j in xy_quad:
                py_pen = base_pen * 4.5
            else:
                py_pen = base_pen * 8.0
            ztz_x[j + 1][j + 1] += px_pen
            ztz_y[j + 1][j + 1] += py_pen
        ux = _solve_linear_nxn(ztz_x, ztx)
        uy = _solve_linear_nxn(ztz_y, zty)
    else:
        for j in range(d):
            ztz[j + 1][j + 1] += penalties[j]
        ux = _solve_linear_nxn(ztz, ztx)
        uy = _solve_linear_nxn(ztz, zty)

    def _unstd(u: list[float]) -> list[float]:
        coef = [u[j + 1] / stds[j] for j in range(d)]
        bias = u[0] - sum(coef[j] * means[j] for j in range(d))
        return [round(bias, 6)] + [round(_clamp(c, -4.5, 4.5), 6) for c in coef]

    wx = _unstd(ux)
    wy = _unstd(uy)

    total_err = 0.0
    for idx, (feats, tnx, tny) in enumerate(pairs):
        px = _clamp(wx[0] + sum(wx[j + 1] * float(feats[j]) for j in range(d)), 0.0, 1.0)
        py = _clamp(wy[0] + sum(wy[j + 1] * float(feats[j]) for j in range(d)), 0.0, 1.0)
        total_err += sample_w[idx] * math.hypot(px - float(tnx), py - float(tny))
    mean_err = round(total_err / w_sum, 5)
    return ({"wx": wx, "wy": wy}, mean_err)


class OnlineClickCalibrator:
    """Implicit click self-calibration (WebGazer style) preserving explicit anchors."""

    def __init__(
        self,
        max_clicks: int = 24,
        anchor_weight: float = 3.0,
        click_weight: float = 1.0,
    ) -> None:
        self.max_clicks = max(4, int(max_clicks))
        self.anchor_weight = max(0.5, float(anchor_weight))
        self.click_weight = max(0.1, float(click_weight))
        self.anchors: list[tuple[list[float], float, float]] = []
        self.clicks: list[tuple[list[float], float, float]] = []

    def seed_anchors(
        self,
        anchors: Sequence[dict[str, Any]] | None,
        *,
        clear_clicks: bool = True,
    ) -> None:
        parsed: list[tuple[list[float], float, float]] = []
        for item in anchors or ():
            if not isinstance(item, dict):
                continue
            rf = item.get("features")
            if isinstance(rf, (list, tuple)) and len(rf) >= 6:
                parsed.append(([float(v) for v in rf], float(item.get("nx", 0.5)), float(item.get("ny", 0.5))))
        self.anchors = parsed
        if clear_clicks:
            self.clicks.clear()

    def record_click(
        self,
        raw_features: Sequence[float],
        click_nx: float,
        click_ny: float,
        *,
        flip_x: bool = False,
        flip_y: bool = False,
    ) -> dict[str, list[float]] | None:
        if len(raw_features) < 6:
            return None
        if not (0.03 <= click_nx <= 0.97 and 0.03 <= click_ny <= 0.97):
            return None
        self.clicks.append(([float(v) for v in raw_features], float(click_nx), float(click_ny)))
        if len(self.clicks) > self.max_clicks:
            del self.clicks[:-self.max_clicks]

        combined = self.anchors + self.clicks
        if len(combined) < 3:
            return None

        use_10d = all(len(rf) >= 8 for rf, _, _ in combined)
        pairs: list[tuple[list[float], float, float]] = []
        weights: list[float] = []
        for idx, (rf, tnx, tny) in enumerate(combined):
            exp = expand_eye_features(rf if use_10d else rf[:6], flip_x=flip_x, flip_y=flip_y)
            pairs.append((exp, tnx, tny))
            weights.append(self.anchor_weight if idx < len(self.anchors) else self.click_weight)

        model, _ = fit_feature_calibration(pairs, ridge=0.28, weights=weights)
        return model


def _solve_linear_3x3(mat: list[list[float]], rhs: list[float]) -> list[float]:
    return _solve_linear_nxn(mat, rhs)


def fit_affine_calibration(
    pairs: Sequence[tuple[float, float, float, float]],
    *,
    ridge: float = 0.03,
) -> tuple[list[float], float]:
    """Fit ridge-regularized 2D affine transform ``(raw_x, raw_y) -> (nx, ny)``."""
    prior = [0.5, 0.625, 0.0, 0.5, 0.0, -0.625]
    if not pairs:
        return (list(prior), 0.0)

    r_val = max(1e-4, float(ridge))
    xtx = [[0.0, 0.0, 0.0] for _ in range(3)]
    xty_nx = [0.0, 0.0, 0.0]
    xty_ny = [0.0, 0.0, 0.0]

    for rx, ry, tnx, tny in pairs:
        fv = (1.0, float(rx), float(ry))
        for i in range(3):
            for j in range(3):
                xtx[i][j] += fv[i] * fv[j]
            xty_nx[i] += fv[i] * float(tnx)
            xty_ny[i] += fv[i] * float(tny)

    # Regularize only slopes toward prior (never intercept a0/b0)
    xtx[1][1] += r_val
    xtx[2][2] += r_val
    xty_nx[1] += r_val * 0.625
    xty_ny[2] += r_val * -0.625

    wx = _solve_linear_3x3(xtx, xty_nx)
    wy = _solve_linear_3x3(xtx, xty_ny)

    a0 = _clamp(wx[0], -2.0, 3.0)
    a1 = _clamp(wx[1], -4.0, 4.0)
    a2 = _clamp(wx[2], -4.0, 4.0)
    b0 = _clamp(wy[0], -2.0, 3.0)
    b1 = _clamp(wy[1], -4.0, 4.0)
    b2 = _clamp(wy[2], -4.0, 4.0)
    coeffs = [round(a0, 6), round(a1, 6), round(a2, 6), round(b0, 6), round(b1, 6), round(b2, 6)]

    total_err = 0.0
    for rx, ry, tnx, tny in pairs:
        px = _clamp(a0 + a1 * float(rx) + a2 * float(ry), 0.0, 1.0)
        py = _clamp(b0 + b1 * float(rx) + b2 * float(ry), 0.0, 1.0)
        total_err += math.hypot(px - float(tnx), py - float(tny))
    mean_err = round(total_err / len(pairs), 5)
    return coeffs, mean_err


def build_layout_calibration_targets(
    panes: Sequence[dict[str, Any]],
    *,
    max_panes: int = 12,
) -> list[dict[str, Any]]:
    """Build calibration targets: CENTER plus the center of each tiled pane in layout."""
    targets: list[dict[str, Any]] = [{"label": "CENTER", "nx": 0.5, "ny": 0.5}]
    visible = [
        p
        for p in panes
        if isinstance(p, dict)
        and not p.get("is_plugin")
        and not p.get("is_suppressed")
        and not p.get("is_floating")
    ]

    max_col = 0
    max_row = 0
    for p in visible:
        try:
            px = int(p.get("pane_x") or 0)
            py = int(p.get("pane_y") or 0)
            pw = int(p.get("pane_columns") or 0)
            ph = int(p.get("pane_rows") or 0)
        except (TypeError, ValueError):
            continue
        max_col = max(max_col, px + max(0, pw))
        max_row = max(max_row, py + max(0, ph))

    if max_col > 0 and max_row > 0:
        ordered = sorted(
            visible,
            key=lambda p: (int(p.get("pane_y") or 0), int(p.get("pane_x") or 0), str(p.get("id") or "")),
        )
        added = 0
        for p in ordered:
            if added >= max_panes:
                break
            try:
                px = float(p.get("pane_x") or 0)
                py = float(p.get("pane_y") or 0)
                pw = float(p.get("pane_columns") or 0)
                ph = float(p.get("pane_rows") or 0)
            except (TypeError, ValueError):
                continue
            if pw <= 0 or ph <= 0:
                continue
            cx = round(_clamp((px + pw * 0.5) / max_col, 0.06, 0.94), 4)
            cy = round(_clamp((py + ph * 0.5) / max_row, 0.06, 0.94), 4)
            if any(math.hypot(cx - t["nx"], cy - t["ny"]) < 0.06 for t in targets):
                continue
            pid = p.get("id")
            raw_title = " ".join(str(p.get("title") or "").split())
            if len(raw_title) > 20:
                raw_title = raw_title[:19] + "…"
            label = f"PANE {pid}" if pid is not None else f"PANE {added + 1}"
            if raw_title:
                label = f"{label} · {raw_title}"
            targets.append({"label": label, "nx": cx, "ny": cy, "pane_id": pid})
            added += 1

    if len(targets) < 3:
        corners = (
            ("TOP-LEFT", 0.15, 0.15),
            ("TOP-RIGHT", 0.85, 0.15),
            ("BOTTOM-LEFT", 0.15, 0.85),
            ("BOTTOM-RIGHT", 0.85, 0.85),
        )
        for label, nx, ny in corners:
            if not any(math.hypot(nx - t["nx"], ny - t["ny"]) < 0.06 for t in targets):
                targets.append({"label": label, "nx": nx, "ny": ny})

    return targets


def compute_calibration_offset(
    samples: Sequence[dict[str, Any]],
    *,
    flip_x: bool = False,
    flip_y: bool = False,
) -> tuple[float, float]:
    """Compute robust median calibration zero offset from detected raw samples."""
    xs: list[float] = []
    ys: list[float] = []
    for sample in samples:
        if not sample.get("detected"):
            continue
        x = float(sample.get("raw_gaze_x", sample.get("gaze_x", 0.0)) or 0.0)
        y = float(sample.get("raw_gaze_y", sample.get("gaze_y", 0.0)) or 0.0)
        xs.append(-x if flip_x else x)
        ys.append(-y if flip_y else y)
    if not xs:
        return (0.0, 0.0)
    return (
        _clamp(statistics.median(xs), -0.9, 0.9),
        _clamp(statistics.median(ys), -0.9, 0.9),
    )


def eye_tracks_dir(base_dir: Path | str | None = None) -> Path:
    """Return directory storing recorded JSONL eye-tracking sessions."""
    root = Path(base_dir) if base_dir is not None else state_dir()
    return root / "pet" / "eye_tracks"


class EyeTrackRecorder:
    """Crash-safe JSONL session eye-track recorder with edge-triggered blink stats."""

    def __init__(
        self,
        session: str,
        *,
        camera: str = "",
        fps: float = 15.0,
        base_dir: Path | str | None = None,
        output_path: Path | str | None = None,
        flush_every: int = 10,
    ) -> None:
        self.session = session
        self.camera = camera
        self.fps = float(fps)
        self.flush_every = max(1, int(flush_every))

        if output_path is not None:
            self.path = Path(output_path)
        else:
            stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            fname = f"{stamp}_{_safe_segment(session)}_{os.getpid()}.jsonl"
            self.path = eye_tracks_dir(base_dir) / fname

        self.started_at = 0.0
        self.last_ts = 0.0
        self.sample_count = 0
        self.detected_count = 0
        self.blink_count = 0
        self.wink_count = 0
        self.left_wink_count = 0
        self.right_wink_count = 0
        self._prev_blink = False
        self._prev_wink: str | None = None
        self._fh: Any = None
        self._closed = False

    def start(self, started_at: float | None = None) -> Path:
        """Open the JSONL file and write the session header immediately."""
        if self._fh is not None:
            return self.path
        self.started_at = float(started_at if started_at is not None else time.time())
        self.last_ts = self.started_at
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("w", encoding="utf-8", buffering=1)
        header = {
            "type": "header",
            "version": 1,
            "session": self.session,
            "camera": self.camera,
            "fps": self.fps,
            "started_at": round(self.started_at, 4),
        }
        self._fh.write(json.dumps(header) + "\n")
        self._fh.flush()
        return self.path

    def record(self, sample: dict[str, Any]) -> dict[str, Any]:
        """Write one eye sample, tracking rising edges for blink and wink counts."""
        if self._closed:
            raise RuntimeError("EyeTrackRecorder is already finished")
        if self._fh is None:
            self.start(sample.get("ts"))

        ts = float(sample.get("ts") or time.time())
        if ts < self.started_at:
            self.started_at = ts
        self.last_ts = max(self.last_ts, ts)
        rel_t = round(max(0.0, ts - self.started_at), 4)

        detected = bool(sample.get("detected", False))
        blink = bool(sample.get("blink", False)) if detected else False
        raw_wink = sample.get("wink") if detected else None
        wink = str(raw_wink) if raw_wink in ("left", "right") else None

        blink_edge = blink and not self._prev_blink
        wink_edge = wink is not None and wink != self._prev_wink
        self._prev_blink = blink
        self._prev_wink = wink

        self.sample_count += 1
        if detected:
            self.detected_count += 1
        if blink_edge:
            self.blink_count += 1
        if wink_edge:
            self.wink_count += 1
            if wink == "left":
                self.left_wink_count += 1
            elif wink == "right":
                self.right_wink_count += 1

        row: dict[str, Any] = {
            "type": "sample",
            "t": rel_t,
            "ts": round(ts, 4),
            "detected": detected,
            "gaze_x": round(float(sample.get("gaze_x", 0.0) or 0.0), 5),
            "gaze_y": round(float(sample.get("gaze_y", 0.0) or 0.0), 5),
            "nx": round(float(sample.get("nx", 0.5) or 0.5), 5),
            "ny": round(float(sample.get("ny", 0.5) or 0.5), 5),
            "head_yaw": round(float(sample.get("head_yaw", 0.0) or 0.0), 3),
            "head_pitch": round(float(sample.get("head_pitch", 0.0) or 0.0), 3),
            "head_roll": round(float(sample.get("head_roll", 0.0) or 0.0), 3),
            "left_ear": round(float(sample.get("left_ear", 0.0) or 0.0), 4),
            "right_ear": round(float(sample.get("right_ear", 0.0) or 0.0), 4),
            "blink": blink,
            "wink": wink,
        }
        self._fh.write(json.dumps(row) + "\n")
        if self.sample_count % self.flush_every == 0:
            self._fh.flush()
        return row

    def finish(self, ended_at: float | None = None) -> dict[str, Any]:
        """Write summary footer line and close the recording handle cleanly."""
        if self._closed:
            return self.summary()
        end_ts = float(ended_at if ended_at is not None else max(self.last_ts, time.time()))
        if self._fh is None:
            self.start(end_ts)
        summary = self.summary(end_ts)
        footer = {"type": "footer", **summary}
        try:
            self._fh.write(json.dumps(footer) + "\n")
            self._fh.flush()
        finally:
            try:
                self._fh.close()
            finally:
                self._fh = None
                self._closed = True
        return summary

    def summary(self, ended_at: float | None = None) -> dict[str, Any]:
        """Return summary statistics for this recording session."""
        end_ts = float(ended_at if ended_at is not None else self.last_ts)
        duration = round(max(0.0, end_ts - self.started_at), 3) if self.started_at else 0.0
        return {
            "session": self.session,
            "camera": self.camera,
            "started_at": round(self.started_at, 4),
            "ended_at": round(end_ts, 4),
            "duration": duration,
            "sample_count": self.sample_count,
            "detected_count": self.detected_count,
            "blink_count": self.blink_count,
            "wink_count": self.wink_count,
            "left_wink_count": self.left_wink_count,
            "right_wink_count": self.right_wink_count,
        }


def load_eye_track(path: Path | str) -> dict[str, Any]:
    """Load a recorded eye-track JSONL file, gracefully handling partial/crash-truncated tails."""
    track_path = Path(path)
    header: dict[str, Any] = {}
    footer: dict[str, Any] = {}
    samples: list[dict[str, Any]] = []

    prev_blink = False
    prev_wink: str | None = None
    blink_count = 0
    wink_count = 0
    left_winks = 0
    right_winks = 0
    detected_count = 0

    with track_path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            kind = obj.get("type")
            if kind == "header":
                header = obj
            elif kind == "footer":
                footer = obj
            elif kind == "sample" or "gaze_x" in obj:
                sample = dict(obj)
                if "t" not in sample:
                    start = float(header.get("started_at") or sample.get("ts") or 0.0)
                    sample["t"] = round(max(0.0, float(sample.get("ts") or start) - start), 4)
                detected = bool(sample.get("detected", False))
                blink = bool(sample.get("blink", False)) if detected else False
                wink = sample.get("wink") if detected and sample.get("wink") in ("left", "right") else None
                if detected:
                    detected_count += 1
                if blink and not prev_blink:
                    blink_count += 1
                if wink is not None and wink != prev_wink:
                    wink_count += 1
                    if wink == "left":
                        left_winks += 1
                    else:
                        right_winks += 1
                prev_blink = blink
                prev_wink = wink
                samples.append(sample)

    samples.sort(key=lambda s: float(s.get("t", 0.0) or 0.0))
    duration = float(footer.get("duration") or (samples[-1].get("t", 0.0) if samples else 0.0))
    summary = {
        "session": footer.get("session") or header.get("session") or "",
        "camera": footer.get("camera") or header.get("camera") or "",
        "fps": float(header.get("fps") or 15.0),
        "started_at": float(header.get("started_at") or (samples[0].get("ts", 0.0) if samples else 0.0)),
        "ended_at": float(footer.get("ended_at") or (samples[-1].get("ts", 0.0) if samples else 0.0)),
        "duration": round(duration, 3),
        "sample_count": int(footer.get("sample_count") or len(samples)),
        "detected_count": int(footer.get("detected_count") or detected_count),
        "blink_count": int(footer.get("blink_count") if "blink_count" in footer else blink_count),
        "wink_count": int(footer.get("wink_count") if "wink_count" in footer else wink_count),
        "left_wink_count": int(footer.get("left_wink_count") if "left_wink_count" in footer else left_winks),
        "right_wink_count": int(footer.get("right_wink_count") if "right_wink_count" in footer else right_winks),
        "complete": bool(footer),
    }
    return {
        "path": track_path,
        "name": track_path.name,
        "header": header,
        "footer": footer,
        "samples": samples,
        "summary": summary,
    }


def list_eye_tracks(
    base_dir: Path | str | None = None,
    *,
    session: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List recorded eye-track files newest-first with parsed summaries."""
    directory = eye_tracks_dir(base_dir)
    if not directory.is_dir():
        return []
    files = sorted(directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict[str, Any]] = []
    for path in files:
        try:
            loaded = load_eye_track(path)
        except Exception:
            continue
        summary = dict(loaded["summary"])
        if session and summary.get("session") not in (session, _safe_segment(session)):
            continue
        summary["path"] = str(path)
        summary["name"] = path.name
        summary["size_bytes"] = path.stat().st_size
        out.append(summary)
        if len(out) >= limit:
            break
    return out


def resolve_eye_track_path(
    target: str | None = None,
    *,
    base_dir: Path | str | None = None,
    session: str | None = None,
) -> Path | None:
    """Resolve ``latest``, filename, stem, or explicit path to a recorded JSONL file."""
    if not target or target == "latest":
        tracks = list_eye_tracks(base_dir, session=session, limit=1)
        if not tracks and session:
            tracks = list_eye_tracks(base_dir, session=None, limit=1)
        return Path(tracks[0]["path"]) if tracks else None

    cand = Path(target).expanduser()
    if cand.is_file():
        return cand

    directory = eye_tracks_dir(base_dir)
    in_dir = directory / target
    if in_dir.is_file():
        return in_dir
    if not target.endswith(".jsonl"):
        with_ext = directory / f"{target}.jsonl"
        if with_ext.is_file():
            return with_ext

    # Prefix / substring match
    if directory.is_dir():
        matches = sorted(
            (p for p in directory.glob("*.jsonl") if target in p.name),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0]
    return None


def resample_eye_samples(
    samples: Sequence[dict[str, Any]],
    fps: float = 30.0,
) -> list[dict[str, Any]]:
    """Resample recorded eye samples onto a uniform FPS timeline."""
    if not samples:
        return []
    ordered = sorted(samples, key=lambda s: float(s.get("t", 0.0) or 0.0))
    rate = _clamp(float(fps), 1.0, 240.0)
    dt = 1.0 / rate

    t0 = float(ordered[0].get("t", 0.0) or 0.0)
    t1 = float(ordered[-1].get("t", 0.0) or 0.0)
    ts0 = float(ordered[0].get("ts", t0) or 0.0)

    if len(ordered) == 1 or t1 <= t0:
        s0 = dict(ordered[0])
        s0["t"] = 0.0
        return [s0]

    total_frames = max(2, int(math.floor((t1 - t0) * rate + 1e-6)) + 1)
    times = [float(s.get("t", 0.0) or 0.0) for s in ordered]
    cont_keys = (
        "gaze_x",
        "gaze_y",
        "nx",
        "ny",
        "head_yaw",
        "head_pitch",
        "head_roll",
        "left_ear",
        "right_ear",
    )

    out: list[dict[str, Any]] = []
    idx = 0
    n = len(ordered)
    for k in range(total_frames):
        tk = t0 + k * dt
        while idx + 1 < n and times[idx + 1] < tk:
            idx += 1
        a = ordered[idx]
        b = ordered[min(idx + 1, n - 1)]
        ta = times[idx]
        tb = times[min(idx + 1, n - 1)]
        alpha = (tk - ta) / (tb - ta) if tb > ta else 0.0
        alpha = _clamp(alpha, 0.0, 1.0)

        row: dict[str, Any] = {
            "t": round(tk - t0, 4),
            "ts": round(ts0 + (tk - t0), 4),
        }
        for key in cont_keys:
            va = float(a.get(key, 0.0) or 0.0)
            vb = float(b.get(key, 0.0) or 0.0)
            prec = 5 if key in ("gaze_x", "gaze_y", "nx", "ny") else 4
            row[key] = round(va + (vb - va) * alpha, prec)

        # Preserve discrete events inside the half-frame bucket around tk
        lo = tk - dt * 0.5
        hi = tk + dt * 0.5
        bucket = [s for s in ordered if lo <= float(s.get("t", 0.0) or 0.0) <= hi]
        if not bucket:
            nearest = a if alpha < 0.5 else b
            bucket = [nearest]
        row["detected"] = any(bool(s.get("detected", False)) for s in bucket)
        row["blink"] = any(bool(s.get("blink", False)) for s in bucket)
        winks = [s.get("wink") for s in bucket if s.get("wink") in ("left", "right")]
        row["wink"] = winks[0] if winks else None
        out.append(row)
    return out


def _render_svg(samples: Sequence[dict[str, Any]], summary: dict[str, Any], width: int, height: int) -> str:
    pad = 56
    plot_w = max(100, width - pad * 2)
    plot_h = max(100, height - pad * 2)

    pts: list[tuple[float, float, dict[str, Any]]] = []
    for s in samples:
        nx = _clamp(float(s.get("nx", 0.5) or 0.5), 0.0, 1.0)
        ny = _clamp(float(s.get("ny", 0.5) or 0.5), 0.0, 1.0)
        px = round(pad + nx * plot_w, 2)
        py = round(pad + ny * plot_h, 2)
        pts.append((px, py, s))

    poly_points = " ".join(f"{px},{py}" for px, py, _ in pts)
    grid_lines: list[str] = []
    for frac in (0.25, 0.5, 0.75):
        gx = round(pad + plot_w * frac, 1)
        gy = round(pad + plot_h * frac, 1)
        grid_lines.append(
            f'<line x1="{gx}" y1="{pad}" x2="{gx}" y2="{pad + plot_h}" stroke="#1c2742" stroke-width="1" stroke-dasharray="4 6"/>'
        )
        grid_lines.append(
            f'<line x1="{pad}" y1="{gy}" x2="{pad + plot_w}" y2="{gy}" stroke="#1c2742" stroke-width="1" stroke-dasharray="4 6"/>'
        )

    circles: list[str] = []
    total = max(1, len(pts) - 1)
    prev_blink = False
    for i, (px, py, s) in enumerate(pts):
        ratio = i / total
        # Cyan -> Magenta gradient along session timeline
        r = int(round(40 + 205 * ratio))
        g = int(round(230 - 150 * ratio))
        b = int(round(255 - 30 * ratio))
        fill = f"rgb({r},{g},{b})"
        if s.get("detected", True):
            circles.append(f'<circle cx="{px}" cy="{py}" r="3.2" fill="{fill}" fill-opacity="0.72"/>')
        is_blink = bool(s.get("blink"))
        if is_blink and not prev_blink:
            circles.append(
                f'<circle cx="{px}" cy="{py}" r="11" fill="none" stroke="#ffdf5d" stroke-width="2" stroke-opacity="0.9"/>'
            )
        prev_blink = is_blink
        if s.get("wink"):
            circles.append(
                f'<circle cx="{px}" cy="{py}" r="15" fill="none" stroke="#ff66c4" stroke-width="2.2" stroke-dasharray="3 3"/>'
            )

    markers = ""
    if pts:
        sx, sy, _ = pts[0]
        ex, ey, _ = pts[-1]
        markers = (
            f'<circle cx="{sx}" cy="{sy}" r="7" fill="#00ff9c" stroke="#08101e" stroke-width="2"/>'
            f'<circle cx="{ex}" cy="{ey}" r="7" fill="#ff3b81" stroke="#08101e" stroke-width="2"/>'
        )

    title = html.escape(
        f"PANEMOG EYE TRACK  |  session={summary.get('session') or '-'}  "
        f"duration={summary.get('duration', 0):.1f}s  "
        f"samples={len(pts)}  blinks={summary.get('blink_count', 0)}  winks={summary.get('wink_count', 0)}"
    )
    polyline_el = (
        f'<polyline fill="none" stroke="url(#gazeGrad)" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" points="{poly_points}"/>'
        if poly_points
        else ""
    )

    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
            "  <defs>",
            '    <linearGradient id="gazeGrad" x1="0%" y1="0%" x2="100%" y2="0%">',
            '      <stop offset="0%" stop-color="#28e6ff"/>',
            '      <stop offset="100%" stop-color="#f550e1"/>',
            "    </linearGradient>",
            "  </defs>",
            f'  <rect x="0" y="0" width="{width}" height="{height}" fill="#070b14"/>',
            f'  <rect x="{pad}" y="{pad}" width="{plot_w}" height="{plot_h}" fill="#0c1222" stroke="#2c3e66" stroke-width="1.5" rx="8"/>',
            "  " + "\n  ".join(grid_lines),
            f"  {polyline_el}",
            "  " + "\n  ".join(circles),
            f"  {markers}",
            f'  <text x="{pad}" y="34" fill="#a8d8ff" font-family="ui-monospace, Menlo, monospace" font-size="16">{title}</text>',
            "</svg>",
            "",
        ]
    )


def _render_blender_py(
    samples: Sequence[dict[str, Any]],
    summary: dict[str, Any],
    fps: float,
) -> str:
    frame_rows = []
    for s in samples:
        t = float(s.get("t", 0.0) or 0.0)
        frame = int(round(t * fps)) + 1
        gx = float(s.get("gaze_x", 0.0) or 0.0)
        gy = float(s.get("gaze_y", 0.0) or 0.0)
        yaw_r = round(math.radians(float(s.get("head_yaw", 0.0) or 0.0)), 5)
        pitch_r = round(math.radians(float(s.get("head_pitch", 0.0) or 0.0)), 5)
        roll_r = round(math.radians(float(s.get("head_roll", 0.0) or 0.0)), 5)
        blink = 1 if s.get("blink") else 0
        frame_rows.append((frame, round(gx, 4), round(gy, 4), pitch_r, roll_r, yaw_r, blink))

    payload_json = json.dumps(frame_rows)
    session_name = str(summary.get("session") or "panemog")
    return f'''"""Blender eye-track animation importer generated by panemog ({session_name})."""

import math
import bpy

FPS = {fps:.2f}
FRAMES = {payload_json}


def ensure_empty(name: str):
    obj = bpy.data.objects.get(name)
    if obj is None:
        obj = bpy.data.objects.new(name, None)
        obj.empty_display_type = "PLAIN_AXES"
        bpy.context.scene.collection.objects.link(obj)
    return obj


def main():
    scene = bpy.context.scene
    scene.render.fps = int(round(FPS))
    gaze = ensure_empty("PANEMOG_GazeTarget")
    head = ensure_empty("PANEMOG_HeadPose")
    gaze["blink"] = 0.0

    last_frame = 1
    for frame, gx, gy, pitch_r, roll_r, yaw_r, blink in FRAMES:
        last_frame = max(last_frame, frame)
        gaze.location = (gx * 2.0, 2.0, gy * 1.125)
        gaze.keyframe_insert(data_path="location", frame=frame)
        gaze["blink"] = float(blink)
        gaze.keyframe_insert(data_path='["blink"]', frame=frame)

        head.rotation_mode = "XYZ"
        head.rotation_euler = (pitch_r, roll_r, yaw_r)
        head.keyframe_insert(data_path="rotation_euler", frame=frame)

    scene.frame_start = 1
    scene.frame_end = last_frame


if __name__ == "__main__":
    main()
'''


def _render_ae_jsx(
    samples: Sequence[dict[str, Any]],
    summary: dict[str, Any],
    fps: float,
    width: int,
    height: int,
) -> str:
    duration = max(1.0 / fps, float(summary.get("duration") or (samples[-1].get("t", 1.0) if samples else 1.0)))
    key_rows = []
    for s in samples:
        t = round(float(s.get("t", 0.0) or 0.0), 4)
        px = round(float(s.get("nx", 0.5) or 0.5) * width, 2)
        py = round(float(s.get("ny", 0.5) or 0.5) * height, 2)
        yaw = round(float(s.get("head_yaw", 0.0) or 0.0), 2)
        pitch = round(float(s.get("head_pitch", 0.0) or 0.0), 2)
        roll = round(float(s.get("head_roll", 0.0) or 0.0), 2)
        blink = 1 if s.get("blink") else 0
        key_rows.append([t, px, py, pitch, yaw, roll, blink])

    rows_json = json.dumps(key_rows)
    comp_name = json.dumps(f"PANEMOG Eye Track - {summary.get('session') or 'session'}")
    return f"""// After Effects ExtendScript JSX generated by panemog
(function () {{
    var width = {int(width)};
    var height = {int(height)};
    var fps = {fps:.3f};
    var duration = {duration:.4f};
    var keys = {rows_json};

    app.beginUndoGroup("Import Panemog Eye Track");
    try {{
        var comp = app.project.items.addComp({comp_name}, width, height, 1.0, duration, fps);
        var gazeNull = comp.layers.addNull();
        gazeNull.name = "PANEMOG Gaze Target";
        var headNull = comp.layers.addNull();
        headNull.name = "PANEMOG Head Pose";
        headNull.threeDLayer = true;

        var gazePos = gazeNull.property("Transform").property("Position");
        var gazeOpacity = gazeNull.property("Transform").property("Opacity");
        var headOrient = headNull.property("Transform").property("Orientation");

        for (var i = 0; i < keys.length; i++) {{
            var row = keys[i];
            var t = row[0];
            gazePos.setValueAtTime(t, [row[1], row[2]]);
            gazeOpacity.setValueAtTime(t, row[6] ? 20.0 : 100.0);
            headOrient.setValueAtTime(t, [row[3], row[4], row[5]]);
        }}
    }} finally {{
        app.endUndoGroup();
    }}
}})();
"""


def export_eye_track(
    track_path: Path | str,
    *,
    fmt: str = "all",
    out_dir: Path | str | None = None,
    fps: float | None = None,
    width: int = 1920,
    height: int = 1080,
) -> list[Path]:
    """Export a recorded eye-track JSONL file into one or more animation formats."""
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"Unsupported export format {fmt!r}; expected one of {EXPORT_FORMATS}")

    loaded = load_eye_track(track_path)
    src = Path(track_path)
    target_dir = Path(out_dir) if out_dir is not None else src.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = src.stem

    raw_samples = loaded["samples"]
    summary = loaded["summary"]
    anim_fps = float(fps if fps is not None else 30.0)
    resampled_for_frame = resample_eye_samples(raw_samples, fps=anim_fps) if raw_samples else []
    selected_samples = resample_eye_samples(raw_samples, fps=float(fps)) if (fps is not None and raw_samples) else raw_samples

    targets = ("json", "csv", "svg", "blender", "ae") if fmt == "all" else (fmt,)
    written: list[Path] = []

    for kind in targets:
        if kind == "json":
            dest = target_dir / f"{stem}.json"
            payload = {
                "meta": {
                    "format": "panemog.eye_track.v1",
                    "source": src.name,
                    "fps": float(fps) if fps is not None else summary.get("fps", 15.0),
                    "width": width,
                    "height": height,
                },
                "summary": summary,
                "frames": selected_samples,
            }
            _atomic_write_text(dest, json.dumps(payload, indent=2) + "\n")
            written.append(dest)
        elif kind == "csv":
            dest = target_dir / f"{stem}.csv"
            fd, tmp = tempfile.mkstemp(dir=target_dir, prefix=".tmp-eye-csv-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(
                        [
                            "t",
                            "ts",
                            "detected",
                            "gaze_x",
                            "gaze_y",
                            "nx",
                            "ny",
                            "head_yaw",
                            "head_pitch",
                            "head_roll",
                            "left_ear",
                            "right_ear",
                            "blink",
                            "wink",
                        ]
                    )
                    for s in selected_samples:
                        writer.writerow(
                            [
                                s.get("t", 0.0),
                                s.get("ts", 0.0),
                                1 if s.get("detected") else 0,
                                s.get("gaze_x", 0.0),
                                s.get("gaze_y", 0.0),
                                s.get("nx", 0.5),
                                s.get("ny", 0.5),
                                s.get("head_yaw", 0.0),
                                s.get("head_pitch", 0.0),
                                s.get("head_roll", 0.0),
                                s.get("left_ear", 0.0),
                                s.get("right_ear", 0.0),
                                1 if s.get("blink") else 0,
                                s.get("wink") or "",
                            ]
                        )
                os.replace(tmp, dest)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            written.append(dest)
        elif kind == "svg":
            dest = target_dir / f"{stem}.svg"
            _atomic_write_text(dest, _render_svg(selected_samples, summary, width, height))
            written.append(dest)
        elif kind == "blender":
            dest = target_dir / f"{stem}.blender.py"
            _atomic_write_text(dest, _render_blender_py(resampled_for_frame, summary, anim_fps))
            written.append(dest)
        elif kind == "ae":
            dest = target_dir / f"{stem}.ae.jsx"
            _atomic_write_text(dest, _render_ae_jsx(resampled_for_frame, summary, anim_fps, width, height))
            written.append(dest)

    return written


_BIG_X_ART: tuple[str, ...] = (
    "██         ██",
    "  ██     ██  ",
    "    ██ ██    ",
    "     ███     ",
    "    ██ ██    ",
    "  ██     ██  ",
    "██         ██",
)


def _center_text(row: int, text: str, cols: int, color_seq: str) -> str:
    clipped = text[: max(1, cols - 2)]
    col = max(1, (cols - len(clipped)) // 2 + 1)
    return f"\x1b[{row};{col}H\x1b[48;2;0;0;0m{color_seq}{clipped}\x1b[0m"


def render_calibration_frame(
    cols: int,
    rows: int,
    *,
    progress: float = 0.0,
    status: str = "",
    done: bool = False,
    disclaimer: str = EYE_CALIBRATION_DISCLAIMER,
    target_nx: float = 0.5,
    target_ny: float = 0.5,
    all_targets: Sequence[dict[str, Any]] | None = None,
    active_index: int = 0,
) -> str:
    """Render one fullscreen pitch-black Zellij frame with positioned X and layout markers."""
    w = max(20, int(cols))
    h = max(10, int(rows))
    prog = _clamp(float(progress), 0.0, 1.0)
    tnx = _clamp(float(target_nx), 0.02, 0.98)
    tny = _clamp(float(target_ny), 0.02, 0.98)

    black_bg = "\x1b[48;2;0;0;0m"
    blank_row = " " * w
    parts: list[str] = ["\x1b[H"]
    for r in range(1, h + 1):
        parts.append(f"\x1b[{r};1H{black_bg}{blank_row}")

    usable_top = 2
    usable_bot = max(usable_top + 1, h - 3)
    usable_h = usable_bot - usable_top

    if all_targets:
        for idx, tgt in enumerate(all_targets):
            if idx == active_index:
                continue
            mx = max(2, min(w - 1, int(round(float(tgt.get("nx", 0.5)) * (w - 1))) + 1))
            my = max(usable_top, min(usable_bot, usable_top + int(round(float(tgt.get("ny", 0.5)) * usable_h))))
            if idx < active_index:
                parts.append(f"\x1b[{my};{mx}H{black_bg}\x1b[1;38;2;0;230;140m✓\x1b[0m")
            else:
                parts.append(f"\x1b[{my};{mx}H{black_bg}\x1b[38;2;85;100;120m·\x1b[0m")

    cx = max(1, min(w, int(round(tnx * (w - 1))) + 1))
    cy = max(usable_top, min(usable_bot, usable_top + int(round(tny * usable_h))))
    white_bold = "\x1b[1;38;2;255;255;255m"
    if h >= 14 and w >= 24 and usable_h >= len(_BIG_X_ART):
        top_r = max(usable_top, min(usable_bot - len(_BIG_X_ART) + 1, cy - len(_BIG_X_ART) // 2))
        left_c = max(1, min(w - len(_BIG_X_ART[0]) + 1, cx - len(_BIG_X_ART[0]) // 2))
        for idx, art_row in enumerate(_BIG_X_ART):
            parts.append(f"\x1b[{top_r + idx};{left_c}H{black_bg}{white_bold}{art_row}\x1b[0m")
    else:
        parts.append(f"\x1b[{cy};{cx}H{black_bg}{white_bold}X\x1b[0m")

    parts.append(_center_text(1, disclaimer, w, "\x1b[1;38;2;255;196;64m"))

    status_label = status or ("CALIBRATED ★" if done else "LOOK AT THE X  •  CALIBRATING")
    status_color = "\x1b[1;38;2;0;255;156m" if done else "\x1b[1;38;2;0;245;255m"
    status_row = max(2, h - 2)
    parts.append(_center_text(status_row, status_label, w, status_color))

    bar_w = min(24, max(10, w - 14))
    filled = int(round(prog * bar_w))
    bar = "[" + ("█" * filled) + ("░" * (bar_w - filled)) + f"] {int(round(prog * 100.0)):3d}%"
    bar_row = max(3, h - 1)
    parts.append(_center_text(bar_row, bar, w, "\x1b[38;2;168;216;255m"))

    if h > bar_row:
        parts.append(_center_text(h, "Esc / q to cancel  •  Enter to skip wait", w, "\x1b[38;2;120;135;155m"))
    parts.append("\x1b[?2026l")
    return "\x1b[?2026h" + "".join(parts)


def _poll_tui_key(stdin_fd: int | None, timeout: float) -> str | None:
    if stdin_fd is None:
        if timeout > 0:
            time.sleep(timeout)
        return None
    ready, _, _ = select.select([stdin_fd], [], [], max(0.0, timeout))
    if not ready:
        return None
    try:
        ch = os.read(stdin_fd, 64).decode("utf-8", errors="ignore")
    except OSError:
        return None
    if not ch:
        return None
    # Ignore CSI/focus/mouse escape sequences (e.g. \x1b[I, \x1b[<...)
    if ch == "\x1b" or "\x03" in ch:
        return "cancel"
    if not ch.startswith("\x1b"):
        if "q" in ch.lower():
            return "cancel"
        if "\r" in ch or "\n" in ch or " " in ch:
            return "skip"
    return None


def _sample_direct_calibration(
    session: str,
    duration_seconds: float,
    base_dir: Path | str | None,
) -> tuple[float, float] | None:
    eye_cfg = load_pet_eye_config(session, base_dir)
    cmd = eye_tracker_cmd(eye_cfg)
    if not cmd:
        return None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
    except OSError:
        return None
    collected: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(0.2, duration_seconds)
    buf = ""
    try:
        fd = proc.stdout.fileno() if proc.stdout else None
        while time.monotonic() < deadline and fd is not None:
            ready, _, _ = select.select([fd], [], [], 0.05)
            if not ready:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            buf += chunk.decode("utf-8", errors="replace")
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                try:
                    sample = json.loads(line)
                except ValueError:
                    continue
                if isinstance(sample, dict) and sample.get("detected") and "gaze_x" in sample:
                    collected.append(sample)
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            pass
        if proc.stdout:
            try:
                proc.stdout.close()
            except Exception:
                pass

    if not collected:
        return None
    cal_x, cal_y = compute_calibration_offset(
        collected,
        flip_x=bool(eye_cfg.get("flip_x")),
        flip_y=bool(eye_cfg.get("flip_y")),
    )
    eye_cfg["cal_x"] = cal_x
    eye_cfg["cal_y"] = cal_y
    _save_eye_calibration(session, eye_cfg, base_dir)
    return (cal_x, cal_y)


def _read_new_stream_samples(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    """Read newly appended JSONL eye samples from ``path`` starting at byte ``offset``."""
    if not path.is_file():
        return ([], offset)
    size = path.stat().st_size
    if size <= offset:
        return ([], offset)
    samples: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        fh.seek(offset)
        chunk = fh.read()
        new_offset = fh.tell()
    for line in chunk.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("detected"):
            samples.append(obj)
    return (samples, new_offset)


def run_eye_calibration_tui(
    session: str,
    *,
    queue_calibrate_fn: Callable[[str, float], Any],
    is_daemon_running_fn: Callable[[str], bool] | None = None,
    base_dir: Path | str | None = None,
    settle_seconds: float = 0.85,
    duration_seconds: float = 2.0,
    hold_done_seconds: float = 0.65,
    stream: Any = None,
    targets: Sequence[dict[str, Any]] | None = None,
    start_stream_fn: Callable[[str, Path], Any] | None = None,
    stop_stream_fn: Callable[[str], Any] | None = None,
    capture_seconds_per_point: float = 1.15,
    stream_path: Path | None = None,
) -> int:
    """Display a Zellij floating-pane pitch-black calibration UI (single or multi-point)."""
    out = stream if stream is not None else sys.stdout
    stdin_fd: int | None = None
    saved_termios: Any = None
    if termios is not None and tty is not None:
        try:
            if sys.stdin.isatty():
                stdin_fd = sys.stdin.fileno()
                saved_termios = termios.tcgetattr(stdin_fd)
                tty.setcbreak(stdin_fd)
        except Exception:
            stdin_fd = None
            saved_termios = None

    def _draw(
        progress: float,
        status: str,
        *,
        done: bool = False,
        target_nx: float = 0.5,
        target_ny: float = 0.5,
        all_targets: Sequence[dict[str, Any]] | None = None,
        active_index: int = 0,
    ) -> None:
        tsize = shutil.get_terminal_size(fallback=(100, 32))
        frame = render_calibration_frame(
            tsize.columns,
            tsize.lines,
            progress=progress,
            status=status,
            done=done,
            target_nx=target_nx,
            target_ny=target_ny,
            all_targets=all_targets,
            active_index=active_index,
        )
        out.write(frame)
        out.flush()

    direct_proc: Any = None
    direct_out_fh: Any = None
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    stream_started = False

    try:
        out.write("\x1b[?1049h\x1b[?25l\x1b[48;2;0;0;0m\x1b[2J")
        out.flush()

        target_list = list(targets) if targets else []
        if len(target_list) >= 2:
            if stream_path is None:
                temp_dir = tempfile.TemporaryDirectory(prefix="panemog-cal-")
                active_stream_path = Path(temp_dir.name) / "cal_stream.jsonl"
            else:
                active_stream_path = Path(stream_path)
            active_stream_path.parent.mkdir(parents=True, exist_ok=True)
            active_stream_path.touch(exist_ok=True)

            daemon_up = True if is_daemon_running_fn is None else bool(is_daemon_running_fn(session))
            if daemon_up and start_stream_fn is not None:
                start_stream_fn(session, active_stream_path)
                stream_started = True
            elif not daemon_up:
                cmd = eye_tracker_cmd(load_pet_eye_config(session, base_dir))
                if cmd:
                    direct_proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=active_stream_path.open("a", encoding="utf-8", buffering=1),
                        stderr=subprocess.DEVNULL,
                        text=True,
                        encoding="utf-8",
                    )

            eye_cfg = load_pet_eye_config(session, base_dir)
            flip_x = bool(eye_cfg.get("flip_x", False))
            flip_y = bool(eye_cfg.get("flip_y", False))
            pairs: list[tuple[float, float, float, float]] = []
            raw_anchors: list[dict[str, Any]] = []
            total_pts = len(target_list)

            for idx, tgt in enumerate(target_list):
                tnx = float(tgt.get("nx", 0.5))
                tny = float(tgt.get("ny", 0.5))
                label = str(tgt.get("label") or f"POINT {idx + 1}")

                # Settle eyes on X before capturing
                settle_end = time.monotonic() + max(0.0, settle_seconds)
                while True:
                    rem = settle_end - time.monotonic()
                    if rem <= 0:
                        break
                    overall = idx / total_pts
                    _draw(
                        overall,
                        f"POINT {idx + 1}/{total_pts} · {label} · LOOK AT THE X ({rem:.1f}s)",
                        target_nx=tnx,
                        target_ny=tny,
                        all_targets=target_list,
                        active_index=idx,
                    )
                    key = _poll_tui_key(stdin_fd, min(0.08, rem))
                    if key == "cancel":
                        return 1
                    if key == "skip":
                        break

                # Capture samples from current file offset onwards
                byte_pos = active_stream_path.stat().st_size if active_stream_path.is_file() else 0
                point_samples: list[dict[str, Any]] = []
                cap_start = time.monotonic()
                cap_end = cap_start + max(0.15, capture_seconds_per_point)
                while True:
                    new_rows, byte_pos = _read_new_stream_samples(active_stream_path, byte_pos)
                    point_samples.extend(new_rows)
                    now_t = time.monotonic()
                    pt_frac = _clamp((now_t - cap_start) / max(0.1, capture_seconds_per_point), 0.0, 1.0)
                    overall = (idx + pt_frac) / total_pts
                    _draw(
                        overall,
                        f"POINT {idx + 1}/{total_pts} · {label} · CAPTURING ({len(point_samples)} samples)",
                        target_nx=tnx,
                        target_ny=tny,
                        all_targets=target_list,
                        active_index=idx,
                    )
                    if now_t >= cap_end:
                        break
                    key = _poll_tui_key(stdin_fd, 0.06)
                    if key == "cancel":
                        return 1

                # Flush any final samples that landed right at cap_end
                tail_rows, byte_pos = _read_new_stream_samples(active_stream_path, byte_pos)
                point_samples.extend(tail_rows)
                if point_samples:
                    open_samples = [
                        s
                        for s in point_samples
                        if not s.get("blink")
                        and (
                            "left_ear" not in s
                            or "right_ear" not in s
                            or min(float(s.get("left_ear") or 0.3), float(s.get("right_ear") or 0.3)) >= 0.19
                        )
                    ]
                    usable = open_samples or point_samples
                    med_x, med_y = compute_calibration_offset(
                        usable, flip_x=flip_x, flip_y=flip_y
                    )
                    pairs.append((med_x, med_y, tnx, tny))
                    raw_feat_rows = [
                        [
                            float(v)
                            for v in s["features"][
                                : (10 if len(s["features"]) >= 10 else (8 if len(s["features"]) >= 8 else 6))
                            ]
                        ]
                        for s in usable
                        if isinstance(s.get("features"), (list, tuple)) and len(s["features"]) >= 6
                    ]
                    if raw_feat_rows:
                        feat_dim = min(len(r) for r in raw_feat_rows)
                        med_raw_feat = [
                            round(statistics.median(row[j] for row in raw_feat_rows), 5)
                            for j in range(feat_dim)
                        ]
                        raw_anchors.append({"features": med_raw_feat, "nx": tnx, "ny": tny})

            if len(pairs) >= 2:
                coeffs, affine_err = fit_affine_calibration(pairs)
                eye_cfg["cal_affine"] = coeffs
                eye_cfg["cal_x"] = pairs[0][0]
                eye_cfg["cal_y"] = pairs[0][1]
                if len(raw_anchors) >= 2:
                    use_10d = all(len(a["features"]) >= 8 for a in raw_anchors)
                    feat_pairs = [
                        (
                            expand_eye_features(
                                a["features"] if use_10d else a["features"][:6],
                                flip_x=flip_x,
                                flip_y=flip_y,
                            ),
                            a["nx"],
                            a["ny"],
                        )
                        for a in raw_anchors
                    ]
                    model, feat_err = fit_feature_calibration(feat_pairs)
                    eye_cfg["cal_model"] = model
                    eye_cfg["cal_anchors"] = raw_anchors
                    mean_err = feat_err
                else:
                    eye_cfg["cal_model"] = None
                    eye_cfg["cal_anchors"] = []
                    mean_err = affine_err
                _save_eye_calibration(session, eye_cfg, base_dir)
                _draw(
                    1.0,
                    f"CALIBRATED ★  ({len(pairs)} pts · avg err {mean_err * 100.0:.1f}%)",
                    done=True,
                    target_nx=0.5,
                    target_ny=0.5,
                    all_targets=target_list,
                    active_index=total_pts,
                )
            elif len(pairs) == 1:
                eye_cfg["cal_model"] = None
                eye_cfg["cal_anchors"] = []
                eye_cfg["cal_affine"] = None
                eye_cfg["cal_x"] = pairs[0][0]
                eye_cfg["cal_y"] = pairs[0][1]
                _save_eye_calibration(session, eye_cfg, base_dir)
                _draw(
                    1.0,
                    f"CALIBRATED ★  (center cal_x={pairs[0][0]:+.3f}, cal_y={pairs[0][1]:+.3f})",
                    done=True,
                    target_nx=0.5,
                    target_ny=0.5,
                    all_targets=target_list,
                    active_index=total_pts,
                )
            else:
                _draw(1.0, "NO FACE SAMPLES CAPTURED — CHECK CAMERA PERMISSION", done=False)
                if hold_done_seconds > 0:
                    time.sleep(hold_done_seconds)
                return 1

            if hold_done_seconds > 0:
                time.sleep(hold_done_seconds)
            return 0

        # Single-point center calibration path
        settle_end = time.monotonic() + max(0.0, settle_seconds)
        while True:
            rem = settle_end - time.monotonic()
            if rem <= 0:
                break
            _draw(0.0, f"LOOK AT THE X IN THE CENTER  •  STARTING IN {rem:.1f}s")
            key = _poll_tui_key(stdin_fd, min(0.08, rem))
            if key == "cancel":
                return 1
            if key == "skip":
                break

        before_cfg = load_pet_eye_config(session, base_dir)
        before_ts = float(before_cfg.get("updated_at") or 0.0)
        daemon_up = True if is_daemon_running_fn is None else bool(is_daemon_running_fn(session))

        if daemon_up:
            queue_calibrate_fn(session, duration_seconds)
            cap_start = time.monotonic()
            cap_end = cap_start + max(0.15, duration_seconds)
            while True:
                now_t = time.monotonic()
                frac = _clamp((now_t - cap_start) / max(0.1, duration_seconds), 0.0, 0.99)
                _draw(frac, "HOLD STEADY ON THE X  •  CALIBRATING")
                cur_ts = float(load_pet_eye_config(session, base_dir).get("updated_at") or 0.0)
                if cur_ts > before_ts and (now_t - cap_start) >= min(0.4, duration_seconds * 0.5):
                    break
                if now_t >= cap_end:
                    break
                key = _poll_tui_key(stdin_fd, 0.08)
                if key == "cancel":
                    return 1
        else:
            _draw(0.25, "SAMPLING DIRECTLY FROM CAMERA  •  HOLD STEADY ON X")
            _sample_direct_calibration(session, duration_seconds, base_dir)

        after_cfg = load_pet_eye_config(session, base_dir)
        _draw(
            1.0,
            f"CALIBRATED ★  (cal_x={after_cfg['cal_x']:+.3f}, cal_y={after_cfg['cal_y']:+.3f})",
            done=True,
        )
        if hold_done_seconds > 0:
            time.sleep(hold_done_seconds)
        return 0
    finally:
        if stream_started and stop_stream_fn is not None:
            try:
                stop_stream_fn(session)
            except Exception:
                pass
        if direct_proc is not None:
            try:
                direct_proc.terminate()
                direct_proc.wait(timeout=1.0)
            except Exception:
                pass
        if temp_dir is not None:
            try:
                temp_dir.cleanup()
            except Exception:
                pass
        if saved_termios is not None and stdin_fd is not None and termios is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, saved_termios)
            except Exception:
                pass
        try:
            out.write("\x1b[0m\x1b[?25h\x1b[?1049l")
            out.flush()
        except Exception:
            pass


def render_eye_topbar_line(
    cols: int,
    *,
    mode: str = "focus",
    rec: bool = True,
    engine: str = "sota",
    boot: dict[str, Any] | None = None,
    voice: bool = False,
    notice: str | None = None,
) -> str:
    """Render a crisp 1-row native ANSI status/hotkey topbar for eye tracking.

    While ``boot["pending"]`` (tracking on CPU, GPU still loading) an amber progress
    segment sits beside the mode, keeping the hotkeys visible.
    """
    w = max(20, int(cols))
    mode_u = str(mode or "focus").strip().upper()
    eng_u = str(engine or "sota").strip().upper()
    rec_tag = "● REC  " if rec else ""
    voice_tag = "VOICE ON  " if voice else "VOICE OFF  "
    left = f" ◉ EYE {mode_u}  {rec_tag}{voice_tag}[{eng_u}] "
    right = " Cmd+Shift+M VOICE   Cmd+R RECALIBRATE   Cmd+E STOP "
    bg = "\x1b[48;2;20;10;24m"
    pink = "\x1b[1;38;2;255;62;181m"
    cyan = "\x1b[1;38;2;120;245;255m"
    dim = "\x1b[38;2;180;175;195m"
    white = "\x1b[1;38;2;245;245;255m"
    amber = "\x1b[1;38;2;255;196;64m"

    gpu_seg = ""
    if boot and boot.get("pending"):
        # Already tracking on CPU: show the GPU load as a quiet progress segment.
        rem = boot.get("remaining")
        if rem is None:
            gpu_seg = "CPU · GPU LOADING  "
        else:
            rem_i = max(1, int(math.ceil(float(rem))))
            total = float(boot.get("eta") or rem_i)
            frac = _clamp(1.0 - float(rem) / max(1.0, total), 0.0, 0.99)
            filled = int(round(8 * frac))
            gpu_seg = f"CPU · GPU [{'█' * filled}{'░' * (8 - filled)}] {rem_i // 60}:{rem_i % 60:02d} SMOOTHER SOON  "
    if notice:
        # A short daemon notice (calibrated, voice hints, errors) takes the GPU segment's slot.
        gpu_seg = f"{str(notice).strip().upper()[:48]}  "
    left = left.rstrip() + "  " + gpu_seg if gpu_seg else left

    plain_len = len(left) + len(right)
    if plain_len <= w:
        gap = " " * (w - plain_len)
        return (
            f"\x1b[1;1H{bg}"
            f"{pink} ◉ EYE {mode_u}{white}  {rec_tag}{cyan if voice else dim}{voice_tag}{dim}[{eng_u}]"
            f"{'  ' + amber + gpu_seg if gpu_seg else ' '}{gap}"
            f"{cyan}Cmd+Shift+M {white}VOICE  {cyan}Cmd+R {white}RECALIBRATE  {pink}Cmd+E {white}STOP \x1b[0m"
        )
    gpu_short = ""
    if notice:
        gpu_short = f" · {str(notice).strip().upper()[:24]}"
    elif gpu_seg and boot and boot.get("remaining") is not None:
        rem_c = max(1, int(math.ceil(float(boot["remaining"]))))
        gpu_short = f" · GPU {rem_c // 60}:{rem_c % 60:02d}"
    compact = f" ◉ EYE {mode_u}{gpu_short} · Cmd+R CAL · Cmd+E STOP "
    if len(compact) > w:
        compact = compact[:w]
    else:
        compact = compact.ljust(w)
    return f"\x1b[1;1H{bg}{pink}{compact}\x1b[0m"


def render_eye_boot_card(cols: int, rows: int, boot: dict[str, Any] | None) -> str:
    """Render the centered floating warm-up card (native ANSI, same palette as the topbar)."""
    w = max(30, int(cols))
    h = max(6, int(rows))
    bg = "\x1b[48;2;20;10;24m"
    pink = "\x1b[1;38;2;255;62;181m"
    cyan = "\x1b[1;38;2;120;245;255m"
    dim = "\x1b[38;2;180;175;195m"
    white = "\x1b[1;38;2;245;245;255m"
    amber = "\x1b[1;38;2;255;196;64m"
    b = boot or {}
    rem = b.get("remaining")
    if rem is None:
        status, clock, frac = "Starting the camera and the gaze model", "", 0.0
    else:
        rem_i = max(1, int(math.ceil(float(rem))))
        clock = f"{rem_i // 60}:{rem_i % 60:02d}"
        frac = _clamp(1.0 - float(rem) / max(1.0, float(b.get("eta") or rem_i)), 0.0, 0.99)
        status = "Loading the gaze model onto the GPU"
    bar_w = max(8, min(36, w - 14))
    filled = int(round(bar_w * frac))
    bar = "█" * filled + "░" * (bar_w - filled)
    lines: list[tuple[str, str]] = [
        (amber, "◌ WARMING UP EYE TRACKING"),
        ("", ""),
        (white, status),
        (dim, "Eye control turns on by itself at zero."),
        ("", ""),
        (pink, f"[{bar}] {clock}".rstrip()),
        ("", ""),
        (cyan, "Esc / q  cancel and turn eye tracking off"),
    ]
    top = max(1, (h - len(lines)) // 2 + 1)
    parts = ["\x1b[?2026h\x1b[H", bg, "\x1b[2J"]
    for i, (style, text) in enumerate(lines):
        t = text[: max(1, w - 2)]
        col = max(1, (w - len(t)) // 2 + 1)
        parts.append(f"\x1b[{top + i};{col}H{bg}{style}{t}")
    parts.append("\x1b[0m\x1b[?2026l")
    return "".join(parts)


def run_eye_boot_tui(
    session: str,
    *,
    turn_off_fn: Callable[[str], Any] | None = None,
    base_dir: Path | str | None = None,
    stream: Any = None,
    max_iterations: int | None = None,
    refresh_seconds: float = 0.25,
) -> int:
    """Floating warm-up countdown; exits when the GPU is ready. Esc/q turns eye tracking off."""
    out = stream if stream is not None else sys.stdout
    stdin_fd: int | None = None
    saved: Any = None
    if stream is None and termios is not None and tty is not None:
        try:
            if sys.stdin.isatty():
                stdin_fd = sys.stdin.fileno()
                saved = termios.tcgetattr(stdin_fd)
                tty.setcbreak(stdin_fd)
        except Exception:
            stdin_fd = None
    rc = 0
    started = time.monotonic()
    try:
        out.write("\x1b[?25l")
        iters = 0
        last = ""
        while max_iterations is None or iters < max_iterations:
            iters += 1
            cfg = load_pet_eye_config(session, base_dir)
            if str(cfg.get("mode") or "off") == "off":
                break
            boot = read_eye_boot_status(session, base_dir)
            # The daemon writes pending=True within a second of spawning; give it a moment.
            if not boot.get("pending") and (time.monotonic() - started) > 3.0:
                break
            tsize = shutil.get_terminal_size(fallback=(60, 10))
            frame = render_eye_boot_card(tsize.columns, tsize.lines, boot)
            if frame != last:
                out.write(frame)
                out.flush()
                last = frame
            key = _poll_tui_key(stdin_fd, refresh_seconds) if stdin_fd is not None else None
            if stdin_fd is None and stream is None:
                time.sleep(refresh_seconds)
            if key == "cancel":
                if turn_off_fn is not None:
                    turn_off_fn(session)
                rc = 1
                break
    finally:
        if stdin_fd is not None and saved is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, saved)
            except Exception:
                pass
        try:
            out.write("\x1b[0m\x1b[?25h")
            out.flush()
        except Exception:
            pass
    return rc


def run_eye_topbar_tui(
    session: str,
    *,
    stream: Any = None,
    is_eye_active_fn: Callable[[str], bool] | None = None,
    base_dir: Path | str | None = None,
    max_iterations: int | None = None,
    refresh_seconds: float = 0.5,
) -> int:
    """Render the native 1-row eye-tracking topbar until eye mode turns off."""
    out = stream if stream is not None else sys.stdout
    stop_flag = [False]
    prev_sigterm = None
    prev_sigint = None
    installed = False

    def _on_sig(_signum: int, _frame: Any) -> None:
        stop_flag[0] = True

    try:
        prev_sigterm = signal.signal(signal.SIGTERM, _on_sig)
        prev_sigint = signal.signal(signal.SIGINT, _on_sig)
        installed = True
    except (ValueError, TypeError):
        installed = False

    try:
        out.write("\x1b[?25l\x1b[2J")
        out.flush()
        iters = 0
        last_line = ""
        while not stop_flag[0]:
            if max_iterations is not None and iters >= max_iterations:
                break
            eye_cfg = load_pet_eye_config(session, base_dir)
            if is_eye_active_fn is not None:
                active = bool(is_eye_active_fn(session))
            else:
                active = str(eye_cfg.get("mode") or "off") != "off"
            if not active:
                break
            tsize = shutil.get_terminal_size(fallback=(100, 1))
            eff_eng = "unigaze"
            line = render_eye_topbar_line(
                tsize.columns,
                mode=str(eye_cfg.get("mode") or "focus"),
                rec=bool(eye_cfg.get("record", True)),
                engine=eff_eng,
                boot=read_eye_boot_status(session, base_dir),
                voice=bool(eye_cfg.get("voice", True)) and str(eye_cfg.get("mode")) == "focus",
                notice=read_eye_notice(session, base_dir),
            )
            if line != last_line:
                out.write(line)
                out.flush()
                last_line = line
            iters += 1
            if max_iterations is not None and iters >= max_iterations:
                break
            time.sleep(max(0.05, float(refresh_seconds)))
    finally:
        if installed:
            try:
                if prev_sigterm is not None:
                    signal.signal(signal.SIGTERM, prev_sigterm)
                if prev_sigint is not None:
                    signal.signal(signal.SIGINT, prev_sigint)
            except (ValueError, TypeError):
                pass
        try:
            out.write("\x1b[0m\x1b[?25h")
            out.flush()
        except Exception:
            pass
    return 0


def build_smooth_pursuit_waypoints() -> list[tuple[float, float, float]]:
    """Return normalized ``(t_frac, nx, ny)`` sweep keyframes with corner pauses."""
    return [
        (0.00, 0.50, 0.50),  # Center start
        (0.04, 0.50, 0.50),  # Hold center (0.8s)
        (0.12, 0.08, 0.08),  # Glide to top-left
        (0.15, 0.08, 0.08),  # Pause top-left (0.6s)
        (0.28, 0.92, 0.08),  # Slow glide across top edge -> top-right (2.6s)
        (0.31, 0.92, 0.08),  # Pause top-right (0.6s)
        (0.43, 0.92, 0.92),  # Slow glide down right edge -> bottom-right (2.4s)
        (0.46, 0.92, 0.92),  # Pause bottom-right (0.6s)
        (0.59, 0.08, 0.92),  # Slow glide across bottom edge -> bottom-left (2.6s)
        (0.62, 0.08, 0.92),  # Pause bottom-left (0.6s)
        (0.70, 0.50, 0.50),  # Glide back through center
        (0.78, 0.50, 0.08),  # Slow vertical glide up to top-center
        (0.81, 0.50, 0.08),  # Pause top-center (0.6s)
        (0.93, 0.50, 0.92),  # Slow vertical centerline sweep -> bottom-center (2.4s)
        (0.96, 0.50, 0.92),  # Pause bottom-center (0.6s)
        (1.00, 0.50, 0.50),  # Return to center
    ]


def evaluate_pursuit_path(
    progress: float,
    waypoints: Sequence[tuple[float, float, float]] | None = None,
) -> tuple[float, float]:
    """Evaluate smooth cosine-eased ``(nx, ny)`` along pursuit keyframes at ``progress`` in ``[0, 1]``."""
    pts = list(waypoints) if waypoints is not None else build_smooth_pursuit_waypoints()
    if not pts:
        return (0.5, 0.5)
    t = _clamp(float(progress), 0.0, 1.0)
    if t <= float(pts[0][0]) or len(pts) == 1:
        return (float(pts[0][1]), float(pts[0][2]))
    for idx in range(len(pts) - 1):
        t0, x0, y0 = float(pts[idx][0]), float(pts[idx][1]), float(pts[idx][2])
        t1, x1, y1 = float(pts[idx + 1][0]), float(pts[idx + 1][1]), float(pts[idx + 1][2])
        if t <= t1 or idx == len(pts) - 2:
            span = max(1e-6, t1 - t0)
            u = _clamp((t - t0) / span, 0.0, 1.0)
            ease = 0.5 - 0.5 * math.cos(math.pi * u)
            return (x0 + (x1 - x0) * ease, y0 + (y1 - y0) * ease)
    return (float(pts[-1][1]), float(pts[-1][2]))


_BIG_DIGITS: dict[int, tuple[str, ...]] = {
    3: ("█████", "    █", " ████", "    █", "█████"),
    2: ("█████", "    █", "█████", "█    ", "█████"),
    1: ("  █  ", " ██  ", "  █  ", "  █  ", " ███ "),
}

PURSUIT_INTRO_LINES: tuple[str, ...] = (
    "EYE CALIBRATION  ·  ABOUT 25 SECONDS",
    "",
    "A dot will glide around the screen for 20 seconds.",
    "Follow it with your EYES. Keep your head still.",
    "Sit how you normally sit. Blinking is fine.",
    "",
    "SPACE / ENTER  start now      Esc  cancel",
)


def render_pursuit_frame(
    cols: int,
    rows: int,
    *,
    progress: float = 0.0,
    target_nx: float = 0.5,
    target_ny: float = 0.5,
    trail: Sequence[tuple[float, float]] = (),
    status: str = "",
    done: bool = False,
    disclaimer: str = EYE_CALIBRATION_DISCLAIMER,
    intro: Sequence[str] = (),
    countdown: int | None = None,
) -> str:
    """Render one fullscreen pitch-black Zellij frame with a glowing smooth-pursuit target.

    ``intro`` lines are drawn centered above the resting orb (pre-roll explanation);
    ``countdown`` draws a large 3-2-1 digit above it.
    """
    w = max(20, int(cols))
    h = max(10, int(rows))
    prog = _clamp(float(progress), 0.0, 1.0)
    tnx = _clamp(float(target_nx), 0.02, 0.98)
    tny = _clamp(float(target_ny), 0.02, 0.98)

    black_bg = "\x1b[48;2;0;0;0m"
    chars: list[list[str]] = [[" "] * w for _ in range(h)]
    styles: list[list[str]] = [[black_bg] * w for _ in range(h)]

    def _put(row1: int, col1: int, text: str, style: str) -> None:
        r0 = row1 - 1
        if r0 < 0 or r0 >= h:
            return
        c_start = col1 - 1
        for idx, ch in enumerate(text):
            c0 = c_start + idx
            if 0 <= c0 < w:
                chars[r0][c0] = ch
                styles[r0][c0] = style

    def _put_center(row1: int, text: str, style: str) -> None:
        clipped = text[: max(1, w - 2)]
        col1 = max(1, (w - len(clipped)) // 2 + 1)
        _put(row1, col1, clipped, style)

    usable_top = 2
    usable_bot = max(usable_top + 1, h - 3)
    usable_h = usable_bot - usable_top

    trail_list = list(trail)[-8:]
    t_len = max(1, len(trail_list))
    for i, (px, py) in enumerate(trail_list):
        tx = max(1, min(w, int(round(_clamp(px, 0.0, 1.0) * (w - 1))) + 1))
        ty = max(usable_top, min(usable_bot, usable_top + int(round(_clamp(py, 0.0, 1.0) * usable_h))))
        fade = (i + 1) / t_len
        r_c = int(round(75 + 140 * fade))
        g_c = int(round(20 + 30 * fade))
        b_c = int(round(65 + 100 * fade))
        _put(ty, tx, "•", f"{black_bg}\x1b[38;2;{r_c};{g_c};{b_c}m")

    cx = max(1, min(w, int(round(tnx * (w - 1))) + 1))
    cy = max(usable_top, min(usable_bot, usable_top + int(round(tny * usable_h))))
    halo_style = f"{black_bg}\x1b[1;38;2;0;255;165m" if done else f"{black_bg}\x1b[1;38;2;255;62;181m"
    core_style = f"{black_bg}\x1b[1;38;2;255;255;255m"
    if w >= 24 and usable_h >= 3:
        if cx > 1:
            _put(cy, cx - 1, "⟨", halo_style)
        if cx < w:
            _put(cy, cx + 1, "⟩", halo_style)
        if cy > usable_top:
            _put(cy - 1, cx, "·", halo_style)
        if cy < usable_bot:
            _put(cy + 1, cx, "·", halo_style)
    _put(cy, cx, "◉", core_style)
    pre_roll = bool(intro) or countdown is not None
    if intro:
        lines = list(intro)
        first = max(usable_top, cy - 3 - len(lines))
        for i, line in enumerate(lines):
            style = (
                f"{black_bg}\x1b[1;38;2;0;245;255m"
                if i == 0
                else f"{black_bg}\x1b[38;2;225;225;235m"
            )
            _put_center(first + i, line, style)
    if countdown is not None:
        digit = _BIG_DIGITS.get(int(countdown))
        if digit and usable_h >= 10:
            top = max(usable_top, cy - 2 - len(digit))
            for i, line in enumerate(digit):
                _put_center(top + i, line, f"{black_bg}\x1b[1;38;2;255;62;181m")
        else:
            _put_center(max(usable_top, cy - 2), str(int(countdown)), f"{black_bg}\x1b[1;38;2;255;62;181m")
    if not done and not pre_roll and w >= 24 and usable_h >= 4:
        cue = "FOLLOW ME WITH YOUR EYES"[: max(1, w - 2)]
        cue_row = cy + 2 if (cy + 2) <= usable_bot else max(usable_top, cy - 2)
        cue_col = max(2, min(w - len(cue), cx - len(cue) // 2))
        _put(cue_row, cue_col, cue, f"{black_bg}\x1b[1;38;2;210;245;255m")

    _put_center(1, disclaimer, f"{black_bg}\x1b[1;38;2;255;196;64m")

    status_label = status or ("CALIBRATED ★" if done else "FOLLOW THE GLOWING ORB")
    status_color = f"{black_bg}\x1b[1;38;2;0;255;156m" if done else f"{black_bg}\x1b[1;38;2;0;245;255m"
    status_row = max(2, h - 2)
    _put_center(status_row, status_label, status_color)

    bar_width = max(12, min(48, w - 16))
    filled = int(round(bar_width * prog))
    bar = "█" * filled + "░" * (bar_width - filled)
    pct = int(round(prog * 100.0))
    bar_text = f"[{bar}] {pct:3d}%"
    bar_row = max(2, h - 1)
    _put_center(bar_row, bar_text, f"{black_bg}\x1b[1;38;2;255;62;181m")

    _put_center(h, "Esc / q  CANCEL", f"{black_bg}\x1b[38;2;140;140;140m")

    # Single atomic synchronized pass row-by-row (no blank-then-overwrite flicker)
    parts: list[str] = ["\x1b[?2026h\x1b[H"]
    for r0 in range(h):
        parts.append(f"\x1b[{r0 + 1};1H")
        row_chars = chars[r0]
        row_styles = styles[r0]
        c0 = 0
        while c0 < w:
            st = row_styles[c0]
            c1 = c0 + 1
            while c1 < w and row_styles[c1] == st:
                c1 += 1
            parts.append(st)
            parts.append("".join(row_chars[c0:c1]))
            c0 = c1
        parts.append("\x1b[0m")
    parts.append("\x1b[?2026l")
    return "".join(parts)


def _lookup_target_at(
    history: Sequence[tuple[float, float, float]],
    query_ts: float,
    *,
    max_gap: float = 0.35,
) -> tuple[float, float] | None:
    """Linearly interpolate ``(nx, ny)`` at ``query_ts`` from time-ordered target history."""
    if not history:
        return None
    if query_ts < history[0][0] - 0.02 or query_ts > history[-1][0] + max_gap:
        return None
    if query_ts <= history[0][0]:
        return (float(history[0][1]), float(history[0][2]))
    if query_ts >= history[-1][0]:
        return (float(history[-1][1]), float(history[-1][2]))
    lo = 0
    hi = len(history) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if history[mid][0] <= query_ts:
            lo = mid
        else:
            hi = mid
    t0, x0, y0 = history[lo]
    t1, x1, y1 = history[hi]
    span = max(1e-6, t1 - t0)
    u = _clamp((query_ts - t0) / span, 0.0, 1.0)
    return (x0 + (x1 - x0) * u, y0 + (y1 - y0) * u)


def _target_speed_at(
    history: Sequence[tuple[float, float, float]],
    query_ts: float,
    window: float = 0.12,
) -> float:
    """Estimate instantaneous normalized target speed around ``query_ts``."""
    half = max(0.01, float(window) * 0.5)
    p0 = _lookup_target_at(history, query_ts - half)
    p1 = _lookup_target_at(history, query_ts + half)
    if p0 is None or p1 is None:
        return 0.0
    return math.hypot(p1[0] - p0[0], p1[1] - p0[1]) / max(1e-3, 2.0 * half)


def _estimate_pursuit_lag(
    history: Sequence[tuple[float, float, float]],
    samples: Sequence[tuple[float, list[float], list[float], float, float]],
    *,
    candidates: Sequence[float] = (0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35),
    default_lag: float = 0.10,
) -> float:
    """Pick the camera-to-display pursuit lag minimizing ridge calibration error."""
    if not history or len(samples) < 12:
        return float(default_lag)
    min_exp_d = min(len(s[2]) for s in samples)
    best_lag = float(default_lag)
    best_err = float("inf")
    for cand in candidates:
        pairs: list[tuple[list[float], float, float]] = []
        for sample_t, _raw_f, exp_f, _gx, _gy in samples:
            pos = _lookup_target_at(history, sample_t - float(cand))
            if pos is not None:
                pairs.append((exp_f[:min_exp_d], pos[0], pos[1]))
        if len(pairs) < max(8, len(samples) // 2):
            continue
        _m, err = fit_feature_calibration(pairs, ridge=0.45)
        if err < best_err - 1e-4 or (abs(err - best_err) <= 1e-4 and abs(cand - default_lag) < abs(best_lag - default_lag)):
            best_err = err
            best_lag = float(cand)
    return best_lag


def _trim_pursuit_outliers(
    pairs: Sequence[tuple[Any, ...]],
    *,
    trim_fraction: float = 0.20,
    min_keep: int = 16,
) -> list[tuple[Any, ...]]:
    """Two-pass trim: remove highest-residual samples while preserving sample metadata."""
    pair_list = list(pairs)
    if len(pair_list) < min_keep:
        return pair_list
    feat_pairs = [(p[0], p[1], p[2]) for p in pair_list]
    weights = [float(p[6]) for p in pair_list] if len(pair_list[0]) >= 7 else None
    model, _ = fit_feature_calibration(feat_pairs, ridge=0.45, weights=weights)
    wx = model.get("wx") or []
    wy = model.get("wy") or []
    if len(wx) < 2 or len(wx) != len(wy):
        return pair_list
    need_d = min(len(wx) - 1, len(pair_list[0][0]))
    scored: list[tuple[float, int]] = []
    for idx, item in enumerate(pair_list):
        fv, tnx, tny = item[0], float(item[1]), float(item[2])
        px = wx[0] + sum(wx[j + 1] * fv[j] for j in range(need_d))
        py = wy[0] + sum(wy[j + 1] * fv[j] for j in range(need_d))
        err = math.hypot(px - tnx, py - tny)
        scored.append((err, idx))
    scored.sort(key=lambda item: item[0], reverse=True)
    drop_n = min(len(pair_list) - min_keep, int(round(len(pair_list) * trim_fraction)))
    if drop_n <= 0:
        return pair_list
    drop_idx = {idx for _, idx in scored[:drop_n]}
    return [p for i, p in enumerate(pair_list) if i not in drop_idx]


def run_eye_pursuit_calibration_tui(
    session: str,
    *,
    is_daemon_running_fn: Callable[[str], bool] | None = None,
    base_dir: Path | str | None = None,
    settle_seconds: float = 8.0,
    countdown_seconds: float = 3.0,
    pursuit_seconds: float = 20.0,
    hold_done_seconds: float = 0.65,
    lag_seconds: float = 0.10,
    auto_lag: bool = True,
    stream: Any = None,
    start_stream_fn: Callable[[str, Path], Any] | None = None,
    stop_stream_fn: Callable[[str], Any] | None = None,
    stream_path: Path | None = None,
    clock_fn: Callable[[], float] | None = None,
    sleep_fn: Callable[[float], Any] | None = None,
) -> int:
    """Display fullscreen realtime smooth-pursuit calibration and fit 15-D SOTA model."""
    out = stream if stream is not None else sys.stdout
    now_fn = clock_fn if clock_fn is not None else time.monotonic
    wait_fn = sleep_fn if sleep_fn is not None else time.sleep
    stdin_fd: int | None = None
    saved_termios: Any = None
    if stream is None and sleep_fn is None and clock_fn is None and termios is not None and tty is not None:
        try:
            if sys.stdin.isatty():
                stdin_fd = sys.stdin.fileno()
                saved_termios = termios.tcgetattr(stdin_fd)
                tty.setcbreak(stdin_fd)
        except Exception:
            stdin_fd = None
            saved_termios = None

    last_frame = [""]

    def _draw(
        progress: float,
        target_nx: float,
        target_ny: float,
        trail: Sequence[tuple[float, float]],
        status: str,
        *,
        done: bool = False,
        intro: Sequence[str] = (),
        countdown: int | None = None,
    ) -> None:
        tsize = shutil.get_terminal_size(fallback=(100, 32))
        frame = render_pursuit_frame(
            tsize.columns,
            tsize.lines,
            progress=progress,
            target_nx=target_nx,
            target_ny=target_ny,
            trail=trail,
            status=status,
            done=done,
            intro=intro,
            countdown=countdown,
        )
        if frame == last_frame[0]:
            return
        last_frame[0] = frame
        out.write(frame)
        out.flush()

    direct_proc: Any = None
    direct_out_fh: Any = None
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    stream_started = False

    try:
        out.write("\x1b[?1049h\x1b[?25l\x1b[48;2;0;0;0m\x1b[2J")
        out.flush()

        if stream_path is None:
            temp_dir = tempfile.TemporaryDirectory(prefix="panemog-pursuit-cal-")
            active_stream_path = Path(temp_dir.name) / "cal_stream.jsonl"
        else:
            active_stream_path = Path(stream_path)
        active_stream_path.parent.mkdir(parents=True, exist_ok=True)
        active_stream_path.touch(exist_ok=True)

        eye_cfg = load_pet_eye_config(session, base_dir)
        daemon_up = True if is_daemon_running_fn is None else bool(is_daemon_running_fn(session))
        if daemon_up and start_stream_fn is not None:
            start_stream_fn(session, active_stream_path)
            stream_started = True
        elif not daemon_up:
            cmd = eye_tracker_cmd(eye_cfg)
            if cmd:
                direct_out_fh = active_stream_path.open("a", encoding="utf-8", buffering=1)
                direct_proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=direct_out_fh,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                )

        flip_x = bool(eye_cfg.get("flip_x", False))
        flip_y = bool(eye_cfg.get("flip_y", False))
        waypoints = build_smooth_pursuit_waypoints()

        # Pre-roll: explain what is about to happen, then a 3-2-1 countdown on the resting dot.
        cd_len = max(0.0, min(float(countdown_seconds), max(0.0, settle_seconds)))
        settle_end = now_fn() + max(0.0, settle_seconds)
        while True:
            rem = settle_end - now_fn()
            if rem <= 0:
                break
            if rem > cd_len:
                _draw(0.0, 0.5, 0.5, (), "GET READY", intro=PURSUIT_INTRO_LINES)
            else:
                n = max(1, math.ceil(rem))
                _draw(0.0, 0.5, 0.5, (), f"LOOK AT THE DOT  •  IT STARTS MOVING IN {n}", countdown=n)
            if stdin_fd is not None and sleep_fn is None:
                key = _poll_tui_key(stdin_fd, min(0.05, rem))
                if key == "cancel":
                    return 1
                if key == "skip" and rem > cd_len:
                    # Skip the explanation, never the countdown (eyes need to land on the dot).
                    settle_end = now_fn() + cd_len
            else:
                wait_fn(min(0.05, rem))

        byte_pos = active_stream_path.stat().st_size if active_stream_path.is_file() else 0
        sweep_start = now_fn()
        sweep_dur = max(0.5, float(pursuit_seconds))
        sweep_end = sweep_start + sweep_dur
        history: list[tuple[float, float, float]] = [(sweep_start, 0.5, 0.5)]
        trail: list[tuple[float, float]] = []
        collected_samples: list[tuple[float, list[float], list[float], float, float]] = []

        def _collect_new_samples(now_mono: float) -> None:
            nonlocal byte_pos
            new_rows, byte_pos = _read_new_stream_samples(active_stream_path, byte_pos)
            for s in new_rows:
                if s.get("blink"):
                    continue
                if (
                    "left_ear" in s
                    and "right_ear" in s
                    and min(float(s.get("left_ear") or 0.3), float(s.get("right_ear") or 0.3)) < 0.19
                ):
                    continue
                feats = s.get("features")
                if not isinstance(feats, (list, tuple)) or len(feats) < 6:
                    continue
                sample_t = float(s.get("ts") or now_mono)
                if sample_t < sweep_start - 1.0 or sample_t > now_mono + 0.5:
                    sample_t = now_mono
                f_len = 10 if len(feats) >= 10 else (8 if len(feats) >= 8 else 6)
                raw_f = [float(v) for v in feats[:f_len]]
                exp_f = expand_eye_features(raw_f, flip_x=flip_x, flip_y=flip_y)
                gx = float(s.get("gaze_x", 0.0) or 0.0)
                gy = float(s.get("gaze_y", 0.0) or 0.0)
                if flip_x:
                    gx = -gx
                if flip_y:
                    gy = -gy
                collected_samples.append((sample_t, raw_f, exp_f, gx, gy))

        while True:
            now_t = now_fn()
            frac = _clamp((now_t - sweep_start) / sweep_dur, 0.0, 1.0)
            tx, ty = evaluate_pursuit_path(frac, waypoints)
            history.append((now_t, tx, ty))
            trail.append((tx, ty))
            if len(trail) > 12:
                trail = trail[-12:]
            _collect_new_samples(now_t)
            _draw(
                frac,
                tx,
                ty,
                trail,
                f"SMOOTH PURSUIT  •  FOLLOW THE GLOWING ORB ({len(collected_samples)} samples)",
            )
            if now_t >= sweep_end:
                break
            if stdin_fd is not None and sleep_fn is None:
                key = _poll_tui_key(stdin_fd, 0.033)
                if key == "cancel":
                    return 1
            else:
                wait_fn(0.033)

        _collect_new_samples(now_fn())

        if len(collected_samples) < 4:
            _draw(1.0, 0.5, 0.5, (), "NO FACE SAMPLES CAPTURED — CHECK CAMERA PERMISSION", done=False)
            if hold_done_seconds > 0:
                wait_fn(hold_done_seconds)
            return 1

        # Trim initial fixation warm-up window when eyes are still snapping from prompt
        warmup_cutoff = sweep_start + min(0.45, sweep_dur * 0.08)
        post_warmup = [row for row in collected_samples if row[0] >= warmup_cutoff]
        usable_samples = post_warmup if len(post_warmup) >= 12 else collected_samples

        best_lag = (
            _estimate_pursuit_lag(history, usable_samples, default_lag=max(0.0, lag_seconds))
            if (auto_lag and len(usable_samples) >= 16)
            else max(0.0, float(lag_seconds))
        )

        min_raw_d = min(len(row[1]) for row in usable_samples)
        min_exp_d = min(len(row[2]) for row in usable_samples)
        paired_items: list[tuple[list[float], float, float, list[float], float, float, float]] = []
        for sample_t, raw_f, exp_f, gx, gy in usable_samples:
            lagged_t = sample_t - best_lag
            pos = _lookup_target_at(history, lagged_t)
            if pos is None:
                continue
            spd = _target_speed_at(history, lagged_t)
            weight = 3.0 if spd < 0.04 else 1.0
            paired_items.append(
                (exp_f[:min_exp_d], pos[0], pos[1], raw_f[:min_raw_d], gx, gy, weight)
            )

        if len(paired_items) < 4:
            _draw(1.0, 0.5, 0.5, (), "NO FACE SAMPLES CAPTURED — CHECK CAMERA PERMISSION", done=False)
            if hold_done_seconds > 0:
                wait_fn(hold_done_seconds)
            return 1

        trimmed_items = _trim_pursuit_outliers(paired_items, trim_fraction=0.20, min_keep=16)

        model, feat_err = fit_feature_calibration(
            [(it[0], it[1], it[2]) for it in trimmed_items],
            ridge=0.45,
            weights=[it[6] for it in trimmed_items],
        )
        affine_src = [(it[4], it[5], it[1], it[2]) for it in trimmed_items]
        coeffs, _aff_err = fit_affine_calibration(affine_src)

        anchor_count = min(16, len(trimmed_items))
        anchors: list[dict[str, Any]] = []
        step_size = len(trimmed_items) / float(anchor_count)
        for idx in range(anchor_count):
            lo = int(idx * step_size)
            hi = max(lo + 1, int((idx + 1) * step_size))
            bucket = trimmed_items[lo:hi]
            med_feat = [
                round(statistics.median(row[3][j] for row in bucket), 5)
                for j in range(min_raw_d)
            ]
            med_nx = round(statistics.median(row[1] for row in bucket), 4)
            med_ny = round(statistics.median(row[2] for row in bucket), 4)
            anchors.append({"features": med_feat, "nx": med_nx, "ny": med_ny})

        eye_cfg["cal_model"] = model
        eye_cfg["cal_affine"] = coeffs
        eye_cfg["cal_anchors"] = anchors
        eye_cfg["cal_x"] = round(statistics.median(row[4] for row in trimmed_items), 5)
        eye_cfg["cal_y"] = round(statistics.median(row[5] for row in trimmed_items), 5)
        _save_eye_calibration(session, eye_cfg, base_dir)

        _draw(
            1.0,
            0.5,
            0.5,
            (),
            f"CALIBRATED ★  ({len(trimmed_items)}/{len(paired_items)} · lag {int(round(best_lag * 1000))}ms · err {feat_err * 100.0:.1f}%)",
            done=True,
        )
        if hold_done_seconds > 0:
            wait_fn(hold_done_seconds)
        return 0
    finally:
        if stream_started and stop_stream_fn is not None:
            try:
                stop_stream_fn(session)
            except Exception:
                pass
        if direct_proc is not None:
            try:
                direct_proc.terminate()
                direct_proc.wait(timeout=1.0)
            except Exception:
                pass
            if direct_proc.stdout:
                try:
                    direct_proc.stdout.close()
                except Exception:
                    pass
        if direct_out_fh is not None:
            try:
                direct_out_fh.close()
            except Exception:
                pass
        if temp_dir is not None:
            try:
                temp_dir.cleanup()
            except Exception:
                pass
        if saved_termios is not None and stdin_fd is not None and termios is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, saved_termios)
            except Exception:
                pass
        try:
            out.write("\x1b[0m\x1b[?25h\x1b[?1049l")
            out.flush()
        except Exception:
            pass


def locate_gaze_pane(
    gx_px: float,
    gy_px: float,
    panes: Sequence[dict[str, Any]],
    win_rect: tuple[float, float, float, float] | None,
    *,
    tabs: Sequence[dict[str, Any]] | None = None,
) -> tuple[str | None, tuple[float, float, float, float] | None]:
    """Map global screen ``(gx_px, gy_px)`` onto the tiled pane rect in ``win_rect``."""
    if win_rect is None or len(win_rect) != 4:
        return (None, None)
    wx, wy, ww, wh = (float(win_rect[0]), float(win_rect[1]), float(win_rect[2]), float(win_rect[3]))
    if ww <= 0 or wh <= 0:
        return (None, None)

    from panemog.mouse_daemon import _filter_active_tab_panes
    from panemog.state import normalize_pane_id

    tab_panes, _ = _filter_active_tab_panes(list(panes), list(tabs or []))
    visible = [
        p
        for p in (tab_panes or panes)
        if isinstance(p, dict)
        and not p.get("is_plugin")
        and not p.get("is_suppressed")
        and not p.get("is_floating")
    ]
    if not visible:
        return (None, None)

    max_col = 0
    max_row = 0
    for p in visible:
        try:
            px = int(p.get("pane_x") or 0)
            py = int(p.get("pane_y") or 0)
            pw = int(p.get("pane_columns") or 0)
            ph = int(p.get("pane_rows") or 0)
        except (TypeError, ValueError):
            continue
        max_col = max(max_col, px + max(0, pw))
        max_row = max(max_row, py + max(0, ph))
    if max_col <= 0 or max_row <= 0:
        return (None, None)

    rects: list[tuple[str, tuple[float, float, float, float]]] = []
    for p in visible:
        norm = normalize_pane_id(p.get("id"))
        if not norm:
            continue
        try:
            px = float(p.get("pane_x") or 0)
            py = float(p.get("pane_y") or 0)
            pw = float(p.get("pane_columns") or 0)
            ph = float(p.get("pane_rows") or 0)
        except (TypeError, ValueError):
            continue
        if pw <= 0 or ph <= 0:
            continue
        left = wx + (px / max_col) * ww
        top = wy + (py / max_row) * wh
        width = (pw / max_col) * ww
        height = (ph / max_row) * wh
        rects.append((norm, (left, top, width, height)))

    if not rects:
        return (None, None)

    for norm, rect in rects:
        l, t, w, h = rect
        if l <= gx_px <= l + w and t <= gy_px <= t + h:
            return (norm, rect)

    # Nearest fallback when gaze hits border or slightly outside
    best_id, best_rect = min(
        rects,
        key=lambda item: math.hypot(
            gx_px - max(item[1][0], min(gx_px, item[1][0] + item[1][2])),
            gy_px - max(item[1][1], min(gy_px, item[1][1] + item[1][3])),
        ),
    )
    return (best_id, best_rect)


class GazePaneFocusTracker:
    """Dwell-and-cooldown state machine for hands-free eye-gaze pane focusing."""

    def __init__(
        self,
        dwell_seconds: float = 0.22,
        cooldown_seconds: float = 0.15,
    ) -> None:
        self.dwell_seconds = max(0.0, float(dwell_seconds))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.candidate_id: str | None = None
        self.candidate_since: float = 0.0
        self.last_focused_id: str | None = None
        self.last_switch_at: float = -10.0

    def reset(self) -> None:
        self.candidate_id = None
        self.candidate_since = 0.0
        self.last_focused_id = None
        self.last_switch_at = -10.0

    def step(
        self,
        now: float,
        pane_id: str | None,
        *,
        current_focused_id: str | None = None,
    ) -> tuple[str | None, float]:
        """Advance dwell tracker and return ``(pane_id_to_focus_or_None, dwell_0_to_1)``."""
        if not pane_id:
            self.candidate_id = None
            return (None, 0.0)

        if pane_id == current_focused_id or pane_id == self.last_focused_id:
            self.last_focused_id = pane_id
            self.candidate_id = pane_id
            return (None, 1.0)

        if pane_id != self.candidate_id:
            self.candidate_id = pane_id
            self.candidate_since = now
            if self.dwell_seconds <= 0.0 and (now - self.last_switch_at) >= self.cooldown_seconds:
                self.last_focused_id = pane_id
                self.last_switch_at = now
                return (pane_id, 1.0)
            return (None, 0.0)

        elapsed = max(0.0, now - self.candidate_since)
        if elapsed >= self.dwell_seconds and (now - self.last_switch_at) >= self.cooldown_seconds:
            self.last_focused_id = pane_id
            self.last_switch_at = now
            return (pane_id, 1.0)

        prog = _clamp(elapsed / max(1e-4, self.dwell_seconds), 0.0, 0.99) if self.dwell_seconds > 0 else 0.99
        return (None, round(prog, 3))
