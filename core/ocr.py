"""RapidOCR + PP-OCRv6 text recognition backend.

Small models are user-replaceable files under the application ``ocr_models``
directory. CPU is the mandatory fallback; DirectML is optional acceleration.
"""
from __future__ import annotations

import gc
import hashlib
import importlib.util
import multiprocessing
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from config import OCR_MODELS_DIR
from .ocr_hardware import (
    cpu_capacity,
    cpu_load_percent,
    directml_available,
    hardware_profile,
    onnx_providers,
    recommended_threads,
    windows_build,
)


class OcrUnavailableError(RuntimeError):
    """当前环境缺少 OCR 引擎或模型。"""


class OcrRecognitionError(RuntimeError):
    """OCR 运行失败。"""


class OcrBusyError(OcrRecognitionError):
    """OCR 任务队列已满，避免任务无限堆积。"""


@dataclass
class OcrLine:
    text: str
    x: int
    y: int
    w: int
    h: int
    score: float = 0.0


@dataclass
class OcrResult:
    text: str
    lines: list[OcrLine] = field(default_factory=list)
    language_tag: str = "zh-Hans-CN/en"
    elapsed_ms: float = 0.0


BACKEND_VERSION = "RapidOCR 3.10.0 + PP-OCRv6"
MEDIUM_MODEL_URL = (
    "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
    "onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx?utm_source=chatgpt.com"
)
OFFICIAL_MODELS_URL = (
    "https://www.modelscope.cn/collections/PaddlePaddle/PP-OCRv6"
    "?utm_source=chatgpt.com"
)
MODEL_SPECS = {
    "det_small": {
        "file": "PP-OCRv6_det_small.onnx",
        "size": 9929594,
        "sha256": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
        "label": "PP-OCRv6 Small 检测",
        "required": True,
    },
    "rec_small": {
        "file": "PP-OCRv6_rec_small.onnx",
        "size": 21234383,
        "sha256": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
        "label": "PP-OCRv6 Small 识别",
        "required": True,
    },
    "rec_medium": {
        "file": "PP-OCRv6_rec_medium.onnx",
        "size": 76629984,
        "sha256": "eef444829dbbe18d7fea59a3f6eb75647518d2b3a9568d27c92e42940204894b",
        "label": "PP-OCRv6 Medium 识别",
        "required": False,
    },
}

_MODEL_SIZE = "small"
_THREAD_MODE = "auto"
_MANUAL_THREADS = 0
_ACCELERATION_MODE = "auto"
_MANUAL_BACKEND = "cpu"

_ENGINE = None
_ENGINE_KEY: tuple | None = None
_ACTIVE_BACKEND = "cpu"
_ACTIVE_THREADS = 0
_AUTO_BACKEND = ""
_AUTO_REASON = ""
_LAST_ERROR = ""
_FORCED_CPU = False

_ENGINE_LOCK = threading.RLock()
_OCR_LOCK = threading.Lock()
_OCR_ADMISSION = threading.BoundedSemaphore(2)
_TUNING_LOCK = threading.Lock()
_TUNING_STARTED = False
_VERIFIED: set[str] = set()

OCR_START_TIMEOUT_S = 30.0
OCR_TASK_TIMEOUT_S = 15.0
OCR_MAX_ATTEMPTS = 2
_WORKER_PROC = None
_WORKER_CONN = None
_WORKER_INFO: dict = {}
_WORKER_LOCK = threading.RLock()

_LOAD_TIER = 1
_LOAD_TIER_SINCE = time.monotonic()
_LAST_LOAD_ADJUST = 0.0


def normalize_model_size(value: str | None) -> str:
    return "medium" if str(value or "").strip().lower() == "medium" else "small"


def normalize_backend(value: str | None) -> str:
    return "directml" if str(value or "").strip().lower() in ("directml", "dml") else "cpu"


def normalize_thread_mode(value: str | None) -> str:
    return "manual" if str(value or "").strip().lower() == "manual" else "auto"


