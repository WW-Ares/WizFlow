"""多图标监控：规则模型 + 匹配调度引擎。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from .actions import ActionContext, execute_actions
from .log import log
from .capture import make_source
from .screen import MatchResult, TemplateMatcher, grab, resolve_image_path

DEFAULTS_RULE = {
    "name": "规则",
    "enabled": True,
    "template": "",
    "templates": [],
    "template_rect": [],
    "roi": [],
    "threshold": 0.85,
    "multiscale": True,
    "priority": 50,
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
    "actions": [],
    "miss_actions": [],
}

DEFAULTS_GROUP = {
    "name": "监控组",
    "region": [0, 0, 0, 0],
    "poll_ms": 150,
    "match_mode": "any",
    "max_actions_per_tick": 1,
    "run_mode": "continuous",
    "timeout_ms": 0,
    "stop_on_match": False,
    "capture_mode": "screen",
    "window_title": "",
    "window_class": "",
    "window_process": "",
    "window_hwnd": 0,
    "grace_ms": 600,
    "adaptive_poll": True,
    "on_none_present": [],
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
    if isinstance(d.get("exec_policy"), dict):
        return normalize_exec_policy(d["exec_policy"])
    legacy_mode = str(d.get("run_mode", "continuous") or "continuous").lower()
    if d.get("stop_on_match"):
        legacy_mode = "once"
    return normalize_exec_policy({
        "run_mode": legacy_mode,
        "timeout_ms": d.get("timeout_ms", 0),
        "on_timeout": d.get("on_timeout", "continue"),
    })


def apply_exec_policy(d: dict, policy: dict | None) -> dict:
    p = normalize_exec_policy(policy)
    d["exec_policy"] = dict(p)
    d["run_mode"] = p["run_mode"]
    d["timeout_ms"] = p["timeout_ms"]
    d["on_timeout"] = p["on_timeout"]
    return p


def normalize_rule(d: dict, idx: int = 0) -> dict:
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
    out["template"] = out["templates"][0] if out["templates"] else str(d.get("template", "") or "")
    out["template_rect"] = [_i(v) for v in (d.get("template_rect") or [])][:4]
    out["roi"] = [_i(v) for v in (d.get("roi") or [])][:4]
    out["threshold"] = max(0.1, min(0.999, _f(d.get("threshold", 0.85), 0.85)))
    out["multiscale"] = bool(d.get("multiscale", True))
    out["priority"] = _i(d.get("priority", 50), 50)
    out["cooldown_ms"] = max(0, _i(d.get("cooldown_ms", 1000), 1000))
    out["miss_cooldown_ms"] = max(0, _i(d.get("miss_cooldown_ms", out["cooldown_ms"]),
                                       out["cooldown_ms"]))
    out["poll_ms"] = max(0, _i(d.get("poll_ms", 0), 0))
    present = d.get("present_ms", None)
    absent = d.get("absent_ms", None)
    if present is None:
        if "stable_frames" in d:
            sf = max(1, _i(d.get("stable_frames", 1), 1))
            poll = max(30, _i(d.get("poll_ms", 0) or 150, 150))
            present = 0 if sf <= 1 else (sf - 1) * poll
        else:
            present = 300
    if absent is None:
        absent = 600
    out["present_ms"] = max(0, _i(present, 300))
    out["absent_ms"] = max(0, _i(absent, 600))
    if "fires_per_present" in d:
        fires = _i(d.get("fires_per_present", 1), 1)
    elif "require_absence" in d:
        fires = 1 if bool(d.get("require_absence", True)) else 0
    else:
        fires = 1
    out["fires_per_present"] = max(0, fires)
    out["fires_per_absence"] = max(0, _i(d.get("fires_per_absence", 1), 1))
    out["group"] = str(d.get("group", "") or "")
    out["recheck"] = bool(d.get("recheck", True))
    out["enabled"] = bool(d.get("enabled", True))
    out["resident"] = bool(d.get("resident", False))
    if not out["enabled"]:
        out["resident"] = False
    actions = d.get("actions") or []
    out["actions"] = [a for a in actions if isinstance(a, dict)]
    miss = d.get("miss_actions") or []
    out["miss_actions"] = [a for a in miss if isinstance(a, dict)]
    return out


def normalize_link(d: dict, idx: int = 0) -> dict:
    d = d or {}
    return {
        "id": str(d.get("id") or ("g%d" % (idx + 1))),
        "name": str(d.get("name", "关联组%d" % (idx + 1))),
        "type": str(d.get("type", "exclusive")),
        "members": [str(v) for v in (d.get("members") or [])],
        "priority": _i(d.get("priority", 50), 50),
        "timeout_ms": max(0, _i(d.get("timeout_ms", 3000), 3000)),
        "actions": [a for a in (d.get("actions") or []) if isinstance(a, dict)],
    }


def normalize_monitor_group(d: dict) -> dict:
    out = dict(DEFAULTS_GROUP)
    d = d or {}
    out.update(d)
    out["name"] = str(d.get("name", "监控组"))
    out["region"] = [_i(v) for v in (d.get("region") or [0, 0, 0, 0])][:4]
    out["poll_ms"] = max(20, _i(d.get("poll_ms", 150), 150))
    out["match_mode"] = str(d.get("match_mode", "any"))
    out["max_actions_per_tick"] = max(0, _i(d.get("max_actions_per_tick", 1), 1))
    policy = exec_policy_from_group(d)
    out["exec_policy"] = policy
    out["run_mode"] = policy["run_mode"]
    out["timeout_ms"] = policy["timeout_ms"]
    out["on_timeout"] = policy["on_timeout"]
    out["grace_ms"] = max(0, _i(d.get("grace_ms", 600), 600))
    out["on_none_present"] = [a for a in (d.get("on_none_present") or [])
                              if isinstance(a, dict)]
    out["stop_on_match"] = bool(d.get("stop_on_match", False))
    out["capture_mode"] = str(d.get("capture_mode", "screen"))
    out["window_title"] = str(d.get("window_title", "") or "")
    out["window_class"] = str(d.get("window_class", "") or "")
    out["window_process"] = str(d.get("window_process", "") or "")
    out["window_hwnd"] = _i(d.get("window_hwnd", 0), 0)
    rules = []
    seen = set()
    for i, r in enumerate(d.get("rules") or []):
        nr = normalize_rule(r, i)
        while nr["id"] in seen:
            nr["id"] += "_"
        seen.add(nr["id"])
        rules.append(nr)
    out["rules"] = rules
    links = []
    for i, l in enumerate(d.get("links") or []):
        links.append(normalize_link(l, i))
    out["links"] = links
    by_id = {r["id"]: r for r in rules}
    for l in links:
        l["members"] = [rid for rid in l["members"] if rid in by_id]
    for r in rules:
        if r["group"] and not any(l["id"] == r["group"] for l in links):
            r["group"] = ""
    return out


def group_to_event(d: dict) -> dict:
    ev = normalize_monitor_group(d)
    ev["type"] = "monitor_group"
    ev["delay"] = 0
    return ev


def _abs_roi(region, roi):
    x, y, w, h = [int(v) for v in region]
    if len(roi) == 4 and roi[2] > 0 and roi[3] > 0:
        return x + int(roi[0]), y + int(roi[1]), int(roi[2]), int(roi[3])
    return x, y, w, h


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


def match_rule(matcher: TemplateMatcher, frame, region, rule, origin=(0, 0)) -> MatchResult:
    ox, oy = int(origin[0]), int(origin[1])
    tpls = rule_templates(rule)
    if not tpls:
        return MatchResult()
    x, y, w, h = [int(v) for v in region]
    roi = rule.get("roi") or []
    if len(roi) == 4 and roi[2] > 0 and roi[3] > 0:
        rx = max(0, int(roi[0]))
        ry = max(0, int(roi[1]))
        rw = min(int(roi[2]), max(1, frame.shape[1] - rx))
        rh = min(int(roi[3]), max(1, frame.shape[0] - ry))
        sub = frame[ry:ry + rh, rx:rx + rw]
        base_x, base_y = x + rx + ox, y + ry + oy
    else:
        sub = frame
        base_x, base_y = x + ox, y + oy
    best = MatchResult()
    for tpl in tpls:
        res = matcher.find(sub, tpl, rule["threshold"], rule["multiscale"])
        if res.score > best.score:
            best = res
    best.x += base_x
    best.y += base_y
    return best


@dataclass
class RuleState:
    streak: int = 0
    hit_since: float = 0.0
    miss_since: float = 0.0
    present: bool = False
    presence_fires: int = 0
    prev_hit: bool = False
    last_fire: float = 0.0
    count: int = 0
    last_match: MatchResult = field(default_factory=MatchResult)


class MonitorEngine:
    def __init__(self, matcher: TemplateMatcher):
        self.matcher = matcher

    def run(self, group: dict, player, script_dir: Path, stop_event, pause_event,
            on_status) -> str:
        group = normalize_monitor_group(group)
        try:
            source = make_source(group)
        except Exception as exc:
            on_status("抓屏源不可用: %s" % exc, None)
            return "capture_error"
        try:
            return self._run_inner(group, player, script_dir, stop_event, pause_event,
                                   on_status, source)
        finally:
            source.close()

    def _run_inner(self, group: dict, player, script_dir: Path, stop_event, pause_event,
                   on_status, source) -> str:
        group = normalize_monitor_group(group)
        is_screen = getattr(source, "mode", "screen") == "screen"
        origin = (0, 0) if is_screen else source.origin

        def _grab_frame(rect):
            return grab(rect) if is_screen else source.grab(rect)

        region = [int(v) for v in group["region"]]
        if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            on_status("监控组区域无效", None)
            return "invalid_region"
        raw_rules = group["rules"]
        rules = []
        for r in raw_rules:
            rr = resolve_rule_templates(r, (script_dir,))
            if not rule_has_template(rr):
                log("监控规则模板不存在，已跳过: %s" % rr.get("name", rr.get("id", "")))
                continue
            rules.append(rr)
        links = group["links"]
        if not rules:
            on_status("监控组没有可用模板的规则", None)
            return "empty"
        by_id = {r["id"]: r for r in rules}
        states = {r["id"]: RuleState() for r in rules}
        link_states = {l["id"]: {"step": 0, "deadline": 0.0, "prev_hit": False} for l in links}
        gseq = {"idx": 0, "deadline": 0.0}
        t0 = time.perf_counter()
        policy = group.get("exec_policy") or exec_policy_from_group(group)
        run_mode = policy["run_mode"]
        timeout_ms = policy["timeout_ms"]
        on_timeout = policy["on_timeout"]
        endless = run_mode == "continuous" and timeout_ms <= 0 and not group["stop_on_match"]
        on_status("多图标监控启动：%d 条规则%s"
                  % (len(rules), " · 持续运行（需手动停止）" if endless else ""), None)

        while not stop_event.is_set():
            if pause_event.is_set():
                time.sleep(0.05)
                continue
            try:
                frame = _grab_frame(region)
            except Exception as exc:
                on_status("监控抓屏失败: %s" % exc, None)
                time.sleep(0.5)
                continue
            now = time.perf_counter() * 1000.0
            results = {}
            for rule in rules:
                if not rule.get("enabled", True):
                    st = states[rule["id"]]
                    st.hit_since = 0.0
                    st.miss_since = 0.0
                    st.present = False
                    st.streak = 0
                    st.presence_fires = 0
                    results[rule["id"]] = MatchResult()
                    continue
                try:
                    res = match_rule(self.matcher, frame, region, rule, origin)
                except Exception as exc:
                    log("规则匹配失败 %s: %s" % (rule["name"], exc), "WARN")
                    res = MatchResult()
                results[rule["id"]] = res
                st = states[rule["id"]]
                if res.score >= rule["threshold"]:
                    if st.hit_since == 0:
                        st.hit_since = now
                    st.miss_since = 0.0
                    st.streak += 1
                    st.last_match = res
                else:
                    if st.miss_since == 0:
                        st.miss_since = now
                    st.hit_since = 0.0
                    st.streak = 0

            # 出现/消失沿用与后台规则相同的时间制语义：短暂漏帧不重置次数。
            for rule in rules:
                if not rule.get("enabled", True):
                    continue
                st = states[rule["id"]]
                hit = results[rule["id"]].score >= rule["threshold"]
                if (not st.present and hit and st.hit_since
                        and (now - st.hit_since) >= rule["present_ms"]):
                    st.present = True
                elif (st.present and not hit and st.miss_since
                      and (now - st.miss_since) >= rule["absent_ms"]):
                    st.present = False
                    st.presence_fires = 0

            def eligible(rule):
                st = states[rule["id"]]
                if not rule.get("enabled", True) or not st.present:
                    return False
                fires = max(0, int(rule.get("fires_per_present", 1) or 0))
                if fires and st.presence_fires >= fires:
                    return False
                if st.last_fire and (now - st.last_fire) < rule["cooldown_ms"]:
                    return False
                return True

            def cand_rule(rule, res):
                return {"kind": "rule", "executions": [(rule["actions"], res, rule["name"])],
                        "priority": rule["priority"], "score": res.score,
                        "order": rules.index(rule), "rules": [rule], "match": res}

            candidates = []
            linked = set()
            for link in links:
                linked.update(link["members"])
            for idx, rule in enumerate(rules):
                if rule["id"] in linked:
                    continue
                if eligible(rule) and results[rule["id"]].score >= rule["threshold"]:
                    candidates.append(cand_rule(rule, results[rule["id"]]))

            for link in links:
                members = [by_id[r] for r in link["members"] if r in by_id and by_id[r].get("enabled", True)]
                if not members:
                    continue
                typ = link["type"]
                if typ == "exclusive":
                    hits = [r for r in members
                            if results[r["id"]].score >= r["threshold"] and eligible(r)]
                    if hits:
                        best = max(hits, key=lambda r: (r["priority"], results[r["id"]].score))
                        candidates.append(cand_rule(best, results[best["id"]]))
                elif typ == "all":
                    ok = (all(results[r["id"]].score >= r["threshold"] for r in members)
                          and all(eligible(r) for r in members))
                    if ok:
                        if link["actions"]:
                            executions = [(link["actions"], results[members[0]["id"]], link["name"])]
                        else:
                            executions = [(r["actions"], results[r["id"]], r["name"]) for r in members]
                        maxp = max(r["priority"] for r in members)
                        candidates.append({"kind": "link", "executions": executions,
                                           "priority": link["priority"] or maxp,
                                           "score": max(results[r["id"]].score for r in members),
                                           "order": rules.index(members[0]), "rules": members,
                                           "match": results[members[0]["id"]]})
                elif typ == "sequence":
                    if link_states[link["id"]]["deadline"] and now > link_states[link["id"]]["deadline"]:
                        link_states[link["id"]]["step"] = 0
                        link_states[link["id"]]["deadline"] = 0.0
                    step = link_states[link["id"]]["step"]
                    if step >= len(members):
                        step = 0
                        link_states[link["id"]]["step"] = 0
                    r = members[step]
                    if results[r["id"]].score >= r["threshold"] and eligible(r):
                        candidates.append(cand_rule(r, results[r["id"]]))
                        link_states[link["id"]]["step"] = step + 1
                        link_states[link["id"]]["deadline"] = now + (link["timeout_ms"] or 3000)

            mode = group["match_mode"]
            if mode == "priority":
                candidates = candidates[:1]
            elif mode == "all":
                all_ok = all(results[r["id"]].score >= r["threshold"] for r in rules if r.get("enabled", True))
                if not all_ok:
                    candidates = []
            elif mode == "sequence":
                order = sorted(rules, key=lambda r: -r["priority"])
                if gseq["idx"] >= len(order) or (gseq["deadline"] and now > gseq["deadline"]):
                    gseq["idx"] = 0
                if gseq["idx"] < len(order):
                    r = order[gseq["idx"]]
                    if results[r["id"]].score >= r["threshold"] and eligible(r):
                        candidates = [cand_rule(r, results[r["id"]])]
                        gseq["idx"] += 1
                        gseq["deadline"] = now + 3000
                    else:
                        candidates = []
                else:
                    gseq["idx"] = 0
                    candidates = []

            candidates.sort(key=lambda c: (-c["priority"], -c["score"], c["order"]))
            limit = group["max_actions_per_tick"]
            if limit and limit > 0:
                candidates = candidates[:limit]

            fired_this = False
            for cand in candidates:
                if stop_event.is_set():
                    break
                if any(r.get("recheck", True) for r in cand["rules"]):
                    try:
                        f2 = _grab_frame(region)
                        ok_all = True
                        for r in cand["rules"]:
                            fr = match_rule(self.matcher, f2, region, r, origin)
                            if fr.score < r["threshold"]:
                                ok_all = False
                                break
                        if not ok_all:
                            on_status("规则失效，已跳过：%s" % " / ".join(r["name"] for r in cand["rules"]), None)
                            continue
                        new_exec = []
                        for (act, _m, _n), r in zip(cand["executions"], cand["rules"]):
                            new_exec.append((act, match_rule(self.matcher, f2, region, r, origin), r["name"]))
                        cand["executions"] = new_exec
                    except Exception:
                        pass
                for actions, match, rule_name in cand["executions"]:
                    if stop_event.is_set():
                        break
                    ctx = ActionContext(rule_name, match, (int(origin[0]) + region[0], int(origin[1]) + region[1], region[2], region[3]), frame, script_dir,
                                        cand["rules"][0])
                    r = execute_actions(player, actions, ctx)
                    if r == "stopped":
                        return "stopped"
                    if r == "stop_script":
                        return "stop_script"
                    if r == "stop_monitor":
                        return "ok"
                for r in cand["rules"]:
                    st = states[r["id"]]
                    st.last_fire = now
                    st.count += 1
                    st.presence_fires += 1
                    st.prev_hit = True
                    on_status("命中：%s  score=%.3f  @(%d,%d)"
                              % (r["name"], results[r["id"]].score,
                                 results[r["id"]].center[0], results[r["id"]].center[1]), None)
                    log("monitor rule=%s score=%.3f at=%s"
                        % (r["name"], results[r["id"]].score, results[r["id"]].center))
                fired_this = True
                if group["stop_on_match"]:
                    return "ok"

            for r in rules:
                st = states[r["id"]]
                st.prev_hit = results[r["id"]].score >= r["threshold"]

            if run_mode == "once" and fired_this:
                return "ok"
            if timeout_ms > 0 and (time.perf_counter() - t0) * 1000.0 >= timeout_ms:
                if on_timeout == "stop_script":
                    on_status("监控组超时，停止当前脚本", None)
                    return "stop_script"
                on_status("监控组超时，继续下一步", None)
                return "timeout"
            stop_event.wait(max(0.02, group["poll_ms"] / 1000.0))
        return "stopped"
