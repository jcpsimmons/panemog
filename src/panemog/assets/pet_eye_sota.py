#!/usr/bin/env python3
"""Neural webcam eye tracker for CyberPet (`panemog`), built on UniGaze.

Pipeline:
  1. MediaPipe FaceLandmarker (VIDEO mode) on the raw (unmirrored) camera frame:
     478 landmarks, iris points, and ARKit blendshapes for blink gating.
  2. Head pose via solvePnP against the ETH-XGaze 6-point face model, then
     ETH-XGaze data normalization (virtual camera f=960, 600 mm, 224 px).
  3. UniGaze ViT (MAE pre-trained, Qin/Zhang/Sugano, WACV 2026) ONNX graph built
     locally from the official Hugging Face weights; pitch/yaw are de-normalized
     back to a 3D camera-frame gaze ray.
  4. Ray/screen-plane intersection using the display's physical size, plus a
     10-D feature vector for per-user ridge calibration in `panemog.pet_eye`.

UniGaze weights are licensed MG-NC-RAI-2.0 (non-commercial); they are downloaded
by the user from Hugging Face and never redistributed by panemog.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


class _OneEuro:
    """Minimal adaptive 1-Euro low-pass filter for smooth 3D head origin."""

    def __init__(self, min_cutoff: float = 1.2, beta: float = 0.4, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self._x: float | None = None
        self._dx: float = 0.0
        self._t: float | None = None

    @staticmethod
    def _alpha(dt: float, cutoff: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(1e-4, cutoff))
        return 1.0 / (1.0 + tau / dt)

    def filter(self, val: float, t: float) -> float:
        x = float(val)
        if self._x is None or self._t is None:
            self._x = x
            self._dx = 0.0
            self._t = t
            return x
        dt = max(1e-3, min(0.5, t - self._t))
        self._t = t
        dx = (x - self._x) / dt
        a_d = self._alpha(dt, self.d_cutoff)
        self._dx = a_d * dx + (1.0 - a_d) * self._dx
        cutoff = self.min_cutoff + self.beta * abs(self._dx)
        a_x = self._alpha(dt, cutoff)
        self._x = a_x * x + (1.0 - a_x) * self._x
        return self._x


def _default_models_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "panemog"
    return base / "eye-models"


_AVOID_CAM_KEYWORDS = ("obs", "virtual", "imaging edge", "continuity", "desk view", "iphone")


def _discover_avfoundation_devices(include_continuity: bool = False) -> list[Any]:
    if sys.platform != "darwin":
        return []
    import AVFoundation

    dev_types = [AVFoundation.AVCaptureDeviceTypeBuiltInWideAngleCamera]
    ext_type = getattr(AVFoundation, "AVCaptureDeviceTypeExternal", None) or getattr(
        AVFoundation, "AVCaptureDeviceTypeExternalUnknown", None
    )
    if ext_type is not None:
        dev_types.append(ext_type)
    if include_continuity:
        cont_type = getattr(AVFoundation, "AVCaptureDeviceTypeContinuityCamera", None)
        if cont_type is not None:
            dev_types.append(cont_type)

    session = AVFoundation.AVCaptureDeviceDiscoverySession.discoverySessionWithDeviceTypes_mediaType_position_(
        dev_types,
        AVFoundation.AVMediaTypeVideo,
        AVFoundation.AVCaptureDevicePositionUnspecified,
    )
    return list(session.devices() or [])


def _pick_avfoundation_device(camera_arg: str | None = None) -> tuple[Any | None, list[Any]]:
    import AVFoundation

    raw = (camera_arg or "").strip()
    devices = _discover_avfoundation_devices(include_continuity=bool(raw))
    if raw:
        low = raw.lower()
        for d in devices:
            if str(d.uniqueID()).lower() == low or low in str(d.localizedName()).lower():
                return d, devices
        if raw.isdigit():
            idx = int(raw)
            if 0 <= idx < len(devices):
                return devices[idx], devices

    built_in_type = AVFoundation.AVCaptureDeviceTypeBuiltInWideAngleCamera
    for d in devices:
        name = str(d.localizedName()).lower()
        if str(d.deviceType()) == str(built_in_type) and not any(a in name for a in _AVOID_CAM_KEYWORDS):
            return d, devices

    for kw in ("studio display", "facetime", "built-in", "macbook"):
        for d in devices:
            name = str(d.localizedName()).lower()
            if kw in name and not any(a in name for a in _AVOID_CAM_KEYWORDS):
                return d, devices

    default_dev = AVFoundation.AVCaptureDevice.defaultDeviceWithMediaType_(AVFoundation.AVMediaTypeVideo)
    if default_dev is not None:
        dname = str(default_dev.localizedName()).lower()
        if not any(a in dname for a in _AVOID_CAM_KEYWORDS):
            return default_dev, devices

    for d in devices:
        if not any(a in str(d.localizedName()).lower() for a in _AVOID_CAM_KEYWORDS):
            return d, devices
    return (devices[0] if devices else default_dev), devices


def _list_cameras() -> list[dict[str, Any]]:
    if sys.platform == "darwin":
        try:
            chosen, devices = _pick_avfoundation_device(None)
            chosen_uid = str(chosen.uniqueID()) if chosen is not None else ""
            if devices:
                return [
                    {
                        "id": str(d.uniqueID()),
                        "name": str(d.localizedName()),
                        "default": bool(chosen_uid and str(d.uniqueID()) == chosen_uid),
                        "position": "front",
                        "device_type": str(d.deviceType()),
                    }
                    for d in devices
                ]
        except Exception:
            pass
    return [{"id": "0", "name": "Default Camera", "default": True, "position": "front", "device_type": "opencv"}]


def _resolve_camera_index(camera_arg: str | None) -> tuple[int, str]:
    raw = (camera_arg or "").strip()
    if not raw:
        return 0, "Default Camera"
    if raw.isdigit():
        return int(raw), f"Camera {raw}"
    cams = _list_cameras()
    low = raw.lower()
    for idx, cam in enumerate(cams):
        if str(cam.get("id") or "").lower() == low or low in str(cam.get("name") or "").lower():
            return idx, str(cam.get("name") or f"Camera {idx}")
    return 0, "Default Camera"


class _AVFoundationCapture:
    """Direct macOS AVFoundation capture bound to an exact ``AVCaptureDevice``."""

    def __init__(self, camera_arg: str | None = None) -> None:
        import AVFoundation
        import CoreMedia
        import Foundation
        import Quartz
        import numpy as np
        import objc

        auth_status = AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_(AVFoundation.AVMediaTypeVideo)
        if auth_status in (1, 2):
            raise PermissionError("camera_permission_denied")

        device, _all_devs = _pick_avfoundation_device(camera_arg)
        if device is None:
            raise FileNotFoundError("no_camera_found")

        self.device_name = str(device.localizedName())
        self.device_id = str(device.uniqueID())

        cv = ctypes.CDLL("/System/Library/Frameworks/CoreVideo.framework/CoreVideo")
        cv.CVPixelBufferLockBaseAddress.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cv.CVPixelBufferLockBaseAddress.restype = ctypes.c_int32
        cv.CVPixelBufferUnlockBaseAddress.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cv.CVPixelBufferUnlockBaseAddress.restype = ctypes.c_int32
        cv.CVPixelBufferGetBaseAddress.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetBaseAddress.restype = ctypes.c_void_p
        cv.CVPixelBufferGetBytesPerRow.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetBytesPerRow.restype = ctypes.c_size_t
        cv.CVPixelBufferGetWidth.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetWidth.restype = ctypes.c_size_t
        cv.CVPixelBufferGetHeight.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetHeight.restype = ctypes.c_size_t

        libsystem = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        libsystem.dispatch_queue_create.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        libsystem.dispatch_queue_create.restype = ctypes.c_void_p

        self._lock = threading.Lock()
        self._event = threading.Event()
        self._latest_bgr: Any = None
        self._opened = False
        parent = self

        proto = getattr(AVFoundation, "AVCaptureVideoDataOutputSampleBufferDelegate", None)
        bases = (Foundation.NSObject, proto) if proto is not None else (Foundation.NSObject,)

        class _AVFrameDelegate(*bases):  # type: ignore[misc]
            def captureOutput_didOutputSampleBuffer_fromConnection_(self, _output, sample_buffer, _connection) -> None:
                try:
                    pb = CoreMedia.CMSampleBufferGetImageBuffer(sample_buffer)
                    if pb is None:
                        return
                    pb_ptr = objc.pyobjc_id(pb)
                    if cv.CVPixelBufferLockBaseAddress(pb_ptr, 1) != 0:
                        return
                    try:
                        base_ptr = cv.CVPixelBufferGetBaseAddress(pb_ptr)
                        bpr = int(cv.CVPixelBufferGetBytesPerRow(pb_ptr))
                        w = int(cv.CVPixelBufferGetWidth(pb_ptr))
                        h = int(cv.CVPixelBufferGetHeight(pb_ptr))
                        if not base_ptr or w <= 0 or h <= 0 or bpr < w * 4:
                            return
                        raw_bytes = ctypes.string_at(base_ptr, bpr * h)
                        bgra = np.frombuffer(raw_bytes, dtype=np.uint8).reshape((h, bpr))[:, : w * 4].reshape((h, w, 4))
                        bgr = np.ascontiguousarray(bgra[:, :, :3])
                    finally:
                        cv.CVPixelBufferUnlockBaseAddress(pb_ptr, 1)
                    with parent._lock:
                        parent._latest_bgr = bgr
                    parent._event.set()
                except Exception:
                    pass

        session = AVFoundation.AVCaptureSession.alloc().init()
        session.beginConfiguration()
        preset_720p = getattr(AVFoundation, "AVCaptureSessionPreset1280x720", None)
        if preset_720p is not None and session.canSetSessionPreset_(preset_720p):
            session.setSessionPreset_(preset_720p)

        inp, err = AVFoundation.AVCaptureDeviceInput.deviceInputWithDevice_error_(device, None)
        if inp is None or not session.canAddInput_(inp):
            raise RuntimeError(f"camera_input_failed:{err}")
        session.addInput_(inp)

        output = AVFoundation.AVCaptureVideoDataOutput.alloc().init()
        output.setVideoSettings_(
            {Quartz.kCVPixelBufferPixelFormatTypeKey: Quartz.kCVPixelFormatType_32BGRA}
        )
        output.setAlwaysDiscardsLateVideoFrames_(True)

        q_ptr = libsystem.dispatch_queue_create(b"panemog.eye.sota.cam", None)
        self._queue = objc.objc_object(c_void_p=q_ptr)
        self._delegate = _AVFrameDelegate.alloc().init()
        output.setSampleBufferDelegate_queue_(self._delegate, self._queue)
        if not session.canAddOutput_(output):
            raise RuntimeError("camera_output_failed")
        session.addOutput_(output)
        session.commitConfiguration()

        self._session = session
        self._output = output
        self._input = inp
        session.startRunning()
        self._opened = True

    def isOpened(self) -> bool:
        return bool(self._opened)

    def read(self, timeout: float = 1.5) -> tuple[bool, Any]:
        if not self._opened:
            return False, None
        if not self._event.wait(timeout=timeout):
            return False, None
        with self._lock:
            self._event.clear()
            frame = self._latest_bgr
            self._latest_bgr = None
        if frame is None:
            return False, None
        return True, frame

    def release(self) -> None:
        self._opened = False
        try:
            self._session.stopRunning()
        except Exception:
            pass


DEFAULT_MODEL = "unigaze_b16"

# ETH-XGaze generic 3D face model (mm): eye corners (subject R outer, R inner, L inner, L outer)
# and the two lower-nose points, i.e. rows [20, 23, 26, 29, 15, 19] of UniGaze's face_model.txt.
_FACE_MODEL_6 = (
    (-46.50949859619141, -38.32709503173828, 36.41600418090820),
    (-17.76072120666504, -32.58519744873047, 29.07615661621094),
    (18.04391098022461, -30.95682334899902, 29.06296730041504),
    (44.73758697509766, -34.10787200927734, 36.73243713378906),
    (-10.61166477203369, 12.95834922790527, 21.62276458740234),
    (11.28962993621826, 13.86424446105957, 21.83790016174316),
)
# Matching MediaPipe FaceMesh indices (dlib-68 36, 39, 42, 45, 31, 35).
_MP_IDX_6 = (33, 133, 362, 263, 98, 327)
FOCAL_NORM = 960.0
DISTANCE_NORM = 600.0
ROI = 224
_MEAN_RGB = (0.485, 0.456, 0.406)
_STD_RGB = (0.229, 0.224, 0.225)


def model_paths(models_dir: Path, model: str = DEFAULT_MODEL) -> tuple[Path, Path]:
    return models_dir / "face_landmarker.task", models_dir / f"{model}.onnx"


def _cpu_session(model_path: Path):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.intra_op_num_threads = max(1, min(6, (os.cpu_count() or 4)))
    return ort.InferenceSession(str(model_path), sess_options=so, providers=["CPUExecutionProvider"])


def _gpu_session(model_path: Path, cache_dir: Path):
    import onnxruntime as ort

    if "CoreMLExecutionProvider" not in ort.get_available_providers():
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts = {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUAndGPU", "ModelCacheDirectory": str(cache_dir)}
    return ort.InferenceSession(
        str(model_path), sess_options=so, providers=[("CoreMLExecutionProvider", opts), "CPUExecutionProvider"]
    )


def _upgrade_graph(onnx_path: Path) -> None:
    """Rebuild an older exported graph in place (no download); drop its stale GPU cache."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import unigaze_onnx  # sibling asset

        if unigaze_onnx.upgrade_in_place(onnx_path):
            import shutil

            shutil.rmtree(onnx_path.parent / "coreml-cache" / onnx_path.stem, ignore_errors=True)
            sys.stderr.write(f"panemog-eye: upgraded {onnx_path.name} to graph v{unigaze_onnx.GRAPH_VERSION}\n")
    except Exception as exc:  # keep running on the old graph
        sys.stderr.write(f"panemog-eye: graph upgrade skipped ({exc!r})\n")


