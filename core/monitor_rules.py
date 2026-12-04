"""多图标监控：规则模型 + 匹配调度引擎。"""
from __future__ import annotations

import time
from pathlib import Path

from .actions import ActionContext, execute_actions
from .log import log
from .capture import make_source
from .clipboard import read_text as read_clipboard_text
from .screen import MatchResult, TemplateMatcher, grab, resolve_image_path
from .text_match import normalize_text_compare, normalize_text_range_bounds
from .rule_eval import (INPUT_ACTION_TYPES, GroupRuntime, PresenceTracker,
                        RuleState, RuleView, actions_have_input, can_fire, commit,
                        evaluate)
from .arbiter import ARBITER

DEFAULTS_RULE = {
    "name": "规则",
    "note": "",
    "enabled": True,
    "templates": [],
    "template_rect": [],
    "region": [],
    "roi": [],
    "match_source": "image",
    "text_source": "clipboard",
    "text_value": "",
    "text_compare": "contains",
    "text_range_min": "",
    "text_range_max": "",
    "text_range_bounds": "both",
    "ignore_case": True,
    "threshold": 0.85,
    "multiscale": False,
    "priority": 5,
    "cooldown_ms": 1000,
    "miss_cooldown_ms": 1000,
    "present_ms": 300,
    "absent_ms": 600,
    "poll_ms": 0,
    "fires_per_present": 1,
    "fires_per_absence": 1,
    "group": "",
    "recheck": True,
    "resident": False,
    "yield_to_script": True,
    "actions": [],
    "miss_actions": [],
}

DEFAULTS_GROUP = {
    "name": "监控组",
    "region": [0, 0, 0, 0],
    "poll_ms": 150,
    "match_mode": "any",
    "max_actions_per_tick": 1,
    "step_timeout_ms": 3000,
    "capture_mode": "screen",
    "window_title": "",
    "window_class": "",
    "window_process": "",
    "window_hwnd": 0,
    "grace_ms": 600,
    "adaptive_poll": True,
    "on_none_present": [],
    "timeout_actions": [],
    "rules": [],
    "links": [],
}


def _i(v, d=0):
    try:
        return int(float(v))
    except Exception:
        return d


def _f(v, d=0.0):
    try:
        return float(v)
    except Exception:
        return d


def normalize_priority(value, default: int = 5) -> int:
    number = _i(value, default)
    if 1 <= number <= 10:
        return number
    if number <= 0:
        return 1
    return max(1, min(10, int(round(number / 10.0))))


def valid_region(rect) -> bool:
    try:
        return (len(rect) >= 4 and int(rect[2]) > 0 and int(rect[3]) > 0)
    except Exception:
        return False


def rule_match_source(rule: dict) -> str:
    source = str((rule or {}).get("match_source", "image") or "image").lower()
    return "text" if source == "text" else "image"


def rule_requires_template(rule: dict) -> bool:
    return rule_match_source(rule) != "text"


def rule_needs_clipboard(rule: dict) -> bool:
    if rule_match_source(rule) != "text":
        return False
    if normalize_text_compare(rule.get("text_compare", "contains")) == "between":
        return False
    return str(rule.get("text_source", "clipboard") or "clipboard").lower() != "input"


def union_regions(regions) -> list[int]:
    rects = []
    for rect in regions or []:
        if valid_region(rect):
            x, y, w, h = [int(v) for v in rect[:4]]
            rects.append((x, y, x + w, y + h))
    if not rects:
        return []
    left = min(r[0] for r in rects)
    top = min(r[1] for r in rects)
    right = max(r[2] for r in rects)
    bottom = max(r[3] for r in rects)
    return [left, top, max(1, right - left), max(1, bottom - top)]


DEFAULT_EXEC_POLICY = {
    "run_mode": "once",
    "timeout_ms": 8000,
    "on_timeout": "continue",
}


