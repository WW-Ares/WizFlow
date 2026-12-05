"""Shared, click-through mouse click animation overlays."""
from __future__ import annotations

import ctypes
import time
import tkinter as tk

from core.winapi import virtual_screen_rect


_TRANSPARENT = "#010203"
_POOL_SIZE = 8
_WINDOW_SIZE = 112
_DURATION = 0.40
_FRAME_MS = 33
_BUTTON_COLORS = {
    "left": "#22d3ee",
    "right": "#fb7185",
    "middle": "#a78bfa",
    "x1": "#fbbf24",
    "x2": "#fbbf24",
}


class ClickEffectManager:
    """A small reusable window pool driven by one shared animation timer."""

    def __init__(self, master):
        self.master = master
        self._windows: list[_PulseWindow] = []
        self._effects: list[dict] = []
        self._timer = None

    def _acquire_window(self) -> "_PulseWindow | None":
        for win in self._windows:
            if not win.busy:
                return win
        if len(self._windows) < _POOL_SIZE:
            win = _PulseWindow(self.master)
            self._windows.append(win)
            return win
        if self._effects:
            effect = self._effects.pop(0)
            win = effect["window"]
            win.hide()
            return win
        return None

    def _show(self, x: int, y: int, color: str, label: str) -> None:
        win = self._acquire_window()
        if win is None:
            return
        win.show_at(int(x), int(y))
        win.busy = True
        self._effects.append({
            "window": win,
            "x": int(x),
            "y": int(y),
            "color": color,
            "label": label,
            "start": time.monotonic(),
        })
        if self._timer is None:
            self._tick()

    def show_click(self, x: int, y: int, button: str = "left",
                   show_label: bool = False) -> None:
        self._show(int(x), int(y), _BUTTON_COLORS.get(str(button).lower(), "#22d3ee"),
                   "click" if show_label else "")

    def show_target(self, x: int, y: int) -> None:
        self._show(int(x), int(y), "#67e8f9", "target")

    def _tick(self) -> None:
        now = time.monotonic()
        active = []
        for effect in self._effects:
            age = now - float(effect["start"])
            win = effect["window"]
            if age >= _DURATION:
                win.busy = False
                win.hide()
                continue
            active.append(effect)
            win.draw(effect, age / _DURATION)
        self._effects = active
        if active:
            self._timer = self.master.after(_FRAME_MS, self._tick)
        else:
            self._timer = None

    def close(self) -> None:
        if self._timer is not None:
            try:
                self.master.after_cancel(self._timer)
            except Exception:
                pass
            self._timer = None
        self._effects.clear()
        for win in self._windows:
            win.close()
        self._windows.clear()


class _PulseWindow:
    def __init__(self, master):
        self.busy = False
        self.left = 0
        self.top = 0
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-transparentcolor", _TRANSPARENT)
        except Exception:
            pass
        self.canvas = tk.Canvas(
            self.win, width=_WINDOW_SIZE, height=_WINDOW_SIZE, bg=_TRANSPARENT,
            highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        try:
            self.win.attributes("-alpha", 0.0)
            self.win.geometry("%dx%d+-2000+-2000" % (_WINDOW_SIZE, _WINDOW_SIZE))
            self.win.update_idletasks()
        except Exception:
            self.win.withdraw()
        self._make_click_through()

    def _make_click_through(self) -> None:
        try:
            u32 = ctypes.windll.user32
            hwnd = int(self.win.winfo_id())
            parent = u32.GetParent(hwnd)
            target = int(parent or hwnd)
            u32.GetWindowLongW.restype = ctypes.c_long
            u32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
            u32.SetWindowLongW.restype = ctypes.c_long
            u32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
            style = u32.GetWindowLongW(target, -20)
            style |= 0x80000 | 0x20 | 0x08000000
            u32.SetWindowLongW(target, -20, style)
        except Exception:
            pass

    def show_at(self, x: int, y: int) -> None:
        vx, vy, vw, vh = virtual_screen_rect()
        half = _WINDOW_SIZE // 2
        self.left = max(vx, min(x - half, vx + vw - _WINDOW_SIZE))
        self.top = max(vy, min(y - half, vy + vh - _WINDOW_SIZE))
        try:
            self.win.geometry("%dx%d+%d+%d" % (
                _WINDOW_SIZE, _WINDOW_SIZE, self.left, self.top))
            self.win.attributes("-alpha", 1.0)
            self.win.update_idletasks()
            self.win.update()
            self.win.lift()
        except Exception:
            pass

    def draw(self, effect: dict, progress: float) -> None:
        try:
            self.canvas.delete("effect")
            x = int(effect["x"]) - self.left
            y = int(effect["y"]) - self.top
            color = str(effect.get("color", "#22d3ee"))
            p = max(0.0, min(1.0, progress))
            radius = int(8 + 24 * p)
            stipple = "gray50" if p > 0.55 else ""
            self.canvas.create_oval(
                x - radius, y - radius, x + radius, y + radius,
                outline=color, width=max(1, int(3 - p * 2)),
                stipple=stipple, tags="effect")
            self.canvas.create_oval(
                x - 5, y - 5, x + 5, y + 5, fill=color, outline="", tags="effect")
            self.canvas.create_line(x - 10, y, x + 10, y, fill=color, width=1,
                                    tags="effect")
            self.canvas.create_line(x, y - 10, x, y + 10, fill=color, width=1,
                                    tags="effect")
            label = str(effect.get("label", "") or "")
            if label:
                text = ("点击  " if label == "click" else "目标  ") + "%d,%d" % (
                    int(effect["x"]), int(effect["y"]))
                self.canvas.create_text(
                    x, min(_WINDOW_SIZE - 8, y + 25), text=text, fill=color,
                    font=("Microsoft YaHei UI", 8, "bold"), tags="effect")
        except Exception:
            pass

    def hide(self) -> None:
        try:
            self.win.attributes("-alpha", 0.0)
            self.win.geometry("%dx%d+-2000+-2000" % (_WINDOW_SIZE, _WINDOW_SIZE))
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.win.destroy()
        except Exception:
            pass
