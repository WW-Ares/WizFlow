"""屏幕抓取 + 图标模板匹配。

坐标一律是虚拟屏幕绝对坐标（物理像素）。
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

import cv2
import mss
import numpy as np

from config import ICONS_DIR, ROOT
from .winapi import virtual_screen_rect

_tls = threading.local()


def _sct() -> "mss.mss":
    s = getattr(_tls, "sct", None)
    if s is None:
        s = mss.mss()
        _tls.sct = s
    return s


def grab(rect) -> np.ndarray:
    """抓取 (x, y, w, h)，返回 BGR ndarray。"""
    x, y, w, h = [int(v) for v in rect]
    if w <= 0 or h <= 0:
        raise ValueError("抓取区域宽高必须大于 0")
    mon = {"left": x, "top": y, "width": w, "height": h}
    raw = _sct().grab(mon)
    arr = np.asarray(raw, dtype=np.uint8)
    return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)


def grab_full() -> np.ndarray:
    return grab(virtual_screen_rect())


def save_png(img: np.ndarray, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("PNG 编码失败")
    buf.tofile(str(path))


def load_image(path: str | Path) -> np.ndarray | None:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def resolve_image_path(name: str | Path, base_dirs=()) -> str:
    """把规则里的图片路径解析成实际存在的路径。

    支持绝对路径、脚本目录、程序根目录和图标目录；找不到时返回原值，
    由调用方决定是否视为无效模板。
    """
    raw = str(name or "")
    if not raw:
        return ""
    p = Path(raw)
    if p.is_absolute():
        return str(p)
    for base in base_dirs or ():
        if not base:
            continue
        cand = Path(base) / p
        if cand.exists():
            return str(cand)
    for base in (ROOT, ICONS_DIR):
        cand = Path(base) / p
        if cand.exists():
            return str(cand)
    # 兼容只保存文件名的旧规则
    cand = ICONS_DIR / p.name
    if cand.exists():
        return str(cand)
    return raw


def to_ctk_image(img: np.ndarray):
    """BGR -> PIL Image（供 CustomTkinter 显示）。"""
    from PIL import Image

    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    pil = Image.fromarray(rgb)
    return pil


@dataclass
class MatchResult:
    score: float = 0.0
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    scale: float = 1.0
    error: str = ""
    ocr_text: str = ""
    elapsed_ms: float = 0.0
    language: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h


class TemplateMatcher:
    """带缩放的灰度模板匹配。模板很小、区域不大时速度足够。"""

    _LOCAL_MARGIN = 16
    _FULL_SCAN_INTERVAL = 3.0
    _MAX_TEMPLATES = 128
    _MAX_SCALED = 1600
    _MAX_PATH_KEYS = 512
    _MAX_GRAY_FRAMES = 8
    _MAX_RESULTS = 256

    def __init__(self) -> None:
        self._cache: OrderedDict[str, tuple[float, np.ndarray]] = OrderedDict()
        self._scaled_cache: OrderedDict[tuple[str, float, float],
                                        tuple[np.ndarray, float, bool]] = OrderedDict()
        self._template_version: dict[str, float] = {}
        self._resolved_paths: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()
        self._hits: OrderedDict[tuple[str, float],
                                tuple[int, int, int, int, float]] = OrderedDict()
        self._last_hit_scale: OrderedDict[str, float] = OrderedDict()
        self._last_full_scan: OrderedDict[str, float] = OrderedDict()
        self._scale_cursor: OrderedDict[str, int] = OrderedDict()
        self._hit_frame_shape: dict[str, tuple[int, int]] = {}
        self._frame_base = None
        self._gray_cache: OrderedDict[tuple[int, tuple[int, ...], tuple[int, ...]],
                                      np.ndarray] = OrderedDict()
        self._digest_cache: OrderedDict[tuple[int, tuple[int, ...], tuple[int, ...]],
                                        bytes] = OrderedDict()
        self._same_frame_results: OrderedDict[tuple, MatchResult] = OrderedDict()
        self._hit_results: OrderedDict[tuple, MatchResult] = OrderedDict()

    def _template(self, path: str) -> np.ndarray | None:
        p = Path(path)
        if not p.exists():
            return None
        mtime = p.stat().st_mtime
        key = str(p) if p.is_absolute() else str(p.resolve())
        stale = False
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] == mtime:
                self._cache.move_to_end(key)
                self._template_version[key] = mtime
                return hit[1]
            stale = hit is not None and hit[0] != mtime
        img = load_image(p)
        if img is None:
            return None
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        with self._lock:
            if stale:
                self._purge_template_locked(key)
            self._cache[key] = (mtime, gray)
            self._cache.move_to_end(key)
            self._template_version[key] = mtime
            while len(self._cache) > self._MAX_TEMPLATES:
                old_key, _ = self._cache.popitem(last=False)
                self._purge_template_locked(old_key)
        return gray

    def _purge_template_locked(self, key: str) -> None:
        for cache_key in [k for k in self._scaled_cache if k[0] == key]:
            self._scaled_cache.pop(cache_key, None)
        for hit_key in [k for k in self._hits if k[0] == key]:
            self._hits.pop(hit_key, None)
        self._last_hit_scale.pop(key, None)
        self._last_full_scan.pop(key, None)
        self._scale_cursor.pop(key, None)
        self._hit_frame_shape.pop(key, None)

    def _resolve_path(self, path: str | Path) -> str:
        raw = str(path or "")
        with self._lock:
            hit = self._resolved_paths.get(raw)
            if hit is not None:
                self._resolved_paths.move_to_end(raw)
                return hit
        resolved = str(Path(raw).resolve())
        with self._lock:
            self._resolved_paths[raw] = resolved
            self._resolved_paths.move_to_end(raw)
            while len(self._resolved_paths) > self._MAX_PATH_KEYS:
                self._resolved_paths.popitem(last=False)
        return resolved

    @staticmethod
    def _scale_key(scale: float) -> float:
        return round(float(scale), 3)

    @staticmethod
    def _frame_base_of(frame: np.ndarray):
        base = frame
        while isinstance(getattr(base, "base", None), np.ndarray):
            base = base.base
        return base

    @staticmethod
    def _array_token(frame: np.ndarray) -> tuple[int, tuple[int, ...], tuple[int, ...]]:
        ptr = int(frame.__array_interface__["data"][0])
        return ptr, tuple(frame.shape), tuple(frame.strides)

    def _sync_frame_base(self, base) -> None:
        if base is self._frame_base:
            return
        self._frame_base = base
        self._gray_cache.clear()
        self._digest_cache.clear()
        self._same_frame_results.clear()

    def _gray_for(self, frame_bgr: np.ndarray) -> np.ndarray:
        token = self._array_token(frame_bgr)
        with self._lock:
            hit = self._gray_cache.get(token)
            if hit is not None:
                self._gray_cache.move_to_end(token)
                return hit
        gray = frame_bgr if frame_bgr.ndim == 2 else cv2.cvtColor(
            frame_bgr, cv2.COLOR_BGR2GRAY)
        with self._lock:
            self._gray_cache[token] = gray
            self._gray_cache.move_to_end(token)
            while len(self._gray_cache) > self._MAX_GRAY_FRAMES:
                self._gray_cache.popitem(last=False)
        return gray

    def _digest_for(self, gray: np.ndarray) -> bytes:
        token = self._array_token(gray)
        with self._lock:
            hit = self._digest_cache.get(token)
            if hit is not None:
                self._digest_cache.move_to_end(token)
                return hit
        contiguous = gray if gray.flags.c_contiguous else np.ascontiguousarray(gray)
        digest = hashlib.blake2b(contiguous, digest_size=16).digest()
        with self._lock:
            self._digest_cache[token] = digest
            self._digest_cache.move_to_end(token)
            while len(self._digest_cache) > self._MAX_GRAY_FRAMES:
                self._digest_cache.popitem(last=False)
        return digest

    def _scaled_template(self, tpl: np.ndarray, key: str, scale: float,
                         frame_w: int, frame_h: int
                         ) -> tuple[np.ndarray, float, bool] | None:
        sc = self._scale_key(scale)
        with self._lock:
            version = self._template_version.get(key, 0.0)
            cache_key = (key, version, sc)
            cached = self._scaled_cache.get(cache_key)
        if cached is not None:
            cur, _std, flat = cached
            if cur.shape[0] > frame_h or cur.shape[1] > frame_w:
                return None
            with self._lock:
                self._scaled_cache.move_to_end(cache_key)
            return cached
        if sc == 1.0:
            cur = tpl
        else:
            th, tw = tpl.shape[:2]
            nw, nh = int(round(tw * sc)), int(round(th * sc))
            if nw < 4 or nh < 4 or nw > frame_w or nh > frame_h:
                return None
            cur = cv2.resize(tpl, (nw, nh), interpolation=cv2.INTER_AREA)
        if cur.shape[0] > frame_h or cur.shape[1] > frame_w:
            return None
        std = float(cur.std())
        result = (cur, std, std < 1e-3)
        with self._lock:
            self._scaled_cache[cache_key] = result
            self._scaled_cache.move_to_end(cache_key)
            while len(self._scaled_cache) > self._MAX_SCALED:
                self._scaled_cache.popitem(last=False)
        return result

    def _match_region(self, gray: np.ndarray, tpl: np.ndarray, key: str,
                      scale: float, offset_x: int = 0,
                      offset_y: int = 0) -> MatchResult | None:
        gh, gw = gray.shape[:2]
        cached = self._scaled_template(tpl, key, scale, gw, gh)
        if cached is None:
            return None
        cur, _std, flat = cached
        if cur.shape[0] > gh or cur.shape[1] > gw:
            return None
        if flat:
            # 纯色模板在 TM_CCOEFF_NORMED 下分母为 0，会恒等 1.0，改用平方差
            res = cv2.matchTemplate(gray, cur, cv2.TM_SQDIFF_NORMED)
            mn, _mx, minloc, _maxloc = cv2.minMaxLoc(res)
            mx = max(0.0, 1.0 - float(mn))
            maxloc = minloc
        else:
            res = cv2.matchTemplate(gray, cur, cv2.TM_CCOEFF_NORMED)
            _min, mx, _minloc, maxloc = cv2.minMaxLoc(res)
        if not np.isfinite(mx):
            return None
        return MatchResult(float(mx), int(maxloc[0]) + int(offset_x),
                           int(maxloc[1]) + int(offset_y),
                           int(cur.shape[1]), int(cur.shape[0]), float(scale))

    def _remember_hit(self, key: str, hit: MatchResult) -> None:
        with self._lock:
            sc = self._scale_key(hit.scale)
            hit_key = (key, sc)
            self._hits[hit_key] = (hit.x, hit.y, hit.w, hit.h, hit.score)
            self._hits.move_to_end(hit_key)
            self._last_hit_scale[key] = sc
            self._last_hit_scale.move_to_end(key)
            while len(self._hits) > self._MAX_SCALED:
                self._hits.popitem(last=False)
            while len(self._last_hit_scale) > self._MAX_TEMPLATES:
                self._last_hit_scale.popitem(last=False)

    def _local_recheck(self, gray: np.ndarray, tpl: np.ndarray, key: str,
                       threshold: float, multiscale: bool) -> MatchResult | None:
        with self._lock:
            scale = self._last_hit_scale.get(key)
            hit = self._hits.get((key, scale)) if scale is not None else None
        if hit is None or (not multiscale and scale != 1.0):
            return None
        x, y, w, h, _score = hit
        gh, gw = gray.shape[:2]
        x0 = max(0, x - self._LOCAL_MARGIN)
        y0 = max(0, y - self._LOCAL_MARGIN)
        x1 = min(gw, x + w + self._LOCAL_MARGIN)
        y1 = min(gh, y + h + self._LOCAL_MARGIN)
        if x1 <= x0 or y1 <= y0:
            return None
        found = self._match_region(gray[y0:y1, x0:x1], tpl, key,
                                   float(scale), x0, y0)
        if found is not None and found.score >= threshold:
            self._remember_hit(key, found)
            return found
        return None

    @staticmethod
    def _result_copy(result: MatchResult) -> MatchResult:
        return MatchResult(result.score, result.x, result.y,
                           result.w, result.h, result.scale,
                           result.error, result.ocr_text,
                           result.elapsed_ms, result.language)

    def find(self, frame_bgr: np.ndarray, template_path: str,
             threshold: float = 0.85, multiscale: bool = False,
             scale_range=(0.55, 1.45), scale_step: float = 0.1) -> MatchResult:
        if frame_bgr is None or frame_bgr.size == 0:
            return MatchResult()
        base = self._frame_base_of(frame_bgr)
        self._sync_frame_base(base)
        key = self._resolve_path(template_path)
        tpl = self._template(key)
        if tpl is None:
            return MatchResult()
        gray = self._gray_for(frame_bgr)
        gh, gw = gray.shape[:2]
        th, tw = tpl.shape[:2]
        if th < 4 or tw < 4 or th > gh or tw > gw:
            return MatchResult()

        shape = (gh, gw)
        with self._lock:
            previous_shape = self._hit_frame_shape.get(key)
            if previous_shape is not None and previous_shape != shape:
                self._hits.clear()
                self._last_hit_scale.clear()
                self._last_full_scan.clear()
                self._scale_cursor.clear()
            self._hit_frame_shape[key] = shape

        criteria = (key, self._template_version.get(key, 0.0), round(float(threshold), 6),
                    bool(multiscale), tuple(scale_range), float(scale_step))
        frame_token = self._array_token(gray)
        same_key = (frame_token, criteria)
        with self._lock:
            same = self._same_frame_results.get(same_key)
            if same is not None:
                self._same_frame_results.move_to_end(same_key)
                return self._result_copy(same)

        if self._hit_results:
            digest = self._digest_for(gray)
            history_key = (digest, shape, criteria)
            with self._lock:
                hit = self._hit_results.get(history_key)
                if hit is not None:
                    self._hit_results.move_to_end(history_key)
                    return self._result_copy(hit)

        def finish(result: MatchResult) -> MatchResult:
            digest = self._digest_for(gray) if result.score >= threshold else None
            with self._lock:
                self._same_frame_results[same_key] = self._result_copy(result)
                self._same_frame_results.move_to_end(same_key)
                while len(self._same_frame_results) > self._MAX_RESULTS:
                    self._same_frame_results.popitem(last=False)
                if digest is not None:
                    history_key = (digest, shape, criteria)
                    self._hit_results[history_key] = self._result_copy(result)
                    self._hit_results.move_to_end(history_key)
                    while len(self._hit_results) > self._MAX_RESULTS:
                        self._hit_results.popitem(last=False)
            return result

        local = self._local_recheck(gray, tpl, key, threshold, multiscale)
        if local is not None:
            return finish(local)

        scales = [1.0]
        if multiscale:
            now = time.monotonic()
            with self._lock:
                remembered = self._last_hit_scale.get(key)
                last_full = self._last_full_scan.get(key)
            lo, hi = scale_range
            n = max(1, int(round((hi - lo) / max(0.01, scale_step))))
            candidates = {round(lo + i * scale_step, 3) for i in range(n + 1)} | {1.0}
            ordered = sorted(candidates, key=lambda s: (abs(s - 1.0), s))
            if remembered is None:
                # 从未命中过：1.0 每轮都查，其余档位轮转覆盖，避免每轮都做完整扫描。
                others = [s for s in ordered if s != 1.0]
                with self._lock:
                    index = self._scale_cursor.get(key, 0)
                    if others:
                        index %= len(others)
                        self._scale_cursor[key] = index + 1
                    self._last_full_scan[key] = now
                scales = [1.0] + ([others[index]] if others else [])
            elif last_full is None or now - last_full >= self._FULL_SCAN_INTERVAL:
                scales = ordered
                with self._lock:
                    self._last_full_scan[key] = now
            else:
                scales = [remembered]

        best = MatchResult()
        for sc in scales:
            found = self._match_region(gray, tpl, key, sc)
            if found is None:
                continue
            if found.score > best.score:
                best = found
            if best.score >= threshold or best.score >= 0.995:
                break
        if best.score >= threshold:
            self._remember_hit(key, best)
        return finish(best)


def offset_rect(rect, dx: int, dy: int):
    x, y, w, h = [int(v) for v in rect]
    return x + int(dx), y + int(dy), w, h


def wait_for_match(matcher: TemplateMatcher, region, template: str, threshold: float,
                   poll_ms: int, timeout_ms: int, stop_event: threading.Event,
                   multiscale: bool = False, on_probe=None) -> tuple[MatchResult, np.ndarray | None]:
    """阻塞轮询直到命中或超时；返回 (结果, 命中帧)。超时返回 score < threshold 的最佳结果。"""
    t0 = time.perf_counter()
    best = MatchResult()
    best_frame = None
    while not stop_event.is_set():
        frame = grab(region)
        res = matcher.find(frame, template, threshold, multiscale)
        res.x += int(region[0])
        res.y += int(region[1])
        if on_probe:
            on_probe(res)
        if res.score > best.score:
            best, best_frame = res, frame
        if res.score >= threshold:
            return res, frame
        if timeout_ms > 0 and (time.perf_counter() - t0) * 1000 >= timeout_ms:
            break
        stop_event.wait(max(0.01, poll_ms / 1000.0))
    return best, best_frame


