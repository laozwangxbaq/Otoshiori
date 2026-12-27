"""Embedded inline popover card for real-time network route & TikTok CDN stability monitoring."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .i18n import i18n
from .net_monitor import NetDiagnosticsSnapshot, mask_ip_address
from .theme import tabular_font, theme_mgr
from .widgets import VectorIconButton


class _LatencySparkline(QWidget):
    """Minimal rounded-bar latency trend chart (last 20 samples)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._samples: list[int | None] = []
        self.setFixedHeight(32)
        theme_mgr.theme_changed.connect(lambda _t: self.update())

    def set_samples(self, samples: list[int | None]) -> None:
        self._samples = list(samples[-20:])
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = theme_mgr.colors

        w = self.width()
        h = self.height()
        bg_rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        p.setBrush(QColor(c["bg_control"]))
        p.setPen(QPen(QColor(c["border_subtle"]), 1.0))
        p.drawRoundedRect(bg_rect, 8.0, 8.0)

        slots = 20
        pad_x = 8.0
        pad_y = 5.0
        inner_w = max(10.0, w - pad_x * 2)
        inner_h = max(6.0, h - pad_y * 2)
        gap = 3.0
        bar_w = max(3.0, (inner_w - gap * (slots - 1)) / slots)

        valid = [v for v in self._samples if v is not None]
        scale_max = max(450.0, float(max(valid)) if valid else 450.0)
        offset = slots - len(self._samples)

        for i in range(slots):
            bx = pad_x + i * (bar_w + gap)
            idx = i - offset
            if idx < 0:
                # Subtle empty placeholder dot
                p.setBrush(QColor(c["border_subtle"]))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(
                    QRectF(bx, h - pad_y - 3.0, bar_w, 3.0), 1.5, 1.5
                )
                continue

            val = self._samples[idx]
            if val is None:
                # Timeout / packet drop -> coral red marker bar
                p.setBrush(QColor(c["coral"]))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(
                    QRectF(bx, pad_y + inner_h * 0.2, bar_w, inner_h * 0.8),
                    1.5,
                    1.5,
                )
            else:
                ratio = max(0.16, min(1.0, val / scale_max))
                bh = inner_h * ratio
                by = h - pad_y - bh
                if val < 300:
                    col = QColor(c["sage"])
                elif val < 650:
                    col = QColor(c["amber"])
                else:
                    col = QColor(c["coral"])
                p.setBrush(col)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(bx, by, bar_w, bh), 1.5, 1.5)
        p.end()


