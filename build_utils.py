"""Shared packaging helpers for WizFlow builds.

Keep the official and private builds on the same pruning rules so their runtime
payload stays identical except for the private UI copy.
"""
from __future__ import annotations

import shutil
from pathlib import Path


EXCLUDED_MODULES = (
    "cryptography",
    "bcrypt",
    "lxml",
    "Cython",
    "Pythonwin",
    "win32ui",
    "numpy.f2py",
    "numpy.tests",
    "numpy.fft.tests",
    "numpy.lib.tests",
    "numpy.linalg.tests",
    "numpy.ma.tests",
    "numpy.matrixlib.tests",
    "numpy.polynomial.tests",
    "numpy.random.tests",
    "numpy.testing.tests",
    "numpy.typing.tests",
    "numpy._core.tests",
    "numpy._pyinstaller.tests",
    "onnxruntime.quantization",
    "onnxruntime.transformers",
    "onnxruntime.tools",
    "onnxruntime.datasets",
)

# These are either unused runtime packages or development-only payloads.
PRUNE_DIRS = (
    "Pythonwin",
    "Cython",
    "cryptography",
    "bcrypt",
    "lxml",
    "numpy/f2py",
    "numpy/doc",
    "onnxruntime/quantization",
    "onnxruntime/transformers",
    "onnxruntime/tools",
    "onnxruntime/datasets",
)

# RapidOCR is configured with explicit model paths under the bundle root.
# The copies inside its own package are therefore redundant.
DUPLICATE_MODEL_FILES = (
    "rapidocr/models/PP-OCRv6_det_small.onnx",
    "rapidocr/models/PP-OCRv6_rec_small.onnx",
)

DIST_INFO_PATTERNS = (
    "cryptography-*.dist-info",
    "bcrypt-*.dist-info",
    "lxml-*.dist-info",
    "Cython-*.dist-info",
    "Pythonwin-*.dist-info",
)


def pyinstaller_exclude_args() -> list[str]:
    args: list[str] = []
    for module in EXCLUDED_MODULES:
        args.extend(("--exclude-module", module))
    return args


def _tree_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _remove_within(path: Path, root: Path) -> int:
    resolved = path.resolve()
    root = root.resolve()
    if resolved == root or root not in resolved.parents:
        raise RuntimeError("refusing to remove path outside bundle: %s" % resolved)
    if not resolved.exists():
        return 0
    size = _tree_size(resolved)
    if resolved.is_dir():
        shutil.rmtree(resolved)
    else:
        resolved.unlink()
    return size


def copy_bundle_models(model_src: Path, model_dst: Path) -> None:
    """Copy user-replaceable OCR models without the optional Medium model."""
    model_src = Path(model_src)
    if not model_src.is_dir():
        return

    def ignore_optional(_directory: str, names: list[str]) -> set[str]:
        return {
            name for name in names
            if name == "PP-OCRv6_rec_medium.onnx"
            or name.endswith(".part")
            or name in ("__pycache__",)
            or name.endswith(".pyc")
        }

    shutil.copytree(model_src, Path(model_dst), dirs_exist_ok=True,
                    ignore=ignore_optional)


def clean_runtime_dirs(app_dir: Path) -> None:
    """Remove first-run/user runtime artifacts before zipping a bundle."""
    app_dir = Path(app_dir).resolve()
    for name in ("logs", "icons", "scripts", "config.json", "assets"):
        target = app_dir / name
        if target.exists():
            _remove_within(target, app_dir)


def prune_bundle(app_dir: Path) -> dict:
    """Remove known-unused payload from a completed onedir bundle."""
    app_dir = Path(app_dir).resolve()
    internal = app_dir / "_internal"
    if not internal.is_dir():
        raise RuntimeError("bundle _internal directory missing: %s" % internal)

    targets: list[Path] = [internal / rel for rel in PRUNE_DIRS]
    targets.extend(internal / rel for rel in DUPLICATE_MODEL_FILES)

    numpy_dir = internal / "numpy"
    if numpy_dir.is_dir():
        targets.extend(sorted(numpy_dir.rglob("tests"),
                              key=lambda item: len(item.parts), reverse=True))

    cv2_dir = internal / "cv2"
    if cv2_dir.is_dir():
        targets.extend(cv2_dir.glob("opencv_videoio_ffmpeg*.dll"))

    for pattern in DIST_INFO_PATTERNS:
        targets.extend(internal.glob(pattern))

    unique: dict[str, Path] = {}
    for target in targets:
        unique[str(target.resolve())] = target

    removed: list[str] = []
    removed_bytes = 0
    for target in unique.values():
        if target.exists():
            removed_bytes += _remove_within(target, app_dir)
            removed.append(str(target.relative_to(app_dir)))

    return {
        "removed_count": len(removed),
        "removed_bytes": removed_bytes,
        "removed": removed,
    }