def normalize_exec_policy(d: dict | None = None) -> dict:
    d = d or {}
    mode = str(d.get("run_mode", d.get("mode", "once")) or "once").lower()
    if mode not in ("once", "continuous"):
        mode = "once"
    on_timeout = str(d.get("on_timeout", "continue") or "continue").lower()
    if on_timeout not in ("continue", "stop_script"):
        on_timeout = "continue"
    return {
        "run_mode": mode,
        "timeout_ms": max(0, _i(d.get("timeout_ms", 8000), 8000)),
        "on_timeout": on_timeout,
    }


def exec_policy_from_group(d: dict | None = None) -> dict:
    d = d or {}
    return normalize_exec_policy(d.get("exec_policy") if isinstance(d.get("exec_policy"), dict)
                                 else DEFAULT_EXEC_POLICY)


def apply_exec_policy(d: dict, policy: dict | None) -> dict:
    p = normalize_exec_policy(policy)
    d["exec_policy"] = dict(p)
    return p


def normalize_rule(d: dict, idx: int = 0, scope: str = "background",
                   warnings: list | None = None) -> dict:
    out = dict(DEFAULTS_RULE)
    d = d or {}
    out.update(d)
    out["id"] = str(d.get("id") or ("r%d" % (idx + 1)))
    out["name"] = str(d.get("name", "规则%d" % (idx + 1)))
    tpls = d.get("templates")
    if isinstance(tpls, list):
        seen = set()
        out["templates"] = []
        for x in tpls:
            t = str(x)
            if t and t not in seen:
                seen.add(t)
                out["templates"].append(t)
    else:
        t = str(d.get("template", "") or "")
        out["templates"] = [t] if t else []
    out.pop("template", None)
    out["template_rect"] = [_i(v) for v in (d.get("template_rect") or [])][:4]
    rule_region = [_i(v) for v in (d.get("region") or [])][:4]
    out["region"] = rule_region if valid_region(rule_region) else []
    out["roi"] = [_i(v) for v in (d.get("roi") or [])][:4]
    out["match_source"] = rule_match_source(d)
    out["text_source"] = "input" if str(d.get("text_source", "clipboard")).lower() == "input" else "clipboard"
    out["text_value"] = str(d.get("text_value", "") or "")[:4096]
    out["text_compare"] = normalize_text_compare(d.get("text_compare", "contains"))
    out["text_range_min"] = str(d.get("text_range_min", "") or "")[:128]
    out["text_range_max"] = str(d.get("text_range_max", "") or "")[:128]
    out["text_range_bounds"] = normalize_text_range_bounds(d.get("text_range_bounds", "both"))
    out["ignore_case"] = bool(d.get("ignore_case", True))
    out["threshold"] = max(0.1, min(0.999, _f(d.get("threshold", 0.85), 0.85)))
    out["multiscale"] = bool(d.get("multiscale", False))
    out["priority"] = normalize_priority(d.get("priority", 5), 5)
    out["cooldown_ms"] = max(0, _i(d.get("cooldown_ms", 1000), 1000))
    out["miss_cooldown_ms"] = max(0, _i(d.get("miss_cooldown_ms", out["cooldown_ms"]),
                                       out["cooldown_ms"]))
    out["poll_ms"] = max(0, _i(d.get("poll_ms", 0), 0))
    out["present_ms"] = max(0, _i(d.get("present_ms", 300), 300))
    out["absent_ms"] = max(0, _i(d.get("absent_ms", 600), 600))
    out["fires_per_present"] = max(0, _i(d.get("fires_per_present", 1), 1))
    out["fires_per_absence"] = max(0, _i(d.get("fires_per_absence", 1), 1))
    out["group"] = str(d.get("group", "") or "")
    out["recheck"] = bool(d.get("recheck", True))
    out["enabled"] = bool(d.get("enabled", True))
    out["resident"] = bool(d.get("resident", False))
    out["yield_to_script"] = bool(d.get("yield_to_script", True))
    if not out["enabled"]:
        out["resident"] = False
    out["actions"] = [a for a in (d.get("actions") or []) if isinstance(a, dict)]
    out["miss_actions"] = [a for a in (d.get("miss_actions") or []) if isinstance(a, dict)]
    if scope == "node":
        for key in ("poll_ms", "resident", "yield_to_script"):
            out.pop(key, None)
    return out