class UniGazeEstimator:
    """Face normalization + UniGaze inference. Starts on CPU, hot-swaps to a cached CoreML GPU session."""

    def __init__(self, model_path: Path, *, gpu: bool = True, gpu_cache: Path | None = None) -> None:
        import numpy as np

        self._np = np
        self.model_path = Path(model_path)
        self._sess = _cpu_session(self.model_path)
        self.backend = "cpu"
        self._face_model = np.array(_FACE_MODEL_6, dtype=np.float64)
        self._mean = np.array(_MEAN_RGB, dtype=np.float32)
        self._std = np.array(_STD_RGB, dtype=np.float32)
        self._prev_rvec: Any = None
        self._prev_tvec: Any = None
        # Boot state for the "warming up" countdown: the CoreML compile takes ~75 s cold
        # and ~20 s from the on-disk cache (measured on an M-series Mac).
        self.gpu_pending = bool(gpu)
        self.gpu_started = time.monotonic()
        self.gpu_eta = 0.0
        if gpu:
            cache = gpu_cache or (self.model_path.parent / "coreml-cache" / self.model_path.stem)
            warm = cache.is_dir() and any(cache.iterdir())
            self.gpu_eta = 22.0 if warm else 80.0
            threading.Thread(target=self._load_gpu, args=(cache,), daemon=True).start()

    def boot_info(self) -> dict[str, Any]:
        """Warm-up state: pending until the GPU session is live (or has failed over to CPU)."""
        if not self.gpu_pending:
            return {"pending": False, "remaining": 0.0, "eta": round(self.gpu_eta, 1)}
        elapsed = time.monotonic() - self.gpu_started
        # Never show 0 while still compiling: stretch the estimate if it runs long.
        remaining = max(1.0, self.gpu_eta - elapsed)
        return {"pending": True, "remaining": round(remaining, 1), "eta": round(max(self.gpu_eta, elapsed + 1.0), 1)}

    def _load_gpu(self, cache: Path) -> None:
        try:
            sess = _gpu_session(self.model_path, cache)
            if sess is None:
                return
            sess.run(["gaze"], {"face": self._np.zeros((1, 3, ROI, ROI), dtype=self._np.float32)})
            self._sess = sess
            self.backend = "coreml-gpu"
            sys.stderr.write("panemog-eye: switched UniGaze to CoreML GPU\n")
        except Exception as exc:  # keep CPU session
            sys.stderr.write(f"panemog-eye: CoreML GPU unavailable ({exc!r}); staying on CPU\n")
        finally:
            self.gpu_pending = False

    def infer(self, face_bgr) -> tuple[Any, Any]:
        np = self._np
        rgb = face_bgr[:, :, ::-1].astype(np.float32) / 255.0
        x = ((rgb - self._mean) / self._std).transpose(2, 0, 1)[None].astype(np.float32)
        gaze, feat = self._sess.run(["gaze", "feat"], {"face": np.ascontiguousarray(x)})
        return gaze[0].astype(np.float64), feat[0]

    def head_pose(self, pts6, cam) -> tuple[Any, Any]:
        import cv2

        np = self._np
        obj = self._face_model.reshape(6, 1, 3)
        img = np.asarray(pts6, dtype=np.float64).reshape(6, 1, 2)
        if self._prev_rvec is not None:
            ok, rvec, tvec = cv2.solvePnP(
                obj, img, cam, None, self._prev_rvec.copy(), self._prev_tvec.copy(), True, cv2.SOLVEPNP_ITERATIVE
            )
        else:
            ok, rvec, tvec = cv2.solvePnP(obj, img, cam, None, flags=cv2.SOLVEPNP_EPNP)
            if ok:
                ok, rvec, tvec = cv2.solvePnP(obj, img, cam, None, rvec, tvec, True, cv2.SOLVEPNP_ITERATIVE)
        if not ok or float(tvec.reshape(-1)[2]) <= 0:
            self._prev_rvec = self._prev_tvec = None
            raise ValueError("pnp_failed")
        self._prev_rvec, self._prev_tvec = rvec, tvec
        return rvec, tvec

    def estimate(self, bgr, pts6, cam) -> dict[str, Any]:
        """Return camera-frame gaze ray (origin mm, unit dir), head rotation, and normalized pitch/yaw."""
        import cv2

        np = self._np
        rvec, tvec = self.head_pose(pts6, cam)
        hR = cv2.Rodrigues(rvec)[0]
        fc = (hR @ self._face_model.T + tvec.reshape(3, 1)).T  # 6x3, camera mm
        center = (fc[0:4].mean(axis=0) + fc[4:6].mean(axis=0)) * 0.5
        distance = float(np.linalg.norm(center))
        forward = center / distance
        down = np.cross(forward, hR[:, 0])
        down /= np.linalg.norm(down)
        right = np.cross(down, forward)
        right /= np.linalg.norm(right)
        R = np.vstack([right, down, forward])
        cam_norm = np.array([[FOCAL_NORM, 0, ROI / 2], [0, FOCAL_NORM, ROI / 2], [0, 0, 1.0]])
        S = np.diag([1.0, 1.0, DISTANCE_NORM / distance])
        W = cam_norm @ S @ R @ np.linalg.inv(cam)
        face = cv2.warpPerspective(bgr, W, (ROI, ROI))
        pitchyaw, feat = self.infer(face)
        p, y = float(pitchyaw[0]), float(pitchyaw[1])
        v_norm = np.array([math.cos(p) * math.sin(y), math.sin(p), math.cos(p) * math.cos(y)])
        v_cam = R.T @ v_norm
        v_cam /= np.linalg.norm(v_cam)
        hR_norm = R @ hR
        return {
            "origin_mm": center,
            "dir": -v_cam,  # UniGaze vectors point target->eye; flip to eye->target
            "head_R": hR,
            "norm_pitchyaw": (p, y),
            "head_norm": (math.asin(_clamp(hR_norm[1, 2], -1.0, 1.0)), math.atan2(hR_norm[0, 2], hR_norm[2, 2])),
            "distance_mm": distance,
            "feat": feat,
            "face": face,
        }


