"""路径与配置。配置放在程序目录，打包后也能直接改。"""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path


APP_NAME = "WizFlow"
APP_ID = "WizFlow.Desktop"
APP_VERSION = "2.2.0"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = app_dir()
IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", str(ROOT)))
CONFIG_FILE = ROOT / "config.json"
SCRIPTS_DIR = ROOT / "scripts"
ICONS_DIR = ROOT / "icons"
LOGS_DIR = ROOT / "logs"
ASSETS_DIR = (BUNDLE_DIR / "assets") if IS_FROZEN else (ROOT / "assets")
OCR_MODELS_DIR = ROOT / "ocr_models"


def asset_path(name: str) -> Path:
    """打包后资源在 _MEIPASS/assets；源码运行在项目 assets。"""
    bundled = BUNDLE_DIR / "assets" / name
    if bundled.exists():
        return bundled
    return ROOT / "assets" / name

for _d in (SCRIPTS_DIR, ICONS_DIR, LOGS_DIR, OCR_MODELS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
if not IS_FROZEN:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)


DEFAULTS = {
    "hotkeys": {"start_pause": "F6", "stop": "F7", "record": "F8"},
    "record_trajectory": False,
    "trajectory_interval_ms": 16,
    "loop_count": 1,
    "speed": 1.0,
    "vdisplay": False,
    "vdisplay_parsec": False,
    "pause_rules_on_play": True,
    "click_effect_playback": False,
    "ocr": {
        "model_size": "small",
        "thread_mode": "auto",
        "manual_threads": 0,
        "acceleration_mode": "auto",
        "manual_backend": "cpu",
    },
    "hud": {"enabled": True, "x": 0, "y": 0, "saved": False,
            "alpha": 1.0, "click_through": False},
    "keep_awake": True,
    "last_script": "",
    "monitor_schemes": [],
    "active_scheme": "",
    "multi_monitor": {
        "name": "多图标监控",
        "region": [0, 0, 0, 0],
        "capture_mode": "screen",
        "window_title": "",
        "window_class": "",
        "window_process": "",
        "window_hwnd": 0,
        "poll_ms": 150,
        "match_mode": "any",
        "max_actions_per_tick": 1,
        "step_timeout_ms": 3000,
        "rules": [],
        "links": [],
    },
    "monitor": {
        "name": "监控1",
        "region": [0, 0, 0, 0],
        "capture_mode": "screen",
        "window_title": "",
        "window_class": "",
        "window_process": "",
        "window_hwnd": 0,
        "poll_ms": 150,
    },
}


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if k not in out:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, path: Path = CONFIG_FILE) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self) -> dict:
        try:
            if self.path.exists():
                with open(self.path, "r", encoding="utf-8-sig") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    self.data = _deep_merge(DEFAULTS, raw)
        except Exception:
            # 配置损坏时用默认值继续跑，不阻断启动；原文件保留
            self.data = copy.deepcopy(DEFAULTS)
        return self.data

    def save(self) -> bool:
        with self._lock:
            try:
                tmp = self.path.with_suffix(".json.tmp")
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self.data, fh, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
                return True
            except Exception as exc:
                try:
                    from core.log import log
                    log("配置保存失败: %s" % exc, "ERROR")
                except Exception:
                    pass
                return False

    def get(self, dotted: str, default=None):
        cur = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def set(self, dotted: str, value) -> None:
        with self._lock:
            cur = self.data
            parts = dotted.split(".")
            for part in parts[:-1]:
                nxt = cur.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    cur[part] = nxt
                cur = nxt
            cur[parts[-1]] = value

    def update(self, patch: dict) -> None:
        with self._lock:
            self.data = _deep_merge(self.data, patch)
