"""多图标监控引擎回归测试（不注入真实键鼠）。"""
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

import core.monitor_rules as mr
from core.monitor_rules import MonitorEngine
from core.player import Player
from core.screen import MatchResult, TemplateMatcher, save_png


def make_frame():
    frame = np.zeros((220, 360, 3), np.uint8)
    cv2.rectangle(frame, (40, 40), (100, 100), (0, 220, 255), -1)
    cv2.circle(frame, (70, 70), 10, (20, 20, 255), -1)
    cv2.rectangle(frame, (220, 110), (300, 190), (80, 220, 80), -1)
    cv2.putText(frame, "B", (245, 165), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 3)
    return frame


def make_templates(tmp):
    f = make_frame()
    a = tmp / "a.png"
    b = tmp / "b.png"
    save_png(f[40:101, 40:101], a)
    save_png(f[110:191, 220:301], b)
    return str(a), str(b)


def make_player(moves):
    p = Player(TemplateMatcher(), lambda t, pr: None, lambda r: None)
    p.dry_run = True
    p._move = lambda pos: moves.append(tuple(pos))
    return p


def base_group(a, b, actions_a, actions_b, max_actions=1, run_mode="once", links=None):
    return {
        "name": "test", "region": [0, 0, 360, 220], "poll_ms": 30,
        "match_mode": "any", "max_actions_per_tick": max_actions,
        "exec_policy": {"run_mode": run_mode, "timeout_ms": 2000,
                        "on_timeout": "continue"},
        "rules": [
            {"id": "a", "name": "A", "template": a, "threshold": 0.9,
             "priority": 100, "cooldown_ms": 0, "present_ms": 0, "absent_ms": 0,
             "fires_per_present": 1, "actions": actions_a, "group": "",
             "recheck": False},
            {"id": "b", "name": "B", "template": b, "threshold": 0.9,
             "priority": 50, "cooldown_ms": 0, "present_ms": 0, "absent_ms": 0,
             "fires_per_present": 1, "actions": actions_b, "group": "",
             "recheck": False},
        ],
        "links": links or [],
    }


def test_order():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=1)
    moves = []
    p = make_player(moves)
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        r = MonitorEngine(TemplateMatcher()).run(g, p, tmp, threading.Event(), threading.Event(), lambda *x: None)
    finally:
        mr.grab = old
    assert r in ("ok", "timeout"), r
    assert len(moves) == 1, moves
    assert abs(moves[0][0] - 70) <= 3 and abs(moves[0][1] - 70) <= 3, moves
    return "priority A first"


def test_two_actions():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=2)
    moves = []
    p = make_player(moves)
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        MonitorEngine(TemplateMatcher()).run(g, p, tmp, threading.Event(), threading.Event(), lambda *x: None)
    finally:
        mr.grab = old
    assert len(moves) == 2, moves
    assert moves[0][1] < moves[1][1], moves
    return "A then B"


def test_exclusive():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=2)
    g["rules"][0]["group"] = "g1"
    g["rules"][1]["group"] = "g1"
    g["links"] = [{"id": "g1", "name": "g1", "type": "exclusive", "members": ["a", "b"], "priority": 10}]
    moves = []
    p = make_player(moves)
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        MonitorEngine(TemplateMatcher()).run(g, p, tmp, threading.Event(), threading.Event(), lambda *x: None)
    finally:
        mr.grab = old
    assert len(moves) == 1 and abs(moves[0][0] - 70) <= 3, moves
    return "exclusive keeps A"


def test_all_link():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=2)
    g["rules"][0]["group"] = "g1"
    g["rules"][1]["group"] = "g1"
    g["links"] = [{"id": "g1", "name": "g1", "type": "all", "members": ["a", "b"], "priority": 10}]
    moves = []
    p = make_player(moves)
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        MonitorEngine(TemplateMatcher()).run(g, p, tmp, threading.Event(), threading.Event(), lambda *x: None)
    finally:
        mr.grab = old
    assert len(moves) == 2, moves
    return "all link executes both"


def test_require_absence():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=1, run_mode="continuous")
    g["rules"] = g["rules"][:1]
    moves = []
    p = make_player(moves)
    stop = threading.Event()
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        t = threading.Thread(target=lambda: MonitorEngine(TemplateMatcher()).run(
            g, p, tmp, stop, threading.Event(), lambda *x: None), daemon=True)
        t.start()
        time.sleep(0.6)
        stop.set()
        t.join(timeout=2)
    finally:
        mr.grab = old
    assert len(moves) == 1, moves
    return "no repeat while present"


