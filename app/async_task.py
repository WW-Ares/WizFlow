"""Tk 界面的后台任务工具：工作线程执行，主线程安全回调。"""
from __future__ import annotations

import queue
import threading
import time
import traceback
from typing import Callable


class BackgroundTask:
    """Run a blocking operation away from Tk and report back safely."""

    def __init__(self, widget, work: Callable, on_success: Callable,
                 on_error: Callable, on_timeout: Callable | None = None,
                 timeout_ms: int = 20000, poll_ms: int = 40):
        self.widget = widget
        self.work = work
        self.on_success = on_success
        self.on_error = on_error
        self.on_timeout = on_timeout
        self.timeout_s = max(0.1, float(timeout_ms) / 1000.0)
        self.poll_ms = max(10, int(poll_ms))
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._started = time.monotonic()
        self._done = False
        self._after_id = None
        threading.Thread(target=self._run, name="wizflow-bg-task", daemon=True).start()
        self._after_id = widget.after(self.poll_ms, self._poll)

    def _run(self):
        try:
            result = self.work()
            self._queue.put_nowait(("ok", result))
        except BaseException as exc:
            self._queue.put_nowait(("error", exc, traceback.format_exc()))

    def _poll(self):
        self._after_id = None
        if self._done:
            return
        try:
            if not self.widget.winfo_exists():
                self._done = True
                return
        except Exception:
            self._done = True
            return
        try:
            item = self._queue.get_nowait()
        except queue.Empty:
            if time.monotonic() - self._started >= self.timeout_s:
                self._done = True
                if self.on_timeout is not None:
                    try:
                        self.on_timeout()
                    except Exception:
                        pass
                return
            self._after_id = self.widget.after(self.poll_ms, self._poll)
            return
        self._done = True
        if item[0] == "ok":
            try:
                self.on_success(item[1])
            except Exception:
                try:
                    self.on_error(RuntimeError("后台任务结果处理失败"), traceback.format_exc())
                except Exception:
                    pass
        else:
            try:
                self.on_error(item[1], item[2] if len(item) > 2 else "")
            except Exception:
                pass

    def cancel(self):
        self._done = True
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