def _main_display_mm() -> tuple[float, float]:
    """Physical size (mm) of the main display via CoreGraphics; MacBook-ish fallback."""
    if sys.platform == "darwin":
        try:
            class _CGSize(ctypes.Structure):
                _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]

            cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            cg.CGMainDisplayID.restype = ctypes.c_uint32
            cg.CGDisplayScreenSize.argtypes = [ctypes.c_uint32]
            cg.CGDisplayScreenSize.restype = _CGSize
            size = cg.CGDisplayScreenSize(cg.CGMainDisplayID())
            if size.width > 50 and size.height > 50:
                return float(size.width), float(size.height)
        except Exception:
            pass
    return 302.0, 196.0


def camera_matrix(w: int, h: int, hfov_deg: float):
    import numpy as np

    f = (w / 2.0) / math.tan(math.radians(_clamp(hfov_deg, 30.0, 140.0)) / 2.0)
    return np.array([[f, 0, w / 2.0], [0, f, h / 2.0], [0, 0, 1.0]], dtype=np.float64)


def screen_hit(origin, direction, screen_mm: tuple[float, float], cam_offset_mm: float) -> tuple[float, float]:
    """Intersect a camera-frame ray with the screen plane (z=0, camera top-centre); return (nx, ny) unclamped.

    Camera frame is OpenCV's (x image-right, y down, z out of the lens). Image-right is the
    user's left, so screen-x grows with -x.
    """
    dz = float(direction[2])
    if dz > -0.05:
        dz = -0.05
    t = -float(origin[2]) / dz
    hx = float(origin[0]) + t * float(direction[0])
    hy = float(origin[1]) + t * float(direction[1])
    sw, sh = screen_mm
    return 0.5 - hx / sw, (hy - cam_offset_mm) / sh


