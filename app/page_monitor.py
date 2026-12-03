"""后台监控页。"""
from __future__ import annotations

import copy
import datetime
import cv2
import shutil
import tempfile
import zipfile
import json
import threading
import time
import traceback
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import customtkinter as ctk
from PIL import Image

from config import ICONS_DIR, ROOT
from . import theme
from core.capture import (client_rect_screen, find_window, make_source,
                          window_is_fullscreen)
from core.clipboard import read_text as read_clipboard_text
from core.log import log
from core.monitor import LiveMonitor, MonitorProfile, ProbeResult, annotate, crop_match, probe
from core.monitor_rules import (DEFAULT_EXEC_POLICY, apply_exec_policy,
                                 group_to_event, match_rule, normalize_monitor_group,
                                 resolve_rule_templates, rule_needs_clipboard,
                                 rule_requires_template, valid_region)
from core.screen import TemplateMatcher, grab, load_image, resolve_image_path, to_ctk_image
from core.script import list_scripts, new_script_path
from .region_picker import RegionPicker
from .icon_crop_dialog import IconCropDialog
from .rules_window import GlobalRulesWindow, NodeRulesWindow
from .monitor_policy_dialog import MonitorPolicyDialog
from .point_picker import PointPicker
from .key_record_dialog import KeyRecordDialog
from .widgets import (AutoScrollFrame, Card, ImagePanel, Tooltip,
                      bind_auto_tree_scrollbar, bind_tree_cell_overflow,
                      clear_tree_cell_data, entry, insert_tree_row, label,
                      refresh_tree_cell_text)
from .window_picker import WindowPicker
from .async_task import BackgroundTask


BTN_MAP = {"左键": "left", "右键": "right", "滚轮": "middle", "侧键X1": "x1", "侧键X2": "x2"}
STYLE_MAP = {"单击": "single", "双击": "double", "长按": "long",
             "上滚动": "wheel_up", "下滚动": "wheel_down"}
MODE_MAP = {"图标中心": "center", "固定位置": "fixed", "偏移跟随": "follow"}
CLICK_STYLES = ["单击", "双击", "长按"]
WHEEL_STYLES = ["上滚动", "下滚动"]
SUP_APPEAR = {"无": "none", "暂停主脚本": "pause", "停止主脚本": "stop", "运行脚本": "run"}
SUP_APPEAR_REV = {v: k for k, v in SUP_APPEAR.items()}
SUP_DISAPPEAR = {"无": "none", "继续主脚本": "resume", "停止主脚本": "stop", "运行脚本": "run"}
SUP_DISAPPEAR_REV = {v: k for k, v in SUP_DISAPPEAR.items()}