def normalize_acceleration_mode(value: str | None) -> str:
    return "manual" if str(value or "").strip().lower() == "manual" else "auto"


def _spec_path(key: str) -> Path:
    return Path(OCR_MODELS_DIR) / str(MODEL_SPECS[key]["file"])


def _verify_spec(key: str, strict: bool = True,
                 allow_custom: bool = False) -> tuple[bool, str]:
    spec = MODEL_SPECS[key]
    path = _spec_path(key)
    if not path.is_file():
        return False, "缺少模型：%s" % path
    try:
        actual_size = path.stat().st_size
    except Exception as exc:
        return False, "无法读取模型 %s：%s" % (path.name, exc)
    if actual_size != int(spec["size"]):
        if allow_custom:
            return True, "自定义模型大小不同：%s" % path.name
        return False, "模型大小不一致：%s" % path.name
    if key in _VERIFIED and not strict:
        return True, ""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    except Exception as exc:
        return False, "无法读取模型 %s：%s" % (path.name, exc)
    actual = digest.hexdigest()
    if actual.lower() != str(spec["sha256"]).lower():
        if allow_custom:
            return True, "检测到自定义模型：%s" % path.name
        return False, "模型校验失败：%s" % path.name
    _VERIFIED.add(key)
    return True, ""


def verify_models(model_size: str | None = None) -> dict:
    size = normalize_model_size(model_size or _MODEL_SIZE)
    keys = ("det_small", "rec_medium" if size == "medium" else "rec_small")
    errors = {}
    for key in keys:
        ok, error = _verify_spec(key, strict=True)
        if not ok:
            errors[key] = error
    return {
        "ok": not errors,
        "errors": errors,
        "model_size": size,
        "models": {key: MODEL_SPECS[key] for key in keys},
    }


def model_directory() -> Path:
    return Path(OCR_MODELS_DIR).resolve()


def available_backends() -> list[str]:
    backends = ["cpu"]
    if directml_available():
        backends.append("directml")
    return backends


def configure_model_size(value: str | None) -> str:
    global _MODEL_SIZE, _AUTO_BACKEND, _AUTO_REASON, _FORCED_CPU, _LAST_ERROR
    size = normalize_model_size(value)
    with _ENGINE_LOCK:
        if size != _MODEL_SIZE:
            _MODEL_SIZE = size
            _AUTO_BACKEND = ""
            _AUTO_REASON = ""
            _FORCED_CPU = False
            _LAST_ERROR = ""
            _invalidate_engine_locked()
    _stop_worker()
    return size


def configure_runtime(thread_mode: str | None = None,
                      manual_threads: int | None = None,
                      acceleration_mode: str | None = None,
                      manual_backend: str | None = None) -> dict:
    global _THREAD_MODE, _MANUAL_THREADS, _ACCELERATION_MODE, _MANUAL_BACKEND
    global _FORCED_CPU, _LAST_ERROR, _AUTO_REASON
    with _ENGINE_LOCK:
        next_thread_mode = normalize_thread_mode(
            _THREAD_MODE if thread_mode is None else thread_mode)
        profile = cpu_capacity()
        next_threads = int(manual_threads if manual_threads is not None else _MANUAL_THREADS)
        if next_threads <= 0:
            next_threads = int(profile.get("recommended_threads") or 4)
        next_threads = max(1, min(next_threads, int(profile.get("logical_threads") or next_threads)))
        next_accel_mode = normalize_acceleration_mode(
            _ACCELERATION_MODE if acceleration_mode is None else acceleration_mode)
        next_backend = normalize_backend(
            _MANUAL_BACKEND if manual_backend is None else manual_backend)
        changed = (next_thread_mode != _THREAD_MODE or
                   next_threads != _MANUAL_THREADS or
                   next_accel_mode != _ACCELERATION_MODE or
                   next_backend != _MANUAL_BACKEND)
        _THREAD_MODE = next_thread_mode
        _MANUAL_THREADS = next_threads
        _ACCELERATION_MODE = next_accel_mode
        _MANUAL_BACKEND = next_backend
        if changed:
            _FORCED_CPU = False
            _LAST_ERROR = ""
            _AUTO_REASON = ""
            _invalidate_engine_locked()
    _stop_worker()
    return runtime_settings()


