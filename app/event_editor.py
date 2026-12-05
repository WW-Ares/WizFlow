"""节点编辑器：新增 / 编辑脚本节点，全部中文。"""
from __future__ import annotations

import json
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import customtkinter as ctk

from config import ICONS_DIR, ROOT, SCRIPTS_DIR
from core.hotkeys import parse_hotkey
from core.keynames import normalize_key_name
from core.script import list_scripts
from core.clipboard import read_text as read_clipboard_text
from core.monitor_rules import group_to_event, match_rule
from core.text_match import (NUMERIC_COMPARES, SINGLE_NUMERIC_COMPARES,
                             TEXT_COMPARE_LABELS, TEXT_COMPARE_OPTIONS,
                             TEXT_COMPARE_VALUES, TEXT_RANGE_BOUNDS_LABELS,
                             TEXT_RANGE_BOUNDS_OPTIONS, TEXT_RANGE_BOUNDS_VALUES,
                             normalize_text_compare, parse_number)
from core.winapi import EXTENDED_VKS
from . import theme
from .key_record_dialog import KeyRecordDialog
from .point_picker import PointPicker
from .region_picker import RegionPicker
from .icon_crop_dialog import IconCropDialog
from .action_list import ActionList
from .async_task import BackgroundTask
from core.screen import (TemplateMatcher, grab, load_image, resolve_image_path,
                         to_ctk_image)
from .widgets import (AutoScrollFrame, Tooltip, bind_combobox_open, center_window,
                      label, native_label)
from .window_icon import apply_window_icon

KIND_CLICK = "鼠标点击"
KIND_MOVE = "鼠标移动"
KIND_WHEEL = "滚轮"
KIND_KEY = "键盘按键"
KIND_TEXT = "文本输入"
KIND_OCR_CAPTURE = "文字获取"
KIND_WAIT = "等待"
KIND_MONITOR = "监控图像/文字"
KIND_GROUP = "监控组（多规则）"
KIND_SCRIPT = "运行脚本"
KIND_RAW = "原始 JSON"

KINDS = [KIND_CLICK, KIND_MOVE, KIND_WHEEL, KIND_KEY, KIND_TEXT,
         KIND_OCR_CAPTURE, KIND_WAIT, KIND_MONITOR, KIND_GROUP, KIND_SCRIPT, KIND_RAW]

OCR_EMPTY_OPTIONS = {
    "保持剪贴板不变": "keep",
    "清空剪贴板": "clear",
    "停止脚本": "stop",
}
OCR_EMPTY_REVERSE = {v: k for k, v in OCR_EMPTY_OPTIONS.items()}

BUTTONS = [("左键", "left"), ("右键", "right"), ("中键", "middle"),
           ("侧键1", "x1"), ("侧键2", "x2")]
BUTTON_NAMES = {v: k for k, v in BUTTONS}

MODS = [("ctrl", 0x11), ("alt", 0x12), ("shift", 0x10), ("win", 0x5B)]
MOD_MASKS = {"ctrl": 0x0002, "alt": 0x0001, "shift": 0x0004, "win": 0x0008}
MOD_VKS = dict(MODS)


def build_mouse_click_events(button: str, mode: str, x: int, y: int,
                             delay: float, interval_ms: int = 70,
                             hold_ms: int = 1000) -> list[dict]:
    down = {"type": "event", "event_type": "EM",
            "action_type": "mouse %s down" % button,
            "action": [int(x), int(y)], "delay": delay}
    up = {"type": "event", "event_type": "EM",
          "action_type": "mouse %s up" % button,
          "action": [int(x), int(y)], "delay": 0}
    if mode in ("单击", "双击", "三击"):
        count = {"单击": 1, "双击": 2, "三击": 3}[mode]
        events = []
        for index in range(count):
            down_item = dict(down)
            down_item["delay"] = delay if index == 0 else max(0, int(interval_ms))
            events.extend([down_item, dict(up)])
        return events
    if mode == "长按":
        long_up = dict(up)
        long_up["delay"] = max(1, int(hold_ms))
        return [down, long_up]
    if mode == "按下":
        return [down]
    up["delay"] = delay
    return [up]


