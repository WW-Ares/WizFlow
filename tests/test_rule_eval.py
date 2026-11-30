"""Pure rule evaluator regression tests."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.rule_eval import (GroupRuntime, PresenceTracker, RuleState, RuleView,
                            can_fire, commit, describe_group, evaluate)


def view(rid, order, priority=50, present=True, fire=True, score=1.0, exhausted=False):
    return RuleView(rid=rid, priority=priority, order=order, present=present,
                    can_fire=fire, score=score, presence_exhausted=exhausted)


def group(rules, mode="any", limit=0, step_timeout=3000):
    return {"match_mode": mode, "max_actions_per_tick": limit,
            "step_timeout_ms": step_timeout,
            "exec_policy": {"run_mode": "continuous", "timeout_ms": 0,
                            "on_timeout": "continue"},
            "rules": rules, "links": []}


def test_priority_sort_before_limit():
    rules = [{"id": "a", "priority": 10}, {"id": "b", "priority": 90}]
    views = {"a": view("a", 0, 10, score=1.0), "b": view("b", 1, 90, score=0.8)}
    fires = evaluate(views, [], group(rules, "priority", 1), GroupRuntime(), 1.0)
    assert len(fires) == 1 and fires[0].unit_id == "b", fires
    return "priority runs before truncation"


def test_all_waits_for_same_tick():
    rules = [{"id": "a", "priority": 10}, {"id": "b", "priority": 20}]
    g = group(rules, "all", 0)
    assert evaluate({"a": view("a", 0), "b": view("b", 1, present=False)},
                    [], g, GroupRuntime(), 1.0) == []
    fires = evaluate({"a": view("a", 0), "b": view("b", 1)}, [], g, GroupRuntime(), 1.0)
    assert {f.unit_id for f in fires} == {"a", "b"}, fires
    return "all requires same-tick readiness"


def test_sequence_waits_and_commits_only_on_fire():
    rules = [{"id": "a", "priority": 90}, {"id": "b", "priority": 80}]
    g = group(rules, "sequence", 0, step_timeout=500)
    rt = GroupRuntime()
    views = {"a": view("a", 0, 90), "b": view("b", 1, 80, present=False)}
    fires = evaluate(views, [], g, rt, 1.0)
    assert len(fires) == 1 and fires[0].unit_id == "a", fires
    assert rt.seq_idx == 0, "evaluate must not advance runtime"
    commit(rt, fires[0], 1.0)
    assert rt.seq_idx == 1, rt
    fires = evaluate({"a": view("a", 0, 90), "b": view("b", 1, 80)},
                     [], g, rt, 1.1)
    assert len(fires) == 1 and fires[0].unit_id == "b", fires
    assert fires[0].completes_cycle is True, fires
    return "sequence waits for target and commits after fire"


def test_sequence_skips_exhausted_member():
    rules = [{"id": "a", "priority": 90}, {"id": "b", "priority": 80}]
    g = group(rules, "sequence", 0)
    rt = GroupRuntime()
    views = {"a": view("a", 0, 90, fire=False, exhausted=True), "b": view("b", 1, 80)}
    fires = evaluate(views, [], g, rt, 1.0)
    assert len(fires) == 1 and fires[0].unit_id == "b", fires
    return "sequence skips exhausted target"


def test_link_exclusive_uses_highest_priority():
    rules = [{"id": "a", "priority": 10}, {"id": "b", "priority": 90}]
    link = {"id": "g", "type": "exclusive", "members": ["a", "b"], "priority": 1,
            "timeout_ms": 3000, "actions": []}
    g = group(rules, "any", 0)
    fires = evaluate({"a": view("a", 0, 10), "b": view("b", 1, 90)},
                     [link], g, GroupRuntime(), 1.0)
    assert len(fires) == 1 and fires[0].member_rids == ["b"], fires
    return "exclusive selects highest priority"


def test_presence_tracker_rearms_after_absence():
    tracker = PresenceTracker()
    st = RuleState()
    rule = {"present_ms": 0, "absent_ms": 100}
    tracker.update(rule, st, True, 1.0)
    assert st.present and can_fire(rule, st, 1.0), st
    st.presence_fires = 1
    st.last_fire = 1.0
    assert not can_fire(rule, st, 1.02), st
    tracker.update(rule, st, False, 1.05)
    tracker.update(rule, st, False, 1.25)
    assert not st.present and st.presence_fires == 0, st
    tracker.update(rule, st, True, 1.30)
    assert st.present and can_fire(rule, st, 1.30), st
    return "presence tracker rearms after absence"


def test_describe_group_priority_and_timeout():
    g = group([{"id": "a", "name": "A"}], "priority", 1)
    text = describe_group(g)
    assert "优先级触发" in text and "不限时" in text, text
    return "group description covers trigger and timeout"



def test_node_normalize_keeps_miss_and_timeout_actions():
    from core.monitor_rules import normalize_monitor_group
    raw = {"region": [0, 0, 10, 10],
           "timeout_actions": [{"type": "move"}],
           "rules": [{"id": "r", "templates": ["a.png"],
                      "actions": [{"type": "move"}],
                      "miss_actions": [{"type": "move"}],
                      "fires_per_absence": 2,
                      "miss_cooldown_ms": 300}]}
    node = normalize_monitor_group(raw, scope="node")
    assert node["timeout_actions"] == [{"type": "move"}], node
    assert node["rules"][0]["miss_actions"] == [{"type": "move"}], node
    assert node["rules"][0]["fires_per_absence"] == 2, node
    assert node["rules"][0]["miss_cooldown_ms"] == 300, node
    bg = normalize_monitor_group(raw, scope="background")
    assert "timeout_actions" not in bg, bg
    return "node normalization keeps miss and timeout actions"


def main():
    tests = [test_priority_sort_before_limit, test_all_waits_for_same_tick,
             test_sequence_waits_and_commits_only_on_fire,
             test_sequence_skips_exhausted_member,
             test_link_exclusive_uses_highest_priority,
             test_presence_tracker_rearms_after_absence,
             test_describe_group_priority_and_timeout,
             test_node_normalize_keeps_miss_and_timeout_actions]
    failed = 0
    for fn in tests:
        try:
            print("PASS  %-42s %s" % (fn.__name__, fn()))
        except Exception as exc:
            failed += 1
            print("FAIL  %-42s %s" % (fn.__name__, exc))
            import traceback
            traceback.print_exc()
    print("=" * 60)
    print("ALL PASS" if not failed else "%d FAILED" % failed)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
