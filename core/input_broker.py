"""Unified input gate for Player and background monitor input actions."""
from __future__ import annotations

import threading
import time


class InputBroker:
    def __init__(self):
        self._cond = threading.Condition(threading.RLock())
        self._holder = ""
        self._player_holds = 0
        self._depth = 0

    def set_player_hold(self, active: bool) -> None:
        with self._cond:
            self._player_holds = 1 if active else 0
            self._cond.notify_all()

    def acquire(self, source: str = "player", timeout_ms: int | None = None) -> bool:
        source = str(source or "player")
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0 if timeout_ms is not None else None
        with self._cond:
            while True:
                busy = self._holder not in ("", source) or (source != "player" and self._player_holds > 0)
                if not busy:
                    self._holder = source
                    self._depth += 1
                    return True
                if deadline is not None:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    self._cond.wait(left)
                else:
                    self._cond.wait(0.1)

    def release(self, source: str = "player") -> None:
        with self._cond:
            self._depth = max(0, self._depth - 1)
            if self._depth == 0:
                self._holder = ""
            self._cond.notify_all()

    def try_player(self):
        return _Lease(self, "player", None)

    def try_background(self, timeout_ms: int = 5000):
        return _Lease(self, "background", timeout_ms)


class _Lease:
    def __init__(self, broker: InputBroker, source: str, timeout_ms: int | None):
        self.broker = broker
        self.source = source
        self.timeout_ms = timeout_ms
        self.ok = False

    def __enter__(self):
        self.ok = self.broker.acquire(self.source, self.timeout_ms)
        return self.ok

    def __exit__(self, exc_type, exc, tb):
        if self.ok:
            self.broker.release(self.source)
        return False


INPUT_BROKER = InputBroker()

__all__ = ["InputBroker", "INPUT_BROKER"]
