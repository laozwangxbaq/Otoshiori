"""Modern Japanese-minimalist Desktop Floating Widget showing ALL live streamers with 30x30 avatars & 1-click record."""

from __future__ import annotations

import math
import os
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .i18n import i18n
from .models import Streamer
from .theme import FONT_FAMILIES, theme_mgr
from .widgets import load_cached_avatar_pixmap


_LIVE_FLOAT_PRIORITY = {
    "status_recording": 0,
    "status_preparing": 0,
    "status_live": 1,
    "status_away": 2,
}

# Semantic breathing indicator colors specified for floating widget:
# Recording = Warm Coral Red; Live (unrecorded) = Emerald Green; Away = Warm Amber
COLOR_CORAL_REC = "#DC6B5A"
COLOR_EMERALD_LIVE = "#46B378"
COLOR_AMBER_AWAY = "#CCA064"


class FloatingAvatarBadge(QWidget):
    """
    30x30px antialiased circular avatar (with soft gradient initial fallback)
    + bottom-right overlaid breathing status indicator dot.
    """

    def __init__(
        self,
        initial: str,
        color_hex: str,
        avatar_path: str = "",
        status_key: str = "status_live",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._initial = initial
        self._base_color = QColor(color_hex)
        self._avatar_path = avatar_path
        self._status = status_key
        self._phase = 0.0
        self._pix: QPixmap | None = None
        self.setFixedSize(34, 34)
        self._load_pixmap()

    def _load_pixmap(self) -> None:
        self._pix = load_cached_avatar_pixmap(self._avatar_path, target_px=64)

    def set_phase(self, phase: float) -> None:
        self._phase = phase
        self.update()

    def update_state(
        self,
        initial: str,
        color_hex: str,
        avatar_path: str,
        status_key: str,
        phase: float,
    ) -> None:
        path_changed = avatar_path != self._avatar_path
        self._initial = initial
        self._base_color = QColor(color_hex)
        self._avatar_path = avatar_path
        self._status = status_key
        self._phase = phase
        if path_changed or (self._pix is None and avatar_path):
            self._load_pixmap()
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # 1. 30x30 circular avatar positioned at (1.5, 1.5)
        av_rect = QRectF(1.5, 1.5, 30.0, 30.0)
        if self._pix is not None and not self._pix.isNull():
            clip = QPainterPath()
            clip.addEllipse(av_rect)
            p.save()
            p.setClipPath(clip)
            p.drawPixmap(av_rect.toRect(), self._pix)
            p.restore()
        else:
            # Soft diagonal linear gradient circular default avatar
            grad = QLinearGradient(av_rect.topLeft(), av_rect.bottomRight())
            grad.setColorAt(0.0, self._base_color.lighter(120))
            grad.setColorAt(1.0, self._base_color.darker(115))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawEllipse(av_rect)

            f = QFont(self.font())
            f.setPixelSize(13)
            f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(QColor("#F7F3EC"))
            p.drawText(av_rect, Qt.AlignmentFlag.AlignCenter, self._initial)

        # Delicate avatar rim
        rim = (
            QColor(255, 255, 255, 26)
            if theme_mgr.is_dark
            else QColor(0, 0, 0, 18)
        )
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(rim, 1.0))
        p.drawEllipse(av_rect)

        # 2. Overlaid bottom-right breathing indicator dot
        if self._status == "status_recording":
            dot_base = QColor(COLOR_CORAL_REC)
        elif self._status in ("status_away", "status_preparing"):
            dot_base = QColor(COLOR_AMBER_AWAY)
        else:
            dot_base = QColor(COLOR_EMERALD_LIVE)

        cx, cy = 27.2, 27.2
        pulse = 0.5 + 0.5 * math.sin(self._phase)

        # Soft breathing outer halo
        halo = QColor(dot_base)
        halo.setAlphaF(0.16 + 0.24 * pulse)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), 6.0, 6.0)

        # Cutout ring matching floating card surface
        cutout = QColor(theme_mgr.c("bg_mini"))
        p.setBrush(cutout)
        p.drawEllipse(QPointF(cx, cy), 4.7, 4.7)

        # Inner breathing core
        core = QColor(dot_base)
        core.setAlphaF(0.62 + 0.38 * pulse)
        p.setBrush(core)
        p.drawEllipse(QPointF(cx, cy), 3.3, 3.3)
        p.end()


