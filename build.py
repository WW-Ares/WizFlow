"""PyInstaller 打包脚本。

    python build.py           绿色文件夹版（唯一 Release 产物）
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    args = [
        sys.executable, "-m", "PyInstaller", "--onedir",
        "--noconfirm", "--clean", "--windowed",
        "--name", "WizFlow",
        "--icon", str(ROOT / "assets" / "logo.ico"),
        "--add-data", "%s;assets" % (ROOT / "assets"),
        "--collect-all", "customtkinter",
        "--collect-all", "cv2",
        "--collect-all", "numpy",
        "--collect-all", "windows_capture",
        "--hidden-import", "pynput.keyboard._win32",
        "--hidden-import", "pynput.mouse._win32",
        "--hidden-import", "PIL._tkinter_finder",
        "--hidden-import", "pystray._win32",
        "--hidden-import", "winrt.windows.media.ocr",
        "--hidden-import", "winrt.windows.graphics.imaging",
        "--hidden-import", "winrt.windows.storage.streams",
        "--hidden-import", "winrt.windows.globalization",
        "--hidden-import", "winrt.windows.foundation",
        "--hidden-import", "winrt.windows.foundation.collections",
        str(ROOT / "main.py"),
    ]
    print(" ".join(args))
    rc = subprocess.call(args, cwd=str(ROOT))
    if rc == 0:
        runnable = ROOT / "dist" / "WizFlow" / "WizFlow.exe"
        # 中间产物 exe 没有 _internal，双击会报 python313.dll 找不到，构建后删掉避免误启动
        intermediate = ROOT / "build" / "WizFlow" / "WizFlow.exe"
        try:
            if intermediate.exists():
                intermediate.unlink()
        except Exception:
            pass
        print("=" * 60)
        print("RUN THIS:", runnable)
        print("=" * 60)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

