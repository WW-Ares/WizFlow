"""Hardware and ONNX Runtime capability detection for OCR."""
from __future__ import annotations

import os
import platform
import sys
import threading

try:
    import psutil
except Exception:  # pragma: no cover - CPU fallback still works without psutil
    psutil = None

_CACHE_LOCK = threading.RLock()
_HARDWARE_CACHE = None
_CPU_CACHE = None
_PROVIDERS_CACHE = None


def windows_build() -> int:
    if os.name != "nt":
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


def directml_os_supported(build: int | None = None) -> bool:
    return os.name == "nt" and int(build if build is not None else windows_build()) >= 18362


def onnx_providers() -> list[str]:
    global _PROVIDERS_CACHE
    with _CACHE_LOCK:
        if _PROVIDERS_CACHE is not None:
            return list(_PROVIDERS_CACHE)
        try:
            import onnxruntime as ort
            _PROVIDERS_CACHE = list(ort.get_available_providers())
        except Exception:
            _PROVIDERS_CACHE = []
        return list(_PROVIDERS_CACHE)


def directml_available() -> bool:
    return directml_os_supported() and "DmlExecutionProvider" in onnx_providers()


def recommended_threads(logical: int | None = None,
                        physical: int | None = None) -> int:
    logical = max(1, int(logical or os.cpu_count() or 4))
    if logical <= 4:
        value = 2
    elif logical <= 8:
        value = 4
    elif logical <= 12:
        value = 6
    elif logical <= 16:
        value = 8
    elif logical <= 24:
        value = 8 if logical <= 20 else 10
    elif logical <= 32:
        value = 12
    else:
        value = 16
    if physical:
        value = min(value, max(1, int(physical)))
    return max(1, min(value, logical))


def cpu_load_percent() -> float:
    if psutil is None:
        return 0.0
    try:
        return float(psutil.cpu_percent(interval=None))
    except Exception:
        return 0.0


def cpu_capacity(force: bool = False) -> dict:
    global _CPU_CACHE
    with _CACHE_LOCK:
        if _CPU_CACHE is not None and not force:
            return dict(_CPU_CACHE)
        logical = int(os.cpu_count() or 1)
        physical = logical
        memory_total_mb = 0
        memory_available_mb = 0
        if psutil is not None:
            try:
                physical = int(psutil.cpu_count(logical=False) or logical)
                mem = psutil.virtual_memory()
                memory_total_mb = int(mem.total / 1024 / 1024)
                memory_available_mb = int(mem.available / 1024 / 1024)
            except Exception:
                pass
        _CPU_CACHE = {
            "physical_cores": physical,
            "logical_threads": logical,
            "memory_total_mb": memory_total_mb,
            "memory_available_mb": memory_available_mb,
            "recommended_threads": recommended_threads(logical, physical),
            "cpu_load_percent": cpu_load_percent(),
        }
        return dict(_CPU_CACHE)


def _gpu_adapters() -> list[dict]:
    if os.name != "nt":
        return []
    try:
        import win32com.client
        locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
        service = locator.ConnectServer(".", "root\\cimv2")
        rows = service.ExecQuery(
            "SELECT Name, DriverVersion, PNPDeviceID, AdapterRAM, Status "
            "FROM Win32_VideoController"
        )
        result = []
        for row in rows:
            name = str(getattr(row, "Name", "") or "").strip()
            pnp = str(getattr(row, "PNPDeviceID", "") or "").strip()
            lower = name.casefold()
            virtual = pnp.upper().startswith("ROOT\\") or any(
                token in lower for token in ("virtual", "idd", "parsec", "gameviewer")
            )
            result.append({
                "name": name,
                "driver": str(getattr(row, "DriverVersion", "") or ""),
                "pnp_id": pnp,
                "memory_mb": int((getattr(row, "AdapterRAM", 0) or 0) / 1024 / 1024),
                "status": str(getattr(row, "Status", "") or ""),
                "virtual": virtual,
            })
        return result
    except Exception:
        return []


def hardware_profile(force: bool = False) -> dict:
    global _HARDWARE_CACHE
    with _CACHE_LOCK:
        if _HARDWARE_CACHE is not None and not force:
            return dict(_HARDWARE_CACHE)

        capacity = cpu_capacity()
        logical = int(capacity["logical_threads"])
        physical = int(capacity["physical_cores"])
        memory_total_mb = int(capacity["memory_total_mb"])
        memory_available_mb = int(capacity["memory_available_mb"])

        try:
            processor = platform.processor() or platform.machine()
        except Exception:
            processor = platform.machine()
        adapters = _gpu_adapters()
        real_gpus = [item["name"] for item in adapters if not item["virtual"] and item["name"]]
        virtual_gpus = [item["name"] for item in adapters if item["virtual"] and item["name"]]
        _HARDWARE_CACHE = {
            "os": platform.platform(),
            "windows_build": windows_build(),
            "processor": processor,
            "physical_cores": physical,
            "logical_threads": logical,
            "memory_total_mb": memory_total_mb,
            "memory_available_mb": memory_available_mb,
            "gpus": adapters,
            "real_gpus": real_gpus,
            "virtual_gpus": virtual_gpus,
            "onnx_providers": onnx_providers(),
            "directml_supported": directml_available(),
            "recommended_threads": recommended_threads(logical, physical),
            "cpu_load_percent": cpu_load_percent(),
        }
        return dict(_HARDWARE_CACHE)


def clear_cache() -> None:
    global _HARDWARE_CACHE, _CPU_CACHE, _PROVIDERS_CACHE
    with _CACHE_LOCK:
        _HARDWARE_CACHE = None
        _CPU_CACHE = None
        _PROVIDERS_CACHE = None
