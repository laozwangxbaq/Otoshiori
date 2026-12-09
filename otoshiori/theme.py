"""Dual warm-gray palette (Dark stone #262523 / Light linen #EAE6DF), reactive ThemeManager, QSS & DWM."""

from __future__ import annotations

import ctypes
import sys
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication


DARK_PALETTE: dict[str, str] = {
    "bg_main": "#262523",         # Warm stone dark gray
    "bg_sunken": "#1F1E1C",       # Segmented track / input well
    "bg_input_focus": "#1B1A18",
    "bg_card": "#2E2D2A",         # Streamer & history card surface
    "bg_card_hover": "#34322F",   # Subtle hover elevation
    "bg_elevated": "#373531",     # Popover / active segment
    "bg_control": "#272623",      # Mode pill on card
    "bg_control_hover": "#2C2B28",
    "bg_menu": "#2F2E2B",
    "bg_menu_hover": "#3D3B36",
    "bg_mini": "#2C2B28",         # Translucent mini floating capsule base
    "divider_top": "#312F2C",
    "scrollbar": "#3D3B37",
    "scrollbar_hover": "#524F49",
    "border_subtle": "#383632",
    "border_hover": "#48453F",
    "border_focus": "#7D776E",
    # Text hierarchy (warm linen, never pure #FFF)
    "text_primary": "#EAE5DC",
    "text_secondary": "#9E988E",
    "text_muted": "#6E6961",
    # Switch colors
    "switch_off": "#3A3834",
    "switch_on": "#6D8E75",
    "thumb_off": "#9C968C",
    "thumb_on": "#F2EDE4",
    # Semantic accents
    "sage": "#84A68B",
    "sage_bright": "#93B79B",
    "sage_bg": "#29332B",
    "sage_border": "#38483B",
    "sage_badge_fg": "#B8CDBB",
    "rec_bg": "#2B372E",
    "rec_border": "#405545",
    "amber": "#CCA064",
    "amber_bg": "#362E23",
    "amber_border": "#4B3F2E",
    "err": "#C97A70",
    "err_bg": "#372826",
    "err_border": "#4F3734",
    "offline_fg": "#7F7A71",
    "offline_bg": "#282724",
    "offline_border": "#34322E",
    "coral": "#C67A69",
    "coral_hover": "#D18675",
    "coral_pressed": "#B56C5C",
    "coral_text": "#FAF6F0",
    "icon_hover_bg": "#3D3B36",
    "icon_press_bg": "#292825",
}

LIGHT_PALETTE: dict[str, str] = {
    "bg_main": "#EAE6DF",         # Warm oat-linen light gray
    "bg_sunken": "#DFDAD1",       # Segmented track / input well
    "bg_input_focus": "#F7F4EF",
    "bg_card": "#F3EFE9",         # Soft elevated linen card
    "bg_card_hover": "#F8F5F0",   # Subtle hover elevation
    "bg_elevated": "#FAF7F2",     # Active segment pill
    "bg_control": "#EAE5DD",      # Mode pill on card
    "bg_control_hover": "#E3DDD3",
    "bg_menu": "#F5F2EC",
    "bg_menu_hover": "#E6E1D8",
    "bg_mini": "#F3EFE9",         # Translucent mini floating capsule base
    "divider_top": "#DBD5CB",
    "scrollbar": "#C9C3B8",
    "scrollbar_hover": "#B3ACA0",
    "border_subtle": "#DCD6CC",
    "border_hover": "#C8C0B4",
    "border_focus": "#968E82",
    # Text hierarchy (warm charcoal, never pure #000)
    "text_primary": "#2C2A27",
    "text_secondary": "#6B655D",
    "text_muted": "#948D83",
    # Switch colors
    "switch_off": "#CFC9BE",
    "switch_on": "#5E8668",
    "thumb_off": "#FAF7F2",
    "thumb_on": "#FAF7F2",
    # Semantic accents (tuned for warm light surface)
    "sage": "#4A7856",
    "sage_bright": "#3D6B49",
    "sage_bg": "#DFECE2",
    "sage_border": "#C3DAC8",
    "sage_badge_fg": "#3B6446",
    "rec_bg": "#D8E8DC",
    "rec_border": "#B5D1BC",
    "amber": "#A6712C",
    "amber_bg": "#EFE5D4",
    "amber_border": "#DECAA9",
    "err": "#B3564B",
    "err_bg": "#EFE0DD",
    "err_border": "#DFC3BE",
    "offline_fg": "#7E786E",
    "offline_bg": "#E6E1D8",
    "offline_border": "#D6D0C5",
    "coral": "#C2705E",
    "coral_hover": "#CC7B69",
    "coral_pressed": "#B06251",
    "coral_text": "#FAF7F2",
    "icon_hover_bg": "#E4DFD6",
    "icon_press_bg": "#D9D3C9",
}

