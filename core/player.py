"""脚本回放 + 监控节点执行。

执行录制事件、等待、子脚本和 monitor_group 监控步骤。
"""
from __future__ import annotations

import copy
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from config import ROOT
from .clipboard import read_text, write_text
from .hotkeys import parse_hotkey
from .log import log
from .monitor_rules import MonitorEngine
from .input_broker import INPUT_BROKER
from .script import ScriptDoc, describe_event, normalize_action
from .screen import TemplateMatcher
from .winapi import (key_down, key_up, mouse_down, mouse_up, mouse_wheel,
                     set_cursor_pos)


class Player:
    def __init__(self, matcher: TemplateMatcher,
                 on_status: Callable[[str, float | None], None],
                 on_finished: Callable[[str], None],
                 on_trace: Callable[[dict], None] | None = None,
                 on_alert: Callable[[str, str], None] | None = None,
                 on_mouse_effect: Callable[[int, int, str], None] | None = None) -> None:
        self.matcher = matcher
        self.on_status = on_status
        self.on_finished = on_finished
        self.on_trace = on_trace or (lambda _trace: None)
        self.on_alert = on_alert or (lambda _level, _text: None)
        self.on_mouse_effect = on_mouse_effect
        self.last_ocr_capture: dict = {}
        self._monitor_error_reason = ""
        self._monitor_error_notified: set[str] = set()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._pressed_buttons: set[str] = set()
        self._pressed_keys: set[tuple[int, bool]] = set()
        self.running = False
        self.paused = False
        self.run_id = 0
        self.finished_run_id = 0
        self.speed = 1.0
        self.dry_run = False
        self._script_dir = ROOT
        self._pause_reasons: set[str] = set()
        self._script_stack: list[Path] = []
        self._script_local = threading.local()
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
            self.last_ocr_capture = {}
            self._stop.clear()
            self._paused.clear()
            self._pause_reasons.clear()
            self.paused = False
            self._monitor_error_reason = ""
            self._monitor_error_notified.clear()
            stack = self._stack()
            stack.clear()
            if self.current_script:
                stack.append(self.current_script)
            self.speed = min(10.0, max(0.1, float(speed or 1.0)))
            self._script_dir = Path(script_dir) if script_dir else ROOT
            self._progress = 0.0
            self._total = max(1, len(events))
            self.running = True
            self.run_id += 1
            run_id = self.run_id
            self._thread = threading.Thread(target=self._run,
                                            args=(list(events), int(loops), run_id),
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
    def _run(self, events: list[dict], loops: int, run_id: int) -> None:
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
                    reason = "monitor_error" if self._monitor_error_reason else "stopped"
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
            elif reason == "monitor_error":
                self.on_status("监控错误", None)
                self._emit_trace("error", self._monitor_error_reason or "监控错误")
            else:
                self._emit_trace("error", "回放异常")
            self.finished_run_id = run_id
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
                    log("不支持的旧监控节点，已跳过: %s" % ev.get("name", ""), "WARN")
                    self.on_status("不支持的旧监控节点，已跳过", None)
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
                elif typ == "ocr_capture":
                    if not self._exec_ocr_capture(ev):
                        return False
                elif typ == "script":
                    sp = self._resolve_path(str(ev.get("path", "") or ""))
                    if sp is None:
                        log("节点脚本不存在: %s" % ev.get("path", ""), "WARN")
                    elif not self._run_sub_script(sp, anchor, bool(ev.get("wait", True))):
                        return False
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
        try:
            with INPUT_BROKER.try_player() as acquired:
                if not acquired:
                    return
                if et == "EM":
                    pos = normalize_action(action, anchor, bool(ev.get("anchor")))
                    self._mouse(at, pos)
                    if pos and self.on_mouse_effect:
                        parts = at.split()
                        if len(parts) > 2 and parts[2] == "down":
                            try:
                                self.on_mouse_effect(int(pos[0]), int(pos[1]), parts[1])
                            except Exception:
                                pass
                elif et == "EK":
                    self._key(at, action)
                elif et == "EX":
                    if at == "input":
                        self._type_text(str(action))
                else:
                    log("未知 event_type: %s" % et, "WARN")
        finally:
            INPUT_BROKER.set_player_hold(bool(self._pressed_buttons or self._pressed_keys))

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

    def _exec_ocr_capture(self, ev: dict) -> bool:
        """识别节点区域文字并按空结果策略写入剪贴板。"""
        self.last_ocr_capture = {
            "region": list(ev.get("region") or []),
            "policy": str(ev.get("empty_policy", "keep") or "keep").lower(),
            "ocr_text": "", "raw_text": "", "copied": False,
            "clipboard_text": None, "error": "",
        }
        if self.dry_run:
            self.on_status("文字获取：预演模式已跳过", self._progress)
            return True
        from .ocr_capture import capture_region_text
        region = ev.get("region") or []
        try:
            x, y, w, h = [int(v) for v in region[:4]]
            if w <= 0 or h <= 0:
                raise ValueError("识别区域宽和高必须大于 0")
            result = capture_region_text(
                (x, y, w, h), trim=bool(ev.get("trim", True)),
                preserve_lines=bool(ev.get("preserve_lines", True)))
            self.last_ocr_capture.update({
                "ocr_text": result.text, "raw_text": result.raw_text,
                "elapsed_ms": result.elapsed_ms, "language": result.language,
            })
        except Exception as exc:
            message = "文字获取失败：%s" % exc
            self.last_ocr_capture["error"] = message
            log(message, "ERROR")
            self.on_status(message, self._progress)
            try:
                self.on_alert("error", message)
            except Exception:
                pass
            return False

        text = result.text
        if not text.strip():
            policy = str(ev.get("empty_policy", "keep") or "keep").lower()
            if policy not in ("keep", "clear", "stop"):
                policy = "keep"
            self.last_ocr_capture["policy"] = policy
            self.last_ocr_capture["clipboard_text"] = read_text()
            if policy == "keep":
                self.on_status("文字获取：未识别到文字，剪贴板保持不变", self._progress)
                self._emit_trace("running", "文字获取：未识别到文字，剪贴板保持不变")
                return True
            if policy == "clear":
                if write_text("", retries=5, retry_delay=0.03):
                    self.last_ocr_capture.update(copied=True, clipboard_text="")
                    self.on_status("文字获取：未识别到文字，已清空剪贴板", self._progress)
                    self._emit_trace("running", "文字获取：未识别到文字，已清空剪贴板")
                    return True
                message = "文字获取失败：无法清空剪贴板"
                self.last_ocr_capture["error"] = message
                log(message, "ERROR")
                self.on_status(message, self._progress)
                try:
                    self.on_alert("error", message)
                except Exception:
                    pass
                return False
            message = "文字获取：未识别到文字，脚本已停止"
            self.last_ocr_capture["error"] = message
            log(message, "WARN")
            self.on_status(message, self._progress)
            try:
                self.on_alert("warn", message)
            except Exception:
                pass
            return False

        if not write_text(text, retries=5, retry_delay=0.03):
            message = "文字获取失败：剪贴板被占用或无法写入"
            self.last_ocr_capture["error"] = message
            log(message, "ERROR")
            self.on_status(message, self._progress)
            try:
                self.on_alert("error", message)
            except Exception:
                pass
            return False
        self.last_ocr_capture.update({
            "copied": True, "clipboard_text": text, "policy": "copy",
        })
        self.on_status("文字获取：已复制 %d 个字符" % len(text), self._progress)
        self._emit_trace("running", "文字获取：已复制 %d 个字符" % len(text))
        log("文字获取完成 chars=%d elapsed=%.1fms region=%s" % (
            len(text), result.elapsed_ms, [x, y, w, h]))
        return True

    # ------------------------------------------------------------ monitor

    def _stack(self) -> list[Path]:
        stack = getattr(self._script_local, "stack", None)
        if stack is None:
            stack = []
            self._script_local.stack = stack
        return stack

    def _current_script_dir(self) -> Path:
        return Path(getattr(self._script_local, "script_dir", self._script_dir))

    def _run_sub_script(self, sp: Path, anchor=None, wait: bool = True,
                        shift_anchor=None) -> bool:
        try:
            resolved = sp.resolve()
        except Exception:
            resolved = sp
        stack = self._stack()
        if any(str(p) == str(resolved) for p in stack):
            self.on_status("检测到脚本自引用，已跳过: %s" % sp.name, self._progress)
            return True
        if len(stack) >= 4:
            self.on_status("嵌套层级过深，已跳过: %s" % sp.name, self._progress)
            return True
        try:
            doc = ScriptDoc.load(sp)
        except Exception as exc:
            self.on_status("子脚本加载失败: %s" % exc, self._progress)
            return True
        events = list(doc.events)
        if shift_anchor is not None and anchor is not None:
            dx = int(anchor[0]) - int(shift_anchor[0])
            dy = int(anchor[1]) - int(shift_anchor[1])
            events = self._shift_events(events, dx, dy)
        child_dir = Path(resolved).parent
        previous_dir = self._current_script_dir()
        if not wait:
            stack_seed = list(stack) + [Path(resolved)]

            def worker():
                self._script_local.stack = list(stack_seed)
                self._script_local.script_dir = child_dir
                try:
                    self._exec_events(events, anchor)
                finally:
                    self._script_local.stack = []
                    self._script_local.script_dir = previous_dir

            threading.Thread(target=worker, name="wizflow-subscript", daemon=True).start()
            return True
        stack.append(Path(resolved))
        self._script_local.script_dir = child_dir
        self.on_status("运行子脚本: %s" % sp.name, self._progress)
        try:
            return self._exec_events(events, anchor)
        finally:
            self._script_local.script_dir = previous_dir
            if stack:
                stack.pop()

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
            stack = self._stack()
            if any((str(p) == str(resolved)) for p in stack):
                self.on_status("检测到脚本自引用，已跳过: %s" % sp.name, self._progress)
                continue
            if len(stack) >= 4:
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
            stack.append(Path(resolved))
            self.on_status("运行子脚本: %s" % sp.name, self._progress)
            try:
                if not self._exec_events(events, ctx):
                    return False
            finally:
                if stack:
                    stack.pop()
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
            result = engine.run(ev, self, self._current_script_dir(), self._stop, self._paused,
                                monitor_status)
        except Exception as exc:
            log("多图标监控异常: %s | %s" % (exc, traceback.format_exc()), "ERROR")
            self.on_status("多图标监控异常: %s" % exc, None)
            return True
        if isinstance(result, tuple) and len(result) == 2 and result[0] == "error":
            reason = str(result[1] or "monitor_error")
            self._monitor_error_reason = reason
            labels = {
                "invalid_region": "监控区域无效",
                "capture_error": "抓屏源不可用",
                "no_template": "图标模板缺失",
                "capture_lost": "抓屏连续失败 3 秒",
                "match_error": "规则匹配失败",
            }
            text = labels.get(reason, "监控错误：%s" % reason)
            if reason not in self._monitor_error_notified:
                self._monitor_error_notified.add(reason)
                try:
                    self.on_alert("error", text)
                except Exception:
                    pass
            self.on_status(text, None)
            self._trace_kind = "monitor"
            self._emit_trace("error", text)
            self._stop.set()
            return False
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
        for base in (self._current_script_dir(), ROOT):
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
        INPUT_BROKER.set_player_hold(False)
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



