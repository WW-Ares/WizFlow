"""Windows 原生 OCR 适配层（懒加载）。"""
from __future__ import annotations

import asyncio
import importlib.util
import re
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np


class OcrUnavailableError(RuntimeError):
    """当前电脑没有可用的 Windows OCR 引擎。"""


class OcrRecognitionError(RuntimeError):
    """OCR 运行失败。"""


@dataclass
class OcrLine:
    text: str
    x: int
    y: int
    w: int
    h: int


@dataclass
class OcrResult:
    text: str
    lines: list[OcrLine] = field(default_factory=list)
    language_tag: str = ""
    elapsed_ms: float = 0.0


_LOCAL = threading.local()


def _cjk(text: str) -> bool:
    return bool(re.search(r'[\u3400-\u9fff]', text or ''))


def available_languages() -> list[str]:
    try:
        from winrt.windows.media.ocr import OcrEngine
        langs = OcrEngine.available_recognizer_languages
        return [str(langs.get_at(i).language_tag) for i in range(langs.size)]
    except Exception:
        return []


def status() -> dict:
    if importlib.util.find_spec("winrt") is None:
        return {"available": False, "languages": [], "error": "Windows OCR 组件未安装"}
    langs = available_languages()
    return {
        "available": bool(langs),
        "languages": langs,
        "error": "" if langs else "当前 Windows 未安装可用的 OCR 语言包",
    }


def _choose_language(text_hint: str, languages: list[str]) -> str:
    lowered = [x.lower() for x in languages]
    if _cjk(text_hint):
        for tag, low in zip(languages, lowered):
            if low.startswith("zh-"):
                return tag
    else:
        for tag, low in zip(languages, lowered):
            if low.startswith("en-"):
                return tag
        for tag, low in zip(languages, lowered):
            if low.startswith("zh-"):
                return tag
    return languages[0] if languages else ""


def _create_engine(text_hint: str):
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    languages = available_languages()
    if not languages:
        raise OcrUnavailableError("当前 Windows 未安装可用的 OCR 语言包")
    tag = _choose_language(text_hint, languages)
    cache = getattr(_LOCAL, "engines", None)
    if cache is None:
        cache = {}
        _LOCAL.engines = cache
    engine = cache.get(tag)
    if engine is not None:
        return engine, tag
    try:
        engine = OcrEngine.try_create_from_language(Language(tag)) if tag else None
    except Exception:
        engine = None
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise OcrUnavailableError("Windows OCR 引擎创建失败")
    actual = str(getattr(getattr(engine, "recognizer_language", None), "language_tag", tag) or tag)
    cache[tag] = engine
    return engine, actual


async def _recognize_async(engine, png: bytes, resize_scale: float):
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    result = await engine.recognize_async(bitmap)
    lines = []
    inv = 1.0 / max(1e-6, resize_scale)
    for i in range(result.lines.size):
        line = result.lines.get_at(i)
        words = line.words
        if not words.size:
            continue
        left = top = 10 ** 9
        right = bottom = -1
        for j in range(words.size):
            rect = words.get_at(j).bounding_rect
            left = min(left, int(rect.x))
            top = min(top, int(rect.y))
            right = max(right, int(rect.x + rect.width))
            bottom = max(bottom, int(rect.y + rect.height))
        if right <= left or bottom <= top:
            continue
        lines.append(OcrLine(str(line.text), int(left * inv), int(top * inv),
                             max(1, int((right - left) * inv)),
                             max(1, int((bottom - top) * inv))))
    return str(result.text or ""), lines


def recognize(frame_bgr: np.ndarray, text_hint: str = "") -> OcrResult:
    if frame_bgr is None or frame_bgr.size == 0:
        raise OcrRecognitionError("OCR 输入画面为空")
    engine, language = _create_engine(text_hint)
    frame = frame_bgr
    resize_scale = 1.0
    try:
        max_dim = int(getattr(engine, "max_image_dimension", 0) or 0)
        height, width = frame.shape[:2]
        longest = max(height, width)
        if max_dim > 0 and longest > max_dim:
            resize_scale = max_dim / float(longest)
            frame = cv2.resize(frame, (max(1, int(width * resize_scale)),
                                       max(1, int(height * resize_scale))),
                               interpolation=cv2.INTER_AREA)
    except Exception:
        pass
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise OcrRecognitionError("OCR 图像编码失败")
    started = time.perf_counter()
    try:
        text, lines = asyncio.run(_recognize_async(engine, encoded.tobytes(), resize_scale))
    except OcrUnavailableError:
        raise
    except Exception as exc:
        raise OcrRecognitionError("Windows OCR 识别失败：%s" % exc) from exc
    return OcrResult(text=text, lines=lines, language_tag=language,
                     elapsed_ms=(time.perf_counter() - started) * 1000.0)