def normalize_link(d: dict, idx: int = 0, scope: str = "background") -> dict:
    d = d or {}
    out = {
        "id": str(d.get("id") or ("g%d" % (idx + 1))),
        "name": str(d.get("name", "关联组%d" % (idx + 1))),
        "type": str(d.get("type", "exclusive")),
        "members": [str(v) for v in (d.get("members") or [])],
        "priority": _i(d.get("priority", 50), 50),
        "timeout_ms": max(0, _i(d.get("timeout_ms", 3000), 3000)),
        "actions": [a for a in (d.get("actions") or []) if isinstance(a, dict)],
        "yield_to_script": bool(d.get("yield_to_script", True)),
    }
    if scope == "node":
        out.pop("yield_to_script", None)
    return out


def normalize_monitor_group(d: dict, scope: str = "background",
                            warnings: list | None = None) -> dict:
    scope = "node" if scope == "node" else "background"
    out = dict(DEFAULTS_GROUP)
    d = d or {}
    out.update(d)
    for key in ("run_mode", "timeout_ms", "on_timeout", "stop_on_match",
                "monitor_error_policy", "on_error"):
        out.pop(key, None)
    out["schema"] = 2
    out["name"] = str(d.get("name", "监控组"))
    out["region"] = [_i(v) for v in (d.get("region") or [0, 0, 0, 0])][:4]
    out["poll_ms"] = max(20, _i(d.get("poll_ms", 150), 150))
    out["match_mode"] = str(d.get("match_mode", "any"))
    out["max_actions_per_tick"] = max(0, _i(d.get("max_actions_per_tick", 1), 1))
    out["step_timeout_ms"] = max(0, _i(d.get("step_timeout_ms", 3000), 3000))
    out["capture_mode"] = str(d.get("capture_mode", "screen"))
    out["window_title"] = str(d.get("window_title", "") or "")
    out["window_class"] = str(d.get("window_class", "") or "")
    out["window_process"] = str(d.get("window_process", "") or "")
    out["window_hwnd"] = _i(d.get("window_hwnd", 0), 0)
    if scope == "node":
        out["exec_policy"] = exec_policy_from_group(d)
        out["timeout_actions"] = [a for a in (d.get("timeout_actions") or [])
                                  if isinstance(a, dict)]
        out.pop("grace_ms", None)
        out.pop("on_none_present", None)
    else:
        out.pop("exec_policy", None)
        out.pop("timeout_actions", None)
        out["grace_ms"] = max(0, _i(d.get("grace_ms", 600), 600))
        out["on_none_present"] = [a for a in (d.get("on_none_present") or [])
                                  if isinstance(a, dict)]
    rules = []
    seen = set()
    for i, r in enumerate(d.get("rules") or []):
        if not isinstance(r, dict):
            continue
        nr = normalize_rule(r, i, scope=scope, warnings=warnings)
        while nr["id"] in seen:
            nr["id"] += "_"
        seen.add(nr["id"])
        rules.append(nr)
    out["rules"] = rules
    group_region = list(out["region"])
    migrated_regions = []
    for rule in rules:
        region = list(rule.get("region") or [])
        if not valid_region(region):
            roi = rule.get("roi") or []
            if valid_region(group_region) and valid_region(roi):
                region = [int(group_region[0]) + int(roi[0]),
                          int(group_region[1]) + int(roi[1]),
                          int(roi[2]), int(roi[3])]
            elif valid_region(group_region):
                region = list(group_region)
            else:
                region = []
        rule["region"] = region
        rule["roi"] = []
        if valid_region(region):
            migrated_regions.append(region)
    if migrated_regions:
        out["region"] = union_regions(migrated_regions)
    links = []
    by_id = {r["id"]: r for r in rules}
    for i, l in enumerate(d.get("links") or []):
        if not isinstance(l, dict):
            continue
        nl = normalize_link(l, i, scope=scope)
        missing = [rid for rid in nl["members"] if rid not in by_id]
        nl["members"] = [rid for rid in nl["members"] if rid in by_id]
        if missing and warnings is not None:
            warnings.append("规则关系「%s」缺少成员：%s" % (nl.get("name", nl["id"]), ", ".join(missing)))
        if not nl["members"]:
            if warnings is not None:
                warnings.append("规则关系「%s」没有有效成员，已忽略" % nl.get("name", nl["id"]))
            continue
        links.append(nl)
    out["links"] = links
    for r in rules:
        if r.get("group") and not any(l["id"] == r["group"] for l in links):
            r["group"] = ""
    if scope == "background" and warnings is not None:
        for l in links:
            members = [next((r for r in rules if r["id"] == rid), None) for rid in l["members"]]
            if any(r and not r.get("resident", False) for r in members):
                warnings.append("规则关系「%s」含非常驻成员，后台不参与运行" % l.get("name", l["id"]))
    return out


