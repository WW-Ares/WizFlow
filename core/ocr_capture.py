"""一次性 OCR 文字获取节点使用的公共识别与文本处理函数。"""
from __future__ import annotations

from dataclasses import dataclass

from .ocr import recognize
from .screen import grab


EMPTY_POLICIES = ("keep", "clear", "stop")


@dataclass
class OcrCaptureResult:
    text: str
    raw_text: str
    elapsed_ms: float
    language: str


def normalize_ocr_text(text: str, trim: bool = True,
                       preserve_lines: bool = True) -> str:
    value = str(text or "")
    if preserve_lines:
        if trim:
            value = value.strip()
        return value
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    value = " ".join(lines)
    if trim:
        value = value.strip()
    return value


def capture_region_text(region, trim: bool = True,
                        preserve_lines: bool = True) -> OcrCaptureResult:
    if not region or len(region) < 4:
        raise ValueError("识别区域无效")
    x, y, w, h = [int(v) for v in region[:4]]
    if w <= 0 or h <= 0:
        raise ValueError("识别区域宽和高必须大于 0")
    frame = grab((x, y, w, h))
    if frame is None or getattr(frame, "size", 0) == 0:
        raise ValueError("识别区域画面为空")
    result = recognize(frame)
    raw = str(result.text or "")
    return OcrCaptureResult(
        text=normalize_ocr_text(raw, trim=trim, preserve_lines=preserve_lines),
        raw_text=raw,
        elapsed_ms=float(result.elapsed_ms or 0.0),
        language=str(result.language_tag or ""),
    )