class MonitorPageMixin:
    # ------------------------------------------------------------ 方案库
    def _init_scheme_library(self):
        schemes = self.cfg.get("monitor_schemes") or []
        if not isinstance(schemes, list) or not schemes:
            schemes = [{
                "id": "scheme_default",
                "name": "默认方案",
                "profile": self.monitor_profile.to_dict(),
                "group": normalize_monitor_group(self.cfg.get("multi_monitor", {})),
            }]
        self.schemes = schemes
        active = str(self.cfg.get("active_scheme", "") or "")
        if not any(s.get("id") == active for s in schemes):
            active = schemes[0]["id"]
        self.active_scheme_id = active
        s = self._scheme_by_id(active) or schemes[0]
        self.monitor_profile = MonitorProfile.from_dict(s.get("profile", {}))
        self.multi_group = normalize_monitor_group(s.get("group", {}))
        g = self.multi_group
        region = list(g.get("region") or [0, 0, 0, 0])
        if len(region) == 4 and region[2] > 0 and region[3] > 0:
            self.monitor_profile.region = region
        if g.get("capture_mode"):
            self.monitor_profile.capture_mode = g.get("capture_mode")
        for key in ("window_title", "window_class", "window_process"):
            if g.get(key):
                setattr(self.monitor_profile, key, g.get(key))
        if g.get("window_hwnd"):
            self.monitor_profile.window_hwnd = int(g.get("window_hwnd") or 0)
        if g.get("poll_ms"):
            self.monitor_profile.poll_ms = int(g.get("poll_ms") or 150)
        self._save_scheme_library(save=False)

    def _scheme_by_id(self, sid):
        for s in getattr(self, "schemes", []):
            if s.get("id") == sid:
                return s
        return None

    def _active_scheme(self):
        return self._scheme_by_id(getattr(self, "active_scheme_id", ""))

    def _update_active_scheme_memory(self):
        s = self._active_scheme()
        if not s:
            return
        s["profile"] = self.monitor_profile.to_dict()
        s["group"] = copy.deepcopy(self.multi_group)

    def _save_scheme_library(self, save=True):
        if not getattr(self, "schemes", None):
            return
        self.cfg.set("monitor_schemes", self.schemes)
        self.cfg.set("active_scheme", self.active_scheme_id)
        self.cfg.set("monitor", self.monitor_profile.to_dict())
        self.cfg.set("multi_monitor", self.multi_group)
        if save:
            self.cfg.save()

    def _refresh_scheme_menu(self):
        names = [s.get("name", "未命名") for s in getattr(self, "schemes", [])]
        try:
            self.scheme_menu.configure(values=names)
            s = self._active_scheme()
            self.scheme_var.set(s.get("name", "未命名") if s else (names[0] if names else ""))
        except Exception:
            pass

    def _switch_scheme(self, name):
        s = next((x for x in self.schemes if x.get("name") == name), None)
        if not s or s.get("id") == self.active_scheme_id:
            return
        self._update_active_scheme_memory()
        self.active_scheme_id = s["id"]
        self.monitor_profile = MonitorProfile.from_dict(s.get("profile", {}))
        self.multi_group = normalize_monitor_group(s.get("group", {}))
        self.region_shot = None
        self._apply_scheme_to_ui()
        self._save_scheme_library()
        self._toast("已切换监控方案：%s" % s.get("name"), "ok")

    def _apply_scheme_to_ui(self):
        p = self.monitor_profile
        mode_rev = {"screen": "屏幕", "window": "窗口", "window_gdi": "窗口(GDI)"}
        self.capture_var.set(mode_rev.get(p.capture_mode, "屏幕"))
        try:
            self.scene_poll_var.set(str(p.poll_ms))
        except Exception:
            pass
        self.region_shot = None
        self._refresh_window_label()
        self._refresh_region_label()
        self._refresh_rules_list()
        self._refresh_multi_label()

    def _ask_scheme_name(self, title, initial=""):
        return simpledialog.askstring(title, "方案名称：", initialvalue=initial, parent=self)

    def _new_scheme(self):
        name = self._ask_scheme_name("新建方案", "新方案")
        if not name:
            return
        self._update_active_scheme_memory()
        scheme = {"id": "scheme_" + uuid.uuid4().hex[:8], "name": name.strip(),
                  "profile": MonitorProfile().to_dict(),
                  "group": normalize_monitor_group({})}
        self.schemes.append(scheme)
        self.active_scheme_id = scheme["id"]
        self.monitor_profile = MonitorProfile.from_dict(scheme["profile"])
        self.multi_group = normalize_monitor_group(scheme["group"])
        self._apply_scheme_to_ui()
        self._refresh_scheme_menu()
        self._save_scheme_library()
        self._toast("已新建方案：%s" % name, "ok")

    def _copy_scheme(self):
        s = self._active_scheme()
        if not s:
            return
        self._update_active_scheme_memory()
        name = self._ask_scheme_name("复制方案", s.get("name", "方案") + " 副本")
        if not name:
            return
        scheme = {"id": "scheme_" + uuid.uuid4().hex[:8], "name": name.strip(),
                  "profile": copy.deepcopy(s.get("profile", {})),
                  "group": copy.deepcopy(s.get("group", {}))}
        self.schemes.append(scheme)
        self.active_scheme_id = scheme["id"]
        self.monitor_profile = MonitorProfile.from_dict(scheme["profile"])
        self.multi_group = normalize_monitor_group(scheme["group"])
        self._apply_scheme_to_ui()
        self._refresh_scheme_menu()
        self._save_scheme_library()
        self._toast("已复制方案：%s" % name, "ok")

    def _rename_scheme(self):
        s = self._active_scheme()
        if not s:
            return
        name = self._ask_scheme_name("重命名方案", s.get("name", ""))
        if not name:
            return
        s["name"] = name.strip()
        self._refresh_scheme_menu()
        self._save_scheme_library()
        self._toast("方案已重命名", "ok")

    def _delete_scheme(self):
        if len(self.schemes) <= 1:
            self._toast("至少保留一个监控方案", "warn")
            return
        s = self._active_scheme()
        if not s:
            return
        if not messagebox.askyesno("删除方案", "确定删除「%s」？" % s.get("name")):
            return
        self.schemes = [x for x in self.schemes if x.get("id") != s.get("id")]
        self.active_scheme_id = self.schemes[0]["id"]
        t = self._active_scheme()
        self.monitor_profile = MonitorProfile.from_dict(t.get("profile", {}))
        self.multi_group = normalize_monitor_group(t.get("group", {}))
        self._apply_scheme_to_ui()
        self._refresh_scheme_menu()
        self._save_scheme_library()
        self._toast("方案已删除", "ok")

    def _export_scheme(self):
        s = self._active_scheme()
        if not s:
            return
        self._update_active_scheme_memory()
        path = filedialog.asksaveasfilename(
            title="导出监控方案", defaultextension=".zip",
            filetypes=[("WizFlow 方案包", "*.zip"), ("JSON", "*.json")],
            initialfile="%s.zip" % s.get("name", "scheme"))
        if not path:
            return
        try:
            data = json.dumps(s, ensure_ascii=False, indent=2)
            if path.lower().endswith(".zip"):
                with tempfile.TemporaryDirectory(prefix="wizflow_scheme_") as td:
                    root = Path(td)
                    (root / "scheme.json").write_text(data, encoding="utf-8")
                    icons = {}
                    for r in (s.get("group", {}) or {}).get("rules", []):
                        for tpl in (r.get("templates") or [r.get("template", "")]):
                            tpl = str(tpl or "")
                            if not tpl:
                                continue
                            src = Path(resolve_image_path(tpl, (ROOT,)))
                            if src.is_file():
                                icons[src.name] = src
                    if icons:
                        (root / "icons").mkdir(exist_ok=True)
                        for name, src in icons.items():
                            shutil.copy2(src, root / "icons" / name)
                    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                        for f in root.rglob("*"):
                            if f.is_file():
                                z.write(f, f.relative_to(root).as_posix())
            else:
                Path(path).write_text(data, encoding="utf-8")
            self._toast("方案已导出：%s" % Path(path).name, "ok")
        except Exception as exc:
            self._toast("导出失败：%s" % exc, "error")

    @staticmethod
    def _file_sha1(path: Path) -> str:
        import hashlib
        h = hashlib.sha1()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def _rewrite_icon_path(self, path, icon_map=None) -> str:
        raw = str(path or "")
        if not raw:
            return ""
        name = Path(raw).name
        mapped = (icon_map or {}).get(name, name)
        return ("icons/" + mapped) if (ICONS_DIR / mapped).is_file() else raw

    def _rewrite_rule_icons(self, rules, icon_map=None) -> int:
        """把导入规则里的绝对/旧路径改写成本机 icons/ 路径；返回缺失数量。"""
        missing = 0
        for r in rules or []:
            if not isinstance(r, dict):
                continue
            tpls = r.get("templates") or ([r.get("template")] if r.get("template") else [])
            out = []
            for t in tpls:
                raw = str(t or "")
                if not raw:
                    continue
                new = self._rewrite_icon_path(raw, icon_map)
                if new == raw and not (ICONS_DIR / Path(raw).name).is_file():
                    missing += 1
                out.append(new)
            if out:
                r["templates"] = out
                r.pop("template", None)
        return missing

    def _import_scheme(self):
        path = filedialog.askopenfilename(
            title="导入监控方案",
            filetypes=[("WizFlow 方案包", "*.zip"), ("JSON", "*.json")])
        if not path:
            return
        missing = 0
        icon_map = {}
        try:
            tmpdir = None
            if zipfile.is_zipfile(path):
                tmpdir = tempfile.TemporaryDirectory(prefix="wizflow_import_")
                root = Path(tmpdir.name)
                with zipfile.ZipFile(path) as z:
                    root_res = root.resolve()
                    for info in z.infolist():
                        name = info.filename.replace("\\", "/")
                        parts = [p for p in name.split("/") if p not in ("", ".")]
                        if not parts or ".." in parts:
                            continue
                        if info.file_size > 50 * 1024 * 1024:
                            continue
                        target = root.joinpath(*parts)
                        try:
                            target.resolve().relative_to(root_res)
                        except Exception:
                            continue
                        if name.endswith("/"):
                            target.mkdir(parents=True, exist_ok=True)
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        total = locals().get("_zip_total", 0)
                        with z.open(info) as src, open(target, "wb") as dst:
                            while True:
                                chunk = src.read(1024 * 1024)
                                if not chunk:
                                    break
                                total += len(chunk)
                                if total > 200 * 1024 * 1024:
                                    raise ValueError("压缩包解压后超过 200MB")
                                dst.write(chunk)
                        _zip_total = total
                scheme_file = root / "scheme.json"
                if not scheme_file.exists():
                    matches = list(root.rglob("scheme.json"))
                    if not matches:
                        raise ValueError("压缩包里没有 scheme.json")
                    scheme_file = matches[0]
                data = json.loads(scheme_file.read_text(encoding="utf-8"))
                icon_dir = scheme_file.parent / "icons"
                if icon_dir.exists():
                    ICONS_DIR.mkdir(parents=True, exist_ok=True)
                    for f in icon_dir.iterdir():
                        if not (f.is_file() and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp")):
                            continue
                        digest = self._file_sha1(f)[:8]
                        target_name = f.name
                        target = ICONS_DIR / target_name
                        if target.exists() and self._file_sha1(target) != self._file_sha1(f):
                            target_name = "%s_%s%s" % (f.stem, digest, f.suffix.lower())
                            target = ICONS_DIR / target_name
                        if not target.exists():
                            shutil.copy2(f, target)
                        icon_map[f.name] = target_name
                group = data.get("group") if isinstance(data, dict) else None
                if isinstance(group, dict):
                    missing += self._rewrite_rule_icons(group.get("rules") or [], icon_map)
                    for rule in group.get("rules") or []:
                        if isinstance(rule, dict):
                            rule["resident"] = False
                profile = data.get("profile") if isinstance(data, dict) else None
                if isinstance(profile, dict):
                    for key in ("template",):
                        raw = str(profile.get(key) or "")
                        if raw:
                            new = self._rewrite_icon_path(raw, icon_map)
                            if new == raw:
                                missing += 1
                            profile[key] = new
            else:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as exc:
            self._toast("导入失败：%s" % exc, "error")
            return
        finally:
            try:
                if tmpdir is not None:
                    tmpdir.cleanup()
            except Exception:
                pass
        if not isinstance(data, dict) or not isinstance(data.get("profile", {}), dict):
            self._toast("文件格式不正确", "warn")
            return
        name = data.get("name") or Path(path).stem
        imported_group = data.get("group", {})
        if isinstance(imported_group, dict):
            for rule in imported_group.get("rules") or []:
                if isinstance(rule, dict):
                    rule["resident"] = False
        scheme = {"id": "scheme_" + uuid.uuid4().hex[:8], "name": name,
                  "profile": data.get("profile", {}),
                  "group": imported_group,
                  "_v2": True}
        self._update_active_scheme_memory()
        self.schemes.append(scheme)
        self.active_scheme_id = scheme["id"]
        self.monitor_profile = MonitorProfile.from_dict(scheme["profile"])
        self.multi_group = normalize_monitor_group(scheme["group"])
        self._apply_scheme_to_ui()
        self._refresh_scheme_menu()
        self._save_scheme_library()
        if missing:
            self._toast("已导入方案：%s；%d 个图标缺失，请补充到 icons/" % (name, missing), "warn")
        else:
            self._toast("已导入方案：%s" % name, "ok")

    def _build_monitor_page(self):
        outer, page = self._new_page()
        self.pages["monitor"] = outer
        page.grid_columnconfigure(0, weight=4, uniform="mon")
        page.grid_columnconfigure(1, weight=3, uniform="mon")
        page.grid_rowconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=0)
        self._init_scheme_library()
        self.region_shot = None
        loading = label(page, "正在加载后台监控页…", 10, theme.MUTED)
        loading.place(relx=0.5, rely=0.96, anchor="center")

        def finish():
            try:
                loading.destroy()
            except Exception:
                pass
            self._finish_page_build("monitor")

        def step_region():
            try:
                self._build_monitor_region_section(page)
            except Exception:
                log("监控页区域构建失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_icons)

        def step_icons():
            try:
                self._build_monitor_icons_section(page)
            except Exception:
                log("监控页图标区构建失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_rules)

        def step_rules():
            try:
                self._build_monitor_rules_section(page)
            except Exception:
                log("监控页规则区构建失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_rule_tools)

        def step_rule_tools():
            try:
                self._build_monitor_rule_tools_section(page)
            except Exception:
                log("监控页规则工具构建失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_rule_filter)

        def step_rule_filter():
            try:
                self._build_monitor_rule_filter_section(page)
            except Exception:
                log("监控页规则筛选构建失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_rule_list)

        def step_rule_list():
            try:
                self._build_monitor_rule_list_section(page)
            except Exception:
                log("监控页规则列表构建失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_rule_data)

        def step_rule_data():
            try:
                self._start_monitor_rules_render()
            except Exception:
                log("监控页规则列表数据加载失败: %s" % traceback.format_exc(), "ERROR")
            self.after(60, step_finish)

        def step_finish():
            finish()

        self.after(16, step_region)

    def _build_monitor_region_section(self, page):
        region = Card(page, "监控场景", "抓屏源 + 场景区域")
        region.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        srow = ctk.CTkFrame(region.body, fg_color="transparent")
        srow.pack(fill="x")
        label(srow, "方案", 10).pack(side="left")
        self.scheme_var = tk.StringVar(value="")
        self.scheme_menu = ctk.CTkOptionMenu(
            srow, variable=self.scheme_var, values=["默认方案"], width=170, height=28,
            fg_color=theme.CARD2, button_color=theme.LINE, font=(theme.FONT, theme.fs(10)),
            command=self._switch_scheme)
        self.scheme_menu.pack(side="left", padx=4)
        self._btn(srow, "新建", self._new_scheme, width=48, height=28).pack(side="left")
        self._btn(srow, "复制", self._copy_scheme, width=48, height=28).pack(side="left", padx=3)
        self._btn(srow, "改名", self._rename_scheme, width=48, height=28).pack(side="left")
        self._btn(srow, "删除", self._delete_scheme, width=48, height=28).pack(side="left", padx=3)
        self._btn(srow, "导入", self._import_scheme, width=48, height=28,
                  color=theme.PURPLE, text_color="white").pack(side="left")
        self._btn(srow, "导出", self._export_scheme, width=48, height=28).pack(side="left", padx=3)
        self._refresh_scheme_menu()

        crow = ctk.CTkFrame(region.body, fg_color="transparent")
        crow.pack(fill="x", pady=(6, 0))
        label(crow, "抓屏方式", 10).pack(side="left")
        self.capture_var = tk.StringVar(value="屏幕")
        ctk.CTkOptionMenu(crow, variable=self.capture_var,
                          values=["屏幕", "窗口", "窗口(GDI)"], width=110, height=28,
                          fg_color=theme.CARD2, button_color=theme.LINE,
                          font=(theme.FONT, theme.fs(10)),
                          command=lambda _v: self._on_capture_mode_change()).pack(side="left", padx=4)
        self.window_btn = self._btn(crow, "选择窗口", self._choose_window, width=84, height=28)
        self.window_btn.pack(side="left", padx=2)
        self.window_label = label(crow, "使用整个屏幕", 9, theme.MUTED)
        self.window_label.pack(side="left", padx=6)

        rrow = ctk.CTkFrame(region.body, fg_color="transparent")
        rrow.pack(fill="x", pady=(6, 0))
        self.region_label = label(rrow, "区域：未选择", 10, theme.TEXT)
        self.region_label.pack(side="left")
        self._region_tip = Tooltip(self.region_label, "")
        self._btn(rrow, "框选区域", lambda: self._pick_region(False), width=80, height=28,
                  color=theme.ACCENT, text_color="#04121f").pack(side="left", padx=6)
        self._btn(rrow, "刷新预览", self._grab_preview, width=76, height=28).pack(side="left")
        self._btn(rrow, "实时预览", self._toggle_scene_preview, width=76, height=28,
                  color=theme.PURPLE, text_color="white").pack(side="left", padx=6)
        label(rrow, "轮询", 9).pack(side="left", padx=(10, 2))
        self.scene_poll_var = tk.StringVar(value=str(self.monitor_profile.poll_ms))
        pe = entry(rrow, width=52, textvariable=self.scene_poll_var)
        pe.pack(side="left")
        pe.bind("<FocusOut>", lambda _e: self._sync_profile())
        label(rrow, "ms", 9).pack(side="left", padx=2)

        self.preview_panel = ImagePanel(region.body, size=(390, 140), text="框选区域后点击刷新预览")
        self.preview_panel.pack(fill="both", expand=True, pady=(8, 0))
        self.preview_stop = None
        self.preview_thread = None
        self.preview_latest = None

    def _build_monitor_icons_section(self, page):
        icons = Card(page, "图标库", "点击查看，规则里选择模板")
        icons.grid(row=1, column=0, sticky="new", padx=(0, 6), pady=(6, 0))
        ih = icons.head
        self._btn(ih, "刷新", self._refresh_icons, width=58).pack(side="right")
        self._btn(ih, "目录", self._open_icons_dir, width=58).pack(side="right", padx=6)
        self._btn(ih, "添加", self._add_icons, width=58, color=theme.OK,
                  text_color="#04121f").pack(side="right")
        # 固定两排图标高度，剩余空间留给监控场景
        self.icons_scroll = AutoScrollFrame(icons.body, height=282)
        self.icons_scroll.pack(fill="x")

    def _build_monitor_rules_section(self, page):
        rules = Card(page, "后台监控", "常驻 = 脚本外运行；也可复制为脚本监控步骤")
        rules.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(6, 0))
        top = ctk.CTkFrame(rules.body, fg_color="transparent")
        top.pack(fill="x")
        ctk.CTkButton(top, text="+ 新建规则", width=92, height=28, fg_color=theme.ACCENT,
                      text_color="#04121f", font=(theme.FONT, theme.fs(10), "bold"),
                      command=self._new_rule).pack(side="left")
        ctk.CTkButton(top, text="高级编辑", width=64, height=28, fg_color=theme.PURPLE,
                      text_color="white", font=(theme.FONT, theme.fs(9)),
                      command=self._open_rules_window).pack(side="left", padx=6)
        self.test_all_button = ctk.CTkButton(
            top, text="测试全部", width=68, height=28, fg_color=theme.CARD2,
            hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
            command=self._test_all_rules)
        self.test_all_button.pack(side="left")
        ctk.CTkButton(top, text="复制整组", width=68, height=28, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
                      command=self._insert_multi_group).pack(side="left", padx=6)
        self.rules_status = label(rules.body, "状态：未启用", 9, theme.MUTED)
        self.rules_status.pack(anchor="w", pady=(6, 2))
        self.multi_label = label(rules.body, "", 9, theme.PURPLE)
        self.multi_label.pack(anchor="w", pady=(0, 4))
        self._monitor_rules_card = rules

    def _build_monitor_rule_tools_section(self, page):
        rules = self._monitor_rules_card
        tools = ctk.CTkFrame(rules.body, fg_color="transparent")
        tools.pack(fill="x", pady=(0, 4))
        ctk.CTkButton(tools, text="导入规则", width=72, height=24, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
                      command=self._import_rules).pack(side="left")
        ctk.CTkButton(tools, text="导出规则", width=72, height=24, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
                      command=self._export_rules).pack(side="left", padx=6)

    def _build_monitor_rule_filter_section(self, page):
        rules = self._monitor_rules_card
        tools2 = ctk.CTkFrame(rules.body, fg_color="transparent")
        tools2.pack(fill="x", pady=(0, 4))
        self.rule_filter_var = tk.StringVar(value="")
        fe = ctk.CTkEntry(tools2, textvariable=self.rule_filter_var, width=80, height=24,
                          placeholder_text="搜索规则", fg_color=theme.CARD,
                          border_color=theme.LINE, font=(theme.FONT, theme.fs(9)))
        fe.pack(side="left")
        self.rule_filter_var.trace_add("write", lambda *_a: self._schedule_rules_refresh())
        ctk.CTkButton(tools2, text="全常驻", width=58, height=24, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
                      command=lambda: self._set_all_resident(True)).pack(side="left", padx=6)
        ctk.CTkButton(tools2, text="全取消", width=58, height=24, fg_color=theme.CARD2,
                      hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
                      command=lambda: self._set_all_resident(False)).pack(side="left")
        self.only_resident_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(tools2, text="常驻", variable=self.only_resident_var, width=48,
                        font=(theme.FONT, theme.fs(9)), checkbox_width=16, checkbox_height=16,
                        command=self._refresh_rules_list).pack(side="left", padx=(8, 0))
        self.only_enabled_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(tools2, text="启用", variable=self.only_enabled_var, width=48,
                        font=(theme.FONT, theme.fs(9)), checkbox_width=16, checkbox_height=16,
                        command=self._refresh_rules_list).pack(side="left", padx=(4, 0))

    def _build_monitor_rule_list_section(self, page):
        rules = self._monitor_rules_card
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("WF.Treeview", background=theme.BG2, fieldbackground=theme.BG2,
                        foreground=theme.TEXT, rowheight=max(24, theme.fs(12)),
                        borderwidth=0, relief="flat", font=(theme.FONT, 10),
                        bordercolor=theme.BG2, lightcolor=theme.BG2, darkcolor=theme.BG2)
        style.configure("WF.Treeview.Heading", background=theme.CARD2, foreground=theme.MUTED,
                        relief="flat", font=(theme.FONT, 10, "bold"), padding=(4, 3),
                        bordercolor=theme.CARD2, lightcolor=theme.CARD2, darkcolor=theme.CARD2)
        style.map("WF.Treeview", background=[("selected", "#1d4ed8")],
                  foreground=[("selected", "#ffffff")])
        wrap = tk.Frame(rules.body, bg=theme.BG2)
        wrap.pack(fill="both", expand=True)
        cols = ("name", "status", "actions", "ops")
        heads = {"name": "规则", "status": "状态", "actions": "动作", "ops": "⋯"}
        widths = {"name": 110, "status": 120, "actions": 180, "ops": 30}
        self._rule_cols = cols
        self._rule_col_mins = {"name": 44, "status": 44, "actions": 56, "ops": 28}
        self._rule_col_weights = {"name": 0.27, "status": 0.25, "actions": 0.48}
        self._rule_col_layout_width = 0
        self._rule_drag = None
        self._rule_drag_job = None
        self.rules_tree = ttk.Treeview(wrap, columns=cols, show="headings",
                                       selectmode="browse", height=12, style="WF.Treeview")
        for col in cols:
            self.rules_tree.heading(col, text=heads[col])
            self.rules_tree.column(col, width=widths[col], minwidth=20,
                                   anchor="center" if col == "ops" else "w",
                                   stretch=False)
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.rules_tree.yview,
                           style="WF.Vertical.TScrollbar")
        self.rules_tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        bind_auto_tree_scrollbar(self.rules_tree, vs)
        self.rules_tree.tag_configure("normal", foreground=theme.TEXT)
        self.rules_tree.tag_configure("resident", foreground=theme.ACCENT)
        self.rules_tree.tag_configure("disabled", foreground=theme.MUTED)
        self.rules_tree.bind("<Configure>", self._fit_rules_columns, add="+")
        drag_tag = "WizFlowRuleDrag%d" % id(self.rules_tree)
        tags = list(self.rules_tree.bindtags())
        if drag_tag not in tags:
            insert_at = tags.index("Treeview") if "Treeview" in tags else len(tags)
            tags.insert(insert_at, drag_tag)
            self.rules_tree.bindtags(tuple(tags))
        self._rule_drag_tag = drag_tag
        self.rules_tree.bind_class(drag_tag, "<ButtonPress-1>",
                                   self._on_rules_column_press, add="+")
        self.rules_tree.bind_class(drag_tag, "<B1-Motion>",
                                   self._on_rules_column_motion, add="+")
        self.rules_tree.bind_class(drag_tag, "<ButtonRelease-1>",
                                   self._on_rules_column_release, add="+")
        self.rules_tree.bind_class(drag_tag, "<Motion>",
                                   self._on_rules_column_cursor, add="+")
        bind_tree_cell_overflow(self.rules_tree)
        self.rules_tree.bind("<Double-1>", self._on_rules_double_click)
        self.rules_tree.bind("<Return>", lambda _e: self._edit_selected_rule())
        self.rules_tree.bind("<Button-3>", self._on_rules_context_menu)
        self.rules_tree.bind("<Button-1>", self._on_rules_click)
        self.rules_tree.bind("<space>", lambda _e: self._toggle_selected_enabled())
        self.rules_tree.bind("<Control-r>", lambda _e: self._toggle_selected_resident())

    def _fit_rules_columns(self, event=None):
        """按 Treeview 可视宽度分配列宽，始终限制在后台监控卡片内。"""
        if not hasattr(self, "rules_tree"):
            return
        if event is not None and getattr(event, "widget", None) is not self.rules_tree:
            return
        try:
            width = int(getattr(event, "width", 0) or self.rules_tree.winfo_width())
            width = max(1, width - 1)
            if width == getattr(self, "_rule_col_layout_width", 0):
                return
            self._rule_col_layout_width = width
            cols = self._rule_cols
            mins = self._rule_col_mins
            if width > sum(mins.values()):
                widths = dict(mins)
                extra = width - sum(mins.values())
                for col in ("name", "status", "actions"):
                    widths[col] += int(extra * self._rule_col_weights[col])
            else:
                weights = {"name": 0.26, "status": 0.24, "actions": 0.42, "ops": 0.08}
                widths = {col: int(width * weights[col]) for col in cols}
            delta = width - sum(widths.values())
            widths["actions"] += delta
            for col in cols:
                self.rules_tree.column(col, width=max(12, int(widths[col])))
            refresh_tree_cell_text(self.rules_tree)
        except Exception:
            pass

    def _rule_separator_column(self, x):
        total = 0
        best = None
        for idx, col in enumerate(self._rule_cols):
            total += int(self.rules_tree.column(col, "width"))
            distance = abs(int(x) - total)
            if best is None or distance < best[0]:
                best = (distance, idx)
            if distance <= 5:
                return idx + 1 if idx + 1 < len(self._rule_cols) else None
        if best and best[0] <= 9 and best[1] + 1 < len(self._rule_cols):
            return best[1] + 1
        return None

    def _on_rules_column_cursor(self, event):
        if not hasattr(self, "rules_tree"):
            return None
        try:
            if self.rules_tree.identify_region(event.x, event.y) != "separator":
                return None
            col_idx = self._rule_separator_column(event.x)
            if col_idx is None or self._rule_cols[col_idx] == "ops":
                self.rules_tree.configure(cursor="")
                return "break"
        except Exception:
            pass
        return None

    def _on_rules_column_press(self, event):
        if not hasattr(self, "rules_tree"):
            return None
        self._rule_drag = None
        try:
            if self.rules_tree.identify_region(event.x, event.y) != "separator":
                return None
            col_idx = self._rule_separator_column(event.x)
            if col_idx is None:
                self.rules_tree.configure(cursor="")
                return "break"
            col = self._rule_cols[col_idx]
            left_col = self._rule_cols[col_idx - 1]
            if col not in ("status", "actions") or left_col not in ("name", "status"):
                self.rules_tree.configure(cursor="")
                return "break"
            widths = {c: int(self.rules_tree.column(c, "width")) for c in self._rule_cols}
            self._rule_drag = {
                "col": col,
                "left_col": left_col,
                "start_x": int(event.x),
                "start_width": widths[col],
                "start_left_width": widths[left_col],
                "min_width": self._rule_col_mins[col],
                "min_left_width": self._rule_col_mins[left_col],
            }
            return "break"
        except Exception:
            self._rule_drag = None
            return None

    def _on_rules_column_motion(self, event):
        drag = self._rule_drag
        if not drag:
            return None
        try:
            col = drag["col"]
            left_col = drag["left_col"]
            delta = drag["start_x"] - int(event.x)
            max_width = drag["start_width"] + (drag["start_left_width"] - drag["min_left_width"])
            width = drag["start_width"] + delta
            width = max(drag["min_width"], min(max_width, width))
            left_width = drag["start_width"] + drag["start_left_width"] - width

            self.rules_tree.column(col, width=width)
            self.rules_tree.column(left_col, width=left_width)
            if self._rule_drag_job is None:
                self._rule_drag_job = self.after_idle(self._refresh_rules_after_resize)
            return "break"
        except Exception:
            return "break"

    def _refresh_rules_after_resize(self):
        self._rule_drag_job = None
        refresh_tree_cell_text(self.rules_tree)

    def _on_rules_column_release(self, _event):
        if not self._rule_drag:
            return None
        self._rule_drag = None
        self._refresh_rules_after_resize()
        return "break"

    def _start_monitor_rules_render(self):
        self._refresh_rules_list()
        self._fit_rules_columns()
        self.after(1000, self._rules_status_tick)

    # ------------------------------------------------------------ 规则列表

    def _schedule_rules_refresh(self):
        try:
            if getattr(self, "_rules_job", None):
                self.after_cancel(self._rules_job)
        except Exception:
            pass
        self._rules_job = self.after(180, self._refresh_rules_list)

    def _rules(self) -> list[dict]:
        return list(self.multi_group.get("rules") or [])

    def _filtered_rules(self):
        from core.actions import action_summary
        rules = self._rules()
        flt = ""
        try:
            flt = self.rule_filter_var.get().strip().lower()
        except Exception:
            pass
        if flt:
            rules = [r for r in rules
                     if flt in str(r.get("name", "")).lower()
                     or any(flt in str(t).lower() for t in (r.get("templates") or [r.get("template", "")]))]
        try:
            if self.only_resident_var.get():
                rules = [r for r in rules if r.get("resident")]
            if self.only_enabled_var.get():
                rules = [r for r in rules if r.get("enabled", True)]
        except Exception:
            pass
        return rules, action_summary

    def _rule_action_text(self, rule, action_summary):
        acts = rule.get("actions") or []
        miss = rule.get("miss_actions") or []
        hit_text = "、".join(action_summary(a) for a in acts[:3])
        miss_text = "、".join(action_summary(a) for a in miss[:2])
        if hit_text and miss_text:
            return "命中: %s / 消失: %s" % (hit_text, miss_text)
        if hit_text:
            return "命中: %s" % hit_text
        if miss_text:
            return "消失: %s" % miss_text
        return "无"

    def _refresh_rules_list(self):
        if not hasattr(self, "rules_tree"):
            return
        selected = self._selected_rule_id()
        clear_tree_cell_data(self.rules_tree)
        for iid in self.rules_tree.get_children():
            self.rules_tree.delete(iid)
        rules, action_summary = self._filtered_rules()
        if not rules:
            insert_tree_row(self.rules_tree, "", "end", iid="__empty__",
                            values=("还没有监控规则", "在列表空白处右键新建规则", "", "⋯"),
                            tags=("disabled",))
            self._refresh_multi_label()
            return
        for rule in rules:
            rid = str(rule.get("id", ""))
            enabled = bool(rule.get("enabled", True))
            resident = bool(rule.get("resident", False))
            tag = "disabled" if not enabled else ("resident" if resident else "normal")
            text_rule = not rule_requires_template(rule)
            rule_label = "%s · P%s" % (rule.get("name", "规则"), rule.get("priority", 5))
            note = str(rule.get("note", "") or "").strip()
            if note:
                rule_label += " · " + note
            insert_tree_row(
                self.rules_tree, "", "end", iid=rid,
                values=(rule_label,
                        "已停用" if not enabled else ("未常驻" if not resident else ("文字匹配" if text_rule else "等待检测")),
                        self._rule_action_text(rule, action_summary),
                        "⋯"),
                tags=(tag,))
        if selected and self.rules_tree.exists(selected):
            self.rules_tree.selection_set(selected)
            self.rules_tree.focus(selected)
        elif self.rules_tree.get_children():
            first = self.rules_tree.get_children()[0]
            if first != "__empty__":
                self.rules_tree.selection_set(first)
                self.rules_tree.focus(first)
        self._refresh_multi_label()

    def _selected_rule_id(self):
        try:
            sel = self.rules_tree.selection()
            return str(sel[0]) if sel else ""
        except Exception:
            return ""

    def _rule_for_id(self, rid):
        return next((r for r in self._rules() if str(r.get("id")) == str(rid)), None)

    def _on_rules_click(self, event):
        try:
            rid = self.rules_tree.identify_row(event.y)
            col = self.rules_tree.identify_column(event.x)
            if rid and col == "#4":
                self.rules_tree.selection_set(rid)
                self.rules_tree.focus(rid)
                self._show_rule_menu(event.x_root, event.y_root, rid)
                return "break"
        except Exception:
            pass
        return None

    def _on_rules_double_click(self, event):
        try:
            if self.rules_tree.identify_column(event.x) == "#4":
                return "break"
            rid = self.rules_tree.identify_row(event.y)
            if rid and rid != "__empty__":
                self.rules_tree.selection_set(rid)
                self.rules_tree.focus(rid)
                self._edit_rule(rid)
                return "break"
        except Exception:
            pass
        return None

    def _on_rules_context_menu(self, event):
        try:
            rid = self.rules_tree.identify_row(event.y)
            if rid and rid != "__empty__":
                self.rules_tree.selection_set(rid)
                self.rules_tree.focus(rid)
                self._show_rule_menu(event.x_root, event.y_root, rid)
            else:
                self._show_rule_menu(event.x_root, event.y_root, "")
            return "break"
        except Exception:
            return None

    def _show_rule_menu(self, x_root, y_root, rid):
        old = getattr(self, "_rule_context_menu", None)
        if old is not None:
            try:
                old.destroy()
            except Exception:
                pass
        menu = tk.Menu(self, tearoff=0, bg=theme.CARD2, fg=theme.TEXT,
                       activebackground=theme.ACCENT, activeforeground="#04121f",
                       relief="flat", bd=0)
        self._rule_context_menu = menu
        rule = self._rule_for_id(rid) if rid else None
        if rule is None:
            menu.add_command(label="新建规则", command=self._new_rule)
            menu.add_command(label="高级编辑", command=self._open_rules_window)
            menu.add_command(label="测试全部", command=self._test_all_rules)
            menu.add_command(label="复制整组", command=self._insert_multi_group)
            menu.add_separator()
            menu.add_command(label="导入规则", command=self._import_rules)
            menu.add_command(label="导出规则", command=self._export_rules)
            menu.add_separator()
            menu.add_command(label="全部设为常驻",
                             command=lambda: self._set_all_resident(True))
            menu.add_command(label="全部取消常驻",
                             command=lambda: self._set_all_resident(False))
        else:
            enabled = bool(rule.get("enabled", True))
            resident = bool(rule.get("resident", False))
            menu.add_separator()
            menu.add_command(label="编辑规则", command=lambda r=rid: self._edit_rule(r))
            menu.add_command(label="停用规则" if enabled else "启用规则",
                             command=lambda r=rid, on=enabled: self._set_rule_flag(r, "enabled", not on))
            menu.add_command(
                label="取消常驻" if resident else "设为常驻",
                state="normal" if enabled else "disabled",
                command=lambda r=rid, on=resident: self._set_rule_flag(r, "resident", not on))
            menu.add_separator()
            menu.add_command(label="复制到脚本", command=lambda r=rid: self._insert_rule(r))
            menu.add_command(label="删除规则", foreground=theme.DANGER,
                             command=lambda r=rid: self._delete_rule(r))
        try:
            menu.tk_popup(int(x_root), int(y_root))
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _edit_selected_rule(self):
        rid = self._selected_rule_id()
        if rid and rid != "__empty__":
            self._edit_rule(rid)

    def _insert_selected_rule(self):
        rid = self._selected_rule_id()
        if rid and rid != "__empty__":
            self._insert_rule(rid)

    def _toggle_selected_enabled(self):
        rid = self._selected_rule_id()
        rule = next((r for r in self._rules() if str(r.get("id")) == rid), None)
        if rule:
            self._set_rule_flag(rid, "enabled", not bool(rule.get("enabled", True)))

    def _toggle_selected_resident(self):
        rid = self._selected_rule_id()
        rule = next((r for r in self._rules() if str(r.get("id")) == rid), None)
        if rule:
            self._set_rule_flag(rid, "resident", not bool(rule.get("resident", False)))

    def _delete_selected_rule(self):
        rid = self._selected_rule_id()
        if rid and rid != "__empty__":
            self._delete_rule(rid)

    def _refresh_multi_label(self):
        try:
            rules = self._rules()
            resident = sum(1 for r in rules if r.get("resident"))
            links = len(self.multi_group.get("links") or [])
            self.multi_label.configure(
                text="规则 %d · 常驻 %d · 关联组 %d · 双击编辑 / ⋯ 操作"
                     % (len(rules), resident, links))
        except Exception:
            pass

    def _ensure_region_shot(self) -> bool:
        region = self.monitor_profile.region
        if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            self._toast("请先框选监控场景区域", "warn")
            return False
        self._sync_profile()
        if self.region_shot is None:
            try:
                self.region_shot = grab(region)
            except Exception as exc:
                self._toast("区域截图失败：%s" % exc, "error")
                return False
        return True

    def _rule_capture_context(self):
        mode = self._capture_mode()
        if mode == "screen":
            return "screen", (0, 0), None
        p = self.monitor_profile
        hwnd = find_window(int(p.window_hwnd or 0), p.window_title,
                           p.window_class, p.window_process)
        if not hwnd:
            self._toast("请先选择抓屏窗口", "warn")
            return None
        client = client_rect_screen(hwnd)
        if client is None:
            self._toast("窗口客户区无效，请重新选择窗口", "warn")
            return None
        return mode, (int(client[0]), int(client[1])), (int(client[2]), int(client[3]))

    def _new_rule(self):
        context = self._rule_capture_context()
        if context is None:
            return
        capture_mode, window_origin, window_size = context
        from .rules_window import RuleDialog
        RuleDialog(self, None, links=self.multi_group.get("links") or [],
                   region=self.multi_group.get("region") or self.monitor_profile.region,
                   default_name="规则%d" % (len(self._rules()) + 1),
                   on_save=self._append_rule, on_template_saved=self._refresh_icons,
                   capture_mode=capture_mode, window_origin=window_origin,
                   window_size=window_size)

    def _append_rule(self, rule):
        g = normalize_monitor_group(self.multi_group)
        g["rules"] = list(g.get("rules") or []) + [rule]
        self._save_multi_group(g)
        self._toast("已新增规则：%s" % rule.get("name"), "ok")

    def _edit_rule(self, rid: str):
        rule = next((r for r in self._rules() if str(r.get("id")) == rid), None)
        if rule is None:
            return
        context = self._rule_capture_context()
        if context is None:
            return
        capture_mode, window_origin, window_size = context
        from .rules_window import RuleDialog
        def save(new):
            g = normalize_monitor_group(self.multi_group)
            g["rules"] = [new if str(r.get("id")) == rid else r for r in g["rules"]]
            self._save_multi_group(g)
            self._toast("规则已保存：%s" % new.get("name"), "ok")
        RuleDialog(self, rule, links=self.multi_group.get("links") or [],
                   region=self.multi_group.get("region") or self.monitor_profile.region,
                   on_save=save, on_template_saved=self._refresh_icons,
                   capture_mode=capture_mode, window_origin=window_origin,
                   window_size=window_size)

    def _delete_rule(self, rid: str):
        rule = next((r for r in self._rules() if str(r.get("id")) == rid), None)
        if not rule:
            return
        if not messagebox.askyesno("删除规则", "确定删除「%s」？" % rule.get("name", "规则")):
            return
        g = normalize_monitor_group(self.multi_group)
        g["rules"] = [r for r in g["rules"] if str(r.get("id")) != rid]
        for link in g.get("links", []):
            link["members"] = [m for m in link.get("members", []) if m != rid]
        self._save_multi_group(g)

    def _set_all_resident(self, value: bool):
        g = normalize_monitor_group(self.multi_group)
        for r in g.get("rules", []):
            r["resident"] = bool(value)
        self._save_multi_group(g, silent=True)
        self._toast("已%s全部规则常驻" % ("开启" if value else "取消"), "ok")

    def _set_rule_flag(self, rid: str, key: str, value: bool):
        g = normalize_monitor_group(self.multi_group)
        blocked = False
        for r in g.get("rules", []):
            if str(r.get("id")) != rid:
                continue
            if key == "enabled":
                r["enabled"] = bool(value)
                if not r["enabled"]:
                    r["resident"] = False
            elif key == "resident":
                if not r.get("enabled", True):
                    r["resident"] = False
                    blocked = bool(value)
                else:
                    r["resident"] = bool(value)
            else:
                r[key] = bool(value)
            break
        self._save_multi_group(g, silent=True)
        if blocked:
            self._toast("规则已停用，启用后才能常驻", "warn")

    def _insert_rule(self, rid: str):
        rule = next((r for r in self._rules() if str(r.get("id")) == rid), None)
        if rule is None:
            return
        g = normalize_monitor_group(self.multi_group)
        g["name"] = rule.get("name", "监控规则")
        g["rules"] = [dict(rule)]
        g["links"] = []
        # 单规则脚本节点默认命中一次后结束；有限超时避免后续轮次漏检时永久卡住。
        apply_exec_policy(g, DEFAULT_EXEC_POLICY)
        # 插入单条规则只写脚本节点，不能用单规则组覆盖当前方案
        self._insert_multi_group(g)

    def _export_rules(self):
        path = filedialog.asksaveasfilename(
            title="导出监控规则", defaultextension=".json",
            initialfile="wizflow_rules.json",
            filetypes=[("JSON", "*.json")])
        if not path:
            return
        data = {
            "app": "WizFlow",
            "version": 2,
            "scene": {
                "region": list(self.monitor_profile.region),
                "capture_mode": self.monitor_profile.capture_mode,
                "poll_ms": int(self.monitor_profile.poll_ms),
            },
            "rules": self.multi_group.get("rules") or [],
            "links": self.multi_group.get("links") or [],
            "on_none_present": self.multi_group.get("on_none_present") or [],
            "note": "规则 JSON 不包含图标文件；跨机器迁移请使用方案导出 zip",
        }
        try:
            Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
            self._toast("已导出 %d 条规则（不含图标；跨机器请用方案导出）" % len(data["rules"]), "ok")
        except Exception as exc:
            self._toast("导出失败：%s" % exc, "error")

    def _import_rules(self):
        path = filedialog.askopenfilename(title="导入监控规则",
                                          filetypes=[("JSON", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as exc:
            self._toast("读取失败：%s" % exc, "error")
            return
        rules = [r for r in (data.get("rules") or []) if isinstance(r, dict)]
        if not rules:
            self._toast("文件里没有规则", "warn")
            return
        replace = messagebox.askyesno(
            "导入监控规则",
            "检测到 %d 条规则。\n\n是 = 覆盖当前规则\n否 = 追加到当前规则" % len(rules))
        g = normalize_monitor_group(self.multi_group)
        if replace:
            g["rules"] = []
            g["links"] = []
            g["on_none_present"] = []
        id_map = {}
        missing = 0
        existing = {str(r.get("id")) for r in g.get("rules", [])}
        for raw in rules:
            r = dict(raw)
            missing += self._rewrite_rule_icons([r])
            old = str(r.get("id", ""))
            rid = "rule_" + uuid.uuid4().hex[:8]
            while rid in existing:
                rid = "rule_" + uuid.uuid4().hex[:8]
            existing.add(rid)
            r["id"] = rid
            if old:
                id_map[old] = rid
            group_id = str(r.get("group", "") or "")
            if group_id:
                r["group"] = ""
            g.setdefault("rules", []).append(r)
        link_map = {}
        for raw in (data.get("links") or []):
            if not isinstance(raw, dict):
                continue
            l = dict(raw)
            old = str(l.get("id", ""))
            lid = "g_" + uuid.uuid4().hex[:8]
            l["id"] = lid
            l["members"] = [id_map[m] for m in (l.get("members") or []) if m in id_map]
            if not l["members"]:
                continue
            if old:
                link_map[old] = lid
            g.setdefault("links", []).append(l)
        # 重新绑定规则到新组
        for raw in rules:
            old_rule = str(raw.get("id", ""))
            old_group = str(raw.get("group", "") or "")
            if old_rule in id_map and old_group in link_map:
                for r in g["rules"]:
                    if r.get("id") == id_map[old_rule]:
                        r["group"] = link_map[old_group]
                        break
        if replace and data.get("on_none_present"):
            g["on_none_present"] = [a for a in data["on_none_present"] if isinstance(a, dict)]
        self._save_multi_group(g)
        if missing:
            self._toast("已导入 %d 条规则；%d 个图标缺失（JSON 不含图标）" % (len(rules), missing), "warn")
        else:
            self._toast("已导入 %d 条规则" % len(rules), "ok")

    def _test_all_rules(self):
        if getattr(self, "_test_all_running", False):
            return
        group = copy.deepcopy(normalize_monitor_group(self.multi_group))
        region = group.get("region") or []
        if not valid_region(region):
            self._toast("监控规则还没有有效选区", "warn")
            return
        self._test_all_running = True
        try:
            self.test_all_button.configure(state="disabled", text="测试中…")
        except Exception:
            pass
        self._toast("正在后台测试全部规则，OCR 不会阻塞界面…")

        def work():
            source = None
            try:
                source = make_source(group)
                origin = (0, 0) if getattr(source, "mode", "screen") == "screen" else source.origin
                frame = source.grab(region)
                if frame is None or frame.size == 0:
                    raise ValueError("抓到空画面")
                matcher = TemplateMatcher()
                results = []
                clipboard_text = None
                clipboard_loaded = False
                for rule in group.get("rules", []):
                    name = str(rule.get("name", "规则"))
                    text_rule = not rule_requires_template(rule)
                    templates = rule.get("templates") or rule.get("template")
                    if not text_rule and not templates:
                        results.append({"name": name, "status": "跳过", "score": None,
                                        "threshold": float(rule.get("threshold", 0.85)),
                                        "detail": "未配置图标"})
                        continue
                    if rule_needs_clipboard(rule) and not clipboard_loaded:
                        clipboard_text = read_clipboard_text()
                        clipboard_loaded = True
                    threshold = 1.0 if text_rule else float(rule.get("threshold", 0.85))
                    res = match_rule(matcher, frame, region,
                                     resolve_rule_templates(rule, (ROOT,)), origin,
                                     clipboard_text=clipboard_text)
                    if res.error:
                        results.append({"name": name, "status": "错误", "score": 0.0,
                                        "threshold": threshold, "detail": res.error})
                        continue
                    matched = res.score >= threshold
                    detail = ""
                    if text_rule:
                        detail = "OCR：%s" % (res.ocr_text[:100] if res.ocr_text else "未识别到文字")
                    results.append({"name": name,
                                    "status": "命中" if matched else "未命中",
                                    "score": float(res.score), "threshold": threshold,
                                    "detail": detail})
                return results
            finally:
                if source is not None:
                    try:
                        source.close()
                    except Exception:
                        pass

        def restore():
            self._test_all_running = False
            try:
                if self.winfo_exists():
                    self.test_all_button.configure(state="normal", text="测试全部")
            except Exception:
                pass

        def done(results):
            restore()
            if not results:
                self._toast("没有可测试的规则", "warn")
                return
            hit = sum(1 for r in results if r["status"] == "命中")
            miss = sum(1 for r in results if r["status"] == "未命中")
            skipped = sum(1 for r in results if r["status"] == "跳过")
            errors = sum(1 for r in results if r["status"] == "错误")
            summary = "命中 %d 条，未命中 %d 条" % (hit, miss)
            if skipped:
                summary += "，跳过 %d 条" % skipped
            if errors:
                summary += "，错误 %d 条" % errors
            self._toast("测试完成：" + summary, "ok" if not miss else "warn")
            detail_lines = []
            for item in results:
                if item["status"] in ("跳过", "错误"):
                    detail_lines.append("%s  %s（%s）" %
                                        (item["status"], item["name"], item["detail"]))
                elif item["detail"]:
                    detail_lines.append("%s  %s  %s" %
                                        (item["status"], item["name"], item["detail"]))
                else:
                    detail_lines.append("%s  %s  匹配度 %.3f  阈值 %.3f" %
                                        (item["status"], item["name"],
                                         item["score"], item["threshold"]))
            messagebox.showinfo("测试全部结果\n\n" + summary,
                                "\n".join(detail_lines), parent=self)

        def error(exc, _trace=""):
            restore()
            self._toast("测试失败：%s" % exc, "error")

        def timeout():
            restore()
            self._toast("测试全部超时，OCR 或图像匹配未在 65 秒内返回", "error")

        BackgroundTask(self, work, done, error, timeout, timeout_ms=65000)

    @staticmethod
    def _fmt_duration(seconds) -> str:
        s = max(0, int(seconds or 0))
        if s < 60:
            return "%ds" % s
        if s < 3600:
            return "%dm %02ds" % (s // 60, s % 60)
        if s < 86400:
            return "%dh %02dm" % (s // 3600, (s % 3600) // 60)
        return "%dd %02dh" % (s // 86400, (s % 86400) // 3600)

    def _rules_status_tick(self):
        try:
            engine = getattr(self, "rules_engine", None)
            rules = self._rules()
            resident = [r for r in rules if r.get("resident") and r.get("enabled", True)]
            statuses = {s.get("id"): s for s in (engine.status() if engine else [])}
            present = sum(1 for s in statuses.values() if s.get("present"))
            errors = [s for s in statuses.values() if s.get("error")]
            if not resident:
                text, color = "状态：没有常驻规则", theme.MUTED
            elif errors:
                text, color = "状态：常驻 %d 条 · %d 条异常" % (len(resident), len(errors)), theme.WARN
            else:
                text, color = ("状态：常驻 %d 条 · %d 个图案存在 · 抓屏 %.1fms"
                               % (len(resident), present,
                                  float(getattr(engine, "grab_ms", 0.0)))), theme.ACCENT
            self.rules_status.configure(text=text, text_color=color)
            by_id = {str(r.get("id")): r for r in rules}
            tree = getattr(self, "rules_tree", None)
            if tree is not None:
                for rid in tree.get_children():
                    if rid == "__empty__" or not tree.exists(rid):
                        continue
                    rule = by_id.get(str(rid))
                    if rule is None or not rule.get("enabled", True):
                        text = "已停用"
                        tag = "disabled"
                    elif not rule.get("resident"):
                        text = "未常驻"
                        tag = "normal"
                    else:
                        st = statuses.get(str(rid))
                        if not st:
                            text, tag = "未常驻", "normal"
                        elif st.get("error"):
                            text, tag = "异常：%s" % str(st["error"])[:28], "disabled"
                        elif st.get("present"):
                            text, tag = ("命中 %.2f · %s" % (
                                float(st.get("score", 0)),
                                self._fmt_duration(st.get("present_s", 0))), "resident")
                        else:
                            text, tag = ("监控中 %.2f · %s" % (
                                float(st.get("score", 0)),
                                self._fmt_duration(st.get("absent_s", 0))), "resident")
                    tree.set(rid, "status", text)
                    tree.item(rid, tags=(tag,))
        except Exception:
            pass
        self.after(1000, self._rules_status_tick)

    # ------------------------------------------------------------ 区域/图标
    def _capture_mode(self) -> str:
        return {"屏幕": "screen", "窗口": "window", "窗口(GDI)": "window_gdi"}.get(
            self.capture_var.get(), "screen")

    def _on_capture_mode_change(self, initial=False):
        mode = self._capture_mode()
        old = self.monitor_profile.capture_mode
        if mode != old and ("screen" in (mode, old)):
            # 屏幕坐标与窗口客户区坐标不能混用，切换时清空区域
            self.monitor_profile.region = [0, 0, 0, 0]
            self.region_shot = None
        self.monitor_profile.capture_mode = mode
        try:
            self.window_btn.configure(state="normal" if mode != "screen" else "disabled")
        except Exception:
            pass
        self._refresh_window_label()
        self._refresh_region_label()
        if not initial:
            self._sync_profile()

    def _choose_window(self):
        WindowPicker(self, on_pick=self._on_window_picked)

    def _on_window_picked(self, w):
        p = self.monitor_profile
        if p.capture_mode == "screen":
            p.capture_mode = "window"
            self.capture_var.set("窗口")
        p.window_title = w.title
        p.window_class = w.class_name
        p.window_process = w.process
        p.window_hwnd = w.hwnd
        p.region = [0, 0, w.width, w.height]
        self.region_shot = None
        self._refresh_window_label()
        self._refresh_region_label()
        self._sync_profile()
        self._toast("已绑定窗口：%s" % w.title, "ok")
        if window_is_fullscreen(int(w.hwnd)):
            self._toast("检测到无边框全屏窗口，独占全屏可能抓到黑屏；建议改用窗口化 / 无边框窗口模式", "warn")
        self._grab_preview()

    def _refresh_window_label(self):
        p = self.monitor_profile
        mode = self._capture_mode()
        if mode == "screen":
            self.window_label.configure(text="使用整个屏幕", text_color=theme.MUTED)
            return
        if p.window_title or p.window_process:
            self.window_label.configure(text="%s (%s)" % (p.window_title or "(无标题)",
                                                          p.window_process or "未知进程"),
                                        text_color=theme.TEXT)
        else:
            self.window_label.configure(text="未选择窗口", text_color=theme.WARN)

    def _refresh_region_label(self):
        r = self.monitor_profile.region
        if len(r) == 4 and r[2] > 0 and r[3] > 0:
            prefix = "窗口内" if self._capture_mode() != "screen" else "区域"
            self.region_label.configure(text="%s：%d × %d" % (prefix, r[2], r[3]))
            try:
                self._region_tip.set_text("X=%d  Y=%d  宽=%d  高=%d"
                                          % (r[0], r[1], r[2], r[3]))
            except Exception:
                pass
        else:
            self.region_label.configure(text="区域：未选择")
            try:
                self._region_tip.set_text("先在画面上框选监控区域")
            except Exception:
                pass

    def _new_source(self):
        return make_source(self.monitor_profile.to_dict())

    def _pick_region(self, capture: bool = False):
        def restore():
            try:
                self.deiconify()
                self.lift()
                self.focus_force()
                self.attributes("-topmost", True)
                self.after(200, lambda: self.attributes("-topmost", False))
            except Exception:
                pass

        mode = self._capture_mode()
        origin = (0, 0)
        client = None
        if mode != "screen":
            hwnd = find_window(int(self.monitor_profile.window_hwnd or 0),
                               self.monitor_profile.window_title,
                               self.monitor_profile.window_class,
                               self.monitor_profile.window_process)
            if not hwnd:
                self._toast("请先选择窗口", "warn")
                return
            client = client_rect_screen(hwnd)
            if client is None:
                self._toast("窗口客户区无效", "warn")
                return
            origin = (client[0], client[1])
        r = self.monitor_profile.region
        initial = None
        if len(r) == 4 and r[2] > 0 and r[3] > 0:
            initial = [origin[0] + r[0], origin[1] + r[1], r[2], r[3]]

        def done(rect, do_capture=False):
            restore()
            if mode != "screen" and client:
                rel = [int(rect[0]) - origin[0], int(rect[1]) - origin[1],
                       int(rect[2]), int(rect[3])]
                rel[0] = max(0, min(rel[0], client[2] - 1))
                rel[1] = max(0, min(rel[1], client[3] - 1))
                rel[2] = max(1, min(rel[2], client[2] - rel[0]))
                rel[3] = max(1, min(rel[3], client[3] - rel[1]))
                self.monitor_profile.region = rel
            else:
                self.monitor_profile.region = [int(v) for v in rect]
            self._refresh_region_label()
            self._sync_profile()
            self._grab_preview()
            if do_capture:
                self.after(350, self._capture_icon)

        def cancelled():
            restore()

        try:
            self.iconify()
        except Exception:
            pass
        self.after(160, lambda: RegionPicker(self, rect=initial,
                                             on_confirm=done, on_cancel=cancelled))

    def _save_multi_group(self, group, silent: bool = False):
        g = normalize_monitor_group(group)
        p = self.monitor_profile
        if g.get("rules") and valid_region(g.get("region")):
            p.region = list(g["region"])
        else:
            g["region"] = list(p.region)
        g["capture_mode"] = p.capture_mode
        g["window_title"] = p.window_title
        g["window_class"] = p.window_class
        g["window_process"] = p.window_process
        g["window_hwnd"] = int(p.window_hwnd or 0)
        g["poll_ms"] = max(20, int(p.poll_ms or 150))
        self.multi_group = g
        self.cfg.set("multi_monitor", self.multi_group)
        self.cfg.set("monitor", p.to_dict())
        try:
            self._update_active_scheme_memory()
            self.cfg.set("monitor_schemes", self.schemes)
            self.cfg.set("active_scheme", self.active_scheme_id)
        except Exception:
            pass
        self.cfg.save()
        self._refresh_multi_label()
        self._refresh_rules_list()
        if not silent:
            self._toast("监控规则已保存：%d 条规则" % len(self.multi_group.get("rules", [])), "ok")

    def _open_rules_window(self, group=None, on_save=None, show_policy=False):
        region = self.monitor_profile.region
        if group is None:
            if not self._ensure_region_shot():
                return
            self.multi_group["region"] = [int(v) for v in region]
            GlobalRulesWindow(self, self.multi_group, self.region_shot, region,
                              on_save=self._save_multi_group,
                              on_template_saved=self._refresh_icons)
            return
        edit_group = normalize_monitor_group(copy.deepcopy(group), scope="node")
        scheme = edit_group.get("scheme_name") or ""
        if not scheme:
            active = self._active_scheme()
            scheme = active.get("name", "") if active else ""
        NodeRulesWindow(self, edit_group, on_apply=on_save, scheme_hint=scheme)

    def _insert_multi_group(self, group=None, policy=None):
        if getattr(self, "_editing", False):
            self._toast("编辑事件中不能插入，请先保存或退出编辑", "warn")
            return
        g = normalize_monitor_group(group or self.multi_group, scope="background")
        if policy is None:
            initial = g.get("exec_policy") or DEFAULT_EXEC_POLICY
            dlg = MonitorPolicyDialog(
                self, title="复制监控步骤到脚本",
                rule_name=g.get("name", "监控组"), policy=initial,
                confirm_text="复制")
            self.wait_window(dlg)
            policy = dlg.result
            if policy is None:
                return
        apply_exec_policy(g, policy)
        g["region"] = [int(v) for v in self.monitor_profile.region]
        g["capture_mode"] = self.monitor_profile.capture_mode
        g["window_title"] = self.monitor_profile.window_title
        g["window_class"] = self.monitor_profile.window_class
        g["window_process"] = self.monitor_profile.window_process
        g["window_hwnd"] = int(self.monitor_profile.window_hwnd or 0)
        g["poll_ms"] = max(20, int(self.monitor_profile.poll_ms or 150))
        if not g.get("rules"):
            self._toast("规则集为空，请先添加图标规则", "warn")
            return
        resident = [r for r in g.get("rules", [])
                    if r.get("resident") and r.get("enabled", True)]
        if resident:
            self._toast("注意：%d 条规则为常驻，脚本播放时可能与后台同时触发"
                        % len(resident), "warn")
        if not self.script_path:
            self.script_path = new_script_path()
            self._refresh_scripts(select=self.script_path)
        node = normalize_monitor_group(g, scope="node")
        ev = group_to_event(node)
        s = self._active_scheme()
        source = dict(ev.get("source") or {})
        if s:
            source["scheme_id"] = s.get("id", "")
            source["scheme_name"] = s.get("name", "")
            ev["scheme_id"] = source["scheme_id"]
            ev["scheme_name"] = source["scheme_name"]
        source["rule_ids"] = [str(r.get("id", "")) for r in node.get("rules") or []]
        source["copied_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        ev["source"] = source
        if not self._add_event(ev):
            return
        if not self._save_script(silent=True):
            return
        self._show_page("record")
        self._toast("监控步骤已复制到脚本：%d 条规则" % len(g["rules"]), "ok")

    def _pause_scene_preview(self):
        if self.preview_stop is not None and not self.preview_stop.is_set():
            self.preview_stop.set()
        self.preview_stop = None
        self.preview_thread = None

    def _toggle_scene_preview(self):
        if self.preview_stop is not None and not self.preview_stop.is_set():
            self.preview_stop.set()
            self.preview_stop = None
            self.preview_thread = None
            self._toast("实时预览已停止", "info")
            return
        region = self.monitor_profile.region
        if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            self._toast("请先框选监控场景区域", "warn")
            return
        self._sync_profile()
        self._preview_render_size = (
            max(1, self.preview_panel.winfo_width()),
            max(1, self.preview_panel.winfo_height()))
        self.preview_stop = threading.Event()
        self.preview_thread = threading.Thread(target=self._scene_preview_loop,
                                               args=(self.preview_stop,), daemon=True)
        self.preview_thread.start()
        self._toast("实时预览已启动", "ok")
        self.after(120, self._scene_preview_tick)

    def _scene_preview_loop(self, stop):
        source = None
        region = [int(v) for v in self.monitor_profile.region]
        try:
            source = make_source(self.multi_group)
            origin = (0, 0) if getattr(source, "mode", "screen") == "screen" else source.origin
            last_emit = 0.0
            last_text_at = {}
            while not stop.is_set():
                try:
                    frame = source.grab(region)
                except Exception:
                    stop.wait(0.5)
                    continue
                vis = frame.copy()
                clipboard_text = None
                clipboard_loaded = False
                for rule in self._rules():
                    text_rule = not rule_requires_template(rule)
                    if not rule.get("enabled", True) or (not text_rule and not (rule.get("templates") or rule.get("template"))):
                        continue
                    rid = str(rule.get("id", ""))
                    now_rule = time.monotonic()
                    if text_rule and now_rule - last_text_at.get(rid, 0.0) < 0.8:
                        continue
                    if text_rule:
                        last_text_at[rid] = now_rule
                    if rule_needs_clipboard(rule) and not clipboard_loaded:
                        clipboard_text = read_clipboard_text()
                        clipboard_loaded = True
                    try:
                        res = match_rule(self.matcher, frame, region,
                                         resolve_rule_templates(rule, (ROOT,)), origin,
                                         clipboard_text=clipboard_text)
                        threshold = 1.0 if text_rule else float(rule.get("threshold", 0.85))
                        if not res.error and res.score >= threshold:
                            x = int(res.x) - region[0]
                            y = int(res.y) - region[1]
                            cv2.rectangle(vis, (x, y), (x + res.w, y + res.h),
                                          (0, 220, 255), 2)
                            cv2.putText(vis, "%s %.2f" % (rule.get("name", "规则"), res.score),
                                        (x, max(14, y - 6)), cv2.FONT_HERSHEY_SIMPLEX,
                                        0.5, (0, 220, 255), 1, cv2.LINE_AA)
                    except Exception:
                        continue
                now = time.monotonic()
                if now - last_emit >= 0.18:
                    pil = to_ctk_image(vis)
                    pw, ph = getattr(self, "_preview_render_size", self.preview_panel.size)
                    iw, ih = pil.size
                    scale = min(pw / max(1, iw), ph / max(1, ih), 1.0)
                    if scale < 1.0:
                        pil = pil.resize((max(1, int(iw * scale)),
                                          max(1, int(ih * scale))), Image.BILINEAR)
                    self.preview_latest = pil
                    last_emit = now
                stop.wait(max(0.05, int(self.multi_group.get("poll_ms", 150)) / 1000.0))
        except Exception as exc:
            log("实时预览失败: %s" % exc, "WARN")
        finally:
            if source is not None:
                try:
                    source.close()
                except Exception:
                    pass

    def _scene_preview_tick(self):
        if self.preview_latest is not None:
            try:
                self.preview_panel.show_pil_prepared(self.preview_latest)
            except Exception:
                pass
            self.preview_latest = None
        if self.preview_thread is not None and self.preview_thread.is_alive():
            self.after(120, self._scene_preview_tick)

    def _grab_preview(self):
        region = self.monitor_profile.region
        if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            self._toast("请先框选监控区域", "warn")
            return
        source = None
        try:
            source = self._new_source()
            frame = source.grab(region)
            self.region_shot = frame.copy()
            if self.monitor_profile.template:
                pr = probe(self.matcher, self.monitor_profile, source)
                frame = annotate(frame, self.monitor_profile, pr)
                self.live_score_label.configure(text="%.3f" % pr.score,
                                                text_color=theme.OK if pr.matched else theme.MUTED)
            self.preview_panel.show_pil(to_ctk_image(frame))
            self._toast("预览已刷新", "ok")
        except Exception as exc:
            self._toast("预览失败: %s" % exc, "error")
        finally:
            if source is not None:
                source.close()

    def _capture_icon(self):
        region = self.monitor_profile.region
        if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
            self._toast("请先框选监控区域", "warn")
            return
        if self.region_shot is None:
            source = None
            try:
                source = self._new_source()
                self.region_shot = source.grab(region)
            except Exception as exc:
                self._toast("抓取区域截图失败: %s" % exc, "error")
                return
            finally:
                if source is not None:
                    source.close()
        name = "icon_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        IconCropDialog(self, self.region_shot, region, name,
                       default_crop=None, on_save=self._on_icon_saved)

    def _on_icon_saved(self, path: Path, crop_rect=None):
        img = load_image(path)
        if img is not None:
            self.preview_panel.show_pil(to_ctk_image(self.region_shot if self.region_shot is not None else img))
        self._select_icon(path)
        self._refresh_icons()
        self._toast("图标已保存：%s（裁剪 %s）" % (path.name, crop_rect or ""), "ok")

    def _icon_rel(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
        except Exception:
            return str(path)

    def _refresh_icons(self):
        if not hasattr(self, "icons_scroll"):
            self._icons_refresh_pending = True
            return
        self._icons_refresh_pending = False
        try:
            if getattr(self, "_icon_load_job", None):
                self.after_cancel(self._icon_load_job)
        except Exception:
            pass
        self._icon_load_job = None
        for child in list(self.icons_scroll.inner.winfo_children()):
            child.destroy()
        self._icon_imgs.clear()
        files = []
        for ext in ("*.png", "*.jpg", "*.jpeg", "*.bmp"):
            files.extend(ICONS_DIR.glob(ext))
        files = sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)
        self._icon_files = files
        self._icon_render_pos = 0
        self._icon_render_gen = getattr(self, "_icon_render_gen", 0) + 1
        self._icon_old_cache = getattr(self, "_icon_cache", {}) or {}
        self._icon_cache_new = {}
        if not files:
            ctk.CTkLabel(self.icons_scroll.inner,
                         text="还没有图标\n在左侧框选区域后点「添加」",
                         font=(theme.FONT, theme.fs(10)), text_color=theme.MUTED,
                         justify="left").grid(row=0, column=0, columnspan=3,
                                              sticky="w", padx=8, pady=8)
            self._icon_cache = {}
            return
        self._load_icon_batch(self._icon_render_gen)

    def _load_icon_batch(self, generation):
        if generation != getattr(self, "_icon_render_gen", -1):
            return
        self._icon_load_job = None
        if not hasattr(self, "icons_scroll"):
            return
        files = getattr(self, "_icon_files", [])
        start = getattr(self, "_icon_render_pos", 0)
        end = min(start + 12, len(files))
        for i in range(start, end):
            path = files[i]
            try:
                st = path.stat()
                key = (str(path), round(float(st.st_mtime), 3), int(st.st_size))
                cimg = self._icon_old_cache.get(key)
                if cimg is None:
                    img = Image.open(path).convert("RGB")
                    img.thumbnail((56, 56), Image.LANCZOS)
                    box = Image.new("RGB", (64, 64), theme.CARD2)
                    box.paste(img, ((64 - img.width) // 2, (64 - img.height) // 2))
                    cimg = ctk.CTkImage(light_image=box, dark_image=box, size=(64, 64))
                self._icon_cache_new[key] = cimg
                self._icon_imgs.append(cimg)
            except Exception:
                cimg = None
            selected = bool(self.monitor_profile.template) and \
                Path(self.monitor_profile.template).name == path.name
            cell = ctk.CTkFrame(self.icons_scroll.inner, fg_color="transparent")
            cell.grid(row=i // 5, column=i % 5, padx=3, pady=3, sticky="nsew")
            b = ctk.CTkButton(cell, text=path.stem[:12], image=cimg,
                              compound="top", width=88, height=96, fg_color=theme.CARD2,
                              hover_color=theme.LINE, font=(theme.FONT, theme.fs(9)),
                              border_width=1,
                              border_color=theme.ACCENT if selected else theme.LINE,
                              command=lambda p=path: self._select_icon(p))
            b.pack(fill="x", padx=4, pady=(4, 0))
            ctk.CTkButton(cell, text="删除", width=88, height=20, fg_color=theme.DANGER,
                          text_color="white", font=(theme.FONT, theme.fs(8)),
                          command=lambda p=path: self._delete_icon_file(p)).pack(
                fill="x", padx=4, pady=(3, 0))
        self._icon_render_pos = end
        for c in range(5):
            self.icons_scroll.inner.grid_columnconfigure(c, weight=1)
        if end < len(files):
            self._icon_load_job = self.after(
                120, lambda g=generation: self._load_icon_batch(g))
        else:
            self._icon_cache = self._icon_cache_new
            self._icon_old_cache = {}

    def _select_icon(self, path: Path):
        self._selected_icon = str(path)
        self._refresh_icons()

    def _add_icons(self):
        if not self._ensure_region_shot():
            return
        name = "icon_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        IconCropDialog(self, self.region_shot, self.monitor_profile.region, name,
                       default_crop=None, on_save=self._on_icon_saved)

    def _delete_icon_file(self, path: Path):
        path = Path(path)
        if not path.exists():
            return
        if not messagebox.askyesno("删除图标", "确定删除 %s？" % path.name):
            return
        try:
            path.unlink()
        except Exception as exc:
            self._toast("删除失败: %s" % exc, "error")
            return
        if str(path) == getattr(self, "_selected_icon", ""):
            self._selected_icon = ""
        if self.monitor_profile.template and \
                Path(self.monitor_profile.template).name == path.name:
            self.monitor_profile.template = ""
            self._sync_profile()
        self._refresh_icons()
        self._toast("图标已删除", "ok")

    # ------------------------------------------------------------ 参数/监控
    def _refresh_monitor_script_menu(self):
        if not hasattr(self, "run_script_menu"):
            return
        names = ["（不运行）"] + [p.name for p in list_scripts()]
        self.run_script_menu.configure(values=names)
        cur = self.monitor_profile.run_script
        if cur:
            name = Path(cur).name
            self.run_script_var.set(name if name in names else "（不运行）")
        else:
            self.run_script_var.set("（不运行）")
        if self.monitor_profile.script_anchor:
            self.anchor_x_var.set(str(self.monitor_profile.script_anchor[0]))
            self.anchor_y_var.set(str(self.monitor_profile.script_anchor[1]))


    def _on_threshold(self):
        v = float(self.threshold_var.get())
        self.threshold_label.configure(text="%.2f" % v)
        self.monitor_profile.threshold = v
        self._sync_profile()

    def _on_hit_action_change(self, initial=False):
        if not hasattr(self, "mouse_frame"):
            return
        action = self.hit_action_var.get()
        self.mouse_frame.grid_remove()
        self.key_frame.grid_remove()
        self.script_frame.grid_remove()
        if action == "脚本操作":
            self.script_frame.grid()
        elif action == "键盘操作":
            self.key_frame.grid()
        else:
            self.mouse_frame.grid()
        if not initial:
            self._sync_profile()

    def _refresh_fixed_label(self):
        try:
            x = int(float(self.fixed_x_var.get() or 0))
            y = int(float(self.fixed_y_var.get() or 0))
            if x == 0 and y == 0:
                self.fixed_label.configure(text="未选择位置")
            else:
                self.fixed_label.configure(text="X=%d Y=%d" % (x, y))
        except Exception:
            pass

    def _pick_fixed_point(self):
        PointPicker(self, on_pick=self._on_fixed_point)

    def _on_fixed_point(self, x, y):
        self.fixed_x_var.set(str(int(x)))
        self.fixed_y_var.set(str(int(y)))
        self._refresh_fixed_label()
        self._sync_profile()

    def _record_key_combo(self):
        try:
            if self.hotkeys:
                self.hotkeys.stop()
                self.hotkeys.join(timeout=0.4)
        except Exception:
            pass
        KeyRecordDialog(self, on_done=self._on_key_recorded,
                        initial=self.key_combo_var.get())

    def _on_key_recorded(self, combo):
        if combo:
            self.key_combo_var.set(combo)
        try:
            self._start_hotkeys()
        except Exception:
            pass
        self._sync_profile()

    def _on_mouse_button_change(self, initial=False):
        if not hasattr(self, "click_style_menu"):
            return
        is_wheel = self.button_var.get() == "滚轮"
        values = CLICK_STYLES + WHEEL_STYLES if is_wheel else CLICK_STYLES
        self.click_style_menu.configure(values=values)
        if self.click_style_var.get() not in values:
            self.click_style_var.set(values[0])
        if self.click_style_var.get() in WHEEL_STYLES:
            self.wheel_frame.pack(fill="x", padx=8, pady=2)
        else:
            self.wheel_frame.pack_forget()
        if not initial:
            self._sync_profile()

    def _on_click_style_change(self, initial=False):
        if not hasattr(self, "wheel_frame"):
            return
        style = self.click_style_var.get()
        if style in WHEEL_STYLES:
            self.button_var.set("滚轮")
            self.click_style_menu.configure(values=CLICK_STYLES + WHEEL_STYLES)
            self.wheel_frame.pack(fill="x", padx=8, pady=2)
        else:
            values = CLICK_STYLES + WHEEL_STYLES if self.button_var.get() == "滚轮" else CLICK_STYLES
            self.click_style_menu.configure(values=values)
            self.wheel_frame.pack_forget()
        if not initial:
            self._sync_profile()

    def _on_click_mode_change(self, initial=False):
        if not hasattr(self, "fixed_frame"):
            return
        mode = self.click_mode_var.get()
        self.fixed_frame.pack_forget()
        self.follow_frame.pack_forget()
        if mode == "固定位置":
            self.fixed_frame.pack(side="left", padx=4)
        elif mode == "偏移跟随":
            self.follow_frame.pack(side="left", padx=4)
        if not initial:
            self._sync_profile()

    def _sync_profile(self):
        p = self.monitor_profile
        p.capture_mode = self._capture_mode()
        try:
            p.poll_ms = max(20, int(float(self.scene_poll_var.get() or 150)))
        except Exception:
            pass
        g = dict(self.multi_group or {})
        g["region"] = list(p.region)
        g["capture_mode"] = p.capture_mode
        g["window_title"] = p.window_title
        g["window_class"] = p.window_class
        g["window_process"] = p.window_process
        g["window_hwnd"] = int(p.window_hwnd or 0)
        g["poll_ms"] = p.poll_ms
        self.multi_group = normalize_monitor_group(g)
        self.cfg.set("monitor", p.to_dict())
        self.cfg.set("multi_monitor", self.multi_group)
        try:
            self._update_active_scheme_memory()
            self.cfg.set("monitor_schemes", self.schemes)
            self.cfg.set("active_scheme", self.active_scheme_id)
        except Exception:
            pass
        self.cfg.save()
        self._refresh_window_label()
        self._refresh_region_label()

    def _test_match(self):
        self._sync_profile()
        ok, err = self.monitor_profile.valid()
        if not ok:
            self._toast(err, "warn")
            return
        try:
            pr = probe(self.matcher, self.monitor_profile)
        except Exception as exc:
            self._toast("匹配失败: %s" % exc, "error")
            return
        self.live_score_label.configure(text="%.3f" % pr.score,
                                        text_color=theme.OK if pr.matched else theme.WARN)
        self.live_bar.set(pr.score)
        if pr.frame is not None:
            self.preview_panel.show_pil(to_ctk_image(annotate(pr.frame, self.monitor_profile, pr)))
            crop = crop_match(pr, self.monitor_profile)
            if crop is not None:
                self.match_panel.show_pil(to_ctk_image(crop))
        self.live_status.configure(text="测试：%s  score=%.3f  耗时 %.1fms"
                                   % ("命中" if pr.matched else "未命中", pr.score, pr.cost_ms))
        self._toast("匹配得分 %.3f（阈值 %.2f）" % (pr.score, self.monitor_profile.threshold),
                    "ok" if pr.matched else "warn")

    def _toggle_live(self):
        if self.live_monitor is not None:
            if self.live_stop:
                self.live_stop.set()
            self.live_monitor = None
            self.live_stop = None
            self.live_var.set(False)
            self.live_bar.set(0)
            self.live_status.configure(text="实时监控已停止")
            return
        self._sync_profile()
        ok, err = self.monitor_profile.valid()
        if not ok:
            self._toast(err, "warn")
            self.live_var.set(False)
            return
        profile = MonitorProfile.from_dict(self.monitor_profile.to_dict())
        self.live_stop = threading.Event()
        self.live_monitor = LiveMonitor(self.matcher, profile,
                                        lambda pr: self.ui_queue.put(("live", pr)),
                                        self.live_stop)
        self.live_monitor.start()
        self.live_status.configure(text="实时监控中（使用当前参数快照）")
        self._toast("实时监控已启动", "ok")

    def _on_live(self, pr: ProbeResult):
        if self.live_monitor is None:
            return
        self.live_bar.set(max(0.0, min(1.0, pr.score)))
        self.live_score_label.configure(text="%.3f" % pr.score,
                                        text_color=theme.OK if pr.matched else theme.MUTED)
        now = time.time()
        if pr.matched:
            self.live_status.configure(text="命中 @ (%d, %d)  score=%.3f"
                                       % (pr.center[0], pr.center[1], pr.score),
                                       text_color=theme.OK)
        else:
            self.live_status.configure(text="监控中…  score=%.3f  耗时 %.1fms"
                                       % (pr.score, pr.cost_ms), text_color=theme.MUTED)
        if now - self._last_live_preview > 0.45 and pr.frame is not None:
            self._last_live_preview = now
            try:
                frame = annotate(pr.frame, self.live_monitor.profile, pr)
                self.preview_panel.show_pil(to_ctk_image(frame), resample=Image.BILINEAR)
                crop = crop_match(pr, self.live_monitor.profile)
                if crop is not None:
                    self.match_panel.show_pil(to_ctk_image(crop))
            except Exception:
                pass