class NetHealthPopover(QWidget):
    """
    Sleek, non-standalone inline popover anchored beneath the top-bar TikTok status badge.
    Automatically dismisses when clicking outside; polls only while open (0 background overhead).
    """

    refresh_requested = Signal(bool)  # force_exit_ip

    SHADOW_MARGIN = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._snapshot = NetDiagnosticsSnapshot()
        self._reveal_ip = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(6000)
        self._poll_timer.timeout.connect(lambda: self.refresh_requested.emit(False))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(
            self.SHADOW_MARGIN,
            self.SHADOW_MARGIN,
            self.SHADOW_MARGIN,
            self.SHADOW_MARGIN,
        )
        outer.setSpacing(0)

        self.card = QFrame()
        self.card.setObjectName("NetPopoverCard")
        self.card.setFixedWidth(366)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 95))
        self.card.setGraphicsEffect(shadow)
        outer.addWidget(self.card)

        col = QVBoxLayout(self.card)
        col.setContentsMargins(16, 14, 16, 14)
        col.setSpacing(10)

        # Header: status dot + title + refresh icon
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        self.lbl_dot = QLabel("●")
        self.lbl_dot.setFixedWidth(12)
        hdr.addWidget(self.lbl_dot)

        self.lbl_title = QLabel()
        self.lbl_title.setObjectName("CardTitle")
        hdr.addWidget(self.lbl_title, 1)

        self.btn_refresh = VectorIconButton("refresh", size=24, framed=False)
        self.btn_refresh.clicked.connect(lambda: self.refresh_requested.emit(True))
        hdr.addWidget(self.btn_refresh)
        col.addLayout(hdr)

        # Divider
        self._div1 = QFrame()
        self._div1.setFixedHeight(1)
        col.addWidget(self._div1)

        # Key-value telemetry rows
        self.lbl_k_route, self.lbl_v_route = self._make_kv_row(col)

        # Exit IP row with tiny reveal toggle
        exit_row = QHBoxLayout()
        exit_row.setContentsMargins(0, 0, 0, 0)
        exit_row.setSpacing(6)
        self.lbl_k_exit = QLabel()
        self.lbl_v_exit = QLabel("—")
        self.lbl_v_exit.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.btn_reveal = QPushButton("👁")
        self.btn_reveal.setFixedSize(20, 20)
        self.btn_reveal.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_reveal.setStyleSheet(
            "QPushButton { border: none; background: transparent; font-size: 11px; padding: 0; }"
        )
        self.btn_reveal.clicked.connect(self._toggle_reveal_ip)
        exit_row.addWidget(self.lbl_k_exit)
        exit_row.addStretch(1)
        exit_row.addWidget(self.lbl_v_exit)
        exit_row.addWidget(self.btn_reveal)
        col.addLayout(exit_row)

        self.lbl_k_api, self.lbl_v_api = self._make_kv_row(col, mono=True)
        self.lbl_k_cdn, self.lbl_v_cdn = self._make_kv_row(col, mono=True)

        # Sparkline header + chart
        spark_hdr = QHBoxLayout()
        spark_hdr.setContentsMargins(0, 2, 0, 0)
        self.lbl_k_trend = QLabel()
        self.lbl_v_jitter = QLabel("—")
        self.lbl_v_jitter.setFont(tabular_font(11))
        spark_hdr.addWidget(self.lbl_k_trend)
        spark_hdr.addStretch(1)
        spark_hdr.addWidget(self.lbl_v_jitter)
        col.addLayout(spark_hdr)

        self.sparkline = _LatencySparkline()
        col.addWidget(self.sparkline)

        # Advice banner
        self.advice_box = QFrame()
        self.advice_box.setObjectName("NetAdviceBox")
        adv_l = QVBoxLayout(self.advice_box)
        adv_l.setContentsMargins(10, 8, 10, 8)
        adv_l.setSpacing(4)
        self.lbl_advice = QLabel()
        self.lbl_advice.setWordWrap(True)
        adv_l.addWidget(self.lbl_advice)

        self.lbl_rec_live = QLabel()
        self.lbl_rec_live.setFont(tabular_font(11))
        self.lbl_rec_live.setVisible(False)
        adv_l.addWidget(self.lbl_rec_live)
        col.addWidget(self.advice_box)

        i18n.language_changed.connect(self._on_retranslate)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self._apply_theme()
        self._render_snapshot()

    def _make_kv_row(
        self, parent_layout: QVBoxLayout, mono: bool = False
    ) -> tuple[QLabel, QLabel]:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        k_lbl = QLabel()
        v_lbl = QLabel("—")
        if mono:
            v_lbl.setFont(tabular_font(11.5))
        v_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(k_lbl)
        row.addStretch(1)
        row.addWidget(v_lbl)
        parent_layout.addLayout(row)
        return k_lbl, v_lbl

    def _toggle_reveal_ip(self) -> None:
        self._reveal_ip = not self._reveal_ip
        self._render_snapshot()

    def _on_retranslate(self, _lang: str) -> None:
        self._render_snapshot()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_theme()
        self._render_snapshot()

    def _apply_theme(self) -> None:
        c = theme_mgr.colors
        self.card.setStyleSheet(
            f"QFrame#NetPopoverCard {{ background-color: {c['bg_card']}; "
            f"border: 1px solid {c['border_hover']}; border-radius: 14px; }}"
        )
        self._div1.setStyleSheet(f"background-color: {c['border_subtle']}; border: none;")
        for lbl in (
            self.lbl_k_route,
            self.lbl_k_exit,
            self.lbl_k_api,
            self.lbl_k_cdn,
            self.lbl_k_trend,
        ):
            lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 11.5px;")
        for lbl in (self.lbl_v_route, self.lbl_v_exit, self.lbl_v_api, self.lbl_v_cdn):
            lbl.setStyleSheet(f"color: {c['text_primary']}; font-size: 11.5px;")
        self.lbl_v_jitter.setStyleSheet(f"color: {c['text_secondary']};")
        self.lbl_rec_live.setStyleSheet(f"color: {c['sage_bright']};")

    def update_snapshot(self, snap: NetDiagnosticsSnapshot) -> None:
        self._snapshot = snap
        self._render_snapshot()

    def _render_snapshot(self) -> None:
        s = self._snapshot
        c = theme_mgr.colors

        if s.grade == "good":
            dot_col = c["sage"]
            title_k = "net_grade_good"
            adv_bg = c["sage_bg"]
            adv_bd = c["sage_border"]
        elif s.grade == "warn":
            dot_col = c["amber"]
            title_k = "net_grade_warn"
            adv_bg = c["amber_bg"]
            adv_bd = c["amber_border"]
        elif s.grade == "bad":
            dot_col = c["coral"]
            title_k = "net_grade_bad"
            adv_bg = c["rec_bg"]
            adv_bd = c["rec_border"]
        else:
            dot_col = c["text_muted"]
            title_k = "net_grade_checking"
            adv_bg = c["bg_control"]
            adv_bd = c["border_subtle"]

        self.lbl_dot.setStyleSheet(f"color: {dot_col}; font-size: 11px;")
        self.lbl_title.setText(i18n.t(title_k))
        self.lbl_k_route.setText(i18n.t("net_field_route"))
        self.lbl_k_exit.setText(i18n.t("net_field_exit"))
        self.lbl_k_api.setText(i18n.t("net_field_api"))
        self.lbl_k_cdn.setText(i18n.t("net_field_cdn"))
        self.lbl_k_trend.setText(i18n.t("net_field_trend"))

        # Route text
        if s.route_mode == "manual":
            route_txt = f"{i18n.t('net_route_manual')} ({s.route_detail})"
        elif s.route_mode == "system":
            route_txt = f"{i18n.t('net_route_system')} ({s.route_detail})"
        elif s.route_mode == "direct":
            route_txt = i18n.t("net_route_direct")
        else:
            route_txt = (
                i18n.t("net_route_tun")
                if (s.country_code and s.country_code != "CN")
                else i18n.t("net_route_direct_or_tun")
            )
        self.lbl_v_route.setText(route_txt)

        # Exit IP + location
        ip_disp = s.exit_ip if self._reveal_ip else mask_ip_address(s.exit_ip)
        if s.country_code:
            loc = f"{s.country_code} · {s.city}" if s.city else s.country_code
            self.lbl_v_exit.setText(f"{loc}  ({ip_disp})" if s.exit_ip else loc)
        else:
            self.lbl_v_exit.setText(ip_disp if s.exit_ip else "—")

        # API & CDN RTT
        api_txt = f"{s.api_rtt_ms} ms" if s.api_rtt_ms is not None else i18n.t("net_timeout")
        self.lbl_v_api.setText(f"webcast · {api_txt}")

        cdn_short = "tiktok.com" if s.cdn_host == "www.tiktok.com" else (s.cdn_host.split(".")[0] if s.cdn_host else "edge")
        cdn_rtt_txt = f"{s.cdn_rtt_ms} ms" if s.cdn_rtt_ms is not None else i18n.t("net_timeout")
        # Hide TUN Fake-IPs (198.18.0.0/15)
        show_ip = (
            s.cdn_ip
            and not s.cdn_ip.startswith(("via ", "198.18.", "198.19."))
        )
        cdn_ip_part = f" ({s.cdn_ip})" if show_ip else ""
        self.lbl_v_cdn.setText(f"{cdn_short}{cdn_ip_part} · {cdn_rtt_txt}")

        self.lbl_v_jitter.setText(
            i18n.t("net_jitter_loss").format(jitter=s.jitter_ms, loss=s.loss_pct)
        )
        self.sparkline.set_samples(s.samples)

        self.advice_box.setStyleSheet(
            f"QFrame#NetAdviceBox {{ background-color: {adv_bg}; "
            f"border: 1px solid {adv_bd}; border-radius: 9px; }}"
        )
        self.lbl_advice.setStyleSheet(
            f"color: {c['text_primary']}; font-size: 11.5px; background: transparent;"
        )
        self.lbl_advice.setText(i18n.t(s.advice_key))

        if s.active_rec_summary:
            self.lbl_rec_live.setText(s.active_rec_summary)
            self.lbl_rec_live.setVisible(True)
        else:
            self.lbl_rec_live.setVisible(False)
        self.adjustSize()

    def show_anchored_below(self, anchor: QWidget, host_window: QWidget) -> None:
        self.adjustSize()
        anchor_bl = anchor.mapToGlobal(QPoint(anchor.width(), anchor.height()))
        # Right-align popover with the anchor badge, clamped inside host_window bounds
        x = anchor_bl.x() - self.width() + self.SHADOW_MARGIN
        y = anchor_bl.y() + 4 - self.SHADOW_MARGIN
        host_tl = host_window.mapToGlobal(QPoint(0, 0))
        min_x = host_tl.x() + 8 - self.SHADOW_MARGIN
        max_x = host_tl.x() + host_window.width() - self.width() - 8 + self.SHADOW_MARGIN
        x = max(min_x, min(x, max_x))
        self.move(x, y)
        self.show()
        self.raise_()
        if not self._poll_timer.isActive():
            self._poll_timer.start()
        self.refresh_requested.emit(True)

    def hideEvent(self, event) -> None:
        self._poll_timer.stop()
        super().hideEvent(event)
