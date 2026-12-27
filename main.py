"""Entry point for Otoshiori (音栞) desktop application."""

from __future__ import annotations

import ctypes
import hashlib
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import QApplication

from otoshiori.logging_setup import setup_logging
from otoshiori.main_window import MainWindow
from otoshiori.models import APP_ROOT
from otoshiori.theme import build_stylesheet, theme_mgr


def _set_windows_app_id() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "otoshiori.desktop.client.v1"
            )
        except Exception:
            pass


def _instance_server_name() -> str:
    root_hash = hashlib.sha1(str(APP_ROOT).lower().encode("utf-8")).hexdigest()[:12]
    return f"otoshiori_single_instance_{root_hash}"


def _try_activate_existing_instance(server_name: str) -> bool:
    """If another instance for this APP_ROOT is already running, ask it to show and return True."""
    try:
        from PySide6.QtNetwork import QLocalSocket
    except Exception:
        return False

    sock = QLocalSocket()
    sock.connectToServer(server_name)
    if sock.waitForConnected(250):
        try:
            sock.write(b"SHOW\n")
            sock.flush()
            sock.waitForBytesWritten(250)
        finally:
            sock.disconnectFromServer()
        return True
    return False


def _start_instance_server(server_name: str, window: MainWindow):
    """Start local IPC server so subsequent launches bring the existing window to front."""
    try:
        from PySide6.QtNetwork import QLocalServer
    except Exception:
        return None

    server = QLocalServer(window)
    QLocalServer.removeServer(server_name)
    if not server.listen(server_name):
        return None

    def _on_new_connection() -> None:
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            if client is not None:
                client.waitForReadyRead(100)
                client.readAll()
                client.close()
                client.deleteLater()
        if hasattr(window, "restore_from_tray"):
            window.restore_from_tray()
        else:
            window.showNormal()
            window.raise_()
            window.activateWindow()

    server.newConnection.connect(_on_new_connection)
    return server


def main() -> int:
    logger = setup_logging()
    _set_windows_app_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("Otoshiori")
    app.setQuitOnLastWindowClosed(False)

    server_name = _instance_server_name()
    if _try_activate_existing_instance(server_name):
        logger.info("Existing Otoshiori instance detected; activated and exiting.")
        return 0

    # Keep Qt's global pixmap cache lean (2 MB) for minimal idle footprint
    QPixmapCache.setCacheLimit(2048)

    theme_mgr.bind_system_signal()
    app.setStyleSheet(build_stylesheet())

    window = MainWindow()
    _instance_srv = _start_instance_server(server_name, window)
    app.aboutToQuit.connect(
        lambda: _instance_srv.close() if _instance_srv is not None else None
    )
    window.show()
    logger.info("Otoshiori started.")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
