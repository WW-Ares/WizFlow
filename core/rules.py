"""后台常驻规则引擎（场景 → 规则 → 关系）。"""
from __future__ import annotations

import threading
import time
from typing import Callable

from config import ROOT
from .capture import make_source
from .clipboard import read_text as read_clipboard_text
from .log import log
from .monitor_rules import (match_rule, normalize_monitor_group,
                            resolve_rule_templates, rule_has_template,
                            rule_needs_clipboard, rule_requires_template)
from .rule_eval import (INPUT_ACTION_TYPES, GroupRuntime, PresenceTracker,
                        RuleState, RuleView, actions_have_input, can_fire, commit,
                        evaluate)
from .arbiter import ARBITER
from .screen import TemplateMatcher


def effective_poll_ms(rule: dict, group: dict, state: RuleState, now: float) -> int:
    """Keep fast polling near activity and back off only during long absences."""
    base = max(20, int(rule.get("poll_ms", 0) or group.get("poll_ms", 150) or 150))
    if group.get("adaptive_poll", True) is False or state.present or not state.miss_since:
        return base
    age = max(0.0, now - state.miss_since)
    if age >= 30.0:
        return min(500, max(base, int(base * 10 / 3)))
    if age >= 5.0:
        return min(500, max(base, int(base * 5 / 3)))
    return base


