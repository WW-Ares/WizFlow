"""脚本回放 + 监控节点执行。

在 KeymouseGo 事件基础上增加 type=monitor：
轮询屏幕区域，匹配图标模板；命中后可点击匹配中心（位置同步），
也可执行 on_match 子事件（坐标为相对匹配中心的偏移）。
"""
from __future__ import annotations

import copy
import random
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from config import ROOT
from .capture import CaptureError, make_source
from .actions import ActionContext, execute_actions
from .hotkeys import parse_hotkey
from .log import log
from .monitor_rules import MonitorEngine
from .script import ScriptDoc, describe_event, normalize_action
from .screen import MatchResult, TemplateMatcher, grab, resolve_image_path  # noqa: F401  (tests monkeypatch grab)
from .winapi import (key_down, key_up, mouse_down, mouse_up, mouse_wheel,
                     set_cursor_pos)


class Player:
    def __init__(self, matcher: TemplateMatcher,
                 on_status: Callable[[str, float | None], None],
                 on_finished: Callable[[str], None],
                 on_trace: Callable[[dict], None] | None = None) -> None:
        self.matcher = matcher
        self.on_status = on_status
        self.on_finished = on_finished
        self.on_trace = on_trace or (lambda _trace: None)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._pressed_buttons: set[str] = set()
        self._pressed_keys: set[tuple[int, bool]] = set()
        self.running = False
        self.paused = False
        self.speed = 1.0
        self.dry_run = False
        self._script_dir = ROOT
        self._pause_reasons: set[str] = set()
        self._script_stack: list[Path] = []
        self.current_script: Path | None = None
        self._progress = 0.0
        self._total = 1
        self._trace_loop = 0
        self._trace_loop_total = 0
        self._trace_step = 0
        self._trace_step_total = 0
        self._trace_kind = ""
        self._trace_detail = ""

    def _emit_trace(self, state: str, detail: str | None = None, **extra) -> None:
        self._trace_detail = str(detail if detail is not None else self._trace_detail)
        payload = {
            "state": state,
            "detail": self._trace_detail,
            "loop": self._trace_loop,
            "loop_total": self._trace_loop_total,
            "step": self._trace_step,
            "step_total": self._trace_step_total,
            "kind": self._trace_kind,
        }
        payload.update(extra)
        try:
            self.on_trace(payload)
        except Exception:
            pass

    @staticmethod
    def _event_summary(ev: dict) -> str:
        d = describe_event(ev)
        kind = str(d.get("kind", "事件"))
        action = str(d.get("action", "") or "")
        params = str(d.get("params", "") or "")
        text = " ".join(x for x in (action, params) if x).strip()
        return "%s %s" % (kind, text) if text else kind

    # ------------------------------------------------------------ public
    def start(self, events: list[dict], loops: int = 1, speed: float = 1.0,
              script_dir: str | Path | None = None) -> bool:
        with self._lock:
            if self.running:
                return False
            self._stop.clear()
            self._paused.clear()
            self._pause_reasons.clear()
            self.paused = False
            self._script_stack = [self.current_script] if self.current_script else []
            self.speed = min(10.0, max(0.1, float(speed or 1.0)))
            self._script_dir = Path(script_dir) if script_dir else ROOT
            self._progress = 0.0
            self._total = max(1, len(events))
            self.running = True
            self._thread = threading.Thread(target=self._run, args=(list(events), int(loops)),
                                            name="kmg-player", daemon=True)
            self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._paused.clear()

    def pause(self, reason: str = "manual") -> bool:
        if not self.running:
            return False
        self._pause_reasons.add(str(reason or "manual"))
        self._paused.set()
        self.paused = True
        self._emit_trace("paused")
        return True

    def resume(self, reason: str | None = None) -> bool:
        if not self.running:
            return False
        if reason is None:
            self._pause_reasons.clear()
        else:
            self._pause_reasons.discard(str(reason))
        if self._pause_reasons:
            return True
        self._paused.clear()
        self.paused = False
        self._emit_trace("running")
        return True

    def toggle_pause(self) -> bool:
        if not self.running:
            return False
        if self._paused.is_set():
            self._pause_reasons.clear()
            self._paused.clear()
            self.paused = False
        else:
            self._pause_reasons.add("manual")
            self._paused.set()
            self.paused = True
        return self.paused

    def wait_stopped(self, timeout: float = 3.0) -> bool:
        thread = getattr(self, "_thread", None)
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        return not self.running

    def shutdown(self) -> None:
        self.stop()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)

    # ------------------------------------------------------------ thread
    def _run(self, events: list[dict], loops: int) -> None:
        reason = "finished"
        try:
            total_loops = loops if loops and loops > 0 else 10 ** 9
            for idx in range(total_loops):
                if self._stop.is_set():
                    reason = "stopped"
                    break
                self.on_status(("运行中  第 %d/%d 轮" % (idx + 1, loops))
                               if loops > 0 else "运行中[无限]", 0.0)
                self._trace_loop = idx + 1
                self._trace_loop_total = loops
                self._trace_step = 0
                self._trace_step_total = self._total
                self._emit_trace("running", "第%d轮开始" % (idx + 1))
                if not self._exec_events(events, None, top_level=True):
                    reason = "stopped"
                    break
            if reason == "finished" and self._stop.is_set():
                reason = "stopped"
        except Exception as exc:
            reason = "error"
            log("回放异常: %s\n%s" % (exc, traceback.format_exc()), "ERROR")
            self.on_status("回放异常: %s" % exc, None)
        finally:
            self._release_all()
            with self._lock:
                self.running = False
                self.paused = False
            if reason == "finished":
                self.on_status("回放完成", 1.0)
                self._emit_trace("done", "回放完成")
            elif reason == "stopped":
                self.on_status("已停止", None)
                self._emit_trace("stopped", "已停止")
            else:
                self._emit_trace("error", "回放异常")
            self.on_finished(reason)

    def _exec_events(self, events: list[dict], anchor: tuple[int, int] | None,
                     top_level: bool = False) -> bool:
        for i, ev in enumerate(events):
            if self._stop.is_set():
                return False
            if not isinstance(ev, dict):
                continue
            typ = str(ev.get("type", "event")).lower()
            if top_level:
                self._trace_step = i + 1
                self._trace_step_total = self._total
                self._trace_kind = typ
                self._emit_trace("running", self._event_summary(ev))
            delay = float(ev.get("delay", 0) or 0)
            if delay > 0 and not self._wait(delay):
                return False
            typ = str(ev.get("type", "event")).lower()
            try:
                if typ == "event":
                    self._exec_event(ev, anchor)
                elif typ == "monitor":
                    if not self._exec_monitor(ev):
                        return False
                elif typ == "monitor_group":
                    if not self._exec_monitor_group(ev):
                        return False
                elif typ == "sequence":
                    if not self._exec_events(ev.get("events") or [], anchor):
                        return False
                elif typ == "wait":
                    ms = max(0.0, float(ev.get("ms", 0) or 0))
                    if ms and not self._wait(ms):
                        return False
                elif typ == "script":
                    sp = self._resolve_path(str(ev.get("path", "") or ""))
                    if sp is None:
                        log("节点脚本不存在: %s" % ev.get("path", ""), "WARN")
                    else:
                        doc = ScriptDoc.load(sp)
                        if ev.get("wait", True):
                            if not self._exec_events(doc.events, anchor):
                                return False
                        else:
                            threading.Thread(target=self._exec_events, args=(doc.events, anchor),
                                             daemon=True).start()
                else:
                    log("跳过未知事件类型: %s" % typ, "WARN")
            except Exception as exc:
                log("事件执行失败 %s: %s" % (ev, exc), "ERROR")
                self.on_status("事件执行失败: %s" % exc, None)
            if top_level:
                self._progress = min(1.0, (i + 1) / self._total)
                self.on_status("运行中  %d/%d" % (i + 1, self._total), self._progress)
        return True

    # ------------------------------------------------------------ event
    def _exec_event(self, ev: dict, anchor) -> None:
        et = str(ev.get("event_type", "")).upper()
        at = str(ev.get("action_type", "")).lower()
        action = ev.get("action")
        if et == "EM":
            pos = normalize_action(action, anchor, bool(ev.get("anchor")))
            self._mouse(at, pos)
        elif et == "EK":
            self._key(at, action)
        elif et == "EX":
            if at == "input":
                self._type_text(str(action))
        else:
            log("未知 event_type: %s" % et, "WARN")

    def _mouse(self, at: str, pos: tuple[int, int] | None) -> None:
        parts = at.split()
        if not parts or parts[0] != "mouse":
            return
        if "wheel" in parts:
            if pos:
                self._move(pos)
            delta = 120 if parts[-1] == "up" else -120
            if not self.dry_run:
                mouse_wheel(delta)
            return
        button = parts[1] if len(parts) > 1 else "left"
        phase = parts[2] if len(parts) > 2 else "move"
        if phase == "move":
            if pos:
                self._move(pos)
            return
        if pos:
            self._move(pos)
        if phase == "down":
            self._pressed_buttons.add(button)
            if not self.dry_run:
                mouse_down(button)
        elif phase == "up":
            self._pressed_buttons.discard(button)
            if not self.dry_run:
                mouse_up(button)

    def _move(self, pos: tuple[int, int]) -> None:
        if not self.dry_run:
            set_cursor_pos(pos[0], pos[1])

    def _key(self, at: str, action) -> None:
        try:
            vk = int(action[0])
            extended = bool(action[2]) if len(action) > 2 else False
        except Exception:
            return
        key = (vk, extended)
        if at == "key down":
            self._pressed_keys.add(key)
            if not self.dry_run:
                key_down(vk, extended)
        elif at == "key up":
            self._pressed_keys.discard(key)
            if not self.dry_run:
                key_up(vk, extended)

    def _type_text(self, text: str) -> None:
        if self.dry_run:
            return
        try:
            import pyperclip
            pyperclip.copy(text)
            time.sleep(0.02)
            key_down(0x11)
            key_down(0x56)
            key_up(0x56)
            key_up(0x11)
        except Exception as exc:
            log("文本输入失败: %s" % exc, "WARN")

    # ------------------------------------------------------------ monitor
    def _resolve_template(self, name: str) -> str:
        return resolve_image_path(name, (self._script_dir, ROOT))

    def _exec_monitor(self, ev: dict) -> bool:
        source = None
        try:
            source = make_source(ev)
            origin = source.origin
            region = ev.get("region") or [0, 0, 0, 0]
            if len(region) != 4 or int(region[2]) <= 0 or int(region[3]) <= 0:
                self.on_status("监控事件区域无效: %s" % (region,), None)
                return True
            tpl = self._resolve_template(str(ev.get("template", "")))
            name = str(ev.get("name", "监控"))
            threshold = float(ev.get("threshold", 0.85))
            poll_ms = int(ev.get("poll_ms", 150))
            timeout_ms = int(ev.get("timeout_ms", 8000))
            self.on_status("监控等待: %s  (%.2f 阈值)" % (name, threshold), self._progress)
            wait_mode = str(ev.get("wait_mode", "timeout") or "timeout").lower()
            if wait_mode == "once":
                remaining_ms = 0.0
            elif wait_mode == "forever":
                remaining_ms = None
            else:
                wait_ms = int(ev.get("wait_ms", timeout_ms) or 0)
                remaining_ms = 0.0 if wait_ms <= 0 else float(wait_ms)
            matched = False
            best_score = 0.0
            frame = None
            res = MatchResult()
            multiscale = bool(ev.get("multiscale", True))
            rgn = [int(v) for v in region]
            while not self._stop.is_set():
                if self._paused.is_set():
                    time.sleep(0.05)
                    continue
                t0 = time.perf_counter()
                frame = source.grab(rgn)
                res = self.matcher.find(frame, tpl, threshold, multiscale)
                res.x += int(origin[0]) + rgn[0]
                res.y += int(origin[1]) + rgn[1]
                best_score = max(best_score, res.score)
                if res.score >= threshold:
                    matched = True
                    break
                cost_ms = (time.perf_counter() - t0) * 1000.0
                if remaining_ms is not None:
                    remaining_ms -= cost_ms
                    if remaining_ms <= 0:
                        break
                if not self._wait(poll_ms):
                    break
            if self._stop.is_set():
                return False
            if matched:
                cx, cy = res.center
                ox = int(ev.get("offset_x", 0))
                oy = int(ev.get("offset_y", 0))
                tx, ty = cx + ox, cy + oy
                if "on_hit" in ev:
                    self.on_status("监控命中: %s  score=%.3f  执行命中动作"
                                   % (name, res.score), self._progress)
                    log("monitor hit name=%s score=%.3f inline-actions" % (name, res.score))
                    ctx = ActionContext(name, res, tuple(rgn), frame, self._script_dir, ev)
                    status = execute_actions(self, ev.get("on_hit") or [], ctx)
                    if status in ("stopped", "stop_script"):
                        return False
                    nested = ev.get("on_match") or []
                    if nested:
                        if not self._exec_events(nested, (cx, cy)):
                            return False
                    return True
                if "hit_action" in ev:
                    hit_action = str(ev.get("hit_action", "mouse"))
                else:
                    hit_action = "mouse" if bool(ev.get("click_sync", True)) else "script"
                if hit_action == "mouse":
                    mode = str(ev.get("click_mode", "follow"))
                    if "hit_action" not in ev:
                        mode = "follow"
                    if mode == "fixed":
                        tx = int(ev.get("fixed_x", 0))
                        ty = int(ev.get("fixed_y", 0))
                    elif mode == "follow":
                        tx = cx + ox
                        ty = cy + oy
                    else:
                        tx, ty = cx, cy
                    rx = abs(int(ev.get("random_x", 0)))
                    ry = abs(int(ev.get("random_y", 0)))
                    if rx:
                        tx += random.randint(-rx, rx)
                    if ry:
                        ty += random.randint(-ry, ry)
                    button = str(ev.get("click_button", "left"))
                    style = str(ev.get("click_style", "single"))
                    hold = max(1, int(ev.get("hold_ms", 40)))
                    if style in ("wheel", "wheel_up", "wheel_down"):
                        if style == "wheel_up":
                            direction = "up"
                        elif style == "wheel_down":
                            direction = "down"
                        else:
                            direction = str(ev.get("wheel_dir", "up")).lower()
                        amount = max(1, int(ev.get("wheel_amount", 3)))
                        interval = max(0, int(ev.get("wheel_interval_ms", 60)))
                        delta = 120 if direction == "up" else -120
                        self.on_status("监控命中: %s  score=%.3f  滚轮%s %d格 @(%d,%d)"
                                       % (name, res.score, "上" if direction == "up" else "下",
                                          amount, tx, ty), self._progress)
                        log("monitor hit name=%s score=%.3f action=wheel dir=%s amount=%d at=%d,%d"
                            % (name, res.score, direction, amount, tx, ty))
                        if self.dry_run:
                            self._move((tx, ty))
                        else:
                            set_cursor_pos(tx, ty)
                        for _i in range(amount):
                            if self._stop.is_set():
                                return False
                            if self._paused.is_set():
                                while self._paused.is_set() and not self._stop.is_set():
                                    time.sleep(0.05)
                                if self._stop.is_set():
                                    return False
                            if not self.dry_run:
                                mouse_wheel(delta)
                            if interval and not self._wait(interval):
                                return False
                    else:
                        self.on_status("监控命中: %s  score=%.3f  %s  @(%d,%d)"
                                       % (name, res.score, style, tx, ty), self._progress)
                        log("monitor hit name=%s score=%.3f action=%s at=%d,%d"
                            % (name, res.score, style, tx, ty))
                        if self.dry_run:
                            self._move((tx, ty))
                        else:
                            set_cursor_pos(tx, ty)
                            if style == "double":
                                for i in range(2):
                                    mouse_down(button)
                                    time.sleep(max(1, hold) / 1000.0)
                                    mouse_up(button)
                                    if i == 0:
                                        time.sleep(0.07)
                            elif style == "long":
                                mouse_down(button)
                                time.sleep(max(1000, hold) / 1000.0)
                                mouse_up(button)
                            else:
                                mouse_down(button)
                                time.sleep(max(1, hold) / 1000.0)
                                mouse_up(button)
                elif hit_action == "key":
                    combo = str(ev.get("key_combo", "") or "")
                    hold = max(1, int(ev.get("key_hold_ms", 40)))
                    self.on_status("监控命中: %s  score=%.3f  按键 %s"
                                   % (name, res.score, combo), self._progress)
                    log("monitor hit name=%s score=%.3f action=key combo=%s"
                        % (name, res.score, combo))
                    if not self._press_key_combo(combo, hold):
                        return False
                else:
                    self.on_status("监控命中: %s  score=%.3f  执行脚本" % (name, res.score),
                                   self._progress)
                    log("monitor hit name=%s score=%.3f action=script" % (name, res.score))
                nested = ev.get("on_match") or []
                if nested:
                    if not self._exec_events(nested, (cx, cy)):
                        return False
                run_script = str(ev.get("run_script", "") or "")
                if run_script and (hit_action == "script" or "hit_action" not in ev):
                    sp = self._resolve_path(run_script)
                    if sp is None:
                        self.on_status("同步脚本不存在: %s" % run_script, self._progress)
                    else:
                        try:
                            doc = ScriptDoc.load(sp)
                            anchor = ev.get("script_anchor") or []
                            if len(anchor) == 2:
                                dx, dy = cx - int(anchor[0]), cy - int(anchor[1])
                                events = self._shift_events(doc.events, dx, dy)
                                self.on_status("运行同步脚本: %s  偏移(%d,%d)" % (sp.name, dx, dy),
                                               self._progress)
                            else:
                                events = doc.events
                                self.on_status("运行脚本: %s" % sp.name, self._progress)
                            if not self._exec_events(events, (cx, cy)):
                                return False
                        except Exception as exc:
                            self.on_status("同步脚本执行失败: %s" % exc, None)
            else:
                self.on_status("监控超时/未命中: %s  best=%.3f" % (name, best_score), self._progress)
                if "on_miss" in ev:
                    fake = MatchResult(0.0, 0, 0, 0, 0, 1.0)
                    ctx = ActionContext(name, fake, tuple(rgn), frame, self._script_dir, ev)
                    status = execute_actions(self, ev.get("on_miss") or [], ctx)
                    if status in ("stopped", "stop_script"):
                        return False
                    return True
                nested = ev.get("on_timeout") or []
                if nested:
                    if not self._exec_events(nested, None):
                        return False
            return True
        except CaptureError as exc:
            self.on_status("抓屏源不可用: %s" % exc, None)
            return True
        finally:
            if source is not None:
                source.close()

    def _exec_script_actions(self, actions, ctx=None) -> bool:
        """执行节点内的动作列表；返回 False 表示停止整个回放。"""
        for act in actions or []:
            if self._stop.is_set():
                return False
            if not isinstance(act, dict):
                continue
            typ = str(act.get("type", "script")).lower()
            if typ == "wait":
                ms = max(0, int(act.get("ms", 200)))
                if not self._wait(ms):
                    return False
                continue
            if typ == "notify":
                self.on_status(str(act.get("text", "")), self._progress)
                continue
            if typ != "script":
                continue
            op = str(act.get("op", "run")).lower()
            if op == "stop":
                self.on_status("节点要求停止当前脚本", self._progress)
                self.stop()
                return False
            if op in ("pause", "resume"):
                # 脚本内节点运行在回放线程里，暂停/继续自身会死锁，直接忽略
                self.on_status("脚本内节点不支持暂停/继续当前脚本，已忽略", self._progress)
                continue
            if op != "run":
                continue
            name = str(act.get("script", "") or "")
            if not name:
                continue
            sp = self._resolve_path(name)
            if sp is None:
                self.on_status("子脚本不存在: %s" % name, self._progress)
                continue
            try:
                resolved = sp.resolve()
            except Exception:
                resolved = sp
            if any((str(p) == str(resolved)) for p in self._script_stack):
                self.on_status("检测到脚本自引用，已跳过: %s" % sp.name, self._progress)
                continue
            if len(self._script_stack) >= 4:
                self.on_status("嵌套层级过深，已跳过: %s" % sp.name, self._progress)
                continue
            try:
                doc = ScriptDoc.load(sp)
            except Exception as exc:
                self.on_status("子脚本加载失败: %s" % exc, self._progress)
                continue
            events = doc.events
            anchor = act.get("anchor") or []
            if len(anchor) == 2 and ctx:
                dx = int(ctx[0]) - int(anchor[0])
                dy = int(ctx[1]) - int(anchor[1])
                events = self._shift_events(events, dx, dy)
            self._script_stack.append(Path(resolved))
            self.on_status("运行子脚本: %s" % sp.name, self._progress)
            try:
                if not self._exec_events(events, ctx):
                    return False
            finally:
                if self._script_stack:
                    self._script_stack.pop()
        return True

    def _press_key_combo(self, combo: str, hold_ms: int = 40) -> bool:
        combo = (combo or "").strip()
        if not combo:
            return True
        parsed = parse_hotkey(combo, allow_modifier_only=True)
        if not parsed:
            self.on_status("无效按键: %s" % combo, None)
            return True
        mods, vk = parsed
        mod_keys = []
        if mods & 0x0002:
            mod_keys.append(0x11)
        if mods & 0x0001:
            mod_keys.append(0x12)
        if mods & 0x0004:
            mod_keys.append(0x10)
        if mods & 0x0008:
            mod_keys.append(0x5B)
        if self.dry_run:
            return True
        try:
            for mk in mod_keys:
                self._pressed_keys.add((mk, False))
                key_down(mk, False)
            self._pressed_keys.add((vk, False))
            key_down(vk, False)
            ok = self._wait(hold_ms)
            key_up(vk, False)
            self._pressed_keys.discard((vk, False))
            for mk in reversed(mod_keys):
                key_up(mk, False)
                self._pressed_keys.discard((mk, False))
            return ok
        except Exception as exc:
            log("按键执行失败: %s" % exc, "WARN")
            return True

    def _exec_monitor_group(self, ev: dict) -> bool:
        engine = MonitorEngine(self.matcher)

        def monitor_status(text: str, progress):
            self.on_status(text, progress)
            self._trace_kind = "monitor"
            self._emit_trace("running", text)

        try:
            result = engine.run(ev, self, self._script_dir, self._stop, self._paused,
                                monitor_status)
        except Exception as exc:
            log("多图标监控异常: %s | %s" % (exc, traceback.format_exc()), "ERROR")
            self.on_status("多图标监控异常: %s" % exc, None)
            return True
        if result == "stopped":
            return False
        if result == "stop_script":
            self._stop.set()
            return False
        return True

    def _resolve_path(self, name: str) -> Path | None:
        p = Path(name)
        if p.is_absolute():
            return p if p.exists() else None
        for base in (self._script_dir, ROOT):
            cand = base / p
            if cand.exists():
                return cand
        return None

    def _shift_events(self, events, dx: int, dy: int):
        """把脚本里的绝对坐标整体平移，用于把录制好的子脚本贴到监控命中位置。"""
        out = []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev = copy.deepcopy(ev)
            typ = str(ev.get("type", "event")).lower()
            if typ == "event" and str(ev.get("event_type", "")).upper() == "EM":
                a = ev.get("action")
                if isinstance(a, (list, tuple)) and len(a) >= 2:
                    if isinstance(a[0], int) and isinstance(a[1], int) and not (a[0] == -1 and a[1] == -1):
                        ev["action"] = [a[0] + dx, a[1] + dy] + list(a[2:])
            elif typ == "monitor":
                r = ev.get("region")
                if isinstance(r, (list, tuple)) and len(r) == 4:
                    ev["region"] = [int(r[0]) + dx, int(r[1]) + dy, r[2], r[3]]
                for key in ("script_anchor",):
                    v = ev.get(key)
                    if isinstance(v, (list, tuple)) and len(v) == 2:
                        ev[key] = [int(v[0]) + dx, int(v[1]) + dy]
            for key in ("on_match", "on_timeout"):
                if isinstance(ev.get(key), list):
                    ev[key] = self._shift_events(ev[key], dx, dy)
            if typ == "sequence" and isinstance(ev.get("events"), list):
                ev["events"] = self._shift_events(ev["events"], dx, dy)
            out.append(ev)
        return out

    # ------------------------------------------------------------ helpers
    def _wait(self, ms: float) -> bool:
        remaining = max(0.0, float(ms)) / 1000.0 / self.speed
        while remaining > 0:
            if self._stop.is_set():
                return False
            if self._paused.is_set():
                time.sleep(0.05)
                continue
            step = min(0.02, remaining)
            time.sleep(step)
            remaining -= step
        return not self._stop.is_set()

    def _release_all(self) -> None:
        if self.dry_run:
            self._pressed_buttons.clear()
            self._pressed_keys.clear()
            return
        for b in list(self._pressed_buttons):
            try:
                mouse_up(b)
            except Exception:
                pass
        for vk, ext in list(self._pressed_keys):
            try:
                key_up(vk, ext)
            except Exception:
                pass
        self._pressed_buttons.clear()
        self._pressed_keys.clear()



