"""Thread-safe arbitration between foreground monitor steps and background rules."""
from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path


class FireArbiter:
    def __init__(self):
        self._lock = threading.RLock()
        self._claims: dict[str, set[str]] = {}
        self._recent: dict[str, tuple[str, float, bool]] = {}
        self._key_cache: dict[tuple[str, int, int], str] = {}

    def template_key(self, path: str | Path) -> str:
        p = Path(path)
        try:
            st = p.stat()
            ck = (str(p.resolve()), int(st.st_mtime_ns), int(st.st_size))
            with self._lock:
                cached = self._key_cache.get(ck)
            if cached:
                return cached
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(chunk)
            key = h.hexdigest()
            with self._lock:
                self._key_cache[ck] = key
            return key
        except Exception:
            return "path:" + str(p.resolve()) if p.exists() else str(p)

    def keys_for_rule(self, rule: dict) -> set[str]:
        tpls = rule.get("templates") or ([rule.get("template")] if rule.get("template") else [])
        return {self.template_key(t) for t in tpls if t}

    def keys_for_link(self, link: dict, rules: list[dict]) -> set[str]:
        by_id = {str(r.get("id", "")): r for r in rules}
        out = set()
        for rid in link.get("members") or []:
            rule = by_id.get(str(rid))
            if rule:
                out.update(self.keys_for_rule(rule))
        return out

    def claim(self, owner_id: str, keys) -> None:
        keys = {str(k) for k in keys if k}
        if not keys:
            return
        with self._lock:
            self._claims.setdefault(str(owner_id), set()).update(keys)

    def release(self, owner_id: str) -> None:
        with self._lock:
            self._claims.pop(str(owner_id), None)

    def is_claimed(self, keys) -> bool:
        keys = {str(k) for k in keys if k}
        if not keys:
            return False
        with self._lock:
            active = set().union(*self._claims.values()) if self._claims else set()
        return bool(keys & active)

    def recent_background(self, keys, window_ms: int = 1000) -> bool:
        now = time.monotonic()
        keys = {str(k) for k in keys if k}
        with self._lock:
            for key in keys:
                item = self._recent.get(key)
                if item and item[0] == "background" and item[2] and now - item[1] <= window_ms / 1000.0:
                    return True
        return False

    def note_fire(self, source: str, keys, yields: bool = True) -> None:
        now = time.monotonic()
        with self._lock:
            for key in {str(k) for k in keys if k}:
                self._recent[key] = (str(source), now, bool(yields))


ARBITER = FireArbiter()

__all__ = ["FireArbiter", "ARBITER"]