def runtime_settings() -> dict:
    return {
        "model_size": _MODEL_SIZE,
        "thread_mode": _THREAD_MODE,
        "manual_threads": _MANUAL_THREADS,
        "acceleration_mode": _ACCELERATION_MODE,
        "manual_backend": _MANUAL_BACKEND,
        "available_backends": available_backends(),
        "model_directory": str(model_directory()),
    }


def current_model_size() -> str:
    return _MODEL_SIZE


def _load_tier_for(load: float) -> int:
    if load >= 80.0:
        return 2
    if load <= 50.0:
        return 0
    return 1


def _thread_count_for_tier(tier: int) -> int:
    profile = cpu_capacity()
    logical = int(profile.get("logical_threads") or 4)
    physical = int(profile.get("physical_cores") or logical)
    base = recommended_threads(logical, physical)
    if tier >= 2:
        return max(2, int(round(base * 0.60)))
    if tier == 1 and float(profile.get("cpu_load_percent") or 0.0) >= 65.0:
        return max(2, int(round(base * 0.80)))
    return base


def _thread_count() -> int:
    profile = cpu_capacity()
    logical = int(profile.get("logical_threads") or 4)
    if _THREAD_MODE == "manual":
        return max(1, min(_MANUAL_THREADS, logical))
    return min(logical, _thread_count_for_tier(_LOAD_TIER))


def _invalidate_engine_locked() -> None:
    global _ENGINE, _ENGINE_KEY, _ACTIVE_THREADS
    _ENGINE = None
    _ENGINE_KEY = None
    _ACTIVE_THREADS = 0


def _build_engine(model_size: str, backend: str, threads: int):
    try:
        from rapidocr import RapidOCR
        from rapidocr.utils.typings import EngineType, ModelType, OCRVersion
    except Exception as exc:
        raise OcrUnavailableError("RapidOCR 组件不可用：%s" % exc) from exc

    det_path = _spec_path("det_small")
    rec_key = "rec_medium" if model_size == "medium" else "rec_small"
    rec_path = _spec_path(rec_key)
    warnings = []
    for key in ("det_small", rec_key):
        ok, message = _verify_spec(key, strict=False, allow_custom=True)
        if not ok:
            raise OcrUnavailableError(message)
        if message:
            warnings.append(message)

    params = {
        "Global.use_cls": False,
        "Global.log_level": "warning",
        "EngineConfig.onnxruntime.intra_op_num_threads": int(threads),
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Det.ocr_version": OCRVersion.PPOCRV6,
        "Det.model_type": ModelType.SMALL,
        "Det.model_path": str(det_path),
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Rec.ocr_version": OCRVersion.PPOCRV6,
        "Rec.model_type": ModelType.MEDIUM if model_size == "medium" else ModelType.SMALL,
        "Rec.model_path": str(rec_path),
    }
    if backend == "directml":
        params["EngineConfig.onnxruntime.use_dml"] = True
    engine = RapidOCR(params=params)
    return engine, warnings


def _engine_providers(engine) -> dict:
    engine._load_det_model()
    engine._load_rec_model()
    providers = {}
    for name, obj in (("det", engine.text_det), ("rec", engine.text_rec)):
        try:
            providers[name] = list(obj.session.session.get_providers())
        except Exception as exc:
            providers[name] = ["ERROR: %s" % exc]
    return providers


def _ensure_backend_active(engine, backend: str) -> dict:
    providers = _engine_providers(engine)
    if backend == "directml":
        for name, chain in providers.items():
            if not chain or chain[0] != "DmlExecutionProvider":
                raise OcrUnavailableError(
                    "DirectML 未实际启用（%s: %s）" % (name, ", ".join(chain)))
    else:
        for name, chain in providers.items():
            if not chain or "CPUExecutionProvider" not in chain:
                raise OcrUnavailableError(
                    "CPUExecutionProvider 不可用（%s: %s）" % (name, ", ".join(chain)))
    return providers


