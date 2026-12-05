"""Windows 剪贴板读取。"""
from __future__ import annotations

import time


def write_text(text: str, retries: int = 5,
               retry_delay: float = 0.03) -> bool:
    """Write Unicode text to the Windows clipboard."""
    try:
        import win32clipboard
        import win32con
    except Exception:
        return False
    for attempt in range(max(1, int(retries))):
        opened = False
        try:
            win32clipboard.OpenClipboard(None)
            opened = True
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, str(text))
            return True
        except Exception:
            if attempt + 1 < retries:
                time.sleep(retry_delay)
        finally:
            if opened:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
    return False


def read_text(max_chars: int = 8192, retries: int = 3,
              retry_delay: float = 0.015) -> str | None:
    """读取 Unicode 文本；剪贴板被占用或没有文字时返回 None。"""
    try:
        import win32clipboard
        import win32con
    except Exception:
        return None
    for attempt in range(max(1, int(retries))):
        opened = False
        try:
            win32clipboard.OpenClipboard(None)
            opened = True
            if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return None
            data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            if isinstance(data, bytes):
                text = data.decode('utf-16-le', errors='replace')
            else:
                text = str(data or '')
            return text.replace('\x00', '')[:max(1, int(max_chars))]
        except Exception:
            if attempt + 1 < retries:
                time.sleep(retry_delay)
        finally:
            if opened:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
    return None
