"""监控步骤复制/运行策略对话框。"""
from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from core.monitor_rules import normalize_exec_policy
from . import theme
from .widgets import center_window, entry, label

MODE_DISP = {"once": "命中一次后完成", "continuous": "持续监控"}
MODE_REV = {v: k for k, v in MODE_DISP.items()}
TIMEOUT_DISP = {"limit": "最多等待", "forever": "一直等待"}
TIMEOUT_REV = {v: k for k, v in TIMEOUT_DISP.items()}
AFTER_DISP = {"continue": "继续下一步", "stop_script": "停止当前脚本"}
AFTER_REV = {v: k for k, v in AFTER_DISP.items()}


class MonitorPolicyDialog(ctk.CTkToplevel):
    def __init__(self, master, title="插入监控规则到脚本", rule_name="",
                 policy=None, on_save=None, confirm_text="插入"):
        super().__init__(master)
        self.on_save = on_save
        self.result = None
        self._policy = normalize_exec_policy(policy)
        self.title(title)
        self.geometry("540x430")
        self.resizable(False, False)
        self.configure(fg_color=theme.BG)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        label(self, title, 16, theme.TEXT, anchor="w").pack(
            fill="x", padx=22, pady=(20, 2))
        if rule_name:
            label(self, "规则：%s" % rule_name, 10, theme.MUTED, anchor="w").pack(
                fill="x", padx=22, pady=(0, 12))
        else:
            label(self, "设置脚本节点本次执行的生命周期；后台常驻不使用这些设置。",
                  10, theme.MUTED, anchor="w").pack(fill="x", padx=22, pady=(0, 12))

        body = ctk.CTkFrame(self, fg_color=theme.CARD, corner_radius=12)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 12))

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(18, 8))
        label(row, "执行模式", 11, theme.MUTED, width=110, anchor="w").pack(side="left")
        self.mode_var = tk.StringVar(value=MODE_DISP[self._policy["run_mode"]])
        ctk.CTkOptionMenu(row, variable=self.mode_var, values=list(MODE_DISP.values()),
                          width=240, height=32, fg_color=theme.CARD2,
                          button_color=theme.LINE, dropdown_fg_color=theme.CARD2,
                          command=lambda _v: self._refresh_summary()).pack(side="left")

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=8)
        label(row, "命中等待/最长监控", 11, theme.MUTED, width=140, anchor="w").pack(side="left")
        mode = "limit" if self._policy["timeout_ms"] > 0 else "forever"
        self.timeout_mode_var = tk.StringVar(value=TIMEOUT_DISP[mode])
        ctk.CTkOptionMenu(row, variable=self.timeout_mode_var,
                          values=list(TIMEOUT_DISP.values()), width=120, height=32,
                          fg_color=theme.CARD2, button_color=theme.LINE,
                          dropdown_fg_color=theme.CARD2,
                          command=lambda _v: self._refresh_summary()).pack(side="left")
        self.timeout_var = tk.StringVar(value=str(self._policy["timeout_ms"] or 8000))
        self.timeout_entry = entry(row, width=110, textvariable=self.timeout_var)
        self.timeout_entry.pack(side="left", padx=8)
        label(row, "ms", 10, theme.MUTED).pack(side="left")

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=8)
        label(row, "超时后", 11, theme.MUTED, width=110, anchor="w").pack(side="left")
        self.after_var = tk.StringVar(value=AFTER_DISP[self._policy["on_timeout"]])
        self.after_menu = ctk.CTkOptionMenu(
            row, variable=self.after_var, values=list(AFTER_DISP.values()),
            width=240, height=32, fg_color=theme.CARD2, button_color=theme.LINE,
            dropdown_fg_color=theme.CARD2)
        self.after_menu.pack(side="left")

        self.summary = label(body, "", 10, theme.MUTED, anchor="w", justify="left",
                             wraplength=470)
        self.summary.pack(fill="x", padx=18, pady=(14, 8))

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=22, pady=(0, 18))
        ctk.CTkButton(btns, text="取消", width=90, height=36, fg_color=theme.CARD2,
                      hover_color=theme.LINE, command=self._cancel).pack(side="right")
        ctk.CTkButton(btns, text=confirm_text, width=110, height=36,
                      fg_color=theme.ACCENT, hover_color="#0ea5e9",
                      text_color="#04121f", command=self._confirm).pack(side="right", padx=8)

        self._refresh_summary()
        self.after(100, self._focus)

    def _focus(self):
        try:
            self.lift()
            self.focus_force()
            self.grab_set()
            center_window(self)
        except Exception:
            pass

    def _refresh_summary(self):
        forever = TIMEOUT_REV.get(self.timeout_mode_var.get(), "limit") == "forever"
        try:
            self.timeout_entry.configure(state="disabled" if forever else "normal")
        except Exception:
            pass
        try:
            self.after_menu.configure(state="disabled" if forever else "normal")
        except Exception:
            pass
        mode = MODE_REV.get(self.mode_var.get(), "once")
        try:
            timeout = 0 if forever else max(1, int(float(self.timeout_var.get() or 8000)))
        except Exception:
            timeout = 8000
        after = AFTER_REV.get(self.after_var.get(), "continue")
        if timeout <= 0:
            wait = "未命中时一直等待"
            tail = "节点只能通过命中或手动停止离开。"
        else:
            wait = "未命中最多等待 %dms" % timeout
            tail = ("超时后继续下一步。" if after == "continue" else "超时后停止当前脚本。")
        if mode == "once":
            text = "本次节点：命中一次并执行动作后完成；%s；%s" % (wait, tail)
        else:
            text = "本次节点：持续监控；%s；%s" % (wait, tail)
        self.summary.configure(text=text, text_color=theme.WARN if timeout <= 0 else theme.MUTED)

    def _confirm(self):
        mode = MODE_REV.get(self.mode_var.get(), "once")
        forever = TIMEOUT_REV.get(self.timeout_mode_var.get(), "limit") == "forever"
        if forever:
            timeout = 0
        else:
            try:
                timeout = max(1, int(float(self.timeout_var.get() or 8000)))
            except Exception:
                self.summary.configure(text="超时必须是正整数毫秒", text_color=theme.DANGER)
                return
        self.result = normalize_exec_policy({
            "run_mode": mode,
            "timeout_ms": timeout,
            "on_timeout": AFTER_REV.get(self.after_var.get(), "continue"),
        })
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        if self.on_save:
            self.on_save(self.result)

    def _cancel(self):
        self.result = None
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


__all__ = ["MonitorPolicyDialog", "MODE_DISP", "TIMEOUT_DISP", "AFTER_DISP"]
