"""Shared pure evaluation primitives for monitor rules.

The module deliberately has no screen, action, UI, or thread dependencies.
Engines collect rule observations, update PresenceTracker, call evaluate(),
execute the returned Fire objects, and only then call commit().
"""
from __future__ import annotations

from dataclasses import dataclass, field


INPUT_ACTION_TYPES = {"click", "long_press", "wheel", "key", "move", "drag", "text"}


@dataclass
class RuleState:
    present: bool = False
    hit_since: float = 0.0
    miss_since: float = 0.0
    present_since: float = 0.0
    absent_since: float = 0.0
    present_s: float = 0.0
    absent_s: float = 0.0
    presence_fires: int = 0
    absence_fires: int = 0
    ever_present: bool = False
    last_miss_fire: float = 0.0
    last_fire: float = 0.0
    last_hit: bool = False
    count: int = 0
    score: float = 0.0
    center: tuple = (0, 0)
    last_res: object = None
    error: str = ""
    cost_ms: float = 0.0
    next_due: float = 0.0
    prev_hit: bool = False
    skipped_count: int = 0


@dataclass
class RuleView:
    rid: str
    priority: int
    order: int
    present: bool
    can_fire: bool
    score: float
    presence_exhausted: bool = False


@dataclass
class GroupRuntime:
    link_step: dict = field(default_factory=dict)
    link_deadline: dict = field(default_factory=dict)
    seq_idx: int = 0
    seq_deadline: float = 0.0


@dataclass
class Fire:
    unit_id: str
    kind: str
    member_rids: list
    actions: list | None
    priority: int
    score: float
    order: int
    completes_cycle: bool = False
    link_id: str = ""
    link_step_used: int | None = None
    link_next_step: int | None = None
    link_deadline_ms: int = 0
    seq_index_used: int | None = None
    seq_next_index: int | None = None
    seq_deadline_ms: int = 0


class PresenceTracker:
    """Time-based present/absent state shared by both engines."""

    def update(self, rule: dict, st: RuleState, hit: bool, now: float) -> None:
        present_ms = max(0, int(rule.get("present_ms", 0) or 0))
        absent_ms = max(0, int(rule.get("absent_ms", 600) or 0))
        st.last_hit = bool(hit)
        if hit:
            if st.hit_since == 0:
                st.hit_since = now
            st.miss_since = 0.0
            if (not st.present and st.hit_since
                    and (now - st.hit_since) * 1000.0 >= present_ms):
                st.present = True
                st.ever_present = True
                st.presence_fires = 0
                st.absence_fires = 0
                st.present_since = now
                st.absent_since = 0.0
                st.present_s = 0.0
                st.absent_s = 0.0
        else:
            if st.miss_since == 0:
                st.miss_since = now
            st.hit_since = 0.0
            if (st.present and st.miss_since
                    and (now - st.miss_since) * 1000.0 >= absent_ms):
                st.present = False
                st.presence_fires = 0
                st.absence_fires = 0
                st.absent_since = now
                st.present_since = 0.0
                st.present_s = 0.0
                st.absent_s = 0.0
        if st.present:
            st.present_s = max(0.0, now - st.present_since) if st.present_since else 0.0
            st.absent_s = 0.0
        else:
            st.absent_s = max(0.0, now - st.absent_since) if st.absent_since else 0.0
            st.present_s = 0.0
        st.prev_hit = bool(hit)


def can_fire(rule: dict, st: RuleState, now: float) -> bool:
    cooldown = max(0, int(rule.get("cooldown_ms", 0) or 0)) / 1000.0
    if st.last_fire and now - st.last_fire < cooldown:
        return False
    fires = max(0, int(rule.get("fires_per_present", 1) or 0))
    if fires and st.presence_fires >= fires:
        return False
    return True


def actions_have_input(actions) -> bool:
    return any(isinstance(a, dict) and str(a.get("type", "")).lower() in INPUT_ACTION_TYPES
               for a in (actions or []))


def _member_map(rules: list[dict]) -> dict[str, dict]:
    return {str(r.get("id", "")): r for r in rules if isinstance(r, dict)}


def _view_ready(view: RuleView | None) -> bool:
    return bool(view and view.present and view.can_fire)


def _link_members(link: dict, by_id: dict[str, dict]) -> list[dict]:
    return [by_id[rid] for rid in (link.get("members") or []) if rid in by_id]


def _link_score(link: dict, members: list[dict], views: dict[str, RuleView]) -> float:
    return max((views[str(r.get("id", ""))].score for r in members), default=0.0)


def _link_priority(link: dict, members: list[dict]) -> int:
    own = int(link.get("priority", 0) or 0)
    return own or max((int(r.get("priority", 50) or 50) for r in members), default=50)


def _effective_link_step(link: dict, members: list[dict], rt: GroupRuntime, now: float) -> int:
    lid = str(link.get("id", ""))
    step = int(rt.link_step.get(lid, 0) or 0)
    deadline = float(rt.link_deadline.get(lid, 0.0) or 0.0)
    if deadline and now > deadline:
        step = 0
    if step < 0 or step >= len(members):
        step = 0
    return step


