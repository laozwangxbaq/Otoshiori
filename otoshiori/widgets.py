"""Theme-reactive minimalist PySide6 widgets: avatars, live-elapsed pills, OBS profile selector, groups bar & icons."""

from __future__ import annotations

from collections import OrderedDict
import math
import os
from pathlib import Path
import weakref

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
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
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from .i18n import i18n
from .models import MODE_KEYS, normalize_mode_key
from .theme import theme_mgr


class BrandMark(QWidget):
    """Subtle warm coral bookmark emblem in the top navigation bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(22, 22)
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        rx, ry, rw, rh = 4.0, 2.5, 14.0, 17.5
        path.moveTo(rx, ry + 3)
        path.quadTo(rx, ry, rx + 3, ry)
        path.lineTo(rx + rw - 3, ry)
        path.quadTo(rx + rw, ry, rx + rw, ry + 3)
        path.lineTo(rx + rw, ry + rh)
        path.lineTo(rx + rw * 0.5, ry + rh - 4.2)
        path.lineTo(rx, ry + rh)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme_mgr.c("coral")))
        p.drawPath(path)

        p.setBrush(QColor(theme_mgr.c("coral_text")))
        p.drawEllipse(QPointF(11.0, 9.5), 2.1, 2.1)
        p.end()


_AVATAR_PIXMAP_CACHE: OrderedDict[tuple[str, int], tuple[int, QPixmap]] = OrderedDict()
_AVATAR_CACHE_MAX = 128


def load_cached_avatar_pixmap(avatar_path: str, target_px: int = 96) -> QPixmap | None:
    """Return a shared, HiDPI-friendly cached QPixmap keyed by (path, target_px) with mtime validation."""
    if not avatar_path:
        return None
    try:
        st = os.stat(avatar_path)
    except OSError:
        return None
    mtime_ns = st.st_mtime_ns
    key = (avatar_path, target_px)
    cached = _AVATAR_PIXMAP_CACHE.get(key)
    if cached is not None and cached[0] == mtime_ns:
        _AVATAR_PIXMAP_CACHE.move_to_end(key)
        return cached[1]
    pm = QPixmap(avatar_path)
    if pm.isNull():
        return None
    if target_px > 0 and (pm.width() > target_px or pm.height() > target_px):
        pm = pm.scaled(
            target_px,
            target_px,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
    _AVATAR_PIXMAP_CACHE[key] = (mtime_ns, pm)
    _AVATAR_PIXMAP_CACHE.move_to_end(key)
    while len(_AVATAR_PIXMAP_CACHE) > _AVATAR_CACHE_MAX:
        _AVATAR_PIXMAP_CACHE.popitem(last=False)
    return pm


def clear_avatar_pixmap_cache() -> None:
    _AVATAR_PIXMAP_CACHE.clear()


class _SharedBreathClock:
    """Single shared 55ms QTimer driving all visible StatusCapsule breathing animations."""

    def __init__(self) -> None:
        self._targets: weakref.WeakSet = weakref.WeakSet()
        self._timer: QTimer | None = None

    def _ensure_timer(self) -> QTimer:
        if self._timer is None:
            self._timer = QTimer()
            self._timer.setInterval(55)
            self._timer.timeout.connect(self._tick_all)
        return self._timer

    def register(self, widget) -> None:
        self._targets.add(widget)
        timer = self._ensure_timer()
        if not timer.isActive():
            timer.start()

    def unregister(self, widget) -> None:
        self._targets.discard(widget)
        if not self._targets and self._timer is not None and self._timer.isActive():
            self._timer.stop()

    def _tick_all(self) -> None:
        alive = list(self._targets)
        if not alive:
            if self._timer is not None:
                self._timer.stop()
            return
        for w in alive:
            try:
                if w.isVisible():
                    w._tick_breath()
                else:
                    self._targets.discard(w)
            except RuntimeError:
                self._targets.discard(w)


_shared_breath_clock = _SharedBreathClock()


class AvatarBadge(QWidget):
    """Circular avatar displaying cached 96x96 local image or organic initial fallback."""

    def __init__(
        self,
        initial: str,
        color_hex: str,
        avatar_path: str = "",
        diameter: int = 42,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._initial = initial
        self._color = QColor(color_hex)
        self._avatar_path = avatar_path
        self._diameter = diameter
        self._pix: QPixmap | None = None
        self.setFixedSize(diameter, diameter)
        self._load_pixmap()
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    def _load_pixmap(self) -> None:
        self._pix = load_cached_avatar_pixmap(
            self._avatar_path, target_px=self._diameter * 2
        )

    def release_cache(self) -> None:
        self._pix = None

    def set_data(
        self, initial: str, color_hex: str, avatar_path: str = ""
    ) -> None:
        path_changed = avatar_path != self._avatar_path
        self._initial = initial
        self._color = QColor(color_hex)
        self._avatar_path = avatar_path
        if path_changed or self._pix is None:
            self._load_pixmap()
        self.update()

    def paintEvent(self, _event) -> None:
        if self._pix is None and self._avatar_path:
            self._load_pixmap()

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(1.0, 1.0, self._diameter - 2.0, self._diameter - 2.0)

        if self._pix is not None and not self._pix.isNull():
            clip = QPainterPath()
            clip.addEllipse(rect)
            p.save()
            p.setClipPath(clip)
            p.drawPixmap(rect.toRect(), self._pix)
            p.restore()

            ring = (
                QColor(255, 255, 255, 28)
                if theme_mgr.is_dark
                else QColor(0, 0, 0, 22)
            )
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ring, 1.0))
            p.drawEllipse(rect)
        else:
            p.setBrush(self._color)
            ring = (
                QColor(255, 255, 255, 22)
                if theme_mgr.is_dark
                else QColor(0, 0, 0, 16)
            )
            p.setPen(QPen(ring, 1.0))
            p.drawEllipse(rect)

            font = self.font()
            font.setPixelSize(int(self._diameter * 0.40))
            font.setWeight(QFont.Weight.DemiBold)
            p.setFont(font)
            p.setPen(QColor("#F4EFE7"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._initial)
        p.end()


class PinBadgeButton(QPushButton):
    """Subtle clickable pin bookmark micro-button next to streamer nickname."""

    def __init__(self, pinned: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pinned = pinned
        self.setFixedSize(20, 20)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    @property
    def pinned(self) -> bool:
        return self._pinned

    def set_pinned(self, pinned: bool) -> None:
        if pinned != self._pinned:
            self._pinned = pinned
            self.update()

    def paintEvent(self, _event) -> None:
        hovered = self.underMouse()
        if not self._pinned and not hovered:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors

        if hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["icon_hover_bg"]))
            p.drawRoundedRect(QRectF(1.0, 1.0, 18.0, 18.0), 5.0, 5.0)

        col = QColor(c["coral"] if self._pinned else c["text_muted"])
        path = QPainterPath()
        rx, ry, rw, rh = 6.0, 3.5, 8.0, 13.0
        path.moveTo(rx, ry + 2.0)
        path.quadTo(rx, ry, rx + 2.0, ry)
        path.lineTo(rx + rw - 2.0, ry)
        path.quadTo(rx + rw, ry, rx + rw, ry + 2.0)
        path.lineTo(rx + rw, ry + rh)
        path.lineTo(rx + rw * 0.5, ry + rh - 3.2)
        path.lineTo(rx, ry + rh)
        path.closeSubpath()

        if self._pinned:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
        else:
            p.setPen(QPen(col, 1.25))
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class StatusCapsule(QWidget):
    """
    Rounded status pill displaying:
    - Recording: `● 录制中 00:12:34`
    - Live with `create_time`: `● 已播 01:24:15` / `● 配信中 01:24:15`
    - Away with `create_time`: `● 暂离中 01:24:50`
    - Offline: `● 未开播`
    """

    def __init__(
        self,
        status_key: str = "status_offline",
        timer_text: str = "",
        live_elapsed_text: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._status = status_key
        self._timer_text = timer_text
        self._live_elapsed_text = live_elapsed_text
        self._phase = 0.0
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        i18n.language_changed.connect(self._on_visual_change)
        theme_mgr.theme_changed.connect(self._on_visual_change)

    def _on_visual_change(self, *_args) -> None:
        self.updateGeometry()
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_animation()

    def hideEvent(self, event) -> None:
        _shared_breath_clock.unregister(self)
        super().hideEvent(event)

    def set_state(
        self,
        status_key: str,
        timer_text: str = "",
        live_elapsed_text: str = "",
    ) -> None:
        changed = (
            self._status != status_key
            or self._timer_text != timer_text
            or self._live_elapsed_text != live_elapsed_text
        )
        self._status = status_key
        self._timer_text = timer_text
        self._live_elapsed_text = live_elapsed_text
        self._sync_animation()
        if changed:
            self.updateGeometry()
            self.update()

    def _sync_animation(self) -> None:
        if self.isVisible() and self._status in (
            "status_live",
            "status_preparing",
            "status_recording",
            "status_away",
        ):
            _shared_breath_clock.register(self)
        else:
            _shared_breath_clock.unregister(self)
            self._phase = 0.0

    def _tick_breath(self) -> None:
        speed = (
            0.18
            if self._status == "status_preparing"
            else (
                0.16
                if self._status == "status_recording"
                else (0.10 if self._status == "status_live" else 0.07)
            )
        )
        self._phase = (self._phase + speed) % (2.0 * math.pi)
        self.update()

    def _palette_for_status(self) -> tuple[QColor, QColor, QColor]:
        c = theme_mgr.colors
        if self._status == "status_recording":
            return (
                QColor(c["rec_bg"]),
                QColor(c["rec_border"]),
                QColor(c["sage_bright"]),
            )
        if self._status == "status_preparing":
            return (
                QColor(c["amber_bg"]),
                QColor(c["amber_border"]),
                QColor(c["amber"]),
            )
        if self._status == "status_live":
            return (
                QColor(c["sage_bg"]),
                QColor(c["sage_border"]),
                QColor(c["sage"]),
            )
        if self._status == "status_away":
            return (
                QColor(c["amber_bg"]),
                QColor(c["amber_border"]),
                QColor(c["amber"]),
            )
        return (
            QColor(c["offline_bg"]),
            QColor(c["offline_border"]),
            QColor(c["offline_fg"]),
        )

    def _compose_parts(self) -> tuple[str, str]:
        """Return `(label_prefix, tabular_clock_suffix)`."""
        if self._status == "status_preparing":
            return i18n.t("status_preparing"), ""
        if self._status == "status_recording":
            return i18n.t("status_recording"), (self._timer_text or "00:00:00")
        if self._status == "status_live":
            # Always render real-time `已播 HH:MM:SS` / `配信中 HH:MM:SS`
            prefix = i18n.t("status_live_elapsed").replace("{time}", "").strip()
            return prefix, (self._live_elapsed_text or "00:00:00")
        if self._status == "status_away":
            return i18n.t("status_away"), (self._live_elapsed_text or "00:00:00")
        return i18n.t(self._status), ""

    def _label_font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.Medium)
        return f

    def _mono_font(self) -> QFont:
        f = QFont("Cascadia Mono")
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.Medium)
        return f

    def sizeHint(self) -> QSize:
        label, clock_str = self._compose_parts()
        fm_label = QFontMetrics(self._label_font())
        w = 24 + fm_label.horizontalAdvance(label) + 12
        if clock_str:
            fm_mono = QFontMetrics(self._mono_font())
            w += 6 + fm_mono.horizontalAdvance(clock_str) + 4
        return QSize(max(78, w), 28)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        bg, border, fg = self._palette_for_status()
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, 13.5, 13.5)

        dot_cx = 14.5
        dot_cy = self.height() / 2.0
        if self._status in (
            "status_live",
            "status_preparing",
            "status_recording",
            "status_away",
        ):
            pulse = 0.5 + 0.5 * math.sin(self._phase)
            halo_color = QColor(fg)
            halo_color.setAlphaF(0.10 + 0.18 * pulse)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo_color)
            p.drawEllipse(QPointF(dot_cx, dot_cy), 5.6, 5.6)

            dot_color = QColor(fg)
            dot_color.setAlphaF(0.50 + 0.50 * pulse)
            p.setBrush(dot_color)
            p.drawEllipse(QPointF(dot_cx, dot_cy), 3.3, 3.3)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawEllipse(QPointF(dot_cx, dot_cy), 3.0, 3.0)

        x = 24.0
        label, clock_str = self._compose_parts()
        p.setFont(self._label_font())
        p.setPen(fg)
        fm_label = QFontMetrics(self._label_font())
        label_w = fm_label.horizontalAdvance(label)
        p.drawText(
            QRectF(x, 0, label_w + 2, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )
        x += label_w + 6.0

        if clock_str:
            p.setFont(self._mono_font())
            timer_col = QColor(fg)
            timer_col.setAlphaF(0.88)
            p.setPen(timer_col)
            p.drawText(
                QRectF(x, 0.5, self.width() - x - 8, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                clock_str,
            )
        p.end()


class SmoothToggle(QAbstractButton):
    """Animated smooth pill toggle switch (theme-reactive)."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedSize(36, 20)

        self._offset = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate_to)
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = value
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _animate_to(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setCheckedSilent(self, checked: bool) -> None:
        self.blockSignals(True)
        self.setChecked(checked)
        self._offset = 1.0 if checked else 0.0
        self.blockSignals(False)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(36, 20)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        c = theme_mgr.colors
        off_c = QColor(c["switch_off"])
        on_c = QColor(c["switch_on"])
        t = self._offset
        track = QColor(
            int(off_c.red() + (on_c.red() - off_c.red()) * t),
            int(off_c.green() + (on_c.green() - off_c.green()) * t),
            int(off_c.blue() + (on_c.blue() - off_c.blue()) * t),
        )

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        border_col = (
            QColor(255, 255, 255, 16)
            if theme_mgr.is_dark
            else QColor(0, 0, 0, 18)
        )
        p.setPen(QPen(border_col, 1.0))
        p.setBrush(track)
        p.drawRoundedRect(rect, 9.5, 9.5)

        margin = 2.5
        d = self.height() - margin * 2.0
        x = margin + (self.width() - d - margin * 2.0) * t
        thumb_off = QColor(c["thumb_off"])
        thumb_on = QColor(c["thumb_on"])
        thumb = QColor(
            int(thumb_off.red() + (thumb_on.red() - thumb_off.red()) * t),
            int(thumb_off.green() + (thumb_on.green() - thumb_off.green()) * t),
            int(thumb_off.blue() + (thumb_on.blue() - thumb_off.blue()) * t),
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(thumb)
        p.drawEllipse(QRectF(x, margin, d, d))
        p.end()


class LabeledToggle(QWidget):
    """Compact label + SmoothToggle pair with full-label clickability."""

    toggled = Signal(bool)

    def __init__(
        self, i18n_key: str, checked: bool = True, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._key = i18n_key
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.label = QLabel()
        self.switch = SmoothToggle(checked=checked)
        self.switch.toggled.connect(self.toggled.emit)

        layout.addWidget(self.label)
        layout.addWidget(self.switch)

        self.retranslate()
        self._apply_theme()
        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_theme()

    def retranslate(self) -> None:
        self.label.setText(i18n.t(self._key))

    def _apply_theme(self) -> None:
        self.label.setStyleSheet(
            f"font-size: 12px; color: {theme_mgr.c('text_secondary')}; background: transparent;"
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.switch.toggle()
            event.accept()
            return
        super().mousePressEvent(event)


class ModeSelector(QPushButton):
    """Minimalist capsule dropdown selector for simplified 3 modes: OBS / 本地 MP3 / 本地 MP4."""

    mode_changed = Signal(str)

    def __init__(self, current_mode: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode = normalize_mode_key(current_mode)
        self.setObjectName("ModeSelectorBtn")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedWidth(126)
        self.setFixedHeight(30)
        self.clicked.connect(self._open_menu)
        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self._refresh_text()

    def _on_lang_changed(self, _lang: str) -> None:
        self._refresh_text()

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode_key: str) -> None:
        norm = normalize_mode_key(mode_key)
        self._mode = norm
        self._refresh_text()

    def _refresh_text(self) -> None:
        self.setText(i18n.t(self._mode))
        self.update()

    def _open_menu(self) -> None:
        menu = QMenu(self)
        menu.setMinimumWidth(self.width())
        for key in MODE_KEYS:
            prefix = "●  " if key == self._mode else "    "
            act = menu.addAction(f"{prefix}{i18n.t(key)}")
            act.triggered.connect(lambda _checked=False, k=key: self._select(k))
        pos = self.mapToGlobal(self.rect().bottomLeft())
        pos.setY(pos.y() + 4)
        menu.exec(pos)

    def _select(self, key: str) -> None:
        if key != self._mode:
            self._mode = key
            self._refresh_text()
            self.mode_changed.emit(key)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(theme_mgr.c("text_muted")), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        path = QPainterPath()
        path.moveTo(cx - 3.5, cy - 1.5)
        path.lineTo(cx, cy + 2.2)
        path.lineTo(cx + 3.5, cy - 1.5)
        p.drawPath(path)
        p.end()


class ObsProfileSelector(QPushButton):
    """
    Compact OBS Profile (partition) selector pill shown on StreamerCard when mode == 'mode_obs'.
    Includes an inline '↻ 刷新 / 更新' item at the bottom of its dropdown menu.
    """

    profile_changed = Signal(str)
    refresh_profiles_requested = Signal()

    def __init__(
        self,
        selected_profile: str = "",
        profiles: list[str] | None = None,
        current_obs_profile: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._selected = selected_profile.strip()
        self._profiles = list(profiles or [])
        self._current_obs = current_obs_profile.strip()

        self.setObjectName("ModeSelectorBtn")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedWidth(114)
        self.setFixedHeight(30)
        self.clicked.connect(self._open_menu)
        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self._refresh_text()

    def _on_lang_changed(self, _lang: str) -> None:
        self._refresh_text()

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    def set_profiles_state(
        self,
        selected_profile: str,
        profiles: list[str],
        current_obs_profile: str = "",
    ) -> None:
        self._selected = selected_profile.strip()
        self._profiles = list(profiles)
        if current_obs_profile.strip():
            self._current_obs = current_obs_profile.strip()
        self._refresh_text()

    def _effective_label(self) -> str:
        raw = self._selected or self._current_obs or i18n.t("obs_profile_placeholder")
        fm = QFontMetrics(self.font())
        return fm.elidedText(raw, Qt.TextElideMode.ElideRight, 86)

    def _refresh_text(self) -> None:
        self.setText(self._effective_label())
        self.update()

    def _open_menu(self) -> None:
        menu = QMenu(self)
        menu.setMinimumWidth(160)

        items = list(self._profiles)
        if self._selected and self._selected not in items:
            items.insert(0, self._selected)

        if items:
            for prof in items:
                is_sel = prof == (self._selected or self._current_obs)
                prefix = "●  " if is_sel else "    "
                suffix = (
                    f"  ({i18n.t('obs_profile_current')})"
                    if prof == self._current_obs
                    else ""
                )
                act = menu.addAction(f"{prefix}{prof}{suffix}")
                act.triggered.connect(lambda _c=False, p=prof: self._choose(p))
        else:
            empty_act = menu.addAction(f"    {i18n.t('obs_profile_placeholder')}")
            empty_act.setEnabled(False)

        menu.addSeparator()
        act_ref = menu.addAction(f"↻  {i18n.t('btn_refresh')}")
        act_ref.triggered.connect(self.refresh_profiles_requested.emit)

        pos = self.mapToGlobal(self.rect().bottomLeft())
        pos.setY(pos.y() + 4)
        menu.exec(pos)

    def _choose(self, prof: str) -> None:
        if prof != self._selected:
            self._selected = prof
            self._refresh_text()
            self.profile_changed.emit(prof)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(theme_mgr.c("coral")), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        path = QPainterPath()
        path.moveTo(cx - 3.5, cy - 1.5)
        path.lineTo(cx, cy + 2.2)
        path.lineTo(cx + 3.5, cy - 1.5)
        p.drawPath(path)
        p.end()


class GroupTabBar(QWidget):
    """
    Low-key minimalist group capsule bar:
    - Always shows `全部 / すべて` (`""`) first, followed by custom user groups, then a subtle `+` button.
    - Right-click any custom group pill to Rename or Delete (deleting never deletes streamers).
    """

    group_selected = Signal(str)
    add_group_requested = Signal()
    rename_group_requested = Signal(str)
    delete_group_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._groups: list[str] = []
        self._active: str = ""
        self._pills: list[tuple[str, QPushButton]] = []

        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(6)
        self.setFixedHeight(28)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self._rebuild()

    def _on_lang_changed(self, _lang: str) -> None:
        self._rebuild()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_styles()

    def set_groups(self, groups: list[str], active_group: str = "") -> None:
        self._groups = list(groups)
        self._active = active_group if active_group in self._groups else ""
        self._rebuild()

    @property
    def active_group(self) -> str:
        return self._active

    def _clear(self) -> None:
        while self._row.count():
            it = self._row.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._pills.clear()

    def _rebuild(self) -> None:
        self._clear()

        all_entries = [("", i18n.t("group_all"))] + [(g, g) for g in self._groups]
        for key, label in all_entries:
            btn = QPushButton(label)
            btn.setFixedHeight(26)
            btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn.clicked.connect(lambda _c=False, k=key: self._select(k))
            if key:
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, b=btn, k=key: self._open_group_menu(b, pos, k)
                )
            self._pills.append((key, btn))
            self._row.addWidget(btn)

        # Minimalist '+' button at tail
        self.btn_plus = QPushButton("+")
        self.btn_plus.setFixedSize(26, 26)
        self.btn_plus.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_plus.clicked.connect(self.add_group_requested.emit)
        self._row.addWidget(self.btn_plus)
        self._row.addStretch(1)

        self._apply_styles()

    def _select(self, key: str) -> None:
        if key != self._active:
            self._active = key
            self._apply_styles()
            self.group_selected.emit(key)

    def _open_group_menu(self, btn: QPushButton, pos: QPoint, group_name: str) -> None:
        menu = QMenu(self)
        act_ren = menu.addAction(i18n.t("group_rename"))
        act_ren.triggered.connect(
            lambda: self.rename_group_requested.emit(group_name)
        )
        act_del = menu.addAction(i18n.t("group_delete"))
        act_del.triggered.connect(
            lambda: self.delete_group_requested.emit(group_name)
        )
        menu.exec(btn.mapToGlobal(pos))

    def _apply_styles(self) -> None:
        c = theme_mgr.colors
        for key, btn in self._pills:
            if key == self._active:
                btn.setStyleSheet(
                    f"background-color: {c['bg_card']}; "
                    f"color: {c['text_primary']}; "
                    f"border: 1px solid {c['border_hover']}; "
                    "border-radius: 13px; padding: 0 12px; "
                    "font-size: 11.5px; font-weight: 600;"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: transparent; "
                    f"color: {c['text_muted']}; border: 1px solid transparent; "
                    f"border-radius: 13px; padding: 0 11px; font-size: 11.5px; }}"
                    f"QPushButton:hover {{ background-color: {c['bg_card']}; "
                    f"color: {c['text_secondary']}; border-color: {c['border_subtle']}; }}"
                )
        if hasattr(self, "btn_plus") and self.btn_plus is not None:
            self.btn_plus.setStyleSheet(
                f"QPushButton {{ background-color: transparent; color: {c['text_muted']}; "
                f"border: 1px dashed {c['border_subtle']}; border-radius: 13px; "
                f"font-size: 13px; font-weight: 500; }}"
                f"QPushButton:hover {{ background-color: {c['bg_card']}; "
                f"color: {c['text_primary']}; border: 1px solid {c['border_hover']}; }}"
            )


class SegmentedOptionPicker(QWidget):
    """Generic theme-reactive N-segment pill selector."""

    value_changed = Signal(str)

    def __init__(
        self,
        options: list[tuple[str, str]],
        initial_value: str,
        height: int = 36,
        font_px: int = 12,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._options = options
        self._font_px = font_px
        valid_values = [k for k, _ in options]
        self._value = (
            initial_value if initial_value in valid_values else valid_values[0]
        )
        self._buttons: dict[str, QPushButton] = {}

        outer = QHBoxLayout(self)
        outer.setContentsMargins(3, 3, 3, 3)
        outer.setSpacing(2)
        self.setFixedHeight(height)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        for val, _i18n_key in options:
            btn = QPushButton()
            btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn.setFixedHeight(height - 8)
            btn.clicked.connect(lambda _c=False, v=val: self.set_value(v))
            self._buttons[val] = btn
            outer.addWidget(btn, 1)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self.retranslate()
        self._apply_styles()

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_styles()

    @property
    def value(self) -> str:
        return self._value

    def set_value(self, val: str, emit_signal: bool = True) -> None:
        if val in self._buttons and val != self._value:
            self._value = val
            self._apply_styles()
            if emit_signal:
                self.value_changed.emit(val)
        elif val in self._buttons:
            self._apply_styles()

    def retranslate(self) -> None:
        for val, i18n_key in self._options:
            self._buttons[val].setText(i18n.t(i18n_key))

    def _apply_styles(self) -> None:
        c = theme_mgr.colors
        self.setStyleSheet(
            f"background-color: {c['bg_sunken']}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 9px;"
        )
        for val, btn in self._buttons.items():
            if val == self._value:
                btn.setStyleSheet(
                    f"background-color: {c['bg_elevated']}; "
                    f"color: {c['text_primary']}; "
                    f"border: none; border-radius: 6px; padding: 0 10px; "
                    f"font-size: {self._font_px}px; font-weight: 600;"
                )
            else:
                btn.setStyleSheet(
                    f"background-color: transparent; "
                    f"color: {c['text_secondary']}; "
                    f"border: none; border-radius: 6px; padding: 0 10px; "
                    f"font-size: {self._font_px}px;"
                )


class SegmentedModePicker(SegmentedOptionPicker):
    """3-segment pill picker for simplified modes (OBS / 本地 MP3 / 本地 MP4)."""

    def __init__(
        self, initial_mode: str = "mode_local_mp3", parent: QWidget | None = None
    ) -> None:
        super().__init__(
            [(k, k) for k in MODE_KEYS],
            initial_value=normalize_mode_key(initial_mode),
            parent=parent,
        )

    @property
    def mode(self) -> str:
        return self.value

    def set_mode(self, key: str) -> None:
        self.set_value(normalize_mode_key(key))


class SortToggleBar(SegmentedOptionPicker):
    """Minimalist 2-segment list sort toggle: Status Priority vs Added Time."""

    def __init__(
        self, initial_sort: str = "status", parent: QWidget | None = None
    ) -> None:
        super().__init__(
            [("status", "sort_status"), ("added", "sort_added")],
            initial_value=initial_sort,
            height=28,
            font_px=11,
            parent=parent,
        )
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)


class NavSegmentedBar(QWidget):
    """Center navigation switcher: Monitor List / Recording History."""

    tab_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._index = 0
        self._keys = ("nav_monitor", "nav_history", "nav_search")
        self._buttons: list[QPushButton] = []

        self.setFixedHeight(34)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)

        for idx, _key in enumerate(self._keys):
            btn = QPushButton()
            btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn.setFixedHeight(26)
            btn.setMinimumWidth(82)
            btn.clicked.connect(lambda _c=False, i=idx: self.set_index(i))
            self._buttons.append(btn)
            layout.addWidget(btn)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self.retranslate()
        self._refresh_styles()

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        self._refresh_styles()

    def set_index(self, index: int) -> None:
        if index != self._index and 0 <= index < len(self._buttons):
            self._index = index
            self._refresh_styles()
            self.tab_changed.emit(index)

    def retranslate(self) -> None:
        for idx, key in enumerate(self._keys):
            self._buttons[idx].setText(i18n.t(key))

    def _refresh_styles(self) -> None:
        c = theme_mgr.colors
        self.setStyleSheet(
            f"background-color: {c['bg_sunken']}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 10px;"
        )
        for idx, btn in enumerate(self._buttons):
            if idx == self._index:
                btn.setStyleSheet(
                    f"background-color: {c['bg_elevated']}; "
                    f"color: {c['text_primary']}; "
                    "border: none; border-radius: 7px; padding: 0 12px; "
                    "font-size: 12.5px; font-weight: 600;"
                )
            else:
                btn.setStyleSheet(
                    f"background-color: transparent; "
                    f"color: {c['text_secondary']}; "
                    "border: none; border-radius: 7px; padding: 0 12px; "
                    "font-size: 12.5px; font-weight: 500;"
                )


class SpeedBadge(QWidget):
    """Ultra-lightweight top-bar downlink / recording write speed micro-badge."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = "↓ 0 KB/s"
        self._recording_active = False
        self.setFixedHeight(28)
        self.setFixedWidth(88)
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    def set_speed(self, text: str, recording_active: bool = False) -> None:
        if text != self._text or recording_active != self._recording_active:
            self._text = text
            self._recording_active = recording_active
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors

        bg = QColor(c["rec_bg"] if self._recording_active else c["bg_card"])
        border = QColor(
            c["rec_border"] if self._recording_active else c["border_subtle"]
        )
        fg = QColor(
            c["sage_bright"] if self._recording_active else c["text_secondary"]
        )

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, 13.5, 13.5)

        font = QFont("Cascadia Mono")
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.Medium)
        p.setFont(font)
        p.setPen(fg)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()


class TikTokStatusBadge(QPushButton):
    """Top-bar TikTok connectivity micro-badge ('connected' | 'checking' | 'error')."""

    def __init__(
        self, state: str = "checking", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._net_country = ""
        self._net_rtt_ms: int | None = None
        self._net_grade = "good"
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        i18n.language_changed.connect(self._on_signal_refresh)
        theme_mgr.theme_changed.connect(self._on_signal_refresh)
        self._refresh()

    def _on_signal_refresh(self, *_args) -> None:
        self._refresh()

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        if state in ("connected", "checking", "error") and state != self._state:
            self._state = state
            self._refresh()

    def set_net_summary(
        self,
        country_code: str = "",
        rtt_ms: int | None = None,
        grade: str = "good",
    ) -> None:
        cc = (country_code or "").strip().upper()
        if (
            cc != self._net_country
            or rtt_ms != self._net_rtt_ms
            or grade != self._net_grade
        ):
            self._net_country = cc
            self._net_rtt_ms = rtt_ms
            self._net_grade = grade
            self._refresh()

    def _refresh(self) -> None:
        self.updateGeometry()
        self.update()

    def _text(self) -> str:
        if self._state == "connected":
            if self._net_country and self._net_rtt_ms is not None:
                return f"{self._net_country} · {self._net_rtt_ms}ms"
            if self._net_country:
                return f"TikTok · {self._net_country}"
            return i18n.t("tt_connected")
        if self._state == "error":
            return i18n.t("tt_error")
        return i18n.t("tt_checking")

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.Medium)
        return f

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font())
        return QSize(22 + fm.horizontalAdvance(self._text()) + 10, 28)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse()

        if self._state == "connected":
            if self._net_grade == "warn":
                bg = QColor(c["amber_bg"])
                border = QColor(c["amber_border"])
                dot = QColor(c["amber"])
                fg = QColor(c["amber"])
            elif self._net_grade == "bad":
                bg = QColor(c["rec_bg"])
                border = QColor(c["rec_border"])
                dot = QColor(c["coral"])
                fg = QColor(c["coral"])
            else:
                bg = QColor(c["sage_bg"])
                border = QColor(c["sage_border"])
                dot = QColor(c["sage"])
                fg = QColor(c["sage_badge_fg"])
        elif self._state == "error":
            bg = QColor(c["err_bg"])
            border = QColor(c["err_border"])
            dot = QColor(c["err"])
            fg = QColor(c["err"])
        else:
            bg = QColor(c["bg_card"])
            border = QColor(c["border_subtle"])
            dot = QColor(c["amber"])
            fg = QColor(c["text_secondary"])

        if hovered:
            bg = bg.lighter(106) if theme_mgr.is_dark else bg.darker(103)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, 13.5, 13.5)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QPointF(11.5, self.height() / 2.0), 3.0, 3.0)

        p.setFont(self._font())
        p.setPen(fg)
        p.drawText(
            QRectF(19.0, 0, self.width() - 24.0, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text(),
        )
        p.end()


class ObsStatusBadge(QPushButton):
    """Minimalist OBS WebSocket live status micro-badge."""

    def __init__(self, connected: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._connected = connected
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        i18n.language_changed.connect(self._on_signal_refresh)
        theme_mgr.theme_changed.connect(self._on_signal_refresh)
        self._refresh()

    def _on_signal_refresh(self, *_args) -> None:
        self._refresh()

    @property
    def connected(self) -> bool:
        return self._connected

    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        self._refresh()

    def _refresh(self) -> None:
        self.updateGeometry()
        self.update()

    def _text(self) -> str:
        return i18n.t("obs_connected" if self._connected else "obs_disconnected")

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.Medium)
        return f

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font())
        return QSize(22 + fm.horizontalAdvance(self._text()) + 10, 28)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors

        hovered = self.underMouse()
        bg = QColor(c["sage_bg"] if self._connected else c["bg_card"])
        if hovered:
            bg = bg.lighter(106) if theme_mgr.is_dark else bg.darker(103)
        border = QColor(c["sage_border"] if self._connected else c["border_subtle"])
        dot = QColor(c["sage"] if self._connected else c["text_muted"])
        fg = QColor(c["sage_badge_fg"] if self._connected else c["text_secondary"])

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, 13.5, 13.5)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QPointF(11.5, self.height() / 2.0), 3.0, 3.0)

        p.setFont(self._font())
        p.setPen(fg)
        p.drawText(
            QRectF(19.0, 0, self.width() - 24.0, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text(),
        )
        p.end()


class ThemeCycleButton(QPushButton):
    """Minimalist top-bar appearance button cycling Dark / Light / System."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(32, 32)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.clicked.connect(theme_mgr.cycle_mode)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        theme_mgr.mode_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, *_args) -> None:
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse()
        pressed = self.isDown()

        bg = QColor(
            c["bg_sunken"]
            if pressed
            else (c["bg_elevated"] if hovered else c["bg_card"])
        )
        border = QColor(c["border_hover"] if hovered else c["border_subtle"])
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(
            QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 9.0, 9.0
        )

        fg = QColor(c["text_primary"] if hovered else c["text_secondary"])
        cx, cy = self.width() / 2.0, self.height() / 2.0
        mode = theme_mgr.mode

        if mode == "dark":
            outer = QPainterPath()
            outer.addEllipse(QPointF(cx, cy), 6.2, 6.2)
            cut = QPainterPath()
            cut.addEllipse(QPointF(cx + 2.8, cy - 2.2), 5.3, 5.3)
            crescent = outer.subtracted(cut)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawPath(crescent)
        elif mode == "light":
            pen = QPen(fg, 1.45)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 3.6, 3.6)
            for i in range(8):
                ang = i * (math.pi / 4.0)
                p.drawLine(
                    QPointF(cx + math.cos(ang) * 5.6, cy + math.sin(ang) * 5.6),
                    QPointF(cx + math.cos(ang) * 7.4, cy + math.sin(ang) * 7.4),
                )
        else:
            pen = QPen(fg, 1.45)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = 6.2
            circle_rect = QRectF(cx - r, cy - r, r * 2.0, r * 2.0)
            p.drawEllipse(circle_rect)

            half = QPainterPath()
            half.moveTo(cx, cy - r)
            half.arcTo(circle_rect, 90.0, 180.0)
            half.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawPath(half)

        p.end()


class MiniWindowButton(QPushButton):
    """Compact top-bar toggle pill for the Desktop Mini Floating Window."""

    def __init__(self, active: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active = active
        self.setFixedHeight(32)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        i18n.language_changed.connect(self._on_signal_refresh)
        theme_mgr.theme_changed.connect(self._on_signal_refresh)
        self._refresh()

    def _on_signal_refresh(self, *_args) -> None:
        self._refresh()

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self._refresh()

    def _refresh(self) -> None:
        self.updateGeometry()
        self.update()

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold if self._active else QFont.Weight.Medium)
        return f

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font())
        return QSize(25 + fm.horizontalAdvance(i18n.t("mini_window")) + 10, 32)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse()

        if self._active:
            bg = QColor(c["sage_bg"])
            border = QColor(c["sage_border"])
            fg = QColor(c["sage_badge_fg"])
        else:
            bg = QColor(c["bg_elevated"] if hovered else c["bg_card"])
            border = QColor(c["border_hover"] if hovered else c["border_subtle"])
            fg = QColor(c["text_primary"] if hovered else c["text_secondary"])

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, 9.0, 9.0)

        iy = self.height() / 2.0 - 5.0
        pen = QPen(fg, 1.25)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(9.0, iy, 12.0, 10.0), 2.2, 2.2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fg)
        p.drawRoundedRect(QRectF(14.3, iy + 4.4, 5.2, 4.0), 1.0, 1.0)

        p.setFont(self._font())
        p.setPen(fg)
        p.drawText(
            QRectF(24.5, 0, self.width() - 30.0, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            i18n.t("mini_window"),
        )
        p.end()


class CardRecordButton(QPushButton):
    """
    Surface primary recording button placed directly on each StreamerCardWidget:
    - Live / Away: warm coral CTA pill (`● 开始录制` / `● 録画開始`)
    - Offline: calm understated control pill (`● 开始录制` / `● 録画開始`, clickable -> checks status & alerts if offline)
    - Preparing: disabled amber-tinted pill (`准备中...` / `準備中...`) preventing repeat clicks
    - Recording: coral-red tinted stop pill (`■ 停止录制` / `■ 録画停止`)
    """

    def __init__(
        self, status_key: str = "status_offline", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._status = status_key
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        i18n.language_changed.connect(self._on_signal_refresh)
        theme_mgr.theme_changed.connect(self._on_signal_refresh)
        self._sync_state()

    def _on_signal_refresh(self, *_args) -> None:
        self.updateGeometry()
        self.update()

    @property
    def status_key(self) -> str:
        return self._status

    def set_status(self, status_key: str) -> None:
        if status_key != self._status:
            self._status = status_key
            self._sync_state()

    def _sync_state(self) -> None:
        is_prep = self._status == "status_preparing"
        self.setEnabled(not is_prep)
        self.setCursor(
            QCursor(
                Qt.CursorShape.ArrowCursor
                if is_prep
                else Qt.CursorShape.PointingHandCursor
            )
        )
        self.updateGeometry()
        self.update()

    def label_text(self) -> str:
        if self._status == "status_preparing":
            return i18n.t("btn_preparing_rec")
        if self._status == "status_recording":
            return i18n.t("btn_stop_rec")
        return i18n.t("btn_start_rec")

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(
            QFont.Weight.DemiBold
            if self._status in ("status_live", "status_away", "status_recording")
            else QFont.Weight.Medium
        )
        return f

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font())
        icon_space = 14 if self._status != "status_preparing" else 6
        w = 12 + icon_space + fm.horizontalAdvance(self.label_text()) + 12
        return QSize(max(88, w), 30)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse() and self.isEnabled()
        pressed = self.isDown() and self.isEnabled()
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        if self._status == "status_preparing":
            bg = QColor(c["amber_bg"])
            border = QColor(c["amber_border"])
            fg = QColor(c["amber"])
            p.setBrush(bg)
            p.setPen(QPen(border, 1.0))
            p.drawRoundedRect(rect, 9.0, 9.0)
            p.setFont(self._font())
            p.setPen(fg)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.label_text())
            p.end()
            return

        if self._status == "status_recording":
            bg = QColor(c["err_bg"])
            if hovered:
                bg = bg.lighter(112) if theme_mgr.is_dark else bg.darker(104)
            if pressed:
                bg = bg.darker(108)
            border = QColor(c["err_border"])
            fg = QColor(c["err"])
            p.setBrush(bg)
            p.setPen(QPen(border, 1.0))
            p.drawRoundedRect(rect, 9.0, 9.0)

            cy = self.height() / 2.0
            sq = 7.4
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawRoundedRect(QRectF(12.0, cy - sq / 2.0, sq, sq), 1.8, 1.8)

            p.setFont(self._font())
            p.setPen(fg)
            p.drawText(
                QRectF(24.5, 0, self.width() - 32.0, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.label_text(),
            )
            p.end()
            return

        if self._status in ("status_live", "status_away"):
            bg = QColor(
                c["coral_pressed"]
                if pressed
                else (c["coral_hover"] if hovered else c["coral"])
            )
            fg = QColor(c["coral_text"])
            dot_col = QColor(c["coral_text"])
            p.setBrush(bg)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(rect, 9.0, 9.0)
        else:
            bg = QColor(
                c["bg_sunken"]
                if pressed
                else (c["bg_control_hover"] if hovered else c["bg_control"])
            )
            border = QColor(c["border_hover"] if hovered else c["border_subtle"])
            fg = QColor(c["text_primary"] if hovered else c["text_secondary"])
            dot_col = QColor(c["coral"])
            if not hovered:
                dot_col.setAlphaF(0.75)
            p.setBrush(bg)
            p.setPen(QPen(border, 1.0))
            p.drawRoundedRect(rect, 9.0, 9.0)

        cy = self.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot_col)
        p.drawEllipse(QPointF(15.5, cy), 3.6, 3.6)

        p.setFont(self._font())
        p.setPen(fg)
        p.drawText(
            QRectF(24.5, 0, self.width() - 32.0, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.label_text(),
        )
        p.end()


class VectorIconButton(QPushButton):
    """Clean custom-painted icon button ('gear' | 'more' | 'folder' | 'clock' | 'refresh' | 'trash')."""

    def __init__(
        self,
        kind: str,
        size: int = 32,
        framed: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._kind = kind
        self._framed = (kind in ("gear", "refresh")) if framed is None else framed
        self.setFixedSize(size, size)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors

        hovered = self.underMouse()
        pressed = self.isDown()

        if self._framed:
            bg = QColor(
                c["bg_sunken"]
                if pressed
                else (c["bg_elevated"] if hovered else c["bg_card"])
            )
            border = QColor(c["border_hover"] if hovered else c["border_subtle"])
            p.setBrush(bg)
            p.setPen(QPen(border, 1.0))
            p.drawRoundedRect(
                QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 9.0, 9.0
            )
        else:
            if hovered or pressed:
                p.setBrush(
                    QColor(c["icon_hover_bg"] if hovered else c["icon_press_bg"])
                )
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(
                    QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0), 8.0, 8.0
                )

        if self._kind == "trash" and hovered:
            fg = QColor(c["err"])
        else:
            fg = QColor(c["text_primary"] if hovered else c["text_secondary"])

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self._kind == "gear":
            pen = QPen(fg, 1.55)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            r_in, r_out = 5.2, 7.3
            for i in range(8):
                angle = i * (math.pi / 4.0)
                p.drawLine(
                    QPointF(cx + math.cos(angle) * r_in, cy + math.sin(angle) * r_in),
                    QPointF(cx + math.cos(angle) * r_out, cy + math.sin(angle) * r_out),
                )
            p.setBrush(QColor(c["bg_elevated"] if hovered else c["bg_card"]))
            p.drawEllipse(QPointF(cx, cy), 5.0, 5.0)
            p.drawEllipse(QPointF(cx, cy), 2.1, 2.1)

        elif self._kind == "more":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            for dx in (-5.0, 0.0, 5.0):
                p.drawEllipse(QPointF(cx + dx, cy), 1.55, 1.55)

        elif self._kind == "folder":
            pen = QPen(fg, 1.35)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            x0, y0 = cx - 7.0, cy - 5.2
            path.moveTo(x0, y0 + 2.0)
            path.lineTo(x0 + 5.0, y0 + 2.0)
            path.lineTo(x0 + 6.5, y0 + 3.6)
            path.lineTo(x0 + 14.0, y0 + 3.6)
            path.lineTo(x0 + 14.0, y0 + 11.2)
            path.lineTo(x0, y0 + 11.2)
            path.closeSubpath()
            p.drawPath(path)

        elif self._kind == "clock":
            pen = QPen(fg, 1.38)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = 6.2
            p.drawEllipse(QPointF(cx, cy), r, r)
            # Clock hands (12 o'clock -> center -> ~4 o'clock)
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy - 3.6))
            p.drawLine(QPointF(cx, cy), QPointF(cx + 2.8, cy + 1.6))

        elif self._kind == "refresh":
            pen = QPen(fg, 1.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = 5.6
            arc_rect = QRectF(cx - r, cy - r, r * 2.0, r * 2.0)
            p.drawArc(arc_rect, 35 * 16, 290 * 16)
            # Small arrowhead at top-right of arc
            ax = cx + r * math.cos(math.radians(35))
            ay = cy - r * math.sin(math.radians(35))
            p.drawLine(QPointF(ax, ay), QPointF(ax - 3.3, ay - 0.8))
            p.drawLine(QPointF(ax, ay), QPointF(ax - 0.5, ay + 3.3))

        elif self._kind == "trash":
            pen = QPen(fg, 1.35)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(cx - 5.8, cy - 3.6), QPointF(cx + 5.8, cy - 3.6))
            p.drawLine(QPointF(cx - 2.2, cy - 5.4), QPointF(cx + 2.2, cy - 5.4))
            body = QRectF(cx - 4.4, cy - 3.4, 8.8, 9.4)
            p.drawRoundedRect(body, 1.5, 1.5)
            p.drawLine(QPointF(cx - 1.5, cy - 0.8), QPointF(cx - 1.5, cy + 3.4))
            p.drawLine(QPointF(cx + 1.5, cy - 0.8), QPointF(cx + 1.5, cy + 3.4))

        p.end()


