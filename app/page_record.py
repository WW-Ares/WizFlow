"""录制 / 回放页。"""
from __future__ import annotations

import datetime
import copy
import json
import os
import shutil
import threading
import time
import tkinter as tk
from tkinter import ttk
from pathlib import Path
from tkinter import messagebox, simpledialog

import customtkinter as ctk

from config import LOGS_DIR, SCRIPTS_DIR
from . import theme
from core.hotkeys import parse_hotkey
from core.log import log
from core.clipboard import read_text as read_clipboard_text, write_text
from core.monitor_rules import group_to_event, match_rule, normalize_monitor_group
from core.script import ScriptDoc, describe_event, list_scripts, new_script_path
from .event_editor import EventEditorDialog
from .point_picker import PointPicker
from .click_effect import ClickEffectManager
from .widgets import (Card, Tooltip, bind_auto_tree_scrollbar,
                      bind_tree_cell_overflow, clear_tree_cell_data, entry,
                      insert_tree_row, label, native_label, refresh_tree_cell_text)


DRAFT_FILE = LOGS_DIR / "draft_autosave.json"


class RecordPageMixin:
    def _build_record_page(self):
        outer, page = self._new_page()
        self.pages["record"] = outer
        self._editing = False
        self._draft: list[dict] | None = None
        self._single_step_active = False
        self._single_step_event_type = ""
        self._single_step_status_message = ""
        self._click_effect_manager = None
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=1)
        loading = label(page, "正在加载录制回放页…", 10, theme.MUTED)
        loading.place(relx=0.5, rely=0.96, anchor="center")

        def finish():
            try:
                loading.destroy()
            except Exception:
                pass
            self._finish_page_build("record")

        def step_top():
            try:
                self._build_record_top_section(page)
            except Exception:
                from core.log import log
                log("录制页顶部构建失败", "ERROR")
            self.after(40, step_cards)

        def step_cards():
            try:
                self._build_record_cards_section(page)
            except Exception:
                from core.log import log
                log("录制页控制区构建失败", "ERROR")
            self.after(40, step_events)

        def step_events():
            try:
                self._build_record_events_section(page)
            except Exception:
                from core.log import log
                log("录制页事件区构建失败", "ERROR")
            finish()

        self.after(1, step_top)

    def _build_record_top_section(self, page):
        top = ctk.CTkFrame(page, fg_color=theme.CARD, corner_radius=12,
                           border_width=1, border_color=theme.LINE)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        inner = ctk.CTkFrame(top, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=10)
        native_label(inner, "当前脚本", 11).pack(side="left", padx=(0, 8))
        self.script_var = tk.StringVar(value="（未选择）")
        self.script_menu = ctk.CTkOptionMenu(inner, variable=self.script_var, values=["（未选择）"],
                                             width=250, height=32, fg_color=theme.CARD2,
                                             button_color=theme.LINE, button_hover_color=theme.ACCENT,
                                             dropdown_fg_color=theme.CARD2, font=(theme.FONT, theme.fs(11)),
                                             command=self._on_script_selected)
        self.script_menu.pack(side="left")
        self._btn(inner, "新建脚本", self._new_script, width=76).pack(side="left", padx=(10, 0))
        self._btn(inner, "保存脚本", self._save_any, width=76, color=theme.ACCENT,
                  text_color="#04121f").pack(side="left", padx=6)
        self.btn_script_edit = self._btn(inner, "编辑", self._show_script_edit_menu, width=56)
        self.btn_script_edit.pack(side="left", padx=4)
        self._btn(inner, "刷新", self._refresh_scripts, width=56).pack(side="left")
        self._btn(inner, "目录", self._open_scripts_dir, width=56).pack(side="left", padx=4)
        self.event_count_label = label(inner, "0 个事件", 10)
        self.event_count_label.pack(side="right")

    def _build_record_cards_section(self, page):
        cards = ctk.CTkFrame(page, fg_color="transparent")
        cards.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        cards.grid_columnconfigure(0, weight=1, uniform="cards")
        cards.grid_columnconfigure(1, weight=1, uniform="cards")

        rec = Card(cards, "录制", "全局键鼠钩子")
        rec.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.btn_record = ctk.CTkButton(rec.body, text="●  开始录制    F8", height=46,
                                        fg_color=theme.DANGER, hover_color="#dc2626",
                                        font=(theme.FONT, theme.fs(14), "bold"), command=self._toggle_record)
        self.btn_record.pack(fill="x")
        self.btn_record_stop = ctk.CTkButton(rec.body, text="停止录制", height=32,
                                             fg_color=theme.CARD2, hover_color=theme.LINE,
                                             font=(theme.FONT, theme.fs(11)), command=self._stop_record)
        self.btn_record_stop.pack(fill="x", pady=(8, 6))
        ctk.CTkButton(rec.body, text="坐标测量", height=30, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(10)),
                      command=self._measure_coordinate).pack(fill="x", pady=(0, 4))
        self.coord_result_label = label(rec.body, "最近坐标：未采集", 9, theme.MUTED)
        self.coord_result_label.pack(anchor="w", pady=(0, 6))

        self.traj_var = tk.BooleanVar(value=bool(self.cfg.get("record_trajectory", False)))
        ctk.CTkSwitch(rec.body, text="录制鼠标轨迹", variable=self.traj_var,
                      font=(theme.FONT, theme.fs(11)), progress_color=theme.ACCENT,
                      command=self._on_traj_change).pack(anchor="w")
        row = ctk.CTkFrame(rec.body, fg_color="transparent")
        row.pack(fill="x", pady=(6, 0))
        native_label(row, "轨迹采样间隔", 10).pack(side="left")
        self.traj_ms_var = tk.StringVar(value=str(self.cfg.get("trajectory_interval_ms", 16)))
        e = entry(row, width=62, textvariable=self.traj_ms_var)
        e.pack(side="left", padx=6)
        e.bind("<FocusOut>", lambda _e: self._on_traj_change())
        Tooltip(e, "录制鼠标轨迹的采样间隔，越小越密集")
        native_label(row, "ms（越小越密集）", 9).pack(side="left")

        play = Card(cards, "回放", "脚本执行 / 监控步骤")
        play.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        head = ctk.CTkFrame(play.body, fg_color="transparent")
        head.pack(fill="x")
        native_label(head, "循环次数", 10).pack(side="left")
        self.loop_var = tk.StringVar(value=str(self.cfg.get("loop_count", 1)))
        e_loop = entry(head, width=54, textvariable=self.loop_var)
        e_loop.pack(side="left", padx=(6, 14))
        Tooltip(e_loop, "循环次数：0=无限循环")
        native_label(head, "速度", 10).pack(side="left")
        self.speed_var = tk.StringVar(value="1x")
        self.speed_menu = ctk.CTkOptionMenu(head, variable=self.speed_var,
                                            values=["0.5x", "1x", "1.5x", "2x", "3x", "5x", "自定义"],
                                            width=86, height=28, fg_color=theme.CARD2,
                                            button_color=theme.LINE, font=(theme.MONO, theme.fs(10)),
                                            command=self._on_speed_change)
        self.speed_menu.pack(side="left", padx=6)
        Tooltip(self.speed_menu, "回放速度倍率；自定义可输入任意倍率")
        native_label(head, "0 = 无限循环", 9).pack(side="left", padx=(10, 0))

        toggle_row = ctk.CTkFrame(play.body, fg_color="transparent")
        toggle_row.pack(fill="x", pady=(8, 0))
        self.click_effect_var = tk.BooleanVar(
            value=bool(self.cfg.get("click_effect_playback", False)))
        sw_click = ctk.CTkSwitch(
            toggle_row, text="回放时显示点击动画",
            variable=self.click_effect_var, font=(theme.FONT, theme.fs(10)),
            progress_color=theme.ACCENT, command=self._toggle_click_effect)
        sw_click.pack(side="left")
        Tooltip(sw_click, "回放鼠标点击时在点击位置显示共享圆环动画")
        self.pause_rules_var = tk.BooleanVar(
            value=bool(self.cfg.get("pause_rules_on_play", True)))
        sw_pause = ctk.CTkSwitch(
            toggle_row, text="回放期间暂停后台常驻规则",
            variable=self.pause_rules_var, font=(theme.FONT, theme.fs(10)),
            progress_color=theme.ACCENT, command=self._toggle_pause_rules)
        sw_pause.pack(side="left", padx=(14, 0))
        Tooltip(sw_pause, "开启后脚本回放期间暂停后台常驻规则，避免双触发")

        btns = ctk.CTkFrame(play.body, fg_color="transparent")
        btns.pack(fill="x", pady=(8, 8))
        self.btn_play = ctk.CTkButton(btns, text="▶  启动    F6", height=40,
                                      fg_color=theme.OK, hover_color="#16a34a",
                                      text_color="#04121f", font=(theme.FONT, theme.fs(13), "bold"),
                                      command=self._toggle_play)
        self.btn_play.pack(side="left", fill="x", expand=True)
        self._btn(btns, "暂停", self._pause_play, width=64).pack(side="left", padx=6)
        self._btn(btns, "停止", self._stop_play, width=64, color=theme.DANGER,
                  text_color="white").pack(side="left")

        self.play_log = ctk.CTkTextbox(play.body, height=96, fg_color=theme.BG2,
                                       text_color=theme.MUTED, font=(theme.MONO, theme.fs(10)),
                                       corner_radius=8)
        self.play_log.pack(fill="both", expand=True, pady=(8, 0))
        self.play_log.insert("end", "等待启动…")
        self.play_log.configure(state="disabled")

    def _build_record_events_section(self, page):
        ev_card = Card(page, "事件列表", "默认只读 · 点「编辑事件」后修改需保存")
        ev_card.grid(row=2, column=0, sticky="nsew")
        bar = ctk.CTkFrame(ev_card.body, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        self.btn_edit_mode = self._btn(bar, "编辑事件", self._enter_edit, width=96,
                                       color=theme.ACCENT, text_color="#04121f")
        self.btn_edit_mode.pack(side="left")
        self.edit_bar = ctk.CTkFrame(bar, fg_color="transparent")
        self._btn(self.edit_bar, "＋ 新增节点", self._add_node, width=96,
                  color=theme.ACCENT, text_color="#04121f").pack(side="left")
        self._btn(self.edit_bar, "编辑", self._edit_event, width=56).pack(side="left", padx=5)
        self._btn(self.edit_bar, "删除", self._delete_events, width=56,
                  color=theme.DANGER, text_color="white").pack(side="left")
        self._btn(self.edit_bar, "复制", self._copy_events, width=56).pack(side="left", padx=5)
        self._btn(self.edit_bar, "上移", self._move_up, width=56).pack(side="left")
        self._btn(self.edit_bar, "下移", self._move_down, width=56).pack(side="left", padx=5)
        self._btn(self.edit_bar, "恢复更改", self._revert_edit, width=80).pack(side="left")
        self._btn(self.edit_bar, "单步测试", self._single_step_test, width=76,
                  color=theme.PURPLE, text_color="white").pack(side="left", padx=4)
        self.single_step_actual_var = tk.BooleanVar(value=False)
        ctk.CTkSwitch(self.edit_bar, text="实际执行", variable=self.single_step_actual_var,
                      font=(theme.FONT, theme.fs(9)), progress_color=theme.ACCENT).pack(
            side="left", padx=3)
        self._btn(self.edit_bar, "保存", self._save_edit, width=64, color=theme.OK,
                  text_color="#04121f").pack(side="left", padx=5)
        self._btn(self.edit_bar, "退出编辑", self._exit_edit, width=76).pack(side="left")
        self.single_step_label = label(ev_card.body, "选择节点后可单步测试", 9,
                                       theme.MUTED, anchor="w", wraplength=1050)
        self.single_step_label.pack(fill="x", pady=(0, 4))


        tables = ctk.CTkFrame(ev_card.body, fg_color=theme.BG2, corner_radius=8)
        tables.pack(fill="both", expand=True, pady=(2, 0))
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("WF.Treeview", background=theme.BG2, fieldbackground=theme.BG2,
                        foreground=theme.TEXT, rowheight=max(24, theme.fs(13)),
                        borderwidth=0, relief="flat", font=(theme.FONT, 10),
                        bordercolor=theme.BG2, lightcolor=theme.BG2, darkcolor=theme.BG2)
        style.configure("WF.Treeview.Heading", background=theme.CARD2, foreground=theme.MUTED,
                        relief="flat", font=(theme.FONT, 10, "bold"), padding=(6, 3),
                        bordercolor=theme.CARD2, lightcolor=theme.CARD2, darkcolor=theme.CARD2)
        style.map("WF.Treeview", background=[("selected", "#1d4ed8")],
                  foreground=[("selected", "#ffffff")])
        style.map("WF.Treeview.Heading", background=[("active", theme.LINE)])
        style.layout("WF.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        for base in ("Treeview", "Treeview.Heading"):
            try:
                style.configure(base, lightcolor=theme.BG2, darkcolor=theme.BG2,
                                bordercolor=theme.BG2, borderwidth=0, relief="flat")
            except Exception:
                pass
        style.configure("WF.Vertical.TScrollbar", background=theme.CARD2, troughcolor=theme.BG2,
                        bordercolor=theme.BG2, arrowcolor=theme.MUTED,
                        darkcolor=theme.CARD2, lightcolor=theme.CARD2, relief="flat",
                        borderwidth=0, arrowsize=12)
        style.map("WF.Vertical.TScrollbar", background=[("active", theme.LINE)])
        cols = ("idx", "delay", "kind", "action", "params", "note")
        heads = {"idx": "序号", "delay": "延迟(ms)", "kind": "类型",
                 "action": "动作", "params": "坐标 / 参数", "note": "备注"}
        widths = {"idx": 64, "delay": 84, "kind": 80, "action": 160, "params": 330, "note": 160}
        self._event_cols = cols
        self._event_col_mins = {c: 48 for c in cols}
        self._event_col_mins["note"] = 80
        self._event_base_widths = dict(widths)
        self._event_col_layout_width = 0
        self._event_drag = None
        self._event_drag_job = None
        self.event_tree = ttk.Treeview(tables, columns=cols, show="headings",
                                       style="WF.Treeview", selectmode="extended")
        for c in cols:
            self.event_tree.heading(c, text=heads[c])
            self.event_tree.column(c, width=widths[c], minwidth=self._event_col_mins[c],
                                   anchor="w", stretch=False)
        vs = ttk.Scrollbar(tables, orient="vertical", command=self.event_tree.yview,
                           style="WF.Vertical.TScrollbar")
        self.event_tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        bind_auto_tree_scrollbar(self.event_tree, vs)
        self.event_tree.bind("<Configure>", self._fit_event_columns, add="+")
        bind_tree_cell_overflow(self.event_tree)
        fixed_tag = "WizFlowEventFixed%d" % id(self.event_tree)
        tags = list(self.event_tree.bindtags())
        if fixed_tag not in tags:
            insert_at = tags.index("Treeview") if "Treeview" in tags else len(tags)
            tags.insert(insert_at, fixed_tag)
            self.event_tree.bindtags(tuple(tags))
        self.event_tree.bind_class(
            fixed_tag, "<ButtonPress-1>", self._on_event_column_press, add="+")
        self.event_tree.bind_class(
            fixed_tag, "<Motion>", self._on_event_column_motion, add="+")
        self.event_tree.bind_class(
            fixed_tag, "<B1-Motion>", self._on_event_column_drag, add="+")
        self.event_tree.bind_class(
            fixed_tag, "<ButtonRelease-1>", self._on_event_column_release, add="+")
        self.event_tree.tag_configure("even", background=theme.BG2)
        self.event_tree.tag_configure("odd", background="#111c30")
        self.event_tree.bind("<Double-1>", lambda _e: self._edit_event())
        self.event_tree.bind("<Delete>", lambda _e: self._delete_events())
        self.event_tree.bind("<Control-a>", self._select_all)
        self.event_tree.bind("<Control-A>", self._select_all)
        self.event_tree.bind("<<TreeviewSelect>>", lambda _e: self._update_hint())
        self.after(15000, self._autosave_tick)
        self.after(1400, self._maybe_restore_draft)
        self.after(80, self._refresh_hotkey_button_text)

    # ------------------------------------------------------------ 脚本
    def _refresh_scripts(self, select: Path | None = None):
        files = list_scripts()
        names = [p.name for p in files] or ["（未选择）"]
        self.script_menu.configure(values=names)
        target = select or self.script_path
        if target and target.name in names:
            self.script_var.set(target.name)
        elif self.script_var.get() not in names:
            self.script_var.set(names[0])
        self._script_files = {p.name: p for p in files}
        if hasattr(self, "_refresh_monitor_script_menu"):
            self._refresh_monitor_script_menu()

    def _on_script_selected(self, name: str):
        if name == "（未选择）":
            return
        if getattr(self, "_editing", False):
            if not messagebox.askyesno("切换脚本", "事件列表正在编辑，切换脚本会丢弃未保存的修改。是否继续？"):
                self.script_var.set(self.script_path.name if self.script_path else "（未选择）")
                return
            self._discard_edit()
        path = getattr(self, "_script_files", {}).get(name)
        if not path:
            return
        try:
            doc = ScriptDoc.load(path)
        except Exception as exc:
            self._toast("脚本加载失败: %s" % exc, "error")
            return
        self.script_path = path
        self.events = doc.events
        self._rebuild_events()
        self._warn_legacy_nodes(self.events, path)
        self._toast("已加载 %s（%d 个事件）" % (path.name, len(self.events)), "ok")
        self.cfg.set("last_script", str(path))
        self.cfg.save()

    def _load_last_script(self):
        last = self.cfg.get("last_script", "")
        if last and Path(last).exists():
            try:
                doc = ScriptDoc.load(last)
                self.script_path = Path(last)
                self.events = doc.events
                self._rebuild_events()
                self._warn_legacy_nodes(self.events, self.script_path)
                self._refresh_scripts(select=self.script_path)
            except Exception:
                pass

    def _new_script(self):
        if getattr(self, "_editing", False):
            if not messagebox.askyesno("新建脚本", "事件列表正在编辑，未保存的修改将丢弃。是否继续？"):
                return
            self._discard_edit()
        if self.recording:
            self._stop_record()
        if self.events and not self.script_path:
            if not messagebox.askyesno("新建脚本", "当前录制的脚本尚未保存，继续将丢弃。是否继续？"):
                return
        if self.script_path and self.events:
            self._save_script(silent=True)
        self.script_path = None
        self.events = []
        self._rebuild_events()
        self.script_var.set("（未选择）")
        self._toast("已新建空白脚本，按 F8 开始录制", "info")

    def _script_target_path(self, name: str) -> Path:
        name = str(name or "").strip()
        if not name:
            raise ValueError("脚本名称不能为空")
        if not name.lower().endswith(".json"):
            name += ".json"
        if name in (".json", "..json"):
            raise ValueError("脚本名称无效")
        if any(ch in name for ch in '<>:"/\\|?*') or name.endswith((".", " ")):
            raise ValueError("脚本名称包含 Windows 非法字符")
        root = SCRIPTS_DIR.resolve()
        target = (SCRIPTS_DIR / name).resolve()
        if target.parent != root:
            raise ValueError("脚本必须保存在 scripts 目录内")
        return target

    def _manageable_script(self) -> Path | None:
        if self.recording or self.player.running:
            self._toast("录制或回放期间不能管理脚本文件", "warn")
            return None
        if getattr(self, "_editing", False):
            self._toast("请先保存或退出编辑，再管理脚本文件", "warn")
            return None
        path = self.script_path
        if not path or not Path(path).is_file():
            self._toast("请先选择一个已保存的脚本", "warn")
            return None
        try:
            path = Path(path).resolve()
            path.relative_to(SCRIPTS_DIR.resolve())
        except Exception:
            self._toast("只能管理 scripts 目录内的脚本", "warn")
            return None
        return path

    def _open_script_file(self, path: Path):
        doc = ScriptDoc.load(path)
        self.script_path = Path(path)
        self.events = doc.events
        self._refresh_scripts(select=self.script_path)
        self._rebuild_events()
        self.cfg.set("last_script", str(self.script_path))
        self.cfg.save()

    def _show_script_edit_menu(self):
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label="复制", command=self._copy_script)
        menu.add_command(label="重命名", command=self._rename_script)
        menu.add_command(label="删除", command=self._delete_script)
        try:
            x = self.btn_script_edit.winfo_rootx()
            y = self.btn_script_edit.winfo_rooty() + self.btn_script_edit.winfo_height()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _copy_script(self):
        src = self._manageable_script()
        if src is None:
            return
        name = simpledialog.askstring("复制脚本", "新脚本名称：",
                                      initialvalue=src.stem + "_副本", parent=self)
        if name is None:
            return
        try:
            dst = self._script_target_path(name)
        except ValueError as exc:
            self._toast(str(exc), "warn")
            return
        if dst.exists():
            self._toast("目标脚本已存在：%s" % dst.name, "warn")
            return
        try:
            shutil.copy2(src, dst)
            self._open_script_file(dst)
        except Exception as exc:
            self._toast("复制脚本失败：%s" % exc, "error")
            return
        self._toast("已复制为 %s" % dst.name, "ok")

    def _rename_script(self):
        src = self._manageable_script()
        if src is None:
            return
        name = simpledialog.askstring("重命名脚本", "新脚本名称：",
                                      initialvalue=src.stem, parent=self)
        if name is None:
            return
        try:
            dst = self._script_target_path(name)
        except ValueError as exc:
            self._toast(str(exc), "warn")
            return
        if dst == src:
            return
        if dst.exists():
            self._toast("目标脚本已存在：%s" % dst.name, "warn")
            return
        try:
            src.rename(dst)
            if self.script_path and Path(self.script_path).resolve() == src:
                self.script_path = dst
            self._refresh_scripts(select=dst)
            self.cfg.set("last_script", str(dst))
            self.cfg.save()
        except Exception as exc:
            self._toast("重命名脚本失败：%s" % exc, "error")
            return
        self._toast("已重命名为 %s；其他脚本中的旧名称引用不会自动修改" % dst.name, "ok")

    def _delete_script(self):
        src = self._manageable_script()
        if src is None:
            return
        if not messagebox.askyesno(
                "删除脚本",
                "确定删除脚本「%s」？\n\n脚本会移动到 scripts/.trash，可从回收目录恢复。" % src.name,
                parent=self):
            return
        trash = SCRIPTS_DIR / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = trash / ("%s_%s%s" % (src.stem, stamp, src.suffix))
        try:
            shutil.move(str(src), str(dst))
            if self.script_path and Path(self.script_path).resolve() == src:
                self.script_path = None
                self.events = []
                self._rebuild_events()
            self._refresh_scripts()
            self.script_var.set("（未选择）")
            self.cfg.set("last_script", "")
            self.cfg.save()
        except Exception as exc:
            self._toast("删除脚本失败：%s" % exc, "error")
            return
        self._toast("已移动到回收目录：%s" % dst.name, "ok")

    def _save_any(self) -> bool:
        if getattr(self, "_editing", False):
            return self._save_edit()
        return self._save_script()

    def _save_script(self, silent: bool = False, allow_empty: bool = False) -> bool:
        if not self.events and not allow_empty:
            self._toast("没有可保存的事件", "warn")
            return False
        path = self.script_path or new_script_path()
        try:
            ScriptDoc(self.events, path).save()
        except Exception as exc:
            self._toast("保存失败: %s" % exc, "error")
            return False
        self.script_path = path
        self.cfg.set("last_script", str(path))
        self.cfg.save()
        self._refresh_scripts(select=path)
        if not silent:
            self._toast("已保存 %s" % path.name, "ok")
        return True

    def _delete_last_event(self):
        if self.events:
            self.events.pop()
            self._rebuild_events()

    def _clear_events(self):
        if not self._require_edit():
            return
        evs = self._current_events()
        if not evs:
            return
        if not messagebox.askyesno("清空", "确定清空当前脚本的全部事件？"):
            return
        evs.clear()
        self._rebuild_events()
        self._toast("已清空（未保存）", "warn")

    def _fit_event_columns(self, event=None):
        if not hasattr(self, "event_tree"):
            return
        if event is not None and getattr(event, "widget", None) is not self.event_tree:
            return
        try:
            width = int(getattr(event, "width", 0) or self.event_tree.winfo_width())
            width = max(1, width - 1)
            if width == getattr(self, "_event_col_layout_width", 0):
                return
            self._event_col_layout_width = width
            cols = self._event_cols
            mins = self._event_col_mins
            widths = dict(self._event_base_widths)
            note_width = width - sum(widths[c] for c in cols[:-1])
            if note_width < mins["note"]:
                deficit = mins["note"] - note_width
                for c in ("params", "action", "kind", "delay", "idx"):
                    cut = min(deficit, max(0, widths[c] - mins[c]))
                    widths[c] -= cut
                    deficit -= cut
                    if deficit <= 0:
                        break
                note_width = mins["note"]
            widths["note"] = max(mins["note"], note_width)
            widths["note"] += width - sum(widths.values())
            for c in cols:
                self.event_tree.column(c, width=max(mins[c], int(widths[c])))
            refresh_tree_cell_text(self.event_tree)
        except Exception:
            pass

    def _event_separator_column(self, x):
        if int(x) <= 3:
            return None
        total = 0
        best = None
        for idx, col in enumerate(self._event_cols):
            total += int(self.event_tree.column(col, "width"))
            distance = abs(int(x) - total)
            if best is None or distance < best[0]:
                best = (distance, idx)
            if distance <= 5:
                return idx
        return best[1] if best and best[0] <= 9 else None

    def _event_internal_separator(self, event):
        if self.event_tree.identify_region(event.x, event.y) != "separator":
            return None
        left_idx = self._event_separator_column(event.x)
        if left_idx is None or left_idx >= len(self._event_cols) - 1:
            return None
        return left_idx

    def _on_event_column_press(self, event):
        if getattr(event, "widget", None) is not self.event_tree:
            return None
        self._event_drag = None
        try:
            if self.event_tree.identify_region(event.x, event.y) != "separator":
                return None
            left_idx = self._event_internal_separator(event)
            if left_idx is None:
                self.event_tree.configure(cursor="")
                return "break"
            left_col = self._event_cols[left_idx]
            right_col = self._event_cols[left_idx + 1]
            widths = {c: int(self.event_tree.column(c, "width")) for c in self._event_cols}
            self._event_drag = {
                "left_col": left_col,
                "right_col": right_col,
                "start_x": int(event.x),
                "start_left": widths[left_col],
                "start_right": widths[right_col],
                "min_left": self._event_col_mins[left_col],
                "min_right": self._event_col_mins[right_col],
            }
            return "break"
        except Exception:
            self._event_drag = None
            return None

    def _on_event_column_motion(self, event):
        if getattr(event, "widget", None) is not self.event_tree:
            return None
        try:
            if self.event_tree.identify_region(event.x, event.y) != "separator":
                return None
            if self._event_internal_separator(event) is None:
                self.event_tree.configure(cursor="")
                return "break"
        except Exception:
            pass
        return None

    def _on_event_column_drag(self, event):
        drag = self._event_drag
        if not drag:
            return None
        try:
            delta = drag["start_x"] - int(event.x)
            max_right = drag["start_right"] + (drag["start_left"] - drag["min_left"])
            right_width = drag["start_right"] + delta
            right_width = max(drag["min_right"], min(max_right, right_width))
            left_width = drag["start_left"] + drag["start_right"] - right_width
            self.event_tree.column(drag["right_col"], width=right_width)
            self.event_tree.column(drag["left_col"], width=left_width)
            if self._event_drag_job is None:
                self._event_drag_job = self.after_idle(self._refresh_event_after_resize)
            return "break"
        except Exception:
            return "break"

    def _refresh_event_after_resize(self):
        self._event_drag_job = None
        refresh_tree_cell_text(self.event_tree)

    def _on_event_column_release(self, _event):
        if not self._event_drag:
            return None
        self._event_drag = None
        self._refresh_event_after_resize()
        return "break"

    def _rebuild_events(self):
        try:
            clear_tree_cell_data(self.event_tree)
            for item in self.event_tree.get_children():
                self.event_tree.delete(item)
        except Exception:
            pass
        for i, ev in enumerate(self._current_events()):
            self._insert_tree_row(i, ev)
        self._update_counts()

    def _insert_tree_row(self, idx: int, ev: dict):
        d = describe_event(ev)
        try:
            insert_tree_row(self.event_tree, "", "end", iid=str(idx), values=(
                "%04d" % (idx + 1), "%g" % d["delay"], d["kind"], d["action"],
                d["params"], d["note"]), tags=("odd" if idx % 2 else "even",))
        except Exception:
            pass

    def _current_events(self) -> list[dict]:
        if getattr(self, "_editing", False) and self._draft is not None:
            return self._draft
        return self.events

    def _add_event(self, ev: dict) -> bool:
        if getattr(self, "_editing", False):
            self._toast("编辑中不能录制，请先保存或退出编辑", "warn")
            return False
        self.events.append(ev)
        self._insert_tree_row(len(self.events) - 1, ev)
        self._update_counts()
        try:
            iid = str(len(self.events) - 1)
            self.event_tree.see(iid)
            self.event_tree.selection_set(iid)
        except Exception:
            pass
        return True

    def _selected(self) -> list[int]:
        try:
            return sorted(int(i) for i in self.event_tree.selection())
        except Exception:
            return []

    def _matching_mouse_up(self, events, idx):
        ev = events[idx] if 0 <= idx < len(events) else None
        if not isinstance(ev, dict) or str(ev.get("type", "")).lower() != "event":
            return None
        if str(ev.get("event_type", "")).upper() != "EM":
            return None
        at = str(ev.get("action_type", "")).lower().split()
        if len(at) < 3 or at[2] != "down" or "wheel" in at:
            return None
        button = at[1]
        if idx + 1 >= len(events):
            return None
        nxt = events[idx + 1]
        if not isinstance(nxt, dict) or str(nxt.get("type", "")).lower() != "event":
            return None
        nat = str(nxt.get("action_type", "")).lower().split()
        if (str(nxt.get("event_type", "")).upper() == "EM" and len(nat) >= 3
                and nat[1] == button and nat[2] == "up"):
            return idx + 1
        return None

    def _single_step_events(self, events, idx):
        ev = events[idx]
        typ = str(ev.get("type", "event")).lower()
        if typ == "monitor_group":
            return None, "monitor"
        if typ == "ocr_capture":
            return [copy.deepcopy(ev)], ""
        if typ != "event":
            return None, "该节点不支持直接单步测试"
        et = str(ev.get("event_type", "")).upper()
        at = str(ev.get("action_type", "")).lower()
        if et == "EM" and at.endswith("down") and "wheel" not in at:
            pair = self._matching_mouse_up(events, idx)
            if pair is None:
                return None, "鼠标按下事件缺少对应的抬起事件，不能实际执行"
            return [copy.deepcopy(ev), copy.deepcopy(events[pair])], ""
        if et == "EM" and at.endswith("up"):
            return None, "请选择对应的鼠标按下事件"
        if et == "EK" and at == "key down":
            pair = self._matching_key_up(events, idx)
            if pair is None:
                return None, "键盘按下事件缺少对应的抬起事件，不能实际执行"
            return [copy.deepcopy(ev), copy.deepcopy(events[pair])], ""
        if et == "EK" and at == "key up":
            return None, "请选择对应的键盘按下事件"
        return [copy.deepcopy(ev)], ""

    def _single_step_target(self, ev):
        if str(ev.get("event_type", "")).upper() != "EM":
            return None
        action = ev.get("action")
        if not isinstance(action, (list, tuple)) or len(action) < 2:
            return None
        try:
            return int(float(action[0])), int(float(action[1]))
        except Exception:
            return None

    def _queue_single_step_effect(self, x, y, button):
        if self._single_step_active:
            self.ui_queue.put(("click_effect", int(x), int(y), str(button), "single"))

    def _queue_playback_effect(self, x, y, button):
        if not self._single_step_active:
            self.ui_queue.put(("click_effect", int(x), int(y), str(button), "playback"))

    def _show_click_effect(self, x, y, button="left", mode="single"):
        try:
            if self._click_effect_manager is None:
                self._click_effect_manager = ClickEffectManager(self)
            if mode == "target":
                self._click_effect_manager.show_target(x, y)
            else:
                self._click_effect_manager.show_click(
                    x, y, button, show_label=(mode == "single"))
        except Exception:
            pass

    def _reset_single_step(self):
        self._single_step_active = False
        self._single_step_event_type = ""
        self._single_step_status_message = ""
        try:
            self.player.on_mouse_effect = None
        except Exception:
            pass

    @staticmethod
    def _compact_status_text(text, limit=100):
        value = " / ".join(part.strip() for part in str(text or "").splitlines() if part.strip())
        if not value:
            return ""
        return value if len(value) <= limit else value[:max(1, limit - 1)] + "…"

    @staticmethod
    def _single_step_hold_ms(test_events):
        if len(test_events or []) < 2:
            return 0
        try:
            up = test_events[1]
            if str(up.get("action_type", "")).lower().endswith(" up"):
                return max(0, int(float(up.get("delay", 0) or 0)))
        except Exception:
            pass
        return 0

    @staticmethod
    def _single_step_result_message(ev, test_events):
        typ = str(ev.get("type", "event")).lower()
        if typ == "ocr_capture":
            return ""
        if typ != "event":
            return ""
        desc = describe_event(ev)
        et = str(ev.get("event_type", "")).upper()
        at = str(ev.get("action_type", "")).lower()
        params = str(desc.get("params", "") or "")
        hold = RecordPageMixin._single_step_hold_ms(test_events)
        if et == "EM":
            parts = at.split()
            if "wheel" in parts:
                return "鼠标滚轮 %s" % params
            if "move" in parts:
                return "鼠标移动 %s" % params
            button = {"left": "左键", "right": "右键", "middle": "中键",
                      "x1": "侧键1", "x2": "侧键2"}.get(
                          parts[1] if len(parts) > 1 else "left", "左键")
            if hold > 0:
                return "鼠标长按 %s %s，按住 %dms" % (button, params, hold)
            return "鼠标点击 %s %s" % (button, params)
        if et == "EK":
            key = params or "未知按键"
            if hold > 100:
                return "键盘长按 %s，按住 %dms" % (key, hold)
            return "键盘按键 %s" % key
        if et == "EX":
            return "文本输入完成"
        return ""

    def _show_ocr_single_step_status(self):
        data = dict(getattr(self.player, "last_ocr_capture", {}) or {})
        error = str(data.get("error", "") or "")
        ocr_text = str(data.get("ocr_text", "") or "")
        policy = str(data.get("policy", "keep") or "keep").lower()
        clipboard_text = data.get("clipboard_text")
        if error:
            result = "失败：%s" % error
            level = "error"
        elif data.get("copied"):
            if policy == "clear":
                result = "未识别到文字，已清空剪贴板"
            else:
                result = "已复制 %d 个字符" % len(ocr_text)
            level = "ok"
        elif policy == "stop":
            result = "未识别到文字，脚本已停止"
            level = "warn"
        elif policy == "keep":
            result = "未识别到文字，剪贴板保持不变"
            level = "warn"
        else:
            result = "未复制"
            level = "warn"
        ocr_show = self._compact_status_text(ocr_text, 90) or "（未识别到文字）"
        if clipboard_text is None:
            clipboard_show = "（未读取）"
        elif str(clipboard_text) == "":
            clipboard_show = "（空）"
        else:
            clipboard_show = self._compact_status_text(clipboard_text, 120)
        self._toast("文字获取单步完成｜复制结果：%s｜OCR：%s" % (result, ocr_show), level)
        self._append_play_log("文字获取单步结果：%s\nOCR内容：\n%s\n剪贴板内容：\n%s" % (
            result, ocr_text or "（未识别到文字）", clipboard_show))

    def _single_step_test(self):
        if self.recording:
            self._toast("录制期间不能单步测试", "warn")
            return
        if self.player.running:
            self._toast("回放或测试运行中，请先停止", "warn")
            return
        sel = self._selected()
        if len(sel) != 1:
            self._toast("请选择一个节点进行单步测试", "warn")
            return
        idx = sel[0]
        events = self._current_events()
        if not (0 <= idx < len(events)):
            return
        ev = events[idx]
        if str(ev.get("type", "")).lower() == "monitor_group":
            self._test_monitor_event(ev)
            return
        test_events, error = self._single_step_events(events, idx)
        if error:
            self._toast(error, "warn")
            return
        desc = describe_event(ev)
        preview = "第 %04d 步 · %s · %s · %s" % (
            idx + 1, desc.get("kind", ""), desc.get("action", ""), desc.get("params", ""))
        try:
            self.single_step_label.configure(text=preview, text_color=theme.TEXT)
        except Exception:
            pass
        target = self._single_step_target(ev)
        at = str(ev.get("action_type", "")).lower().split()
        button = at[1] if len(at) > 1 else "left"
        if not self.single_step_actual_var.get():
            if target:
                self._show_click_effect(target[0], target[1], button, "target")
            if str(ev.get("type", "")).lower() == "ocr_capture":
                self._toast("文字获取预览：开启「实际执行」后才会 OCR 并写入剪贴板", "warn")
            else:
                self._toast("单步预览：" + preview, "info")
            return
        self._single_step_active = True
        self._single_step_event_type = str(ev.get("type", "")).lower()
        self._single_step_status_message = self._single_step_result_message(ev, test_events)
        self.player.last_ocr_capture = {}
        self.player.on_mouse_effect = self._queue_single_step_effect
        script_dir = self.script_path.parent if self.script_path else SCRIPTS_DIR
        self.player.current_script = self.script_path
        if not self.player.start(test_events, 1, 1.0, script_dir=script_dir):
            self._reset_single_step()
            self._toast("单步测试启动失败", "warn")
            return
        self._append_play_log("单步测试：" + preview)

    def _test_monitor_event(self, ev):
        from core.capture import make_source
        group = normalize_monitor_group(copy.deepcopy(ev), scope="node")
        region = group.get("region") or []
        if len(region) < 4 or int(region[2]) <= 0 or int(region[3]) <= 0:
            self._toast("监控区域无效，无法测试", "warn")
            return
        source = None
        try:
            source = make_source(group)
            frame = source.grab(region)
            clipboard = read_clipboard_text()
            lines = []
            any_hit = False
            for rule in group.get("rules") or []:
                if not rule.get("enabled", True):
                    continue
                res = match_rule(self.matcher, frame, region, rule, clipboard_text=clipboard)
                text_rule = str(rule.get("match_source", "image")).lower() == "text"
                threshold = 1.0 if text_rule else float(rule.get("threshold", 0.85) or 0.85)
                hit = not res.error and float(res.score) >= threshold
                any_hit = any_hit or hit
                name = str(rule.get("name", "规则"))
                if res.error:
                    lines.append("%s：错误 %s" % (name, res.error))
                    continue
                extra = ""
                if text_rule and res.ocr_text:
                    extra = "  文字=%s" % res.ocr_text
                lines.append("%s：%s  分数 %.3f / %.3f  位置 X=%d Y=%d%s" % (
                    name, "命中" if hit else "未命中", res.score, threshold,
                    res.x, res.y, extra))
            if not lines:
                lines.append("没有启用的规则")
            text = "单步匹配结果：%s\n\n%s" % (
                "命中" if any_hit else "未命中", "\n".join(lines))
            try:
                self.single_step_label.configure(
                    text="监控单步测试：%s" % ("命中" if any_hit else "未命中"),
                    text_color=theme.OK if any_hit else theme.WARN)
            except Exception:
                pass
            messagebox.showinfo("监控单步测试", text, parent=self)
        except Exception as exc:
            messagebox.showwarning("监控单步测试", "匹配失败：%s" % exc, parent=self)
        finally:
            try:
                if source is not None:
                    source.close()
            except Exception:
                pass

    def _select_all(self, _e=None):
        try:
            self.event_tree.selection_set(self.event_tree.get_children())
        except Exception:
            pass
        return "break"

    def _update_hint(self):
        return

    def _update_counts(self):
        n = len(self._current_events())
        suffix = "（未保存）" if getattr(self, "_editing", False) else ""
        self.event_count_label.configure(text="%d 个事件%s" % (n, suffix))
        self.count_label.configure(text="事件 %d%s" % (n, suffix))
        self._update_hint()

    def _warn_legacy_nodes(self, events, path=None):
        if not any(isinstance(ev, dict) and str(ev.get("type", "")).lower() == "monitor"
                   for ev in (events or [])):
            return
        key = str(Path(path).resolve()) if path else ""
        seen = getattr(self, "_legacy_warned", None)
        if seen is None:
            seen = set()
            self._legacy_warned = seen
        if key in seen:
            return
        seen.add(key)
        messagebox.showwarning(
            "不支持的旧监控节点",
            "当前脚本包含旧版 type=monitor 监控节点。\n"
            "本版本不会执行这些节点，请在事件列表中删除或重新创建监控步骤。",
            parent=self)

    def _node_dialog(self, ev=None, key_pair=False):
        sdir = self.script_path.parent if self.script_path else SCRIPTS_DIR
        dlg = EventEditorDialog(self, ev, script_dir=sdir, key_pair=key_pair)
        self.wait_window(dlg)
        return dlg.result

    # ------------------------------------------------------------ 编辑模式
    def _enter_edit(self):
        if getattr(self, "_editing", False):
            return
        if self.recording:
            self._stop_record()
        self._draft = copy.deepcopy(self.events)
        self._editing = True
        self.btn_edit_mode.pack_forget()
        self.edit_bar.pack(side="left", padx=(6, 0))
        self._rebuild_events()
        self._toast("已进入编辑模式：修改只在点「保存」后生效", "info")

    def _leave_edit_ui(self):
        try:
            self.edit_bar.pack_forget()
            self.btn_edit_mode.pack(side="left")
        except Exception:
            pass

    def _require_edit(self) -> bool:
        if not getattr(self, "_editing", False):
            self._toast("请先点「编辑事件」再修改", "warn")
            return False
        return True

    def _save_edit(self, silent: bool = False) -> bool:
        if not getattr(self, "_editing", False):
            if not silent:
                self._toast("当前不在编辑模式", "warn")
            return False
        old = self.events
        self.events = copy.deepcopy(self._draft or [])
        if not self._save_script(silent=True, allow_empty=True):
            self.events = old
            return False
        self._editing = False
        self._draft = None
        self._leave_edit_ui()
        self._rebuild_events()
        self._clear_draft_file()
        if not silent:
            self._toast("已保存 %d 个事件" % len(self.events), "ok")
        return True

    def _revert_edit(self):
        if not self._require_edit():
            return
        self._draft = copy.deepcopy(self.events)
        self._rebuild_events()
        self._toast("已恢复到最后一次保存的内容", "ok")

    def _discard_edit(self):
        self._editing = False
        self._draft = None
        self._leave_edit_ui()
        self._rebuild_events()
        self._clear_draft_file()

    def _clear_draft_file(self):
        try:
            DRAFT_FILE.unlink()
        except Exception:
            pass

    def _autosave_tick(self):
        try:
            if getattr(self, "_editing", False) and self._draft is not None:
                payload = {
                    "script": str(self.script_path or ""),
                    "events": self._draft,
                    "saved_at": time.time(),
                }
                tmp = DRAFT_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                               encoding="utf-8")
                os.replace(tmp, DRAFT_FILE)
        except Exception as exc:
            log("草稿自动保存失败: %s" % exc, "WARN")
        self.after(15000, self._autosave_tick)

    def _maybe_restore_draft(self):
        try:
            if not DRAFT_FILE.exists():
                return
            payload = json.loads(DRAFT_FILE.read_text(encoding="utf-8"))
            events = payload.get("events") or []
            if not isinstance(events, list) or not events:
                self._clear_draft_file()
                return
            stamp = datetime.datetime.fromtimestamp(float(payload.get("saved_at", 0)))
            if not messagebox.askyesno(
                    "恢复编辑草稿",
                    "检测到 %s 的未保存编辑草稿（%d 个事件）。\n是否恢复并继续编辑？"
                    % (stamp.strftime("%m-%d %H:%M"), len(events))):
                self._clear_draft_file()
                return
            script = str(payload.get("script", "") or "")
            if script and Path(script).exists():
                try:
                    doc = ScriptDoc.load(Path(script))
                    self.script_path = Path(script)
                    self.events = doc.events
                    self._refresh_scripts(select=self.script_path)
                except Exception:
                    pass
            self._draft = copy.deepcopy(events)
            self._editing = True
            self.btn_edit_mode.pack_forget()
            self.edit_bar.pack(side="left", padx=(6, 0))
            self._rebuild_events()
            self._toast("已恢复编辑草稿（未保存）", "ok")
        except Exception as exc:
            log("恢复草稿失败: %s" % exc, "WARN")

    def _exit_edit(self):
        if not self._require_edit():
            return
        if not messagebox.askyesno("退出编辑", "未保存的修改将全部丢弃，确定退出编辑？"):
            return
        self._discard_edit()
        self._toast("已退出编辑，未保存的修改已丢弃", "info")

    def _add_node(self):
        if not self._require_edit():
            return
        events = self._node_dialog(None)
        if not events:
            return
        evs = self._current_events()
        pos = self._selected()
        at = (pos[-1] + 1) if pos else len(evs)
        evs[at:at] = events
        self._rebuild_events()
        self._select_range(at, at + len(events) - 1)
        self._toast("已新增 %d 个节点（未保存）" % len(events), "ok")

    def _select_range(self, a: int, b: int):
        try:
            kids = self.event_tree.get_children()
            for i in range(max(0, a), min(b, len(kids) - 1) + 1):
                self.event_tree.selection_add(kids[i])
            self.event_tree.see(kids[min(b, len(kids) - 1)])
        except Exception:
            pass

    def _key_event_signature(self, ev):
        if not isinstance(ev, dict) or str(ev.get("type", "")).lower() != "event":
            return None
        if str(ev.get("event_type", "")).upper() != "EK":
            return None
        at = str(ev.get("action_type", "")).lower()
        if at not in ("key down", "key up"):
            return None
        action = ev.get("action")
        if not isinstance(action, (list, tuple)) or len(action) < 2:
            return None
        try:
            return at, int(action[0]), bool(action[2]) if len(action) > 2 else False
        except Exception:
            return None

    def _matching_key_up(self, events, idx):
        down = self._key_event_signature(events[idx])
        if not down or down[0] != "key down" or idx + 1 >= len(events):
            return None
        up = self._key_event_signature(events[idx + 1])
        if up and up[0] == "key up" and down[1:] == up[1:]:
            return idx + 1
        return None

    def _edit_event(self):
        if not self._require_edit():
            return
        sel = self._selected()
        if not sel:
            self._toast("请先选中一个节点", "warn")
            return
        if len(sel) > 1:
            self._toast("一次只能编辑一个节点（可批量删除、复制、移动）", "warn")
            return
        i = sel[0]
        evs = self._current_events()
        ev = evs[i]
        typ = str(ev.get("type", "")).lower()
        if typ == "monitor_group":
            node_group = normalize_monitor_group(copy.deepcopy(ev), scope="node")

            def save_group(new):
                updated = group_to_event(new)
                updated["delay"] = float(ev.get("delay", 0) or 0)
                if ev.get("note"):
                    updated["note"] = ev["note"]
                for key in ("scheme_id", "scheme_name", "source"):
                    if ev.get(key):
                        updated[key] = ev[key]
                evs[i] = updated
                self._rebuild_events()
                self._select_range(i, i)
                self._toast("监控步骤已更新（未保存）", "ok")

            if hasattr(self, "_open_rules_window"):
                try:
                    self._open_rules_window(group=node_group, on_save=save_group)
                except Exception as exc:
                    self._toast("监控步骤编辑失败：%s" % exc, "error")
            return
        if typ == "monitor":
            events = self._node_dialog(ev)
            if not events:
                return
            evs[i:i + 1] = events
            self._rebuild_events()
            self._select_range(i, i + len(events) - 1)
            self._toast("监控步骤已更新（未保存）", "ok")
            return
        pair_up = self._matching_key_up(evs, i)
        if pair_up is not None:
            edit_ev = copy.deepcopy(ev)
            edit_ev["_key_pair"] = True
            edit_ev["_key_hold_ms"] = float(evs[pair_up].get("delay", 0) or 0)
            events = self._node_dialog(edit_ev, key_pair=True)
            if not events:
                return
            evs[i:pair_up + 1] = events
        else:
            events = self._node_dialog(ev)
            if not events:
                return
            evs[i:i + 1] = events
        self._rebuild_events()
        self._select_range(i, i + len(events) - 1)
        self._toast("节点已更新（未保存）", "ok")

    def _delete_events(self):
        if not self._require_edit():
            return
        sel = self._selected()
        if not sel:
            self._toast("请先选中要删除的节点", "warn")
            return
        if not messagebox.askyesno("删除节点", "确定删除选中的 %d 个节点？" % len(sel)):
            return
        evs = self._current_events()
        for i in reversed(sel):
            del evs[i]
        self._rebuild_events()
        self._toast("已删除 %d 个节点（未保存）" % len(sel), "ok")

    def _copy_events(self):
        if not self._require_edit():
            return
        sel = self._selected()
        if not sel:
            self._toast("请先选中要复制的节点", "warn")
            return
        evs = self._current_events()
        items = [copy.deepcopy(evs[i]) for i in sel]
        at = sel[-1] + 1
        evs[at:at] = items
        self._rebuild_events()
        self._select_range(at, at + len(items) - 1)
        self._toast("已复制 %d 个节点（未保存）" % len(items), "ok")

    def _move_up(self):
        if not self._require_edit():
            return
        sel = self._selected()
        evs = self._current_events()
        if not sel or sel[0] == 0:
            return
        for i in sel:
            evs[i - 1], evs[i] = evs[i], evs[i - 1]
        self._rebuild_events()
        self._select_range(sel[0] - 1, sel[-1] - 1)

    def _move_down(self):
        if not self._require_edit():
            return
        sel = self._selected()
        evs = self._current_events()
        if not sel or sel[-1] >= len(evs) - 1:
            return
        for i in reversed(sel):
            evs[i + 1], evs[i] = evs[i], evs[i + 1]
        self._rebuild_events()
        self._select_range(sel[0] + 1, sel[-1] + 1)

    # ------------------------------------------------------------ 录制
    def _on_traj_change(self):
        on = bool(self.traj_var.get())
        self.cfg.set("record_trajectory", on)
        try:
            ms = max(1, int(float(self.traj_ms_var.get())))
            self.cfg.set("trajectory_interval_ms", ms)
            self.traj_ms_var.set(str(ms))
        except Exception:
            ms = 16
        self.cfg.save()
        # 录制中切换也立即生效
        self.recorder.record_trajectory = on
        self.recorder.move_interval_ms = ms

    def _toggle_record(self):
        if self.recording:
            self._stop_record()
        else:
            self._start_record()

    def _start_record(self):
        if getattr(self, "_editing", False):
            self._toast("请先保存或退出编辑，再开始录制", "warn")
            return
        if self.player.running:
            self.player.stop()
        if self.events and self.script_path:
            self._save_script(silent=True)
        if self.events and not self.script_path:
            if not messagebox.askyesno("开始录制", "当前脚本未保存，开始录制会清空。是否继续？"):
                return
        self.events = []
        self.script_path = None
        self._rebuild_events()
        self.script_var.set("（未选择）")
        self._on_traj_change()
        try:
            interval = max(1, int(float(self.traj_ms_var.get())))
        except Exception:
            interval = 16

        ignore = set()
        for key in ("start_pause", "stop", "record"):
            parsed = parse_hotkey(str(self.cfg.get("hotkeys.%s" % key, "")))
            if parsed:
                ignore.add(parsed[1])
        self.recorder.ignore_vks = ignore
        try:
            self.recorder.start(bool(self.traj_var.get()), interval)
        except Exception as exc:
            self._toast("录制启动失败: %s" % exc, "error")
            return
        self.recording = True
        self._rec_started = time.time()
        self.btn_record.configure(fg_color="#7f1d1d")
        self._refresh_hotkey_button_text()
        self._set_header("录制中", theme.DANGER)
        self._toast("录制已开始，按 F8 或点击按钮结束", "ok")

    def _measure_coordinate(self):
        if self.recording or self.player.running:
            self._toast("录制或回放期间不能进行坐标测量", "warn")
            return
        PointPicker(self, on_pick=self._coordinate_picked)

    def _coordinate_picked(self, x, y):
        text = "%d,%d" % (int(x), int(y))
        copied = write_text(text)
        try:
            self.coord_result_label.configure(text="最近坐标：X=%d  Y=%d" % (int(x), int(y)))
        except Exception:
            pass
        self._toast("坐标 X=%d Y=%d%s" % (int(x), int(y), "，已复制" if copied else ""), "ok")

    def _stop_record(self):
        if not self.recording:
            return
        self.recorder.stop()
        self.recording = False
        self.btn_record.configure(fg_color=theme.DANGER)
        self._refresh_hotkey_button_text()
        self._set_header("空闲", theme.OK)
        if self.events:
            path = new_script_path()
            self.script_path = path
            self._save_script(silent=True)
            self._toast("录制完成，已保存 %s" % path.name, "ok")
        else:
            self._toast("录制结束，没有捕获到事件", "warn")

    # ------------------------------------------------------------ 回放
    def _on_speed_change(self, value):
        if value != "自定义":
            return
        v = simpledialog.askfloat("自定义速度", "输入速度倍数（0.1 - 10）",
                                  parent=self, minvalue=0.1, maxvalue=10.0, initialvalue=2.5)
        if v is None:
            self.speed_var.set("1x")
            return
        text = "%gx" % float(v)
        values = list(self.speed_menu.cget("values"))
        if text not in values:
            values.insert(-1, text)
            self.speed_menu.configure(values=values)
        self.speed_var.set(text)

    def _speed(self) -> float:
        try:
            return float(self.speed_var.get().lower().rstrip("x"))
        except Exception:
            return 1.0

    def _toggle_click_effect(self):
        enabled = bool(self.click_effect_var.get())
        self.cfg.set("click_effect_playback", enabled)
        self.cfg.save()
        if self.player.running and not self._single_step_active:
            self.player.on_mouse_effect = self._queue_playback_effect if enabled else None

    def _toggle_pause_rules(self):
        self.cfg.set("pause_rules_on_play", bool(self.pause_rules_var.get()))
        self.cfg.save()
        self._sync_rule_engine_pause()

    def _toggle_play(self):
        if self.player.running:
            self._pause_play()
            return
        if not self.events:
            self._toast("当前脚本没有事件", "warn")
            return
        if self.recording:
            self._stop_record()
        try:
            loops = max(0, int(float(self.loop_var.get())))
        except Exception:
            loops = 1
        speed = self._speed()
        self.cfg.set("loop_count", loops)
        self.cfg.save()
        script_dir = self.script_path.parent if self.script_path else SCRIPTS_DIR
        self.player.current_script = self.script_path
        self.player.on_mouse_effect = (
            self._queue_playback_effect if self.click_effect_var.get() else None)
        if self.player.start(self.events, loops, speed, script_dir=script_dir):
            self._sync_rule_engine_pause()
            self._refresh_hotkey_button_text()
            self._set_header("回放中", theme.ACCENT)
            self._append_play_log("启动：%d 个事件，循环 %s，速度 %.2fx"
                                  % (len(self.events), loops or "∞", speed))
            self._toast("脚本开始运行", "ok")

    def _pause_play(self, rule: bool = False):
        if not self.player.running:
            return
        if self.player.paused:
            self.player.resume("manual")
            if self.player.paused:
                self._set_header("已暂停", theme.WARN)
                self._append_play_log("仍有规则暂停")
            else:
                self._set_header("回放中", theme.ACCENT)
                self._append_play_log("继续运行")
        else:
            self.player.pause("manual")
            self._set_header("已暂停", theme.WARN)
            self._append_play_log("已暂停")

    def _resume_play(self):
        if not self.player.running:
            return
        self.player.resume("manual")
        if self.player.paused:
            self._set_header("已暂停", theme.WARN)
            self._append_play_log("仍有规则暂停")
        else:
            self._set_header("回放中", theme.ACCENT)
            self._append_play_log("继续运行")

    def _pause_for_rule(self, reason: str):
        if not self.player.running:
            return False
        was_paused = self.player.paused
        self.player.pause(reason)
        if not was_paused:
            self._set_header("已暂停", theme.WARN)
            self._append_play_log("已暂停（规则）")
        return True

    def _resume_for_rule(self, reason: str):
        if not self.player.running:
            return False
        self.player.resume(reason)
        if not self.player.paused:
            self._set_header("回放中", theme.ACCENT)
            self._append_play_log("继续运行（规则）")
        return True

    def start_script_by_path(self, path: Path, source: str = "规则") -> bool:
        """按路径启动脚本；若已有脚本运行，在后台线程完成切换。"""
        if getattr(self, "_editing", False):
            self._toast("%s：编辑模式下不切换脚本" % source, "warn")
            return False
        if getattr(self, "recording", False):
            self._toast("%s：录制中不切换脚本" % source, "warn")
            return False
        try:
            doc = ScriptDoc.load(path)
        except Exception as exc:
            self._toast("%s脚本加载失败：%s" % (source, exc), "error")
            return False
        if self.player.running:
            self._toast("%s：正在切换脚本…" % source, "info")

            def worker():
                self.player.stop()
                self.player.wait_stopped(3.0)
                self.ui_queue.put(("autostart_script", Path(path), source, list(doc.events)))
            threading.Thread(target=worker, name="wizflow-script-switch", daemon=True).start()
            return True
        return self._start_script_loaded(Path(path), list(doc.events), source)

    def _start_script_loaded(self, path: Path, events: list[dict], source: str) -> bool:
        self.script_path = path
        self.events = list(events)
        self.player.current_script = path
        self._rebuild_events()
        self._warn_legacy_nodes(self.events, path)
        self._refresh_scripts(select=path)
        try:
            loops = max(0, int(float(self.cfg.get("loop_count", 1) or 1)))
        except Exception:
            loops = 1
        try:
            speed = float(self.cfg.get("speed", 1.0) or 1.0)
        except Exception:
            speed = 1.0
        if not self.player.start(self.events, loops, speed, script_dir=path.parent):
            self._toast("%s：脚本启动失败" % source, "error")
            return False
        self._sync_rule_engine_pause()
        self._refresh_hotkey_button_text()
        self._set_header("回放中", theme.ACCENT)
        self._append_play_log("%s启动：%s" % (source, path.name))
        return True

    def _stop_play(self):
        self.player.stop()
        self._append_play_log("请求停止…")

    def _apply_player_status(self, text: str, progress):
        if text:
            if "无限" in text:
                self._set_header("运行中[无限]", theme.ACCENT)
            elif "第" in text:
                self._set_header(text.replace("运行中", "回放中")[:14], theme.ACCENT)
            elif "完成" in text:
                self._set_header("已完成", theme.OK)
            elif "停止" in text:
                self._set_header("已停止", theme.WARN)

    def _apply_player_trace(self, trace: dict):
        try:
            if self.hud is not None:
                self.hud.set_trace(trace)
        except Exception:
            pass

    def _apply_player_done(self, reason: str):
        single_step = bool(getattr(self, "_single_step_active", False))
        single_type = str(getattr(self, "_single_step_event_type", "") or "")
        single_status = str(getattr(self, "_single_step_status_message", "") or "")
        self._reset_single_step()
        self._sync_rule_engine_pause()
        self.player.current_script = self.script_path
        self._refresh_hotkey_button_text()
        self._set_header("空闲", theme.OK)
        if single_step and reason == "finished":
            self._append_play_log("单步测试完成")
        elif reason == "finished":
            self._append_play_log("回放完成")
        elif reason == "stopped":
            self._append_play_log("已停止")
        elif reason == "monitor_error":
            self._set_header("监控错误", theme.DANGER)
            self._append_play_log("监控错误：监控步骤已停止，详见日志")
        else:
            self._append_play_log("回放异常，详见日志")
        if single_step:
            if single_type == "ocr_capture":
                self._show_ocr_single_step_status()
            elif single_status:
                level = "ok" if reason == "finished" else "warn"
                suffix = "" if reason == "finished" else "（已停止）"
                self._toast("单步完成｜%s%s" % (single_status, suffix), level)
                self._append_play_log("单步结果：%s%s" % (single_status, suffix))

    def _refresh_hotkey_button_text(self):
        try:
            rec = str(self.cfg.get("hotkeys.record", "F8")).upper()
            start = str(self.cfg.get("hotkeys.start_pause", "F6")).upper()
            self.btn_record.configure(
                text=("■  停止录制    %s" if self.recording else "●  开始录制    %s") % rec)
            self.btn_play.configure(
                text=("⏸  暂停    %s" if self.player.running else "▶  启动    %s") % start)
        except Exception:
            pass

    def _append_play_log(self, text: str):
        try:
            self.play_log.configure(state="normal")
            self.play_log.insert("end", "\n" + datetime.datetime.now().strftime("%H:%M:%S ") + text)
            lines = self.play_log.get("1.0", "end").strip().splitlines()
            if len(lines) > 40:
                self.play_log.delete("1.0", "end")
                self.play_log.insert("end", "\n".join(lines[-40:]))
            self.play_log.see("end")
            self.play_log.configure(state="disabled")
        except Exception:
            pass