FONT_FAMILIES = '"Microsoft YaHei UI", "Yu Gothic UI", "Meiryo UI", "Segoe UI", sans-serif'
MONO_FAMILIES = '"Cascadia Mono", "Consolas", "Segoe UI", monospace'


def _detect_windows_light_theme() -> bool:
    """Read Windows AppsUseLightTheme registry key (True = light, False = dark)."""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return bool(val)
        except Exception:
            pass
    try:
        hints = QGuiApplication.styleHints()
        return hints.colorScheme() == Qt.ColorScheme.Light
    except Exception:
        return False


class ThemeManager(QObject):
    """Manages 'dark' / 'light' / 'system' mode and emits live updates."""

    theme_changed = Signal(str)  # effective theme: "dark" | "light"
    mode_changed = Signal(str)   # selected mode: "dark" | "light" | "system"

    def __init__(self, initial_mode: str = "dark") -> None:
        super().__init__()
        self._mode = initial_mode if initial_mode in ("dark", "light", "system") else "dark"
        self._effective = self._resolve_effective(self._mode)
        self._system_hooked = False

    def bind_system_signal(self) -> None:
        if self._system_hooked:
            return
        try:
            hints = QGuiApplication.styleHints()
            hints.colorSchemeChanged.connect(self._on_os_scheme_changed)
            self._system_hooked = True
        except Exception:
            pass

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def effective(self) -> str:
        return self._effective

    @property
    def is_dark(self) -> bool:
        return self._effective == "dark"

    @property
    def colors(self) -> dict[str, str]:
        return DARK_PALETTE if self._effective == "dark" else LIGHT_PALETTE

    def c(self, token: str) -> str:
        return self.colors[token]

    def _resolve_effective(self, mode: str) -> str:
        if mode == "light":
            return "light"
        if mode == "dark":
            return "dark"
        return "light" if _detect_windows_light_theme() else "dark"

    def _on_os_scheme_changed(self, *args) -> None:
        if self._mode != "system":
            return
        # Prefer Qt's freshly reported scheme if provided, else registry
        new_eff = None
        if args and isinstance(args[0], Qt.ColorScheme):
            if args[0] == Qt.ColorScheme.Light:
                new_eff = "light"
            elif args[0] == Qt.ColorScheme.Dark:
                new_eff = "dark"
        if new_eff is None:
            new_eff = self._resolve_effective("system")
        if new_eff != self._effective:
            self._effective = new_eff
            self._apply_global_stylesheet()
            self.theme_changed.emit(self._effective)

    def set_mode(self, mode: str) -> None:
        if mode not in ("dark", "light", "system"):
            return
        mode_diff = mode != self._mode
        self._mode = mode
        new_eff = self._resolve_effective(mode)
        eff_diff = new_eff != self._effective
        self._effective = new_eff

        if mode_diff:
            self.mode_changed.emit(self._mode)
        if eff_diff or mode_diff:
            self._apply_global_stylesheet()
            self.theme_changed.emit(self._effective)

    def cycle_mode(self) -> str:
        order = ("dark", "light", "system")
        nxt = order[(order.index(self._mode) + 1) % len(order)]
        self.set_mode(nxt)
        return nxt

    def _apply_global_stylesheet(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(build_stylesheet(self.colors))


theme_mgr = ThemeManager("dark")


def build_stylesheet(palette: dict[str, str] | None = None) -> str:
    c = palette or theme_mgr.colors
    return f"""
    QWidget {{
        font-family: {FONT_FAMILIES};
        color: {c['text_primary']};
        font-size: 13px;
    }}

    QMainWindow, QDialog {{
        background-color: {c['bg_main']};
    }}

    QScrollArea {{
        background-color: transparent;
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 4px 0px 4px 0px;
    }}
    QScrollBar::handle:vertical {{
        background: {c['scrollbar']};
        min-height: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {c['scrollbar_hover']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0px;
    }}

    /* Cards */
    QFrame#StreamerCard, QFrame#HistoryCard {{
        background-color: {c['bg_card']};
        border: 1px solid {c['border_subtle']};
        border-radius: 14px;
    }}
    QFrame#StreamerCard:hover, QFrame#HistoryCard:hover {{
        background-color: {c['bg_card_hover']};
        border: 1px solid {c['border_hover']};
    }}

    /* Top Navigation Bar */
    QFrame#TopNavBar {{
        background-color: {c['bg_main']};
        border-bottom: 1px solid {c['divider_top']};
    }}

    QLabel#BrandTitle {{
        font-size: 15px;
        font-weight: 600;
        letter-spacing: 0.4px;
        color: {c['text_primary']};
    }}

    QLabel#CardTitle {{
        font-size: 14px;
        font-weight: 600;
        color: {c['text_primary']};
    }}

    QLabel#CardSubtle {{
        font-size: 12px;
        color: {c['text_secondary']};
    }}

    QLabel#EmptyLabel {{
        font-size: 13px;
        color: {c['text_muted']};
    }}

    /* Primary Coral Action Button */
    QPushButton#PrimaryCoralBtn {{
        background-color: {c['coral']};
        color: {c['coral_text']};
        border: none;
        border-radius: 9px;
        padding: 0px 15px;
        height: 32px;
        font-size: 13px;
        font-weight: 600;
    }}
    QPushButton#PrimaryCoralBtn:hover {{
        background-color: {c['coral_hover']};
    }}
    QPushButton#PrimaryCoralBtn:pressed {{
        background-color: {c['coral_pressed']};
    }}

    /* Subtle Pill Buttons */
    QPushButton#PillBtn {{
        background-color: {c['bg_card']};
        color: {c['text_secondary']};
        border: 1px solid {c['border_subtle']};
        border-radius: 9px;
        padding: 0px 11px;
        height: 32px;
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton#PillBtn:hover {{
        background-color: {c['bg_elevated']};
        color: {c['text_primary']};
        border-color: {c['border_hover']};
    }}
    QPushButton#PillBtn:pressed {{
        background-color: {c['bg_sunken']};
    }}
    QPushButton#PillBtn[active="true"] {{
        background-color: {c['sage_bg']};
        color: {c['sage_badge_fg']};
        border-color: {c['sage_border']};
    }}

    /* Mode Selector Button on Card */
    QPushButton#ModeSelectorBtn {{
        background-color: {c['bg_control']};
        color: {c['text_primary']};
        border: 1px solid {c['border_subtle']};
        border-radius: 9px;
        padding: 0px 26px 0px 12px;
        height: 30px;
        font-size: 12px;
        text-align: left;
    }}
    QPushButton#ModeSelectorBtn:hover {{
        background-color: {c['bg_control_hover']};
        border-color: {c['border_hover']};
    }}

    /* Inputs, SpinBox & ComboBox */
    QLineEdit, QSpinBox, QComboBox {{
        background-color: {c['bg_sunken']};
        color: {c['text_primary']};
        border: 1px solid {c['border_subtle']};
        border-radius: 9px;
        padding: 0px 12px;
        height: 35px;
        font-size: 13px;
        selection-background-color: {c['coral']};
        selection-color: {c['coral_text']};
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
        border: 1px solid {c['border_focus']};
        background-color: {c['bg_input_focus']};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {c['bg_menu']};
        color: {c['text_primary']};
        border: 1px solid {c['border_hover']};
        border-radius: 8px;
        padding: 4px;
        selection-background-color: {c['bg_menu_hover']};
        selection-color: {c['text_primary']};
        outline: 0;
    }}
    QCheckBox {{
        color: {c['text_secondary']};
        spacing: 8px;
        font-size: 12.5px;
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1px solid {c['border_hover']};
        background-color: {c['bg_sunken']};
    }}
    QCheckBox::indicator:checked {{
        background-color: {c['coral']};
        border-color: {c['coral']};
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        width: 0px;
        border: none;
    }}

    QLabel#FormLabel {{
        font-size: 12px;
        font-weight: 500;
        color: {c['text_secondary']};
    }}

    QLabel#DialogTitle {{
        font-size: 15px;
        font-weight: 600;
        color: {c['text_primary']};
    }}

    /* Context & Dropdown Menus */
    QMenu {{
        background-color: {c['bg_menu']};
        color: {c['text_primary']};
        border: 1px solid {c['border_hover']};
        border-radius: 10px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 7px 16px;
        border-radius: 6px;
        font-size: 12.5px;
        margin: 1px 0px;
    }}
    QMenu::item:selected {{
        background-color: {c['bg_menu_hover']};
        color: {c['text_primary']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {c['border_subtle']};
        margin: 4px 8px;
    }}
    """


def create_app_icon(size: int = 64) -> QIcon:
    """Generate a crisp warm-minimalist bookmark + eighth-note app/tray icon."""
    icon = QIcon()
    for px_size in (16, 24, 32, 48, size):
        pix = QPixmap(px_size, px_size)
        pix.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = float(px_size)

        bg_rect = QRectF(s * 0.06, s * 0.06, s * 0.88, s * 0.88)
        painter.setPen(QPen(QColor("#45423C"), max(1.0, s * 0.03)))
        painter.setBrush(QColor("#2E2D2A"))
        painter.drawRoundedRect(bg_rect, s * 0.24, s * 0.24)

        ribbon = QPainterPath()
        rx, ry, rw, rh = s * 0.30, s * 0.20, s * 0.40, s * 0.60
        ribbon.moveTo(rx, ry + s * 0.06)
        ribbon.quadTo(rx, ry, rx + s * 0.06, ry)
        ribbon.lineTo(rx + rw - s * 0.06, ry)
        ribbon.quadTo(rx + rw, ry, rx + rw, ry + s * 0.06)
        ribbon.lineTo(rx + rw, ry + rh)
        ribbon.lineTo(rx + rw * 0.5, ry + rh - s * 0.12)
        ribbon.lineTo(rx, ry + rh)
        ribbon.closeSubpath()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#C67A69"))
        painter.drawPath(ribbon)

        if px_size >= 24:
            note_color = QColor("#FAF6F0")
            painter.setBrush(note_color)
            painter.drawEllipse(QPointF(s * 0.46, s * 0.54), s * 0.065, s * 0.052)
            pen = QPen(note_color, max(1.4, s * 0.048))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(s * 0.515, s * 0.53), QPointF(s * 0.515, s * 0.33))
            painter.drawLine(QPointF(s * 0.515, s * 0.33), QPointF(s * 0.585, s * 0.37))

        painter.end()
        icon.addPixmap(pix)
    return icon


