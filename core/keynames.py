"""Canonical keyboard names shared by recording, display and editing."""
from __future__ import annotations

_ALIASES = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl_r", "shift_l": "shift", "shift_r": "shift_r",
    "alt_l": "alt", "alt_r": "alt_r", "cmd": "win", "cmd_l": "win", "cmd_r": "win_r",
    "super_l": "win", "super_r": "win_r", "page_up": "pageup",
    "page_down": "pagedown", "caps_lock": "capslock", "num_lock": "numlock",
    "scroll_lock": "scrolllock", "print_screen": "printscreen", "menu": "apps",
    "return": "enter", "escape": "esc",
}

_SPECIAL = {
    "backspace", "tab", "enter", "pause", "capslock", "esc", "space", "pageup",
    "pagedown", "end", "home", "left", "up", "right", "down", "printscreen",
    "insert", "delete", "win", "win_r", "apps", "numlock", "scrolllock",
    "ctrl", "ctrl_r", "shift", "shift_r", "alt", "alt_r",
}


def normalize_key_name(vk: int, name: str = "") -> str:
    try:
        vk = int(vk or 0)
    except Exception:
        vk = 0
    raw = str(name or "")
    n = _ALIASES.get(raw.lower(), raw.lower())
    if len(n) == 1 and "\x01" <= n <= "\x1a":
        n = chr(ord("a") + ord(n) - 1)
    if 0x41 <= vk <= 0x5A:
        return chr(vk).lower()
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return "f%d" % (vk - 0x6F)
    if 0x60 <= vk <= 0x69:
        return "num%d" % (vk - 0x60)
    if n in _SPECIAL or n.startswith("vk_"):
        return n
    if len(n) == 1 and n.isalnum():
        return n.lower()
    return n or ("vk_%d" % vk)


__all__ = ["normalize_key_name"]
