"""Embedded TikTok user search page with infinite scroll & async in-memory avatars."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import threading
from typing import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .i18n import i18n
from .models import AVATAR_PALETTE
from .theme import tabular_font, theme_mgr
from .tiktok_client import TikTokHttpClient, resolve_proxy_url


def _format_followers(n: int) -> str:
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}亿" if i18n.lang == "zh" else f"{n / 100_000_000:.1f}億"
    if n >= 10_000:
        return f"{n / 10_000:.1f}万"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(max(0, n))


class _MemoryAvatarCircle(QWidget):
    """Lightweight 42x42 circular avatar holding only an in-memory QPixmap (no disk writes)."""

    def __init__(
        self, initial: str, color_hex: str, diameter: int = 42, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._initial = initial
        self._color = QColor(color_hex)
        self._diameter = diameter
        self._pix: QPixmap | None = None
        self.setFixedSize(diameter, diameter)

    def set_pixmap(self, pm: QPixmap | None) -> None:
        self._pix = pm
        self.update()

    def paintEvent(self, _event) -> None:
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
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(rect)
            f = QFont(self.font())
            f.setPixelSize(int(self._diameter * 0.40))
            f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._initial)
        p.end()


class SearchUserCardWidget(QFrame):
    """Single compact search result card showing avatar, name, handle, bio, followers & live badge."""

    add_monitor_requested = Signal(str, str)  # (username, nickname)
    open_profile_requested = Signal(str)      # url

    def __init__(
        self,
        user_data: dict,
        already_monitored: bool = False,
        color_hex: str = "#5A6B5E",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.username = str(user_data.get("username") or "")
        self.nickname = str(user_data.get("nickname") or self.username)
        self.signature = str(user_data.get("signature") or "")
        self.follower_count = int(user_data.get("follower_count") or 0)
        self.avatar_url = str(user_data.get("avatar_url") or "")
        self.is_live = bool(user_data.get("is_live"))
        self._monitored = already_monitored

        self.setObjectName("HistoryCard")
        self.setMinimumHeight(74)

        row = QHBoxLayout(self)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(12)

        initial = (self.nickname or self.username).strip()[:1].upper() or "♪"
        self.avatar = _MemoryAvatarCircle(initial, color_hex, diameter=42)
        row.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(3)

        top_line = QHBoxLayout()
        top_line.setContentsMargins(0, 0, 0, 0)
        top_line.setSpacing(8)

        self.lbl_name = QLabel(self.nickname)
        self.lbl_name.setObjectName("CardTitle")
        top_line.addWidget(self.lbl_name)

        self.lbl_handle = QLabel(f"@{self.username}")
        self.lbl_handle.setObjectName("CardSubtle")
        top_line.addWidget(self.lbl_handle)

        self.lbl_followers = QLabel()
        self.lbl_followers.setFont(tabular_font(11))
        top_line.addWidget(self.lbl_followers)

        if self.is_live:
            self.lbl_live = QLabel()
            self.lbl_live.setFixedHeight(20)
            self.lbl_live.setAlignment(Qt.AlignmentFlag.AlignCenter)
            top_line.addWidget(self.lbl_live)
        else:
            self.lbl_live = None

        top_line.addStretch(1)
        info_col.addLayout(top_line)

        bio_single = " ".join(self.signature.splitlines()).strip()
        self.lbl_bio = QLabel(bio_single or "—")
        self.lbl_bio.setObjectName("CardSubtle")
        if self.signature:
            self.lbl_bio.setToolTip(self.signature)
        info_col.addWidget(self.lbl_bio)

        row.addLayout(info_col, 1)

        self.btn_profile = QPushButton()
        self.btn_profile.setObjectName("PillBtn")
        self.btn_profile.setFixedHeight(28)
        self.btn_profile.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_profile.clicked.connect(
            lambda: self.open_profile_requested.emit(
                f"https://www.tiktok.com/@{self.username}"
            )
        )
        row.addWidget(self.btn_profile)

        self.btn_add = QPushButton()
        self.btn_add.setFixedHeight(28)
        self.btn_add.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_add.clicked.connect(self._on_add_clicked)
        row.addWidget(self.btn_add)

        self._apply_theme()
        self.retranslate()

    def _on_add_clicked(self) -> None:
        if self._monitored:
            return
        self.set_monitored(True)
        self.add_monitor_requested.emit(self.username, self.nickname)

    def set_monitored(self, monitored: bool) -> None:
        self._monitored = monitored
        self.btn_add.setEnabled(not monitored)
        self.btn_add.setObjectName("PillBtn" if monitored else "PrimaryCoralBtn")
        self.btn_add.style().unpolish(self.btn_add)
        self.btn_add.style().polish(self.btn_add)
        self.retranslate()

    def set_avatar_pixmap(self, pm: QPixmap) -> None:
        self.avatar.set_pixmap(pm)

    def _apply_theme(self) -> None:
        c = theme_mgr.colors
        self.lbl_followers.setStyleSheet(f"color: {c['text_muted']};")
        if self.lbl_live is not None:
            self.lbl_live.setStyleSheet(
                f"background-color: {c['sage_bg']}; color: {c['sage_badge_fg']}; "
                f"border: 1px solid {c['sage_border']}; border-radius: 9px; "
                "padding: 0 8px; font-size: 10.5px; font-weight: 600;"
            )

    def retranslate(self) -> None:
        self.lbl_followers.setText(
            i18n.t("search_user_followers").format(
                count=_format_followers(self.follower_count)
            )
        )
        if self.lbl_live is not None:
            self.lbl_live.setText(f"● {i18n.t('search_user_live_tag')}")
        self.btn_profile.setText(i18n.t("search_user_open_profile"))
        self.btn_add.setText(
            i18n.t("search_user_added")
            if self._monitored
            else i18n.t("search_user_add_monitor")
        )
        self.btn_add.setEnabled(not self._monitored)
        self.btn_add.setObjectName("PillBtn" if self._monitored else "PrimaryCoralBtn")
        self.btn_add.style().unpolish(self.btn_add)
        self.btn_add.style().polish(self.btn_add)


class TikTokSearchPage(QWidget):
    """Embedded Page 2 in MainWindow: on-demand TikTok user search with infinite scroll."""

    add_monitor_requested = Signal(str, str)
    open_profile_requested = Signal(str)
    _search_finished = Signal(int, dict)          # (generation, result_dict)
    _avatar_loaded = Signal(int, str, bytes)      # (generation, username, raw_bytes)

    def __init__(
        self,
        get_proxy_fn: Callable[[], str],
        get_cookie_fn: Callable[[], str],
        get_monitored_usernames_fn: Callable[[], set[str]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_proxy = get_proxy_fn
        self._get_cookie = get_cookie_fn
        self._get_monitored = get_monitored_usernames_fn

        self._generation = 0
        self._keyword = ""
        self._cursor = 0
        self._has_more = False
        self._loading = False
        self._seen_usernames: set[str] = set()
        self._cards: dict[str, SearchUserCardWidget] = {}
        self._avatar_mem_cache: OrderedDict[str, QPixmap] = OrderedDict()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top search bar
        hdr = QWidget()
        hdr_row = QHBoxLayout(hdr)
        hdr_row.setContentsMargins(24, 14, 24, 8)
        hdr_row.setSpacing(10)

        self.inp_query = QLineEdit()
        self.inp_query.setClearButtonEnabled(True)
        self.inp_query.setFixedHeight(34)
        self.inp_query.returnPressed.connect(self._start_new_search)
        hdr_row.addWidget(self.inp_query, 1)

        self.btn_search = QPushButton()
        self.btn_search.setObjectName("PrimaryCoralBtn")
        self.btn_search.setFixedHeight(34)
        self.btn_search.setMinimumWidth(84)
        self.btn_search.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_search.clicked.connect(self._start_new_search)
        hdr_row.addWidget(self.btn_search)

        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("CardSubtle")
        hdr_row.addWidget(self.lbl_status)

        root.addWidget(hdr)

        # Scrollable results list
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        container = QWidget()
        self.list_layout = QVBoxLayout(container)
        self.list_layout.setContentsMargins(24, 6, 24, 24)
        self.list_layout.setSpacing(9)

        self.lbl_empty = QLabel()
        self.lbl_empty.setObjectName("EmptyLabel")
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setWordWrap(True)

        self.btn_load_more = QPushButton()
        self.btn_load_more.setObjectName("PillBtn")
        self.btn_load_more.setFixedHeight(32)
        self.btn_load_more.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_load_more.setVisible(False)
        self.btn_load_more.clicked.connect(self._load_next_page)

        self.list_layout.addStretch(1)
        self.list_layout.addWidget(self.lbl_empty)
        self.list_layout.addStretch(1)

        self.scroll.setWidget(container)
        root.addWidget(self.scroll, 1)

        self._search_finished.connect(self._on_search_finished)
        self._avatar_loaded.connect(self._on_avatar_loaded)
        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self.retranslate()

    def focus_input(self) -> None:
        self.inp_query.setFocus()
        self.inp_query.selectAll()

    def sync_monitored_state(self) -> None:
        monitored = self._get_monitored()
        for uname, card in self._cards.items():
            card.set_monitored(uname.lower() in monitored)

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        for card in self._cards.values():
            card._apply_theme()

    def retranslate(self) -> None:
        self.inp_query.setPlaceholderText(i18n.t("search_user_placeholder"))
        self.btn_search.setText(i18n.t("search_user_btn"))
        self.btn_load_more.setText(i18n.t("search_user_load_more"))
        if not self._cards and not self._loading:
            self.lbl_empty.setText(i18n.t("search_user_empty_hint"))
        for card in self._cards.values():
            card.retranslate()

    def _clear_results(self) -> None:
        self._cards.clear()
        self._seen_usernames.clear()
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None and w not in (self.lbl_empty, self.btn_load_more):
                w.setParent(None)
                w.deleteLater()

    def _start_new_search(self) -> None:
        kw = self.inp_query.text().strip()
        if not kw:
            return
        self._generation += 1
        self._keyword = kw
        self._cursor = 0
        self._has_more = False
        self._clear_results()
        self.lbl_empty.setText(i18n.t("search_user_loading"))
        self.lbl_empty.setVisible(True)
        self.btn_load_more.setVisible(False)
        self.list_layout.addStretch(1)
        self.list_layout.addWidget(self.lbl_empty)
        self.list_layout.addStretch(1)
        self.lbl_status.setText(i18n.t("search_user_loading"))
        self._dispatch_fetch(is_first_page=True)

    def _load_next_page(self) -> None:
        if self._loading or not self._has_more or not self._keyword:
            return
        self.lbl_status.setText(i18n.t("search_user_loading_more"))
        self.btn_load_more.setEnabled(False)
        self._dispatch_fetch(is_first_page=False)

    def _on_scroll_changed(self, value: int) -> None:
        sb = self.scroll.verticalScrollBar()
        if sb is None or sb.maximum() <= 0:
            return
        if value >= sb.maximum() - 120:
            self._load_next_page()

    def _dispatch_fetch(self, is_first_page: bool) -> None:
        self._loading = True
        gen = self._generation
        kw = self._keyword
        cursor = self._cursor
        proxy = self._get_proxy()
        cookie = self._get_cookie()

        def _worker() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                async def _run() -> dict:
                    cli = TikTokHttpClient()
                    try:
                        return await cli.search_users(
                            keyword=kw,
                            cursor=cursor,
                            count=15,
                            configured_proxy=proxy,
                            tiktok_cookie=cookie,
                            warm_session=is_first_page,
                        )
                    finally:
                        await cli.close()

                res = loop.run_until_complete(_run())
                self._search_finished.emit(gen, res)
            except Exception as exc:
                self._search_finished.emit(
                    gen, {"ok": False, "error": type(exc).__name__, "users": []}
                )
            finally:
                loop.close()

        threading.Thread(
            target=_worker, name="OtoshioriUserSearch", daemon=True
        ).start()

    def _on_search_finished(self, gen: int, res: dict) -> None:
        if gen != self._generation:
            return
        self._loading = False
        self.btn_load_more.setEnabled(True)

        if not res.get("ok"):
            err = str(res.get("error") or "")
            msg = (
                i18n.t("search_user_need_cookie")
                if err == "need_cookie"
                else i18n.t("search_user_failed")
            )
            self.lbl_status.setText("")
            if not self._cards:
                self.lbl_empty.setText(msg)
                self.lbl_empty.setVisible(True)
            else:
                self.lbl_status.setText(msg)
            return

        users = res.get("users") or []
        self._has_more = bool(res.get("has_more"))
        self._cursor = int(res.get("cursor") or self._cursor)

        if not users and not self._cards:
            self.lbl_empty.setText(i18n.t("search_user_no_result"))
            self.lbl_empty.setVisible(True)
            self.lbl_status.setText("")
            return

        # Remove trailing empty/load_more/stretch items before appending new cards
        self.lbl_empty.setVisible(False)
        for i in range(self.list_layout.count() - 1, -1, -1):
            it = self.list_layout.itemAt(i)
            w = it.widget()
            if w is None or w in (self.lbl_empty, self.btn_load_more):
                self.list_layout.takeAt(i)

        monitored = self._get_monitored()
        avatars_to_fetch: list[tuple[str, str]] = []
        for u in users:
            uname = str(u.get("username") or "").strip()
            low = uname.lower()
            if not uname or low in self._seen_usernames:
                continue
            self._seen_usernames.add(low)
            color = AVATAR_PALETTE[len(self._cards) % len(AVATAR_PALETTE)]
            card = SearchUserCardWidget(
                u,
                already_monitored=(low in monitored),
                color_hex=color,
            )
            card.add_monitor_requested.connect(self.add_monitor_requested.emit)
            card.open_profile_requested.connect(self.open_profile_requested.emit)
            self._cards[uname] = card
            self.list_layout.addWidget(card)

            cached_pm = self._avatar_mem_cache.get(uname)
            if cached_pm is not None:
                card.set_avatar_pixmap(cached_pm)
            elif u.get("avatar_url"):
                avatars_to_fetch.append((uname, str(u["avatar_url"])))

        self.btn_load_more.setVisible(self._has_more)
        if self._has_more:
            self.list_layout.addWidget(self.btn_load_more)
        self.list_layout.addStretch(1)

        cnt = len(self._cards)
        self.lbl_status.setText(
            i18n.t("search_user_loaded").format(count=cnt)
            if self._has_more
            else i18n.t("search_user_no_more").format(count=cnt)
        )

        if avatars_to_fetch:
            self._fetch_avatars_async(gen, avatars_to_fetch)

    def _fetch_avatars_async(
        self, gen: int, items: list[tuple[str, str]]
    ) -> None:
        proxy = resolve_proxy_url(self._get_proxy())

        def _worker() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                async def _run() -> None:
                    cli = TikTokHttpClient()
                    sem = asyncio.Semaphore(4)
                    try:
                        async def _one(uname: str, url: str) -> None:
                            if gen != self._generation:
                                return
                            async with sem:
                                code, _, raw, _ = await cli._get_with_retry(
                                    url, proxy=proxy, total_timeout=8.0, retries=1
                                )
                                if code == 200 and raw and gen == self._generation:
                                    self._avatar_loaded.emit(gen, uname, raw)

                        await asyncio.gather(
                            *[_one(u, url) for u, url in items],
                            return_exceptions=True,
                        )
                    finally:
                        await cli.close()

                loop.run_until_complete(_run())
            except Exception:
                pass
            finally:
                loop.close()

        threading.Thread(
            target=_worker, name="OtoshioriSearchAvatars", daemon=True
        ).start()

    def _on_avatar_loaded(self, gen: int, username: str, raw: bytes) -> None:
        if gen != self._generation:
            return
        card = self._cards.get(username)
        if card is None:
            return
        img = QImage.fromData(raw)
        if img.isNull():
            return
        pm = QPixmap.fromImage(
            img.scaled(
                84,
                84,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        if pm.isNull():
            return
        self._avatar_mem_cache[username] = pm
        self._avatar_mem_cache.move_to_end(username)
        while len(self._avatar_mem_cache) > 60:
            self._avatar_mem_cache.popitem(last=False)
        card.set_avatar_pixmap(pm)
