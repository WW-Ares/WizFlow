"""设置页。"""
from __future__ import annotations

import os
import threading
import traceback
import tkinter as tk

import customtkinter as ctk

from config import APP_VERSION, ROOT
from core.hotkeys import hotkey_conflicts, normalize_hotkey
from . import theme
from .widgets import Card, KeyCaptureEntry, label, native_label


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
            self.after(80, step_ocr)

        def step_ocr():
            try:
                self._build_settings_ocr_section(page)
            except Exception:
                self._log_settings_build_error("OCR", traceback.format_exc())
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
        hk = Card(toprow, "全局热键")
        hk.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        content = ctk.CTkFrame(hk.body, fg_color="transparent")
        content.pack(fill="both", expand=True)

        self.hk_vars = {}
        self.hk_entries = {}
        hot_grid = ctk.CTkFrame(content, fg_color="transparent")
        hot_grid.pack(fill="x")
        for column in range(3):
            hot_grid.grid_columnconfigure(column, weight=1, uniform="hotkey_cell")
        for i, (key, text) in enumerate((
                ("start_pause", "启动 / 暂停"), ("stop", "停止"), ("record", "录制"))):
            cell = ctk.CTkFrame(hot_grid, fg_color=theme.CARD2, corner_radius=10)
            cell.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 3,
                                                              0 if i == 2 else 3))
            label(cell, text, 9, theme.MUTED, anchor="center").pack(fill="x", pady=(7, 3))
            var = tk.StringVar(
                value=str(self.cfg.get("hotkeys.%s" % key, "F6")).strip().upper())
            self.hk_vars[key] = var
            ent = KeyCaptureEntry(cell, var, width=92, height=32,
                                  on_change=lambda _v: self._check_hotkey_dup())
            ent.pack(padx=8, pady=(0, 8))
            self.hk_entries[key] = ent

        action_row = ctk.CTkFrame(content, fg_color="transparent")
        action_row.pack(fill="x", pady=(12, 0))
        self._btn(action_row, "应用热键", self._apply_hotkeys, width=108,
                  color=theme.ACCENT, text_color="#04121f").pack(anchor="center")
        self.hk_hint = label(content, "", 8, theme.MUTED,
                             anchor="center", justify="center", wraplength=430)

    def _build_settings_ocr_section(self, page):
        toprow = self._settings_toprow
        ocr = Card(toprow, "文字识别", "Windows OCR")
        ocr.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        content = ctk.CTkFrame(ocr.body, fg_color="transparent")
        content.pack(fill="both", expand=True)
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(1, weight=1)

        status_row = ctk.CTkFrame(content, fg_color="transparent")
        status_row.grid(row=0, column=0, sticky="ew")
        self.ocr_env_status = label(status_row, "检测中…", 11, theme.MUTED, anchor="w")
        self.ocr_env_status.pack(side="left")
        self._btn(status_row, "刷新状态", self._refresh_ocr_status, width=88,
                  height=28, color=theme.CARD2).pack(side="right")

        detail = ctk.CTkFrame(content, fg_color=theme.BG2, corner_radius=10,
                              border_width=1, border_color=theme.LINE)
        detail.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        self.ocr_env_detail = label(
            detail, "", 9, theme.MUTED, anchor="nw", justify="left", wraplength=390)
        self.ocr_env_detail.pack(fill="both", expand=True, padx=12, pady=10)
        self.after(30, self._refresh_ocr_status)

    def _build_settings_keep_section(self, page):
        keep = ctk.CTkFrame(page, fg_color="transparent")
        keep.grid(row=1, column=0, sticky="ew", pady=4)
        keep.grid_columnconfigure(0, weight=1, uniform="keep")
        keep.grid_columnconfigure(1, weight=1, uniform="keep")
        self._settings_keep = keep

    def _build_settings_parsec_section(self, page):
        keep = self._settings_keep
        vp = Card(keep, "虚拟屏保活")
        vp.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.parsec_var = tk.BooleanVar(value=bool(self.cfg.get("vdisplay_parsec", False)))
        ctk.CTkSwitch(vp.body, text="启用虚拟显示器（关闭显示器后监控区域仍然有画面）",
                      variable=self.parsec_var, font=(theme.FONT, theme.fs(11)),
                      progress_color=theme.ACCENT,
                      command=self._toggle_parsec).pack(anchor="w")
        self.parsec_status = label(vp.body, "状态：检测中…", 10, theme.TEXT,
                                   anchor="w", justify="left", wraplength=430)
        self.parsec_status.pack(fill="x", pady=(8, 4))
        row = ctk.CTkFrame(vp.body, fg_color="transparent")
        row.pack(fill="x", pady=(4, 0))
        self._btn(row, "安装驱动", self._install_driver, width=84,
                  color=theme.CARD2).pack(side="left")
        self._btn(row, "卸载并清理", self._uninstall_driver, width=96).pack(side="left", padx=6)
        self._btn(row, "清理残留", self._cleanup_parsec_residual, width=84).pack(side="left")
        self._btn(row, "刷新状态", self._refresh_parsec_status, width=84).pack(side="left", padx=6)
        self._btn(row, "立即关闭", self._force_parsec_off, width=84).pack(side="left")
        native_label(
            vp.body,
            "适用于关闭显示器后，远程画面因系统检测不到真实显示器而中断、无法继续监控的情况。",
            9, theme.MUTED, anchor="w", justify="left", wraplength=430,
        ).pack(fill="x", pady=(2, 0))

    def _build_settings_vd_section(self, page):
        keep = self._settings_keep
        vd = Card(keep, "会话保活")
        vd.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.vd_var = tk.BooleanVar(value=bool(self.cfg.get("vdisplay", False)))
        ctk.CTkSwitch(vd.body, text="阻止睡眠 / 熄屏 / 屏保，空闲时微动鼠标",
                      variable=self.vd_var, font=(theme.FONT, theme.fs(11)),
                      progress_color=theme.ACCENT,
                      command=self._toggle_vdisplay).pack(anchor="w")
        self.vd_status = label(vd.body, "状态：未启用", 10, theme.TEXT,
                               anchor="w", justify="left", wraplength=430)
        self.vd_status.pack(fill="x", pady=(8, 4))
        row = ctk.CTkFrame(vd.body, fg_color="transparent")
        row.pack(fill="x", pady=(4, 0))
        self._btn(row, "刷新状态", self._refresh_vd_status, width=84).pack(side="left")
        self._btn(row, "立即关闭", self._force_vd_off, width=84).pack(side="left", padx=6)
        native_label(
            vd.body,
            "适合显示器保持开启、长时间进行后台监控时，避免因键鼠长时间无操作而触发锁屏、息屏或屏保。",
            9, theme.MUTED, anchor="w", justify="left", wraplength=430,
        ).pack(fill="x", pady=(8, 0))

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

    def _refresh_ocr_status(self):
        try:
            from core.ocr import status as ocr_status
            st = ocr_status()
        except Exception as exc:
            st = {"available": False, "languages": [], "error": str(exc)}
        if st.get("available"):
            langs = "、".join(st.get("languages") or [])
            self.ocr_env_status.configure(text="● 可用", text_color=theme.OK)
            self.ocr_env_detail.configure(
                text="后端：Windows 原生 OCR\n语言：%s\n用于剪贴板 / 输入文字匹配。" % langs,
                text_color=theme.MUTED)
        else:
            self.ocr_env_status.configure(text="● 不可用", text_color=theme.WARN)
            self.ocr_env_detail.configure(
                text="%s\n请安装对应的 Windows OCR 语言包。" %
                     st.get("error", "缺少 OCR 语言包"),
                text_color=theme.MUTED)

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
                if not self.hk_hint.winfo_manager():
                    self.hk_hint.pack(fill="x", pady=(6, 0))
            else:
                self.hk_hint.configure(text="", text_color=theme.MUTED)
                self.hk_hint.pack_forget()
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