class StarWatchButton(QPushButton):
    """Compact star icon button for exclusive auto-open live page ('监控挂机'): blue when ON, gray when OFF."""

    def __init__(
        self,
        active: bool = False,
        size: int = 28,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._active = active
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        theme_mgr.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _t: str) -> None:
        self.update()

    @property
    def active(self) -> bool:
        return self._active

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors
        hovered = self.underMouse()
        pressed = self.isDown()

        if hovered or pressed:
            p.setBrush(
                QColor(c["icon_hover_bg"] if hovered else c["icon_press_bg"])
            )
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(
                QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0), 8.0, 8.0
            )

        cx = self.width() / 2.0
        cy = self.height() / 2.0 + 0.4
        r_outer = 6.9
        r_inner = 3.0
        star = QPainterPath()
        for i in range(10):
            angle = -math.pi / 2.0 + i * (math.pi / 5.0)
            r = r_outer if i % 2 == 0 else r_inner
            pt = QPointF(cx + r * math.cos(angle), cy + r * math.sin(angle))
            if i == 0:
                star.moveTo(pt)
            else:
                star.lineTo(pt)
        star.closeSubpath()

        if self._active:
            blue = QColor("#4A9EFF" if theme_mgr.is_dark else "#2B7CE9")
            p.setPen(QPen(blue, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(blue)
        else:
            gray = QColor(c["text_secondary"] if hovered else c["text_muted"])
            p.setPen(QPen(gray, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)

        p.drawPath(star)
        p.end()
