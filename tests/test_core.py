"""核心回归测试：不依赖界面，不注入真实键鼠。

    python tests/test_core.py
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

import core.screen as screen
import core.player as player_mod
from core.player import Player
from core.script import ScriptDoc
from core.screen import TemplateMatcher, save_png, to_ctk_image


def make_frame():
    frame = np.zeros((150, 200, 3), np.uint8)
    cv2.rectangle(frame, (80, 60), (120, 90), (0, 220, 255), -1)
    cv2.circle(frame, (100, 75), 9, (40, 40, 255), -1)
    cv2.putText(frame, "K", (84, 86), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    return frame


def _synthetic_pattern():
    rng = np.random.default_rng(42)
    tpl = np.full((60, 80, 3), (30, 120, 190), np.uint8)
    for _ in range(14):
        x = int(rng.integers(0, 70))
        y = int(rng.integers(0, 50))
        w = int(rng.integers(4, 20))
        h = int(rng.integers(4, 16))
        color = tuple(int(v) for v in rng.integers(0, 256, 3))
        cv2.rectangle(tpl, (x, y), (min(79, x + w), min(59, y + h)), color, -1)
    cv2.circle(tpl, (40, 30), 15, (250, 250, 10), -1)
    return tpl


def _legacy_find(frame, tpl, threshold=0.85, multiscale=True,
                 scale_range=(0.55, 1.45), scale_step=0.1):
    """v1.9.7 matcher behavior, kept as an independent parity oracle."""
    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    tpl_gray = tpl if tpl.ndim == 2 else cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY)
    gh, gw = gray.shape[:2]
    th, tw = tpl_gray.shape[:2]
    best = screen.MatchResult()
    scales = [1.0]
    if multiscale:
        lo, hi = scale_range
        n = max(1, int(round((hi - lo) / max(0.01, scale_step))))
        scales = sorted({round(lo + i * scale_step, 3) for i in range(n + 1)} | {1.0})
    for sc in scales:
        if sc == 1.0:
            cur = tpl_gray
        else:
            nw, nh = int(round(tw * sc)), int(round(th * sc))
            if nw < 4 or nh < 4 or nw > gw or nh > gh:
                continue
            cur = cv2.resize(tpl_gray, (nw, nh), interpolation=cv2.INTER_AREA)
        if cur.shape[0] > gh or cur.shape[1] > gw:
            continue
        if float(cur.std()) < 1e-3:
            res = cv2.matchTemplate(gray, cur, cv2.TM_SQDIFF_NORMED)
            mn, _mx, minloc, _maxloc = cv2.minMaxLoc(res)
            mx = max(0.0, 1.0 - float(mn))
            maxloc = minloc
        else:
            res = cv2.matchTemplate(gray, cur, cv2.TM_CCOEFF_NORMED)
            _min, mx, _minloc, maxloc = cv2.minMaxLoc(res)
        if not np.isfinite(mx):
            continue
        if mx > best.score:
            best = screen.MatchResult(float(mx), int(maxloc[0]), int(maxloc[1]),
                                      int(cur.shape[1]), int(cur.shape[0]), float(sc))
        if best.score >= 0.995:
            break
    return best


def _place_pattern(frame, tpl, x, y):
    out = frame.copy()
    out[y:y + tpl.shape[0], x:x + tpl.shape[1]] = tpl
    return out


def _assert_matcher_parity(frame, tpl_path, tpl, expect_hit=True, score_range=None,
                           threshold=0.85):
    old = _legacy_find(frame, tpl, threshold)
    new = TemplateMatcher().find(frame, str(tpl_path), threshold, True)
    assert (old.score >= threshold) == (new.score >= threshold), (old, new)
    if expect_hit:
        assert old.score >= threshold and new.score >= threshold, (old, new)
        assert abs(old.x - new.x) <= 2 and abs(old.y - new.y) <= 2, (old, new)
        if score_range is not None:
            assert score_range[0] <= new.score <= score_range[1], new
    else:
        assert old.score < threshold and new.score < threshold, (old, new)
    return old, new


def wait_player(p: Player, timeout=6.0):
    end = time.time() + timeout
    while p.running and time.time() < end:
        time.sleep(0.02)
    assert not p.running, "player did not finish"


def test_monitor_hit_and_anchor():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "icon.png"
    save_png(tpl, tpl_path)

    origin = screen.grab
    origin2 = player_mod.grab
    screen.grab = lambda rect: frame.copy()
    player_mod.grab = screen.grab
    moves = []
    try:
        statuses = []
        p = Player(TemplateMatcher(), lambda t, pr: statuses.append(t), lambda r: statuses.append("DONE:" + r))
        p.dry_run = True
        p._move = lambda pos: moves.append(tuple(pos))
        ev = {
            "type": "monitor", "name": "测试图标", "region": [0, 0, 200, 150],
            "template": str(tpl_path), "threshold": 0.9, "poll_ms": 30,
            "timeout_ms": 1000, "multiscale": False, "click_sync": False,
            "on_match": [
                {"type": "event", "event_type": "EM", "delay": 0,
                 "action_type": "mouse move", "action": [5, 5], "anchor": True}
            ],
        }
        assert p.start([ev], 1, 4.0, script_dir=tmp)
        wait_player(p)
        assert any("监控命中" in s for s in statuses), statuses
        assert moves and abs(moves[0][0] - 105) <= 3 and abs(moves[0][1] - 80) <= 3, moves
        assert any(s == "DONE:finished" for s in statuses), statuses
    finally:
        screen.grab = origin
        player_mod.grab = origin2
    return "hit center + anchor ok"


def test_monitor_timeout():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    frame = make_frame()
    # 模板取自完全不同的噪声图，必然不匹配
    rng = np.random.default_rng(7)
    bad = rng.integers(0, 255, (31, 41, 3), dtype=np.uint8)
    tpl_path = tmp / "bad.png"
    save_png(bad, tpl_path)

    origin = screen.grab
    origin2 = player_mod.grab
    screen.grab = lambda rect: frame.copy()
    player_mod.grab = screen.grab
    try:
        statuses = []
        p = Player(TemplateMatcher(), lambda t, pr: statuses.append(t), lambda r: statuses.append("DONE:" + r))
        p.dry_run = True
        ev = {
            "type": "monitor", "name": "超时测试", "region": [0, 0, 200, 150],
            "template": str(tpl_path), "threshold": 0.95, "poll_ms": 30,
            "timeout_ms": 250, "multiscale": False, "click_sync": True,
            "on_timeout": [
                {"type": "event", "event_type": "EK", "delay": 0,
                 "action_type": "key down", "action": [65, "a", 0]}
            ],
        }
        t0 = time.time()
        assert p.start([ev], 1, 2.0, script_dir=tmp)
        wait_player(p, timeout=10.0)
        assert time.time() - t0 < 8.0
        assert any("监控超时" in s for s in statuses), statuses
        assert any(s == "DONE:finished" for s in statuses), statuses
    finally:
        screen.grab = origin
        player_mod.grab = origin2
    return "timeout + on_timeout ok"


def test_hotkey_parse():
    from core.hotkeys import parse_hotkey
    assert parse_hotkey("F6") == (0, 0x75)
    assert parse_hotkey("ctrl+f9") == (0x0002, 0x78)
    assert parse_hotkey("shift+alt+a") == (0x0004 | 0x0001, ord("A"))
    assert parse_hotkey("") is None
    return "F6/ctrl+F9/alt+shift+A ok"


def test_recorder_events():
    import time as _t
    from pynput import keyboard, mouse
    from core.recorder import Recorder, _key_info

    out = []
    r = Recorder(out.append)
    r.recording = True
    r.record_trajectory = True
    r.move_interval_ms = 10
    r._last_time = _t.perf_counter()
    r._last_move_time = 0.0
    r._last_move = (0, 0)
    r._on_move(10, 10)
    r._on_move(14, 10)   # 间隔不足，丢弃
    _t.sleep(0.02)
    r._on_move(20, 10)
    r._on_click(20, 10, mouse.Button.left, True)
    r._on_click(20, 10, mouse.Button.left, False)
    r._on_scroll(20, 10, 0, 1)
    vk, name, ext = _key_info(keyboard.KeyCode.from_vk(65))
    assert vk == 65 and ext == 0, (vk, name, ext)
    r._on_press(keyboard.KeyCode.from_vk(65))
    r._on_release(keyboard.KeyCode.from_vk(65))
    r.recording = False
    kinds = [e["action_type"] for e in out]
    assert kinds.count("mouse move") == 2, kinds
    assert "mouse left down" in kinds and "mouse left up" in kinds
    assert "mouse wheel up" in kinds
    assert "key down" in kinds and "key up" in kinds
    assert all(isinstance(e["delay"], (int, float)) and e["delay"] >= 0 for e in out)
    return "%d events" % len(out)
def test_monitor_run_script_sync():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "icon.png"
    save_png(tpl, tpl_path)

    from core.script import ScriptDoc
    sub = [{"type": "event", "event_type": "EM", "delay": 0,
            "action_type": "mouse move", "action": [100, 100]}]
    ScriptDoc(sub, tmp / "sub.json").save()

    origin = screen.grab
    origin2 = player_mod.grab
    screen.grab = lambda rect: frame.copy()
    player_mod.grab = screen.grab
    moves = []
    try:
        p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
        p.dry_run = True
        p._move = lambda pos: moves.append(tuple(pos))
        ev = {
            "type": "monitor", "name": "同步脚本", "region": [0, 0, 200, 150],
            "template": str(tpl_path), "threshold": 0.9, "poll_ms": 30,
            "timeout_ms": 1000, "multiscale": False, "click_sync": False,
            "run_script": "sub.json", "script_anchor": [100, 100],
        }
        assert p.start([ev], 1, 4.0, script_dir=tmp)
        wait_player(p)
        assert moves == [(100, 75)], moves
    finally:
        screen.grab = origin
        player_mod.grab = origin2
    return "sub-script shifted to hit center"

def test_keepalive_integrated():
    from core.vdisplay import keepalive
    assert keepalive.enable() == ""
    st = keepalive.status()
    assert st.get("enabled") is True and st.get("mode") == "integrated", st
    keepalive.disable()
    st2 = keepalive.status()
    assert st2.get("enabled") is False, st2
    return "integrated enable/disable ok"



def test_monitor_click_modes():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "icon.png"
    save_png(tpl, tpl_path)
    origin = screen.grab
    origin2 = player_mod.grab
    screen.grab = lambda rect: frame.copy()
    player_mod.grab = screen.grab
    try:
        cases = [
            ("center", 100, 75, {}),
            ("fixed", 500, 400, {"fixed_x": 500, "fixed_y": 400}),
            ("follow", 110, 70, {"offset_x": 10, "offset_y": -5}),
        ]
        for mode, ex, ey, extra in cases:
            moves = []
            p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
            p.dry_run = True
            p._move = lambda pos: moves.append(tuple(pos))
            ev = {"type": "monitor", "name": mode, "region": [0, 0, 200, 150],
                  "template": str(tpl_path), "threshold": 0.9, "poll_ms": 30,
                  "timeout_ms": 1000, "multiscale": False, "hit_action": "mouse",
                  "click_style": "single", "click_mode": mode, "random_x": 0,
                  "random_y": 0, "click_button": "left"}
            ev.update(extra)
            assert p.start([ev], 1, 4.0, script_dir=tmp)
            wait_player(p)
            assert moves, (mode, moves)
            assert abs(moves[0][0] - ex) <= 3 and abs(moves[0][1] - ey) <= 3, (mode, moves[0])
    finally:
        screen.grab = origin
        player_mod.grab = origin2
    return "center/fixed/follow ok"



def test_monitor_key_action():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "icon.png"
    save_png(tpl, tpl_path)
    origin = screen.grab
    origin2 = player_mod.grab
    screen.grab = lambda rect: frame.copy()
    player_mod.grab = screen.grab
    try:
        p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
        p.dry_run = True
        ev = {"type": "monitor", "name": "key", "region": [0, 0, 200, 150],
              "template": str(tpl_path), "threshold": 0.9, "poll_ms": 30,
              "timeout_ms": 1000, "multiscale": False, "hit_action": "key",
              "key_combo": "ctrl+a", "key_hold_ms": 5}
        assert p.start([ev], 1, 4.0, script_dir=tmp)
        wait_player(p)
    finally:
        screen.grab = origin
        player_mod.grab = origin2
    return "key combo action ok"

def test_crop_match():
    from core.monitor import MonitorProfile, ProbeResult, crop_match
    frame = make_frame()
    prof = MonitorProfile(region=[10, 10, 200, 150], template="x")
    pr = ProbeResult(score=0.99, matched=True, rect=(90, 70, 41, 31), frame=frame)
    crop = crop_match(pr, prof)
    assert crop is not None and crop.shape[:2] == (31, 41), None if crop is None else crop.shape
    return "crop ok"


def test_template_matcher_synthetic_parity():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    background = np.full((260, 380, 3), (11, 17, 23), np.uint8)

    exact = _place_pattern(background, tpl, 140, 90)
    old, new = _assert_matcher_parity(exact, tpl_path, tpl)
    assert new.score >= 0.999 and old.score >= 0.999, (old, new)
    assert abs(new.x - 140) <= 2 and abs(new.y - 90) <= 2, new

    distorted = cv2.GaussianBlur(exact, (3, 3), 0.8)
    old, new = _assert_matcher_parity(distorted, tpl_path, tpl, score_range=(0.90, 0.97))
    assert abs(new.x - 140) <= 2 and abs(new.y - 90) <= 2, new

    for scale in (0.85, 1.15):
        scaled = cv2.resize(tpl, None, fx=scale, fy=scale,
                            interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        frame = _place_pattern(np.full((300, 400, 3), (11, 17, 23), np.uint8),
                               scaled, 150, 100)
        old = _legacy_find(frame, tpl, 0.98)
        matcher = TemplateMatcher()
        new = None
        for _tick in range(11):
            new = matcher.find(frame.copy(), str(tpl_path), 0.98, True)
            if new.score >= 0.98:
                break
        assert new is not None and new.score >= 0.98, (scale, old, new)
        assert abs(new.x - 150) <= 2 and abs(new.y - 100) <= 2, (scale, old, new)
        assert abs(new.scale - scale) <= 0.051, (scale, old, new)

    _assert_matcher_parity(background, tpl_path, tpl, expect_hit=False)

    matcher = TemplateMatcher()
    first = matcher.find(exact, str(tpl_path), 0.85, True)
    assert first.score >= 0.85 and abs(first.x - 140) <= 2, first
    moved = np.full_like(background, (11, 17, 23))
    moved[90:150, 190:270] = tpl
    second = matcher.find(moved, str(tpl_path), 0.85, True)
    assert second.score >= 0.85 and abs(second.x - 190) <= 2, second
    gone = matcher.find(background, str(tpl_path), 0.85, True)
    assert gone.score < 0.85, gone
    return "exact/distorted/0.85/1.15/miss/move50/disappear parity ok"


def test_template_matcher_scale_priority_and_early_exit():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_order_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    frame = _place_pattern(np.full((260, 380, 3), (11, 17, 23), np.uint8), tpl, 140, 90)
    frame = cv2.GaussianBlur(frame, (3, 3), 0.8)

    original = cv2.matchTemplate
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    cv2.matchTemplate = counted
    try:
        result = TemplateMatcher().find(frame, str(tpl_path), 0.90, True)
    finally:
        cv2.matchTemplate = original

    assert 0.90 <= result.score <= 0.97, result
    assert len(calls) == 1, "expected 1.0 first and threshold exit, got %d match calls" % len(calls)
    return "1.0 first + threshold early exit: 1 matchTemplate call"


def test_template_matcher_local_recheck_fast_path():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_local_hit_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    frame = _place_pattern(np.full((260, 380, 3), (11, 17, 23), np.uint8), tpl, 140, 90)
    matcher = TemplateMatcher()
    first = matcher.find(frame, str(tpl_path), 0.85, True)
    assert first.score >= 0.85 and abs(first.x - 140) <= 2, first

    original = cv2.matchTemplate
    regions = []
    def counted(image, template, *args, **kwargs):
        regions.append(tuple(image.shape[:2]))
        return original(image, template, *args, **kwargs)
    cv2.matchTemplate = counted
    try:
        second = matcher.find(frame, str(tpl_path), 0.85, True)
    finally:
        cv2.matchTemplate = original

    assert second.score >= 0.85 and abs(second.x - 140) <= 2, second
    assert regions == [], regions

    moved = _place_pattern(np.full((260, 380, 3), (11, 17, 23), np.uint8), tpl, 150, 90)
    calls = []
    def counted_move(image, template, *args, **kwargs):
        calls.append(tuple(image.shape[:2]))
        return original(image, template, *args, **kwargs)
    cv2.matchTemplate = counted_move
    try:
        third = matcher.find(moved, str(tpl_path), 0.85, True)
    finally:
        cv2.matchTemplate = original
    key = str(tpl_path.resolve())
    assert third.score >= 0.85 and abs(third.x - 150) <= 2, third
    assert calls == [(92, 112)], calls
    assert matcher._hits[(key, 1.0)][0] == third.x
    return "same-frame hit reused; moved frame used 92x112 local window"


def test_template_matcher_frame_caches_and_budget():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_frame_cache_"))
    tpl1 = _synthetic_pattern()
    tpl2 = cv2.flip(tpl1, 1)
    p1 = tmp / "one.png"
    p2 = tmp / "two.png"
    save_png(tpl1, p1)
    save_png(tpl2, p2)
    frame = np.full((280, 460, 3), (11, 17, 23), np.uint8)
    frame[60:120, 80:160] = tpl1
    frame[160:220, 260:340] = tpl2
    matcher = TemplateMatcher()
    assert matcher._template(str(p1.resolve())) is not None
    assert matcher._template(str(p2.resolve())) is not None

    original_match = cv2.matchTemplate
    original_cvt = cv2.cvtColor
    matches = []
    grays = []
    def count_match(*args, **kwargs):
        matches.append(1)
        return original_match(*args, **kwargs)
    def count_cvt(*args, **kwargs):
        if args and len(args) > 1 and args[1] == cv2.COLOR_BGR2GRAY:
            grays.append(1)
        return original_cvt(*args, **kwargs)
    cv2.matchTemplate = count_match
    cv2.cvtColor = count_cvt
    try:
        first = matcher.find(frame, str(p1), 0.9, True)
        second = matcher.find(frame, str(p2), 0.9, True)
        assert first.score >= 0.9 and second.score >= 0.9, (first, second)
        assert len(grays) == 1, "same frame converted to gray %d times" % len(grays)

        matches.clear()
        again = matcher.find(frame, str(p1), 0.9, True)
        assert again.score >= 0.9 and matches == [], matches

        matches.clear(); grays.clear()
        same_pixels = matcher.find(frame.copy(), str(p1), 0.9, True)
        assert same_pixels.score >= 0.9 and matches == [], (same_pixels, matches)

        matches.clear()
        changed = frame.copy(); changed[210, 440] = (255, 255, 255)
        matcher.find(changed, str(p1), 0.9, True)
        assert len(matches) >= 1
    finally:
        cv2.matchTemplate = original_match
        cv2.cvtColor = original_cvt

    for i in range(600):
        matcher._resolve_path("missing/template_%d.png" % i)
    assert len(matcher._resolved_paths) <= matcher._MAX_PATH_KEYS
    return "gray sharing, same-frame dedup, stable-hit reuse and path LRU ok"


def test_template_matcher_scale_memory_and_cooldown():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_scale_memory_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    scaled = cv2.resize(tpl, None, fx=0.85, fy=0.85, interpolation=cv2.INTER_AREA)
    hit_frame = _place_pattern(np.full((280, 460, 3), (11, 17, 23), np.uint8),
                               scaled, 150, 100)
    blank = np.full((280, 460, 3), (11, 17, 23), np.uint8)

    original = cv2.matchTemplate
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    cv2.matchTemplate = counted
    original_clock = screen.time.monotonic
    now = [100.0]
    screen.time.monotonic = lambda: now[0]
    try:
        matcher = TemplateMatcher()
        first = None
        for _tick in range(11):
            first = matcher.find(hit_frame.copy(), str(tpl_path), 0.98, True)
            if first.score >= 0.98:
                break
        assert first is not None and first.score >= 0.98 and abs(first.scale - 0.85) <= 0.001, first

        calls.clear()
        miss = matcher.find(blank.copy(), str(tpl_path), 0.98, True)
        assert miss.score < 0.98
        assert len(calls) == 2, "expected local + remembered-scale checks, got %d" % len(calls)

        now[0] = 102.9
        calls.clear()
        matcher.find(blank.copy(), str(tpl_path), 0.98, True)
        assert len(calls) == 2, "full scan ran before 3 seconds: %d calls" % len(calls)

        now[0] = 103.1
        calls.clear()
        matcher.find(blank.copy(), str(tpl_path), 0.98, True)
        assert len(calls) >= 11, "full scan did not run after 3 seconds: %d calls" % len(calls)

        calls.clear()
        TemplateMatcher().find(blank.copy(), str(tpl_path), 0.98, True)
        assert len(calls) == 2, "never-hit template should use 1.0 + one rotating scale: %d calls" % len(calls)

        calls.clear()
        changed_shape = np.full((300, 400, 3), (11, 17, 23), np.uint8)
        matcher.find(changed_shape, str(tpl_path), 0.98, True)
        assert len(calls) == 2, "frame-size change did not clear memory: %d calls" % len(calls)
    finally:
        cv2.matchTemplate = original
        screen.time.monotonic = original_clock
    return "remembered scale, 3s full-scan cap, never-hit and frame-reset ok"


def test_template_matcher_never_hit_round_robin_scales():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_round_robin_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    background = np.full((280, 460, 3), (11, 17, 23), np.uint8)

    original = cv2.matchTemplate
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    cv2.matchTemplate = counted
    try:
        exact = _place_pattern(background, tpl, 150, 100)
        calls.clear()
        first = TemplateMatcher().find(exact, str(tpl_path), 0.98, True)
        assert first.score >= 0.98 and abs(first.scale - 1.0) <= 0.001, first
        assert len(calls) == 1, "1.0 target should stop after the first scale: %d" % len(calls)

        for scale in (0.85, 1.15):
            scaled = cv2.resize(tpl, None, fx=scale, fy=scale,
                                interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
            frame = _place_pattern(background, scaled, 150, 100)
            matcher = TemplateMatcher()
            hit_tick = None
            for tick in range(1, 12):
                calls.clear()
                result = matcher.find(frame.copy(), str(tpl_path), 0.98, True)
                if result.score >= 0.98:
                    hit_tick = tick
                    assert abs(result.scale - scale) <= 0.001, (scale, tick, result)
                    break
            assert hit_tick is not None and hit_tick <= 11, (scale, hit_tick)

        matcher = TemplateMatcher()
        for _ in range(5):
            calls.clear()
            miss = matcher.find(background.copy(), str(tpl_path), 0.98, True)
            assert miss.score < 0.98
            assert len(calls) == 2, "never-hit tick used %d match calls" % len(calls)
    finally:
        cv2.matchTemplate = original
    return "1.0 first tick, 0.85/1.15 within 11 ticks, miss=2 calls/tick"


def test_template_matcher_caches_scaled_template():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_cache_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    scaled = cv2.resize(tpl, None, fx=0.85, fy=0.85, interpolation=cv2.INTER_AREA)
    hit_frame = _place_pattern(np.full((280, 460, 3), (11, 17, 23), np.uint8),
                               scaled, 150, 100)
    blank = np.full((280, 460, 3), (11, 17, 23), np.uint8)
    matcher = TemplateMatcher()
    first = None
    for _tick in range(11):
        first = matcher.find(hit_frame.copy(), str(tpl_path), 0.98, True)
        if first.score >= 0.98:
            break
    assert first is not None and first.score >= 0.98, first

    original_resize = cv2.resize
    original_clock = screen.time.monotonic
    resizes = []
    screen.time.monotonic = lambda: 100.0
    def counted_resize(*args, **kwargs):
        resizes.append(1)
        return original_resize(*args, **kwargs)
    cv2.resize = counted_resize
    try:
        for _ in range(5):
            matcher.find(blank, str(tpl_path), 0.98, True)
    finally:
        cv2.resize = original_resize
        screen.time.monotonic = original_clock
    assert resizes == [], "scaled templates resized %d times" % len(resizes)
    return "scaled template cached across 5 repeated searches"


def test_template_matcher_local_recheck_fallback():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_matcher_local_"))
    tpl = _synthetic_pattern()
    tpl_path = tmp / "pattern.png"
    save_png(tpl, tpl_path)
    background = np.full((280, 460, 3), (11, 17, 23), np.uint8)
    matcher = TemplateMatcher()

    first = matcher.find(_place_pattern(background, tpl, 50, 100), str(tpl_path), 0.85, True)
    assert first.score >= 0.85 and abs(first.x - 50) <= 2, first

    # 120px is well outside the remembered 80x60 template plus 16px margins.
    moved = _place_pattern(background, tpl, 270, 100)
    second = matcher.find(moved, str(tpl_path), 0.85, True)
    assert second.score >= 0.85 and abs(second.x - 270) <= 2, second
    return "local miss falls back to full-frame search ok"


def test_preview_conversion():
    pil = to_ctk_image(make_frame())
    assert pil.size == (200, 150)
    return "pil ok"




def test_event_describe():
    from core.script import describe_event
    d = describe_event({"type": "event", "event_type": "EM", "action_type": "mouse right up",
                        "action": [10, 20], "delay": 5, "note": "备注"})
    assert d["kind"] == "鼠标" and d["action"] == "右键抬起", d
    assert "X=10" in d["params"] and d["note"] == "备注", d
    d = describe_event({"type": "event", "event_type": "EK", "action_type": "key down",
                        "action": [65, "a", 0]})
    assert d["action"] == "按键按下" and d["params"] == "A", d
    d = describe_event({"type": "monitor_group",
                        "rules": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
                        "match_mode": "all",
                        "exec_policy": {"run_mode": "continuous", "timeout_ms": 0,
                                        "on_timeout": "continue"}})
    assert d["kind"] == "监控步骤" and "2条规则" in d["params"], d
    assert "全部满足" in d["params"] and "持续监控" in d["params"], d
    d = describe_event({"type": "wait", "ms": 500})
    assert d["kind"] == "等待" and "500" in d["params"], d
    return "mouse/key/group/wait cn ok"


def test_wait_and_script_node():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    sub = tmp / "sub.json"
    sub.write_text('{"scripts":[{"type":"event","event_type":"EM","delay":0,'
                   '"action_type":"mouse move","action":[30,40]}]}', encoding="utf-8")
    moves = []
    p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
    p.dry_run = True
    p._move = lambda pos: moves.append(tuple(pos))
    evs = [{"type": "wait", "ms": 30, "delay": 0},
           {"type": "script", "path": "sub.json", "wait": True, "delay": 0}]
    assert p.start(evs, 1, 4.0, script_dir=tmp)
    wait_player(p)
    assert moves == [(30, 40)], moves
    return "wait + script node ok"


def test_parsec_bundle():
    from core import vdisplay_parsec as vp
    assert vp.driver_files_ok(), vp.driver_dir()
    st = vp.status()
    assert "installed" in st and "active" in st, st
    return "driver files ok, installed=%s active=%s" % (st["installed"], st["active"])



def test_wheel_action():
    tmp = Path(tempfile.mkdtemp(prefix="kmg_test_"))
    frame = make_frame()
    tpl_path = tmp / "icon.png"
    save_png(frame[60:91, 80:121].copy(), tpl_path)
    origin = screen.grab
    origin2 = player_mod.grab
    old_wheel = player_mod.mouse_wheel
    calls = []
    screen.grab = lambda rect: frame.copy()
    player_mod.grab = screen.grab
    player_mod.mouse_wheel = lambda d: calls.append(d)
    try:
        p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
        p.dry_run = False
        p._move = lambda pos: None
        ev = {"type": "monitor", "name": "wheel", "region": [0, 0, 200, 150],
              "template": str(tpl_path), "threshold": 0.9, "poll_ms": 30,
              "timeout_ms": 1000, "multiscale": False, "hit_action": "mouse",
              "click_button": "middle", "click_style": "wheel_down", "wheel_amount": 4,
              "wheel_interval_ms": 0, "click_mode": "center"}
        assert p.start([ev], 1, 4.0, script_dir=tmp)
        wait_player(p)
        assert calls == [-120, -120, -120, -120], calls
    finally:
        screen.grab = origin
        player_mod.grab = origin2
        player_mod.mouse_wheel = old_wheel
    return "wheel down x4 ok"


def test_wheel_multi_action():
    from core.actions import ActionContext, execute_actions
    from core.screen import MatchResult
    import core.actions as actions_mod
    calls = []
    old = actions_mod.mouse_wheel
    actions_mod.mouse_wheel = lambda d: calls.append(d)
    try:
        class FP:
            dry_run = False
            _pressed_buttons = set()
            _stop = player_mod.threading.Event()
            _paused = player_mod.threading.Event()
            def _wait(self, ms):
                return True
        ctx = ActionContext("r", MatchResult(1.0, 100, 100, 20, 20), (0, 0, 200, 200), None, Path("."), {})
        r = execute_actions(FP(), [{"type": "wheel", "direction": "up", "amount": 2,
                                    "interval_ms": 0, "position": "center"}], ctx)
        assert r == "ok" and calls == [120, 120], (r, calls)
    finally:
        actions_mod.mouse_wheel = old
    return "multi-icon wheel ok"


def test_keygrab_names():
    from core.keygrab import combo_text, vk_name
    assert vk_name(0x09) == "tab" and vk_name(0x41) == "a" and vk_name(0x70) == "f1"
    assert combo_text({0x12, 0x09}, 0x09) == "alt+tab"
    assert combo_text({0x11, 0x41}, 0x41) == "ctrl+a"
    return "alt+tab / ctrl+a ok"


def test_monitor_profile_wheel_roundtrip():
    from core.monitor import MonitorProfile
    p = MonitorProfile.from_dict({"click_style": "wheel", "wheel_dir": "down",
                                  "wheel_amount": 7, "wheel_interval_ms": 25})
    d = p.to_dict()
    assert d["click_style"] == "wheel_down" and d["click_button"] == "middle", d
    assert d["wheel_amount"] == 7 and d["wheel_interval_ms"] == 25, d
    p2 = MonitorProfile.from_dict({"click_button": "middle", "click_style": "single"})
    assert p2.click_button == "middle" and p2.click_style == "single", p2
    return "profile wheel roundtrip/migration ok"



def test_window_capture():
    import tkinter as tk
    from core.capture import list_windows, make_source
    root = tk.Tk()
    root.title("WizFlowCaptureTest")
    root.geometry("600x400+120+120")
    cv = tk.Canvas(root, bg="#101820", highlightthickness=0)
    cv.pack(fill="both", expand=True)
    cv.create_rectangle(40, 40, 100, 80, fill="#00ff00", outline="")
    cv.create_rectangle(45, 45, 55, 55, fill="#ff0000", outline="")
    try:
        for _ in range(20):
            root.update(); time.sleep(0.02)
        wins = [w for w in list_windows() if w.title == "WizFlowCaptureTest"]
        assert wins, "window not found"
        w = wins[0]
        tmp = Path(tempfile.mkdtemp(prefix="kmg_cap_"))
        tpl = np.zeros((40, 60, 3), np.uint8)
        tpl[:, :] = (0, 255, 0)
        tpl[5:15, 5:15] = (0, 0, 255)
        tplp = tmp / "tpl.png"
        save_png(tpl, tplp)
        results = {}
        for mode in ("window", "window_gdi"):
            src = make_source({"capture_mode": mode, "window_hwnd": w.hwnd})
            try:
                frame = src.grab((0, 0, min(600, w.width), min(400, w.height)))
                res = TemplateMatcher().find(frame, str(tplp), 0.9, False)
                results[mode] = res.center
            finally:
                src.close()
        for mode, center in results.items():
            assert abs(center[0] - 70) <= 3 and abs(center[1] - 60) <= 3, (mode, center)
        return "wgc/gdi center=%s" % results
    finally:
        root.destroy()

def test_supervisor_edges():
    import core.supervisor as sup_mod
    from core.supervisor import ScriptSupervisor

    tmp = Path(tempfile.mkdtemp(prefix="kmg_sup_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "sup.png"
    save_png(tpl, tpl_path)

    state = {"present": False}

    class FakeSource:
        origin = (0, 0)

        def grab(self, region):
            return frame.copy() if state["present"] else np.zeros_like(frame)

        def close(self):
            pass

    orig = sup_mod.make_source
    sup_mod.make_source = lambda cfg: FakeSource()
    actions = []
    cfg = {
        "enabled": True, "template": str(tpl_path), "threshold": 0.9,
        "poll_ms": 10, "present_ms": 0, "absent_ms": 0, "cooldown_ms": 0,
        "appear": "pause", "disappear": "resume", "run_script": "",
        "region": [0, 0, 200, 150], "capture_mode": "screen",
        "window_hwnd": 0, "window_title": "", "window_class": "",
        "window_process": "",
    }
    s = ScriptSupervisor(lambda: dict(cfg), lambda a, t: actions.append(a))
    try:
        s.start()
        state["present"] = True
        end = time.time() + 3
        while time.time() < end and not s.status()["present"]:
            time.sleep(0.02)
        assert s.status()["present"] is True, s.status()
        state["present"] = False
        end = time.time() + 3
        while time.time() < end and s.status()["present"]:
            time.sleep(0.02)
        time.sleep(0.1)
        assert s.status()["present"] is False, s.status()
        assert actions[:2] == ["pause", "resume"], actions
        return "appear/disappear fired %s" % actions[:2]
    finally:
        s.stop()
        s.join(timeout=2)
        sup_mod.make_source = orig


def test_pause_reasons():
    p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
    p.dry_run = True
    p.start([{"type": "wait", "ms": 3000}], 1, 1.0)
    try:
        assert p.pause("rule:A")
        assert p.pause("rule:B")
        assert p.paused
        p.resume("rule:A")
        assert p.paused, "still paused by rule:B"
        p.resume("rule:B")
        assert not p.paused
        p.resume(None)
        return "pause reasons ok"
    finally:
        p.stop()
        p.wait_stopped(2)


def test_inline_node_actions():
    import core.player as player_mod

    tmp = Path(tempfile.mkdtemp(prefix="kmg_inline_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "tpl.png"
    save_png(tpl, tpl_path)
    sub = tmp / "sub.json"
    ScriptDoc([{"type": "wait", "ms": 10}], sub).save()

    class FakeSource:
        origin = (0, 0)
        def __init__(self, img):
            self.img = img
        def grab(self, rect):
            return self.img.copy()
        def close(self):
            pass

    statuses = []
    orig = player_mod.make_source
    try:
        player_mod.make_source = lambda ev: FakeSource(frame)
        p = Player(TemplateMatcher(), lambda t, pr: statuses.append(t), lambda r: None)
        p.dry_run = True
        p.current_script = tmp / "main.json"
        ev = {"type": "monitor", "name": "m", "region": [0, 0, 200, 150],
              "template": str(tpl_path), "threshold": 0.9, "wait_mode": "once",
              "on_hit": [{"type": "script", "op": "run", "script": str(sub)}],
              "on_miss": [{"type": "script", "op": "stop"}]}
        assert p._exec_events([ev], None, top_level=True)
        assert any("运行子脚本" in s for s in statuses), statuses

        player_mod.make_source = lambda ev: FakeSource(np.zeros_like(frame))
        statuses.clear()
        ev2 = dict(ev)
        ev2["on_hit"] = []
        ev2["on_miss"] = []
        assert p._exec_events([ev2], None, top_level=True)
        assert any("未命中" in s for s in statuses), statuses
        return "inline hit/miss ok"
    finally:
        player_mod.make_source = orig


def test_background_rules():
    import core.rules as rules_mod
    from core.rules import BackgroundRuleEngine

    tmp = Path(tempfile.mkdtemp(prefix="kmg_rules_"))
    frame = make_frame()
    tpl = frame[60:91, 80:121].copy()
    tpl_path = tmp / "tpl.png"
    save_png(tpl, tpl_path)
    state = {"on": False}

    class FakeSource:
        origin = (0, 0)
        def grab(self, rect):
            return frame.copy() if state["on"] else np.zeros_like(frame)
        def close(self):
            pass

    cfg = {
        "multi_monitor": {
            "region": [0, 0, 200, 150],
            "capture_mode": "screen",
            "poll_ms": 30,
            "rules": [
                {"id": "A", "name": "A", "enabled": True, "resident": True, "priority": 90,
                 "template": str(tpl_path), "threshold": 0.9, "roi": [],
                 "present_ms": 0, "absent_ms": 0, "cooldown_ms": 0,
                 "actions": [{"type": "script", "op": "run", "target": "script",
                              "path": str(tmp / "s1.json"), "busy": "switch"}],
                 "miss_actions": []},
                {"id": "B", "name": "B", "enabled": True, "resident": True, "priority": 80,
                 "template": str(tpl_path), "threshold": 0.9, "roi": [],
                 "present_ms": 0, "absent_ms": 0, "cooldown_ms": 0,
                 "actions": [{"type": "script", "op": "pause", "target": "current"}],
                 "miss_actions": [{"type": "script", "op": "resume", "target": "current"}]},
            ],
            "links": [],
            "on_none_present": [{"type": "script", "op": "resume", "target": "current"}],
            "grace_ms": 80,
        },
    }
    actions = []
    orig = rules_mod.make_source
    rules_mod.make_source = lambda rule: FakeSource()
    eng = BackgroundRuleEngine(lambda: cfg, lambda rid, act: actions.append((rid, act)))
    try:
        eng.start()
        state["on"] = True
        end = time.time() + 3
        while time.time() < end:
            ops = {a.get("op") for _rid, a in actions}
            if "run" in ops and "pause" in ops:
                break
            time.sleep(0.03)
        ops = {a.get("op") for _rid, a in actions}
        assert "run" in ops and "pause" in ops, actions
        state["on"] = False
        end = time.time() + 3
        while time.time() < end:
            if any(a.get("op") == "resume" for _rid, a in actions):
                break
            time.sleep(0.03)
        assert any(a.get("op") == "resume" for _rid, a in actions), actions
        return "rule hit/miss actions ok"
    finally:
        eng.stop()
        eng.join(timeout=2)
        rules_mod.make_source = orig


def test_background_rule_modes():
    """后台常驻规则必须遵循 match_mode / 每轮上限 / 优先级顺序。"""
    import core.rules as rules_mod
    from core.rules import BackgroundRuleEngine

    tmp = Path(tempfile.mkdtemp(prefix="kmg_bg_modes_"))
    base = np.zeros((160, 280, 3), np.uint8)
    cv2.rectangle(base, (20, 20), (80, 80), (0, 220, 255), -1)
    cv2.putText(base, "A", (35, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
    cv2.rectangle(base, (170, 60), (250, 140), (80, 220, 80), -1)
    cv2.putText(base, "B", (195, 115), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
    ta = tmp / "a.png"
    tb = tmp / "b.png"
    save_png(base[20:81, 20:81], ta)
    save_png(base[60:141, 170:251], tb)
    only_a = np.zeros_like(base)
    only_a[20:81, 20:81] = base[20:81, 20:81]
    both = base

    def mk_rule(rid, tpl, prio):
        return {
            "id": rid, "name": rid, "enabled": True, "resident": True,
            "priority": prio, "template": str(tpl), "templates": [str(tpl)],
            "threshold": 0.9, "roi": [], "present_ms": 0, "absent_ms": 0,
            "cooldown_ms": 0, "miss_cooldown_ms": 0,
            "fires_per_present": 1, "fires_per_absence": 1,
            "actions": [{"type": "notify", "text": rid}],
            "miss_actions": [],
        }

    class FakeSource:
        origin = (0, 0)
        def __init__(self, state):
            self.state = state
        def grab(self, rect):
            return self.state["frame"].copy()
        def close(self):
            pass

    def make_cfg(mode, limit, rules, links=None):
        return {"multi_monitor": {
            "region": [0, 0, 280, 160], "capture_mode": "screen", "poll_ms": 20,
            "match_mode": mode, "max_actions_per_tick": limit,
            "rules": rules, "links": links or [],
            "on_none_present": [], "grace_ms": 50,
        }}

    def run_case(mode, limit, order="AB", frame=None):
        state = {"frame": both if frame is None else frame}
        rs = [mk_rule("A", ta, 90), mk_rule("B", tb, 80)]
        if order == "BA":
            rs.reverse()
        cfg = make_cfg(mode, limit, rs)
        acts = []
        orig = rules_mod.make_source
        rules_mod.make_source = lambda _g: FakeSource(state)
        eng = BackgroundRuleEngine(lambda: cfg,
                                   lambda rid, act: acts.append((rid, act.get("text"))))
        try:
            eng.start()
            time.sleep(0.45)
        finally:
            eng.stop()
            eng.join(timeout=2)
            rules_mod.make_source = orig
        return acts

    # 每轮上限=1 时，先执行优先级高的 A（即使规则列表顺序是 B、A）
    acts = run_case("any", 1, order="BA")
    assert acts and acts[0][0] == "A", acts

    # 不限次数时按优先级顺序执行 A → B
    acts = run_case("any", 0, order="BA")
    assert [a[0] for a in acts] == ["A", "B"], acts

    acts = run_case("priority", 0, order="BA")
    assert [a[0] for a in acts] == ["A", "B"], acts

    # 全部满足：只有 A 时不能执行
    acts = run_case("all", 0, frame=only_a)
    assert acts == [], acts

    # 全部满足：A、B 同时存在时两者都执行
    acts = run_case("all", 0, frame=both)
    assert {a[0] for a in acts} == {"A", "B"}, acts

    # 顺序满足：A 先出现先执行，B 后出现再执行
    state = {"frame": only_a}
    rs = [mk_rule("A", ta, 90), mk_rule("B", tb, 80)]
    cfg = make_cfg("sequence", 0, rs)
    acts = []
    orig = rules_mod.make_source
    rules_mod.make_source = lambda _g: FakeSource(state)
    eng = BackgroundRuleEngine(lambda: cfg,
                               lambda rid, act: acts.append((rid, act.get("text"))))
    try:
        eng.start()
        end = time.time() + 1.5
        while time.time() < end and not acts:
            time.sleep(0.02)
        assert [a[0] for a in acts] == ["A"], acts
        state["frame"] = both
        end = time.time() + 1.5
        while time.time() < end and len(acts) < 2:
            time.sleep(0.02)
        assert [a[0] for a in acts] == ["A", "B"], acts
    finally:
        eng.stop()
        eng.join(timeout=2)
        rules_mod.make_source = orig

    # 关联组 all 的组级动作只执行一次，不再执行成员动作
    state = {"frame": both}
    rs = [mk_rule("A", ta, 90), mk_rule("B", tb, 80)]
    link = {"id": "g1", "name": "g1", "type": "all", "members": ["A", "B"],
            "priority": 10, "timeout_ms": 3000,
            "actions": [{"type": "notify", "text": "LINK"}]}
    cfg = make_cfg("any", 0, rs, [link])
    acts = []
    orig = rules_mod.make_source
    rules_mod.make_source = lambda _g: FakeSource(state)
    eng = BackgroundRuleEngine(lambda: cfg,
                               lambda rid, act: acts.append((rid, act.get("text"))))
    try:
        eng.start()
        time.sleep(0.45)
    finally:
        eng.stop()
        eng.join(timeout=2)
        rules_mod.make_source = orig
    assert acts == [("g1", "LINK")], acts

    # 关联组 all 未配置组级动作时，执行各成员自己的动作
    state = {"frame": both}
    rs = [mk_rule("A", ta, 90), mk_rule("B", tb, 80)]
    link = {"id": "g2", "name": "g2", "type": "all", "members": ["A", "B"],
            "priority": 10, "timeout_ms": 3000, "actions": []}
    cfg = make_cfg("any", 0, rs, [link])
    acts = []
    orig = rules_mod.make_source
    rules_mod.make_source = lambda _g: FakeSource(state)
    eng = BackgroundRuleEngine(lambda: cfg,
                               lambda rid, act: acts.append((rid, act.get("text"))))
    try:
        eng.start()
        time.sleep(0.45)
    finally:
        eng.stop()
        eng.join(timeout=2)
        rules_mod.make_source = orig
    assert {a[0] for a in acts} == {"A", "B"}, acts

    # 无效模板规则不参与 all，避免整组永久卡死
    state = {"frame": only_a}
    rs = [mk_rule("A", ta, 90), mk_rule("BAD", tmp / "missing.png", 99)]
    cfg = make_cfg("all", 0, rs)
    acts = []
    orig = rules_mod.make_source
    rules_mod.make_source = lambda _g: FakeSource(state)
    eng = BackgroundRuleEngine(lambda: cfg,
                               lambda rid, act: acts.append((rid, act.get("text"))))
    try:
        eng.start()
        time.sleep(0.45)
    finally:
        eng.stop()
        eng.join(timeout=2)
        rules_mod.make_source = orig
    assert [a[0] for a in acts] == ["A"], acts

    return "any/priority/all/sequence/link ok"

def test_template_path_resolution():
    from core.monitor_rules import resolve_rule_templates, rule_has_template
    from core.screen import resolve_image_path

    tmp = Path(tempfile.mkdtemp(prefix="kmg_path_"))
    save_png(np.zeros((20, 20, 3), np.uint8), tmp / "tiny.png")
    assert Path(resolve_image_path("tiny.png", (tmp,))).is_file()
    rule = {"template": "tiny.png", "templates": []}
    resolved = resolve_rule_templates(rule, (tmp,))
    assert Path(resolved["template"]).is_file()
    assert rule_has_template(resolved, (tmp,))
    assert not rule_has_template({"template": "missing.png", "templates": []}, (tmp,))
    return "relative/base-dir resolution ok"


def test_input_actions():
    from core.actions import action_summary, execute_input
    assert execute_input({"type": "click", "button": "left", "clicks": 2,
                          "hold_ms": 1, "interval_ms": 0, "position": "center"},
                         (10, 10), dry_run=True) == "ok"
    assert execute_input({"type": "wheel", "direction": "down", "amount": 2,
                          "interval_ms": 0}, (10, 10), dry_run=True) == "ok"
    assert execute_input({"type": "key", "keys": "ctrl+a", "hold_ms": 1},
                         dry_run=True) == "ok"
    assert execute_input({"type": "script", "op": "run"}, dry_run=True) == "script"
    assert "鼠标" in action_summary({"type": "click"})
    assert "键盘" in action_summary({"type": "key", "keys": "a"})
    return "click/wheel/key dry-run ok"


def test_window_geometry():
    from core.window_geometry import rect_visible_enough, center_on_primary, primary_work_area
    rects = [(0, 0, 1920, 1080), (1920, 0, 1280, 1024)]
    assert rect_visible_enough(100, 100, 1200, 860, rects)
    assert not rect_visible_enough(5000, 5000, 1200, 860, rects)
    assert rect_visible_enough(1800, 200, 1200, 860, rects)
    px, py, pw, ph = primary_work_area()
    x, y = center_on_primary(1200, 860)
    assert px <= x <= px + pw and py <= y <= py + ph
    return "visible/center ok"


def test_hotkey_conflicts():
    from core.hotkeys import normalize_hotkey, hotkey_conflicts
    assert normalize_hotkey(" f9 ") == "F9"
    dup = hotkey_conflicts([("启动/暂停", "F9"), ("停止", "f9"), ("录制", "F10")])
    assert list(dup) == ["F9"] and len(dup["F9"]) == 2
    assert hotkey_conflicts([("a", "F6"), ("b", "F7")]) == {}
    return "case-insensitive conflict ok"


def test_standalone_modifier_roundtrip():
    from app.event_editor import build_key_events
    from core.hotkeys import parse_hotkey

    assert parse_hotkey("alt") is None
    assert parse_hotkey("alt", allow_modifier_only=True) == (0, 0x12)
    evs = build_key_events("alt", "按下", 40, 750.5)
    assert evs and len(evs) == 1, evs
    assert evs[0]["action"][:2] == [0x12, "alt"], evs
    assert evs[0]["delay"] == 750.5, evs

    combo = build_key_events("alt+a", "按下并抬起", 40, 0)
    assert [e["action_type"] for e in combo] == ["key down", "key down", "key up", "key up"], combo
    assert [e["action"][0] for e in combo] == [0x12, 65, 65, 0x12], combo

    p = Player(TemplateMatcher(), lambda *_a: None, lambda *_a: None)
    delays, events = [], []
    p._wait = lambda ms: delays.append(float(ms)) or True
    p._exec_event = lambda ev, _anchor: events.append(ev)
    assert p._exec_events(evs, None)
    assert delays == [750.5], delays
    assert events == evs, events
    return "standalone modifiers + delay playback ok"


def test_mouse_click_delay_roundtrip():
    from types import SimpleNamespace
    from app.event_editor import EventEditorDialog, KIND_CLICK

    class Value:
        def __init__(self, value):
            self.value = value
        def get(self):
            return self.value

    fake = SimpleNamespace(
        vars={"button": Value("左键"), "mode": Value("单击"),
              "x": Value("10"), "y": Value("20")},
        _num=lambda key, default=0: float(fake.vars[key].get()) if key in fake.vars else default,
    )
    evs = EventEditorDialog._build_events(fake, KIND_CLICK, 333.5)
    assert [e["action_type"] for e in evs] == ["mouse left down", "mouse left up"], evs
    assert [e["delay"] for e in evs] == [333.5, 0], evs

    p = Player(TemplateMatcher(), lambda *_a: None, lambda *_a: None)
    waits, events = [], []
    p._wait = lambda ms: waits.append(float(ms)) or True
    p._exec_event = lambda ev, _anchor: events.append(ev)
    assert p._exec_events(evs, None)
    assert waits == [333.5], waits
    assert len(events) == 2, events

    fake_up = SimpleNamespace(
        vars={"button": Value("左键"), "mode": Value("抬起"),
              "x": Value("10"), "y": Value("20")},
    )
    fake_up._num = lambda key, default=0: float(fake_up.vars[key].get()) if key in fake_up.vars else default
    up_evs = EventEditorDialog._build_events(fake_up, KIND_CLICK, 777.5)
    assert len(up_evs) == 1 and up_evs[0]["action_type"] == "mouse left up", up_evs
    assert up_evs[0]["delay"] == 777.5, up_evs
    return "mouse click/up delay save + playback ok"


def test_group_node_preview_is_applied():
    from types import SimpleNamespace
    from app.event_editor import EventEditorDialog, KIND_GROUP

    warnings = []
    group = {
        "name": "测试监控组",
        "region": [0, 0, 100, 100],
        "poll_ms": 150,
        "rules": [{"id": "r1", "name": "规则1", "template": "icons/test.png"}],
    }
    fake = SimpleNamespace(
        event=None,
        _group_preview=group,
        _warn=lambda text: warnings.append(text),
    )
    evs = EventEditorDialog._build_events(fake, KIND_GROUP, 12.5)
    assert not warnings, warnings
    assert evs and evs[0]["type"] == "monitor_group", evs
    assert evs[0]["delay"] == 12.5, evs
    assert len(evs[0]["rules"]) == 1, evs
    return "group node preview creates one monitor step"


def test_single_rule_insert_uses_once():
    from app.page_monitor import MonitorPageMixin

    captured = {}

    class Fake:
        multi_group = {"region": [0, 0, 100, 100], "poll_ms": 150}
        def _rules(self):
            return [{"id": "r1", "name": "R1", "template": "icons/a.png",
                     "actions": [{"type": "click", "clicks": 1}]}]
        def _insert_multi_group(self, group):
            captured.update(group)

    MonitorPageMixin._insert_rule(Fake(), "r1")
    assert "run_mode" not in captured, captured
    assert "timeout_ms" not in captured, captured
    assert captured.get("exec_policy", {}).get("run_mode") == "once", captured
    assert captured.get("exec_policy", {}).get("timeout_ms") == 8000, captured
    assert captured.get("exec_policy", {}).get("on_timeout") == "continue", captured
    return "single rule insert is one-shot"


def test_hud_notice_click_collapse():
    from types import SimpleNamespace
    from app.hud import HudWindow

    calls = []

    class Fake:
        click_through = False
        _notice_text = "notice"
        _notice_hide_job = "timer"
        _drag = None
        def after_cancel(self, job):
            calls.append(("cancel", job))
        def _collapse_notice(self):
            calls.append(("collapse", self._notice_text))

    obj = Fake()
    obj._notice_click = lambda: HudWindow._notice_click(obj)
    result = HudWindow._drag_start(obj, SimpleNamespace(y=125, x_root=1, y_root=2))
    assert result == "break", result
    assert obj._drag is None
    assert calls == [("cancel", "timer"), ("collapse", "notice")], calls
    return "notice click collapses without dragging"


def test_vdd_residual_cleanup():
    from core import vdisplay_parsec as vp

    devices_text = """实例 ID: ROOT\\DISPLAY\\0002