def group_to_event(d: dict) -> dict:
    ev = normalize_monitor_group(d, scope="node")
    ev["type"] = "monitor_group"
    ev["delay"] = 0
    return ev


def rule_templates(rule: dict) -> list[str]:
    tpls = rule.get("templates") or []
    if not tpls and rule.get("template"):
        tpls = [rule["template"]]
    return [str(t) for t in tpls if str(t)]


def resolve_rule_templates(rule: dict, base_dirs=()) -> dict:
    """返回一份模板路径已解析的规则副本，不修改原始配置。"""
    out = dict(rule)
    tpls = [resolve_image_path(t, base_dirs) for t in rule_templates(rule)]
    out["templates"] = tpls
    if tpls:
        out["template"] = tpls[0]
    elif rule.get("template"):
        out["template"] = resolve_image_path(str(rule.get("template")), base_dirs)
    else:
        out["template"] = ""
    return out


def rule_has_template(rule: dict, base_dirs=()) -> bool:
    for t in rule_templates(rule):
        if Path(resolve_image_path(t, base_dirs)).is_file():
            return True
    return False


def match_rule(matcher: TemplateMatcher, frame, region, rule, origin=(0, 0),
               clipboard_text: str | None = None) -> MatchResult:
    ox, oy = int(origin[0]), int(origin[1])
    x, y, w, h = [int(v) for v in region]
    rule_region = rule.get("region") or []
    if valid_region(rule_region):
        ax, ay, aw, ah = [int(v) for v in rule_region[:4]]
    else:
        roi = rule.get("roi") or []
        if len(roi) == 4 and roi[2] > 0 and roi[3] > 0:
            ax, ay, aw, ah = x + int(roi[0]), y + int(roi[1]), int(roi[2]), int(roi[3])
        else:
            ax, ay, aw, ah = x, y, w, h
    rx = max(0, ax - x)
    ry = max(0, ay - y)
    rw = min(aw, frame.shape[1] - rx)
    rh = min(ah, frame.shape[0] - ry)
    if rw <= 0 or rh <= 0:
        return MatchResult(error="监控区域无效")
    sub = frame[ry:ry + rh, rx:rx + rw]
    base_x, base_y = x + rx + ox, y + ry + oy
    if rule_match_source(rule) == "text":
        from .text_match import match_text_rule
        return match_text_rule(sub, base_x, base_y, rule, clipboard_text,
                               (base_x, base_y, rw, rh))
    tpls = rule_templates(rule)
    if not tpls:
        return MatchResult(error="未选择图标模板")
    best = MatchResult()
    for tpl in tpls:
        res = matcher.find(sub, tpl, rule["threshold"], rule["multiscale"])
        if res.score > best.score:
            best = res
    best.x += base_x
    best.y += base_y
    return best