def _benchmark_image() -> np.ndarray:
    image = np.full((150, 520, 3), 245, dtype=np.uint8)
    cv2.putText(image, "WIZFLOW OCR TEST 12345", (18, 62),
                cv2.FONT_HERSHEY_SIMPLEX, 1.15, (20, 20, 20), 2, cv2.LINE_AA)
    cv2.putText(image, "PP-OCRv6 CPU DirectML", (18, 112),
                cv2.FONT_HERSHEY_SIMPLEX, 0.85, (45, 45, 45), 2, cv2.LINE_AA)
    return image


def _benchmark_engine(engine) -> float:
    image = _benchmark_image()
    engine(image)
    samples = []
    for _ in range(2):
        started = time.perf_counter()
        engine(image)
        samples.append((time.perf_counter() - started) * 1000.0)
    return float(np.median(samples))


def _select_auto_engine(threads: int):
    global _AUTO_BACKEND, _AUTO_REASON, _LAST_ERROR
    cpu_engine, cpu_warnings = _build_engine(_MODEL_SIZE, "cpu", threads)
    _ensure_backend_active(cpu_engine, "cpu")
    cpu_ms = _benchmark_engine(cpu_engine)
    del cpu_engine
    gc.collect()

    if not directml_available() or _FORCED_CPU:
        engine, warnings = _build_engine(_MODEL_SIZE, "cpu", threads)
        providers = _ensure_backend_active(engine, "cpu")
        _AUTO_BACKEND = "cpu"
        _AUTO_REASON = "CPUExecutionProvider；DirectML 不可用或已回退"
        return engine, providers, "cpu", cpu_warnings + warnings

    dml_engine = None
    try:
        dml_engine, dml_warnings = _build_engine(_MODEL_SIZE, "directml", threads)
        dml_providers = _ensure_backend_active(dml_engine, "directml")
        dml_ms = _benchmark_engine(dml_engine)
        if dml_ms <= cpu_ms * 0.90:
            _AUTO_BACKEND = "directml"
            _AUTO_REASON = "DirectML %.0fms，CPU %.0fms" % (dml_ms, cpu_ms)
            return dml_engine, dml_providers, "directml", cpu_warnings + dml_warnings
        _AUTO_BACKEND = "cpu"
        _AUTO_REASON = "CPU 更快或收益不足：DirectML %.0fms，CPU %.0fms" % (dml_ms, cpu_ms)
        dml_engine = None
        gc.collect()
    except Exception as exc:
        _LAST_ERROR = "DirectML 初始化失败，已回退 CPU：%s" % exc
        _AUTO_BACKEND = "cpu"
        _AUTO_REASON = _LAST_ERROR
        dml_engine = None
        gc.collect()

    engine, warnings = _build_engine(_MODEL_SIZE, "cpu", threads)
    providers = _ensure_backend_active(engine, "cpu")
    return engine, providers, "cpu", cpu_warnings + warnings


def _mark_engine(engine, key: tuple, backend: str, threads: int) -> None:
    global _ENGINE, _ENGINE_KEY, _ACTIVE_BACKEND, _ACTIVE_THREADS
    _ENGINE = engine
    _ENGINE_KEY = key
    _ACTIVE_BACKEND = backend
    _ACTIVE_THREADS = threads