def _run_timeline(absent_ms, score_at, duration=0.9):
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=1, run_mode="continuous")
    g["rules"] = g["rules"][:1]
    g["rules"][0]["absent_ms"] = absent_ms
    g["timeout_ms"] = 0
    moves = []
    p = make_player(moves)
    stop = threading.Event()
    started = time.perf_counter()
    old_grab = mr.grab
    old_match = mr.match_rule
    mr.grab = lambda region: object()
    mr.match_rule = lambda matcher, frame, region, rule, origin=(0, 0): MatchResult(
        score=score_at(time.perf_counter() - started), x=10, y=10, w=8, h=8)
    try:
        t = threading.Thread(target=lambda: MonitorEngine(TemplateMatcher()).run(
            g, p, tmp, stop, threading.Event(), lambda *x: None), daemon=True)
        t.start()
        time.sleep(duration)
        stop.set()
        t.join(timeout=2)
    finally:
        mr.grab = old_grab
        mr.match_rule = old_match
    return moves


def test_absent_grace_preserves_fires():
    moves = _run_timeline(500, lambda e: 1.0 if e < 0.18 or e >= 0.28 else 0.0)
    assert len(moves) == 1, moves
    return "transient miss keeps one-shot state"


def test_absent_window_resets_fires():
    moves = _run_timeline(120, lambda e: 1.0 if e < 0.18 or e >= 0.42 else 0.0)
    assert len(moves) == 2, moves
    return "absence beyond window rearms rule"




def test_timeout_policy_actions():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_timeout_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    old_grab = mr.grab
    old_match = mr.match_rule
    mr.grab = lambda region: object()
    mr.match_rule = lambda *args, **kwargs: MatchResult(score=0.0, x=0, y=0, w=1, h=1)
    try:
        for on_timeout, expected in (("continue", "timeout"), ("stop_script", "stop_script")):
            g = base_group(a, b, move, move, max_actions=1, run_mode="continuous")
            g["rules"] = g["rules"][:1]
            g["timeout_ms"] = 120
            g["exec_policy"] = {"run_mode": "continuous", "timeout_ms": 120,
                                "on_timeout": on_timeout}
            result = {}
            t = threading.Thread(target=lambda gg=g, rr=result: rr.setdefault(
                "value", MonitorEngine(TemplateMatcher()).run(
                    gg, make_player([]), tmp, threading.Event(), threading.Event(), lambda *x: None)))
            t.start()
            t.join(timeout=2)
            assert result.get("value") == expected, (on_timeout, result)
    finally:
        mr.grab = old_grab
        mr.match_rule = old_match
    return "timeout continue/stop policy ok"


def test_action_variants_dryrun():
    from core.actions import ActionContext, execute_actions
    from core.screen import MatchResult
    moves = []
    p = make_player(moves)
    m = MatchResult(score=0.99, x=100, y=100, w=40, h=30)
    ctx = ActionContext("test", m, (0, 0, 360, 220), None, Path(tempfile.mkdtemp()), {})
    actions = [
        {"type": "click", "button": "left", "clicks": 2, "hold_ms": 5, "interval_ms": 5},
        {"type": "click", "button": "right", "clicks": 1, "hold_ms": 5},
        {"type": "click", "button": "middle", "clicks": 1, "hold_ms": 5},
        {"type": "click", "button": "x1", "clicks": 1, "hold_ms": 5},
        {"type": "long_press", "button": "left", "hold_ms": 5},
        {"type": "key", "keys": "ctrl+a", "hold_ms": 5},
        {"type": "wait", "ms": 5},
        {"type": "notify", "text": "ok"},
        {"type": "move", "position": "center"},
    ]
    r = execute_actions(p, actions, ctx)
    assert r == "ok", r
    return "click/double/long/right/middle/x1/key ok"


def test_player_monitor_group():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=1, run_mode="once")
    moves = []
    p = make_player(moves)
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        ev = dict(g)
        ev["type"] = "monitor_group"
        ev["delay"] = 0
        assert p.start([ev], 1, 4.0, script_dir=tmp)
        end = time.time() + 4
        while p.running and time.time() < end:
            time.sleep(0.02)
        assert not p.running, "player still running"
    finally:
        mr.grab = old
    assert len(moves) == 1, moves
    return "player monitor_group ok"




def test_all_link_no_repeat():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_"))
    a, b = make_templates(tmp)
    move = [{"type": "move", "position": "center"}]
    g = base_group(a, b, move, move, max_actions=2, run_mode="continuous")
    g["rules"][0]["group"] = "g1"
    g["rules"][1]["group"] = "g1"
    g["links"] = [{"id": "g1", "name": "g1", "type": "all", "members": ["a", "b"], "priority": 10}]
    moves = []
    p = make_player(moves)
    stop = threading.Event()
    old = mr.grab
    mr.grab = lambda region: make_frame()
    try:
        t = threading.Thread(target=lambda: MonitorEngine(TemplateMatcher()).run(
            g, p, tmp, stop, threading.Event(), lambda *x: None), daemon=True)
        t.start()
        time.sleep(0.6)
        stop.set()
        t.join(timeout=2)
    finally:
        mr.grab = old
    assert len(moves) == 2, moves
    return "all link fires once while present"