def _run_self_test(models_dir: Path, model: str = DEFAULT_MODEL) -> int:
    import cv2
    import mediapipe as mp
    import numpy as np

    landmarker_path, gaze_onnx_path = model_paths(models_dir, model)
    for pth in (landmarker_path, gaze_onnx_path):
        if not pth.is_file():
            print(json.dumps({"ok": False, "error": f"missing_model:{pth}"}))
            return 2

    base_opts = mp.tasks.BaseOptions(model_asset_path=str(landmarker_path))
    opts = mp.tasks.vision.FaceLandmarkerOptions(
        base_options=base_opts,
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        num_faces=1,
        output_face_blendshapes=True,
    )
    landmarker = mp.tasks.vision.FaceLandmarker.create_from_options(opts)
    try:
        mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.zeros((480, 640, 3), dtype=np.uint8))
        _ = landmarker.detect_for_video(mp_img, 1)
    finally:
        landmarker.close()

    est = UniGazeEstimator(gaze_onnx_path, gpu=False)
    face = np.full((ROI, ROI, 3), 127, dtype=np.uint8)
    est.infer(face)
    t0 = time.perf_counter()
    runs = 5
    for _ in range(runs):
        gaze, feat = est.infer(face)
    infer_ms = ((time.perf_counter() - t0) * 1000.0) / runs
    if gaze.shape != (2,) or not np.all(np.isfinite(gaze)):
        print(json.dumps({"ok": False, "error": "unexpected_onnx_outputs"}))
        return 2

    # Geometry sanity: a synthetic frontal pose must normalize without error.
    cam = camera_matrix(1280, 720, 66.0)
    rvec = np.zeros((3, 1))
    tvec = np.array([[0.0], [0.0], [600.0]])
    pts, _ = cv2.projectPoints(np.array(_FACE_MODEL_6), rvec, tvec, cam, None)
    res = est.estimate(np.zeros((720, 1280, 3), dtype=np.uint8), pts.reshape(6, 2), cam)
    print(
        json.dumps(
            {
                "ok": True,
                "engine": "unigaze",
                "model": model,
                "self_test": True,
                "providers": ["CPUExecutionProvider"],
                "infer_ms": round(infer_ms, 2),
                "feat_dim": int(feat.shape[0]),
                "distance_mm": round(float(res["distance_mm"]), 1),
                "models_dir": str(models_dir),
            }
        )
    )
    return 0


