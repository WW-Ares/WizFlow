"""Windows 单实例唤醒事件。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading

EVENT_NAME = "WizFlow.Desktop.Activate"
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
WAIT_FAILED = 0xFFFFFFFF

_handle = None
_thread = None
_stop = None
_lock = threading.Lock()


def _k32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def create_primary_event(name: str = EVENT_NAME) -> bool:
    """创建自动复位事件；应由已获得单实例锁的主进程调用。"""
    global _handle
    with _lock:
        if _handle:
            return True
        k32 = _k32()
        k32.CreateEventW.restype = wt.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
        h = k32.CreateEventW(None, False, False, name)
        if not h:
            return False
        _handle = h
        return True


def signal_primary(name: str = EVENT_NAME) -> bool:
    """由第二个进程唤醒已有实例。"""
    k32 = _k32()
    k32.OpenEventW.restype = wt.HANDLE
    k32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    k32.SetEvent.restype = wt.BOOL
    k32.SetEvent.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    h = k32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not h:
        return False
    try:
        return bool(k32.SetEvent(h))
    finally:
        k32.CloseHandle(h)


def start_listener(callback, name: str = EVENT_NAME) -> bool:
    """启动已有主实例的事件监听；回调应只做线程安全投递。"""
    global _thread, _stop
    if not create_primary_event(name):
        return False
    with _lock:
        if _thread is not None and _thread.is_alive():
            return True
        _stop = threading.Event()
        stop = _stop

        def run():
            k32 = _k32()
            k32.WaitForSingleObject.restype = wt.DWORD
            k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
            handle = _handle
            while handle and not stop.is_set():
                ret = k32.WaitForSingleObject(handle, 250)
                if ret == WAIT_OBJECT_0:
                    try:
                        callback()
                    except Exception:
                        pass
                elif ret in (WAIT_TIMEOUT,):
                    continue
                elif ret == WAIT_FAILED:
                    break
        _thread = threading.Thread(target=run, name="wizflow-activate", daemon=True)
        _thread.start()
        return True


def stop_listener() -> None:
    global _handle, _thread, _stop
    with _lock:
        stop = _stop
        _stop = None
        if stop is not None:
            stop.set()
        thread = _thread
        _thread = None
        handle = _handle
        _handle = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=0.6)
    if handle:
        try:
            k32 = _k32()
            k32.CloseHandle.restype = wt.BOOL
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle(handle)
        except Exception:
            pass


__all__ = ["create_primary_event", "signal_primary", "start_listener", "stop_listener"]