def pretty_combo(text: str) -> str:
    parts = [p for p in (text or "").split("+") if p]
    out = []
    for p in parts:
        out.append({"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}.get(p.lower(), p.upper()))
    return " + ".join(out) if out else "（未设置）"


def combo_from_action(action) -> str:
    try:
        vk = int(action[0])
        name = str(action[1] or "").lower()
    except Exception:
        return ""
    name = normalize_key_name(vk, name)
    return name or ("vk_%d" % vk)


def build_key_events(combo: str, mode: str = "按下并抬起",
                     hold_ms: float = 40, delay_ms: float = 0) -> list[dict] | None:
    """把按键组合转成回放事件；单独修饰键也必须可保存和回放。"""
    combo = str(combo or "").strip()
    parsed = parse_hotkey(combo, allow_modifier_only=True)
    if not parsed:
        return None
    mods, vk = parsed
    main_name = combo.split("+")[-1].strip().lower()
    hold = max(0, int(hold_ms))
    mod_keys = [m for m in ("ctrl", "alt", "shift", "win") if mods & MOD_MASKS[m]]
    out: list[dict] = []

    def key_ev(k, n, phase, d):
        return {"type": "event", "event_type": "EK", "action_type": "key %s" % phase,
                "action": [int(k), n, 1 if int(k) in EXTENDED_VKS else 0], "delay": d}

    first = float(delay_ms)
    if mode in ("按下", "按下并抬起", "长按"):
        for m in mod_keys:
            out.append(key_ev(MOD_VKS[m], m, "down", first))
            first = 0
        out.append(key_ev(vk, main_name, "down", first))
        first = 0
        if mode in ("按下并抬起", "长按"):
            out.append(key_ev(vk, main_name, "up", hold))
            for m in reversed(mod_keys):
                out.append(key_ev(MOD_VKS[m], m, "up", 0))
    else:
        out.append(key_ev(vk, main_name, "up", first))
        for m in reversed(mod_keys):
            out.append(key_ev(MOD_VKS[m], m, "up", 0))
    return out


class EventEditorDialog(ctk.CTkToplevel):
    def __init__(self, master, event: dict | None = None, script_dir: Path | None = None,
                 key_pair: bool = False):
        super().__init__(master)
        self.master_app = master
        self.event = dict(event or {})
        self.key_pair = bool(key_pair)
        self.script_dir = Path(script_dir) if script_dir else SCRIPTS_DIR
        self.result: list[dict] | None = None
        self.vars: dict[str, tk.StringVar] = {}
        self._auto_vars: dict[str, tk.BooleanVar] = {}
        self._key_combo = ""
        self._monitor_names = [p.name for p in sorted(ICONS_DIR.glob("*.png"))]
        self._thumb_img = None
        self._tpl_thumb_img = None
        self._region_picker_active = False
        self._group_preview = None

        self.title("编辑节点" if event else "新增节点")
        self.geometry("760x720")
        self.minsize(760, 680)
        self.resizable(False, True)
        self.configure(fg_color=theme.BG)
        self.transient(master)
        apply_window_icon(self)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self._setup_native_combo_style()

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(16, 6))
        label(head, "节点类型", 11, theme.MUTED).pack(side="left")
        self.kind_var = tk.StringVar(value=self._detect_kind())
        ctk.CTkOptionMenu(head, variable=self.kind_var, values=KINDS, width=180, height=30,
                          fg_color=theme.CARD2, button_color=theme.LINE,
                          dropdown_fg_color=theme.CARD2, font=(theme.FONT, theme.fs(11)),
                          command=lambda _v: self._rebuild()).pack(side="left", padx=8)
        label(head, "延迟", 11, theme.MUTED).pack(side="left", padx=(14, 0))
        self.delay_var = tk.StringVar(value="%g" % float(self.event.get("delay", 0) or 0))
        ctk.CTkEntry(head, textvariable=self.delay_var, width=80, height=30,
                     fg_color=theme.BG2, border_color=theme.LINE, text_color=theme.TEXT,
                     font=(theme.MONO, theme.fs(11))).pack(side="left", padx=6)
        label(head, "毫秒", 10, theme.MUTED).pack(side="left")

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=18, pady=(6, 14))
        note_row = ctk.CTkFrame(bottom, fg_color="transparent")
        note_row.pack(fill="x", pady=(0, 10))
        label(note_row, "备注", 11, theme.MUTED, width=60, anchor="w").pack(side="left")
        self.note_var = tk.StringVar(value=str(self.event.get("note", "") or ""))
        ctk.CTkEntry(note_row, textvariable=self.note_var, height=30,
                     fg_color=theme.BG2, border_color=theme.LINE,
                     placeholder_text="可选，仅用于列表说明",
                     font=(theme.FONT, theme.fs(11))).pack(side="left", fill="x", expand=True)
        btns = ctk.CTkFrame(bottom, fg_color="transparent")
        btns.pack(fill="x")
        ctk.CTkButton(btns, text="取消", width=92, height=36, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(12)),
                      command=self._cancel).pack(side="right")
        ctk.CTkButton(btns, text="确定", width=110, height=36, fg_color=theme.ACCENT,
                      hover_color="#0ea5e9", text_color="#04121f",
                      font=(theme.FONT, theme.fs(12), "bold"),
                      command=self._confirm).pack(side="right", padx=8)

        self.scroll = AutoScrollFrame(self, height=520)
        self.scroll.pack(fill="both", expand=True, padx=18, pady=6)
        self.body = self.scroll.inner
        self._rebuild()
        self.after(100, lambda: center_window(self))
        self.after(120, self._focus)

    # ------------------------------------------------------------ helpers
    def _setup_native_combo_style(self):
        style = ttk.Style(self)
        style.configure(
            "WF.TCombobox",
            fieldbackground=theme.CARD2,
            background=theme.CARD2,
            foreground=theme.TEXT,
            arrowcolor=theme.MUTED,
            bordercolor=theme.LINE,
            lightcolor=theme.LINE,
            darkcolor=theme.LINE,
            padding=(6, 4),
            font=(theme.FONT, theme.fs(9)),
        )
        style.map(
            "WF.TCombobox",
            fieldbackground=[("readonly", theme.CARD2)],
            foreground=[("readonly", theme.TEXT)],
            selectbackground=[("readonly", theme.CARD2)],
            selectforeground=[("readonly", theme.TEXT)],
        )
        self.option_add("*TCombobox*Listbox.background", theme.CARD2)
        self.option_add("*TCombobox*Listbox.foreground", theme.TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", theme.ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#04121f")

    def _native_combo(self, parent, variable, values, width=18, command=None):
        combo = ttk.Combobox(
            parent, textvariable=variable, values=values, state="readonly",
            width=width, style="WF.TCombobox", font=(theme.FONT, theme.fs(9)))
        bind_combobox_open(combo)
        if command is not None:
            combo.bind("<<ComboboxSelected>>",
                       lambda _e: command(variable.get()), add="+")
        return combo

    def _focus(self):
        try:
            self.lift()
            self.focus_force()
            self.grab_set()
        except Exception:
            pass

    def _row(self, parent=None, pack: bool = True) -> ctk.CTkFrame:
        row = ctk.CTkFrame(parent or self.body, fg_color="transparent")
        if pack:
            row.pack(fill="x", pady=5)
        return row

    def _field_label(self, row, text: str, width=92):
        lab = label(row, text, 11, theme.MUTED, width=width, anchor="w")
        lab.pack(side="left")
        return lab

    def _entry(self, row, width=110, var=None, mono=True):
        e = ctk.CTkEntry(row, width=width, height=30, textvariable=var,
                         fg_color=theme.CARD, border_color=theme.LINE,
                         text_color=theme.TEXT,
                         font=((theme.MONO if mono else theme.FONT), theme.fs(11)))
        return e

    def _detect_kind(self) -> str:
        ev = self.event
        if not ev:
            return KIND_CLICK
        typ = str(ev.get("type", "event")).lower()
        if typ == "monitor":
            return KIND_RAW
        if typ == "monitor_group":
            return KIND_GROUP
        if typ == "ocr_capture":
            return KIND_OCR_CAPTURE
        if typ == "wait":
            return KIND_WAIT
        if typ == "script":
            return KIND_SCRIPT
        if typ != "event":
            return KIND_RAW
        et = str(ev.get("event_type", "")).upper()
        at = str(ev.get("action_type", "")).lower()
        if et == "EM":
            if "wheel" in at:
                return KIND_WHEEL
            if "move" in at:
                return KIND_MOVE
            return KIND_CLICK
        if et == "EK":
            return KIND_KEY
        if et == "EX":
            return KIND_TEXT
        return KIND_RAW

    # ------------------------------------------------------------ 表单
    def _rebuild(self):
        kind = self.kind_var.get()
        for w in self.body.winfo_children():
            try:
                w.destroy()
            except Exception:
                pass
        self.vars = {}
        self._auto_vars = {}
        if kind == KIND_CLICK:
            self._build_click()
        elif kind == KIND_MOVE:
            self._build_move()
        elif kind == KIND_WHEEL:
            self._build_wheel()
        elif kind == KIND_KEY:
            self._build_key()
        elif kind == KIND_TEXT:
            self._build_text()
        elif kind == KIND_OCR_CAPTURE:
            self._build_ocr_capture()
        elif kind == KIND_WAIT:
            self._build_wait()
        elif kind == KIND_MONITOR:
            self._build_monitor()
        elif kind == KIND_GROUP:
            self._build_group()
        elif kind == KIND_SCRIPT:
            self._build_script()
        else:
            self._build_raw()
        self.scroll.capture_wheel()

    def _coords(self, row, x_default=None, y_default=None):
        x = x_default if x_default is not None else self._xy()[0]
        y = y_default if y_default is not None else self._xy()[1]
        self.vars["x"] = tk.StringVar(value=str(x))
        self.vars["y"] = tk.StringVar(value=str(y))
        self._field_label(row, "坐标")
        label(row, "X", 10, theme.MUTED).pack(side="left")
        self._entry(row, 72, self.vars["x"]).pack(side="left", padx=(4, 8))
        label(row, "Y", 10, theme.MUTED).pack(side="left")
        self._entry(row, 72, self.vars["y"]).pack(side="left", padx=(4, 8))
        ctk.CTkButton(row, text="屏幕取点", width=80, height=28, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(10)),
                      command=lambda: self._pick_point(self.vars["x"], self.vars["y"])).pack(side="left")

    def _xy(self):
        action = self.event.get("action")
        if isinstance(action, (list, tuple)) and len(action) >= 2:
            try:
                return int(float(action[0])), int(float(action[1]))
            except Exception:
                pass
        from core.winapi import cursor_pos
        try:
            return cursor_pos()
        except Exception:
            return 0, 0


    def _pick_point(self, x_var, y_var):
        try:
            self.grab_release()
        except Exception:
            pass
        root = getattr(self, "master_app", None)
        self.withdraw()
        try:
            if root is not None:
                root.iconify()
        except Exception:
            pass

        def restore():
            try:
                if root is not None:
                    root.deiconify()
                    root.lift()
            except Exception:
                pass
            self.deiconify()
            self.lift()
            try:
                self.grab_set()
            except Exception:
                pass

        def done(x, y):
            x_var.set(str(int(x)))
            y_var.set(str(int(y)))
            self.after(120, restore)

        def cancel():
            self.after(120, restore)

        self.after(150, lambda: PointPicker(self, on_pick=done, on_cancel=cancel))

    def _build_click(self):
        at = str(self.event.get("action_type", "mouse left down")).lower().split()
        button = BUTTON_NAMES.get(at[1] if len(at) > 1 else "left", "左键")
        phase = at[2] if len(at) > 2 else "down"
        mode = "单击" if not self.event else {"down": "按下", "up": "抬起"}.get(phase, "单击")

        row = self._row()
        self._field_label(row, "鼠标按键")
        self.vars["button"] = tk.StringVar(value=button)
        ctk.CTkOptionMenu(row, variable=self.vars["button"], values=[b[0] for b in BUTTONS],
                          width=110, height=30, fg_color=theme.CARD,
                          button_color=theme.LINE, dropdown_fg_color=theme.CARD2,
                          font=(theme.FONT, theme.fs(11))).pack(side="left")

        row = self._row()
        self._field_label(row, "动作方式")
        self.vars["mode"] = tk.StringVar(value=mode)
        self.mode_menu = ctk.CTkOptionMenu(
            row, variable=self.vars["mode"],
            values=["单击", "双击", "三击", "长按", "按下", "抬起"],
            width=110, height=30, fg_color=theme.CARD,
            button_color=theme.LINE, dropdown_fg_color=theme.CARD2,
            font=(theme.FONT, theme.fs(11)),
            command=lambda _v: self._refresh_click_mode_fields())
        self.mode_menu.pack(side="left")

        self.interval_row = self._row(pack=False)
        self._field_label(self.interval_row, "点击间隔")
        self.vars["interval"] = tk.StringVar(value="70")
        self._entry(self.interval_row, 72, self.vars["interval"]).pack(side="left")
        label(self.interval_row, "ms", 9, theme.MUTED).pack(side="left", padx=4)

        self.hold_row = self._row(pack=False)
        self._field_label(self.hold_row, "长按时长")
        self.vars["hold"] = tk.StringVar(value="1000")
        self._entry(self.hold_row, 72, self.vars["hold"]).pack(side="left")
        label(self.hold_row, "ms", 9, theme.MUTED).pack(side="left", padx=4)

        self.coords_row = self._row()
        self._coords(self.coords_row)
        self._hint("屏幕取点会临时隐藏本窗口，点一下目标位置即可。")
        self._refresh_click_mode_fields()

    def _refresh_click_mode_fields(self):
        if not hasattr(self, "interval_row") or not hasattr(self, "hold_row"):
            return
        mode = self.vars["mode"].get()
        if mode in ("双击", "三击"):
            self.interval_row.pack(fill="x", pady=5, before=self.coords_row)
        else:
            self.interval_row.pack_forget()
        if mode == "长按":
            self.hold_row.pack(fill="x", pady=5, before=self.coords_row)
        else:
            self.hold_row.pack_forget()

    def _build_move(self):
        self._coords(self._row(), *self._xy())
        self._hint("鼠标移动节点只改变指针位置，不点击。")

    def _build_wheel(self):
        at = str(self.event.get("action_type", "mouse wheel up")).lower()
        row = self._row()
        self._field_label(row, "滚轮方向")
        self.vars["direction"] = tk.StringVar(value="上滚" if at.endswith("up") else "下滚")
        ctk.CTkOptionMenu(row, variable=self.vars["direction"], values=["上滚", "下滚"],
                          width=110, height=30, fg_color=theme.CARD,
                          button_color=theme.LINE, dropdown_fg_color=theme.CARD2,
                          font=(theme.FONT, theme.fs(11))).pack(side="left")
        label(row, "每格 120 单位", 9).pack(side="left", padx=10)
        self._coords(self._row())
        self._hint("滚轮滚动前会先把鼠标移动到上面的坐标。")

    def _build_key(self):
        action = self.event.get("action")
        combo = combo_from_action(action) if action else ""
        self._key_combo = combo
        row = self._row()
        self._field_label(row, "按键")
        self.vars["key"] = tk.StringVar(value=pretty_combo(combo))
        ctk.CTkEntry(row, textvariable=self.vars["key"], width=210, height=30, state="readonly",
                     fg_color=theme.BG2, border_color=theme.LINE, text_color=theme.TEXT,
                     font=(theme.MONO, theme.fs(11))).pack(side="left")
        ctk.CTkButton(row, text="录制按键", width=96, height=30, fg_color=theme.ACCENT,
                      hover_color="#0ea5e9", text_color="#04121f",
                      font=(theme.FONT, theme.fs(10), "bold"),
                      command=self._record_key).pack(side="left", padx=8)
        ctk.CTkButton(row, text="清空", width=64, height=30, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(10)),
                      command=self._clear_key).pack(side="left")

        row = self._row()
        self._field_label(row, "动作方式")
        self.vars["mode"] = tk.StringVar(value="按下并抬起")
        hold_default = 40
        if self.key_pair:
            try:
                hold_default = max(1, int(float(self.event.get("_key_hold_ms", 40) or 40)))
            except Exception:
                hold_default = 40
            self.vars["mode"].set("长按" if hold_default > 100 else "按下并抬起")
        elif action:
            at = str(self.event.get("action_type", "")).lower()
            self.vars["mode"].set("抬起" if at.endswith("up") else "按下")
        self.key_mode_menu = ctk.CTkOptionMenu(
            row, variable=self.vars["mode"],
            values=["按下并抬起", "长按", "按下", "抬起"],
            width=130, height=30, fg_color=theme.CARD,
            button_color=theme.LINE, dropdown_fg_color=theme.CARD2,
            font=(theme.FONT, theme.fs(11)),
            command=lambda _v: self._refresh_key_hold_field())
        self.key_mode_menu.pack(side="left")
        self.key_hold_row = self._row(pack=False)
        label(self.key_hold_row, "长按", 10, theme.MUTED).pack(side="left", padx=(12, 0))
        self.vars["hold"] = tk.StringVar(value=str(hold_default))
        self._entry(self.key_hold_row, 66, self.vars["hold"]).pack(side="left", padx=4)
        label(self.key_hold_row, "毫秒", 10, theme.MUTED).pack(side="left")
        self._refresh_key_hold_field()
        self._hint("支持单键和组合键（Ctrl / Alt / Shift / Win）。录制时会临时停用 F6~F8 热键。")

    def _refresh_key_hold_field(self):
        if not hasattr(self, "key_hold_row"):
            return
        try:
            if self.vars["mode"].get() == "长按":
                if not self.key_hold_row.winfo_manager():
                    self.key_hold_row.pack(fill="x", pady=5)
            else:
                self.key_hold_row.pack_forget()
        except Exception:
            pass

    def _clear_key(self):
        self._key_combo = ""
        self.vars["key"].set("（未设置）")

    def _record_key(self):
        app = self.master_app
        try:
            if getattr(app, "hotkeys", None):
                app.hotkeys.stop()
                app.hotkeys.join(timeout=0.4)
        except Exception:
            pass
        KeyRecordDialog(self, on_done=self._on_key_recorded, initial=self._key_combo)

    def _on_key_recorded(self, combo):
        if combo:
            self._key_combo = combo
            self.vars["key"].set(pretty_combo(combo))
        try:
            self.master_app._start_hotkeys()
        except Exception:
            pass

    def _build_text(self):
        row = self._row()
        self._field_label(row, "输入内容")
        label(row, "回放时用剪贴板粘贴，支持中文", 9).pack(side="left")
        self.text_box = ctk.CTkTextbox(self.body, height=150, fg_color=theme.CARD,
                                       border_color=theme.LINE, border_width=1,
                                       text_color=theme.TEXT,
                                       font=(theme.FONT, theme.fs(11)))
        self.text_box.pack(fill="x", padx=4, pady=6)
        action = self.event.get("action")
        if action:
            self.text_box.insert("1.0", str(action))

    def _build_ocr_capture(self):
        ev = self.event
        region = list(ev.get("region") or [0, 0, 0, 0])
        region += [0] * max(0, 4 - len(region))
        self._ocr_capture_preview_frame = None
        self._ocr_capture_preview_region = []
        self._ocr_capture_img = None
        self._ocr_test_running = False

        card = ctk.CTkFrame(self.body, fg_color=theme.CARD, corner_radius=14,
                            border_width=1, border_color=theme.LINE)
        card.pack(fill="x", padx=4, pady=(6, 8))
        label(card, "识别区域", 11, theme.TEXT).pack(anchor="w", padx=12, pady=(10, 4))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=(0, 6))
        for key, title, value in (("ocr_x", "X", region[0]), ("ocr_y", "Y", region[1]),
                                  ("ocr_w", "宽", region[2]), ("ocr_h", "高", region[3])):
            label(row, title, 9, theme.MUTED).pack(side="left", padx=(0, 3))
            self.vars[key] = tk.StringVar(value=str(int(value)))
            self._entry(row, 66, self.vars[key]).pack(side="left", padx=(0, 8))
        ctk.CTkButton(row, text="框选区域", width=90, height=28,
                      fg_color=theme.ACCENT, text_color="#04121f",
                      font=(theme.FONT, theme.fs(9), "bold"),
                      command=self._pick_ocr_capture_region).pack(side="left", padx=(2, 4))
        ctk.CTkButton(row, text="刷新预览", width=90, height=28,
                      fg_color=theme.CARD2, hover_color=theme.LINE,
                      font=(theme.FONT, theme.fs(9)),
                      command=self._refresh_ocr_capture_thumb).pack(side="left")
        self.ocr_preview_label = ctk.CTkLabel(
            card, text="框选后自动预览", font=(theme.FONT, theme.fs(9)),
            text_color=theme.MUTED, width=520, height=150,
            fg_color=theme.CARD2, corner_radius=8)
        self.ocr_preview_label.pack(fill="x", padx=12, pady=(2, 10))

        result_card = ctk.CTkFrame(self.body, fg_color=theme.CARD, corner_radius=14,
                                   border_width=1, border_color=theme.LINE)
        result_card.pack(fill="x", padx=4, pady=(0, 8))
        result_head = ctk.CTkFrame(result_card, fg_color="transparent")
        result_head.pack(fill="x", padx=12, pady=(9, 4))
        label(result_head, "识别结果", 11, theme.TEXT).pack(side="left")
        self.ocr_test_button = ctk.CTkButton(
            result_head, text="识别测试", width=96, height=28,
            fg_color=theme.PURPLE, text_color="white",
            font=(theme.FONT, theme.fs(9), "bold"), command=self._test_ocr_capture)
        self.ocr_test_button.pack(side="right")
        self.ocr_result_box = ctk.CTkTextbox(
            result_card, height=105, fg_color=theme.CARD2, border_width=1,
            border_color=theme.LINE, text_color=theme.TEXT,
            font=(theme.MONO, theme.fs(9)), wrap="word")
        self.ocr_result_box.pack(fill="x", padx=12, pady=(0, 10))
        self.ocr_result_box.insert("1.0", "点击“识别测试”查看当前区域 OCR 结果")
        self.ocr_result_box.configure(state="disabled")

        opt_card = ctk.CTkFrame(self.body, fg_color=theme.CARD, corner_radius=14,
                                border_width=1, border_color=theme.LINE)
        opt_card.pack(fill="x", padx=4, pady=(0, 6))
        label(opt_card, "结果处理", 11, theme.TEXT).pack(anchor="w", padx=12, pady=(9, 4))
        opt_row = ctk.CTkFrame(opt_card, fg_color="transparent")
        opt_row.pack(fill="x", padx=12, pady=(0, 8))
        trim_var = tk.BooleanVar(value=bool(ev.get("trim", True)))
        preserve_var = tk.BooleanVar(value=bool(ev.get("preserve_lines", True)))
        self._auto_vars["ocr_trim"] = trim_var
        self._auto_vars["ocr_preserve_lines"] = preserve_var
        ctk.CTkSwitch(opt_row, text="去除首尾空白", variable=trim_var,
                      font=(theme.FONT, theme.fs(9)), text_color=theme.TEXT,
                      progress_color=theme.ACCENT).pack(side="left")
        ctk.CTkSwitch(opt_row, text="保留 OCR 分行", variable=preserve_var,
                      font=(theme.FONT, theme.fs(9)), text_color=theme.TEXT,
                      progress_color=theme.ACCENT).pack(side="left", padx=(14, 0))
        empty_row = ctk.CTkFrame(opt_card, fg_color="transparent")
        empty_row.pack(fill="x", padx=12, pady=(0, 10))
        label(empty_row, "空结果", 9, theme.MUTED).pack(side="left")
        empty_key = str(ev.get("empty_policy", "keep") or "keep").lower()
        self.vars["empty_policy"] = tk.StringVar(
            value=OCR_EMPTY_REVERSE.get(empty_key, "保持剪贴板不变"))
        ctk.CTkOptionMenu(
            empty_row, variable=self.vars["empty_policy"],
            values=list(OCR_EMPTY_OPTIONS.keys()), width=150, height=28,
            fg_color=theme.CARD2, button_color=theme.LINE,
            font=(theme.FONT, theme.fs(9))).pack(side="left", padx=(8, 0))
        self._hint("到达该节点时截取识别区域，调用当前 Small OCR 模型，并将处理后的文字写入剪贴板。",
                   parent=opt_card)
        self.after(120, self._refresh_ocr_capture_thumb)
        self.after(160, self._fit_ocr_capture_window)

    def _ocr_capture_region(self):
        try:
            x = int(float(self.vars["ocr_x"].get() or 0))
            y = int(float(self.vars["ocr_y"].get() or 0))
            w = int(float(self.vars["ocr_w"].get() or 0))
            h = int(float(self.vars["ocr_h"].get() or 0))
        except Exception:
            return None
        if w <= 0 or h <= 0:
            return None
        return [x, y, w, h]

    def _set_ocr_capture_region(self, rect):
        for key, val in zip(("ocr_x", "ocr_y", "ocr_w", "ocr_h"), rect):
            self.vars[key].set(str(int(val)))
        self._refresh_ocr_capture_thumb()

    def _pick_ocr_capture_region(self):
        if self._region_picker_active:
            return
        self._region_picker_active = True
        initial = self._ocr_capture_region()
        from .rules_window import (_hide_window_chain_alpha, _program_window_chain,
                                   _restore_window_chain_alpha)
        root, windows = _program_window_chain(self)
        states = _hide_window_chain_alpha(root, windows)

        def restore():
            _restore_window_chain_alpha(states, focus=self)
            self._region_picker_active = False
            self.after(80, self._refresh_ocr_capture_thumb)

        def done(rect, capture=False):
            self._set_ocr_capture_region(rect)
            self.after(40, restore)

        def cancelled():
            self.after(40, restore)

        self.after(100, lambda: RegionPicker(
            self, rect=initial, on_confirm=done, on_cancel=cancelled))

    def _refresh_ocr_capture_thumb(self):
        if not hasattr(self, "ocr_preview_label"):
            return
        region = self._ocr_capture_region()
        if not region:
            self._ocr_capture_preview_frame = None
            self._ocr_capture_preview_region = []
            self._clear_preview_image(
                self.ocr_preview_label, "_ocr_capture_img", "未设置识别区域")
            return
        try:
            frame = grab(tuple(region))
            if frame is None or frame.size == 0:
                raise ValueError("空画面")
            self._ocr_capture_preview_frame = frame.copy()
            self._ocr_capture_preview_region = list(region)
            from PIL import Image
            pil = to_ctk_image(frame)
            pil.thumbnail((520, 150), Image.LANCZOS)
            cimg = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
            self._set_preview_image(self.ocr_preview_label, "_ocr_capture_img", cimg)
        except Exception as exc:
            self._ocr_capture_preview_frame = None
            self._ocr_capture_preview_region = []
            self._clear_preview_image(
                self.ocr_preview_label, "_ocr_capture_img", "预览失败：%s" % exc)

    def _set_ocr_capture_result(self, text):
        if not hasattr(self, "ocr_result_box"):
            return
        try:
            self.ocr_result_box.configure(state="normal")
            self.ocr_result_box.delete("1.0", "end")
            self.ocr_result_box.insert("1.0", str(text or ""))
            self.ocr_result_box.configure(state="disabled")
        except Exception:
            pass

    def _test_ocr_capture(self):
        if getattr(self, "_ocr_test_running", False):
            return
        region = self._ocr_capture_region()
        if not region:
            self._warn("请先框选识别区域")
            return
        trim = bool(self._auto_vars["ocr_trim"].get())
        preserve = bool(self._auto_vars["ocr_preserve_lines"].get())
        self._ocr_test_running = True
        try:
            self.ocr_test_button.configure(state="disabled", text="识别中…")
        except Exception:
            pass

        def restore():
            self._ocr_test_running = False
            try:
                if self.winfo_exists():
                    self.ocr_test_button.configure(state="normal", text="识别测试")
            except Exception:
                pass

        def work():
            from core.ocr_capture import capture_region_text
            return capture_region_text(tuple(region), trim=trim, preserve_lines=preserve)

        def success(result):
            restore()
            text = result.text if result.text.strip() else "（未识别到文字）"
            self._set_ocr_capture_result(
                "耗时：%.1f ms\n语言：%s\n\n%s" % (
                    result.elapsed_ms, result.language or "未知", text))

        def error(exc, _trace=""):
            restore()
            self._set_ocr_capture_result("识别失败：%s" % exc)
            self._warn("文字获取测试失败：%s" % exc)

        def timeout():
            restore()
            self._set_ocr_capture_result("识别超时")
            self._warn("文字获取测试超时，OCR 未在 65 秒内返回。")

        BackgroundTask(self, work, success, error, timeout, timeout_ms=65000)

    def _fit_ocr_capture_window(self):
        if not hasattr(self, "scroll"):
            return
        try:
            self.update_idletasks()
            content_h = max(
                int(self.scroll.inner.winfo_reqheight()),
                int(self.scroll.canvas.bbox("all")[3]) if self.scroll.canvas.bbox("all") else 0)
            current = max(1, int(self.winfo_height()))
            visible = max(1, int(self.scroll.canvas.winfo_height()))
            chrome = max(130, current - visible)
            target = max(720, min(800, content_h + chrome + 20))
            if abs(current - target) > 4:
                self.geometry("760x%d" % target)
                self.update_idletasks()
            self.after(120, self.scroll._sync)
        except Exception:
            pass

    def _build_wait(self):
        row = self._row()
        self._field_label(row, "等待时长")
        self.vars["ms"] = tk.StringVar(value=str(int(self.event.get("ms", 500) or 500)))
        self._entry(row, 100, self.vars["ms"]).pack(side="left")
        label(row, "毫秒", 10, theme.MUTED).pack(side="left", padx=6)
        self._hint("等待节点执行期间仍可通过 F7 / 停止按钮中断。")

    def _build_monitor(self):
        ev = self.event
        first_rule = (ev.get("rules") or [{}])[0] if isinstance(ev.get("rules"), list) else {}
        self._template_rect = list(first_rule.get("template_rect") or [])
        self._monitor_preview_frame = None
        self._monitor_preview_region = []
        self.vars["name"] = tk.StringVar(value=str(ev.get("name", "监控1")))

        def txt(master, content, size=9, color=theme.MUTED, **kwargs):
            pixel_width = kwargs.pop("width", None)
            widget = native_label(master, content, size, color, bg=theme.CARD, **kwargs)
            if pixel_width:
                # Tk Label width is measured in text units; CTkLabel used pixels.
                pixel_unit = max(8, int(theme.fs(size)) * 0.55)
                widget.configure(width=max(1, int(round(float(pixel_width) / pixel_unit))))
            return widget

        card = ctk.CTkFrame(self.body, fg_color=theme.CARD, corner_radius=14,
                            border_width=1, border_color=theme.LINE)
        card.pack(fill="x", padx=4, pady=(6, 4))
        grid = tk.Frame(card, bg=theme.CARD, bd=0, highlightthickness=0)
        grid.pack(fill="x", padx=12, pady=8)
        grid.grid_columnconfigure(1, weight=1)

        def line(row, title, pady=3):
            title_label = native_label(
                grid, title, 10, theme.TEXT, bg=theme.CARD, anchor="nw",
                font=(theme.FONT, -max(10, theme.fs(10) + 4), "bold"))
            title_label.grid(row=row, column=0, sticky="nw", padx=(0, 12), pady=(pady, 0))
            host = tk.Frame(grid, bg=theme.CARD, bd=0, highlightthickness=0)
            host.grid(row=row, column=1, sticky="ew", pady=(pady, 0))
            host.title_label = title_label
            return host

        head = line(0, "监控目标", pady=0)
        txt(head, "节点名称", 10, theme.MUTED).pack(side="left")
        self._entry(head, 250, self.vars["name"], mono=False).pack(side="left", padx=(8, 0))
        txt(head, "匹配模式", 9, theme.MUTED).pack(side="left", padx=(16, 4))
        self.monitor_match_source_var = tk.StringVar(
            value="文字匹配" if str(first_rule.get("match_source", "image")) == "text" else "图像匹配")
        self._native_combo(
            head, self.monitor_match_source_var, ["图像匹配", "文字匹配"], width=11,
            command=lambda _v: self._refresh_monitor_match_source()).pack(side="left")

        region_row = line(1, "监控区域")
        self.region_title_label = region_row.title_label
        region = ev.get("region") or [0, 0, 0, 0]
        for key, val in zip(("rx", "ry", "rw", "rh"), region):
            txt(region_row, {"rx": "X", "ry": "Y", "rw": "宽", "rh": "高"}[key],
                9, theme.MUTED).pack(side="left", padx=(0, 3))
            self.vars[key] = tk.StringVar(value=str(int(val)))
            ent = self._entry(region_row, 52, self.vars[key])
            ent.pack(side="left", padx=(0, 8))
            ent.bind("<FocusOut>", lambda _e: self._refresh_monitor_thumb())
        ctk.CTkButton(region_row, text="框选区域", width=80, height=28,
                      fg_color=theme.ACCENT, hover_color=theme.ACCENT2,
                      text_color="#04121f", font=(theme.FONT, theme.fs(9), "bold"),
                      command=self._pick_monitor_region).pack(side="left", padx=(4, 4))
        ctk.CTkButton(region_row, text="刷新", width=54, height=28,
                      fg_color=theme.CARD2, hover_color=theme.LINE,
                      font=(theme.FONT, theme.fs(9)),
                      command=self._refresh_monitor_thumb).pack(side="left")

        preview_row = line(2, "画面预览")
        self.thumb_label = ctk.CTkLabel(
            preview_row, text="框选后自动预览", font=(theme.FONT, theme.fs(9)),
            text_color=theme.MUTED, width=420, height=100,
            fg_color=theme.CARD2, corner_radius=7)
        self.thumb_label.pack(side="left")
        txt(preview_row, "坐标可微调", 9, theme.MUTED).pack(side="left", padx=(12, 0))

        target_label = native_label(
            grid, "目标图标", 10, theme.TEXT, bg=theme.CARD, anchor="nw",
            font=(theme.FONT, -max(10, theme.fs(10) + 4), "bold"))
        target_label.grid(row=3, column=0, sticky="nw", padx=(0, 12), pady=(3, 0))
        self.target_label = target_label
        icon_row = tk.Frame(grid, bg=theme.CARD, bd=0, highlightthickness=0)
        icon_row.grid(row=3, column=1, sticky="ew", pady=(3, 0))
        self.icon_row = icon_row
        self.tpl_thumb_label = ctk.CTkLabel(
            icon_row, text="无图", font=(theme.FONT, theme.fs(9)),
            text_color=theme.MUTED, width=64, height=46,
            fg_color=theme.CARD2, corner_radius=7)
        self.tpl_thumb_label.pack(side="left", padx=(0, 8))
        tpl = str(ev.get("template", "") or "")
        shown = Path(tpl).name if tpl else "（未选择）"
        self.vars["template"] = tk.StringVar(value=shown)
        self._tpl_path = tpl
        self.template_menu = self._native_combo(
            icon_row, self.vars["template"], ["（未选择）"] + self._monitor_names,
            width=24, command=self._on_template_pick)
        self.template_menu.pack(side="left")
        ctk.CTkButton(icon_row, text="浏览", width=56, height=28,
                      fg_color=theme.CARD2, hover_color=theme.LINE,
                      font=(theme.FONT, theme.fs(9)),
                      command=self._browse_template).pack(side="left", padx=6)
        ctk.CTkButton(icon_row, text="画面圈选", width=82, height=28,
                      fg_color=theme.OK, hover_color="#16a34a",
                      text_color="#04121f", font=(theme.FONT, theme.fs(9), "bold"),
                      command=self._capture_monitor_template).pack(side="left")

        self.text_target_label = native_label(
            grid, "比较条件", 10, theme.TEXT, bg=theme.CARD, anchor="nw",
            font=(theme.FONT, -max(10, theme.fs(10) + 4), "bold"))
        self.text_match_host = tk.Frame(grid, bg=theme.CARD, bd=0, highlightthickness=0)
        trow = tk.Frame(self.text_match_host, bg=theme.CARD)
        trow.pack(fill="x")
        self.text_compare_label = txt(trow, "比较", 9, theme.MUTED)
        self.text_compare_label.pack(side="left")
        compare_key = normalize_text_compare(first_rule.get("text_compare", "contains"))
        self.text_compare_var = tk.StringVar(value=TEXT_COMPARE_LABELS[compare_key])
        self.text_compare_menu = self._native_combo(
            trow, self.text_compare_var,
            [label for label, _key in TEXT_COMPARE_OPTIONS], width=10,
            command=lambda _v: self._refresh_text_match_controls())
        self.text_compare_menu.pack(side="left", padx=(4, 12))
        self.text_source_label = txt(trow, "比较值来源", 9, theme.MUTED)
        self.text_source_label.pack(side="left")
        self.text_source_var = tk.StringVar(
            value="输入文本" if str(first_rule.get("text_source", "clipboard")) == "input" else "读取剪切板")
        self.text_source_menu = self._native_combo(
            trow, self.text_source_var, ["输入文本", "读取剪切板"], width=13,
            command=lambda _v: self._refresh_text_match_controls())
        self.text_source_menu.pack(side="left", padx=(4, 12))
        self.ignore_case_var = tk.BooleanVar(value=bool(first_rule.get("ignore_case", True)))
        self.ignore_case_check = ctk.CTkCheckBox(
            trow, text="忽略大小写", variable=self.ignore_case_var,
            font=(theme.FONT, theme.fs(9)), checkbox_width=18, checkbox_height=18)
        self.ignore_case_check.pack(side="left")
        self.text_target_var = tk.StringVar(value=str(first_rule.get("text_value", "") or ""))
        self.text_target_entry = self._entry(self.text_match_host, 420, self.text_target_var, mono=False)
        self.text_range_frame = tk.Frame(self.text_match_host, bg=theme.CARD, bd=0,
                                         highlightthickness=0)
        self.text_range_min_var = tk.StringVar(value=str(first_rule.get("text_range_min", "") or ""))
        self.text_range_max_var = tk.StringVar(value=str(first_rule.get("text_range_max", "") or ""))
        bounds_key = str(first_rule.get("text_range_bounds", "both") or "both")
        self.text_range_bounds_var = tk.StringVar(
            value=TEXT_RANGE_BOUNDS_LABELS.get(bounds_key, "包含两端"))
        txt(self.text_range_frame, "最小", 9, theme.MUTED).pack(side="left")
        self._entry(self.text_range_frame, 82, self.text_range_min_var).pack(
            side="left", padx=(4, 10))
        txt(self.text_range_frame, "最大", 9, theme.MUTED).pack(side="left")
        self._entry(self.text_range_frame, 82, self.text_range_max_var).pack(
            side="left", padx=(4, 10))
        txt(self.text_range_frame, "边界", 9, theme.MUTED).pack(side="left")
        self._native_combo(
            self.text_range_frame, self.text_range_bounds_var,
            [label for label, _key in TEXT_RANGE_BOUNDS_OPTIONS], width=13).pack(
                side="left", padx=(4, 0))
        self.text_range_frame.pack_forget()
        self.clipboard_preview_label = txt(
            self.text_match_host, "", 8, theme.MUTED, anchor="w", justify="left")
        self.clipboard_preview_label.pack(fill="x", pady=(3, 0))
        self.text_match_host.grid_remove()

        match_row = line(4, "匹配参数")
        self.match_params_label = match_row.title_label
        self.threshold_label = txt(match_row, "阈值", 9, theme.MUTED)
        self.threshold_label.pack(side="left", padx=(0, 4))
        self.vars["threshold"] = tk.StringVar(
            value="%g" % float(ev.get("threshold", 0.85) or 0.85))
        self.threshold_entry = self._entry(match_row, 66, self.vars["threshold"])
        self.threshold_entry.pack(side="left")
        self.poll_label = txt(match_row, "轮询", 9, theme.MUTED)
        self.poll_label.pack(side="left", padx=(14, 4))
        self.vars["poll"] = tk.StringVar(value="%g" % float(ev.get("poll", 150) or 150))
        self._entry(match_row, 66, self.vars["poll"]).pack(side="left")
        txt(match_row, "ms", 9, theme.MUTED).pack(side="left", padx=(3, 0))
        ms_value = first_rule.get("multiscale", ev.get("multiscale", False))
        self.multiscale_var = tk.BooleanVar(value=bool(ms_value))
        self.multiscale_check = ctk.CTkCheckBox(
            match_row, text="允许图标尺寸变化", variable=self.multiscale_var,
            font=(theme.FONT, theme.fs(9)))
        self.multiscale_check.pack(side="left", padx=(14, 0))
        Tooltip(self.multiscale_check, "默认关闭；固定尺寸更省 CPU。图标可能随窗口缩放或 DPI 变化时再开启")
        self.match_test_button = ctk.CTkButton(
            match_row, text="匹配测试", width=90, height=28,
            fg_color=theme.PURPLE, text_color="white",
            font=(theme.FONT, theme.fs(9), "bold"),
            command=self._test_monitor_match)
        self.match_test_button.pack(side="left", padx=(12, 0))

        run_row = line(5, "运行设置")
        self.run_mode_var = tk.StringVar(value="完成当前步骤")
        self.run_mode_menu = self._native_combo(
            run_row, self.run_mode_var, ["完成当前步骤", "保持监控"], width=16,
            command=lambda _v: self._refresh_monitor_policy_fields())
        self.run_mode_menu.pack(side="left")
        txt(run_row, "时间上限", 9, theme.MUTED).pack(side="left", padx=(14, 4))
        self.time_limit_mode_var = tk.StringVar(value="最多等待")
        self.time_limit_menu = self._native_combo(
            run_row, self.time_limit_mode_var, ["最多等待", "不限时"], width=12,
            command=lambda _v: self._refresh_monitor_policy_fields())
        self.time_limit_menu.pack(side="left")
        self.time_limit_var = tk.StringVar(value="8000")
        self.time_limit_entry = self._entry(run_row, 78, self.time_limit_var)
        self.time_limit_entry.pack(side="left", padx=(6, 2))
        self.time_limit_unit = txt(run_row, "ms", 9, theme.MUTED)
        self.time_limit_unit.pack(side="left")

        timeout_row = line(6, "超时后")
        self.after_timeout_var = tk.StringVar(value="继续下一步")
        self.after_timeout_menu = self._native_combo(
            timeout_row, self.after_timeout_var, ["继续下一步", "停止当前脚本"], width=16)
        self.after_timeout_menu.pack(side="left")
        txt(timeout_row, "到达时间上限仍未命中时执行未命中动作", 9, theme.MUTED).pack(
            side="left", padx=(14, 0))

        action_row = tk.Frame(self.body, bg=theme.BG, height=196,
                              bd=0, highlightthickness=0)
        self.action_row = action_row
        action_row.pack(fill="x", padx=4, pady=(6, 4))
        action_row.grid_propagate(False)
        action_row.grid_rowconfigure(0, weight=1)
        action_row.grid_columnconfigure(0, weight=1, uniform="monitor_actions")
        action_row.grid_columnconfigure(1, weight=1, uniform="monitor_actions")

        def action_box(column, title, actions, attr, allow_icon):
            box_frame = ctk.CTkFrame(action_row, fg_color=theme.CARD, corner_radius=12,
                                     border_width=1, border_color=theme.LINE)
            box_frame.grid(row=0, column=column, sticky="nsew",
                           padx=(0, 5) if column == 0 else (5, 0))
            native_label(box_frame, title, 10, theme.TEXT, bg=theme.CARD, anchor="w",
                         font=(theme.FONT, -max(10, theme.fs(10) + 4), "bold")).pack(
                fill="x", padx=10, pady=(7, 0))
            widget = ActionList(
                box_frame, actions, height=156, inline=True,
                allow_icon_positions=allow_icon,
                icon_preview_provider=self._action_icon_preview if allow_icon else None)
            widget.pack(fill="both", expand=True, padx=8, pady=(0, 18))
            setattr(self, attr, widget)

        action_box(0, "命中动作", ev.get("on_hit"), "hit_actions", True)
        action_box(1, "未命中 / 超时动作", ev.get("on_miss"), "timeout_actions", False)

        self._refresh_monitor_policy_fields()
        self._refresh_monitor_match_source()
        self.after(160, self._fit_monitor_window)
        self.after(260, self._fill_monitor_actions)
        self.after(150, self._refresh_monitor_thumb)
        self.after(180, self._refresh_tpl_thumb)

    def _fit_monitor_window(self):
        if not hasattr(self, "scroll"):
            return
        try:
            self.update_idletasks()
            content_h = max(
                int(self.scroll.inner.winfo_reqheight()),
                int(self.scroll.canvas.bbox("all")[3]) if self.scroll.canvas.bbox("all") else 0)
            current = max(1, int(self.winfo_height()))
            visible = max(1, int(self.scroll.canvas.winfo_height()))
            chrome = max(130, current - visible)
            target = max(720, min(800, content_h + chrome + 20))
            if abs(current - target) > 4:
                self.geometry("760x%d" % target)
                self.update_idletasks()
            self.after(120, self.scroll._sync)
            self.after(180, self._fill_monitor_actions)
        except Exception:
            pass

    def _fill_monitor_actions(self):
        """在不改变监控节点窗口大小的前提下，让动作卡片铺满底部空间。"""
        if not hasattr(self, "action_row") or not hasattr(self, "scroll"):
            return
        try:
            self.update_idletasks()
            canvas_h = int(self.scroll.canvas.winfo_height())
            if canvas_h <= 1:
                return
            top = int(self.action_row.winfo_y())
            minimum = 176 if getattr(self, "monitor_match_source_var", None) is not None and self.monitor_match_source_var.get() == "文字匹配" else 196
            available = max(minimum, canvas_h - top - 12)
            self.action_row.configure(height=available)
            self.update_idletasks()
            self.scroll._sync()
        except Exception:
            pass

    def _refresh_monitor_policy_fields(self):
        if not hasattr(self, "run_mode_var"):
            return
        keep = self.run_mode_var.get() == "保持监控"
        if hasattr(self, "time_limit_entry"):
            values = ["最多运行", "不限时"] if keep else ["最多等待", "不限时"]
            if str(self.time_limit_mode_var.get()) not in values:
                self.time_limit_mode_var.set(values[0])
            if hasattr(self, "time_limit_menu"):
                self.time_limit_menu.configure(values=values)
            unlimited = self.time_limit_mode_var.get() == "不限时"
            self.time_limit_entry.configure(state="disabled" if unlimited else "normal")
            self.time_limit_unit.configure(text="" if unlimited else "ms")

    def _refresh_monitor_match_source(self):
        if not hasattr(self, "text_match_host"):
            return
        text_mode = self.monitor_match_source_var.get() == "文字匹配"
        try:
            self.region_title_label.configure(text="识别区域" if text_mode else "监控区域")
        except Exception:
            pass
        if text_mode:
            self.icon_row.grid_remove()
            self.target_label.grid_remove()
            self.text_target_label.grid(row=3, column=0, sticky="nw", padx=(0, 12), pady=(3, 0))
            self.text_match_host.grid(row=3, column=1, sticky="ew", pady=(3, 0))
            self.action_row.configure(height=176)
            self.match_params_label.configure(text="识别参数")
            self.threshold_label.pack_forget()
            self.threshold_entry.pack_forget()
            self.multiscale_check.pack_forget()
            self._refresh_text_match_controls()
        else:
            self.text_match_host.grid_remove()
            self.text_target_label.grid_remove()
            self.icon_row.grid()
            self.action_row.configure(height=196)
            self.target_label.grid(row=3, column=0, sticky="nw", padx=(0, 12), pady=(3, 0))
            self.target_label.configure(text="目标图标")
            self.match_params_label.configure(text="匹配参数")
            self.threshold_entry.configure(state="normal")
            self.threshold_label.pack(side="left", padx=(0, 4), before=self.poll_label)
            self.threshold_entry.pack(side="left", before=self.poll_label)
            self.multiscale_check.configure(state="normal")
            self.multiscale_check.pack(side="left", padx=(14, 0), before=self.match_test_button)
        self.after(60, self._fit_monitor_window)

    def _refresh_text_match_controls(self):
        source = self.text_source_var.get()
        compare = TEXT_COMPARE_VALUES.get(self.text_compare_var.get(), "contains")
        numeric = compare in NUMERIC_COMPARES
        between = compare == "between"
        single_numeric = compare in SINGLE_NUMERIC_COMPARES
        try:
            self.text_target_entry.pack_forget()
            self.clipboard_preview_label.pack_forget()
            self.text_range_frame.pack_forget()
            if numeric:
                self.ignore_case_check.pack_forget()
            else:
                self.ignore_case_check.pack(side="left")
            if between:
                self.text_source_var.set("输入文本")
                self.text_source_label.pack_forget()
                self.text_source_menu.pack_forget()
                self.text_range_frame.pack(fill="x", pady=(3, 0))
                return
            if single_numeric:
                self.text_source_var.set("输入文本")
                self.text_source_label.pack_forget()
                self.text_source_menu.pack_forget()
                self.text_target_entry.configure(state="normal", placeholder_text="比较数值")
                self.text_target_entry.pack(fill="x", pady=(3, 0))
                return
            if not self.text_source_label.winfo_manager():
                self.text_source_label.pack(side="left", before=self.ignore_case_check)
            if not self.text_source_menu.winfo_manager():
                self.text_source_menu.pack(side="left", padx=(4, 12), before=self.ignore_case_check)
            self.text_source_menu.configure(state="normal")
            if source == "读取剪切板":
                value = read_clipboard_text()
                if value is None:
                    preview = "当前剪贴板：为空、无文字或被占用"
                    color = theme.WARN
                else:
                    shown = " ".join(value.split())
                    preview = "当前剪贴板：%s" % (shown[:70] + ("…" if len(shown) > 70 else ""))
                    color = theme.MUTED
                self.clipboard_preview_label.configure(text=preview, fg=color)
                self.clipboard_preview_label.pack(fill="x", pady=(3, 0))
            else:
                self.text_target_entry.configure(state="normal", placeholder_text="")
                self.text_target_entry.pack(fill="x", pady=(3, 0))
        except Exception:
            pass
        self.after(80, self._fit_monitor_window)

    def _monitor_region(self):
        try:
            x = int(float(self.vars["rx"].get() or 0))
            y = int(float(self.vars["ry"].get() or 0))
            w = int(float(self.vars["rw"].get() or 0))
            h = int(float(self.vars["rh"].get() or 0))
        except Exception:
            return None
        if w <= 0 or h <= 0:
            return None
        return [x, y, w, h]

    def _set_monitor_region(self, rect):
        for key, val in zip(("rx", "ry", "rw", "rh"), rect):
            self.vars[key].set(str(int(val)))
        self._refresh_monitor_thumb()

    def _pick_monitor_region(self):
        if self._region_picker_active:
            return
        self._region_picker_active = True
        initial = self._monitor_region()
        root = getattr(self, "master_app", None)
        try:
            root = root.winfo_toplevel() if root is not None else None
        except Exception:
            root = None
        root_state = "normal"
        try:
            if root is not None:
                root.update_idletasks()
                root_state = str(root.state())
        except Exception:
            pass

        try:
            self.grab_release()
        except Exception:
            pass
        self.update_idletasks()

        def hide_windows():
            # 框选期间主程序与编辑窗口都隐藏，避免任何程序窗口遮挡屏幕。
            try:
                self.withdraw()
            except Exception:
                pass
            try:
                if root is not None:
                    root.withdraw()
            except Exception:
                pass

        def restore():
            if not self.winfo_exists():
                self._region_picker_active = False
                return
            try:
                if root is not None:
                    root.deiconify()
                    if root_state == "zoomed":
                        root.state("zoomed")
                    root.lift()
            except Exception:
                pass
            try:
                self.state("normal")
                self.deiconify()
                self.lift()
                self.focus_force()
            except Exception:
                pass
            # 延迟后再抓取一次，避免 Toplevel 在 root 映射过程中丢失。
            self.after(80, finish_restore)

        def finish_restore():
            if not self.winfo_exists():
                self._region_picker_active = False
                return
            try:
                if root is not None:
                    root.deiconify()
                    root.lift()
            except Exception:
                pass
            try:
                self.deiconify()
                self.lift()
                self.focus_force()
                self.grab_set()
            except Exception:
                pass
            self._region_picker_active = False

        def done(rect, capture=False):
            self._set_monitor_region(rect)
            self.after(40, restore)

        def cancelled():
            self.after(40, restore)

        def open_picker():
            try:
                RegionPicker(root or self, rect=initial, on_confirm=done, on_cancel=cancelled)
            except Exception:
                restore()

        self.after(40, hide_windows)
        self.after(120, open_picker)

    def _set_preview_image(self, widget, ref_attr, image):
        # CTkLabel.configure 会先处理 text、后处理 image。先换图并保留新引用，
        # 再清空占位文字，避免旧 CTkImage 被释放后 Tk 仍引用已删除的 pyimage。
        widget.configure(image=image)
        setattr(self, ref_attr, image)
        widget.configure(text="")

    def _clear_preview_image(self, widget, ref_attr, text):
        try:
            widget._label.configure(image="")
        except Exception:
            pass
        try:
            widget.configure(image=None)
        except Exception:
            pass
        setattr(self, ref_attr, None)
        widget.configure(text=text)

    def _refresh_monitor_thumb(self):
        if not hasattr(self, "thumb_label"):
            return
        region = self._monitor_region()
        if not region:
            self._monitor_preview_frame = None
            self._monitor_preview_region = []
            self._clear_preview_image(
                self.thumb_label, "_thumb_img", "未设置监控区域")
            return
        try:
            frame = grab(tuple(region))
            if frame is None or frame.size == 0:
                raise ValueError("空画面")
            self._monitor_preview_frame = frame.copy()
            self._monitor_preview_region = list(region)
            from PIL import Image
            pil = to_ctk_image(frame)
            pil.thumbnail((420, 100), Image.LANCZOS)
            cimg = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
            self._set_preview_image(self.thumb_label, "_thumb_img", cimg)
        except Exception as exc:
            self._monitor_preview_frame = None
            self._monitor_preview_region = []
            self._clear_preview_image(
                self.thumb_label, "_thumb_img", "预览失败：%s" % exc)

    def _refresh_tpl_thumb(self):
        if not hasattr(self, "tpl_thumb_label"):
            return
        path = str(self._tpl_path or "")
        if not path:
            self._clear_preview_image(
                self.tpl_thumb_label, "_tpl_thumb_img", "未选择图标")
            return
        try:
            resolved = resolve_image_path(path, (ROOT, self.script_dir))
            img = load_image(Path(resolved))
            if img is None:
                raise ValueError("无法读取")
            from PIL import Image
            pil = to_ctk_image(img)
            pil.thumbnail((64, 46), Image.LANCZOS)
            cimg = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
            self._set_preview_image(self.tpl_thumb_label, "_tpl_thumb_img", cimg)
        except Exception:
            self._clear_preview_image(
                self.tpl_thumb_label, "_tpl_thumb_img", "图标读取失败")

    def _action_icon_preview(self):
        if self.monitor_match_source_var.get() == "文字匹配":
            return getattr(self, "_monitor_preview_frame", None)
        tpl = self._current_monitor_template()
        if tpl:
            img = load_image(Path(resolve_image_path(tpl, (ROOT, self.script_dir))))
            if img is not None:
                return img
        return getattr(self, "_monitor_preview_frame", None)

    def _current_monitor_template(self):
        tpl = str(self._tpl_path or "")
        try:
            shown = self.vars["template"].get()
        except Exception:
            shown = ""
        if shown and shown != "（未选择）" and Path(shown).name != Path(tpl).name:
            tpl = "icons/%s" % shown
        return tpl

    def _test_monitor_match(self):
        if getattr(self, "_match_test_running", False):
            return
        region = self._monitor_region()
        if not region:
            self._warn("请先框选监控区域")
            return

        def run_test(work, on_success, title):
            self._match_test_running = True
            try:
                self.match_test_button.configure(state="disabled", text="测试中…")
            except Exception:
                pass

            def restore():
                self._match_test_running = False
                try:
                    if self.winfo_exists():
                        self.match_test_button.configure(state="normal", text="匹配测试")
                except Exception:
                    pass

            def success(result):
                restore()
                on_success(result)

            def error(exc, _trace=""):
                restore()
                self._warn("%s失败：%s" % (title, exc))

            def timeout():
                restore()
                self._warn("%s超时。OCR 或图像匹配未在 65 秒内返回，已停止等待。" % title)

            BackgroundTask(self, work, success, error, timeout, timeout_ms=65000)

        if self.monitor_match_source_var.get() == "文字匹配":
            text_source = "input" if self.text_source_var.get() == "输入文本" else "clipboard"
            target = self.text_target_var.get()
            compare_key = TEXT_COMPARE_VALUES.get(self.text_compare_var.get(), "contains")
            if compare_key == "between":
                low = parse_number(self.text_range_min_var.get())
                high = parse_number(self.text_range_max_var.get())
                bounds = TEXT_RANGE_BOUNDS_VALUES.get(
                    self.text_range_bounds_var.get(), "both")
                if low is None or high is None:
                    self._warn("区间必须填写合法的最小值和最大值")
                    return
                if low > high:
                    self._warn("区间最小值不能大于最大值")
                    return
                if low == high and bounds in ("left_closed", "right_closed", "open"):
                    self._warn("当前边界下区间为空")
                    return
            else:
                if text_source == "input" and not target.strip():
                    self._warn("请输入要匹配的文字")
                    return
                if text_source == "input" and compare_key in SINGLE_NUMERIC_COMPARES and parse_number(target) is None:
                    self._warn("数字比较必须填写一个合法数值")
                    return
            rule = {
                "region": list(region), "match_source": "text",
                "text_source": text_source, "text_value": target,
                "text_compare": compare_key,
                "text_range_min": self.text_range_min_var.get(),
                "text_range_max": self.text_range_max_var.get(),
                "text_range_bounds": TEXT_RANGE_BOUNDS_VALUES.get(
                    self.text_range_bounds_var.get(), "both"),
                "ignore_case": bool(self.ignore_case_var.get()),
                "templates": [], "threshold": 0.85, "multiscale": False,
            }

            def work():
                frame = grab(tuple(region))
                if frame is None or frame.size == 0:
                    raise ValueError("抓到空画面")
                return match_rule(TemplateMatcher(), frame, region, rule)

            def done(res):
                if res.error:
                    self._warn(res.error)
                    return
                source_name = "输入文本" if text_source == "input" else "读取剪切板"
                lines = [
                    "结果：%s" % ("命中" if res.score >= 1.0 else "未命中"),
                    "比较值来源：%s" % source_name,
                    "比较方式：%s" % self.text_compare_var.get(),
                    "忽略大小写：%s" % ("是" if self.ignore_case_var.get() else "否"),
                    "目标文字：%s" % (target if text_source == "input" else "当前剪贴板"),
                    "OCR 文字：%s" % (res.ocr_text or "（未识别到文字）"),
                    "OCR 语言：%s" % (res.language or "未知"),
                    "耗时：%.1f ms" % res.elapsed_ms,
                ]
                messagebox.showinfo("监控图像/文字 · 文字匹配测试", "\n".join(lines), parent=self)

            run_test(work, done, "文字匹配测试")
            return

        tpl = self._current_monitor_template()
        if not tpl:
            self._warn("请先选择或圈选匹配图标")
            return
        template = resolve_image_path(tpl, (ROOT,))
        if not Path(template).is_file():
            self._warn("图标文件不存在：%s" % tpl)
            return
        try:
            threshold = max(0.05, min(0.999, float(self.vars["threshold"].get())))
        except Exception:
            self._warn("匹配阈值必须是数字")
            return
        multiscale = bool(self.multiscale_var.get())

        def work_image():
            frame = grab(tuple(region))
            if frame is None or frame.size == 0:
                raise ValueError("抓到空画面")
            started = time.perf_counter()
            res = TemplateMatcher().find(frame, template, threshold, multiscale)
            return res, (time.perf_counter() - started) * 1000.0

        def done_image(result):
            res, cost_ms = result
            matched = res.score >= threshold
            lines = [
                "结果：%s" % ("命中" if matched else "未命中"),
                "匹配度：%.3f" % res.score,
                "阈值：%.3f" % threshold,
                "位置：X=%d  Y=%d  宽=%d  高=%d" % (res.x, res.y, res.w, res.h),
                "耗时：%.1f ms" % cost_ms,
            ]
            messagebox.showinfo("监控图像/文字 · 匹配测试", "\n".join(lines), parent=self)

        run_test(work_image, done_image, "匹配测试")

    def _capture_monitor_template(self):
        region = self._monitor_region()
        if not region:
            self._warn("请先框选监控区域，再抓取图标")
            return
        frame = getattr(self, "_monitor_preview_frame", None)
        preview_region = list(getattr(self, "_monitor_preview_region", []) or [])
        if frame is None or preview_region != list(region):
            self._refresh_monitor_thumb()
            frame = getattr(self, "_monitor_preview_frame", None)
        if frame is None or frame.size == 0:
            self._warn("画面预览不可用，请先刷新监控区域预览")
            return
        import datetime
        name = "icon_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        def on_save(path, crop_rect=None):
            filename = Path(path).name
            self._tpl_path = "icons/%s" % filename
            self._template_rect = list(crop_rect or [])
            self._monitor_names = [p.name for p in sorted(ICONS_DIR.glob("*.png"))]

            def finish_selection():
                if not self.winfo_exists():
                    return
                if hasattr(self, "template_menu"):
                    self.template_menu.configure(values=["（未选择）"] + self._monitor_names)
                    self.template_menu.set(filename)
                self.vars["template"].set(filename)
                self._refresh_tpl_thumb()
                try:
                    self.template_menu.update_idletasks()
                    self.tpl_thumb_label.update_idletasks()
                except Exception:
                    pass
            self.after(30, finish_selection)

        IconCropDialog(self, frame, region, name, default_crop=None, on_save=on_save)

    def _on_template_pick(self, name):
        if name == "（未选择）":
            self._tpl_path = ""
        else:
            self._tpl_path = "icons/%s" % name
        self._template_rect = []
        self._refresh_tpl_thumb()

    def _browse_template(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(title="选择图标图片",
                                          filetypes=[("图片", "*.png;*.jpg;*.jpeg;*.bmp")])
        if path:
            self._tpl_path = path
            self.vars["template"].set(Path(path).name)
            self._template_rect = []
            self._refresh_tpl_thumb()

    def _build_group(self):
        n = len(self.event.get("rules") or [])
        self._hint("监控组用于在一个脚本步骤中配置多条图标规则、触发条件和规则关系。")
        if self.event:
            self._hint("当前共 %d 条规则。点击下方按钮编辑现有监控组。" % n)
        else:
            self._hint("新建监控组至少需要一条规则，点击下方按钮开始配置。")
        row = self._row()
        self._field_label(row, "规则配置")
        button_text = "+ 添加第一条规则" if n == 0 else "编辑监控组规则"
        self.group_button = ctk.CTkButton(
            row, text=button_text, width=160, height=30,
            fg_color=theme.ACCENT, text_color="#04121f",
            font=(theme.FONT, theme.fs(10), "bold"),
            command=self._open_group_editor)
        self.group_button.pack(side="left", padx=(4, 0))
        status = ("当前已配置 %d 条规则。" % n if n else
                  "尚未配置规则。至少添加一条规则后才能创建监控组。")
        self.group_status_label = label(
            self.body, status, 9, theme.OK if n else theme.MUTED,
            anchor="w", wraplength=560)
        self.group_status_label.pack(fill="x", padx=4, pady=(6, 0))

    def _open_group_editor(self):
        from .rules_window import NodeRulesWindow
        holder = {}
        initial = self._group_preview or (self.event if self.event else {})

        def applied(group):
            holder["group"] = group

        dlg = NodeRulesWindow(self, initial, on_apply=applied,
                              scheme_hint="编辑监控步骤" if self.event else "新建监控步骤")
        self.wait_window(dlg)
        if "group" not in holder:
            return
        self._group_preview = holder["group"]
        if self.event:
            updated = group_to_event(self._group_preview)
            updated["note"] = self.event.get("note", "")
            self.event = updated
        count = len(self._group_preview.get("rules") or [])
        self.group_button.configure(text="编辑监控组规则")
        suffix = "，点击「确定」创建监控组节点" if not initial or not self.event else ""
        self.group_status_label.configure(
            text="已配置 %d 条规则%s。" % (count, suffix),
            text_color=theme.OK if count else theme.WARN)

    def _build_script(self):
        names = [p.name for p in list_scripts()]
        cur = str(self.event.get("path", "") or "")
        row = self._row()
        self._field_label(row, "脚本")
        self.vars["path"] = tk.StringVar(value=Path(cur).name if cur else (names[0] if names else "（无脚本）"))
        ctk.CTkOptionMenu(row, variable=self.vars["path"], values=names or ["（无脚本）"],
                          width=260, height=30, fg_color=theme.CARD,
                          button_color=theme.LINE, dropdown_fg_color=theme.CARD2,
                          font=(theme.FONT, theme.fs(11))).pack(side="left")
        row = self._row()
        self._field_label(row, "执行方式")
        self._auto_vars["wait"] = tk.BooleanVar(value=bool(self.event.get("wait", True)))
        ctk.CTkSwitch(row, text="等待子脚本执行完再继续", variable=self._auto_vars["wait"],
                      font=(theme.FONT, theme.fs(11)), progress_color=theme.ACCENT).pack(side="left")
        self._hint("脚本节点会按当前脚本目录解析相对路径，可直接调用 scripts 里的其他脚本。")

    def _build_raw(self):
        self._hint("未识别的节点类型，直接编辑 JSON。保存时必须是一个对象。")
        self.text_box = ctk.CTkTextbox(self.body, height=300, fg_color=theme.CARD,
                                       border_color=theme.LINE, border_width=1,
                                       text_color=theme.TEXT,
                                       font=(theme.MONO, theme.fs(10)))
        self.text_box.pack(fill="both", expand=True, padx=4, pady=6)
        self.text_box.insert("1.0", json.dumps(self.event or {
            "type": "event", "event_type": "EM", "delay": 100,
            "action_type": "mouse left down", "action": [100, 100]},
            ensure_ascii=False, indent=2))

    def _hint(self, text: str, parent=None):
        label(parent or self.body, text, 9, theme.MUTED, anchor="w", justify="left",
              wraplength=560).pack(fill="x", padx=4, pady=(6, 0))

    # ------------------------------------------------------------ 提交
    def _warn(self, text: str):
        messagebox.showwarning("节点编辑", text, parent=self)

    def _num(self, key: str, default=0):
        try:
            return float(self.vars[key].get())
        except Exception:
            raise ValueError(key)

    def _confirm(self):
        kind = self.kind_var.get()
        try:
            delay = max(0.0, float(self.delay_var.get() or 0))
        except Exception:
            self._warn("延迟必须是数字（毫秒）")
            return
        note = self.note_var.get().strip()
        try:
            events = self._build_events(kind, delay)
        except ValueError as exc:
            self._warn(str(exc))
            return
        if events is None:
            return
        for ev in events:
            if note:
                ev["note"] = note
        self.result = events
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def _build_events(self, kind: str, delay: float) -> list[dict] | None:
        if kind == KIND_CLICK:
            button = dict((cn, en) for cn, en in BUTTONS)[self.vars["button"].get()]
            return build_mouse_click_events(
                button, self.vars["mode"].get(),
                int(self._num("x")), int(self._num("y")), delay,
                max(0, int(self._num("interval"))), max(1, int(self._num("hold"))))

        if kind == KIND_MOVE:
            x = int(self._num("x"))
            y = int(self._num("y"))
            return [{"type": "event", "event_type": "EM", "action_type": "mouse move",
                     "action": [x, y], "delay": delay}]

        if kind == KIND_WHEEL:
            direction = "up" if self.vars["direction"].get() == "上滚" else "down"
            x = int(self._num("x"))
            y = int(self._num("y"))
            return [{"type": "event", "event_type": "EM",
                     "action_type": "mouse wheel %s" % direction,
                     "action": [x, y], "delay": delay}]

        if kind == KIND_KEY:
            combo = (self._key_combo or "").strip()
            if not combo:
                self._warn("请先录制一个按键")
                return None
            mode = self.vars["mode"].get()
            hold = max(0, int(self._num("hold")))
            events = build_key_events(combo, mode, hold, delay)
            if not events:
                self._warn("按键格式无效：%s" % combo)
                return None
            return events

        if kind == KIND_TEXT:
            text = self.text_box.get("1.0", "end-1c")
            if not text:
                self._warn("请输入要输入的文本")
                return None
            return [{"type": "event", "event_type": "EX", "action_type": "input",
                     "action": text, "delay": delay}]

        if kind == KIND_OCR_CAPTURE:
            region = self._ocr_capture_region()
            if not region:
                self._warn("请先框选识别区域")
                return None
            trim = bool(self._auto_vars.get("ocr_trim", tk.BooleanVar(value=True)).get())
            preserve = bool(self._auto_vars.get("ocr_preserve_lines", tk.BooleanVar(value=True)).get())
            empty_label = self.vars.get("empty_policy")
            empty_value = empty_label.get() if empty_label is not None else "保持剪贴板不变"
            return [{
                "type": "ocr_capture", "delay": delay, "region": region,
                "trim": trim, "preserve_lines": preserve,
                "empty_policy": OCR_EMPTY_OPTIONS.get(empty_value, "keep"),
            }]

        if kind == KIND_WAIT:
            ms = int(self._num("ms"))
            if ms <= 0:
                self._warn("等待时长必须大于 0")
                return None
            return [{"type": "wait", "ms": ms, "delay": delay}]

        if kind == KIND_MONITOR:
            name = self.vars["name"].get().strip() or "监控1"
            text_mode = self.monitor_match_source_var.get() == "文字匹配"
            text_source = "input" if self.text_source_var.get() == "输入文本" else "clipboard"
            text_value = self.text_target_var.get()
            compare_key = TEXT_COMPARE_VALUES.get(self.text_compare_var.get(), "contains")
            if text_mode and compare_key == "between":
                low = parse_number(self.text_range_min_var.get())
                high = parse_number(self.text_range_max_var.get())
                bounds = TEXT_RANGE_BOUNDS_VALUES.get(
                    self.text_range_bounds_var.get(), "both")
                if low is None or high is None:
                    self._warn("区间必须填写合法的最小值和最大值")
                    return None
                if low > high:
                    self._warn("区间最小值不能大于最大值")
                    return None
                if low == high and bounds in ("left_closed", "right_closed", "open"):
                    self._warn("当前边界下区间为空")
                    return None
            elif text_mode and text_source == "input" and not text_value.strip():
                self._warn("输入文本模式必须填写目标文字")
                return None
            elif (text_mode and text_source == "input"
                  and compare_key in SINGLE_NUMERIC_COMPARES
                  and parse_number(text_value) is None):
                self._warn("数字比较必须填写一个合法数值")
                return None
            tpl = self._current_monitor_template()
            if not text_mode and not tpl:
                self._warn("请选择图标")
                return None
            region = []
            for k in ("rx", "ry", "rw", "rh"):
                region.append(int(self._num(k)))
            if region[2] <= 0 or region[3] <= 0:
                self._warn("监控区域的宽和高必须大于 0")
                return None
            try:
                thr = max(0.05, min(0.999, float(self._num("threshold"))))
            except Exception:
                thr = 0.85
            poll = max(300 if text_mode else 20, int(self._num("poll")))
            run_mode = "continuous" if self.run_mode_var.get() == "保持监控" else "once"
            timeout_mode = self.time_limit_mode_var.get()
            if timeout_mode == "不限时":
                timeout_ms = 0
            else:
                try:
                    timeout_ms = max(1, int(float(self.time_limit_var.get() or 8000)))
                except Exception:
                    timeout_ms = 8000
            on_hit = self.hit_actions.get() if hasattr(self, "hit_actions") else []
            on_miss = self.timeout_actions.get() if hasattr(self, "timeout_actions") else []
            group = {
                "type": "monitor_group", "schema": 2, "name": name, "delay": delay,
                "region": region, "capture_mode": "screen", "poll_ms": max(20, poll),
                "match_mode": "any", "max_actions_per_tick": 1,
                "step_timeout_ms": 3000,
                "exec_policy": {
                    "run_mode": run_mode, "timeout_ms": timeout_ms,
                    "on_timeout": "stop_script" if self.after_timeout_var.get() == "停止当前脚本" else "continue",
                },
                "timeout_actions": on_miss,
                "rules": [{
                    "id": "r1", "name": name, "enabled": True,
                    "templates": [] if text_mode else [tpl],
                    "template_rect": list(getattr(self, "_template_rect", [])), "roi": [],
                    "match_source": "text" if text_mode else "image",
                    "text_source": text_source,
                    "text_value": text_value,
                    "text_compare": compare_key,
                    "text_range_min": self.text_range_min_var.get(),
                    "text_range_max": self.text_range_max_var.get(),
                    "text_range_bounds": TEXT_RANGE_BOUNDS_VALUES.get(
                        self.text_range_bounds_var.get(), "both"),
                    "ignore_case": bool(self.ignore_case_var.get()),
                    "threshold": round(thr, 3),
                    "multiscale": bool(self.multiscale_var.get()), "priority": 50,
                    "cooldown_ms": 0, "present_ms": 0, "absent_ms": 0,
                    "fires_per_present": 1, "fires_per_absence": 1,
                    "miss_cooldown_ms": 0, "miss_actions": [],
                    "recheck": True, "actions": on_hit,
                }],
                "links": [],
            }
            return [group_to_event(group)]

        if kind == KIND_GROUP:
            group = self._group_preview
            if group:
                if not (group.get("rules") or []):
                    self._warn("监控组至少需要一条规则")
                    return None
                ev = group_to_event(group)
                ev["delay"] = delay
                return [ev]
            if not self.event or not (self.event.get("rules") or []):
                self._warn("请先点击「添加第一条规则」并完成规则配置")
                return None
            ev = dict(self.event)
            ev["delay"] = delay
            return [ev]

        if kind == KIND_SCRIPT:
            name = self.vars["path"].get()
            if not name or name == "（无脚本）":
                self._warn("请选择脚本")
                return None
            path = "scripts/%s" % name if (SCRIPTS_DIR / name).exists() else name
            return [{"type": "script", "path": path,
                     "wait": bool(self._auto_vars.get("wait", tk.BooleanVar(value=True)).get()),
                     "delay": delay}]

        raw = self.text_box.get("1.0", "end-1c").strip()
        try:
            obj = json.loads(raw)
        except Exception as exc:
            self._warn("JSON 解析失败：%s" % exc)
            return None
        if not isinstance(obj, dict):
            self._warn("JSON 顶层必须是对象 { }")
            return None
        obj.setdefault("delay", delay)
        return [obj]

    def _cancel(self):
        try:
            self.grab_release()
        except Exception:
            pass
        self.result = None
        self.destroy()