class MonitorEngine:
    """Execute one monitor_group script step against a shared evaluator."""

    def __init__(self, matcher: TemplateMatcher):
        self.matcher = matcher

    def run(self, group: dict, player, script_dir: Path, stop_event, pause_event,
            on_status) -> str | tuple[str, str]:
        group = normalize_monitor_group(group, scope="node")
        owner_id = "monitor:%s:%s" % (id(group), time.monotonic())
        try:
            source = make_source(group)
        except Exception as exc:
            on_status("抓屏源不可用: %s" % exc, None)
            return ("error", "capture_error")
        try:
            return self._run_inner(group, player, script_dir, stop_event, pause_event,
                                   on_status, source, owner_id)
        finally:
            ARBITER.release(owner_id)
            source.close()

    def _run_inner(self, group: dict, player, script_dir: Path, stop_event, pause_event,
                   on_status, source, owner_id: str) -> str | tuple[str, str]:
        group = normalize_monitor_group(group, scope="node")
        is_screen = getattr(source, "mode", "screen") == "screen"
        origin = (0, 0) if is_screen else source.origin

        def _grab_frame(rect):
            return grab(rect) if is_screen else source.grab(rect)

        region = [int(v) for v in group["region"]]
        if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            on_status("监控组区域无效", None)
            return ("error", "invalid_region")

        rules = []
        for raw in group["rules"]:
            rr = resolve_rule_templates(raw, (script_dir,))
            if rule_requires_template(rr) and not rule_has_template(rr):
                msg = "图标模板缺失：%s" % rr.get("name", rr.get("id", "规则"))
                on_status(msg, None)
                return ("error", "no_template")
            rules.append(rr)
        group = dict(group)
        group["rules"] = rules
        links = group["links"]
        if not rules:
            on_status("监控组没有可用规则", None)
            return ("error", "no_template")

        by_id = {r["id"]: r for r in rules}
        node_has_input = any(actions_have_input(r.get("actions")) or
                             actions_have_input(r.get("miss_actions")) for r in rules)
        if any(actions_have_input(l.get("actions")) for l in links):
            node_has_input = True
        if actions_have_input(group.get("timeout_actions")):
            node_has_input = True
        if node_has_input:
            ARBITER.claim(owner_id, set().union(*(ARBITER.keys_for_rule(r) for r in rules)))
        states = {r["id"]: RuleState() for r in rules}
        results = {r["id"]: MatchResult() for r in rules}
        clipboard_text = None
        clipboard_loaded = False
        runtime = GroupRuntime()
        tracker = PresenceTracker()
        policy = group.get("exec_policy") or exec_policy_from_group(group)
        run_mode = policy["run_mode"]
        timeout_ms = policy["timeout_ms"]
        on_timeout = policy["on_timeout"]
        endless = run_mode == "continuous" and timeout_ms <= 0
        on_status("多图标监控启动：%d 条规则%s"
                  % (len(rules), " · 持续运行（需手动停止）" if endless else ""), None)

        t0 = time.monotonic()
        paused_total = 0.0
        capture_failed_since = 0.0

        while not stop_event.is_set():
            if pause_event.is_set():
                pause_started = time.monotonic()
                while pause_event.is_set() and not stop_event.is_set():
                    time.sleep(0.05)
                paused_total += time.monotonic() - pause_started
                continue

            try:
                frame = _grab_frame(region)
                capture_failed_since = 0.0
            except Exception as exc:
                now = time.monotonic()
                if not capture_failed_since:
                    capture_failed_since = now
                    on_status("监控抓屏失败，正在重试: %s" % exc, None)
                if now - capture_failed_since >= 3.0:
                    on_status("抓屏连续失败 3 秒", None)
                    return ("error", "capture_lost")
                stop_event.wait(0.2)
                continue

            now = time.monotonic()
            miss_completion_candidate = False
            for rule in rules:
                rid = rule["id"]
                st = states[rid]
                if not rule.get("enabled", True):
                    st.present = False
                    st.hit_since = 0.0
                    st.miss_since = 0.0
                    st.presence_fires = 0
                    st.prev_hit = False
                    results[rid] = MatchResult()
                    continue
                try:
                    if rule_needs_clipboard(rule) and not clipboard_loaded:
                        clipboard_text = read_clipboard_text()
                        clipboard_loaded = True
                    if str(rule.get("match_source", "image")) == "text":
                        res = match_rule(self.matcher, frame, region, rule, origin,
                                         clipboard_text=clipboard_text)
                    else:
                        res = match_rule(self.matcher, frame, region, rule, origin)
                    if res.error:
                        st.error = res.error
                        st.next_due = now + 0.2
                        results[rid] = res
                        continue
                except Exception as exc:
                    on_status("规则匹配失败：%s" % rule.get("name", rid), None)
                    log("规则匹配失败 %s: %s" % (rule.get("name", rid), exc), "WARN")
                    return ("error", "match_error")
                results[rid] = res
                st.score = float(res.score)
                st.center = tuple(res.center)
                st.last_res = res
                was_present = bool(st.present)
                tracker.update(rule, st, res.score >= rule["threshold"], now)
                if was_present and not st.present and rule.get("miss_actions"):
                    fires_absence = max(0, int(rule.get("fires_per_absence", 1) or 0))
                    if fires_absence and st.absence_fires >= fires_absence:
                        continue
                    cooldown = max(0, int(rule.get("miss_cooldown_ms",
                                                   rule.get("cooldown_ms", 0)) or 0)) / 1000.0
                    if now - st.last_miss_fire < cooldown:
                        continue
                    miss_keys = ARBITER.keys_for_rule(rule)
                    recent_bg = ARBITER.recent_background(
                        miss_keys, max(1000, int(rule.get("miss_cooldown_ms", 0) or 0)))
                    acts = list(rule.get("miss_actions") or [])
                    if recent_bg:
                        acts = [a for a in acts
                                if str(a.get("type", "")).lower() not in INPUT_ACTION_TYPES]
                    if not acts:
                        continue
                    ctx = ActionContext(str(rule.get("name", rid)), res,
                                        (int(origin[0]) + region[0],
                                         int(origin[1]) + region[1], region[2], region[3]),
                                        frame, script_dir, rule)
                    status = execute_actions(player, acts, ctx)
                    if status == "stopped":
                        return "stopped"
                    if status == "stop_script":
                        return "stop_script"
                    if status == "stop_monitor":
                        return "ok"
                    if status == "input_busy":
                        continue
                    st.last_miss_fire = now
                    st.absence_fires += 1
                    if not (rule.get("actions") or []):
                        miss_completion_candidate = True
                    if actions_have_input(acts):
                        ARBITER.note_fire("script", miss_keys, True)
                    on_status("消失：%s" % rule.get("name", rid), None)

            views = {}
            for rule in rules:
                rid = rule["id"]
                st = states[rid]
                present = bool(st.present)
                fire_ok = can_fire(rule, st, now)
                if present and not (rule.get("actions") or []):
                    fire_ok = False
                exhausted = bool(present and not fire_ok and
                                 int(rule.get("fires_per_present", 1) or 1) > 0 and
                                 st.presence_fires >= int(rule.get("fires_per_present", 1) or 1))
                views[rid] = RuleView(rid=rid, priority=int(rule.get("priority", 5) or 5),
                                      order=rules.index(rule), present=present,
                                      can_fire=fire_ok, score=float(st.score),
                                      presence_exhausted=exhausted)

            fires = evaluate(views, links, group, runtime, now)
            fired_this = False
            cycle_complete = False
            for fire in fires:
                if stop_event.is_set():
                    break
                members = [by_id[rid] for rid in fire.member_rids if rid in by_id]
                if not members:
                    continue

                if any(r.get("recheck", True) for r in members):
                    try:
                        f2 = _grab_frame(region)
                        checked = {}
                        ok = True
                        for r in members:
                            if str(r.get("match_source", "image")) == "text":
                                fr = match_rule(self.matcher, f2, region, r, origin,
                                                clipboard_text=clipboard_text)
                            else:
                                fr = match_rule(self.matcher, f2, region, r, origin)
                            checked[r["id"]] = fr
                            if fr.score < r["threshold"]:
                                ok = False
                                break
                        if not ok:
                            on_status("规则失效，已跳过：%s" % " / ".join(
                                r.get("name", r["id"]) for r in members), None)
                            continue
                        frame = f2
                        for rid, fr in checked.items():
                            results[rid] = fr
                            states[rid].score = float(fr.score)
                            states[rid].center = tuple(fr.center)
                            states[rid].last_res = fr
                    except Exception:
                        pass

                fire_keys = set()
                for r in members:
                    fire_keys.update(ARBITER.keys_for_rule(r))
                window_ms = max([1000] + [max(0, int(r.get("cooldown_ms", 0) or 0))
                                          for r in members])
                recent = node_has_input and ARBITER.recent_background(fire_keys, window_ms)

                executions = []
                if fire.actions is not None:
                    first = members[0]
                    executions.append((list(fire.actions), results[first["id"]],
                                       str(first.get("name", first["id"]))))
                else:
                    for r in members:
                        acts = r.get("actions") or []
                        if acts:
                            executions.append((list(acts), results[r["id"]],
                                               str(r.get("name", r["id"]))))

                dispatched = False
                input_dispatched = False
                for actions, match, rule_name in executions:
                    if stop_event.is_set():
                        break
                    if recent:
                        actions = [a for a in actions
                                   if str(a.get("type", "")).lower() not in INPUT_ACTION_TYPES]
                    if not actions:
                        continue
                    ctx = ActionContext(rule_name, match,
                                        (int(origin[0]) + region[0], int(origin[1]) + region[1],
                                         region[2], region[3]),
                                        frame, script_dir, members[0])
                    status = execute_actions(player, actions, ctx)
                    if status == "stopped":
                        return "stopped"
                    if status == "stop_script":
                        return "stop_script"
                    if status == "stop_monitor":
                        return "ok"
                    if status == "input_busy":
                        continue
                    dispatched = True
                    if actions_have_input(actions):
                        input_dispatched = True

                if not dispatched:
                    continue
                if input_dispatched:
                    ARBITER.note_fire("script", fire_keys, True)

                for r in members:
                    st = states[r["id"]]
                    st.last_fire = now
                    st.count += 1
                    st.presence_fires += 1
                    st.prev_hit = True
                    on_status("命中：%s  score=%.3f  @(%d,%d)" % (
                        r.get("name", r["id"]), results[r["id"]].score,
                        results[r["id"]].center[0], results[r["id"]].center[1]), None)
                    log("monitor rule=%s score=%.3f at=%s" % (
                        r.get("name", r["id"]), results[r["id"]].score,
                        results[r["id"]].center))
                commit(runtime, fire, now)
                fired_this = True
                if fire.completes_cycle:
                    cycle_complete = True

            if run_mode == "once":
                if not fired_this and miss_completion_candidate:
                    return "ok"
                if str(group.get("match_mode", "any")) != "sequence" and fired_this:
                    return "ok"
                if str(group.get("match_mode", "any")) == "sequence" and cycle_complete:
                    return "ok"

            elapsed_ms = (time.monotonic() - t0 - paused_total) * 1000.0
            if timeout_ms > 0 and elapsed_ms >= timeout_ms:
                timeout_actions = group.get("timeout_actions") or []
                if timeout_actions:
                    ctx = ActionContext("监控超时", MatchResult(),
                                        (int(origin[0]) + region[0],
                                         int(origin[1]) + region[1], region[2], region[3]),
                                        frame, script_dir, group)
                    status = execute_actions(player, timeout_actions, ctx)
                    if status == "stopped":
                        return "stopped"
                    if status == "stop_script":
                        return "stop_script"
                    if status == "stop_monitor":
                        return "ok"
                    if status == "input_busy":
                        stop_event.wait(0.05)
                if on_timeout == "stop_script":
                    on_status("监控组超时，停止当前脚本", None)
                    return "stop_script"
                on_status("监控组超时，继续下一步", None)
                return "timeout"
            stop_event.wait(max(0.02, group["poll_ms"] / 1000.0))
        return "stopped"