def _build_link_fire(link: dict, members: list[dict], views: dict[str, RuleView],
                     rt: GroupRuntime, now: float, ordered_members: list[dict] | None = None) -> Fire | None:
    typ = str(link.get("type", "exclusive"))
    lid = str(link.get("id", ""))
    if not members:
        return None
    if typ == "exclusive":
        ready = [r for r in members if _view_ready(views.get(str(r.get("id", ""))))]
        if not ready:
            return None
        best = max(ready, key=lambda r: (
            int(r.get("priority", 50) or 50),
            views[str(r.get("id", ""))].score,
        ))
        rid = str(best.get("id", ""))
        return Fire(unit_id=lid, kind="link", member_rids=[rid], actions=None,
                    priority=int(best.get("priority", 50) or 50),
                    score=views[rid].score, order=views[rid].order)
    if typ == "all":
        if not all(_view_ready(views.get(str(r.get("id", "")))) for r in members):
            return None
        rid_list = [str(r.get("id", "")) for r in members]
        own_actions = link.get("actions") or None
        return Fire(unit_id=lid, kind="link", member_rids=rid_list,
                    actions=list(own_actions) if own_actions else None,
                    priority=_link_priority(link, members),
                    score=_link_score(link, members, views),
                    order=min(views[rid].order for rid in rid_list))
    if typ == "sequence":
        ordered = ordered_members or members
        step = _effective_link_step(link, ordered, rt, now)
        current = ordered[step]
        current_id = str(current.get("id", ""))
        if not _view_ready(views.get(current_id)):
            return None
        next_step = step + 1
        complete = next_step >= len(ordered)
        timeout_ms = max(0, int(link.get("timeout_ms", 3000) or 3000))
        return Fire(unit_id=lid, kind="link", member_rids=[current_id], actions=None,
                    priority=int(current.get("priority", 50) or 50),
                    score=views[current_id].score, order=views[current_id].order,
                    link_id=lid, link_step_used=step,
                    link_next_step=0 if complete else next_step,
                    link_deadline_ms=0 if complete else timeout_ms)
    return None


def _unit_fire(link: dict, by_id: dict[str, dict], views: dict[str, RuleView],
               rt: GroupRuntime, now: float) -> Fire | None:
    members = _link_members(link, by_id)
    if not members:
        return None
    if str(link.get("type", "")) != "sequence":
        return _build_link_fire(link, members, views, rt, now)
    ordered = sorted(members, key=lambda r: (
        -int(r.get("priority", 50) or 50),
        views[str(r.get("id", ""))].order,
    ))
    lid = str(link.get("id", ""))
    step = _effective_link_step(link, ordered, rt, now)
    for idx in range(step, len(ordered)):
        current = ordered[idx]
        rid = str(current.get("id", ""))
        view = views.get(rid)
        if _view_ready(view):
            complete = idx + 1 >= len(ordered)
            timeout_ms = max(0, int(link.get("timeout_ms", 3000) or 3000))
            return Fire(unit_id=lid, kind="link", member_rids=[rid], actions=None,
                        priority=int(current.get("priority", 50) or 50),
                        score=view.score, order=view.order,
                        link_id=lid, link_step_used=idx,
                        link_next_step=0 if complete else idx + 1,
                        link_deadline_ms=0 if complete else timeout_ms)
        if not (view and view.presence_exhausted):
            return None
    return None


def _unit_waiting(link: dict, by_id: dict[str, dict], views: dict[str, RuleView],
                  rt: GroupRuntime, now: float) -> bool:
    members = _link_members(link, by_id)
    if not members or str(link.get("type", "")) != "sequence":
        return False
    ordered = sorted(members, key=lambda r: (
        -int(r.get("priority", 50) or 50),
        views[str(r.get("id", ""))].order,
    ))
    step = _effective_link_step(link, ordered, rt, now)
    if step >= len(ordered):
        return False
    view = views.get(str(ordered[step].get("id", "")))
    return bool(view and not view.can_fire and not view.presence_exhausted)


def _unit_order(link: dict, by_id: dict[str, dict], views: dict[str, RuleView]) -> int:
    members = _link_members(link, by_id)
    return min((views[str(r.get("id", ""))].order for r in members), default=0)


