"""剪贴板/输入文字与 OCR 结果的匹配。"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

from .clipboard import read_text as read_clipboard_text
from .ocr import recognize
from .screen import MatchResult


TEXT_COMPARE_OPTIONS = (
    ("包含", "contains"),
    ("不包含", "not_contains"),
    ("大于", "gt"),
    ("大于等于", "gte"),
    ("等于", "eq"),
    ("不等于", "ne"),
    ("小于等于", "lte"),
    ("小于", "lt"),
    ("区间", "between"),
)
TEXT_COMPARE_LABELS = {key: label for label, key in TEXT_COMPARE_OPTIONS}
TEXT_COMPARE_VALUES = {label: key for label, key in TEXT_COMPARE_OPTIONS}
TEXT_RANGE_BOUNDS_OPTIONS = (
    ("包含两端", "both"),
    ("左含右不含", "left_closed"),
    ("左不含右含", "right_closed"),
    ("两端不含", "open"),
)
TEXT_RANGE_BOUNDS_LABELS = {key: label for label, key in TEXT_RANGE_BOUNDS_OPTIONS}
TEXT_RANGE_BOUNDS_VALUES = {label: key for label, key in TEXT_RANGE_BOUNDS_OPTIONS}
SINGLE_NUMERIC_COMPARES = frozenset(("gt", "gte", "eq", "ne", "lte", "lt"))
NUMERIC_COMPARES = SINGLE_NUMERIC_COMPARES | frozenset(("between",))


def normalize_text_compare(value) -> str:
    key = str(value or "contains").strip().lower()
    return key if key in TEXT_COMPARE_LABELS else "contains"


def normalize_text_range_bounds(value) -> str:
    key = str(value or "both").strip().lower()
    return key if key in TEXT_RANGE_BOUNDS_LABELS else "both"


def normalize_text(value: str, ignore_case: bool = True) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = (text.replace("：", ":").replace("．", ".")
                .replace("。", ".").replace("，", ",").replace("、", ",")
                .replace("囗", "口"))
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

_NUMBER_TOKEN = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_NUMBER_RE = re.compile(_NUMBER_TOKEN)
_NUMBER_FULL_RE = re.compile(r"^" + _NUMBER_TOKEN + r"$")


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


def parse_number(value) -> Decimal | None:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"\s+", "", text)
    if not _NUMBER_FULL_RE.fullmatch(text):
        return None
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def extract_numbers(value) -> list[Decimal]:
    text = unicodedata.normalize("NFKC", str(value or ""))
    out = []
    for token in _NUMBER_RE.findall(text):
        try:
            out.append(Decimal(token.replace(",", "")))
        except InvalidOperation:
            continue
    return out


def compare_numbers(left: Decimal, operator: str, right: Decimal) -> bool:
    operator = normalize_text_compare(operator)
    if operator == "gt":
        return left > right
    if operator == "gte":
        return left >= right
    if operator == "eq":
        return left == right
    if operator == "ne":
        return left != right
    if operator == "lte":
        return left <= right
    if operator == "lt":
        return left < right
    return False


def number_in_range(value: Decimal, low: Decimal, high: Decimal, bounds: str) -> bool:
    bounds = normalize_text_range_bounds(bounds)
    low_ok = value > low if bounds in ("right_closed", "open") else value >= low
    high_ok = value < high if bounds in ("left_closed", "open") else value <= high
    return low_ok and high_ok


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
    compare = normalize_text_compare(rule.get("text_compare", "contains"))
    target = ""
    target_num = None
    range_low = range_high = None
    range_bounds = normalize_text_range_bounds(rule.get("text_range_bounds", "both"))

    if compare == "between":
        range_low = parse_number(rule.get("text_range_min", ""))
        range_high = parse_number(rule.get("text_range_max", ""))
        if range_low is None or range_high is None:
            return MatchResult(error="区间数值无效")
        if range_low > range_high:
            return MatchResult(error="区间最小值不能大于最大值")
        if range_low == range_high and range_bounds in ("left_closed", "right_closed", "open"):
            return MatchResult(error="当前边界下区间为空")
    else:
        target, error = text_target(rule, clipboard_text)
        if error:
            return MatchResult(error=error)
        if not target.strip():
            return MatchResult(error="文字匹配目标为空")
        if compare in SINGLE_NUMERIC_COMPARES:
            target_num = parse_number(target)
            if target_num is None:
                return MatchResult(error="比较数值无效")

    ignore_case = bool(rule.get("ignore_case", True))
    ocr_result = recognize(frame_crop, target)
    result = MatchResult(
        ocr_text=ocr_result.text,
        elapsed_ms=ocr_result.elapsed_ms,
        language=ocr_result.language_tag,
    )

    if compare in NUMERIC_COMPARES:
        candidates = []
        for line in ocr_result.lines:
            rect = (base_x + line.x, base_y + line.y, line.w, line.h)
            for number in extract_numbers(line.text):
                candidates.append((number, rect))
        if not ocr_result.lines:
            rect = tuple(full_rect)
            for number in extract_numbers(ocr_result.text):
                candidates.append((number, rect))
        hit = False
        rect = None
        if compare == "ne":
            if candidates and all(number != target_num for number, _rect in candidates):
                hit = True
                rect = candidates[0][1]
        elif compare == "between":
            for number, candidate_rect in candidates:
                if number_in_range(number, range_low, range_high, range_bounds):
                    hit = True
                    rect = candidate_rect
                    break
        else:
            for number, candidate_rect in candidates:
                if compare_numbers(number, compare, target_num):
                    hit = True
                    rect = candidate_rect
                    break
        if not hit:
            return result
    else:
        target_norm = normalize_text(target, ignore_case)
        if not target_norm:
            return MatchResult(error="文字匹配目标规范化后为空")
        full_norm = normalize_text(ocr_result.text, ignore_case)
        contains = _contains_text(full_norm, target_norm)
        hit = (not contains) if compare == "not_contains" else contains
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

    result.score = 1.0
    result.x, result.y, result.w, result.h = [int(v) for v in rect]
    return result