class BackgroundRuleEngine(threading.Thread):
    def __init__(self, config_provider: Callable[[], dict],
                 on_action: Callable[[str, dict], None],
                 on_alert: Callable[[str, str], None] | None = None):
        super().__init__(name="wizflow-rules", daemon=True)
        self.config_provider = config_provider
        self.on_action = on_action
        self.on_alert = on_alert or (lambda _level, _text: None)
        self.matcher = TemplateMatcher()
        self._stop_evt = threading.Event()
        self._paused = threading.Event()
        self._states: dict[str, RuleState] = {}
        self._runtime = GroupRuntime()
        self._tracker = PresenceTracker()
        self._source = None
        self._source_key = None
        self._group_had_any = False
        self._group_none_since = 0.0
        self.enabled = False
        self.grab_ms = 0.0
        self.last_error = ""
        self._last_error_log = 0.0
        self._last_alert = 0.0

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        now = time.monotonic()
        for st in self._states.values():
            if st.present and st.present_since:
                st.present_since = now - st.present_s
            elif (not st.present) and st.absent_since:
                st.absent_since = now - st.absent_s
        self._paused.clear()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def stop(self) -> None:
        self._stop_evt.set()

    def _close_source(self):
        src = self._source
        self._source = None
        self._source_key = None
        if src is not None:
            try:
                src.close()
            except Exception:
                pass

    def _ensure_source(self, group: dict):
        key = (group.get("capture_mode", "screen"), int(group.get("window_hwnd", 0) or 0),
               group.get("window_title", ""), group.get("window_class", ""),
               group.get("window_process", ""))
        if self._source is not None and self._source_key == key:
            return self._source
        self._close_source()
        self._source = make_source(group)
        self._source_key = key
        return self._source

    def _state(self, rid: str) -> RuleState:
        st = self._states.get(rid)
        if st is None:
            st = RuleState()
            self._states[rid] = st
        return st

    def _fire(self, rule: dict, actions, center, rect=None):
        for act in actions or []:
            if not isinstance(act, dict):
                continue
            item = dict(act)
            item["_center"] = list(center or (0, 0))
            if rect:
                item["_rect"] = list(rect)
            try:
                self.on_action(str(rule.get("id", "")), item)
            except Exception as exc:
                log("后台规则动作派发失败: %s" % exc, "WARN")
                return False
        return True

    def note_skipped(self, rule_id: str) -> None:
        if rule_id:
            self._state(str(rule_id)).skipped_count += 1

    def _alert(self, text: str):
        now = time.monotonic()
        if now - self._last_alert < 30.0:
            return
        self._last_alert = now
        try:
            self.on_alert("error", text)
        except Exception:
            pass

    def run(self) -> None:
        while not self._stop_evt.is_set():
            if self._paused.is_set():
                self._close_source()
                self._stop_evt.wait(0.2)
                continue
            try:
                self._run_tick()
            except Exception as exc:
                self.last_error = str(exc)
                now = time.monotonic()
                if now - self._last_error_log >= 30.0:
                    self._last_error_log = now
                    log("后台规则引擎异常: %s" % exc, "ERROR")
                self._close_source()
                self._stop_evt.wait(0.5)
        self._close_source()

    def _run_tick(self) -> None:
        cfg = self.config_provider() or {}
        warnings = []
        group = normalize_monitor_group(cfg.get("multi_monitor") or {},
                                        scope="background", warnings=warnings)
        region = [int(v) for v in (group.get("region") or [0, 0, 0, 0])]
        all_ids = {str(r.get("id")) for r in group.get("rules", [])}
        for rid in list(self._states):
            if rid not in all_ids:
                self._states.pop(rid, None)

        raw_rules = [r for r in group.get("rules", [])
                     if bool(r.get("enabled", True)) and bool(r.get("resident", False))]
        rules = []
        invalid_ids = set()
        by_raw_id = {str(r.get("id", "")): r for r in raw_rules}
        raw_links = group.get("links") or []
        valid_links = []
        for link in raw_links:
            members = [str(rid) for rid in (link.get("members") or [])]
            if not members or not all(rid in by_raw_id and
                                      bool(by_raw_id[rid].get("resident", False))
                                      for rid in members):
                invalid_ids.update(members)
                for rid in members:
                    st = self._state(rid)
                    st.error = "后台成员不完整"
                    st.present = False
                continue
            valid_links.append(link)

        for raw in raw_rules:
            rid = str(raw.get("id", ""))
            if rid in invalid_ids:
                continue
            rr = resolve_rule_templates(raw, (ROOT,))
            if rule_requires_template(rr) and not rule_has_template(rr):
                st = self._state(rid)
                st.error = "模板不存在"
                st.present = False
                continue
            st = self._state(rid)
            st.error = ""
            rules.append(rr)

        links = []
        active_ids = {str(r.get("id")) for r in rules}
        for link in valid_links:
            if all(str(rid) in active_ids for rid in (link.get("members") or [])):
                links.append(link)
        self.enabled = bool(rules)
        if not rules or len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            self._close_source()
            self._stop_evt.wait(0.4)
            return

        now = time.monotonic()
        due = []
        for rule in rules:
            st = self._state(str(rule.get("id", "")))
            if now >= st.next_due:
                due.append(rule)
        if not due:
            nxt = min(self._state(str(r.get("id", ""))).next_due for r in rules)
            self._stop_evt.wait(max(0.02, min(0.2, nxt - now)))
            return

        try:
            source = self._ensure_source(group)
            t_grab = time.perf_counter()
            frame = source.grab(region)
            self.grab_ms = (time.perf_counter() - t_grab) * 1000.0
        except Exception as exc:
            for rule in rules:
                self._state(str(rule.get("id", ""))).error = str(exc)
            self._alert("后台监控抓屏失败：%s" % exc)
            self._close_source()
            self._stop_evt.wait(0.5)
            return

        now = time.monotonic()
        origin = (0, 0) if getattr(source, "mode", "screen") == "screen" else source.origin
        results = {}
        clipboard_text = None
        clipboard_loaded = False
        for rule in rules:
            rid = str(rule.get("id", ""))
            st = self._state(rid)
            poll = effective_poll_ms(rule, group, st, now)
            if now < st.next_due:
                results[rid] = st.last_res
                continue
            try:
                if rule_requires_template(rule) and not rule.get("templates"):
                    raise ValueError("未选择图标模板")
                if rule_needs_clipboard(rule) and not clipboard_loaded:
                    clipboard_text = read_clipboard_text()
                    clipboard_loaded = True
                t_match = time.perf_counter()
                if str(rule.get("match_source", "image")) == "text":
                    res = match_rule(self.matcher, frame, region, rule, origin,
                                     clipboard_text=clipboard_text)
                else:
                    res = match_rule(self.matcher, frame, region, rule, origin)
                st.cost_ms = (time.perf_counter() - t_match) * 1000.0
                if res.error:
                    st.error = res.error
                    st.score = 0.0
                    st.next_due = now + max(0.2, poll / 1000.0)
                    results[rid] = res
                    continue
                st.error = ""
                hit = res.score >= float(rule.get("threshold", 0.85))
                st.score = float(res.score)
                st.center = tuple(res.center)
                st.last_res = res
                st.next_due = now + max(0.03, poll / 1000.0)
                self._tracker.update(rule, st, hit, now)
                results[rid] = res
            except Exception as exc:
                st.error = str(exc)
                st.next_due = now + 0.5
                results[rid] = None

        group = dict(group)
        group["rules"] = rules
        group["links"] = links
        by_id = {str(r.get("id", "")): r for r in rules}
        views = {}
        for rule in rules:
            rid = str(rule.get("id", ""))
            st = self._state(rid)
            present = bool(st.present)
            fire_ok = can_fire(rule, st, now)
            exhausted = bool(present and not fire_ok and
                             int(rule.get("fires_per_present", 1) or 1) > 0 and
                             st.presence_fires >= int(rule.get("fires_per_present", 1) or 1))
            views[rid] = RuleView(rid=rid,
                                  priority=int(rule.get("priority", 50) or 50),
                                  order=rules.index(rule), present=present,
                                  can_fire=fire_ok, score=float(st.score or 0.0),
                                  presence_exhausted=exhausted)

        fires = evaluate(views, links, group, self._runtime, now)
        links_by_id = {str(l.get("id", "")): l for l in links}
        for fire in fires:
            members = [by_id[rid] for rid in fire.member_rids if rid in by_id]
            if not members:
                continue
            executions = []
            if fire.actions is not None:
                link = links_by_id.get(fire.link_id or fire.unit_id, {})
                executions.append((fire.unit_id, list(fire.actions), members[0],
                                   bool(link.get("yield_to_script", True)),
                                   ARBITER.keys_for_link(link, members)))
            else:
                for rule in members:
                    actions = rule.get("actions") or []
                    if actions:
                        executions.append((str(rule.get("id", "")), list(actions), rule,
                                           bool(rule.get("yield_to_script", True)),
                                           ARBITER.keys_for_rule(rule)))
            dispatched = False
            suppressed_any = False
            for owner_id, actions, rule, yields, keys in executions:
                if self._stop_evt.is_set():
                    break
                blocked = bool(yields and ARBITER.is_claimed(keys))
                filtered = actions
                if blocked:
                    filtered = [a for a in actions
                                if str(a.get("type", "")).lower() not in INPUT_ACTION_TYPES]
                    if len(filtered) != len(actions):
                        suppressed_any = True
                if not filtered:
                    continue
                owner_state = self._state(str(members[0].get("id", "")))
                center = owner_state.center
                last_res = owner_state.last_res
                rect = last_res.rect if last_res and last_res.w > 0 and last_res.h > 0 else None
                if self._fire({"id": owner_id}, filtered, center, rect):
                    dispatched = True
                    if actions_have_input(filtered):
                        ARBITER.note_fire("background", keys, yields)
            if suppressed_any:
                for rule in members:
                    st = self._state(str(rule.get("id", "")))
                    fires_per = max(1, int(rule.get("fires_per_present", 1) or 1))
                    st.presence_fires = max(st.presence_fires, fires_per)
            if not dispatched:
                continue
            for rule in members:
                st = self._state(str(rule.get("id", "")))
                st.last_fire = now
                st.count += 1
                st.presence_fires += 1
                st.prev_hit = True
            commit(self._runtime, fire, now)

        # 消失动作只属于后台常驻。
        for rule in rules:
            rid = str(rule.get("id", ""))
            st = self._state(rid)
            if st.present or not st.ever_present or not rule.get("enabled", True):
                continue
            fires_absence = max(0, int(rule.get("fires_per_absence", 1) or 0))
            if fires_absence and st.absence_fires >= fires_absence:
                continue
            cooldown = max(0, int(rule.get("miss_cooldown_ms",
                                           rule.get("cooldown_ms", 0)) or 0)) / 1000.0
            if now - st.last_miss_fire < cooldown:
                continue
            st.last_miss_fire = now
            st.absence_fires += 1
            for act in rule.get("miss_actions") or []:
                if isinstance(act, dict):
                    self._fire(rule, [act], (0, 0))

        if group.get("on_none_present"):
            any_present = any(st.present for st in self._states.values())
            grace = max(0, int(group.get("grace_ms", 600))) / 1000.0
            if any_present:
                self._group_had_any = True
                self._group_none_since = 0.0
            elif self._group_had_any:
                if not self._group_none_since:
                    self._group_none_since = now
                elif now - self._group_none_since >= grace:
                    self._group_had_any = False
                    self._group_none_since = 0.0
                    self._fire({"id": ""}, group.get("on_none_present"), (0, 0))

        ids = {str(r.get("id")) for r in rules}
        for rid in list(self._states):
            if rid not in ids:
                self._states.pop(rid, None)
        self._stop_evt.wait(max(0.05, int(group.get("poll_ms", 150)) / 1000.0))

    def status(self) -> list[dict]:
        out = []
        for rid, st in self._states.items():
            out.append({
                "id": rid,
                "present": st.present,
                "score": st.score,
                "count": st.count,
                "error": st.error,
                "present_s": st.present_s,
                "absent_s": st.absent_s,
                "skipped_count": st.skipped_count,
            })
        return out


__all__ = ["BackgroundRuleEngine", "RuleState"]