def evaluate(views: dict[str, RuleView], links: list[dict], group: dict,
             rt: GroupRuntime, now: float) -> list[Fire]:
    """Return fires for the current tick without mutating runtime state."""
    rules = [r for r in (group.get("rules") or []) if isinstance(r, dict)]
    by_id = _member_map(rules)
    linked = {str(rid) for link in links for rid in (link.get("members") or [])}

    units = []
    for rule in rules:
        rid = str(rule.get("id", ""))
        if rid in linked:
            continue
        view = views.get(rid)
        if _view_ready(view):
            units.append(Fire(unit_id=rid, kind="rule", member_rids=[rid],
                              actions=None, priority=view.priority, score=view.score,
                              order=view.order))
    for link in links:
        fire = _unit_fire(link, by_id, views, rt, now)
        if fire is not None:
            units.append(fire)

    mode = str(group.get("match_mode", "any") or "any").lower()
    if mode == "priority":
        units.sort(key=lambda f: (-f.priority, -f.score, f.order))
        return units[:1]
    if mode == "all":
        rule_units = [u for u in units]
        expected = 0
        for rule in rules:
            rid = str(rule.get("id", ""))
            if rid not in linked and rule.get("enabled", True):
                expected += 1
        expected += len([l for l in links if l.get("members")])
        if not rule_units or len(rule_units) != expected:
            return []
        return rule_units
    if mode == "sequence":
        ordered = []
        for rule in rules:
            rid = str(rule.get("id", ""))
            if rid in linked or not rule.get("enabled", True):
                continue
            ordered.append((int(rule.get("priority", 50) or 50), views.get(rid).order
                            if rid in views else 0, "rule", rule))
        for link in links:
            if not link.get("members"):
                continue
            ordered.append((_link_priority(link, _link_members(link, by_id)),
                            _unit_order(link, by_id, views), "link", link))
        ordered.sort(key=lambda x: (-x[0], x[1]))
        if not ordered:
            return []
        start = int(rt.seq_idx or 0)
        if rt.seq_deadline and now > rt.seq_deadline:
            start = 0
        if start < 0 or start >= len(ordered):
            start = 0
        for idx in range(start, len(ordered)):
            priority, order, kind, obj = ordered[idx]
            if kind == "rule":
                rid = str(obj.get("id", ""))
                view = views.get(rid)
                if not _view_ready(view):
                    if view and view.presence_exhausted:
                        continue
                    return []
                return [Fire(unit_id=rid, kind="rule", member_rids=[rid], actions=None,
                             priority=priority, score=view.score, order=order,
                             seq_index_used=idx,
                             seq_next_index=0 if idx == len(ordered) - 1 else idx + 1,
                             seq_deadline_ms=0 if idx == len(ordered) - 1 else max(
                                 0, int(group.get("step_timeout_ms", 3000) or 3000)),
                             completes_cycle=idx == len(ordered) - 1)]
            fire = _unit_fire(obj, by_id, views, rt, now)
            if fire is None:
                if _unit_waiting(obj, by_id, views, rt, now):
                    return []
                continue
            fire.seq_index_used = idx
            fire.seq_next_index = 0 if idx == len(ordered) - 1 else idx + 1
            fire.seq_deadline_ms = 0 if idx == len(ordered) - 1 else max(
                0, int(group.get("step_timeout_ms", 3000) or 3000))
            fire.completes_cycle = idx == len(ordered) - 1
            return [fire]
        return []

    units.sort(key=lambda f: (-f.priority, -f.score, f.order))
    limit = max(0, int(group.get("max_actions_per_tick", 1) or 0))
    return units[:limit] if limit else units


def commit(rt: GroupRuntime, fire: Fire, now: float) -> GroupRuntime:
    """Advance only the sequence/link cursors for a truly executed Fire."""
    if fire.link_id:
        lid = fire.link_id
        if fire.link_next_step is not None:
            rt.link_step[lid] = int(fire.link_next_step)
            rt.link_deadline[lid] = (now + fire.link_deadline_ms / 1000.0
                                     if fire.link_deadline_ms else 0.0)
    if fire.seq_index_used is not None:
        if fire.completes_cycle or fire.seq_next_index is None:
            rt.seq_idx = 0
            rt.seq_deadline = 0.0
        else:
            rt.seq_idx = int(fire.seq_next_index)
            rt.seq_deadline = (now + fire.seq_deadline_ms / 1000.0
                               if fire.seq_deadline_ms else 0.0)
    return rt


def describe_group(group: dict) -> str:
    names = [str(r.get("name", r.get("id", "规则"))) for r in (group.get("rules") or [])
             if isinstance(r, dict)]
    mode = str(group.get("match_mode", "any") or "any")
    mode_text = {"any": "任一触发", "priority": "优先级触发", "all": "全部满足",
                 "sequence": "顺序触发"}.get(mode, mode)
    policy = group.get("exec_policy") or {}
    run_mode = str(policy.get("run_mode", "once") or "once")
    timeout = max(0, int(policy.get("timeout_ms", 0) or 0))
    on_timeout = str(policy.get("on_timeout", "continue") or "continue")
    completion = "命中一次后完成" if run_mode == "once" else "持续监控"
    wait = "不限时" if timeout <= 0 else "%dms" % timeout
    tail = "继续下一步" if on_timeout == "continue" else "停止脚本"
    names_text = " / ".join(names[:4]) + (" 等" if len(names) > 4 else "")
    return "%s · %d条规则%s · %s · %s · 超时%s" % (
        mode_text, len(names), ("（%s）" % names_text) if names_text else "",
        completion, wait, tail,
    )


__all__ = ["INPUT_ACTION_TYPES", "RuleState", "RuleView", "GroupRuntime", "Fire",
           "PresenceTracker", "can_fire", "actions_have_input", "evaluate",
           "commit", "describe_group"]
