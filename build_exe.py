"""One-click portable Windows EXE builder for Otoshiori (音栞) using PyInstaller."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "assets"
ICO_PATH = ASSETS_DIR / "otoshiori.ico"


def generate_ico() -> Path:
    """Render Otoshiori's warm coral bookmark emblem into a multi-size Windows .ico."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PIL import Image
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QGuiApplication
    import io

    sys.path.insert(0, str(ROOT))
    from otoshiori.theme import create_app_icon

    app = QGuiApplication.instance() or QGuiApplication([])
    icon = create_app_icon()
    pm = icon.pixmap(256, 256)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    img = Image.open(io.BytesIO(bytes(buf.data())))
    img.save(
        str(ICO_PATH),
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return ICO_PATH


def build() -> int:
    ico = generate_ico()
    excludes = [
        "torch",
        "torchaudio",
        "torchvision",
        "numpy",
        "scipy",
        "pandas",
        "matplotlib",
        "cv2",
        "vtk",
        "cadquery",
        "OCP",
        "sympy",
        "numba",
        "llvmlite",
        "tkinter",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtMultimedia",
        "PySide6.QtCharts",
        "PySide6.QtDesigner",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "PySide6.QtBluetooth",
        "PySide6.QtNfc",
        "PySide6.QtPositioning",
        "PySide6.QtSensors",
        "PySide6.QtSerialPort",
    ]
    use_onedir = "--onedir" in sys.argv
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir" if use_onedir else "--onefile",
        "--noupx",
        "--windowed",
        "--name",
        "Otoshiori",
        "--icon",
        str(ico),
        "--collect-all",
        "curl_cffi",
        "--hidden-import",
        "obsws_python",
        "--hidden-import",
        "aiohttp",
    ]
    for mod in excludes:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(ROOT / "main.py"))

    print("Running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode == 0:
        if use_onedir:
            out_dir = ROOT / "dist" / "Otoshiori"
            print(f"\nBuilt portable folder: {out_dir}")
        else:
            out_exe = ROOT / "dist" / "Otoshiori.exe"
            if out_exe.is_file():
                mb = out_exe.stat().st_size / (1024 * 1024)
                print(f"\nBuilt portable EXE: {out_exe} ({mb:.1f} MB)")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(build())
