"""Arbitration and input channel regression tests."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.arbiter import FireArbiter
from core.input_broker import InputBroker


def test_script_claim_blocks_background_input():
    tmp = Path(tempfile.mkdtemp(prefix="wf_arb_"))
    icon = tmp / "a.png"
    icon.write_bytes(b"same-icon")
    arb = FireArbiter()
    key = arb.template_key(icon)
    arb.claim("node1", {key})
    assert arb.is_claimed({key})
    arb.claim("node1", {key})
    assert arb.is_claimed({key}), "claim is idempotent"
    arb.release("node1")
    assert not arb.is_claimed({key}), "release clears claim"
    return "script claim blocks background input"


def test_background_recent_suppresses_script_once():
    tmp = Path(tempfile.mkdtemp(prefix="wf_arb_"))
    icon = tmp / "a.png"
    icon.write_bytes(b"icon-b")
    arb = FireArbiter()
    key = arb.template_key(icon)
    arb.note_fire("background", {key}, yields=True)
    assert arb.recent_background({key}, 2000)
    time.sleep(0.01)
    assert arb.recent_background({key}, 2000)
    return "recent yieldable background fire blocks script"


def test_non_yield_background_does_not_block_script():
    tmp = Path(tempfile.mkdtemp(prefix="wf_arb_"))
    icon = tmp / "a.png"
    icon.write_bytes(b"icon-c")
    arb = FireArbiter()
    key = arb.template_key(icon)
    arb.note_fire("background", {key}, yields=False)
    assert not arb.recent_background({key}, 2000), "non-yield must not block script"
    return "yield_to_script=false keeps dual behavior"


def test_input_broker_waits_for_player_hold():
    broker = InputBroker()
    broker.set_player_hold(True)
    assert not broker.acquire("background", 50), "background must wait while Player holds input"
    broker.release("background") if broker._holder == "background" else None
    broker.set_player_hold(False)
    assert broker.acquire("background", 100), "background should acquire after Player releases"
    broker.release("background")
    return "input broker respects Player hold"


def test_input_broker_background_blocks_player_action_briefly():
    broker = InputBroker()
    assert broker.acquire("background", 100)
    start = time.monotonic()
    assert not broker.acquire("player", 50)
    assert time.monotonic() - start >= 0.04
    broker.release("background")
    assert broker.acquire("player", 100)
    broker.release("player")
    return "player waits for background gesture"



def test_background_engine_yields_to_script_claim():
    import time
    import numpy as np
    import core.rules as rules_mod
    from core.rules import BackgroundRuleEngine
    from core.arbiter import ARBITER
    from core.screen import save_png

    tmp = Path(tempfile.mkdtemp(prefix="wf_arb_engine_"))
    frame = np.zeros((80, 120, 3), np.uint8)
    frame[20:41, 30:61] = 180
    blank = np.zeros_like(frame)
    icon = tmp / "a.png"
    save_png(frame[20:41, 30:61], icon)
    key = ARBITER.template_key(icon)
    state = {"frame": frame}

    class Source:
        origin = (0, 0)
        def grab(self, _rect):
            return state["frame"].copy()
        def close(self):
            pass

    cfg = {"multi_monitor": {
        "region": [0, 0, 120, 80], "poll_ms": 20,
        "rules": [{"id": "r", "name": "r", "enabled": True, "resident": True,
                   "templates": [str(icon)], "threshold": 0.9,
                   "present_ms": 0, "absent_ms": 0, "cooldown_ms": 0,
                   "fires_per_present": 1, "yield_to_script": True,
                   "actions": [{"type": "click"}]}],
        "links": [],
    }}
    acts = []
    orig = rules_mod.make_source
    rules_mod.make_source = lambda _g: Source()
    ARBITER.claim("script-node", {key})
    eng = BackgroundRuleEngine(lambda: cfg, lambda rid, act: acts.append((rid, act)))
    try:
        eng.start()
        time.sleep(0.35)
        assert not acts, acts
        ARBITER.release("script-node")
        time.sleep(0.35)
        assert not acts, "background must not catch up while presence remains"
        state["frame"] = blank
        time.sleep(0.15)
        state["frame"] = frame
        end = time.time() + 1.0
        while time.time() < end and not acts:
            time.sleep(0.02)
        assert acts, "background did not resume after new presence"
    finally:
        eng.stop()
        eng.join(timeout=2)
        ARBITER.release("script-node")
        rules_mod.make_source = orig
    return "background engine yields to script claim"

def main():
    tests = [test_script_claim_blocks_background_input,
             test_background_recent_suppresses_script_once,
             test_non_yield_background_does_not_block_script,
             test_input_broker_waits_for_player_hold,
             test_input_broker_background_blocks_player_action_briefly,
             test_background_engine_yields_to_script_claim]
    failed = 0
    for fn in tests:
        try:
            print("PASS  %-46s %s" % (fn.__name__, fn()))
        except Exception as exc:
            failed += 1
            print("FAIL  %-46s %s" % (fn.__name__, exc))
            import traceback
            traceback.print_exc()
    print("=" * 64)
    print("ALL PASS" if not failed else "%d FAILED" % failed)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