def _get_engine():
    global _FORCED_CPU, _LAST_ERROR
    with _ENGINE_LOCK:
        threads = _thread_count()
        if _THREAD_MODE == "manual":
            backend = _MANUAL_BACKEND if not _FORCED_CPU else "cpu"
        else:
            backend = _AUTO_BACKEND if _AUTO_BACKEND and not _FORCED_CPU else ""
        key = (_MODEL_SIZE, backend or "auto:" + ("cpu" if _FORCED_CPU else "pending"), threads)
        if _ENGINE is not None and _ENGINE_KEY == key:
            return _ENGINE

        if _THREAD_MODE == "auto" and not backend:
            engine, providers, chosen, warnings = _select_auto_engine(threads)
            backend = chosen
            key = (_MODEL_SIZE, backend, threads)
            _mark_engine(engine, key, backend, threads)
            if warnings:
                for message in warnings:
                    try:
                        from core.log import log
                        log("OCR 模型：" + message, "WARN")
                    except Exception:
                        pass
            return engine

        try:
            engine, warnings = _build_engine(_MODEL_SIZE, backend, threads)
            _ensure_backend_active(engine, backend)
        except Exception as exc:
            if backend == "directml":
                _LAST_ERROR = "DirectML 启动失败，已回退 CPU：%s" % exc
                _FORCED_CPU = True
                backend = "cpu"
                key = (_MODEL_SIZE, backend, threads)
                engine, warnings = _build_engine(_MODEL_SIZE, backend, threads)
                _ensure_backend_active(engine, backend)
            else:
                raise OcrRecognitionError("OCR 引擎初始化失败：%s" % exc) from exc

        _mark_engine(engine, key, backend, threads)
        for message in warnings:
            try:
                from core.log import log
                log("OCR 模型：" + message, "WARN")
            except Exception:
                pass
        return engine


def _force_cpu_fallback(reason: str) -> None:
    global _FORCED_CPU, _LAST_ERROR, _AUTO_BACKEND, _AUTO_REASON
    with _ENGINE_LOCK:
        _FORCED_CPU = True
        _LAST_ERROR = reason
        if _ACCELERATION_MODE == "auto":
            _AUTO_BACKEND = "cpu"
            _AUTO_REASON = reason
        _invalidate_engine_locked()


def _update_load_policy(pre_load: float) -> None:
    global _LOAD_TIER, _LOAD_TIER_SINCE, _LAST_LOAD_ADJUST
    if _THREAD_MODE != "auto" or _FORCED_CPU:
        return
    now = time.monotonic()
    target = _load_tier_for(pre_load)
    if target == _LOAD_TIER:
        _LOAD_TIER_SINCE = now
        return
    hold_seconds = 30.0 if target == 2 else 60.0
    if now - _LOAD_TIER_SINCE < hold_seconds:
        return
    if now - _LAST_LOAD_ADJUST < 180.0:
        return
    _LOAD_TIER = target
    _LOAD_TIER_SINCE = now
    _LAST_LOAD_ADJUST = now
    with _ENGINE_LOCK:
        _invalidate_engine_locked()


def _merge_split_chinese_marks(lines: list[OcrLine]) -> list[OcrLine]:
    """Merge a tiny adjacent OCR box such as ■/囗 into the previous text line."""
    merged: list[OcrLine] = []
    for line in lines:
        text = line.text.strip()
        if text in ("■", "囗", "口") and merged:
            prev = merged[-1]
            prev_right = prev.x + prev.w
            vertical = max(0, min(prev.y + prev.h, line.y + line.h) - max(prev.y, line.y))
            gap = line.x - prev_right
            if gap <= 6 and vertical >= min(prev.h, line.h) * 0.45:
                if not prev.text.endswith("口"):
                    prev.text += "口"
                left = min(prev.x, line.x)
                top = min(prev.y, line.y)
                right = max(prev.x + prev.w, line.x + line.w)
                bottom = max(prev.y + prev.h, line.y + line.h)
                prev.x, prev.y = int(left), int(top)
                prev.w, prev.h = int(max(1, right - left)), int(max(1, bottom - top))
                prev.score = max(float(prev.score), float(line.score))
                continue
        merged.append(line)
    return merged


def _run_inference(frame: np.ndarray):
    try:
        engine = _get_engine()
        output = engine(frame)
        if _ACTIVE_BACKEND == "directml":
            _ensure_backend_active(engine, "directml")
        return output
    except Exception as exc:
        if _ACTIVE_BACKEND == "directml":
            _force_cpu_fallback("DirectML 运行失败，已回退 CPU：%s" % exc)
            engine = _get_engine()
            return engine(frame)
        if isinstance(exc, (OcrUnavailableError, OcrRecognitionError)):
            raise
        raise OcrRecognitionError("RapidOCR 识别失败：%s" % exc) from exc