def test_node_miss_action_runs_independently():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_miss_"))
    a, _b = make_templates(tmp)
    g = base_group(a, a, [{"type": "move", "position": "center"}],
                   [{"type": "move", "position": "center"}],
                   max_actions=1, run_mode="continuous")
    g["rules"] = g["rules"][:1]
    g["rules"][0]["present_ms"] = 0
    g["rules"][0]["absent_ms"] = 30
    g["rules"][0]["miss_actions"] = [{"type": "move", "position": "absolute", "point": [9, 9]}]
    g["rules"][0]["fires_per_absence"] = 1
    g["rules"][0]["miss_cooldown_ms"] = 0
    g["exec_policy"]["timeout_ms"] = 0
    moves = []
    p = make_player(moves)
    stop = threading.Event()
    started = time.perf_counter()
    old_grab = mr.grab
    old_match = mr.match_rule
    mr.grab = lambda _region: object()
    mr.match_rule = lambda *_a, **_k: MatchResult(
        score=1.0 if time.perf_counter() - started < 0.12 else 0.0,
        x=10, y=10, w=8, h=8)
    try:
        t = threading.Thread(target=lambda: MonitorEngine(TemplateMatcher()).run(
            g, p, tmp, stop, threading.Event(), lambda *x: None), daemon=True)
        t.start()
        time.sleep(0.42)
        stop.set()
        t.join(timeout=2)
    finally:
        mr.grab = old_grab
        mr.match_rule = old_match
    assert any(pos == (9, 9) for pos in moves), moves
    return "node miss action executes independently"


def test_node_timeout_actions_run():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_timeout_action_"))
    a, _b = make_templates(tmp)
    g = base_group(a, a, [{"type": "move", "position": "center"}],
                   [{"type": "move", "position": "center"}],
                   max_actions=1, run_mode="once")
    g["rules"] = g["rules"][:1]
    g["timeout_actions"] = [{"type": "move", "position": "absolute", "point": [7, 7]}]
    g["exec_policy"]["timeout_ms"] = 80
    moves = []
    p = make_player(moves)
    old_grab = mr.grab
    old_match = mr.match_rule
    mr.grab = lambda _region: object()
    mr.match_rule = lambda *_a, **_k: MatchResult(score=0.0, x=0, y=0, w=1, h=1)
    try:
        result = MonitorEngine(TemplateMatcher()).run(
            g, p, tmp, threading.Event(), threading.Event(), lambda *x: None)
    finally:
        mr.grab = old_grab
        mr.match_rule = old_match
    assert result == "timeout", result
    assert moves == [(7, 7)], moves
    return "node timeout actions execute once"


def test_node_wait_checks_at_least_one_frame():
    tmp = Path(tempfile.mkdtemp(prefix="wiz_mr_frame_"))
    a, _b = make_templates(tmp)
    g = base_group(a, a, [{"type": "move", "position": "center"}],
                   [{"type": "move", "position": "center"}],
                   max_actions=1, run_mode="once")
    g["rules"] = g["rules"][:1]
    g["exec_policy"]["timeout_ms"] = 1
    count = {"n": 0}
    old_grab = mr.grab
    old_match = mr.match_rule

    def fake_match(*_a, **_k):
        count["n"] += 1
        return MatchResult(score=0.0, x=0, y=0, w=1, h=1)

    mr.grab = lambda _region: object()
    mr.match_rule = fake_match
    try:
        MonitorEngine(TemplateMatcher()).run(
            g, make_player([]), tmp, threading.Event(), threading.Event(),
            lambda *x: None)
    finally:
        mr.grab = old_grab
        mr.match_rule = old_match
    assert count["n"] >= 1, count
    return "finite wait checks at least one frame"


def main():
    tests = [test_order, test_two_actions, test_exclusive, test_all_link, test_require_absence,
             test_absent_grace_preserves_fires, test_absent_window_resets_fires,
             test_timeout_policy_actions, test_action_variants_dryrun,
             test_player_monitor_group, test_all_link_no_repeat,
             test_node_miss_action_runs_independently,
             test_node_timeout_actions_run, test_node_wait_checks_at_least_one_frame]
    failed = 0
    for fn in tests:
        try:
            print("PASS  %-28s %s" % (fn.__name__, fn()))
        except Exception as exc:
            failed += 1
            print("FAIL  %-28s %s" % (fn.__name__, exc))
            import traceback
            traceback.print_exc()
    print("=" * 50)
    print("ALL PASS" if not failed else "%d FAILED" % failed)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