def apply_windows_titlebar_theme(win_id: int) -> None:
    """Sync native Windows 10/11 DWM titlebar to #262523 (dark) or #EAE6DF (light)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(win_id)
        dwmapi = ctypes.windll.dwmapi
        is_dark = theme_mgr.is_dark

        dark_flag = ctypes.c_int(1 if is_dark else 0)
        dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(dark_flag), ctypes.sizeof(dark_flag)
        )
        # COLORREF 0x00BBGGRR: #262523 -> 0x00232526 | #EAE6DF -> 0x00DFE6EA
        caption_color = ctypes.c_int(0x00232526 if is_dark else 0x00DFE6EA)
        dwmapi.DwmSetWindowAttribute(
            hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color)
        )
        # Text COLORREF: #EAE5DC -> 0x00DCE5EA | #2C2A27 -> 0x00272A2C
        text_color = ctypes.c_int(0x00DCE5EA if is_dark else 0x00272A2C)
        dwmapi.DwmSetWindowAttribute(
            hwnd, 36, ctypes.byref(text_color), ctypes.sizeof(text_color)
        )
    except Exception:
        pass


def tabular_font(pixel_size: int = 12, bold: bool = False) -> QFont:
    font = QFont("Cascadia Mono")
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPixelSize(pixel_size)
    font.setBold(bold)
    return font