def _recognize_local(frame_bgr: np.ndarray, text_hint: str = "") -> dict:
    if frame_bgr is None or frame_bgr.size == 0:
        raise OcrRecognitionError("OCR 输入画面为空")
    if frame_bgr.ndim == 2:
        frame = cv2.cvtColor(frame_bgr, cv2.COLOR_GRAY2BGR)
    elif frame_bgr.shape[2] == 4:
        frame = cv2.cvtColor(frame_bgr, cv2.COLOR_BGRA2BGR)
    else:
        frame = frame_bgr

    pre_load = cpu_load_percent()
    started = time.perf_counter()
    with _OCR_LOCK:
        output = _run_inference(frame)

    elapsed_ms = float(getattr(output, "elapse", 0.0) or 0.0) * 1000.0
    if elapsed_ms <= 0:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    texts = list(getattr(output, "txts", None) or [])
    scores = list(getattr(output, "scores", None) or [])
    boxes = getattr(output, "boxes", None)
    lines = []
    for i, text in enumerate(texts):
        value = str(text or "").strip()
        if not value:
            continue
        x = y = w = h = 0
        if boxes is not None and i < len(boxes):
            try:
                pts = np.asarray(boxes[i], dtype=float).reshape(-1, 2)
                x = int(max(0, np.floor(pts[:, 0].min())))
                y = int(max(0, np.floor(pts[:, 1].min())))
                w = int(max(1, np.ceil(pts[:, 0].max()) - x))
                h = int(max(1, np.ceil(pts[:, 1].max()) - y))
            except Exception:
                pass
        score = float(scores[i]) if i < len(scores) else 0.0
        lines.append(OcrLine(value, x, y, w, h, score))
    lines = _merge_split_chinese_marks(lines)
    _update_load_policy(pre_load)
    return {
        "text": "\n".join(line.text for line in lines),
        "lines": [
            {"text": line.text, "x": line.x, "y": line.y,
             "w": line.w, "h": line.h, "score": line.score}
            for line in lines
        ],
        "language_tag": "zh-Hans-CN/en",
        "elapsed_ms": elapsed_ms,
    }


def _worker_main(conn, settings: dict) -> None:
    global _FORCED_CPU
    try:
        configure_model_size(settings.get("model_size", "small"))
        configure_runtime(
            settings.get("thread_mode", "auto"),
            settings.get("manual_threads", 0),
            settings.get("acceleration_mode", "auto"),
            settings.get("manual_backend", "cpu"),
        )
        _FORCED_CPU = bool(settings.get("force_cpu", False))
        engine = _get_engine()
        providers = _engine_providers(engine)
        conn.send(("ready", {
            "kind": "ok",
            "backend": _ACTIVE_BACKEND,
            "threads": _ACTIVE_THREADS,
            "auto_backend": _AUTO_BACKEND,
            "auto_reason": _AUTO_REASON,
            "error": _LAST_ERROR,
            "providers": providers,
            "pid": multiprocessing.current_process().pid,
        }))
        while True:
            command = conn.recv()
            if command[0] == "stop":
                break
            if command[0] != "recognize":
                continue
            try:
                payload = _recognize_local(command[1])
                conn.send(("ok", payload))
            except OcrUnavailableError as exc:
                conn.send(("fatal", str(exc)))
            except BaseException as exc:
                conn.send(("error", str(exc)))
    except OcrUnavailableError as exc:
        try:
            conn.send(("fatal", str(exc)))
        except Exception:
            pass
    except BaseException as exc:
        try:
            conn.send(("error", "OCR 子进程启动失败：%s" % exc))
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _stop_worker() -> None:
    global _WORKER_PROC, _WORKER_CONN, _WORKER_INFO
    proc = _WORKER_PROC
    conn = _WORKER_CONN
    _WORKER_PROC = None
    _WORKER_CONN = None
    _WORKER_INFO = {}
    if conn is not None:
        try:
            conn.send(("stop",))
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
    if proc is not None:
        try:
            proc.join(timeout=1.0)
        except Exception:
            pass
        if proc.is_alive():
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.join(timeout=2.0)
            except Exception:
                pass