class FloatingMiniStatusPill(QWidget):
    """Borderless soft-tinted mini status capsule (`录制中 00:15:20` / `已播 01:24:15`)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._status = "status_live"
        self._label = ""
        self._clock = ""
        self.setFixedHeight(18)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_content(self, status_key: str, label: str, clock: str) -> None:
        if (self._status, self._label, self._clock) != (status_key, label, clock):
            self._status = status_key
            self._label = label
            self._clock = clock
            self.updateGeometry()
            self.update()

    def _label_font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(10)
        f.setWeight(QFont.Weight.Medium)
        return f

    def _clock_font(self) -> QFont:
        f = QFont("Cascadia Mono")
        f.setPixelSize(10)
        f.setWeight(QFont.Weight.Medium)
        return f

    def sizeHint(self) -> QSize:
        fm_l = QFontMetrics(self._label_font())
        w = 8 + fm_l.horizontalAdvance(self._label) + 8
        if self._clock:
            fm_c = QFontMetrics(self._clock_font())
            w += 5 + fm_c.horizontalAdvance(self._clock)
        return QSize(max(46, w), 18)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_dark = theme_mgr.is_dark

        if self._status == "status_recording":
            bg = QColor(220, 107, 90, 38 if is_dark else 32)
            fg = QColor("#E88C7E" if is_dark else "#B64939")
        elif self._status in ("status_away", "status_preparing"):
            bg = QColor(204, 160, 100, 36 if is_dark else 32)
            fg = QColor("#D6AE76" if is_dark else "#9A6724")
        else:
            bg = QColor(70, 179, 120, 34 if is_dark else 28)
            fg = QColor("#74C698" if is_dark else "#2B7A4F")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 9.0, 9.0)

        x = 7.5
        p.setFont(self._label_font())
        p.setPen(fg)
        fm_l = QFontMetrics(self._label_font())
        lw = fm_l.horizontalAdvance(self._label)
        p.drawText(
            QRectF(x, 0, lw + 2, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._label,
        )
        x += lw + 5.0

        if self._clock:
            p.setFont(self._clock_font())
            p.drawText(
                QRectF(x, 0, self.width() - x - 5, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self._clock,
            )
        p.end()


class FloatingRecordActionButton(QPushButton):
    """Right-side 1-click Start (●) / Preparing (...) / Stop (■) Recording icon button."""

    def __init__(
        self,
        recording: bool = False,
        preparing: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._recording = recording
        self._preparing = preparing
        self.setFixedSize(28, 28)
        self._apply_enabled()
        self._sync_tooltip()

    def _apply_enabled(self) -> None:
        self.setEnabled(not self._preparing)
        self.setCursor(
            QCursor(
                Qt.CursorShape.ArrowCursor
                if self._preparing
                else Qt.CursorShape.PointingHandCursor
            )
        )

    def set_recording(self, recording: bool, preparing: bool = False) -> None:
        if recording != self._recording or preparing != self._preparing:
            self._recording = recording
            self._preparing = preparing
            self._apply_enabled()
            self._sync_tooltip()
            self.update()

    def _sync_tooltip(self) -> None:
        if self._preparing:
            self.setToolTip(i18n.t("status_preparing"))
        else:
            self.setToolTip(
                i18n.t(
                    "float_tip_stop_rec" if self._recording else "float_tip_start_rec"
                )
            )

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_dark = theme_mgr.is_dark
        hovered = self.underMouse() and self.isEnabled()
        pressed = self.isDown() and self.isEnabled()

        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        coral = QColor(COLOR_CORAL_REC)

        if self._preparing:
            amber = QColor(COLOR_AMBER_AWAY)
            p.setPen(QPen(QColor(204, 160, 100, 80), 1.0))
            p.setBrush(QColor(204, 160, 100, 34))
            p.drawRoundedRect(rect, 8.5, 8.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(amber)
            cy = self.height() / 2.0
            for dx in (-4.2, 0.0, 4.2):
                p.drawEllipse(QPointF(self.width() / 2.0 + dx, cy), 1.35, 1.35)
            p.end()
            return

        if self._recording:
            bg = QColor(220, 107, 90, 56 if hovered else 38)
            if pressed:
                bg = QColor(220, 107, 90, 75)
            p.setPen(QPen(QColor(220, 107, 90, 90), 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(rect, 8.5, 8.5)

            # Crisp rounded Stop square (■)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(coral.lighter(112) if is_dark else coral.darker(105))
            s = 8.4
            cx, cy = self.width() / 2.0, self.height() / 2.0
            p.drawRoundedRect(
                QRectF(cx - s / 2.0, cy - s / 2.0, s, s), 2.0, 2.0
            )
        else:
            if hovered or pressed:
                bg = (
                    QColor(255, 255, 255, 20 if hovered else 12)
                    if is_dark
                    else QColor(0, 0, 0, 14 if hovered else 22)
                )
                p.setPen(
                    QPen(
                        QColor(255, 255, 255, 28)
                        if is_dark
                        else QColor(0, 0, 0, 20),
                        1.0,
                    )
                )
                p.setBrush(bg)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(
                    QColor(255, 255, 255, 9) if is_dark else QColor(0, 0, 0, 7)
                )
            p.drawRoundedRect(rect, 8.5, 8.5)

            # Soft coral Record circle (●)
            dot_col = QColor(coral)
            if not hovered:
                dot_col.setAlphaF(0.82)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(dot_col)
            cx, cy = self.width() / 2.0, self.height() / 2.0
            p.drawEllipse(QPointF(cx, cy), 4.3, 4.3)
        p.end()


class FloatingCloseMicroButton(QPushButton):
    """Minimalist 20x20 header '×' close micro-button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(20, 20)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse()

        if hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["icon_hover_bg"]))
            p.drawRoundedRect(QRectF(1, 1, 18, 18), 6.0, 6.0)

        pen = QPen(
            QColor(c["text_primary"] if hovered else c["text_muted"]), 1.35
        )
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        cx, cy = 10.0, 10.0
        d = 3.3
        p.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
        p.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))
        p.end()


