"""设置页。"""
from __future__ import annotations

import os
import threading
import traceback
import tkinter as tk

import customtkinter as ctk

from config import APP_VERSION, CONFIG_FILE, ICONS_DIR, LOGS_DIR, ROOT
from core.hotkeys import hotkey_conflicts, normalize_hotkey
from . import theme
from .widgets import Card, KeyCaptureEntry, Tooltip, label, native_label


class SettingsPageMixin:
    def _build_settings_page(self):
        outer, page = self._new_page()
        self.pages["settings"] = outer
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=1)
        loading = label(page, "正在加载设置页…", 10, theme.MUTED)
        loading.place(relx=0.5, rely=0.96, anchor="center")

        def finish():
            try:
                loading.destroy()
            except Exception:
                pass
            self._finish_page_build("settings")

        def step_top():
            try:
                self._build_settings_top_section(page)
            except Exception:
                self._log_settings_build_error("顶部框架", traceback.format_exc())
            self.after(80, step_hotkey)

        def step_hotkey():
            try:
                self._build_settings_hotkey_section(page)
            except Exception:
                self._log_settings_build_error("热键", traceback.format_exc())
            self.after(80, step_paths)

        def step_paths():
            try:
                self._build_settings_paths_section(page)
            except Exception:
                self._log_settings_build_error("路径", traceback.format_exc())
            self.after(80, step_keep)

        def step_keep():
            try:
                self._build_settings_keep_section(page)
            except Exception:
                self._log_settings_build_error("保活框架", traceback.format_exc())
            self.after(80, step_parsec)

        def step_parsec():
            try:
                self._build_settings_parsec_section(page)
            except Exception:
                self._log_settings_build_error("虚拟屏", traceback.format_exc())
            self.after(80, step_vd)

        def step_vd():
            try:
                self._build_settings_vd_section(page)
            except Exception:
                self._log_settings_build_error("会话保活", traceback.format_exc())
            self.after(80, step_about)

        def step_about():
            try:
                self._build_settings_about_section(page)
            except Exception:
                self._log_settings_build_error("关于", traceback.format_exc())
            finish()

        self.after(1, step_top)

    def _log_settings_build_error(self, section, detail):
        try:
            from core.log import log
            log("设置页%s构建失败: %s" % (section, detail), "ERROR")
        except Exception:
            pass

    def _build_settings_top_section(self, page):
        toprow = ctk.CTkFrame(page, fg_color="transparent")
        toprow.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        toprow.grid_columnconfigure(0, weight=1, uniform="top")
        toprow.grid_columnconfigure(1, weight=1, uniform="top")
        self._settings_toprow = toprow

    def _build_settings_hotkey_section(self, page):
        toprow = self._settings_toprow
        hk = Card(toprow, "全局热键", "应用内快捷键")
        hk.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.hk_vars = {}
        self.hk_entries = {}
        for key, text in (("start_pause", "启动 / 暂停"), ("stop", "停止"), ("record", "录制")):
            row = ctk.CTkFrame(hk.body, fg_color="transparent")
            row.pack(fill="x", pady=2)
            label(row, text, 11, theme.TEXT, width=100, anchor="w").pack(side="left")
            var = tk.StringVar(
                value=str(self.cfg.get("hotkeys.%s" % key, "F6")).strip().upper())
            self.hk_vars[key] = var
            ent = KeyCaptureEntry(row, var, width=120,
                                  on_change=lambda _v: self._check_hotkey_dup())
            ent.pack(side="left", padx=8)
            Tooltip(ent, "点击后按下组合键；支持 Ctrl / Alt / Shift / Win")
            self.hk_entries[key] = ent
        self._btn(hk.body, "应用热键", self._apply_hotkeys, width=96, color=theme.ACCENT,
                  text_color="#04121f").pack(anchor="w", pady=(8, 0))
        self.hk_hint = label(hk.body, "热键被占用时会提示；修改后需点应用。", 9)
        self.hk_hint.pack(anchor="w", pady=(4, 0))
        self.pause_rules_var = tk.BooleanVar(
            value=bool(self.cfg.get("pause_rules_on_play", False)))
        sw_pause = ctk.CTkSwitch(hk.body, text="回放期间暂停后台常驻规则",
                                 variable=self.pause_rules_var, font=(theme.FONT, theme.fs(9)),
                                 progress_color=theme.ACCENT,
                                 command=self._toggle_pause_rules)
        sw_pause.pack(anchor="w", pady=(4, 0))
        Tooltip(sw_pause, "开启后脚本回放期间暂停后台常驻规则，避免双触发")

    def _build_settings_paths_section(self, page):
        toprow = self._settings_toprow
        paths = Card(toprow, "路径与工具", "常用位置一键打开")
        paths.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        native_label(paths.body, ROOT, 9, theme.MUTED, anchor="w", justify="left",
              wraplength=420).pack(anchor="w")
        native_label(paths.body, "脚本：scripts/    图标：icons/", 9, theme.MUTED,
              anchor="w").pack(anchor="w", pady=(4, 0))
        native_label(paths.body, "日志：logs/    配置：config.json", 9, theme.MUTED,
              anchor="w").pack(anchor="w", pady=(2, 0))
        btns = ctk.CTkFrame(paths.body, fg_color="transparent")
        btns.pack(fill="x", pady=(10, 0))
        for _c in (0, 1, 2):
            btns.grid_columnconfigure(_c, weight=1, uniform="pbtn")
        for i, (txt, cmd) in enumerate([
            ("打开程序目录", lambda: os.startfile(str(ROOT))),
            ("打开脚本目录", self._open_scripts_dir),
            ("打开日志目录", lambda: os.startfile(str(LOGS_DIR))),
            ("打开图标目录", lambda: os.startfile(str(ICONS_DIR))),
            ("打开配置", lambda: os.startfile(str(CONFIG_FILE))),
        ]):
            col = 1 if i == 4 else i % 3
            row = i // 3
            span = 2 if i == 4 else 1
            btn = self._btn(btns, txt, cmd, width=90, height=30)
            btn.grid(row=row, column=col, columnspan=span, sticky="ew",
                     padx=3, pady=3)

    def _build_settings_keep_section(self, page):
        keep = ctk.CTkFrame(page, fg_color="transparent")
        keep.grid(row=1, column=0, sticky="ew", pady=4)
        keep.grid_columnconfigure(0, weight=1, uniform="keep")
        keep.grid_columnconfigure(1, weight=1, uniform="keep")
        self._settings_keep = keep

    def _build_settings_parsec_section(self, page):
        keep = self._settings_keep
        vp = Card(keep, "虚拟屏保活", "Parsec VDD · 真正多一块虚拟显示器")
        vp.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.parsec_var = tk.BooleanVar(value=bool(self.cfg.get("vdisplay_parsec", False)))
        ctk.CTkSwitch(vp.body, text="启用虚拟显示器（关闭显示器后监控区域仍然有画面）",
                      variable=self.parsec_var, font=(theme.FONT, theme.fs(11)),
                      progress_color=theme.ACCENT,
                      command=self._toggle_parsec).pack(anchor="w")
        self.parsec_status = label(vp.body, "状态：检测中…", 10, theme.TEXT)
        self.parsec_status.pack(anchor="w", pady=(8, 4))
        row = ctk.CTkFrame(vp.body, fg_color="transparent")
        row.pack(fill="x", pady=(4, 0))
        self._btn(row, "安装驱动", self._install_driver, width=84,
                  color=theme.CARD2).pack(side="left")
        self._btn(row, "卸载并清理", self._uninstall_driver, width=96).pack(side="left", padx=6)
        self._btn(row, "清理残留", self._cleanup_parsec_residual, width=84).pack(side="left")
        self._btn(row, "刷新状态", self._refresh_parsec_status, width=84).pack(side="left", padx=6)
        self._btn(row, "立即关闭", self._force_parsec_off, width=84).pack(side="left")
        native_label(vp.body, "驱动随软件打包（MIT，已签名），首次启用会弹一次 UAC 管理员授权。", 9).pack(
            anchor="w", pady=(8, 0))
        native_label(vp.body, "原理：创建一块 Parsec 虚拟显示器并以 50ms 心跳保活。", 9).pack(anchor="w")

    def _build_settings_vd_section(self, page):
        keep = self._settings_keep
        vd = Card(keep, "会话保活", "内置兜底 · 无需驱动")
        vd.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.vd_var = tk.BooleanVar(value=bool(self.cfg.get("vdisplay", False)))
        ctk.CTkSwitch(vd.body, text="阻止睡眠 / 熄屏 / 屏保，空闲时微动鼠标",
                      variable=self.vd_var, font=(theme.FONT, theme.fs(11)),
                      progress_color=theme.ACCENT,
                      command=self._toggle_vdisplay).pack(anchor="w")
        self.vd_status = label(vd.body, "状态：未启用", 10, theme.TEXT)
        self.vd_status.pack(anchor="w", pady=(8, 4))
        row = ctk.CTkFrame(vd.body, fg_color="transparent")
        row.pack(fill="x", pady=(4, 0))
        self._btn(row, "刷新状态", self._refresh_vd_status, width=84).pack(side="left")
        self._btn(row, "立即关闭", self._force_vd_off, width=84).pack(side="left", padx=6)
        native_label(vd.body, "纯 Windows API：SetThreadExecutionState + 空闲输入微动。", 9).pack(
            anchor="w", pady=(8, 0))
        native_label(vd.body, "组策略强制锁屏时无法绕过。", 9).pack(anchor="w")

    def _build_settings_about_section(self, page):
        about = Card(page, "关于 WizFlow", "项目介绍")
        about.grid(row=2, column=0, sticky="nsew", pady=(2, 0))
        self._settings_about_card = about
        body = ctk.CTkFrame(about.body, fg_color="transparent")
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self._settings_about_body = body

        left = ctk.CTkFrame(body, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=2)

        native_label(left, "把重复的 Windows 操作，变成可回放的自动化流程。",
                     10, theme.ACCENT, anchor="w", justify="left",
                     wraplength=800).pack(anchor="w", pady=(1, 0))

        native_label(
            left,
            "WizFlow 是一款本地运行的 Windows 工作流自动化工具。\n"
            "通过键鼠录制、图像识别和区域监控，把表单录入、状态巡检、批量操作及固定流程串成可重复执行的脚本。\n"
            "脚本、图标和配置均保存在本机，无需云端账号。",
            9, theme.TEXT, anchor="w", justify="left", wraplength=800,
        ).pack(anchor="w", pady=(8, 3))

        tags = ctk.CTkFrame(left, fg_color="transparent")
        tags.pack(anchor="w", fill="x", pady=(5, 2))
        for i, text in enumerate(("键鼠录制", "图像识别", "组合任务", "规则回放",
                                  "区域监控", "脚本编排", "本地运行")):
            tag = ctk.CTkLabel(
                tags, text=text, height=30, corner_radius=14,
                fg_color=theme.CARD2, text_color=theme.TEXT,
                font=(theme.FONT, theme.fs(10)), padx=9,
            )
            tag.grid(row=0, column=i, sticky="w", padx=(0, 5), pady=3)
            self._settings_about_last_tag = tag

        native_label(
            left,
            "适用人群：办公与后台操作人员、测试与演示人员、自动化爱好者、游戏日常用户",
            8, theme.MUTED, anchor="w", justify="left", wraplength=800,
        ).pack(anchor="w", pady=(4, 0))

        info = ctk.CTkFrame(about, fg_color=theme.BG2, corner_radius=12, width=290, height=200)
        info.place(relx=1.0, rely=0.5, anchor="e")
        info.grid_columnconfigure(0, weight=1)
        self._settings_about_info = info
        body.bind("<Configure>", lambda _e: self.after_idle(self._center_settings_about_info))
        self.after(60, self._center_settings_about_info)
        info_rows = (
            "版本　　v%s" % APP_VERSION,
            "技术栈　Python + CustomTkinter",
            "运行方式　本地离线",
        )
        for row, text in enumerate(info_rows):
            ctk.CTkLabel(info, text=text, font=(theme.FONT, theme.fs(10)),
                         text_color=theme.MUTED).grid(row=row, column=0, sticky="w",
                                                     padx=12, pady=(7 if row == 0 else 2, 1))
        ctk.CTkButton(info, text="开源协议　GPL-2.0", height=22, fg_color="transparent",
                      hover_color=theme.CARD2, text_color=theme.MUTED, anchor="w",
                      font=(theme.FONT, theme.fs(10)),
                      command=self._open_license).grid(
            row=3, column=0, sticky="ew", padx=6, pady=(1, 1))
        ctk.CTkButton(info, text="项目主页", height=32, fg_color=theme.ACCENT,
                      hover_color=theme.ACCENT2, text_color="#04121f",
                      font=(theme.FONT, theme.fs(11), "bold"),
                      command=self._open_project).grid(
            row=4, column=0, sticky="ew", padx=10, pady=(6, 8))

    def _center_settings_about_info(self):
        body = getattr(self, "_settings_about_body", None)
        tag = getattr(self, "_settings_about_last_tag", None)
        info = getattr(self, "_settings_about_info", None)
        if body is None or tag is None or info is None:
            return
        try:
            body.update_idletasks()
            card = getattr(self, "_settings_about_card", None)
            if card is None:
                return
            card_left = card.winfo_rootx()
            card_width = max(1, card.winfo_width())
            card_right = card_left + card_width
            tag_right = tag.winfo_rootx() + tag.winfo_width()
            center_x = (tag_right + card_right) / 2.0
            relative_x = max(0.0, min(1.0, (center_x - card_left) / card_width))
            info.place(relx=relative_x, rely=0.5, anchor="center")
            info.lift()
        except Exception:
            pass

    def _open_license(self):
        try:
            os.startfile(str(ROOT / "LICENSE"))
        except Exception as exc:
            self._toast("打开开源许可失败：%s" % exc, "warn")

    def _open_project(self):
        import webbrowser
        try:
            webbrowser.open("https://github.com/WW-Ares/WizFlow")
        except Exception as exc:
            self._toast("打开项目主页失败：%s" % exc, "warn")

    def _toggle_pause_rules(self):
        self.cfg.set("pause_rules_on_play", bool(self.pause_rules_var.get()))
        self.cfg.save()
        self._sync_rule_engine_pause()

    def _check_hotkey_dup(self):
        names = {"start_pause": "启动/暂停", "stop": "停止", "record": "录制"}
        vals = {k: normalize_hotkey(v.get()) for k, v in self.hk_vars.items()}
        dup = hotkey_conflicts([(names[k], vals[k]) for k in vals])
        for k, ent in getattr(self, "hk_entries", {}).items():
            val = vals.get(k, "")
            try:
                ent.configure(border_color=theme.DANGER if val in dup else theme.LINE)
            except Exception:
                pass
        try:
            if dup:
                text = "；".join("%s 同时用于 %s" % (k, "、".join(ns))
                                 for k, ns in dup.items())
                self.hk_hint.configure(text="热键冲突：" + text, text_color=theme.DANGER)
            else:
                self.hk_hint.configure(text="热键被占用时会提示；修改后需点应用。",
                                       text_color=theme.MUTED)
        except Exception:
            pass

    def _apply_hotkeys(self):
        names = {"start_pause": "启动/暂停", "stop": "停止", "record": "录制"}
        vals = {k: normalize_hotkey(v.get()) for k, v in self.hk_vars.items()}
        empty = [names[k] for k, v in vals.items() if not v]
        if empty:
            self._toast("请先设置热键：%s" % "、".join(empty), "warn")
            return
        dup = hotkey_conflicts([(names[k], vals[k]) for k in vals])
        if dup:
            detail = "；".join("%s 同时用于 %s" % (k, "、".join(ns))
                               for k, ns in dup.items())
            self._toast("热键冲突：%s。请改键后重试" % detail, "warn")
            return
        for k, v in vals.items():
            self.hk_vars[k].set(v)
        self.cfg.set("hotkeys", vals)
        self.cfg.save()
        self._start_hotkeys()
        try:
            if self.hud is not None:
                self.hud.refresh_hotkeys()
        except Exception:
            pass
        try:
            self._refresh_header_hotkeys()
        except Exception:
            pass
        try:
            self._refresh_hotkey_button_text()
        except Exception:
            pass
        self._toast("热键已应用：启动=%s / 停止=%s / 录制=%s"
                    % (vals["start_pause"], vals["stop"], vals["record"]), "ok")

    def _toggle_vdisplay(self):
        on = bool(self.vd_var.get())
        self.cfg.set("vdisplay", on)
        self.cfg.save()
        if on:
            self.vd_status.configure(text="状态：正在开启会话保活…", text_color=theme.WARN)
            threading.Thread(target=self._enable_vd_bg, daemon=True).start()
        else:
            self.vd_status.configure(text="状态：正在关闭…", text_color=theme.MUTED)
            threading.Thread(target=self._disable_vd_bg, daemon=True).start()

    def _refresh_vd_status(self):
        if getattr(self, "_vd_status_loading", False):
            return
        self._vd_status_loading = True
        self.vd_status.configure(text="状态：检测中…", text_color=theme.MUTED)

        def work():
            st, err = {}, ""
            try:
                from core.vdisplay import keepalive
                st = keepalive.status()
            except Exception as exc:
                err = str(exc)
            self.ui_queue.put(("keepalive_status", st, err))

        threading.Thread(target=work, name="keepalive-status", daemon=True).start()

    def _apply_vd_status(self, st: dict, err: str = ""):
        self._vd_status_loading = False
        if not hasattr(self, "vd_status"):
            return
        if err:
            self.vd_status.configure(text="状态读取失败：%s" % err, text_color=theme.WARN)
            return
        if st.get("enabled"):
            self.vd_status.configure(
                text="状态：内置会话保活运行中 · 已微动 %d 次 · 当前空闲 %.1f 秒"
                     % (st.get("nudges", 0), st.get("idle_ms", 0) / 1000.0),
                text_color=theme.OK)
        else:
            self.vd_status.configure(text="状态：未启用（纯内置，不依赖第三方驱动）",
                                     text_color=theme.MUTED)

    def _force_vd_off(self):
        self.vd_var.set(False)
        self.cfg.set("vdisplay", False)
        self.cfg.save()
        self.vd_status.configure(text="状态：正在关闭…", text_color=theme.MUTED)
        threading.Thread(target=self._disable_vd_bg, daemon=True).start()



    # ------------------------------------------------------------ Parsec 虚拟屏
    def _toggle_parsec(self):
        on = bool(self.parsec_var.get())
        self.cfg.set("vdisplay_parsec", on)
        self.cfg.save()
        if on:
            self.parsec_status.configure(text="状态：正在安装驱动 / 启动虚拟屏…", text_color=theme.WARN)
            threading.Thread(target=self._enable_parsec_bg, daemon=True).start()
        else:
            self.parsec_status.configure(text="状态：正在关闭…", text_color=theme.MUTED)
            threading.Thread(target=self._disable_parsec_bg, daemon=True).start()

    def _enable_parsec_bg(self):
        from core import vdisplay_parsec as vp
        try:
            if not vp.driver_installed():
                err = vp.install_driver()
                if err:
                    self.ui_queue.put(("vdd", "install", err))
                    return
            err = vp.ensure_on()
            self.ui_queue.put(("vdd", "on", err))
        except Exception as exc:
            self.ui_queue.put(("vdd", "on", str(exc)))

    def _disable_parsec_bg(self):
        from core import vdisplay_parsec as vp
        try:
            vp.ensure_off()
            self.ui_queue.put(("vdd", "off", ""))
        except Exception as exc:
            self.ui_queue.put(("vdd", "off", str(exc)))

    def _on_parsec_result(self, kind: str, err: str):
        if not hasattr(self, "parsec_status"):
            if err and kind == "install":
                self.cfg.set("vdisplay_parsec", False)
                self.cfg.save()
            return
        if kind == "off":
            self.parsec_status.configure(text="状态：已关闭", text_color=theme.MUTED)
            return
        if err:
            self.parsec_status.configure(text="状态：失败：%s" % err, text_color=theme.WARN)
            if kind == "install":
                self.parsec_var.set(False)
                self.cfg.set("vdisplay_parsec", False)
                self.cfg.save()
            self._toast("虚拟屏操作失败：%s" % err, "warn")
            return
        self._refresh_parsec_status()
        if kind == "on":
            self._toast("虚拟屏已启动，监控区域现在有独立画面", "ok")
        elif kind == "install":
            self._toast("Parsec 虚拟屏驱动安装完成", "ok")
        elif kind in ("uninstall", "cleanup"):
            self._toast("Parsec VDD 驱动及残留已清理", "ok")

    def _refresh_parsec_status(self):
        if getattr(self, "_parsec_status_loading", False):
            return
        self._parsec_status_loading = True
        self.parsec_status.configure(text="状态：检测中…（正在查询驱动与残留）",
                                     text_color=theme.MUTED)

        def work():
            st, residual, err = {}, {}, ""
            try:
                from core import vdisplay_parsec as vp
                st = vp.status()
                residual = vp.residual_info()
            except Exception as exc:
                err = str(exc)
            self.ui_queue.put(("parsec_status", st, residual, err))

        threading.Thread(target=work, name="parsec-status", daemon=True).start()

    def _apply_parsec_status(self, st: dict, residual: dict, err: str = ""):
        self._parsec_status_loading = False
        if not hasattr(self, "parsec_status"):
            return
        if err:
            self.parsec_status.configure(text="状态读取失败：%s" % err,
                                         text_color=theme.WARN)
            return
        if st.get("enabled") and st.get("active", 0) > 0:
            text = "状态：虚拟屏运行中 · 当前 %d 块 · 心跳 50ms" % st.get("active", 0)
            color = theme.OK
        elif st.get("enabled"):
            text = "状态：已启用，虚拟屏尚未激活（请检查设备管理器）"
            color = theme.WARN
        elif st.get("installed"):
            text = "状态：驱动已安装 · 未启用"
            color = theme.MUTED
        elif residual.get("error"):
            text = "状态：残留检测失败：%s" % residual.get("error")
            color = theme.WARN
        elif residual.get("devices") or residual.get("packages"):
            text = ("状态：检测到 Parsec 残留 · 设备 %d 个 · 驱动包 %d 个"
                    % (len(residual.get("devices") or []),
                       len(residual.get("packages") or [])))
            color = theme.WARN
        else:
            text = "状态：驱动未安装（启用时会自动安装）"
            color = theme.MUTED
        self.parsec_status.configure(text=text, text_color=color)

    def _force_parsec_off(self):
        self.parsec_var.set(False)
        self.cfg.set("vdisplay_parsec", False)
        self.cfg.save()
        self.parsec_status.configure(text="状态：正在关闭…", text_color=theme.MUTED)
        threading.Thread(target=self._disable_parsec_bg, daemon=True).start()

    def _install_driver(self):
        from tkinter import messagebox
        if not messagebox.askyesno("安装驱动", "将安装内置的 Parsec 虚拟显示器驱动（已签名）。\n"
                                              "首次安装会弹出 UAC 管理员授权，是否继续？"):
            return
        self.parsec_status.configure(text="状态：正在安装驱动，请在 UAC 窗口点「是」…", text_color=theme.WARN)

        def work():
            from core import vdisplay_parsec as vp
            err = vp.install_driver()
            self.ui_queue.put(("vdd", "install", err))

        threading.Thread(target=work, daemon=True).start()

    def _uninstall_driver(self):
        from tkinter import messagebox
        if not messagebox.askyesno("卸载并清理", "将停止虚拟屏，卸载驱动并清理 Parsec 残留。\n"
                                              "卸载后「虚拟屏保活」不可用，是否继续？"):
            return
        self.parsec_var.set(False)
        self.cfg.set("vdisplay_parsec", False)
        self.cfg.save()

        def work():
            from core import vdisplay_parsec as vp
            err = vp.cleanup_driver()
            self.ui_queue.put(("vdd", "uninstall", err))

        threading.Thread(target=work, daemon=True).start()

    def _cleanup_parsec_residual(self):
        from tkinter import messagebox
        if not messagebox.askyesno(
                "清理 Parsec 残留",
                "将停止虚拟屏，并删除 Parsec 设备节点、驱动服务和 OEM 驱动包。\n"
                "不会影响 NVIDIA / Intel / 远控软件等其他显示设备，是否继续？"):
            return
        self.parsec_var.set(False)
        self.cfg.set("vdisplay_parsec", False)
        self.cfg.save()
        self.parsec_status.configure(text="状态：正在清理 Parsec 残留，请在 UAC 窗口点「是」…",
                                     text_color=theme.WARN)

        def work():
            from core import vdisplay_parsec as vp
            err = vp.cleanup_residual()
            self.ui_queue.put(("vdd", "cleanup", err))

        threading.Thread(target=work, daemon=True).start()
