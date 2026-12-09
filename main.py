"""Entry point for Otoshiori (音栞) desktop application."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import QApplication

from otoshiori.main_window import MainWindow
from otoshiori.theme import build_stylesheet, theme_mgr


def _set_windows_app_id() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "otoshiori.desktop.client.v1"
            )
        except Exception:
            pass


def main() -> int:
    _set_windows_app_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("Otoshiori")
    app.setQuitOnLastWindowClosed(False)
    # Keep Qt's global pixmap cache lean (2 MB) for minimal idle footprint
    QPixmapCache.setCacheLimit(2048)

    theme_mgr.bind_system_signal()
    app.setStyleSheet(build_stylesheet())

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
