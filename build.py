"""PyInstaller 打包脚本。

    python build.py           绿色文件夹版（唯一 Release 产物）
"""
from __future__ import annotations

import shutil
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
        "--collect-all", "rapidocr",
        "--collect-all", "onnxruntime",
        "--hidden-import", "pynput.keyboard._win32",
        "--hidden-import", "pynput.mouse._win32",
        "--hidden-import", "PIL._tkinter_finder",
        "--hidden-import", "pystray._win32",
        str(ROOT / "main.py"),
    ]
    print(" ".join(args))
    rc = subprocess.call(args, cwd=str(ROOT))
    if rc == 0:
        app_dir = ROOT / "dist" / "WizFlow"
        model_src = ROOT / "ocr_models"
        model_dst = app_dir / "ocr_models"
        if model_src.is_dir():
            def ignore_optional_models(_directory, names):
                return {
                    name for name in names
                    if name == "PP-OCRv6_rec_medium.onnx" or name.endswith(".part")
                }
            shutil.copytree(model_src, model_dst, dirs_exist_ok=True,
                            ignore=ignore_optional_models)
        runnable = app_dir / "WizFlow.exe"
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