def _iris_corner_offset(
    landmarks,
    corner_a: int,
    corner_b: int,
    iris_idx: int,
    iod: float | None = None,
) -> tuple[float, float]:
    ax, ay = float(landmarks[corner_a].x), float(landmarks[corner_a].y)
    bx, by = float(landmarks[corner_b].x), float(landmarks[corner_b].y)
    ix, iy = float(landmarks[iris_idx].x), float(landmarks[iris_idx].y)
    cx = bx - ax
    cy = by - ay
    w = math.hypot(cx, cy)
    if w < 1e-5:
        return (0.0, 0.0)
    ux, uy = cx / w, cy / w
    vx, vy = -uy, ux
    mid_x = (ax + bx) * 0.5
    mid_y = (ay + by) * 0.5
    dx_eye = ix - mid_x
    dy_eye = iy - mid_y
    rel_x = (dx_eye * ux + dy_eye * uy) / (w * 0.25)
    # Use symmetric inter-ocular distance (IOD) for vertical scale to avoid yaw foreshortening
    denom_y = (float(iod) * 0.042) if (iod is not None and float(iod) > 1e-4) else (w * 0.14)
    rel_y = (dx_eye * vx + dy_eye * vy) / max(1e-5, denom_y)
    return (_clamp(rel_x, -1.5, 1.5), _clamp(rel_y, -1.5, 1.5))


