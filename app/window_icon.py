"""Unified window icon handling with CustomTkinter-safe fallbacks."""
from __future__ import annotations

from config import asset_path


def _is_customtkinter_default(bitmap) -> bool:
    return "customtkinter_icon_windows.ico" in str(bitmap or "").lower()


def patch_customtkinter_icons() -> None:
    import customtkinter as ctk

    if getattr(ctk, "_wizflow_icon_patch", False):
        return

    def wrap(cls):
        original = getattr(cls, "iconbitmap", None)
        if original is None:
            return

        def safe_iconbitmap(self, bitmap=None, default=None):
            # CTkToplevel schedules this default icon after 200 ms. In a frozen
            # app the bundled path can contain non-ASCII characters, and the
            # callback may also run after the window was destroyed.
            if _is_customtkinter_default(bitmap):
                return None
            try:
                return original(self, bitmap, default)
            except Exception:
                return None

        cls.iconbitmap = safe_iconbitmap

    wrap(ctk.CTk)
    wrap(ctk.CTkToplevel)
    ctk._wizflow_icon_patch = True


def apply_window_icon(win):
    try:
        ico = asset_path("logo.ico")
        if ico.exists():
            win.iconbitmap(str(ico))
    except Exception:
        pass


patch_customtkinter_icons()
