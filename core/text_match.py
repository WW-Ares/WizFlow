"""剪贴板/输入文字与 OCR 结果的匹配。"""
from __future__ import annotations

import re
import unicodedata

from .clipboard import read_text as read_clipboard_text
from .ocr import recognize
from .screen import MatchResult


def normalize_text(value: str, ignore_case: bool = True) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = (text.replace("：", ":").replace("．", ".").replace("。", ".")
                .replace("，", ",").replace("、", ",").replace("囗", "口"))
    text = re.sub(r"\s+", "", text)
    return text.casefold() if ignore_case else text


_CONFUSABLE = str.maketrans({
    "0": "o", "o": "o",
    "1": "i", "i": "i", "l": "i", "|": "i",
    "5": "s", "s": "s",
    "8": "b", "b": "b",
    "2": "z", "z": "z",
    "6": "g", "g": "g",
    "9": "q", "q": "q",
})


def _code_like(value: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", value.casefold())
    if len(compact) < 6:
        return False
    digits = sum(ch.isdigit() for ch in compact)
    return digits >= 2 and digits / len(compact) >= 0.3


def _contains_text(haystack: str, needle: str) -> bool:
    if needle in haystack:
        return True
    # 身份证、编号等 OCR 常见混淆：0/O、1/I/l、5/S、8/B、2/Z、6/G。
    if _code_like(needle):
        return needle.translate(_CONFUSABLE) in haystack.translate(_CONFUSABLE)
    return False


def text_target(rule: dict, clipboard_text: str | None = None) -> tuple[str, str]:
    source = str(rule.get("text_source", "clipboard") or "clipboard").lower()
    if source == "input":
        return str(rule.get("text_value", "") or ""), ""
    if clipboard_text is None:
        clipboard_text = read_clipboard_text()
    if clipboard_text is None:
        return "", "剪贴板为空、没有文字或正被其他程序占用"
    return str(clipboard_text), ""


def match_text_rule(frame_crop, base_x: int, base_y: int, rule: dict,
                    clipboard_text: str | None, full_rect) -> MatchResult:
    target, error = text_target(rule, clipboard_text)
    if error:
        return MatchResult(error=error)
    if not target.strip():
        return MatchResult(error="文字匹配目标为空")
    ignore_case = bool(rule.get("ignore_case", True))
    target_norm = normalize_text(target, ignore_case)
    if not target_norm:
        return MatchResult(error="文字匹配目标规范化后为空")
    ocr_result = recognize(frame_crop, target)
    full_norm = normalize_text(ocr_result.text, ignore_case)
    contains = _contains_text(full_norm, target_norm)
    compare = str(rule.get("text_compare", "contains") or "contains").lower()
    hit = (not contains) if compare == "not_contains" else contains
    result = MatchResult(
        score=1.0 if hit else 0.0,
        ocr_text=ocr_result.text,
        elapsed_ms=ocr_result.elapsed_ms,
        language=ocr_result.language_tag,
    )
    if not hit:
        return result
    rect = None
    if contains:
        for line in ocr_result.lines:
            line_norm = normalize_text(line.text, ignore_case)
            if _contains_text(line_norm, target_norm):
                rect = (base_x + line.x, base_y + line.y, line.w, line.h)
                break
    if rect is None:
        rect = full_rect
    result.x, result.y, result.w, result.h = [int(v) for v in rect]
    return result