def _emit(obj: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        sys.exit(0)


def _no_face_sample(ts: float) -> dict[str, Any]:
    return {
        "ts": ts,
        "detected": False,
        "engine": "unigaze",
        "gaze_x": 0.0,
        "gaze_y": 0.0,
        "nx": 0.5,
        "ny": 0.5,
        "head_yaw": 0.0,
        "head_pitch": 0.0,
        "head_roll": 0.0,
        "left_ear": 0.3,
        "right_ear": 0.3,
        "blink": False,
        "wink": None,
        "confidence": 0.0,
    }


def _open_camera(camera_arg: str):
    import cv2

    if sys.platform == "darwin":
        cap = _AVFoundationCapture(camera_arg)
        sys.stderr.write(f"panemog-eye: opening camera={cap.device_name!r} (id={cap.device_id})\n")
        sys.stderr.flush()
        return cap
    cam_idx, cam_name = _resolve_camera_index(camera_arg)
    sys.stderr.write(f"panemog-eye: opening camera[{cam_idx}]={cam_name!r}\n")
    cap = cv2.VideoCapture(cam_idx)
    if not cap.isOpened():
        raise FileNotFoundError("no_camera_found")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    cap.set(cv2.CAP_PROP_FPS, 30)
    return cap


def _run_capture_loop(args: argparse.Namespace, models_dir: Path) -> int:
    import cv2
    import mediapipe as mp

    landmarker_path, gaze_onnx_path = model_paths(models_dir, args.model)
    if not landmarker_path.is_file() or not gaze_onnx_path.is_file():
        _emit({"error": "eye_models_missing"})
        return 2

    try:
        cap = _open_camera(args.camera)
    except PermissionError:
        _emit({"error": "camera_permission_denied"})
        return 1
    except FileNotFoundError:
        _emit({"error": "no_camera_found"})
        return 1
    except Exception as exc:
        _emit({"error": f"camera_open_failed:{exc}"})
        return 1

    opts = mp.tasks.vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(landmarker_path)),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        num_faces=1,
        output_face_blendshapes=True,
        min_face_detection_confidence=0.35,
        min_face_presence_confidence=0.35,
        min_tracking_confidence=0.35,
    )
    landmarker = mp.tasks.vision.FaceLandmarker.create_from_options(opts)
    _upgrade_graph(gaze_onnx_path)
    estimator = UniGazeEstimator(gaze_onnx_path, gpu=not args.cpu_only)
    screen_mm = (
        (float(args.screen_w_mm), float(args.screen_h_mm))
        if args.screen_w_mm and args.screen_h_mm
        else _main_display_mm()
    )
    sys.stderr.write(f"panemog-eye: screen {screen_mm[0]:.0f}x{screen_mm[1]:.0f} mm, hfov {args.hfov:.0f} deg\n")

    # Light temporal smoothing on the 3D ray; panemog.pet_eye runs the real Kalman/saccade filter.
    f_ox, f_oy, f_oz = _OneEuro(1.0, 0.02), _OneEuro(1.0, 0.02), _OneEuro(0.8, 0.02)
    # Light jitter guard only: the daemon runs median + Kalman + dwell, so stacking a heavy
    # filter here adds lag. beta is per rad/s, so saccades (~5 rad/s) open it to ~19 Hz.
    f_p, f_y = _OneEuro(8.0, 3.0), _OneEuro(8.0, 3.0)

    stop_flag = [False]

    def _on_sig(_signum, _frame) -> None:
        stop_flag[0] = True

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    fps = _clamp(float(args.fps or 24.0), 2.0, 60.0)
    interval = 1.0 / fps
    max_frames = int(args.max_frames or 0)
    emitted = 0
    freeze_frames = 0
    last_good: dict[str, Any] | None = None
    last_timestamp_ms = 0
    start_mono = time.monotonic()
    no_frame_streak = 0
    cam_mat: Any = None
    last_backend = ""

    try:
        while not stop_flag[0]:
            t_loop = time.monotonic()
            ok, bgr = cap.read()
            if not ok or bgr is None:
                no_frame_streak += 1
                if no_frame_streak >= 45:
                    _emit({"error": "camera_read_failed"})
                    break
                time.sleep(0.03)
                continue
            no_frame_streak = 0
            h_img, w_img = bgr.shape[:2]
            if cam_mat is None or cam_mat[0, 2] * 2 != w_img:
                cam_mat = camera_matrix(w_img, h_img, args.hfov)
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

            now_ms = int((time.monotonic() - start_mono) * 1000.0) + 1
            if now_ms <= last_timestamp_ms:
                now_ms = last_timestamp_ms + 1
            last_timestamp_ms = now_ms
            res = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), now_ms)
            ts = round(time.time(), 4)

            if not res.face_landmarks:
                nf = _no_face_sample(ts)
                nf["boot"] = estimator.boot_info()
                _emit(nf)
                emitted += 1
            else:
                lms = res.face_landmarks[0]
                pts6 = [(float(lms[i].x) * w_img, float(lms[i].y) * h_img) for i in _MP_IDX_6]
                xs = [float(p.x) for p in lms[:468]]
                ys = [float(p.y) for p in lms[:468]]
                x_min, x_max, y_min, y_max = min(xs), max(xs), min(ys), max(ys)

                bs: dict[str, float] = {}
                if res.face_blendshapes:
                    for item in res.face_blendshapes[0]:
                        bs[str(item.category_name)] = float(item.score)
                blink_l = bs.get("eyeBlinkLeft", 0.0)
                blink_r = bs.get("eyeBlinkRight", 0.0)
                max_blink = max(blink_l, blink_r)
                is_blink = (blink_l > 0.45 and blink_r > 0.45) or max_blink > 0.62
                partial_blink = max_blink > 0.30
                wink = None
                if not is_blink:
                    if blink_l > 0.48 and blink_r < 0.25:
                        wink = "left"
                    elif blink_r > 0.48 and blink_l < 0.25:
                        wink = "right"

                if is_blink or partial_blink:
                    freeze_frames = 3
                elif freeze_frames > 0:
                    freeze_frames -= 1
                else:
                    try:
                        est = estimator.estimate(bgr, pts6, cam_mat)
                    except Exception as exc:
                        sys.stderr.write(f"panemog-eye: estimate failed: {exc!r}\n")
                        est = None
                    if est is not None:
                        # User-facing mirrored iris/blendshape cues (secondary calibration features)
                        if len(lms) >= 478:
                            iod = math.hypot(float(lms[263].x) - float(lms[33].x), float(lms[263].y) - float(lms[33].y))
                            ix1, iy1 = _iris_corner_offset(lms, 33, 133, 468, iod=iod)
                            ix2, iy2 = _iris_corner_offset(lms, 362, 263, 473, iod=iod)
                            iris = (-(ix1 + ix2) * 0.5, (iy1 + iy2) * 0.5)
                        else:
                            iris = (0.0, 0.0)
                        blend = (
                            0.5
                            * (
                                (bs.get("eyeLookInLeft", 0.0) - bs.get("eyeLookOutLeft", 0.0))
                                + (bs.get("eyeLookOutRight", 0.0) - bs.get("eyeLookInRight", 0.0))
                            ),
                            0.5
                            * (
                                (bs.get("eyeLookDownLeft", 0.0) - bs.get("eyeLookUpLeft", 0.0))
                                + (bs.get("eyeLookDownRight", 0.0) - bs.get("eyeLookUpRight", 0.0))
                            ),
                        )
                        est["iris"] = iris
                        est["blend"] = blend
                        last_good = est

                if last_good is not None:
                    t_now = time.monotonic()
                    o = last_good["origin_mm"]
                    d = last_good["dir"]
                    ox, oy, oz = f_ox.filter(o[0], t_now), f_oy.filter(o[1], t_now), f_oz.filter(o[2], t_now)
                    # Screen-facing gaze angles: yaw + = toward screen-right, pitch + = toward screen-bottom
                    g_yaw = f_y.filter(math.atan2(-float(d[0]), -float(d[2])), t_now)
                    g_pitch = f_p.filter(math.atan2(float(d[1]), math.hypot(float(d[0]), float(d[2]))), t_now)
                    dvec = (
                        -math.sin(g_yaw) * math.cos(g_pitch),
                        math.sin(g_pitch),
                        -math.cos(g_yaw) * math.cos(g_pitch),
                    )
                    nx_raw, ny_raw = screen_hit((ox, oy, oz), dvec, screen_mm, float(args.cam_offset_mm))
                    hit_x = _clamp(2.0 * nx_raw - 1.0, -1.5, 1.5)
                    hit_y = _clamp(2.0 * ny_raw - 1.0, -1.5, 1.5)
                    hR = last_good["head_R"]
                    # Head yaw/pitch (screen-facing, + right / + down) from the face model's forward axis
                    fwd = -hR[:, 2]
                    h_yaw = math.atan2(-float(fwd[0]), -float(fwd[2]))
                    h_pitch = math.atan2(float(fwd[1]), math.hypot(float(fwd[0]), float(fwd[2])))
                    h_roll = math.atan2(float(hR[1, 0]), float(hR[0, 0]))
                    iris = last_good["iris"]
                    blend = last_good["blend"]
                    raw_gx = _clamp(hit_x, -1.0, 1.0)
                    raw_gy = _clamp(-hit_y, -1.0, 1.0)
                    features = [
                        round(hit_x, 5),
                        round(hit_y, 5),
                        round(g_yaw, 5),
                        round(g_pitch, 5),
                        round(iris[0], 5),
                        round(iris[1], 5),
                        round(blend[0], 5),
                        round(blend[1], 5),
                        round(h_yaw, 5),
                        round(h_pitch, 5),
                    ]
                    sample = {
                        "ts": ts,
                        "detected": True,
                        "engine": "unigaze",
                        "backend": estimator.backend,
                        "gaze_x": round(raw_gx, 5),
                        "gaze_y": round(raw_gy, 5),
                        "nx": round(_clamp(nx_raw, 0.0, 1.0), 5),
                        "ny": round(_clamp(ny_raw, 0.0, 1.0), 5),
                        "head_yaw": round(math.degrees(h_yaw), 3),
                        "head_pitch": round(math.degrees(h_pitch), 3),
                        "head_roll": round(math.degrees(h_roll), 3),
                        "distance_mm": round(float(oz), 1),
                        "left_ear": round(0.32 * (1.0 - _clamp(blink_l, 0.0, 1.0)), 4),
                        "right_ear": round(0.32 * (1.0 - _clamp(blink_r, 0.0, 1.0)), 4),
                        "blink": bool(is_blink),
                        "wink": wink,
                        "confidence": 0.98,
                        "face_box": [round(x_min, 4), round(y_min, 4), round(x_max - x_min, 4), round(y_max - y_min, 4)],
                        "features": features,
                    }
                    if estimator.backend != last_backend:
                        last_backend = estimator.backend
                        sample["backend_changed"] = True
                    sample["boot"] = estimator.boot_info()
                    _emit(sample)
                else:
                    nf = _no_face_sample(ts)
                    nf["boot"] = estimator.boot_info()
                    _emit(nf)
                emitted += 1

            if max_frames > 0 and emitted >= max_frames:
                break
            elapsed = time.monotonic() - t_loop
            if elapsed < interval:
                time.sleep(interval - elapsed)
    finally:
        try:
            landmarker.close()
        except Exception:
            pass
        try:
            cap.release()
        except Exception:
            pass
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="panemog-eye")
    p.add_argument("--fps", type=float, default=24.0)
    p.add_argument("--camera", default="")
    p.add_argument("--models-dir", default=None)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--hfov", type=float, default=66.0, help="camera horizontal field of view (deg)")
    p.add_argument("--screen-w-mm", type=float, default=0.0)
    p.add_argument("--screen-h-mm", type=float, default=0.0)
    p.add_argument("--cam-offset-mm", type=float, default=8.0, help="camera height above the screen's top edge")
    p.add_argument("--cpu-only", action="store_true")
    p.add_argument("--list-cameras", action="store_true")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--max-frames", type=int, default=0)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list_cameras:
        print(json.dumps(_list_cameras()))
        return 0
    models_dir = Path(args.models_dir).expanduser() if args.models_dir else _default_models_dir()
    if args.self_test:
        return _run_self_test(models_dir, args.model)
    return _run_capture_loop(args, models_dir)


if __name__ == "__main__":
    raise SystemExit(main())