class FloatingStreamerRow(QFrame):
    """
    Three-column compact streamer row inside the floating card:
    [30x30 Circular Avatar + Breathing Dot] + [Nickname & Mini Status Capsule] + [Start/Stop Button]
    """

    toggle_record_requested = Signal(str)

    def __init__(self, streamer: Streamer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.streamer = streamer
        self.setObjectName("FloatStreamerRow")
        self.setFixedHeight(50)

        row = QHBoxLayout(self)
        row.setContentsMargins(9, 6, 8, 6)
        row.setSpacing(10)

        self.avatar = FloatingAvatarBadge(
            streamer.initial,
            streamer.avatar_color,
            avatar_path=streamer.avatar_path,
            status_key=streamer.status,
        )
        row.addWidget(self.avatar)

        mid_col = QVBoxLayout()
        mid_col.setContentsMargins(0, 1, 0, 1)
        mid_col.setSpacing(2)

        self.lbl_name = QLabel()
        self.lbl_name.setObjectName("FloatRowName")
        self.status_pill = FloatingMiniStatusPill()

        mid_col.addWidget(self.lbl_name)
        mid_col.addWidget(self.status_pill)
        row.addLayout(mid_col, 1)

        self.btn_rec = FloatingRecordActionButton(
            recording=(streamer.status == "status_recording"),
            preparing=(streamer.status == "status_preparing"),
        )
        self.btn_rec.clicked.connect(
            lambda: self.toggle_record_requested.emit(self.streamer.id)
        )
        row.addWidget(self.btn_rec)

        self.refresh_row(phase=0.0)

    def tick_phase(self, phase: float) -> None:
        """Fast 90ms path: only animate the avatar breathing ring without rebuilding fonts/text."""
        self.avatar.set_phase(phase)

    def refresh_row(self, phase: float = 0.0) -> None:
        s = self.streamer
        self.avatar.update_state(
            s.initial, s.avatar_color, s.avatar_path, s.status, phase
        )

        raw_name = s.nickname or s.display_handle
        f_name = QFont(self.lbl_name.font())
        f_name.setPixelSize(12)
        f_name.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f_name)
        self.lbl_name.setText(
            fm.elidedText(raw_name, Qt.TextElideMode.ElideRight, 152)
        )

        if s.status == "status_preparing":
            pill_lbl = i18n.t("status_preparing")
            pill_clk = ""
        elif s.status == "status_recording":
            pill_lbl = i18n.t("status_recording")
            pill_clk = s.formatted_timer
        elif s.status == "status_live":
            live_el = s.formatted_live_elapsed or "00:00:00"
            pill_lbl = (
                i18n.t("status_live_elapsed").replace("{time}", "").strip()
            )
            pill_clk = live_el
        else:
            pill_lbl = i18n.t("status_away")
            pill_clk = s.formatted_live_elapsed or "00:00:00"

        self.status_pill.set_content(s.status, pill_lbl, pill_clk)
        self.btn_rec.set_recording(
            s.status == "status_recording",
            preparing=(s.status == "status_preparing"),
        )
        self.btn_rec._sync_tooltip()