def _start_worker(force_cpu: bool = False) -> dict:
    global _WORKER_PROC, _WORKER_CONN, _WORKER_INFO
    with _WORKER_LOCK:
        proc = _WORKER_PROC
        if proc is not None and proc.is_alive() and _WORKER_CONN is not None:
            return dict(_WORKER_INFO)
        _stop_worker()
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        settings = runtime_settings()
        settings["force_cpu"] = bool(force_cpu or _FORCED_CPU)
        worker = ctx.Process(target=_worker_main, args=(child_conn, settings),
                             name="wizflow-ocr-worker", daemon=True)
        worker.start()
        child_conn.close()
        _WORKER_PROC = worker
        _WORKER_CONN = parent_conn
        if not parent_conn.poll(OCR_START_TIMEOUT_S):
            _stop_worker()
            raise OcrRecognitionError(
                "OCR 初始化超过 %.0f 秒，已终止子进程" % OCR_START_TIMEOUT_S)
        try:
            kind, payload = parent_conn.recv()
        except Exception as exc:
            _stop_worker()
            raise OcrRecognitionError("OCR 子进程初始化失败：%s" % exc) from exc
        if kind != "ready":
            _stop_worker()
            raise OcrUnavailableError(str(payload))
        _WORKER_INFO = dict(payload)
        return dict(_WORKER_INFO)


def _request_worker(frame: np.ndarray) -> dict:
    global _FORCED_CPU, _LAST_ERROR, _AUTO_BACKEND, _AUTO_REASON, _WORKER_INFO
    last_error = ""
    for attempt in range(OCR_MAX_ATTEMPTS):
        force_cpu = bool(_FORCED_CPU or (attempt > 0 and _WORKER_INFO.get("backend") != "cpu"))
        try:
            info = _start_worker(force_cpu=force_cpu)
            with _WORKER_LOCK:
                if _WORKER_CONN is None:
                    raise OcrRecognitionError("OCR 子进程不可用")
                _WORKER_CONN.send(("recognize", frame))
                deadline = time.monotonic() + OCR_TASK_TIMEOUT_S
                while time.monotonic() < deadline:
                    if _WORKER_CONN.poll(min(0.1, max(0.01, deadline - time.monotonic()))):
                        kind, payload = _WORKER_CONN.recv()
                        if kind == "ok":
                            _WORKER_INFO = dict(info)
                            return payload
                        if kind == "fatal":
                            raise OcrUnavailableError(str(payload))
                        last_error = str(payload)
                        break
                else:
                    raise TimeoutError("OCR 单次识别超过 %.0f 秒" % OCR_TASK_TIMEOUT_S)
        except OcrUnavailableError:
            _stop_worker()
            raise
        except BaseException as exc:
            last_error = str(exc)
            _LAST_ERROR = "OCR 识别失败，已终止子进程：%s" % exc
            if attempt + 1 < OCR_MAX_ATTEMPTS:
                if _WORKER_INFO.get("backend") != "cpu" or "DirectML" in last_error:
                    _FORCED_CPU = True
                    _AUTO_BACKEND = "cpu"
                    _AUTO_REASON = _LAST_ERROR
                _stop_worker()
                continue
            _stop_worker()
            break
    raise OcrRecognitionError(
        "OCR 连续 %d 次未完成，已停止并终止子进程。最后错误：%s" %
        (OCR_MAX_ATTEMPTS, last_error or "未知错误"))


def _result_from_payload(payload: dict) -> OcrResult:
    lines = [
        OcrLine(str(item.get("text", "")), int(item.get("x", 0)), int(item.get("y", 0)),
                int(item.get("w", 0)), int(item.get("h", 0)), float(item.get("score", 0.0)))
        for item in (payload.get("lines") or [])
    ]
    return OcrResult(str(payload.get("text", "")), lines,
                     str(payload.get("language_tag", "zh-Hans-CN/en")),
                     float(payload.get("elapsed_ms", 0.0)))