Device Description: Parsec Virtual Display Adapter
Class Name: Display

Instance ID: ROOT\\DISPLAY\\0001
Device Description: Another Display
Class Name: Display
"""
    drivers_text = """Published Name: oem117.inf
Original Name: mm.inf
Provider Name: Parsec Cloud, Inc.
Class Name: Display

Published Name: oem112.inf
Original Name: nv_dispi.inf
Provider Name: NVIDIA
"""
    devices, packages = vp._parse_pnputil_residuals(devices_text, drivers_text)
    assert devices == ["ROOT\\DISPLAY\\0002"], devices
    assert packages == ["oem117.inf"], packages

    tmp = Path(tempfile.mkdtemp(prefix="kmg_vdd_"))
    (tmp / "driver").mkdir()
    (tmp / "nefconw.exe").write_bytes(b"")
    (tmp / "driver" / "mm.inf").write_bytes(b"")
    before = {"devices": devices, "packages": packages, "installed": True,
              "active": 1, "error": ""}
    after = {"devices": [], "packages": [], "installed": False, "active": 0, "error": ""}
    responses = [before, after]
    commands = []
    originals = {}
    try:
        originals["driver_dir"] = vp.driver_dir
        originals["ensure_off"] = vp.ensure_off
        originals["residual_info"] = vp.residual_info
        originals["_run_driver_commands"] = vp._run_driver_commands
        originals["log"] = vp.log
        originals["sleep"] = vp.time.sleep
        vp.driver_dir = lambda: tmp
        vp.ensure_off = lambda wait_ms=1200: None
        vp.residual_info = lambda: responses.pop(0)
        vp._run_driver_commands = lambda cmds, tag: (commands.extend(cmds), (0, ""))[1]
        vp.log = lambda *_a, **_k: None
        vp.time.sleep = lambda _s: None
        err = vp.cleanup_driver()
    finally:
        vp.driver_dir = originals["driver_dir"]
        vp.ensure_off = originals["ensure_off"]
        vp.residual_info = originals["residual_info"]
        vp._run_driver_commands = originals["_run_driver_commands"]
        vp.log = originals["log"]
        vp.time.sleep = originals["sleep"]
    assert err == "", err
    flat = [" ".join(cmd) for cmd in commands]
    assert any("--remove-device-node" in c for c in flat), flat
    assert any("/delete-driver oem117.inf /uninstall /force" in c for c in flat), flat
    return "VDD residual parse + cleanup ok"


def test_single_instance_activation_event():
    import threading
    from core.single_instance import signal_primary, start_listener, stop_listener

    seen = threading.Event()
    import uuid
    event_name = "WizFlow.Test." + uuid.uuid4().hex
    assert start_listener(seen.set, name=event_name), "listener failed to start"
    try:
        assert signal_primary(name=event_name), "activation event signal failed"
        assert seen.wait(2.0), "activation callback not received"
    finally:
        stop_listener()
    return "named activation event ok"


def test_player_trace_callback():
    traces = []
    p = Player(TemplateMatcher(), lambda *_a: None, lambda *_a: None, traces.append)
    events = [{"type": "wait", "ms": 1, "delay": 0}]
    assert p.start(events, 1, 20.0)
    wait_player(p)
    assert any(t.get("state") == "running" and t.get("step") == 1 for t in traces), traces
    assert any(t.get("state") == "done" for t in traces), traces
    return "player trace loop/step/done ok"


def test_execution_policy_defaults():
    from core.monitor_rules import (DEFAULT_EXEC_POLICY, apply_exec_policy,
                                    exec_policy_from_group, normalize_exec_policy)

    assert normalize_exec_policy() == DEFAULT_EXEC_POLICY
    nested = exec_policy_from_group({"exec_policy": {
        "run_mode": "once", "timeout_ms": 0, "on_timeout": "continue"}})
    assert nested == {"run_mode": "once", "timeout_ms": 0, "on_timeout": "continue"}, nested
    group = {}
    apply_exec_policy(group, {"run_mode": "once", "timeout_ms": 3500,
                              "on_timeout": "stop_script"})
    assert "run_mode" not in group and "timeout_ms" not in group, group
    assert group["exec_policy"]["run_mode"] == "once", group
    assert group["exec_policy"]["timeout_ms"] == 3500, group
    assert group["exec_policy"]["on_timeout"] == "stop_script", group
    return "execution policy defaults + legacy mapping ok"


def test_control_char_key_names():
    from app.event_editor import combo_from_action, pretty_combo
    from core.hotkeys import parse_hotkey
    from core.keynames import normalize_key_name

    assert normalize_key_name(86, "\x16") == "v"
    assert normalize_key_name(67, "\x03") == "c"
    combo_v = combo_from_action([86, "\x16", 0])
    combo_c = combo_from_action([67, "\x03", 0])
    assert combo_v == "v" and combo_c == "c", (combo_v, combo_c)
    assert pretty_combo(combo_v) == "V" and parse_hotkey(combo_v)
    assert pretty_combo(combo_c) == "C" and parse_hotkey(combo_c)
    return "Ctrl+V/C control characters normalize to V/C"


def test_script_node_recursion_guard():
    import json
    tmp = Path(tempfile.mkdtemp(prefix="wf_rec_"))
    path = tmp / "self.json"
    path.write_text(json.dumps({
        "format": "wizflow/1", "screen": [1920, 1080], "meta": {},
        "scripts": [{"type": "script", "path": str(path), "delay": 0}]
    }), encoding="utf-8")
    statuses = []
    p = Player(TemplateMatcher(), lambda t, _pr: statuses.append(t), lambda _r: None)
    p.dry_run = True
    assert p.start([{"type": "script", "path": str(path), "delay": 0}], 1, 20.0,
                   script_dir=tmp)
    wait_player(p)
    assert any("自引用" in s for s in statuses), statuses
    return "script node recursion guard"


def test_monitor_error_stops_player():
    alerts = []
    reasons = []
    p = Player(TemplateMatcher(), lambda *_a: None, reasons.append,
               on_alert=lambda level, text: alerts.append((level, text)))
    p.dry_run = True
    ev = {"type": "monitor_group", "name": "bad", "delay": 0,
          "region": [0, 0, 0, 0], "poll_ms": 20,
          "exec_policy": {"run_mode": "once", "timeout_ms": 500,
                          "on_timeout": "continue"},
          "rules": [], "links": []}
    assert p.start([ev], 1, 1.0)
    wait_player(p)
    assert reasons == ["monitor_error"], reasons
    assert alerts and alerts[0][0] == "error", alerts
    return "monitor error stops playback and alerts"


def test_hud_trace_format():
    from app.hud import CARD_H, HudWindow

    assert CARD_H == 120, CARD_H
    text = HudWindow._format_trace(None, {
        "state": "running", "loop": 2, "loop_total": 0,
        "step": 6, "step_total": 22, "detail": "鼠标左键按下 (832,454)",
    })
    assert "第2轮" in text and "06/22" in text and "鼠标左键按下" in text, text
    paused = HudWindow._format_trace(None, {
        "state": "paused", "loop": 1, "step": 21, "step_total": 22,
        "detail": "监控等待 规则3",
    })
    assert "第1轮" in paused and "21/22" in paused, paused
    return "HUD trace formatting ok"


def test_adaptive_poll_and_multiscale_defaults():
    from core.rules import RuleState, effective_poll_ms
    from core.monitor_rules import DEFAULTS_GROUP, DEFAULTS_RULE

    rule = {"poll_ms": 0}
    group = {"poll_ms": 150}
    state = RuleState(miss_since=100.0)
    assert effective_poll_ms(rule, group, state, 104.0) == 150
    assert effective_poll_ms(rule, group, state, 106.0) == 250
    assert effective_poll_ms(rule, group, state, 131.0) == 500
    state.present = True
    assert effective_poll_ms(rule, group, state, 131.0) == 150
    state.present = False
    assert effective_poll_ms(rule, {"poll_ms": 150, "adaptive_poll": False}, state, 131.0) == 150
    assert DEFAULTS_RULE["multiscale"] is False
    assert DEFAULTS_GROUP["adaptive_poll"] is True
    return "adaptive backoff + multiscale default off ok"


def test_monitor_steps_use_regions_sequentially():
    class FakeEngine:
        def __init__(self, _matcher):
            pass
        def run(self, ev, player, script_dir, stop_event, pause_event, on_status):
            seen.append(("start", list(ev.get("region") or [])))
            time.sleep(0.02)
            seen.append(("end", list(ev.get("region") or [])))
            return "ok"

    original = player_mod.MonitorEngine
    seen = []
    done = []
    player_mod.MonitorEngine = FakeEngine
    try:
        p = Player(TemplateMatcher(), lambda *_: None, done.append)
        p.dry_run = True
        events = [
            {"type": "monitor_group", "region": [10, 20, 300, 200], "rules": [], "links": [],
             "exec_policy": {"run_mode": "once", "timeout_ms": 1000, "on_timeout": "continue"}},
            {"type": "monitor_group", "region": [500, 600, 400, 300], "rules": [], "links": [],
             "exec_policy": {"run_mode": "once", "timeout_ms": 1000, "on_timeout": "continue"}},
        ]
        assert p.start(events, 1, 10.0, script_dir=".")
        deadline = time.time() + 3
        while p.running and time.time() < deadline:
            time.sleep(0.01)
    finally:
        player_mod.MonitorEngine = original
    assert seen == [
        ("start", [10, 20, 300, 200]), ("end", [10, 20, 300, 200]),
        ("start", [500, 600, 400, 300]), ("end", [500, 600, 400, 300]),
    ], seen
    assert done == ["finished"], done
    return "monitor regions run sequentially"


def test_monitor_action_nested_script_dispatch():
    class FakePlayer:
        def __init__(self):
            self._stop = threading.Event()
            self.calls = []
        def _resolve_path(self, name):
            return Path(name)
        def _run_sub_script(self, sp, anchor=None, wait=True, shift_anchor=None):
            self.calls.append((str(sp), anchor, wait, shift_anchor))
            return True

    from core.actions import ActionContext, execute_actions
    from core.screen import MatchResult
    p = FakePlayer()
    ctx = ActionContext("rule", MatchResult(1.0, 100, 200, 20, 20),
                        (0, 0, 300, 300), None, Path("."), {})
    result = execute_actions(
        p, [{"type": "script", "op": "run", "script": "D.json",
             "wait": True, "anchor": [80, 180]}], ctx)
    assert result == "ok", result
    assert p.calls == [("D.json", (110, 210), True, (80, 180))], p.calls
    return "nested script dispatch ok"


def test_rule_regions_are_independent_and_compacted():
    from core.monitor_rules import normalize_monitor_group

    group = normalize_monitor_group({
        "region": [0, 0, 1000, 800],
        "rules": [
            {"id": "a", "region": [10, 20, 100, 50], "templates": ["a.png"]},
            {"id": "b", "region": [500, 600, 80, 70], "templates": ["b.png"]},
        ],
    })
    assert group["region"] == [10, 20, 570, 650], group["region"]
    assert group["rules"][0]["region"] == [10, 20, 100, 50]
    assert group["rules"][1]["region"] == [500, 600, 80, 70]
    assert group["rules"][0]["roi"] == []

    legacy = normalize_monitor_group({
        "region": [100, 200, 300, 200],
        "rules": [{"id": "old", "roi": [10, 20, 50, 40], "templates": ["a.png"]}],
    })
    assert legacy["region"] == [110, 220, 50, 40], legacy["region"]
    assert legacy["rules"][0]["region"] == [110, 220, 50, 40]
    return "independent rule regions + legacy migration ok"


def test_match_rule_uses_own_region_crop():
    from core.monitor_rules import match_rule, normalize_rule
    from core.screen import MatchResult

    class FakeMatcher:
        def __init__(self):
            self.shapes = []

        def find(self, frame, template, threshold, multiscale):
            self.shapes.append(frame.shape)
            return MatchResult(0.9, 2, 3, 10, 10)

    matcher = FakeMatcher()
    frame = np.zeros((200, 300, 3), np.uint8)
    rule = normalize_rule({
        "templates": ["x.png"], "region": [150, 250, 50, 40],
        "threshold": 0.8, "multiscale": False,
    })
    res = match_rule(matcher, frame, [100, 200, 300, 200], rule)
    assert matcher.shapes == [(40, 50, 3)], matcher.shapes
    assert (res.x, res.y) == (152, 253), (res.x, res.y)
    return "rule-local region crop ok"


def test_mouse_click_modes_include_double_and_long_press():
    from app.rules_window import CLICK_COUNTS, CLICK_MODES, TYPE_NAMES
    assert TYPE_NAMES["click"] == "鼠标点击", TYPE_NAMES["click"]
    assert CLICK_MODES == ("单击", "双击", "三击", "长按"), CLICK_MODES
    assert CLICK_COUNTS == {"单击": 1, "双击": 2, "三击": 3}, CLICK_COUNTS
    return "mouse click modes + long press ok"


def test_text_match_contains_and_not_contains():
    from unittest.mock import patch
    from core.monitor_rules import match_rule, normalize_rule
    from core.ocr import OcrLine, OcrResult
    from core.text_match import normalize_text

    assert normalize_text(" Zhang  三：AB12x\n", True) == "zhang三:ab12x"
    frame = np.zeros((80, 200, 3), np.uint8)
    region = [10, 20, 200, 80]
    ocr_result = OcrResult(
        "Name: ALICE  ID: AB12X",
        [OcrLine("Name: ALICE  ID: AB12X", 5, 6, 120, 24)],
        "zh-Hans-CN", 5.0,
    )
    rule = normalize_rule({
        "region": region, "match_source": "text", "text_source": "input",
        "text_value": "alice", "text_compare": "contains", "ignore_case": True,
        "threshold": 0.85,
    })
    with patch("core.text_match.recognize", return_value=ocr_result):
        res = match_rule(TemplateMatcher(), frame, region, rule)
    assert res.score == 1.0 and not res.error, res
    assert res.ocr_text.startswith("Name: ALICE"), res.ocr_text
    assert (res.x, res.y, res.w, res.h) == (15, 26, 120, 24), res.rect

    missing = normalize_rule({
        "region": region, "match_source": "text", "text_source": "input",
        "text_value": "bob", "text_compare": "not_contains", "ignore_case": True,
    })
    with patch("core.text_match.recognize", return_value=ocr_result):
        res = match_rule(TemplateMatcher(), frame, region, missing)
    assert res.score == 1.0, res
    assert res.rect == (10, 20, 200, 80), res.rect

    clip = normalize_rule({
        "region": region, "match_source": "text", "text_source": "clipboard",
        "text_compare": "contains", "ignore_case": True,
    })
    with patch("core.text_match.read_clipboard_text", return_value="ALICE"),          patch("core.text_match.recognize", return_value=ocr_result):
        res = match_rule(TemplateMatcher(), frame, region, clip)
    assert res.score == 1.0, res
    with patch("core.text_match.read_clipboard_text", return_value=None),          patch("core.text_match.recognize", return_value=ocr_result):
        res = match_rule(TemplateMatcher(), frame, region, clip)
    assert res.error and "剪贴板" in res.error, res

    code_rule = normalize_rule({
        "region": region, "match_source": "text", "text_source": "input",
        "text_value": "AB1234567", "text_compare": "contains", "ignore_case": True,
    })
    code_ocr = OcrResult("ID: ABI 234567", [], "zh-Hans-CN", 3.0)
    with patch("core.text_match.recognize", return_value=code_ocr):
        res = match_rule(TemplateMatcher(), frame, region, code_rule)
    assert res.score == 1.0, res
    defaults = normalize_rule({})
    assert defaults["match_source"] == "image"
    assert defaults["text_source"] == "clipboard"
    assert defaults["ignore_case"] is True
    return "text contains/not_contains + clipboard + OCR confusable ok"


def test_action_icon_custom_and_random_text():
    import random
    import re
    from app.rules_window import HIT_POSITION_LABELS, MISS_POSITION_LABELS
    from core.actions import (action_summary, action_text_value, _input_point,
                              random_text_value, resolve_position,
                              validate_action_position)
    from core.screen import MatchResult

    match = MatchResult(score=1.0, x=100, y=50, w=40, h=20)
    custom = {"position": "icon_custom", "icon_point": [0.5, 0.5]}
    assert resolve_position(custom, match) == (120, 60)
    assert validate_action_position(custom, True) == ""
    assert validate_action_position(custom, False)
    assert action_summary({"type": "click", "clicks": 1, "position": "icon_custom"}).endswith("图标内自定义")

    assert "图标内自定义" in HIT_POSITION_LABELS
    assert "偏移跟随" not in HIT_POSITION_LABELS
    assert "图标左上角" not in HIT_POSITION_LABELS
    assert MISS_POSITION_LABELS == ("固定坐标",)
    assert action_summary({"type": "move", "position": "icon_custom"}).endswith("图标内自定义")
    assert _input_point({"position": "icon_custom", "icon_point": [0.5, 0.5],
                         "_rect": [100, 50, 40, 20]}, (120, 60)) == (120, 60)
    assert "随机数" in action_summary({"type": "text", "text_mode": "random_number",
                                       "random_min": 100, "random_max": 500,
                                       "decimal_places": 2})

    integer = random_text_value({
        "text_mode": "random_number", "random_min": 100, "random_max": 500,
        "decimal_places": 0}, random.Random(7))
    assert re.fullmatch(r"\d+", integer) and 100 <= int(integer) <= 500
    decimal = random_text_value({
        "text_mode": "random_number", "random_min": 100, "random_max": 500,
        "decimal_places": 2}, random.Random(7))
    assert re.fullmatch(r"\d+\.\d{2}", decimal) and 100 <= float(decimal) <= 500
    assert action_text_value({"text_mode": "static", "text": "ABC"}) == "ABC"
    try:
        random_text_value({"random_min": 9, "random_max": 1, "decimal_places": 0})
        raise AssertionError("invalid range accepted")
    except ValueError:
        pass
    try:
        random_text_value({"random_min": 1, "random_max": 2, "decimal_places": 3})
        raise AssertionError("invalid decimal places accepted")
    except ValueError:
        pass
    return "icon custom position + independent random text ok"


def test_text_match_numeric_comparisons():
    from unittest.mock import patch
    from core.monitor_rules import match_rule, normalize_rule
    from core.ocr import OcrLine, OcrResult
    from core.text_match import extract_numbers, parse_number
    from core.screen import TemplateMatcher

    assert str(parse_number("1,234.50")) == "1234.50"
    assert [str(v) for v in extract_numbers("金币 1,234.50 / 88")] == ["1234.50", "88"]
    frame = np.zeros((60, 240, 3), np.uint8)
    region = [10, 20, 240, 60]
    ocr_result = OcrResult(
        "金币 1234.50 钻石 88",
        [OcrLine("金币 1234.50 钻石 88", 3, 4, 160, 22)],
        "zh-Hans-CN", 2.0,
    )

    def match(compare, target, text="金币 1234.50 钻石 88", **extra):
        values = {
            "region": region, "match_source": "text", "text_source": "input",
            "text_value": target, "text_compare": compare, "ignore_case": True,
        }
        values.update(extra)
        rule = normalize_rule(values)
        result = OcrResult(text, [OcrLine(text, 3, 4, 160, 22)], "zh-Hans-CN", 2.0)
        with patch("core.text_match.recognize", return_value=result):
            return match_rule(TemplateMatcher(), frame, region, rule)

    assert match("gt", "1000").score == 1.0
    assert match("gte", "1234.50").score == 1.0
    assert match("eq", "1234.5").score == 1.0
    assert match("lte", "88").score == 1.0
    assert match("lt", "88").score == 0.0
    assert match("gt", "1000").rect == (13, 24, 160, 22)
    assert match("eq", "100", text="编号1000").score == 0.0
    assert match("ne", "999").score == 1.0
    assert match("ne", "88").score == 0.0
    assert match("between", "", text="数值 150",
                 text_range_min="100", text_range_max="200",
                 text_range_bounds="both").score == 1.0
    assert match("between", "", text="数值 100",
                 text_range_min="100", text_range_max="200",
                 text_range_bounds="both").score == 1.0
    assert match("between", "", text="数值 100",
                 text_range_min="100", text_range_max="200",
                 text_range_bounds="open").score == 0.0
    assert match("between", "", text="数值 200",
                 text_range_min="100", text_range_max="200",
                 text_range_bounds="left_closed").score == 0.0
    assert match("between", "", text="数值 200",
                 text_range_min="100", text_range_max="200",
                 text_range_bounds="right_closed").score == 1.0
    range_invalid = normalize_rule({
        "region": region, "match_source": "text", "text_compare": "between",
        "text_range_min": "500", "text_range_max": "100",
    })
    with patch("core.text_match.recognize", return_value=ocr_result):
        result = match_rule(TemplateMatcher(), frame, region, range_invalid)
    assert result.error == "区间最小值不能大于最大值", result
    range_empty = normalize_rule({
        "region": region, "match_source": "text", "text_compare": "between",
        "text_range_min": "100", "text_range_max": "100",
        "text_range_bounds": "open",
    })
    with patch("core.text_match.recognize", return_value=ocr_result):
        result = match_rule(TemplateMatcher(), frame, region, range_empty)
    assert result.error == "当前边界下区间为空", result
    contains = normalize_rule({
        "region": region, "match_source": "text", "text_source": "input",
        "text_value": "100", "text_compare": "contains", "ignore_case": True,
    })
    with patch("core.text_match.recognize", return_value=OcrResult(
            "编号1000", [OcrLine("编号1000", 0, 0, 80, 20)], "zh", 1)):
        assert match_rule(TemplateMatcher(), frame, region, contains).score == 1.0
    assert match("gt", "100", text="没有数字").score == 0.0
    invalid = normalize_rule({
        "region": region, "match_source": "text", "text_source": "input",
        "text_value": "abc", "text_compare": "gt",
    })
    with patch("core.text_match.recognize", return_value=ocr_result):
        result = match_rule(TemplateMatcher(), frame, region, invalid)
    assert result.error == "比较数值无效", result
    assert normalize_rule({"text_compare": "gte"})["text_compare"] == "gte"
    assert normalize_rule({"text_compare": "ne"})["text_compare"] == "ne"
    ranged = normalize_rule({
        "text_compare": "between", "text_range_min": "100",
        "text_range_max": "500", "text_range_bounds": "left_closed",
    })
    assert ranged["text_range_min"] == "100" and ranged["text_range_max"] == "500"
    assert ranged["text_range_bounds"] == "left_closed"
    return "numeric text comparisons + not-equal + range ok"


def test_event_mouse_click_sequences():
    from app.event_editor import build_mouse_click_events
    single = build_mouse_click_events("left", "单击", 10, 20, 5)
    double = build_mouse_click_events("left", "双击", 10, 20, 5, 70, 1000)
    triple = build_mouse_click_events("left", "三击", 10, 20, 5, 70, 1000)
    long_press = build_mouse_click_events("left", "长按", 10, 20, 5, 70, 1200)
    assert len(single) == 2 and len(double) == 4 and len(triple) == 6
    assert [e["delay"] for e in double] == [5, 0, 70, 0]
    assert long_press[0]["action_type"] == "mouse left down"
    assert long_press[1]["action_type"] == "mouse left up"
    assert long_press[1]["delay"] == 1200
    return "event click single/double/triple/long sequences ok"


def test_keyboard_long_press_sequence():
    from app.event_editor import build_key_events
    events = build_key_events("space", "长按", 1200, 5)
    assert events and len(events) == 2
    assert events[0]["action_type"] == "key down"
    assert events[1]["action_type"] == "key up"
    assert events[0]["delay"] == 5
    assert events[1]["delay"] == 1200
    return "keyboard long-press sequence ok"


def test_player_mouse_effect_callback():
    hits = []
    p = Player(TemplateMatcher(), lambda *_args: None, lambda *_args: None,
               on_mouse_effect=lambda x, y, b: hits.append((x, y, b)))
    p.dry_run = True
    events = [
        {"type": "event", "event_type": "EM", "action_type": "mouse left down",
         "action": [10, 20], "delay": 0},
        {"type": "event", "event_type": "EM", "action_type": "mouse left up",
         "action": [10, 20], "delay": 0},
    ]
    assert p.start(events, 1, 1.0)
    deadline = time.time() + 3
    while p.running and time.time() < deadline:
        time.sleep(0.01)
    assert hits == [(10, 20, "left")], hits
    return "player mouse effect callback ok"


def test_multiple_monitor_actions_preserved():
    from core.monitor_rules import normalize_rule
    actions = [
        {"type": "click", "button": "left", "clicks": 1, "position": "center"},
        {"type": "key", "keys": "space", "hold_ms": 1000},
        {"type": "text", "text_mode": "static", "text": "ok"},
    ]
    rule = normalize_rule({"actions": actions, "miss_actions": actions})
    assert len(rule["actions"]) == 3
    assert len(rule["miss_actions"]) == 3
    assert rule["actions"][1]["hold_ms"] == 1000
    return "multiple hit/miss actions preserved ok"


def test_vdisplay_failure_clears_enabled():
    from unittest.mock import patch
    from core import vdisplay_parsec as vp

    obj = vp.VirtualDisplay()
    with patch.object(obj, "_heartbeat_loop", lambda: None),             patch.object(obj, "_add_locked", return_value=""),             patch.object(obj, "ensure_off") as stopped,             patch.object(vp, "active_count", return_value=0):
        error = obj.ensure_on(wait_ms=1)
    assert error
    assert obj.enabled is False
    assert stopped.called
    return "virtual display failure clears enabled state ok"


def test_script_name_validation():
    from app.page_record import RecordPageMixin
    target = RecordPageMixin._script_target_path(None, "demo")
    assert target.name == "demo.json"
    for bad in ("../demo", "a/b", "bad:name"):
        try:
            RecordPageMixin._script_target_path(None, bad)
            raise AssertionError("invalid script name accepted: %s" % bad)
        except ValueError:
            pass
    return "script name validation ok"


def test_rule_priority_1_to_10_migration():
    from core.monitor_rules import normalize_priority, normalize_rule
    assert normalize_priority(1) == 1
    assert normalize_priority(10) == 10
    assert normalize_priority(0) == 1
    assert normalize_priority(50) == 5
    assert normalize_priority(90) == 9
    assert normalize_priority(100) == 10
    assert normalize_rule({"priority": 50})["priority"] == 5
    return "rule priority 1-10 migration ok"


def test_ocr_model_switching():
    from core.ocr import configure_model_size, current_model_size, status
    assert configure_model_size("medium") == "medium"
    assert current_model_size() == "medium"
    assert status()["models"]["recognizer"] == "PP-OCRv6 Medium 识别"
    assert configure_model_size("small") == "small"
    assert status()["models"]["recognizer"] == "PP-OCRv6 Small 识别"
    return "RapidOCR Small/Medium switch ok"


def test_ocr_medium_model_links():
    from unittest.mock import patch
    from core.ocr import MEDIUM_MODEL_URL, OFFICIAL_MODELS_URL
    from app.page_settings import SettingsPageMixin

    assert "PP-OCRv6_rec_medium.onnx" in MEDIUM_MODEL_URL
    assert "PaddlePaddle/PP-OCRv6" in OFFICIAL_MODELS_URL
    readme = Path(__file__).resolve().parents[1] / "ocr_models" / "README.md"
    content = readme.read_text(encoding="utf-8")
    assert MEDIUM_MODEL_URL in content
    assert OFFICIAL_MODELS_URL in content

    class Dummy:
        def _toast(self, *_args, **_kwargs):
            pass

    with patch("webbrowser.open", return_value=True) as opened:
        SettingsPageMixin._download_ocr_medium_model(Dummy())
    opened.assert_called_once_with(MEDIUM_MODEL_URL)
    return "Medium browser links + README ok"


def test_ocr_runtime_policy():
    from core.ocr import (OCR_MAX_ATTEMPTS, OCR_TASK_TIMEOUT_S, available_backends,
                          model_directory, normalize_backend)
    from core.ocr_hardware import directml_os_supported, recommended_threads
    assert 10 <= OCR_TASK_TIMEOUT_S <= 30
    assert OCR_MAX_ATTEMPTS >= 2
    assert "cpu" in available_backends()
    assert normalize_backend("DML") == "directml"
    assert normalize_backend("unknown") == "cpu"
    assert model_directory().name == "ocr_models"
    assert recommended_threads(4, 2) >= 2
    assert recommended_threads(20, 10) >= 6
    assert directml_os_supported(17763) is False
    assert directml_os_supported(19045) is True
    return "OCR timeout policy + hardware rules + model directory ok"


def test_ocr_split_chinese_mark_merge():
    from core.ocr import OcrLine, _merge_split_chinese_marks
    lines = [
        OcrLine("显示远控窗", 39, 17, 88, 25, 0.999),
        OcrLine("■", 124, 23, 11, 12, 0.62),
    ]
    merged = _merge_split_chinese_marks(lines)
    assert len(merged) == 1
    assert merged[0].text == "显示远控窗口"
    return "RapidOCR split Chinese mark merge ok"


def test_rule_note_preserved():
    from core.monitor_rules import normalize_rule
    rule = normalize_rule({"name": "带备注规则", "note": "用于值班巡检说明"})
    assert rule["name"] == "带备注规则"
    assert rule["note"] == "用于值班巡检说明"
    assert normalize_rule({})["note"] == ""
    return "rule note roundtrip ok"


def test_ocr_capture_text_processing():
    from core.ocr_capture import normalize_ocr_text
    assert normalize_ocr_text("  A\nB  ", True, True) == "A\nB"
    assert normalize_ocr_text("  A \n B  ", False, False) == "A B"
    assert normalize_ocr_text("\nA\n\nB\n", True, True) == "A\n\nB"
    return "ocr_capture trim and line handling ok"


def test_ocr_capture_player_policies():
    from unittest.mock import patch
    from core.ocr_capture import OcrCaptureResult
    from core.player import Player
    from core.screen import TemplateMatcher

    statuses = []
    alerts = []
    player = Player(TemplateMatcher(), lambda text, progress: statuses.append(text),
                    lambda _reason: None, on_alert=lambda level, text: alerts.append((level, text)))
    event = {"type": "ocr_capture", "region": [1, 2, 30, 40],
             "trim": True, "preserve_lines": True, "empty_policy": "keep"}
    with patch("core.ocr_capture.capture_region_text",
               return_value=OcrCaptureResult("第一行\\n第二行", "第一行\\n第二行", 12.0, "zh")),          patch("core.player.write_text", return_value=True) as write:
        assert player._exec_ocr_capture(event) is True
    write.assert_called_once_with("第一行\\n第二行", retries=5, retry_delay=0.03)
    assert player.last_ocr_capture["copied"] is True
    assert player.last_ocr_capture["ocr_text"] == "第一行\\n第二行"

    empty = dict(event, empty_policy="keep")
    with patch("core.ocr_capture.capture_region_text",
               return_value=OcrCaptureResult("", "", 8.0, "zh")),          patch("core.player.write_text", return_value=True) as write,          patch("core.player.read_text", return_value="旧剪贴板"):
        assert player._exec_ocr_capture(empty) is True
    write.assert_not_called()
    assert player.last_ocr_capture["clipboard_text"] == "旧剪贴板"
    assert player.last_ocr_capture["copied"] is False

    clear = dict(event, empty_policy="clear")
    with patch("core.ocr_capture.capture_region_text",
               return_value=OcrCaptureResult("", "", 8.0, "zh")),          patch("core.player.write_text", return_value=True) as write:
        assert player._exec_ocr_capture(clear) is True
    write.assert_called_once_with("", retries=5, retry_delay=0.03)
    assert player.last_ocr_capture["copied"] is True
    assert player.last_ocr_capture["clipboard_text"] == ""

    stop = dict(event, empty_policy="stop")
    with patch("core.ocr_capture.capture_region_text",
               return_value=OcrCaptureResult("", "", 8.0, "zh")),          patch("core.player.read_text", return_value="旧剪贴板"):
        assert player._exec_ocr_capture(stop) is False
    assert "脚本已停止" in player.last_ocr_capture["error"]

    with patch("core.ocr_capture.capture_region_text", side_effect=RuntimeError("OCR timeout")):
        assert player._exec_ocr_capture(event) is False
    assert alerts and alerts[-1][0] == "error", alerts
    with patch("core.ocr_capture.capture_region_text",
               return_value=OcrCaptureResult("回放文字", "回放文字", 5.0, "zh")),          patch("core.player.write_text", return_value=True):
        assert player._exec_events([event], None) is True
    assert any("文字获取" in text for text in statuses), statuses
    return "ocr_capture success/keep/clear/stop/error policies ok"


def test_clipboard_write_retry():
    import sys
    import types
    from unittest.mock import patch
    from core.clipboard import write_text

    calls = {"open": 0, "set": []}
    class FakeClipboard:
        @staticmethod
        def OpenClipboard(_owner):
            calls["open"] += 1
            if calls["open"] <= 2:
                raise RuntimeError("busy")
        @staticmethod
        def EmptyClipboard():
            pass
        @staticmethod
        def SetClipboardData(fmt, value):
            calls["set"].append((fmt, value))
        @staticmethod
        def CloseClipboard():
            pass
    fake_con = types.SimpleNamespace(CF_UNICODETEXT=13)
    with patch.dict(sys.modules, {"win32clipboard": FakeClipboard, "win32con": fake_con}):
        assert write_text("retry text", retries=4, retry_delay=0) is True
    assert calls["open"] == 3, calls
    assert calls["set"] == [(13, "retry text")], calls
    return "clipboard write retries while occupied"


def test_ocr_capture_script_roundtrip():
    import tempfile
    from core.script import ScriptDoc, describe_event
    ev = {"type": "ocr_capture", "delay": 0, "region": [100, 200, 400, 120],
          "trim": True, "preserve_lines": False, "empty_policy": "clear"}
    path = Path(tempfile.mkdtemp()) / "ocr_capture.json"
    ScriptDoc([ev], path).save()
    loaded = ScriptDoc.load(path).events[0]
    assert loaded == ev, loaded
    desc = describe_event(ev)
    assert desc["kind"] == "文字获取", desc
    assert "清空剪贴板" in desc["params"], desc
    return "ocr_capture save/load/description ok"


def test_ocr_capture_single_step():
    from app.page_record import RecordPageMixin
    ev = {"type": "ocr_capture", "region": [1, 2, 30, 40],
          "trim": True, "preserve_lines": True, "empty_policy": "keep"}
    events, error = RecordPageMixin._single_step_events(None, [ev], 0)
    assert error == "", error
    assert events == [ev], events
    return "ocr_capture is available for single-step execution"


def test_single_step_status_messages():
    from app.page_record import RecordPageMixin
    mouse = {"type": "event", "event_type": "EM", "action_type": "mouse left down",
             "action": [100, 200]}
    mouse_up = {"type": "event", "event_type": "EM", "action_type": "mouse left up",
                "action": [100, 200], "delay": 0}
    long_up = dict(mouse_up, delay=1000)
    key = {"type": "event", "event_type": "EK", "action_type": "key down",
           "action": [65, "a", 0]}
    key_up = {"type": "event", "event_type": "EK", "action_type": "key up",
              "action": [65, "a", 0], "delay": 40}
    key_long_up = dict(key_up, delay=1000)
    click_msg = RecordPageMixin._single_step_result_message(mouse, [mouse, mouse_up])
    assert "鼠标点击 左键" in click_msg and "X=100" in click_msg and "Y=200" in click_msg, click_msg
    long_msg = RecordPageMixin._single_step_result_message(mouse, [mouse, long_up])
    assert "鼠标长按 左键" in long_msg and "1000ms" in long_msg, long_msg
    key_msg = RecordPageMixin._single_step_result_message(key, [key, key_up])
    assert key_msg == "键盘按键 A", key_msg
    key_long_msg = RecordPageMixin._single_step_result_message(key, [key, key_long_up])
    assert "键盘长按 A" in key_long_msg and "1000ms" in key_long_msg, key_long_msg
    return "mouse/keyboard single-step status messages ok"


def test_native_label_pixel_font():
    from unittest.mock import patch
    import app.widgets as widgets
    with patch.object(widgets.tk, "Label") as mocked:
        widgets.native_label(None, "settings", 9)
    font = mocked.call_args.kwargs["font"]
    expected = max(10, widgets.theme.fs(9) + 4)
    assert font == (widgets.theme.FONT, -expected), font
    return "native Label uses pixel font size"


def main():
    tests = [test_hotkey_parse,
             test_recorder_events, test_keepalive_integrated,
             test_crop_match,
             test_template_matcher_synthetic_parity,
             test_template_matcher_scale_priority_and_early_exit,
             test_template_matcher_local_recheck_fast_path,
             test_template_matcher_local_recheck_fallback,
             test_template_matcher_frame_caches_and_budget,
             test_template_matcher_never_hit_round_robin_scales,
             test_template_matcher_caches_scaled_template,
             test_template_matcher_scale_memory_and_cooldown,
             test_preview_conversion,
             test_event_describe, test_wait_and_script_node, test_parsec_bundle,
             test_wheel_multi_action, test_keygrab_names,
             test_monitor_profile_wheel_roundtrip, test_window_capture,
             test_supervisor_edges, test_pause_reasons,
             test_background_rules, test_template_path_resolution,
             test_background_rule_modes, test_input_actions,
             test_window_geometry, test_hotkey_conflicts,
             test_standalone_modifier_roundtrip, test_mouse_click_delay_roundtrip,
             test_single_rule_insert_uses_once, test_group_node_preview_is_applied,
             test_hud_notice_click_collapse, test_vdd_residual_cleanup,
             test_single_instance_activation_event, test_player_trace_callback,
             test_execution_policy_defaults, test_hud_trace_format,
             test_control_char_key_names, test_script_node_recursion_guard,
             test_monitor_error_stops_player, test_adaptive_poll_and_multiscale_defaults,
             test_monitor_steps_use_regions_sequentially,
             test_monitor_action_nested_script_dispatch,
             test_rule_regions_are_independent_and_compacted,
             test_match_rule_uses_own_region_crop,
             test_mouse_click_modes_include_double_and_long_press,
             test_text_match_contains_and_not_contains,
             test_action_icon_custom_and_random_text,
             test_ocr_capture_text_processing,
             test_ocr_capture_player_policies,
             test_clipboard_write_retry,
             test_ocr_capture_script_roundtrip,
             test_ocr_capture_single_step,
             test_single_step_status_messages,
             test_text_match_numeric_comparisons,
             test_event_mouse_click_sequences,
             test_keyboard_long_press_sequence,
             test_player_mouse_effect_callback,
             test_multiple_monitor_actions_preserved,
             test_vdisplay_failure_clears_enabled,
             test_script_name_validation,
             test_rule_priority_1_to_10_migration,
             test_rule_note_preserved,
             test_ocr_split_chinese_mark_merge,
             test_ocr_runtime_policy,
             test_ocr_medium_model_links,
             test_ocr_model_switching,
             test_native_label_pixel_font]
    failed = 0
    for fn in tests:
        try:
            print("PASS  %-30s %s" % (fn.__name__, fn()))
        except Exception as exc:
            failed += 1
            print("FAIL  %-30s %s" % (fn.__name__, exc))
            import traceback
            traceback.print_exc()
    print("=" * 50)
    print("ALL PASS" if failed == 0 else "%d FAILED" % failed)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())




