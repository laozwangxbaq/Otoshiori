"""In-window draggable, closable live session history panel (clamped strictly inside MainWindow)."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .i18n import i18n
from .models import (
    LiveSessionRecord,
    Streamer,
    format_duration_hms,
    format_live_timestamp_mdhm,
)
from .theme import tabular_font, theme_mgr
from .widgets import AvatarBadge


class _PanelCloseButton(QPushButton):
    """Minimalist circular '×' close button for the in-window history panel."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(26, 26)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        theme_mgr.theme_changed.connect(self._on_visual)

    def _on_visual(self, *_args) -> None:
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse()
        if hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["icon_hover_bg"]))
            p.drawRoundedRect(QRectF(1.0, 1.0, 24.0, 24.0), 7.0, 7.0)
        pen = QPen(
            QColor(c["text_primary"] if hovered else c["text_muted"]), 1.5
        )
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        cx, cy, d = 13.0, 13.0, 4.2
        p.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
        p.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))
        p.end()


class LiveHistoryOverlayPanel(QFrame):
    """
    Child overlay panel inside MainWindow:
    - Shows streamer avatar + nickname + @handle on header.
    - Draggable ONLY within MainWindow's bounds (cannot fly outside).
    - Real-time loading state + scrollable list of live start/finish timestamps.
    """

    PANEL_WIDTH = 390
    PANEL_HEIGHT = 420
    MARGIN_X = 12
    MARGIN_TOP = 68
    MARGIN_BOTTOM = 12

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("LiveHistoryPanel")
        self.setFixedSize(self.PANEL_WIDTH, self.PANEL_HEIGHT)
        self.hide()

        self._streamer_id: str = ""
        self._streamer: Streamer | None = None
        self._sessions: list[LiveSessionRecord] = []
        self._loading: bool = False
        self._error_note: str = ""
        self._dragging: bool = False
        self._drag_offset: QPoint = QPoint()

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 110))
        self.setGraphicsEffect(shadow)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- Draggable Header (Avatar + Nickname + Close) ---
        self.header = QFrame(self)
        self.header.setObjectName("LiveHistoryHeader")
        self.header.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        hdr_row = QHBoxLayout(self.header)
        hdr_row.setContentsMargins(16, 14, 12, 12)
        hdr_row.setSpacing(11)

        self.avatar = AvatarBadge("♪", "#5A6B5E", avatar_path="", diameter=38)
        hdr_row.addWidget(self.avatar)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 1, 0, 1)
        title_col.setSpacing(2)
        self.lbl_name = QLabel()
        self.lbl_name.setObjectName("CardTitle")
        self.lbl_sub = QLabel()
        self.lbl_sub.setObjectName("CardSubtle")
        title_col.addWidget(self.lbl_name)
        title_col.addWidget(self.lbl_sub)
        hdr_row.addLayout(title_col, 1)

        self.btn_close = _PanelCloseButton(self.header)
        self.btn_close.clicked.connect(self.hide)
        hdr_row.addWidget(self.btn_close, 0, Qt.AlignmentFlag.AlignTop)

        root.addWidget(self.header)

        # --- Live status / loading banner ---
        self.lbl_state = QLabel()
        self.lbl_state.setContentsMargins(16, 6, 16, 4)
        self.lbl_state.setWordWrap(True)
        self.lbl_state.hide()
        root.addWidget(self.lbl_state)

        # --- Scrollable Session List ---
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._list_container = QWidget()
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(14, 8, 14, 14)
        self._list_layout.setSpacing(8)
        self.scroll.setWidget(self._list_container)
        root.addWidget(self.scroll, 1)

        i18n.language_changed.connect(self._on_visual_change)
        theme_mgr.theme_changed.connect(self._on_visual_change)
        self._apply_theme()

    @property
    def current_streamer_id(self) -> str:
        return self._streamer_id

    def _on_visual_change(self, *_args) -> None:
        self._apply_theme()
        if self.isVisible() and self._streamer is not None:
            self._render_header()
            self._render_sessions()

    def _apply_theme(self) -> None:
        c = theme_mgr.colors
        self.setStyleSheet(
            f"""
            QFrame#LiveHistoryPanel {{
                background-color: {c['bg_elevated']};
                border: 1px solid {c['border_hover']};
                border-radius: 14px;
            }}
            QFrame#LiveHistoryHeader {{
                background-color: {c['bg_card']};
                border-top-left-radius: 13px;
                border-top-right-radius: 13px;
                border-bottom: 1px solid {c['border_subtle']};
            }}
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            """
        )
        self._list_container.setStyleSheet("background: transparent;")
        self.lbl_state.setStyleSheet(
            f"font-size: 11.5px; color: {c['text_muted']}; background: transparent;"
        )

    def open_for_streamer(
        self,
        streamer: Streamer,
        sessions: list[LiveSessionRecord],
        loading: bool = True,
    ) -> None:
        self._streamer_id = streamer.id
        self._streamer = streamer
        self._sessions = list(sessions)
        self._loading = loading
        self._error_note = ""

        self._render_header()
        self._render_sessions()

        if not self.isVisible():
            self._center_in_parent()
            self.show()
        self.clamp_to_parent()
        self.raise_()

    def update_sessions(
        self,
        streamer: Streamer,
        sessions: list[LiveSessionRecord],
        loading: bool = False,
        error_note: str = "",
    ) -> None:
        if streamer.id != self._streamer_id:
            return
        self._streamer = streamer
        self._sessions = list(sessions)
        self._loading = loading
        self._error_note = error_note
        self._render_header()
        self._render_sessions()

    def _render_header(self) -> None:
        s = self._streamer
        if s is None:
            return
        self.avatar.set_data(s.initial, s.avatar_color, s.avatar_path)
        self.lbl_name.setText(s.nickname or s.username)
        self.lbl_sub.setText(f"{s.display_handle} · {i18n.t('live_history_title')}")

    def _clear_sessions(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_sessions(self) -> None:
        c = theme_mgr.colors
        if self._loading:
            self.lbl_state.setText(i18n.t("live_history_loading"))
            self.lbl_state.setStyleSheet(
                f"font-size: 11.5px; color: {c['coral']}; background: transparent;"
            )
            self.lbl_state.show()
        elif self._error_note:
            self.lbl_state.setText(self._error_note)
            self.lbl_state.setStyleSheet(
                f"font-size: 11.5px; color: {c['amber']}; background: transparent;"
            )
            self.lbl_state.show()
        else:
            self.lbl_state.hide()

        self._clear_sessions()
        lang = i18n.lang

        if not self._sessions:
            if not self._loading:
                lbl_empty = QLabel(i18n.t("live_history_empty"))
                lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl_empty.setStyleSheet(
                    f"color: {c['text_muted']}; font-size: 12.5px; padding: 36px 0;"
                )
                self._list_layout.addWidget(lbl_empty)
            self._list_layout.addStretch(1)
            return

        for rec in self._sessions:
            card = QFrame()
            card.setStyleSheet(
                f"background-color: {c['bg_card']}; "
                f"border: 1px solid {c['border_subtle']}; "
                "border-radius: 10px;"
            )
            col = QVBoxLayout(card)
            col.setContentsMargins(12, 9, 12, 9)
            col.setSpacing(4)

            start_str = (
                format_live_timestamp_mdhm(rec.start_time, lang)
                if rec.start_time > 0
                else "--"
            )
            if rec.finish_time > 0:
                end_str = format_live_timestamp_mdhm(rec.finish_time, lang)
                end_color = c["text_secondary"]
            else:
                end_str = i18n.t("live_history_ongoing")
                end_color = c["sage_bright"]

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(6)

            lbl_start = QLabel(f"{i18n.t('live_history_start')}  {start_str}")
            lbl_start.setFont(tabular_font(12))
            lbl_start.setStyleSheet(
                f"color: {c['text_primary']}; border: none; background: transparent;"
            )
            top_row.addWidget(lbl_start)

            top_row.addStretch(1)

            dur_s = rec.duration_seconds
            if dur_s > 0:
                lbl_dur = QLabel(format_duration_hms(dur_s))
                lbl_dur.setFont(tabular_font(11))
                lbl_dur.setStyleSheet(
                    f"color: {c['text_muted']}; border: none; background: transparent;"
                )
                top_row.addWidget(lbl_dur)

            col.addLayout(top_row)

            lbl_end = QLabel(f"{i18n.t('live_history_end')}  {end_str}")
            lbl_end.setFont(tabular_font(12))
            lbl_end.setStyleSheet(
                f"color: {end_color}; border: none; background: transparent;"
            )
            col.addWidget(lbl_end)

            if rec.title:
                lbl_ti = QLabel(rec.title)
                lbl_ti.setWordWrap(True)
                lbl_ti.setStyleSheet(
                    f"color: {c['text_muted']}; font-size: 11px; border: none; background: transparent;"
                )
                col.addWidget(lbl_ti)

            self._list_layout.addWidget(card)

        self._list_layout.addStretch(1)

    # --- Strict In-Window Dragging & Clamping ---

    def _center_in_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = (parent.width() - self.width()) // 2
        y = max(self.MARGIN_TOP, (parent.height() - self.height()) // 2)
        self.move(self._clamped_pos(QPoint(x, y)))

    def _clamped_pos(self, pos: QPoint) -> QPoint:
        parent = self.parentWidget()
        if parent is None:
            return pos
        max_x = max(self.MARGIN_X, parent.width() - self.width() - self.MARGIN_X)
        max_y = max(
            self.MARGIN_TOP, parent.height() - self.height() - self.MARGIN_BOTTOM
        )
        cx = max(self.MARGIN_X, min(pos.x(), max_x))
        cy = max(self.MARGIN_TOP, min(pos.y(), max_y))
        return QPoint(cx, cy)

    def clamp_to_parent(self) -> None:
        if self.isVisible():
            self.move(self._clamped_pos(self.pos()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.header.geometry().contains(event.position().toPoint())
            and not self.btn_close.geometry().contains(
                self.header.mapFromParent(event.position().toPoint())
            )
        ):
            self._dragging = True
            self._drag_offset = event.position().toPoint()
            self.header.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            self.raise_()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            parent = self.parentWidget()
            if parent is not None:
                p_in_parent = self.mapToParent(event.position().toPoint())
                target = p_in_parent - self._drag_offset
                self.move(self._clamped_pos(target))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.header.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
            event.accept()
            return
        super().mouseReleaseEvent(event)