def recognize(frame_bgr: np.ndarray, text_hint: str = "") -> OcrResult:
    if frame_bgr is None or frame_bgr.size == 0:
        raise OcrRecognitionError("OCR 输入画面为空")
    if frame_bgr.ndim == 2:
        frame = cv2.cvtColor(frame_bgr, cv2.COLOR_GRAY2BGR)
    elif frame_bgr.shape[2] == 4:
        frame = cv2.cvtColor(frame_bgr, cv2.COLOR_BGRA2BGR)
    else:
        frame = frame_bgr
    if not _OCR_ADMISSION.acquire(timeout=0.25):
        raise OcrBusyError("OCR 正在处理其他任务，本帧已跳过")
    try:
        return _result_from_payload(_request_worker(frame))
    finally:
        _OCR_ADMISSION.release()


def status() -> dict:
    missing = []
    if importlib.util.find_spec("rapidocr") is None:
        missing.append("rapidocr")
    if importlib.util.find_spec("onnxruntime") is None:
        missing.append("onnxruntime")
    rec_key = "rec_medium" if _MODEL_SIZE == "medium" else "rec_small"
    selected_models = ("det_small", rec_key)
    model_errors = []
    for key in selected_models:
        path = _spec_path(key)
        if not path.is_file():
            model_errors.append("缺少 %s" % path)
    error = ""
    if missing:
        error = "缺少组件：" + "、".join(missing)
    elif model_errors:
        error = "；".join(model_errors)

    profile = hardware_profile()
    rec_label = MODEL_SPECS[rec_key]["label"]
    if _THREAD_MODE == "manual":
        requested_backend = _MANUAL_BACKEND
    else:
        requested_backend = _WORKER_INFO.get("auto_backend") or _AUTO_BACKEND or "auto"
    worker_backend = str(_WORKER_INFO.get("backend") or _AUTO_BACKEND or "cpu")
    worker_threads = int(_WORKER_INFO.get("threads") or 0)
    return {
        "available": not error,
        "languages": ["zh-Hans-CN", "en"],
        "error": error,
        "backend": BACKEND_VERSION,
        "engine": worker_backend,
        "requested_backend": requested_backend,
        "effective_backend": worker_backend,
        "thread_mode": _THREAD_MODE,
        "manual_threads": _MANUAL_THREADS,
        "effective_threads": worker_threads or _thread_count(),
        "auto_backend": _WORKER_INFO.get("auto_backend") or _AUTO_BACKEND,
        "auto_reason": _WORKER_INFO.get("auto_reason") or _AUTO_REASON,
        "fallback_reason": _WORKER_INFO.get("error") or _LAST_ERROR,
        "worker_running": bool(_WORKER_PROC is not None and _WORKER_PROC.is_alive()),
        "worker_pid": int(_WORKER_INFO.get("pid") or 0),
        "ocr_timeout_seconds": OCR_TASK_TIMEOUT_S,
        "ocr_max_attempts": OCR_MAX_ATTEMPTS,
        "model_size": _MODEL_SIZE,
        "models": {
            "detector": MODEL_SPECS["det_small"]["label"],
            "recognizer": rec_label,
        },
        "model_directory": str(model_directory()),
        "available_backends": available_backends(),
        "hardware": profile,
        "onnx_providers": onnx_providers(),
        "windows_build": windows_build(),
        "optional_medium_present": _spec_path("rec_medium").is_file(),
    }


def warm_up_async() -> threading.Thread:
    def work():
        try:
            _start_worker()
        except Exception as exc:
            try:
                from core.log import log
                log("OCR 后台预热失败：%s" % exc, "WARN")
            except Exception:
                pass

    thread = threading.Thread(target=work, name="wizflow-ocr-warmup", daemon=True)
    thread.start()
    return thread
