"""通用控件。"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont, ttk
from typing import Callable

import customtkinter as ctk

from core.keygrab import MOD_VKS, KeyGrabber
from . import theme


def bind_combobox_open(combo) -> None:
    """Make a readonly ttk.Combobox open when its text area is clicked."""
    def open_dropdown(_event=None):
        try:
            combo.focus_set()
            combo.tk.call("ttk::combobox::Post", str(combo))
        except Exception:
            pass
        return "break"

    combo.bind("<Button-1>", open_dropdown, add="+")


def center_window(win) -> None:
    """把 Toplevel 居中到父窗口所在显示器（保持当前尺寸）。"""
    try:
        win.update_idletasks()
        # CTk 的 geometry 以未缩放单位计；直接传 winfo 尺寸会被二次放大
        w = int(getattr(win, "_current_width", 0) or 0)
        h = int(getattr(win, "_current_height", 0) or 0)
        if w <= 1 or h <= 1:
            w, h = win.winfo_width(), win.winfo_height()

        parent = getattr(win, "master", None)
        try:
            parent = parent.winfo_toplevel()
        except Exception:
            pass
        if parent is not None and parent is not win:
            px = int(parent.winfo_rootx()) + max(1, int(parent.winfo_width())) // 2
            py = int(parent.winfo_rooty()) + max(1, int(parent.winfo_height())) // 2
        else:
            px = int(win.winfo_screenwidth()) // 2
            py = int(win.winfo_screenheight()) // 2

        monitor = None
        try:
            import mss
            with mss.MSS() as sct:
                for mon in sct.monitors[1:]:
                    left, top = int(mon["left"]), int(mon["top"])
                    right = left + int(mon["width"])
                    bottom = top + int(mon["height"])
                    if left <= px < right and top <= py < bottom:
                        monitor = (left, top, int(mon["width"]), int(mon["height"]))
                        break
        except Exception:
            monitor = None
        if monitor is None:
            monitor = (0, 0, int(win.winfo_screenwidth()), int(win.winfo_screenheight()))
        left, top, mw, mh = monitor
        x = left + max(0, (mw - w) // 2)
        y = top + max(0, (mh - h) // 2)
        win.geometry("%dx%d+%d+%d" % (w, h, x, y))
    except Exception:
        pass


class CleanToplevel(ctk.CTkToplevel):
    """Toplevel with deterministic callback/image cleanup for repeated dialogs."""

    def __init__(self, *args, **kwargs):
        self._clean_jobs = set()
        self._clean_destroyed = False
        super().__init__(*args, **kwargs)

    def after(self, ms, func=None, *args):
        if func is None:
            return super().after(ms)
        job = None

        def wrapped(*call_args):
            self._clean_jobs.discard(job)
            if not self._clean_destroyed:
                return func(*call_args)

        job = super().after(ms, wrapped, *args)
        self._clean_jobs.add(job)
        return job

    def _release_widget_refs(self, widget) -> None:
        try:
            children = list(widget.winfo_children())
        except Exception:
            children = []
        for child in children:
            self._release_widget_refs(child)
            try:
                if child.cget("image"):
                    child.configure(image=None)
            except Exception:
                pass
            for attr in ("image", "_image", "_img_ref", "_photo", "_preview_img"):
                if hasattr(child, attr):
                    try:
                        setattr(child, attr, None)
                    except Exception:
                        pass

    def destroy(self):
        if getattr(self, "_clean_destroyed", False):
            return
        self._clean_destroyed = True
        try:
            self.grab_release()
        except Exception:
            pass
        for job in list(getattr(self, "_clean_jobs", ())):
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._clean_jobs.clear()
        self._release_widget_refs(self)
        try:
            from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import AppearanceModeTracker
            from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
            owned = {self}
            stack = [self]
            while stack:
                parent = stack.pop()
                try:
                    children = list(parent.winfo_children())
                except Exception:
                    children = []
                for child in children:
                    owned.add(child)
                    stack.append(child)
            self._clean_widgets = owned
            AppearanceModeTracker.callback_list[:] = [
                cb for cb in AppearanceModeTracker.callback_list
                if getattr(cb, "__self__", None) not in owned
            ]
            for window, callbacks in list(ScalingTracker.window_widgets_dict.items()):
                callbacks[:] = [
                    cb for cb in callbacks
                    if getattr(cb, "__self__", None) not in owned
                ]
                if window in owned or not callbacks:
                    ScalingTracker.window_widgets_dict.pop(window, None)
            for window in list(ScalingTracker.window_dpi_scaling_dict):
                if window in owned:
                    ScalingTracker.window_dpi_scaling_dict.pop(window, None)
        except Exception:
            pass
        for attr in ("region_shot", "pil", "_photo", "_preview_img", "_tip",
                     "on_save", "on_insert", "on_template_saved"):
            if hasattr(self, attr):
                try:
                    setattr(self, attr, None)
                except Exception:
                    pass
        try:
            super().destroy()
        finally:
            # CustomTkinter 0.5.x leaves destroyed windows in this DPI cache.
            try:
                from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
                ScalingTracker.window_widgets_dict.pop(self, None)
                ScalingTracker.window_dpi_scaling_dict.pop(self, None)
            except Exception:
                pass
            for widget in getattr(self, "_clean_widgets", ()):
                try:
                    widget.children.clear()
                except Exception:
                    pass
                try:
                    widget._tclCommands = None
                except Exception:
                    pass
                try:
                    widget.master = None
                except Exception:
                    pass


class Tooltip:
    """悬停提示：按实际文本测量，并限制在屏幕可见区域内。"""

    def __init__(self, widget, text: str = "", delay: int = 400, wraplength: int = 420):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.wraplength = wraplength
        self._job = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def set_text(self, text: str) -> None:
        self.text = text or ""

    def _schedule(self, _e=None):
        self._hide()
        if not self.text:
            return
        try:
            self._job = self.widget.after(self.delay, self._show)
        except Exception:
            pass

    def show_at(self, text: str, x_root: int, y_root: int, anchor_height: int = 0) -> None:
        """在指定屏幕坐标显示提示，供表格单元格等非控件锚点复用。"""
        self._hide()
        text = str(text or "")
        if not text:
            return
        self._show_text(text, int(x_root), int(y_root), max(0, int(anchor_height)))

    def _show(self):
        self._job = None
        if not self.text:
            return
        try:
            self._show_text(self.text, self.widget.winfo_rootx(), self.widget.winfo_rooty(),
                            self.widget.winfo_height())
        except Exception:
            self._tip = None

    def _show_text(self, text: str, x_root: int, y_root: int, anchor_height: int):
        try:
            tip = tk.Toplevel(self.widget)
            tip.overrideredirect(True)
            tip.attributes("-topmost", True)
            tip.attributes("-alpha", 0.0)
            tip.configure(bg=theme.LINE)

            box = tk.Frame(tip, bg=theme.LINE)
            box.pack(fill="both", expand=True, padx=1, pady=1)
            lbl = native_label(
                box, text, 9, theme.TEXT, bg=theme.CARD2,
                justify="left", anchor="w", padx=10, pady=8, bd=0)
            lbl.pack(fill="both", expand=True)

            margin = 6
            sw = tip.winfo_screenwidth()
            sh = tip.winfo_screenheight()
            max_w = max(180, sw - margin * 2)
            max_h = max(80, sh - margin * 2)
            wrap = min(max(180, int(self.wraplength)), max_w - 24)
            lbl.configure(wraplength=wrap)
            tip.update_idletasks()

            # 极长说明先尝试加宽重排，避免高度超过屏幕而被裁切。
            req_h = tip.winfo_reqheight()
            if req_h > max_h:
                for candidate in (min(560, max_w - 24), max_w - 24):
                    if candidate <= wrap:
                        continue
                    lbl.configure(wraplength=candidate)
                    tip.update_idletasks()
                    wrap = candidate
                    req_h = tip.winfo_reqheight()
                    if req_h <= max_h:
                        break

            w = min(max_w, max(120, tip.winfo_reqwidth()))
            h = min(max_h, max(1, req_h))
            below = y_root + anchor_height + 6
            above = y_root - h - 6
            if below + h <= sh - margin:
                y = below
            elif above >= margin:
                y = above
            else:
                y = max(margin, min(below, sh - h - margin))
            x = max(margin, min(x_root, sw - w - margin))

            tip.geometry("%dx%d+%d+%d" % (w, h, x, y))
            tip.update_idletasks()
            tip.attributes("-alpha", 1.0)
            tip.lift()
            self._tip = tip
        except Exception:
            self._tip = None

    def _hide(self, _e=None):
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except Exception:
                pass
            self._job = None
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None

    def hide(self):
        self._hide()


class TreeCellTooltip:
    """仅在 Treeview 单元格文本被省略时显示完整内容。"""

    def __init__(self, tree, delay: int = 320):
        self.tree = tree
        self.delay = delay
        self._job = None
        self._active = None
        self._x_root = 0
        self._y_root = 0
        self._tip = Tooltip(tree, "", delay=delay, wraplength=520)
        tree.bind("<Motion>", self._motion, add="+")
        tree.bind("<Leave>", self._leave, add="+")

    def _key_at(self, event):
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if not row or not col.startswith("#"):
            return None
        try:
            idx = int(col[1:]) - 1
        except Exception:
            return None
        return row, idx

    def _cancel(self):
        if self._job is not None:
            try:
                self.tree.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _motion(self, event):
        key = self._key_at(event)
        if key == self._active:
            self._x_root, self._y_root = event.x_root, event.y_root
            return
        self._cancel()
        self._active = key
        self._x_root, self._y_root = event.x_root, event.y_root
        self._tip.hide()
        if key not in getattr(self.tree, "_wf_truncated_cells", set()):
            return
        try:
            self._job = self.tree.after(self.delay, self._show)
        except Exception:
            self._job = None

    def _show(self):
        self._job = None
        key = self._active
        if key not in getattr(self.tree, "_wf_truncated_cells", set()):
            return
        row, idx = key
        full = getattr(self.tree, "_wf_full_values", {}).get(row)
        if full is None or idx >= len(full):
            return
        self._tip.show_at(full[idx], self._x_root, self._y_root)

    def _leave(self, _event=None):
        self._cancel()
        self._active = None
        self._tip.hide()


def _tree_measure_font(tree):
    font = getattr(tree, "_wf_measure_font", None)
    if font is not None:
        return font
    try:
        spec = ttk.Style(tree).lookup("WF.Treeview", "font")
        font = tkfont.Font(root=tree, font=spec)
    except Exception:
        font = tkfont.Font(root=tree, family=theme.FONT, size=theme.fs(10))
    tree._wf_measure_font = font
    return font


def _ellipsize_tree_text(tree, col, text: str) -> str:
    raw = str(text or "").replace("\r", " ").replace("\n", " ")
    if not raw:
        return raw
    try:
        available = max(1, int(tree.column(col, "width")) - 14)
        font = _tree_measure_font(tree)
        if font.measure(raw) <= available:
            return raw
        suffix = "..."
        suffix_w = font.measure(suffix)
        lo, hi = 0, len(raw)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(raw[:mid]) + suffix_w <= available:
                lo = mid
            else:
                hi = mid - 1
        return raw[:lo].rstrip() + suffix
    except Exception:
        return raw


def refresh_tree_cell_text(tree) -> None:
    full_values = getattr(tree, "_wf_full_values", None)
    if full_values is None:
        return
    cols = tuple(tree["columns"])
    truncated = set()
    for iid, values in list(full_values.items()):
        if not tree.exists(iid):
            full_values.pop(iid, None)
            continue
        shown = []
        for idx, value in enumerate(values[:len(cols)]):
            text = _ellipsize_tree_text(tree, cols[idx], value)
            shown.append(text)
            if text != str(value):
                truncated.add((iid, idx))
        tree.item(iid, values=tuple(shown))
    tree._wf_truncated_cells = truncated


def insert_tree_row(tree, parent, index, **kwargs):
    """插入 Treeview 行并保存完整原文，用于省略号与悬停提示。"""
    if not hasattr(tree, "_wf_full_values"):
        tree._wf_full_values = {}
        tree._wf_truncated_cells = set()
    values = tuple(str(v) for v in kwargs.pop("values", ()))
    cols = tuple(tree["columns"])
    shown = tuple(_ellipsize_tree_text(tree, cols[i], v) for i, v in enumerate(values[:len(cols)]))
    kwargs["values"] = shown
    iid = str(tree.insert(parent, index, **kwargs))
    tree._wf_full_values[iid] = values
    for idx, text in enumerate(shown):
        if text != values[idx]:
            tree._wf_truncated_cells.add((iid, idx))
    return iid


def clear_tree_cell_data(tree) -> None:
    if hasattr(tree, "_wf_full_values"):
        tree._wf_full_values.clear()
    if hasattr(tree, "_wf_truncated_cells"):
        tree._wf_truncated_cells.clear()
    tip = getattr(tree, "_wf_cell_tooltip", None)
    if tip is not None:
        tip._tip.hide()


def bind_tree_cell_overflow(tree, delay: int = 320) -> None:
    """绑定 Treeview 自适应省略号、列宽变化刷新和单元格悬停提示。"""
    if not hasattr(tree, "_wf_full_values"):
        tree._wf_full_values = {}
        tree._wf_truncated_cells = set()
    if getattr(tree, "_wf_cell_overflow_bound", False):
        return
    tree._wf_cell_overflow_bound = True
    tree._wf_cell_overflow_job = None

    def schedule(_event=None):
        if tree._wf_cell_overflow_job is not None:
            return
        try:
            tree._wf_cell_overflow_job = tree.after_idle(refresh)
        except Exception:
            tree._wf_cell_overflow_job = None

    def refresh():
        tree._wf_cell_overflow_job = None
        refresh_tree_cell_text(tree)

    def on_release(event):
        try:
            if tree.identify_region(event.x, event.y) == "separator":
                schedule()
        except Exception:
            pass

    tree.bind("<Configure>", schedule, add="+")
    tree.bind("<ButtonRelease-1>", on_release, add="+")
    tree._wf_cell_tooltip = TreeCellTooltip(tree, delay=delay)




class Card(ctk.CTkFrame):
    def __init__(self, master, title: str = "", subtitle: str = "", **kwargs):
        kwargs.setdefault("fg_color", theme.CARD)
        kwargs.setdefault("corner_radius", 14)
        kwargs.setdefault("border_width", 1)
        kwargs.setdefault("border_color", theme.LINE)
        super().__init__(master, **kwargs)
        self.body = self
        self.head = None
        if title:
            head = ctk.CTkFrame(self, fg_color="transparent")
            self.head = head
            head.pack(fill="x", padx=18, pady=(14, 0))
            ctk.CTkLabel(head, text=title, font=(theme.FONT, theme.fs(15), "bold"),
                         text_color=theme.TEXT).pack(side="left")
            if subtitle:
                ctk.CTkLabel(head, text=subtitle, font=(theme.FONT, theme.fs(10)),
                             text_color=theme.MUTED).pack(side="left", padx=(10, 0), pady=(3, 0))
            self.body = ctk.CTkFrame(self, fg_color="transparent")
            self.body.pack(fill="both", expand=True, padx=18, pady=(10, 14))
        else:
            self.body = self


class Pill(ctk.CTkLabel):
    def __init__(self, master, text: str, color: str = theme.OK, **kwargs):
        kwargs.setdefault("fg_color", color)
        kwargs.setdefault("text_color", "#04121f")
        kwargs.setdefault("corner_radius", 999)
        kwargs.setdefault("font", (theme.FONT, theme.fs(11), "bold"))
        kwargs.setdefault("padx", 0)
        super().__init__(master, text=text, **kwargs)
        self._base = color

    def set(self, text: str, color: str | None = None):
        self.configure(text=text, fg_color=color or self._base)


class KeyCaptureEntry(ctk.CTkEntry):
    """点进去按键，直接填热键名；聚焦期间拦截系统快捷键。"""

    def __init__(self, master, var: tk.StringVar, on_change: Callable[[str], None] | None = None, **kwargs):
        super().__init__(master, textvariable=var, justify="center", **kwargs)
        self.var = var
        self.on_change = on_change
        self.grabber: KeyGrabber | None = None
        self._poll_id = None
        self._main = 0
        self._result = ""
        self.bind("<FocusIn>", self._start)
        self.bind("<FocusOut>", lambda _e: self._stop())
        self.bind("<KeyPress>", self._on_key)

    def _start(self, _e=None):
        self.configure(border_color=theme.ACCENT)
        self._stop()
        g = KeyGrabber()
        if g.start():
            self.grabber = g
            self._main = 0
            self._result = ""
            self._poll_id = self.after(25, self._poll)
        else:
            self.grabber = None

    def _poll(self):
        if self.grabber is None:
            return
        for kind, vk, combo in self.grabber.drain():
            if vk == 0x1B and kind == "down":
                self._stop()
                self.configure(border_color=theme.LINE)
                return
            if kind == "down":
                if vk in MOD_VKS:
                    continue
                self._main = vk
                self._result = combo.upper()
                self.var.set(self._result)
            elif kind == "up" and self._main == vk and self._result:
                self.var.set(self._result)
                if self.on_change:
                    self.on_change(self._result)
                self._stop()
                self.configure(border_color=theme.LINE)
                return
        self._poll_id = self.after(25, self._poll)

    def _stop(self):
        if self._poll_id:
            try:
                self.after_cancel(self._poll_id)
            except Exception:
                pass
            self._poll_id = None
        if self.grabber is not None:
            self.grabber.stop()
            self.grabber = None

    # 钩子不可用时的兜底
    def _on_key(self, event):
        if self.grabber is not None:
            return "break"
        key = event.keysym
        name = None
        if key.startswith("F") and key[1:].isdigit():
            name = key.upper()
        elif len(key) == 1 and key.isprintable():
            name = key.upper()
        else:
            named = {
                "Escape": "esc", "space": "space", "Return": "enter", "Tab": "tab",
                "BackSpace": "backspace", "Insert": "insert", "Delete": "delete",
                "Home": "home", "End": "end", "Prior": "pageup", "Next": "pagedown",
                "Up": "up", "Down": "down", "Left": "left", "Right": "right",
                "Pause": "pause", "Print": "printscreen", "Caps_Lock": "capslock",
            }
            name = named.get(key)
        if name:
            name = name.upper()
            self.var.set(name)
            if self.on_change:
                self.on_change(name)
        return "break"


def bind_auto_tree_scrollbar(tree, scrollbar):
    """Treeview 内容未超出时隐藏滚动条，超出后自动显示。"""
    state = {"visible": True, "job": None}

    def sync():
        state["job"] = None
        try:
            first, last = tree.yview()
            need = (last - first) < 0.999
            if need and not state["visible"]:
                scrollbar.pack(side="right", fill="y")
                state["visible"] = True
            elif not need and state["visible"]:
                scrollbar.pack_forget()
                state["visible"] = False
        except Exception:
            pass

    def on_yview(first, last):
        try:
            scrollbar.set(first, last)
        except Exception:
            pass
        if state["job"] is None:
            try:
                state["job"] = tree.after_idle(sync)
            except Exception:
                pass

    tree.configure(yscrollcommand=on_yview)
    scrollbar.configure(command=tree.yview)
    try:
        state["job"] = tree.after_idle(sync)
    except Exception:
        pass


class ImagePanel(ctk.CTkLabel):
    """固定尺寸预览图，没图时显示占位文字。"""

    def __init__(self, master, size=(320, 180), text="暂无预览", **kwargs):
        super().__init__(master, text=text, width=size[0], height=size[1],
                         fg_color=theme.BG2, corner_radius=10,
                         text_color=theme.MUTED, font=(theme.FONT, theme.fs(11)), **kwargs)
        self.size = size
        self._img = None

    def show_pil(self, pil, resample=None):
        if pil is None:
            self.clear()
            return
        from PIL import Image
        iw, ih = pil.size
        # 面板会随窗口拉伸，按当前实际尺寸缩放，避免预览周围留白
        pw, ph = self.winfo_width(), self.winfo_height()
        if pw <= 1 or ph <= 1:
            pw, ph = self.size
        scale = min(pw / max(1, iw), ph / max(1, ih), 1.0)
        if scale < 1.0:
            pil = pil.resize(
                (max(1, int(iw * scale)), max(1, int(ih * scale))),
                resample or Image.LANCZOS)
        self.show_pil_prepared(pil)

    def show_pil_prepared(self, pil):
        """显示后台已缩放好的 PIL 图，UI 线程只负责切换图片引用。"""
        if pil is None:
            self.clear()
            return
        cimg = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
        # CTkLabel 先处理文字、后处理图片；先换图并持有引用，再清空文字。
        self.configure(image=cimg)
        self._img = cimg
        self.configure(text="")

    def clear(self, text="暂无预览"):
        try:
            self._label.configure(image="")
        except Exception:
            pass
        try:
            self.configure(image=None)
        except Exception:
            pass
        self._img = None
        self.configure(text=text)


def native_label(master, text: str, size=10, color=theme.MUTED,
                 bg=theme.CARD, **kwargs):
    """静态说明文字使用原生 Label，减少 CustomTkinter Canvas 重绘。"""
    # Tk positive sizes are points; use a slightly larger pixel size to match CTkLabel.
    pixel_size = max(10, theme.fs(size) + 4)
    kwargs.setdefault("font", (theme.FONT, -pixel_size))
    return tk.Label(master, text=text, fg=color, bg=bg, **kwargs)


def label(master, text: str, size=11, color=theme.MUTED, **kwargs):
    return ctk.CTkLabel(master, text=text, font=(theme.FONT, theme.fs(size)),
                        text_color=color, **kwargs)


def entry(master, width=90, **kwargs):
    kwargs.setdefault("fg_color", theme.BG2)
    kwargs.setdefault("border_color", theme.LINE)
    kwargs.setdefault("text_color", theme.TEXT)
    kwargs.setdefault("font", (theme.MONO, theme.fs(12)))
    return ctk.CTkEntry(master, width=width, **kwargs)

class ScrollPage(ctk.CTkFrame):
    """页面滚动容器：内容超出时才显示横 / 竖滚动条。"""

    MIN_WIDTH = 1000

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, highlightthickness=0, bg=theme.BG)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar = ctk.CTkScrollbar(self, orientation="vertical",
                                     command=self.canvas.yview)
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar = ctk.CTkScrollbar(self, orientation="horizontal",
                                     command=self.canvas.xview)
        self.hbar.grid(row=1, column=0, sticky="ew")
        self.vbar.grid_remove()
        self.hbar.grid_remove()
        self.canvas.configure(yscrollcommand=self.vbar.set,
                              xscrollcommand=self.hbar.set)
        self.inner = ctk.CTkFrame(self.canvas, fg_color="transparent")
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._job = None
        self._syncing = False
        self._bar_state = (False, False)
        self.canvas.bind("<Configure>", self._schedule)
        self.inner.bind("<Configure>", self._schedule)
        self.canvas.bind_all("<MouseWheel>", self._wheel, add="+")
        self.after_idle(self._sync)

    def _schedule(self, _e=None):
        if self._job is not None:
            return
        self._job = self.after_idle(self._sync)

    def _sync(self):
        self._job = None
        if self._syncing:
            return
        self._syncing = True
        state_changed = False
        try:
            cw = max(1, self.canvas.winfo_width())
            ch = max(1, self.canvas.winfo_height())
            width = max(self.MIN_WIDTH, cw)
            content_h = max(ch, self.inner.winfo_reqheight())
            try:
                cur_w = int(float(self.canvas.itemcget(self.win, "width") or 0))
                cur_h = int(float(self.canvas.itemcget(self.win, "height") or 0))
            except Exception:
                cur_w = cur_h = 0
            if cur_w != width:
                self.canvas.itemconfigure(self.win, width=width)
            if cur_h != content_h:
                self.canvas.itemconfigure(self.win, height=content_h)
            self.canvas.configure(scrollregion=(0, 0, width, content_h))
            need_v = content_h > ch + 1
            need_h = width > cw + 1
            if (need_v, need_h) != self._bar_state:
                self._bar_state = (need_v, need_h)
                if need_v:
                    self.vbar.grid()
                else:
                    self.vbar.grid_remove()
                if need_h:
                    self.hbar.grid()
                else:
                    self.hbar.grid_remove()
                state_changed = True
        except Exception:
            pass
        finally:
            self._syncing = False
            if state_changed:
                self.after_idle(self._sync)

    def fill_height(self):
        """兼容旧调用：布局由 _sync 统一处理。"""
        self._sync()

    def _xset(self, first, last):
        self.hbar.set(first, last)

    def _yset(self, first, last):
        self.vbar.set(first, last)

    def _owns_pointer(self):
        try:
            x, y = self.winfo_pointerxy()
            target = self.winfo_containing(x, y)
            while target is not None:
                if target is self:
                    return True
                target = getattr(target, "master", None)
        except Exception:
            pass
        return False

    def _wheel(self, e):
        if not self._owns_pointer():
            return
        try:
            if self.inner.winfo_reqheight() <= self.canvas.winfo_height() + 1:
                return
            step = int(-e.delta / 120) or (-1 if e.delta > 0 else 1)
            self.canvas.yview_scroll(step, "units")
        except Exception:
            pass

class AutoScrollFrame(ctk.CTkFrame):
    """竖向滚动容器：内容超出才显示滚动条，隐藏时不占宽度。"""

    def __init__(self, master, height=200, **kwargs):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, highlightthickness=0, bg=theme.BG2, height=height)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar = ctk.CTkScrollbar(self, orientation="vertical",
                                     command=self.canvas.yview)
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.vbar.grid_remove()
        self._bar_visible = False
        self._hide_job = None
        self.canvas.configure(yscrollcommand=self._yset)
        self.inner = ctk.CTkFrame(self.canvas, fg_color="transparent")
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._job = None
        self.inner.bind("<Configure>", self._schedule)
        self.canvas.bind("<Configure>", self._canvas_cfg)
        self.canvas.bind_all("<MouseWheel>", self._wheel, add="+")
        self.after(80, self._sync)

    def _canvas_cfg(self, e):
        try:
            self.canvas.itemconfigure(self.win, width=e.width)
        except Exception:
            pass
        self._schedule()

    def _schedule(self, _e=None):
        if self._job is not None:
            return
        self._job = self.after(50, self._sync)

    def _sync(self):
        self._job = None
        try:
            h = self.inner.winfo_reqheight()
            self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), h))
            self._update_bar()
        except Exception:
            pass

    def _yset(self, first, last):
        self.vbar.set(first, last)
        self.after_idle(self._update_bar)

    def _update_bar(self):
        """按内容高度与可视高度比较决定滚动条显隐；到底后保持位置，不回弹顶部。"""
        try:
            ch = self.canvas.winfo_height()
            bbox = self.canvas.bbox("all")
            content_h = self.inner.winfo_reqheight()
            if bbox:
                content_h = max(content_h, bbox[3] - bbox[1])
            need = content_h > ch + 1
            if need:
                if self._hide_job is not None:
                    try:
                        self.after_cancel(self._hide_job)
                    except Exception:
                        pass
                    self._hide_job = None
                if not self._bar_visible:
                    self._bar_visible = True
                    self.vbar.grid()
            elif self._bar_visible and self._hide_job is None:
                # 内容重绘期间会短暂变矮，延迟确认，避免滚动条闪烁和视图跳回顶部
                self._hide_job = self.after(180, self._hide_bar_if_fit)
        except Exception:
            pass

    def _hide_bar_if_fit(self):
        self._hide_job = None
        try:
            if self.inner.winfo_reqheight() <= self.canvas.winfo_height() + 1:
                self._bar_visible = False
                self.vbar.grid_remove()
        except Exception:
            pass

    def capture_wheel(self):
        """滚轮只滚动本容器：绑到整棵子树并截断事件，外层滚动容器不再响应。"""
        def walk(w):
            # 嵌套的 AutoScrollFrame 自己处理滚轮，外层不要抢占
            if w is not self and isinstance(w, AutoScrollFrame):
                return
            try:
                if not getattr(w, "_wf_wheel_captured", False):
                    w._wf_wheel_captured = True
                    w.bind("<MouseWheel>", self._wheel_capture, add="+")
            except Exception:
                pass
            for child in w.winfo_children():
                walk(child)
        walk(self)

    def _wheel_capture(self, e):
        self._wheel(e)
        return "break"

    def _owns_pointer(self):
        try:
            x, y = self.winfo_pointerxy()
            target = self.winfo_containing(x, y)
            while target is not None:
                if target is self:
                    return True
                target = getattr(target, "master", None)
        except Exception:
            pass
        return False

    def _wheel(self, e):
        try:
            if not self.winfo_ismapped() or not self._owns_pointer():
                return
            # 内容未超出可视区时禁止滚动，避免整块内容被滚出视野
            if self.inner.winfo_reqheight() <= self.canvas.winfo_height() + 1:
                self.canvas.yview_moveto(0)
                return
            step = int(-e.delta / 120) or (-1 if e.delta > 0 else 1)
            self.canvas.yview_scroll(step, "units")
        except Exception:
            pass