class DesktopFloatingWidget(QWidget):
    """
    Refactored modern frosted-card desktop floating window:
    - Shows ALL live streamers (`status_recording` pinned at top -> `status_live` / `status_away`).
    - Dynamic adaptive height (up to 5 rows direct, >5 rows ultra-slim 4px scrollbar).
    - Elegant idle card when 0 streamers are live.
    - Free left-button dragging on any non-button blank area; double-click summons MainWindow.
    """

    restore_main_requested = Signal()
    closed_by_user = Signal()
    toggle_record_requested = Signal(str)
    position_changed = Signal(int, int)

    SHADOW_MARGIN = 8
    CARD_WIDTH = 282
    HEADER_HEIGHT = 32
    ROW_HEIGHT = 50
    ROW_SPACING = 4
    IDLE_HEIGHT = 48
    MAX_VISIBLE_ROWS = 5

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._drag_offset: QPoint | None = None
        self._positioned_once = False
        self._phase = 0.0
        self._streamers_ref: list[Streamer] = []
        self._active_ids_sig: tuple[tuple[str, str], ...] = ()
        self._rows: dict[str, FloatingStreamerRow] = {}

        # Outer layout holding shadow margin
        outer = QVBoxLayout(self)
        m = self.SHADOW_MARGIN
        outer.setContentsMargins(m, m, m, m)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("FloatingCardSurface")
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 80))
        self._shadow = shadow
        self.card.setGraphicsEffect(shadow)
        outer.addWidget(self.card)

        card_col = QVBoxLayout(self.card)
        card_col.setContentsMargins(10, 6, 10, 8)
        card_col.setSpacing(4)

        # Header row (Brand dot + '音栞' + Live count pill + '×' close)
        hdr = QWidget(self.card)
        hdr.setFixedHeight(24)
        hdr_row = QHBoxLayout(hdr)
        hdr_row.setContentsMargins(4, 0, 0, 0)
        hdr_row.setSpacing(6)

        self.lbl_dot = QLabel("●")
        self.lbl_title = QLabel()
        self.lbl_count = QLabel()
        self.lbl_count.setFixedHeight(18)
        self.lbl_count.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_close = FloatingCloseMicroButton(hdr)
        self.btn_close.clicked.connect(self._on_close_clicked)

        hdr_row.addWidget(self.lbl_dot)
        hdr_row.addWidget(self.lbl_title)
        hdr_row.addWidget(self.lbl_count)
        hdr_row.addStretch(1)
        hdr_row.addWidget(self.btn_close)
        card_col.addWidget(hdr)

        # Idle empty state label
        self.idle_wrap = QWidget(self.card)
        self.idle_wrap.setFixedHeight(self.IDLE_HEIGHT)
        idle_lay = QHBoxLayout(self.idle_wrap)
        idle_lay.setContentsMargins(8, 0, 8, 4)
        self.lbl_idle = QLabel()
        self.lbl_idle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        idle_lay.addWidget(self.lbl_idle)
        card_col.addWidget(self.idle_wrap)

        # Scrollable live streamer rows container
        self.scroll = QScrollArea(self.card)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        self.list_container = QWidget()
        self.list_container.setObjectName("FloatListContainer")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 2, 0)
        self.list_layout.setSpacing(self.ROW_SPACING)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.list_container)
        card_col.addWidget(self.scroll)

        # Install drag event filter across internal blank surfaces
        for w in (
            self.card,
            hdr,
            self.lbl_dot,
            self.lbl_title,
            self.lbl_count,
            self.idle_wrap,
            self.lbl_idle,
            self.scroll.viewport(),
            self.list_container,
        ):
            w.installEventFilter(self)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(90)
        self._anim_timer.timeout.connect(self._on_tick)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)

        self._apply_theme_qss()
        self._rebuild_rows(force=True)

    # Compatibility property for older tests checking `_mode`
    @property
    def _mode(self) -> str:
        if not self._rows:
            return "idle"
        for r in self._rows.values():
            if r.streamer.status == "status_recording":
                return "recording"
        return "live"

    def _on_lang_changed(self, _lang: str) -> None:
        self._rebuild_rows(force=True)

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_theme_qss()
        self.update()

    def _apply_theme_qss(self) -> None:
        c = theme_mgr.colors
        is_dark = theme_mgr.is_dark

        self._shadow.setColor(
            QColor(0, 0, 0, 95) if is_dark else QColor(45, 38, 30, 38)
        )
        card_rgba = (
            "rgba(44, 43, 40, 242)" if is_dark else "rgba(245, 242, 236, 246)"
        )
        row_hover = (
            "rgba(255, 255, 255, 11)" if is_dark else "rgba(0, 0, 0, 8)"
        )
        sb_handle = "#4A4741" if is_dark else "#C7C0B4"

        self.setStyleSheet(
            f"""
            QWidget {{
                font-family: {FONT_FAMILIES};
            }}
            QFrame#FloatingCardSurface {{
                background-color: {card_rgba};
                border: 1px solid {c['border_hover']};
                border-radius: 14px;
            }}
            QWidget#FloatListContainer, QScrollArea {{
                background: transparent;
                border: none;
            }}
            QFrame#FloatStreamerRow {{
                background-color: transparent;
                border: none;
                border-radius: 10px;
            }}
            QFrame#FloatStreamerRow:hover {{
                background-color: {row_hover};
            }}
            QLabel#FloatRowName {{
                font-size: 12.5px;
                font-weight: 600;
                color: {c['text_primary']};
                background: transparent;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 4px;
                margin: 2px 0px 2px 0px;
            }}
            QScrollBar::handle:vertical {{
                background: {sb_handle};
                min-height: 22px;
                border-radius: 2px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
                height: 0px;
            }}
            """
        )
        self.lbl_dot.setStyleSheet(
            f"font-size: 9px; color: {c['coral']}; background: transparent;"
        )
        self.lbl_title.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {c['text_secondary']}; background: transparent;"
        )
        self.lbl_count.setStyleSheet(
            f"background-color: {c['sage_bg']}; color: {c['sage_badge_fg']}; "
            f"border: 1px solid {c['sage_border']}; border-radius: 9px; "
            "padding: 0 7px; font-size: 10.5px; font-weight: 600;"
        )
        self.lbl_idle.setStyleSheet(
            f"font-size: 12px; color: {c['text_muted']}; background: transparent;"
        )

    def bind_streamers(self, streamers: list[Streamer]) -> None:
        self._streamers_ref = streamers
        if self.isVisible():
            self._rebuild_rows(force=False)

    def refresh_snapshot(self) -> None:
        if self.isVisible():
            self._rebuild_rows(force=False)

    def set_saved_position(self, x: int, y: int) -> None:
        self._positioned_once = True
        self.move(int(x), int(y))
        self._clamp_to_visible_screens()

    def _clamp_to_visible_screens(self) -> None:
        screens = QGuiApplication.screens()
        if not screens:
            return
        center = self.frameGeometry().center()
        target_screen = None
        for scr in screens:
            if scr.availableGeometry().contains(center):
                target_screen = scr
                break
        if target_screen is None:
            target_screen = QGuiApplication.primaryScreen() or screens[0]
        avail = target_screen.availableGeometry()
        max_x = max(avail.left(), avail.right() - self.width() + 1)
        max_y = max(avail.top(), avail.bottom() - self.height() + 1)
        nx = max(avail.left(), min(self.x(), max_x))
        ny = max(avail.top(), min(self.y(), max_y))
        if nx != self.x() or ny != self.y():
            self.move(nx, ny)

    def show_floating(self) -> None:
        self._rebuild_rows(force=True)
        if not self._positioned_once:
            self._place_default_top_right()
            self._positioned_once = True
        else:
            self._clamp_to_visible_screens()
        self.show()
        self.raise_()
        self._sync_timer()

    def close_floating(self) -> None:
        self._anim_timer.stop()
        self.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._rebuild_rows(force=False)
        self._sync_timer()

    def hideEvent(self, event) -> None:
        self._anim_timer.stop()
        super().hideEvent(event)

    def _place_default_top_right(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = avail.right() - self.width() - 24
            y = avail.top() + 36
            self.move(max(avail.left() + 8, x), max(avail.top() + 8, y))

    def _active_live_streamers(self) -> list[Streamer]:
        """Return ALL currently live streamers sorted: Recording/Preparing FIRST -> Live unrecorded."""
        live_list = [
            s
            for s in self._streamers_ref
            if s.status
            in (
                "status_recording",
                "status_preparing",
                "status_live",
                "status_away",
            )
        ]
        return sorted(
            live_list,
            key=lambda s: (
                _LIVE_FLOAT_PRIORITY.get(s.status, 9),
                0 if s.is_pinned else 1,
                -s.created_at,
            ),
        )

    def _install_row_drag_filters(self, row: FloatingStreamerRow) -> None:
        for w in (row, row.avatar, row.lbl_name, row.status_pill):
            w.installEventFilter(self)

    def _clear_rows(self) -> None:
        while self.list_layout.count():
            it = self.list_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._rows.clear()

    def _rebuild_rows(self, force: bool = False) -> None:
        active = self._active_live_streamers()
        sig = tuple((s.id, s.status) for s in active)

        self.lbl_title.setText(i18n.t("float_title"))
        self.lbl_idle.setText(i18n.t("float_idle"))

        count = len(active)
        if count > 0:
            self.lbl_count.setText(
                i18n.t("float_live_count").format(count=count)
            )
            self.lbl_count.setVisible(True)
        else:
            self.lbl_count.setVisible(False)

        if force or sig != self._active_ids_sig:
            self._active_ids_sig = sig
            self._clear_rows()

            if count == 0:
                self.idle_wrap.setVisible(True)
                self.scroll.setVisible(False)
            else:
                self.idle_wrap.setVisible(False)
                self.scroll.setVisible(True)
                for s in active:
                    row = FloatingStreamerRow(s, self.list_container)
                    row.toggle_record_requested.connect(
                        self.toggle_record_requested.emit
                    )
                    self._install_row_drag_filters(row)
                    self._rows[s.id] = row
                    self.list_layout.addWidget(row)
        else:
            for row in self._rows.values():
                row.refresh_row(self._phase)

        self._adjust_dynamic_height(count)
        self._sync_timer()

    def _adjust_dynamic_height(self, live_count: int) -> None:
        outer_w = self.CARD_WIDTH + self.SHADOW_MARGIN * 2
        # Card vertical overhead: top/bottom card margins (6 + 8 = 14) + header (24) + spacing (4) = 42
        card_overhead = 44

        if live_count == 0:
            card_h = card_overhead + self.IDLE_HEIGHT
            self.list_container.setFixedHeight(0)
            self.scroll.setFixedHeight(0)
        else:
            full_h = (
                live_count * self.ROW_HEIGHT
                + max(0, live_count - 1) * self.ROW_SPACING
            )
            self.list_container.setFixedHeight(full_h)
            vis_rows = min(live_count, self.MAX_VISIBLE_ROWS)
            list_h = (
                vis_rows * self.ROW_HEIGHT
                + max(0, vis_rows - 1) * self.ROW_SPACING
            )
            self.scroll.setFixedHeight(list_h)
            self.scroll.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded
                if live_count > self.MAX_VISIBLE_ROWS
                else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )
            card_h = card_overhead + list_h

        outer_h = card_h + self.SHADOW_MARGIN * 2
        if self.width() != outer_w or self.height() != outer_h:
            self.setFixedSize(outer_w, outer_h)
            if self._positioned_once:
                self._clamp_to_visible_screens()

    def _sync_timer(self) -> None:
        if self.isVisible() and len(self._rows) > 0:
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            self._anim_timer.stop()
            self._phase = 0.0

    def _on_tick(self) -> None:
        self._phase = (self._phase + 0.16) % (2.0 * math.pi)
        cnt = getattr(self, "_tick_count", 0) + 1
        self._tick_count = cnt
        # Full text/clock refresh ~1/sec (every 11 ticks of 90ms); only animate ring on other ticks
        if cnt % 11 == 0:
            for row in self._rows.values():
                row.refresh_row(self._phase)
        else:
            for row in self._rows.values():
                row.tick_phase(self._phase)

    def _on_close_clicked(self) -> None:
        self.close_floating()
        self.closed_by_user.emit()

    # --- Unified Blank-Area Dragging, Double-Click Summon & Context Menu ---

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(watched, QAbstractButton):
            return super().eventFilter(watched, event)

        et = event.type()
        if et == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = (
                    event.globalPosition().toPoint()
                    - self.frameGeometry().topLeft()
                )
                event.accept()
                return True
        elif et == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
            if (
                self._drag_offset is not None
                and event.buttons() & Qt.MouseButton.LeftButton
            ):
                self.move(
                    event.globalPosition().toPoint() - self._drag_offset
                )
                event.accept()
                return True
        elif et == QEvent.Type.MouseButtonRelease and isinstance(
            event, QMouseEvent
        ):
            if (
                event.button() == Qt.MouseButton.LeftButton
                and self._drag_offset is not None
            ):
                self._drag_offset = None
                self._clamp_to_visible_screens()
                self.position_changed.emit(self.x(), self.y())
                event.accept()
                return True
        elif et == QEvent.Type.MouseButtonDblClick and isinstance(
            event, QMouseEvent
        ):
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = None
                self.restore_main_requested.emit()
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint()
                - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.restore_main_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        act_show = menu.addAction(i18n.t("tray_show"))
        act_show.triggered.connect(self.restore_main_requested.emit)
        menu.addSeparator()
        act_close = menu.addAction(i18n.t("mini_close"))
        act_close.triggered.connect(self._on_close_clicked)
        menu.exec(event.globalPos())
