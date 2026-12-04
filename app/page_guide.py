"""软件说明页：核心定位、脚本监控、后台监控和典型场景。"""
from __future__ import annotations

import customtkinter as ctk

from . import theme
from .widgets import Card, native_label


class GuidePageMixin:
    def _build_guide_page(self):
        outer, page = self._new_page()
        self.pages["guide"] = outer
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)

        features = Card(page, "软件特点", "不仅是录制回放")
        features.grid(row=0, column=0, sticky="nsew")
        body = ctk.CTkFrame(features.body, fg_color="transparent")
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(1, weight=1, uniform="guide_feature_row")
        body.grid_rowconfigure(2, weight=1, uniform="guide_feature_row")

        intro = native_label(
            body,
            "区别于传统录制回放软件只重复固定键鼠操作，WizFlow可以更智能地完成非固定模式的自动化。\n"
            "它在流程中加入图像、文字和监控规则，能够判断当前状态、等待结果并按条件执行，从而覆盖更多实际业务场景。",
            10, theme.TEXT, anchor="nw", justify="left", wraplength=900,
        )
        intro.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 12))
        self._sync_wraplength(intro)

        self._feature_box(
            body, 1, 0, "脚本内监控", "非固定流程的条件判断",
            "在脚本指定步骤检查目标区域。命中后执行动作并继续后续步骤；未命中可按超时策略处理。"
            "监控只作用于当前节点，让流程根据实际状态继续。",
            "适合：多变量流程、结果校验、等待弹窗、页面状态判断、按键或结果识别，并按结果执行不同操作。",
        )
        self._feature_box(
            body, 1, 1, "后台监控", "独立持续运行",
            "不依赖脚本步骤，持续检查多条规则。规则可分别配置区域、图像或文字条件、优先级和动作，"
            "支持长时间值守、异常发现和自动响应。",
            "适合：远程巡检、消息或订单提醒、异常告警、自动恢复、批量值守，"
            "控制脚本启停与切换，并配合脚本扩展玩法。",
        )
        self._feature_box(
            body, 2, 0, "智能识别", "图像与文字双模式",
            "支持图像匹配和文字匹配；文字匹配从识别区域读取 OCR，比较值可输入文本或读取剪切板，支持包含/不包含、数值大小、不等于和区间比较，"
            "并让每条规则使用独立监控区域，适应动态内容识别。",
            "适合：姓名、身份证号、订单号等变化内容，以及图标、按钮和状态画面识别。",
        )
        self._feature_box(
            body, 2, 1, "组合与控制", "脚本、监控、动作联动",
            "脚本可以调用其他脚本，监控动作也能触发脚本；后台监控可控制脚本启停与切换，"
            "规则可按优先级组合执行，形成多层自动化流程。",
            "适合：多层级业务流程、值守联动、异常后自动恢复、批量控制多个脚本。",
        )

        scene = ctk.CTkFrame(body, fg_color=theme.BG2, corner_radius=11,
                             border_width=1, border_color=theme.LINE)
        scene.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(12, 0))
        native_label(scene, "组合优势与场景举例", 10, theme.ACCENT, anchor="w",
                     font=(theme.FONT, -max(10, theme.fs(10) + 3), "bold")).pack(
            fill="x", padx=12, pady=(9, 2))
        scene_text = native_label(
            scene,
            "脚本可以调用其他脚本，监控动作也能触发脚本，形成多层自动化;脚本和后台监控可以同时工作。\n"
            "例如:批量录入时用脚本逐步检查页面反馈，同时由后台监控处理弹窗;远程值守时持续识别状态，"
            "发现异常后自动通知、重启程序或执行修复流程。识别不同窗口当前画面，为不同账号、任务或窗口分配不同脚本;"
            "识别报错、掉线、确认弹窗等画面，运行重试、恢复、通知或备用脚本。",
            9, theme.TEXT, anchor="nw", justify="left", wraplength=900,
        )
        scene_text.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        self._sync_wraplength(scene_text)

    def _feature_box(self, parent, row, column, title, subtitle, detail, scenes):
        box = ctk.CTkFrame(parent, fg_color=theme.BG2, corner_radius=11,
                           border_width=1, border_color=theme.LINE)
        box.grid(row=row, column=column, sticky="nsew", pady=(0, 10),
                 padx=(0 if column == 0 else 6, 0 if column == 1 else 6))
        head = ctk.CTkFrame(box, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(10, 4))
        native_label(head, title, 11, theme.ACCENT, anchor="w",
                     font=(theme.FONT, -max(11, theme.fs(11) + 4), "bold")).pack(side="left")
        native_label(head, subtitle, 9, theme.MUTED, anchor="w").pack(side="left", padx=(8, 0))
        detail_label = native_label(
            box, detail, 10, theme.TEXT, anchor="nw", justify="left", wraplength=430,
        )
        detail_label.pack(fill="x", padx=14)
        self._sync_wraplength(detail_label)
        scenes_label = native_label(
            box, scenes, 10, theme.MUTED, anchor="nw", justify="left", wraplength=430,
        )
        scenes_label.pack(fill="x", padx=14, pady=(6, 10))
        self._sync_wraplength(scenes_label)

    def _sync_wraplength(self, widget):
        def sync(event=None):
            try:
                width = int(event.width) if event is not None else widget.winfo_width()
                target = max(80, width - 2)
                current = int(float(widget.cget("wraplength") or 0))
                if abs(current - target) > 1:
                    widget.configure(wraplength=target)
            except Exception:
                pass

        widget.bind("<Configure>", sync, add="+")
        widget.after(10, sync)
        return widget
