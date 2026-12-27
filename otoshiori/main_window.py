"""Main desktop window: OBS profiles, streamer groups, live elapsed duration, subfolder opener & non-blocking history delete."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import gc
from pathlib import Path
import sys
import threading
import time
import uuid

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QCursor,
    QFont,
    QKeySequence,
    QPainter,
    QPen,
    QPixmapCache,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .db import StorageManager
from .dialogs import (
    AlertDialog,
    DeleteHistoryDialog,
    GroupNameDialog,
    SettingsDialog,
    StreamerDialog,
)
from .floating_widget import DesktopFloatingWidget
from .i18n import i18n
from .models import (
    AVATAR_PALETTE,
    RecordingRecord,
    Streamer,
    extract_tiktok_username,
    format_live_timestamp_mdhm,
    normalize_mode_key,
    open_directory_in_explorer,
    open_record_location_in_explorer,
    open_record_media_file,
    resolve_configured_root_dir,
    resolve_streamer_archive_dir,
    sort_streamers,
    sort_streamers_for_view,
)
from .monitor_engine import MonitorEngine
from .net_popover import NetHealthPopover
from .net_speed import NetSpeedSampler
from .search_page import TikTokSearchPage
from .recorder_obs import (
    enumerate_visible_browser_windows,
    open_url_in_configured_browser,
)
from .theme import (
    apply_windows_titlebar_theme,
    create_app_icon,
    tabular_font,
    theme_mgr,
)
from .widgets import (
    AvatarBadge,
    BrandMark,
    CardRecordButton,
    GroupTabBar,
    LabeledToggle,
    MiniWindowButton,
    ModeSelector,
    NavSegmentedBar,
    ObsProfileSelector,
    ObsStatusBadge,
    PinBadgeButton,
    SegmentedOptionPicker,
    SortToggleBar,
    SpeedBadge,
    StarWatchButton,
    StatusCapsule,
    ThemeCycleButton,
    TikTokStatusBadge,
    VectorIconButton,
)


class LangSwitchButton(QPushButton):
    """Minimalist `中 / 日` toggle highlighting the active script."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(56, 32)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.clicked.connect(i18n.toggle)
        i18n.language_changed.connect(self._on_visual_change)
        theme_mgr.theme_changed.connect(self._on_visual_change)

    def _on_visual_change(self, *_args) -> None:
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

        is_zh = i18n.lang == "zh"
        active_font = QFont(self.font())
        active_font.setPixelSize(12)
        active_font.setWeight(QFont.Weight.DemiBold)

        muted_font = QFont(self.font())
        muted_font.setPixelSize(12)
        muted_font.setWeight(QFont.Weight.Normal)

        h = self.height()
        p.setFont(active_font if is_zh else muted_font)
        p.setPen(QColor(c["text_primary"] if is_zh else c["text_muted"]))
        p.drawText(QRectF(4, 0, 19, h), Qt.AlignmentFlag.AlignCenter, "中")

        p.setFont(muted_font)
        p.setPen(QColor(c["border_hover"]))
        p.drawText(QRectF(22, 0, 12, h), Qt.AlignmentFlag.AlignCenter, "/")

        p.setFont(muted_font if is_zh else active_font)
        p.setPen(QColor(c["text_muted"] if is_zh else c["text_primary"]))
        p.drawText(QRectF(33, 0, 19, h), Qt.AlignmentFlag.AlignCenter, "日")
        p.end()


class StreamerCardWidget(QFrame):
    """Single streamer row card with live-elapsed pill, OBS profile selector, folder opener & group menu."""

    open_live_requested = Signal(str)
    open_folder_requested = Signal(str)
    watch_toggle_requested = Signal(str)
    pin_toggle_requested = Signal(str)
    group_assign_requested = Signal(str, str)
    new_group_for_streamer_requested = Signal(str)
    refresh_requested = Signal(str)
    refresh_obs_profiles_requested = Signal()
    edit_requested = Signal(str)
    delete_requested = Signal(str)
    toggle_record_requested = Signal(str)
    config_changed = Signal(str)

    def __init__(
        self,
        streamer: Streamer,
        groups: list[str],
        obs_profiles: list[str],
        current_obs_profile: str,
        is_watched: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.streamer = streamer
        self._groups = list(groups)
        self.setObjectName("StreamerCard")
        self.setFixedHeight(78)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu_at)

        row = QHBoxLayout(self)
        row.setContentsMargins(16, 14, 14, 14)
        row.setSpacing(8)

        # 1. Avatar
        self.avatar = AvatarBadge(
            streamer.initial,
            streamer.avatar_color,
            avatar_path=streamer.avatar_path,
            diameter=44,
        )
        row.addWidget(self.avatar)

        # 2. Identity (Nickname + Pin badge + @username)
        id_col = QVBoxLayout()
        id_col.setContentsMargins(0, 2, 0, 2)
        id_col.setSpacing(3)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(5)
        self.lbl_name = QLabel(streamer.nickname)
        self.lbl_name.setObjectName("CardTitle")
        self.btn_pin = PinBadgeButton(pinned=streamer.is_pinned)
        self.btn_pin.clicked.connect(
            lambda: self.pin_toggle_requested.emit(self.streamer.id)
        )
        name_row.addWidget(self.lbl_name)
        name_row.addWidget(self.btn_pin)
        name_row.addStretch(1)

        self.lbl_handle = QLabel(streamer.display_handle)
        self.lbl_handle.setObjectName("CardSubtle")
        id_col.addLayout(name_row)
        id_col.addWidget(self.lbl_handle)

        id_wrap = QWidget()
        id_wrap.setMinimumWidth(118)
        id_wrap.setMaximumWidth(155)
        id_wrap.setLayout(id_col)
        row.addWidget(id_wrap)

        # 3. Breathing status pill (with live elapsed `已播 HH:MM:SS` or recording clock)
        self.status_pill = StatusCapsule(
            streamer.status,
            streamer.formatted_timer if streamer.status == "status_recording" else "",
            streamer.formatted_live_elapsed,
        )
        row.addWidget(self.status_pill)

        # Inline borderless last-offline time text right after `未开播` pill
        self.lbl_last_offline = QLabel()
        self.lbl_last_offline.setStyleSheet(
            f"font-size: 11px; color: {theme_mgr.c('text_muted')}; "
            "background: transparent; border: none;"
        )
        row.addWidget(self.lbl_last_offline)

        row.addStretch(1)

        # 4. Recording Mode Selector (OBS / 本地 MP3 / 本地 MP4) + conditional OBS Profile selector
        self.mode_selector = ModeSelector(streamer.mode)
        self.mode_selector.mode_changed.connect(self._on_mode_changed)
        row.addWidget(self.mode_selector)

        self.obs_prof_selector = ObsProfileSelector(
            selected_profile=streamer.obs_profile,
            profiles=obs_profiles,
            current_obs_profile=current_obs_profile,
        )
        self.obs_prof_selector.profile_changed.connect(self._on_obs_profile_changed)
        self.obs_prof_selector.refresh_profiles_requested.connect(
            self.refresh_obs_profiles_requested.emit
        )
        self.obs_prof_selector.setVisible(streamer.mode == "mode_obs")
        row.addWidget(self.obs_prof_selector)

        row.addSpacing(2)

        # 5. Monitor & Auto-Record Toggles
        self.tgl_monitor = LabeledToggle("monitor", checked=streamer.monitor_enabled)
        self.tgl_monitor.toggled.connect(self._on_monitor_toggled)
        row.addWidget(self.tgl_monitor)

        self.tgl_auto = LabeledToggle("auto_record", checked=streamer.auto_record)
        self.tgl_auto.toggled.connect(self._on_auto_toggled)
        row.addWidget(self.tgl_auto)

        row.addSpacing(2)

        # 6. Exposed Surface Manual Start / Preparing / Stop Record Button
        self.btn_record = CardRecordButton(streamer.status)
        self.btn_record.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_record.clicked.connect(
            lambda: self.toggle_record_requested.emit(self.streamer.id)
        )
        row.addWidget(self.btn_record)

        # 7. Dedicated Open Streamer Recording Folder + Exclusive Watch Star + '⋯' menu button
        self.btn_folder = VectorIconButton("folder", size=28, framed=False)
        self.btn_folder.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_folder.clicked.connect(
            lambda: self.open_folder_requested.emit(self.streamer.id)
        )
        row.addWidget(self.btn_folder)

        self.btn_watch = StarWatchButton(active=is_watched, size=28)
        self.btn_watch.clicked.connect(
            lambda: self.watch_toggle_requested.emit(self.streamer.id)
        )
        row.addWidget(self.btn_watch)

        self.btn_more = VectorIconButton("more", size=28, framed=False)
        self.btn_more.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_more.clicked.connect(self._open_more_menu)
        row.addWidget(self.btn_more)

        i18n.language_changed.connect(self._refresh_last_offline_label)
        theme_mgr.theme_changed.connect(self._refresh_last_offline_label)
        self._refresh_last_offline_label()

    def enterEvent(self, event) -> None:
        self.btn_pin.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.btn_pin.update()
        super().leaveEvent(event)

    def release_cache(self) -> None:
        self.avatar.release_cache()

    def update_obs_profiles(
        self, profiles: list[str], current_obs_profile: str
    ) -> None:
        self.obs_prof_selector.set_profiles_state(
            self.streamer.obs_profile, profiles, current_obs_profile
        )

    def update_groups(self, groups: list[str]) -> None:
        self._groups = list(groups)

    def refresh_clocks_only(self) -> None:
        s = self.streamer
        self.status_pill.set_state(
            s.status,
            s.formatted_timer if s.status == "status_recording" else "",
            s.formatted_live_elapsed,
        )

    def set_watched(self, watched: bool) -> None:
        self.btn_watch.set_active(watched)

    def _refresh_last_offline_label(self, *_args) -> None:
        s = self.streamer
        self.lbl_last_offline.setStyleSheet(
            f"font-size: 11px; color: {theme_mgr.c('text_muted')}; "
            "background: transparent; border: none;"
        )
        if s.status == "status_offline" and s.last_finish_time > 0:
            ts_str = format_live_timestamp_mdhm(s.last_finish_time, i18n.lang)
            if ts_str:
                self.lbl_last_offline.setText(
                    i18n.t("last_offline_inline").format(time=ts_str)
                )
                self.lbl_last_offline.setVisible(True)
                return
        self.lbl_last_offline.setText("")
        self.lbl_last_offline.setVisible(False)

    def refresh_from_model(
        self,
        obs_profiles: list[str] | None = None,
        current_obs_profile: str = "",
    ) -> None:
        s = self.streamer
        self.avatar.set_data(s.initial, s.avatar_color, s.avatar_path)
        self.lbl_name.setText(s.nickname)
        self.btn_pin.set_pinned(s.is_pinned)
        self.lbl_handle.setText(s.display_handle)
        self.refresh_clocks_only()
        self._refresh_last_offline_label()
        self.mode_selector.set_mode(s.mode)
        self.obs_prof_selector.setVisible(s.mode == "mode_obs")
        if obs_profiles is not None:
            self.obs_prof_selector.set_profiles_state(
                s.obs_profile, obs_profiles, current_obs_profile
            )
        self.tgl_monitor.switch.setCheckedSilent(s.monitor_enabled)
        self.tgl_auto.switch.setCheckedSilent(s.auto_record)
        self.btn_record.set_status(s.status)

    def _on_mode_changed(self, key: str) -> None:
        self.streamer.mode = normalize_mode_key(key)
        self.obs_prof_selector.setVisible(self.streamer.mode == "mode_obs")
        self.config_changed.emit(self.streamer.id)

    def _on_obs_profile_changed(self, prof: str) -> None:
        self.streamer.obs_profile = prof
        self.config_changed.emit(self.streamer.id)

    def _on_monitor_toggled(self, checked: bool) -> None:
        self.streamer.monitor_enabled = checked
        self.config_changed.emit(self.streamer.id)

    def _on_auto_toggled(self, checked: bool) -> None:
        self.streamer.auto_record = checked
        self.config_changed.emit(self.streamer.id)

    def _open_more_menu(self) -> None:
        pos = self.btn_more.mapToGlobal(self.btn_more.rect().bottomRight())
        pos.setY(pos.y() + 4)
        self._exec_menu(pos, align_right=True)

    def _show_context_menu_at(self, local_pos: QPoint) -> None:
        self._exec_menu(self.mapToGlobal(local_pos), align_right=False)

    def _exec_menu(self, global_pos: QPoint, align_right: bool = False) -> None:
        menu = QMenu(self)

        # 1. Open Live Room
        act_open = menu.addAction(i18n.t("action_open_live"))
        act_open.triggered.connect(
            lambda: self.open_live_requested.emit(self.streamer.id)
        )

        # 2. Pin / Unpin & Group Assignment Submenu
        pin_key = "action_unpin" if self.streamer.is_pinned else "action_pin"
        act_pin = menu.addAction(i18n.t(pin_key))
        act_pin.triggered.connect(
            lambda: self.pin_toggle_requested.emit(self.streamer.id)
        )

        grp_menu = menu.addMenu(i18n.t("group_set"))
        none_mark = "●  " if not self.streamer.group_name else "    "
        act_g_none = grp_menu.addAction(f"{none_mark}{i18n.t('group_none')}")
        act_g_none.triggered.connect(
            lambda: self.group_assign_requested.emit(self.streamer.id, "")
        )
        for g in self._groups:
            g_mark = "●  " if self.streamer.group_name == g else "    "
            act_g = grp_menu.addAction(f"{g_mark}{g}")
            act_g.triggered.connect(
                lambda _c=False, grp=g: self.group_assign_requested.emit(
                    self.streamer.id, grp
                )
            )
        grp_menu.addSeparator()
        act_g_new = grp_menu.addAction(f"+  {i18n.t('group_new')}")
        act_g_new.triggered.connect(
            lambda: self.new_group_for_streamer_requested.emit(self.streamer.id)
        )

        menu.addSeparator()

        # 3. Edit & Delete
        act_edit = menu.addAction(i18n.t("action_edit"))
        act_edit.triggered.connect(
            lambda: self.edit_requested.emit(self.streamer.id)
        )

        act_del = menu.addAction(i18n.t("action_delete"))
        act_del.triggered.connect(
            lambda: self.delete_requested.emit(self.streamer.id)
        )

        if align_right:
            hint_w = menu.sizeHint().width()
            global_pos.setX(global_pos.x() - hint_w)
        menu.exec(global_pos)


class HistoryCardWidget(QFrame):
    """Single row card in Recording History with optional batch checkbox, Explorer select & delete."""

    delete_requested = Signal(str)
    selection_toggled = Signal(str, bool)

    def __init__(
        self,
        record: RecordingRecord,
        default_root_dir: str,
        select_mode: bool = False,
        selected: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = record
        self._default_root = default_root_dir
        self._select_mode = select_mode
        self.setObjectName("HistoryCard")
        self.setFixedHeight(68)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

        row = QHBoxLayout(self)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(12)

        self.chk_select = QCheckBox()
        self.chk_select.setChecked(selected)
        self.chk_select.setVisible(select_mode)
        self.chk_select.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.chk_select.toggled.connect(
            lambda checked: self.selection_toggled.emit(self.record.id, checked)
        )
        row.addWidget(self.chk_select)

        self.avatar = AvatarBadge(
            record.initial,
            record.avatar_color,
            avatar_path=record.avatar_path,
            diameter=38,
        )
        row.addWidget(self.avatar)

        id_col = QVBoxLayout()
        id_col.setContentsMargins(0, 1, 0, 1)
        id_col.setSpacing(2)
        lbl_name = QLabel(record.nickname)
        lbl_name.setObjectName("CardTitle")
        lbl_handle = QLabel(f"@{record.username.lstrip('@')}")
        lbl_handle.setObjectName("CardSubtle")
        id_col.addWidget(lbl_name)
        id_col.addWidget(lbl_handle)

        id_wrap = QWidget()
        id_wrap.setMinimumWidth(155)
        id_wrap.setLayout(id_col)
        row.addWidget(id_wrap)

        row.addStretch(1)

        # Engine / Profile / Format pill
        self.lbl_mode = QLabel()
        self.lbl_mode.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_mode.setFixedHeight(26)
        row.addWidget(self.lbl_mode)

        row.addSpacing(6)

        self.lbl_dur = QLabel(record.duration)
        self.lbl_dur.setFont(tabular_font(12))
        self.lbl_dur.setMinimumWidth(72)
        self.lbl_dur.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(self.lbl_dur)

        row.addSpacing(8)

        self.lbl_date = QLabel(record.time_span_text)
        self.lbl_date.setFont(tabular_font(11))
        self.lbl_date.setMinimumWidth(165)
        self.lbl_date.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(self.lbl_date)

        row.addSpacing(8)

        self.btn_folder = QPushButton()
        self.btn_folder.setObjectName("PillBtn")
        self.btn_folder.setFixedHeight(28)
        self.btn_folder.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_folder.clicked.connect(self._open_folder)
        row.addWidget(self.btn_folder)

        self.btn_delete = VectorIconButton("trash", size=28, framed=False)
        self.btn_delete.clicked.connect(
            lambda: self.delete_requested.emit(self.record.id)
        )
        row.addWidget(self.btn_delete)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self.retranslate()
        self._apply_theme()

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_theme()

    def _apply_theme(self) -> None:
        c = theme_mgr.colors
        self.lbl_mode.setStyleSheet(
            f"background-color: {c['bg_control']}; color: {c['text_secondary']}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 8px; "
            "padding: 0 10px; font-size: 11.5px;"
        )
        self.lbl_dur.setStyleSheet(f"color: {c['text_primary']};")
        self.lbl_date.setStyleSheet(f"color: {c['text_muted']};")

    def retranslate(self) -> None:
        rec = self.record
        if rec.engine.upper() == "OBS" or rec.mode.startswith("mode_obs"):
            prof = f" · {rec.obs_profile}" if rec.obs_profile else ""
            fmt = f" · {rec.file_format.upper()}" if rec.file_format else ""
            self.lbl_mode.setText(f"OBS{prof}{fmt}")
        else:
            self.lbl_mode.setText(i18n.t(normalize_mode_key(rec.mode)))
        self.btn_folder.setText(i18n.t("open_folder"))

    def _open_folder(self) -> None:
        open_record_location_in_explorer(
            file_path=self.record.file_path,
            folder_path=self.record.folder_path,
            nickname=self.record.nickname,
            username=self.record.username,
            default_root=self._default_root,
        )

    def _open_media_file(self) -> None:
        open_record_media_file(
            file_path=self.record.file_path,
            folder_path=self.record.folder_path,
            nickname=self.record.nickname,
            username=self.record.username,
            default_root=self._default_root,
        )

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._open_media_file()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _show_context_menu(self, local_pos: QPoint) -> None:
        menu = QMenu(self)
        act_file = menu.addAction(i18n.t("open_file"))
        act_file.triggered.connect(self._open_media_file)
        act_open = menu.addAction(i18n.t("open_folder"))
        act_open.triggered.connect(self._open_folder)
        menu.addSeparator()
        act_del = menu.addAction(i18n.t("action_delete"))
        act_del.triggered.connect(
            lambda: self.delete_requested.emit(self.record.id)
        )
        menu.exec(self.mapToGlobal(local_pos))


class CompactHistoryRowWidget(QFrame):
    """Compact single-line history item displayed inline inside an expanded streamer accordion group."""

    delete_requested = Signal(str)
    selection_toggled = Signal(str, bool)

    def __init__(
        self,
        record: RecordingRecord,
        default_root_dir: str,
        select_mode: bool = False,
        selected: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = record
        self._default_root = default_root_dir
        self.setObjectName("CompactHistoryRow")
        self.setFixedHeight(40)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 4, 10, 4)
        row.setSpacing(10)

        self.chk_select = QCheckBox()
        self.chk_select.setChecked(selected)
        self.chk_select.setVisible(select_mode)
        self.chk_select.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.chk_select.toggled.connect(
            lambda checked: self.selection_toggled.emit(self.record.id, checked)
        )
        row.addWidget(self.chk_select)

        self.lbl_date = QLabel(record.time_span_text)
        self.lbl_date.setFont(tabular_font(11))
        self.lbl_date.setMinimumWidth(160)
        row.addWidget(self.lbl_date)

        self.lbl_mode = QLabel()
        self.lbl_mode.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_mode.setFixedHeight(22)
        row.addWidget(self.lbl_mode)

        row.addStretch(1)

        self.lbl_dur = QLabel(record.duration)
        self.lbl_dur.setFont(tabular_font(11.5))
        self.lbl_dur.setMinimumWidth(68)
        self.lbl_dur.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(self.lbl_dur)

        self.btn_folder = QPushButton()
        self.btn_folder.setObjectName("PillBtn")
        self.btn_folder.setFixedHeight(24)
        self.btn_folder.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_folder.clicked.connect(self._open_folder)
        row.addWidget(self.btn_folder)

        self.btn_delete = VectorIconButton("trash", size=24, framed=False)
        self.btn_delete.clicked.connect(
            lambda: self.delete_requested.emit(self.record.id)
        )
        row.addWidget(self.btn_delete)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self.retranslate()
        self._apply_theme()

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_theme()

    def _apply_theme(self) -> None:
        c = theme_mgr.colors
        self.setStyleSheet(
            f"QFrame#CompactHistoryRow {{ background-color: {c['bg_control']}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 8px; }}"
            f"QFrame#CompactHistoryRow:hover {{ border-color: {c['border_hover']}; }}"
        )
        self.lbl_mode.setStyleSheet(
            f"background-color: {c['bg_card']}; color: {c['text_secondary']}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 6px; "
            "padding: 0 8px; font-size: 11px;"
        )
        self.lbl_dur.setStyleSheet(f"color: {c['text_primary']};")
        self.lbl_date.setStyleSheet(f"color: {c['text_secondary']};")

    def retranslate(self) -> None:
        rec = self.record
        if rec.engine.upper() == "OBS" or rec.mode.startswith("mode_obs"):
            prof = f" · {rec.obs_profile}" if rec.obs_profile else ""
            fmt = f" · {rec.file_format.upper()}" if rec.file_format else ""
            self.lbl_mode.setText(f"OBS{prof}{fmt}")
        else:
            self.lbl_mode.setText(i18n.t(normalize_mode_key(rec.mode)))
        self.btn_folder.setText(i18n.t("open_folder"))

    def _open_folder(self) -> None:
        open_record_location_in_explorer(
            file_path=self.record.file_path,
            folder_path=self.record.folder_path,
            nickname=self.record.nickname,
            username=self.record.username,
            default_root=self._default_root,
        )

    def _open_media_file(self) -> None:
        open_record_media_file(
            file_path=self.record.file_path,
            folder_path=self.record.folder_path,
            nickname=self.record.nickname,
            username=self.record.username,
            default_root=self._default_root,
        )

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._open_media_file()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _show_context_menu(self, local_pos: QPoint) -> None:
        menu = QMenu(self)
        act_file = menu.addAction(i18n.t("open_file"))
        act_file.triggered.connect(self._open_media_file)
        act_open = menu.addAction(i18n.t("open_folder"))
        act_open.triggered.connect(self._open_folder)
        menu.addSeparator()
        act_del = menu.addAction(i18n.t("action_delete"))
        act_del.triggered.connect(
            lambda: self.delete_requested.emit(self.record.id)
        )
        menu.exec(self.mapToGlobal(local_pos))


class HistoryStreamerGroupWidget(QWidget):
    """Collapsible inline accordion card grouping all recordings of one streamer."""

    delete_requested = Signal(str)
    selection_toggled = Signal(str, bool)
    group_selection_toggled = Signal(list, bool)
    expand_toggled = Signal(str, bool)

    def __init__(
        self,
        group_key: str,
        records: list[RecordingRecord],
        default_root_dir: str,
        expanded: bool = False,
        select_mode: bool = False,
        selected_ids: set[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.group_key = group_key
        self.records = records
        self._expanded = expanded
        self._select_mode = select_mode
        sel_set = selected_ids or set()
        first = records[0]

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(5)

        # Header card (click anywhere to expand/collapse inline)
        self.header = QFrame()
        self.header.setObjectName("HistoryCard")
        self.header.setFixedHeight(64)
        self.header.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.header.mousePressEvent = self._on_header_click

        h_row = QHBoxLayout(self.header)
        h_row.setContentsMargins(16, 10, 16, 10)
        h_row.setSpacing(12)

        self.chk_group = QCheckBox()
        all_checked = all(r.id in sel_set for r in records)
        self.chk_group.setChecked(all_checked)
        self.chk_group.setVisible(select_mode)
        self.chk_group.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.chk_group.clicked.connect(
            lambda checked: self.group_selection_toggled.emit(
                [r.id for r in self.records], bool(checked)
            )
        )
        h_row.addWidget(self.chk_group)

        self.avatar = AvatarBadge(
            first.initial,
            first.avatar_color,
            avatar_path=first.avatar_path,
            diameter=38,
        )
        h_row.addWidget(self.avatar)

        id_col = QVBoxLayout()
        id_col.setContentsMargins(0, 1, 0, 1)
        id_col.setSpacing(2)
        lbl_name = QLabel(first.nickname)
        lbl_name.setObjectName("CardTitle")
        lbl_handle = QLabel(f"@{first.username.lstrip('@')}")
        lbl_handle.setObjectName("CardSubtle")
        id_col.addWidget(lbl_name)
        id_col.addWidget(lbl_handle)
        h_row.addLayout(id_col)

        h_row.addStretch(1)

        self.lbl_count = QLabel()
        self.lbl_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_count.setFixedHeight(24)
        h_row.addWidget(self.lbl_count)

        latest_date = first.ended_at[:16] if len(first.ended_at) >= 16 else first.ended_at
        self.lbl_latest = QLabel(latest_date)
        self.lbl_latest.setFont(tabular_font(11))
        self.lbl_latest.setMinimumWidth(120)
        self.lbl_latest.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        h_row.addWidget(self.lbl_latest)

        self.lbl_chevron = QLabel("▾" if expanded else "▸")
        self.lbl_chevron.setFixedWidth(18)
        self.lbl_chevron.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_row.addWidget(self.lbl_chevron)

        root.addWidget(self.header)

        # Inline collapsible container holding compact rows
        self.body = QWidget()
        body_col = QVBoxLayout(self.body)
        body_col.setContentsMargins(24, 2, 4, 4)
        body_col.setSpacing(5)
        for rec in records:
            item = CompactHistoryRowWidget(
                rec,
                default_root_dir,
                select_mode=select_mode,
                selected=(rec.id in sel_set),
            )
            item.delete_requested.connect(self.delete_requested.emit)
            item.selection_toggled.connect(self.selection_toggled.emit)
            body_col.addWidget(item)
        self.body.setVisible(expanded)
        root.addWidget(self.body)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        self.retranslate()
        self._apply_theme()

    def _on_header_click(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._expanded = not self._expanded
            self.body.setVisible(self._expanded)
            self.lbl_chevron.setText("▾" if self._expanded else "▸")
            self.expand_toggled.emit(self.group_key, self._expanded)
            event.accept()

    def _on_lang_changed(self, _lang: str) -> None:
        self.retranslate()

    def _on_theme_changed(self, _t: str) -> None:
        self._apply_theme()

    def retranslate(self) -> None:
        self.lbl_count.setText(
            i18n.t("history_group_count").format(count=len(self.records))
        )

    def _apply_theme(self) -> None:
        c = theme_mgr.colors
        self.lbl_count.setStyleSheet(
            f"background-color: {c['bg_control']}; color: {c['text_secondary']}; "
            f"border: 1px solid {c['border_subtle']}; border-radius: 8px; "
            "padding: 0 10px; font-size: 11.5px;"
        )
        self.lbl_latest.setStyleSheet(f"color: {c['text_muted']};")
        self.lbl_chevron.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 13px; background: transparent;"
        )


class MainWindow(QMainWindow):
    """Otoshiori primary desktop window."""

    def __init__(
        self,
        storage: StorageManager | None = None,
        monitor_engine: MonitorEngine | None = None,
        start_engine: bool = True,
        suppress_modal_alerts: bool = False,
    ) -> None:
        super().__init__()
        self._force_quit = False
        self._suppress_modal_alerts = suppress_modal_alerts
        self.last_alert: tuple[str, str] | None = None

        self.storage = storage or StorageManager()
        self.settings = self.storage.load_settings()

        # Scan local browsers ONLY on first startup if cache is empty; align default browser_path if invalid
        self._cached_browsers = self.storage.load_or_scan_browsers(
            force_rescan=False
        )
        if self._cached_browsers and (
            not self.settings.browser_path.strip()
            or not Path(self.settings.browser_path).is_file()
        ):
            self.settings.browser_path = self._cached_browsers[0].path
            self.storage.set_preference("browser_path", self.settings.browser_path)

        i18n.set_lang(self.settings.language)
        theme_mgr.set_mode(self.settings.theme_mode)

        self.groups: list[str] = self.storage.load_groups()
        if self.settings.active_group and self.settings.active_group not in self.groups:
            self.settings.active_group = ""

        self.streamers: list[Streamer] = self.storage.load_streamers()
        self.history: list[RecordingRecord] = self.storage.load_history()
        self._card_widgets: dict[str, StreamerCardWidget] = {}
        self._speed_sampler = NetSpeedSampler()
        self._watch_opened_session: tuple[str, str] = ("", "")
        if self.settings.watch_streamer_id and not any(
            s.id == self.settings.watch_streamer_id for s in self.streamers
        ):
            self.settings.watch_streamer_id = ""
            self.storage.set_preference("watch_streamer_id", "")

        self.app_icon = create_app_icon()
        self.setWindowIcon(self.app_icon)
        self.resize(1300, 680)
        self.setMinimumSize(1160, 480)

        self.mini_window = DesktopFloatingWidget()
        self.mini_window.bind_streamers(self.streamers)
        self.mini_window.restore_main_requested.connect(self._restore_from_tray)
        self.mini_window.toggle_record_requested.connect(
            self._toggle_manual_record
        )
        self.mini_window.closed_by_user.connect(
            lambda: self.set_mini_window_visible(False)
        )

        self.monitor_engine = monitor_engine or MonitorEngine(
            self.settings, parent=self
        )
        self.monitor_engine.connectivity_changed.connect(
            self._on_tiktok_conn_changed
        )
        self.monitor_engine.obs_connectivity_changed.connect(
            self._on_obs_conn_changed
        )
        self.monitor_engine.obs_profiles_updated.connect(
            self._on_obs_profiles_updated
        )
        self.monitor_engine.profile_fetched.connect(self._on_profile_fetched)
        self.monitor_engine.status_updated.connect(self._on_status_updated)
        self.monitor_engine.last_live_updated.connect(self._on_last_live_updated)
        self.monitor_engine.streamer_went_live.connect(
            self._on_streamer_went_live
        )
        self.monitor_engine.recording_completed.connect(
            self._on_recording_completed
        )
        self.monitor_engine.alert_requested.connect(self._on_alert_requested)
        self.monitor_engine.net_diagnostics_updated.connect(
            self._on_net_diagnostics_updated
        )

        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick_visible_clocks)

        self._speed_timer = QTimer(self)
        self._speed_timer.setInterval(2000)
        self._speed_timer.timeout.connect(self._tick_net_speed)

        # History page view state (time vs streamer accordion + batch selection)
        saved_h_mode = self.storage.get_preference("history_view_mode", "time")
        self._history_view_mode: str = (
            saved_h_mode if saved_h_mode in ("time", "streamer") else "time"
        )
        self._history_select_mode: bool = False
        self._history_selected_ids: set[str] = set()
        self._history_expanded_groups: set[str] = set()

        self._build_ui()
        self.net_popover = NetHealthPopover(self)
        self.net_popover.refresh_requested.connect(
            self.monitor_engine.request_net_diagnostics
        )
        self._setup_shortcuts()
        self._setup_toast()
        self._setup_tray()
        self._restore_mini_window_position()
        self.mini_window.position_changed.connect(self._on_mini_position_changed)
        self._apply_sort_and_rebuild_cards()
        self._rebuild_history_cards()

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._on_theme_changed)
        theme_mgr.mode_changed.connect(self._on_theme_mode_changed)
        self.retranslate()

        if self.settings.mini_window_enabled:
            self.set_mini_window_visible(True)

        self.monitor_engine.sync_streamers(self.streamers)
        if start_engine:
            self.monitor_engine.start()

    def _on_lang_changed(self, lang: str) -> None:
        self.settings.language = lang
        self.storage.set_preference("language", lang)
        self.retranslate()

    def _on_theme_changed(self, _effective: str) -> None:
        if self.isVisible():
            apply_windows_titlebar_theme(int(self.winId()))

    def _on_theme_mode_changed(self, mode: str) -> None:
        self.settings.theme_mode = mode
        self.storage.set_preference("theme_mode", mode)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()))
        self._tick_visible_clocks()
        self._sync_ui_timers()

    def hideEvent(self, event) -> None:
        self._clock.stop()
        self._speed_timer.stop()
        self._speed_sampler.reset()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_toast()

    def _setup_toast(self) -> None:
        self._toast_lbl = QLabel(self)
        self._toast_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._toast_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._toast_lbl.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._toast_lbl.hide)

    def _reposition_toast(self) -> None:
        if hasattr(self, "_toast_lbl") and self._toast_lbl.isVisible():
            self._toast_lbl.adjustSize()
            x = (self.width() - self._toast_lbl.width()) // 2
            self._toast_lbl.move(max(12, x), 72)

    def _show_toast(self, text: str, duration_ms: int = 2200) -> None:
        c = theme_mgr.colors
        self._toast_lbl.setText(text)
        self._toast_lbl.setStyleSheet(
            f"background-color: {c['bg_elevated']}; "
            f"color: {c['text_primary']}; "
            f"border: 1px solid {c['border_hover']}; "
            "border-radius: 10px; padding: 7px 18px; "
            "font-size: 12.5px; font-weight: 500;"
        )
        self._toast_lbl.adjustSize()
        self._toast_lbl.show()
        self._toast_lbl.raise_()
        self._reposition_toast()
        self._toast_timer.start(duration_ms)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_col = QVBoxLayout(central)
        main_col.setContentsMargins(0, 0, 0, 0)
        main_col.setSpacing(0)

        # --- Top Navigation Bar ---
        top_bar = QFrame()
        top_bar.setObjectName("TopNavBar")
        top_bar.setFixedHeight(62)
        nav_row = QHBoxLayout(top_bar)
        nav_row.setContentsMargins(24, 0, 24, 0)
        nav_row.setSpacing(10)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(9)
        brand_row.addWidget(BrandMark())
        self.lbl_brand = QLabel()
        self.lbl_brand.setObjectName("BrandTitle")
        brand_row.addWidget(self.lbl_brand)
        nav_row.addLayout(brand_row)

        nav_row.addStretch(1)

        self.nav_tabs = NavSegmentedBar()
        self.nav_tabs.tab_changed.connect(self._on_tab_changed)
        nav_row.addWidget(self.nav_tabs)

        nav_row.addStretch(1)

        right_row = QHBoxLayout()
        right_row.setContentsMargins(0, 0, 0, 0)
        right_row.setSpacing(7)

        self.speed_badge = SpeedBadge()
        right_row.addWidget(self.speed_badge)

        self.tt_badge = TikTokStatusBadge(state="checking")
        self.tt_badge.clicked.connect(self._toggle_net_popover)
        right_row.addWidget(self.tt_badge)

        self.obs_badge = ObsStatusBadge(connected=self.settings.obs_connected)
        self.obs_badge.clicked.connect(self.monitor_engine.request_obs_check)
        right_row.addWidget(self.obs_badge)

        self.btn_mini = MiniWindowButton(active=self.settings.mini_window_enabled)
        self.btn_mini.clicked.connect(
            lambda: self.set_mini_window_visible(
                not self.settings.mini_window_enabled
            )
        )
        right_row.addWidget(self.btn_mini)

        self.btn_theme = ThemeCycleButton()
        right_row.addWidget(self.btn_theme)

        self.btn_lang = LangSwitchButton()
        right_row.addWidget(self.btn_lang)

        self.btn_settings = VectorIconButton("gear", size=32)
        self.btn_settings.clicked.connect(self._open_settings)
        right_row.addWidget(self.btn_settings)

        self.btn_add = QPushButton()
        self.btn_add.setObjectName("PrimaryCoralBtn")
        self.btn_add.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_add.clicked.connect(self._open_add_streamer)
        right_row.addWidget(self.btn_add)

        nav_row.addLayout(right_row)
        main_col.addWidget(top_bar)

        # --- Stacked Content Area ---
        self.stack = QStackedWidget()

        # Page 0: Monitor View (Low-key GroupTabBar on left + SortToggleBar on right)
        monitor_page_wrap = QWidget()
        mp_col = QVBoxLayout(monitor_page_wrap)
        mp_col.setContentsMargins(0, 0, 0, 0)
        mp_col.setSpacing(0)

        sub_hdr = QWidget()
        sub_row = QHBoxLayout(sub_hdr)
        sub_row.setContentsMargins(24, 14, 24, 4)
        sub_row.setSpacing(12)

        self.group_bar = GroupTabBar()
        self.group_bar.set_groups(self.groups, self.settings.active_group)
        self.group_bar.group_selected.connect(self._on_group_selected)
        self.group_bar.add_group_requested.connect(self._on_add_group_dialog)
        self.group_bar.rename_group_requested.connect(self._on_rename_group_dialog)
        self.group_bar.delete_group_requested.connect(self._on_delete_group)
        sub_row.addWidget(self.group_bar, 1)

        self.inp_search = QLineEdit()
        self.inp_search.setClearButtonEnabled(True)
        self.inp_search.setFixedWidth(186)
        self.inp_search.setFixedHeight(30)
        self.inp_search.textChanged.connect(self._on_search_changed)
        sub_row.addWidget(self.inp_search)

        self.sort_bar = SortToggleBar(initial_sort=self.settings.sort_mode)
        self.sort_bar.value_changed.connect(self._on_sort_mode_changed)
        sub_row.addWidget(self.sort_bar)
        mp_col.addWidget(sub_hdr)

        self.page_monitor = QScrollArea()
        self.page_monitor.setWidgetResizable(True)
        self.page_monitor.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        monitor_container = QWidget()
        self.monitor_layout = QVBoxLayout(monitor_container)
        self.monitor_layout.setContentsMargins(24, 10, 24, 24)
        self.monitor_layout.setSpacing(11)
        self.page_monitor.setWidget(monitor_container)
        mp_col.addWidget(self.page_monitor, 1)

        # Page 1: Recording History View (with Time/Streamer switcher + Batch Delete toolbar)
        history_page_wrap = QWidget()
        hp_col = QVBoxLayout(history_page_wrap)
        hp_col.setContentsMargins(0, 0, 0, 0)
        hp_col.setSpacing(0)

        hist_sub_hdr = QWidget()
        hist_sub_row = QHBoxLayout(hist_sub_hdr)
        hist_sub_row.setContentsMargins(24, 14, 24, 4)
        hist_sub_row.setSpacing(10)

        self.history_mode_bar = SegmentedOptionPicker(
            [
                ("time", "history_sort_time"),
                ("streamer", "history_sort_streamer"),
            ],
            initial_value=self._history_view_mode,
        )
        self.history_mode_bar.setFixedWidth(168)
        self.history_mode_bar.value_changed.connect(self._on_history_view_mode_changed)
        hist_sub_row.addWidget(self.history_mode_bar)

        hist_sub_row.addStretch(1)

        self.btn_hist_select_all = QPushButton()
        self.btn_hist_select_all.setObjectName("PillBtn")
        self.btn_hist_select_all.setFixedHeight(30)
        self.btn_hist_select_all.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_hist_select_all.setVisible(False)
        self.btn_hist_select_all.clicked.connect(self._on_history_toggle_select_all)
        hist_sub_row.addWidget(self.btn_hist_select_all)

        self.btn_hist_delete_sel = QPushButton()
        self.btn_hist_delete_sel.setObjectName("PrimaryCoralBtn")
        self.btn_hist_delete_sel.setFixedHeight(30)
        self.btn_hist_delete_sel.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_hist_delete_sel.setVisible(False)
        self.btn_hist_delete_sel.clicked.connect(self._on_history_delete_selected)
        hist_sub_row.addWidget(self.btn_hist_delete_sel)

        self.btn_hist_batch = QPushButton()
        self.btn_hist_batch.setObjectName("PillBtn")
        self.btn_hist_batch.setFixedHeight(30)
        self.btn_hist_batch.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_hist_batch.clicked.connect(self._on_history_toggle_batch_mode)
        hist_sub_row.addWidget(self.btn_hist_batch)

        hp_col.addWidget(hist_sub_hdr)

        self.page_history = QScrollArea()
        self.page_history.setWidgetResizable(True)
        self.page_history.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        history_container = QWidget()
        self.history_layout = QVBoxLayout(history_container)
        self.history_layout.setContentsMargins(24, 10, 24, 24)
        self.history_layout.setSpacing(10)
        self.page_history.setWidget(history_container)
        hp_col.addWidget(self.page_history, 1)

        self.page_search = TikTokSearchPage(
            get_proxy_fn=lambda: self.settings.proxy_url,
            get_cookie_fn=lambda: self.settings.tiktok_cookie,
            get_monitored_usernames_fn=lambda: {
                s.username.strip().lower() for s in self.streamers
            },
        )
        self.page_search.add_monitor_requested.connect(self._on_search_add_streamer)
        self.page_search.open_profile_requested.connect(self._on_open_live_page)

        self.stack.addWidget(monitor_page_wrap)
        self.stack.addWidget(history_page_wrap)
        self.stack.addWidget(self.page_search)
        main_col.addWidget(self.stack, 1)

    def _setup_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        tray = QSystemTrayIcon(self.app_icon, self)
        tray.setToolTip("音栞 · Otoshiori")

        menu = QMenu()
        self.act_tray_show = QAction(self)
        self.act_tray_show.triggered.connect(self._restore_from_tray)

        self.act_tray_mini = QAction(self)
        self.act_tray_mini.setCheckable(True)
        self.act_tray_mini.setChecked(self.settings.mini_window_enabled)
        self.act_tray_mini.triggered.connect(self.set_mini_window_visible)

        self.act_tray_quit = QAction(self)
        self.act_tray_quit.triggered.connect(self.quit_application)

        menu.addAction(self.act_tray_show)
        menu.addAction(self.act_tray_mini)
        menu.addSeparator()
        menu.addAction(self.act_tray_quit)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.messageClicked.connect(self._restore_from_tray)
        tray.show()
        self.tray = tray

    def retranslate(self) -> None:
        title = i18n.t("app_title")
        self.setWindowTitle(title)
        self.lbl_brand.setText(title)
        self.btn_add.setText(i18n.t("add_streamer"))
        if hasattr(self, "inp_search"):
            self.inp_search.setPlaceholderText(i18n.t("search_placeholder"))
        if hasattr(self, "lbl_empty_streamers") and self.lbl_empty_streamers:
            self.lbl_empty_streamers.setText(i18n.t("empty_streamers"))
        if hasattr(self, "lbl_empty_history") and self.lbl_empty_history:
            self.lbl_empty_history.setText(i18n.t("empty_history"))
        self._sync_history_batch_bar()
        if self.tray is not None:
            self.act_tray_show.setText(i18n.t("tray_show"))
            self.act_tray_mini.setText(i18n.t("mini_window"))
            self.act_tray_quit.setText(i18n.t("tray_quit"))

    def _setup_shortcuts(self) -> None:
        sc_find = QShortcut(QKeySequence("Ctrl+F"), self)
        sc_find.activated.connect(self._focus_search_bar)

        sc_add = QShortcut(QKeySequence("Ctrl+N"), self)
        sc_add.activated.connect(self._open_add_streamer)

        sc_refresh = QShortcut(QKeySequence("F5"), self)
        sc_refresh.activated.connect(self._on_refresh_visible_streamers)

        sc_esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.inp_search)
        sc_esc.setContext(Qt.ShortcutContext.WidgetShortcut)
        sc_esc.activated.connect(self.inp_search.clear)

    def _focus_search_bar(self) -> None:
        if self.stack.currentIndex() != 0:
            self.nav_tabs.set_index(0)
            self.stack.setCurrentIndex(0)
        self.inp_search.setFocus()
        self.inp_search.selectAll()

    def _on_search_changed(self, _text: str) -> None:
        self._apply_sort_and_rebuild_cards()

    def _on_refresh_visible_streamers(self) -> None:
        self.monitor_engine.sync_streamers(self.streamers)
        for sid in list(self._card_widgets.keys()):
            self.monitor_engine.enqueue_immediate_fetch(sid, fetch_profile=False)

    def _restore_mini_window_position(self) -> None:
        raw = self.storage.get_preference("mini_window_pos", "").strip()
        if "," in raw:
            try:
                xs, ys = raw.split(",", 1)
                self.mini_window.set_saved_position(int(xs), int(ys))
            except ValueError:
                pass

    def _on_mini_position_changed(self, x: int, y: int) -> None:
        self.storage.set_preference("mini_window_pos", f"{int(x)},{int(y)}")

    # --- Mini Window Unified Toggle ---

    def set_mini_window_visible(self, visible: bool) -> None:
        self.settings.mini_window_enabled = visible
        self.storage.set_preference("mini_window_enabled", "1" if visible else "0")
        self.btn_mini.set_active(visible)
        if self.tray is not None:
            self.act_tray_mini.blockSignals(True)
            self.act_tray_mini.setChecked(visible)
            self.act_tray_mini.blockSignals(False)

        if visible:
            self.mini_window.bind_streamers(self.streamers)
            self.mini_window.show_floating()
        else:
            self.mini_window.close_floating()

    # --- Group Management ---

    def _on_group_selected(self, group_name: str) -> None:
        self.settings.active_group = group_name
        self.storage.set_preference("active_group", group_name)
        self._apply_sort_and_rebuild_cards()

    def _on_add_group_dialog(self) -> None:
        dlg = GroupNameDialog("group_new", "", self)
        if dlg.exec() == GroupNameDialog.DialogCode.Accepted:
            name = dlg.group_name()
            if name and self.storage.add_group(name):
                self.groups = self.storage.load_groups()
                self.group_bar.set_groups(self.groups, self.settings.active_group)
                for card in self._card_widgets.values():
                    card.update_groups(self.groups)

    def _on_new_group_for_streamer(self, streamer_id: str) -> None:
        dlg = GroupNameDialog("group_new", "", self)
        if dlg.exec() == GroupNameDialog.DialogCode.Accepted:
            name = dlg.group_name()
            if name and self.storage.add_group(name):
                self.groups = self.storage.load_groups()
                self.group_bar.set_groups(self.groups, self.settings.active_group)
                self._assign_streamer_group(streamer_id, name)

    def _on_rename_group_dialog(self, old_name: str) -> None:
        dlg = GroupNameDialog("group_rename", old_name, self)
        if dlg.exec() == GroupNameDialog.DialogCode.Accepted:
            new_name = dlg.group_name()
            if new_name and self.storage.rename_group(old_name, new_name):
                for s in self.streamers:
                    if s.group_name == old_name:
                        s.group_name = new_name
                if self.settings.active_group == old_name:
                    self.settings.active_group = new_name
                    self.storage.set_preference("active_group", new_name)
                self.groups = self.storage.load_groups()
                self.group_bar.set_groups(self.groups, self.settings.active_group)
                self._apply_sort_and_rebuild_cards()

    def _on_delete_group(self, group_name: str) -> None:
        """Remove ONLY the group label; preserve all streamers!"""
        self.storage.delete_group(group_name)
        for s in self.streamers:
            if s.group_name == group_name:
                s.group_name = ""
        if self.settings.active_group == group_name:
            self.settings.active_group = ""
            self.storage.set_preference("active_group", "")
        self.groups = self.storage.load_groups()
        self.group_bar.set_groups(self.groups, self.settings.active_group)
        self._apply_sort_and_rebuild_cards()

    def _assign_streamer_group(self, streamer_id: str, group_name: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        s.group_name = group_name
        self.storage.upsert_streamer(s)
        self._apply_sort_and_rebuild_cards()

    # --- Sorting & Card Builders ---

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _apply_sort_and_rebuild_cards(self) -> None:
        sb = self.page_monitor.verticalScrollBar()
        prev_scroll = sb.value() if sb is not None else 0

        active_grp = self.settings.active_group
        # Hide the 'Status / Added Time' sort bar when viewing a specific group
        if hasattr(self, "sort_bar"):
            self.sort_bar.setVisible(not bool(active_grp))

        self.streamers = sort_streamers_for_view(
            self.streamers, self.settings.sort_mode, active_group=active_grp
        )

        search_q = (
            self.inp_search.text().strip().lower()
            if hasattr(self, "inp_search")
            else ""
        )
        visible_streamers = [
            s
            for s in self.streamers
            if (not active_grp or s.group_name == active_grp)
            and (
                not search_q
                or search_q in s.username.lower()
                or search_q in (s.nickname or "").lower()
            )
        ]

        if not visible_streamers:
            fw = QApplication.focusWidget()
            if fw is not None and self.page_monitor.isAncestorOf(fw):
                fw.clearFocus()
            self._card_widgets.clear()
            self._clear_layout(self.monitor_layout)
            lbl = QLabel(i18n.t("empty_streamers"))
            lbl.setObjectName("EmptyLabel")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lbl_empty_streamers = lbl
            self.monitor_layout.addStretch(1)
            self.monitor_layout.addWidget(lbl)
            self.monitor_layout.addStretch(1)
            self._sync_ui_timers()
            self.mini_window.bind_streamers(self.streamers)
            return

        # Incremental update: reuse existing StreamerCardWidget instances instead of destroying & recreating all cards
        visible_ids = {s.id for s in visible_streamers}
        empty_lbl = getattr(self, "lbl_empty_streamers", None)
        if empty_lbl is not None:
            empty_lbl.setParent(None)
            empty_lbl.deleteLater()
        self.lbl_empty_streamers = None

        # Detach all layout items (spacers + cards) without destroying surviving card widgets
        while self.monitor_layout.count():
            self.monitor_layout.takeAt(0)

        # Destroy only cards that are no longer visible (deleted or filtered out by group)
        for stale_id in [sid for sid in self._card_widgets if sid not in visible_ids]:
            stale_card = self._card_widgets.pop(stale_id)
            fw = QApplication.focusWidget()
            if fw is not None and stale_card.isAncestorOf(fw):
                fw.clearFocus()
            stale_card.setParent(None)
            stale_card.deleteLater()

        for s in visible_streamers:
            card = self._card_widgets.get(s.id)
            if card is not None:
                card.streamer = s
                card.update_groups(self.groups)
                card.update_obs_profiles(
                    self.settings.obs_profiles_cache,
                    self.settings.obs_current_profile,
                )
                card.set_watched(s.id == self.settings.watch_streamer_id)
                card.refresh_from_model()
            else:
                card = StreamerCardWidget(
                    s,
                    groups=self.groups,
                    obs_profiles=self.settings.obs_profiles_cache,
                    current_obs_profile=self.settings.obs_current_profile,
                    is_watched=(s.id == self.settings.watch_streamer_id),
                )
                card.open_live_requested.connect(self._on_open_live_page)
                card.open_folder_requested.connect(self._on_open_streamer_folder)
                card.watch_toggle_requested.connect(self._on_toggle_watch_streamer)
                card.pin_toggle_requested.connect(self._on_toggle_pin)
                card.group_assign_requested.connect(self._assign_streamer_group)
                card.new_group_for_streamer_requested.connect(
                    self._on_new_group_for_streamer
                )
                card.refresh_requested.connect(self._on_manual_refresh)
                card.refresh_obs_profiles_requested.connect(
                    self.monitor_engine.request_obs_check
                )
                card.edit_requested.connect(self._open_edit_streamer)
                card.delete_requested.connect(self._delete_streamer)
                card.toggle_record_requested.connect(self._toggle_manual_record)
                card.config_changed.connect(self._on_streamer_config_changed)
                self._card_widgets[s.id] = card
            self.monitor_layout.addWidget(card)

        self.monitor_layout.addStretch(1)
        if sb is not None:
            container = self.page_monitor.widget()
            if container is not None:
                self.monitor_layout.activate()
                container.adjustSize()

            def _restore_scroll(val: int = prev_scroll) -> None:
                bar = self.page_monitor.verticalScrollBar()
                if bar is not None:
                    bar.setValue(min(val, bar.maximum()) if bar.maximum() > 0 else val)

            _restore_scroll()
            QTimer.singleShot(0, _restore_scroll)
        self._sync_ui_timers()
        self.mini_window.bind_streamers(self.streamers)

    def _sync_history_batch_bar(self) -> None:
        if not hasattr(self, "btn_hist_batch"):
            return
        total = len(self.history)
        sel_cnt = len(self._history_selected_ids)
        self.btn_hist_batch.setEnabled(total > 0 or self._history_select_mode)
        self.btn_hist_batch.setText(
            i18n.t("history_batch_done")
            if self._history_select_mode
            else i18n.t("history_batch_manage")
        )
        self.btn_hist_select_all.setVisible(self._history_select_mode and total > 0)
        self.btn_hist_delete_sel.setVisible(self._history_select_mode and total > 0)
        if self._history_select_mode and total > 0:
            all_sel = sel_cnt >= total
            self.btn_hist_select_all.setText(
                i18n.t("history_deselect_all")
                if all_sel
                else i18n.t("history_select_all")
            )
            self.btn_hist_delete_sel.setText(
                i18n.t("history_delete_selected").format(count=sel_cnt)
            )
            self.btn_hist_delete_sel.setEnabled(sel_cnt > 0)

    def _on_history_view_mode_changed(self, mode: str) -> None:
        if mode in ("time", "streamer") and mode != self._history_view_mode:
            self._history_view_mode = mode
            self.storage.set_preference("history_view_mode", mode)
            self._rebuild_history_cards()

    def _on_history_toggle_batch_mode(self) -> None:
        self._history_select_mode = not self._history_select_mode
        if not self._history_select_mode:
            self._history_selected_ids.clear()
        self._sync_history_batch_bar()
        self._rebuild_history_cards()

    def _on_history_selection_toggled(self, record_id: str, checked: bool) -> None:
        if checked:
            self._history_selected_ids.add(record_id)
        else:
            self._history_selected_ids.discard(record_id)
        self._sync_history_batch_bar()

    def _on_history_group_selection_toggled(
        self, record_ids: list[str], checked: bool
    ) -> None:
        if checked:
            self._history_selected_ids.update(record_ids)
        else:
            for rid in record_ids:
                self._history_selected_ids.discard(rid)
        self._sync_history_batch_bar()
        self._rebuild_history_cards()

    def _on_history_group_expand_toggled(self, group_key: str, expanded: bool) -> None:
        if expanded:
            self._history_expanded_groups.add(group_key)
        else:
            self._history_expanded_groups.discard(group_key)

    def _on_history_toggle_select_all(self) -> None:
        all_ids = {r.id for r in self.history}
        if len(self._history_selected_ids) >= len(all_ids):
            self._history_selected_ids.clear()
        else:
            self._history_selected_ids = all_ids
        self._sync_history_batch_bar()
        self._rebuild_history_cards()

    def _on_history_delete_selected(self) -> None:
        targets = [r for r in self.history if r.id in self._history_selected_ids]
        if not targets:
            return
        has_any_file = any(
            r.file_path.strip() and Path(r.file_path).is_file() for r in targets
        )
        label = i18n.t("history_batch_delete_target").format(count=len(targets))
        dlg = DeleteHistoryDialog(label, has_local_file=has_any_file, parent=self)
        try:
            if dlg.exec() == DeleteHistoryDialog.DialogCode.Accepted:
                self.delete_histories_batch_nonblocking(
                    [r.id for r in targets],
                    delete_local_file=dlg.should_delete_file,
                )
        finally:
            dlg.deleteLater()

    def _rebuild_history_cards(self) -> None:
        sb = self.page_history.verticalScrollBar()
        prev_scroll = sb.value() if sb is not None else 0
        self._clear_layout(self.history_layout)
        self.lbl_empty_history = None

        valid_ids = {r.id for r in self.history}
        self._history_selected_ids.intersection_update(valid_ids)
        self._sync_history_batch_bar()

        if not self.history:
            lbl = QLabel(i18n.t("empty_history"))
            lbl.setObjectName("EmptyLabel")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lbl_empty_history = lbl
            self.history_layout.addStretch(1)
            self.history_layout.addWidget(lbl)
            self.history_layout.addStretch(1)
            return

        if self._history_view_mode == "streamer":
            # Group records by streamer (preserving most-recently-recorded streamer order)
            grouped: dict[str, list[RecordingRecord]] = {}
            for rec in self.history:
                g_key = (rec.username or rec.nickname or rec.id).strip().lower()
                grouped.setdefault(g_key, []).append(rec)
            for g_key, recs in grouped.items():
                g_card = HistoryStreamerGroupWidget(
                    group_key=g_key,
                    records=recs,
                    default_root_dir=self.settings.save_dir,
                    expanded=(g_key in self._history_expanded_groups),
                    select_mode=self._history_select_mode,
                    selected_ids=self._history_selected_ids,
                )
                g_card.delete_requested.connect(self._on_delete_history_requested)
                g_card.selection_toggled.connect(self._on_history_selection_toggled)
                g_card.group_selection_toggled.connect(
                    self._on_history_group_selection_toggled
                )
                g_card.expand_toggled.connect(self._on_history_group_expand_toggled)
                self.history_layout.addWidget(g_card)
        else:
            for rec in self.history:
                hcard = HistoryCardWidget(
                    rec,
                    self.settings.save_dir,
                    select_mode=self._history_select_mode,
                    selected=(rec.id in self._history_selected_ids),
                )
                hcard.delete_requested.connect(self._on_delete_history_requested)
                hcard.selection_toggled.connect(self._on_history_selection_toggled)
                self.history_layout.addWidget(hcard)

        self.history_layout.addStretch(1)
        if sb is not None and prev_scroll > 0:
            QTimer.singleShot(
                0,
                lambda val=prev_scroll: sb.setValue(
                    min(val, sb.maximum()) if sb.maximum() > 0 else val
                ),
            )

    # --- Non-Blocking History Deletion ---

    def delete_history_nonblocking(
        self, record_id: str, delete_local_file: bool = False
    ) -> None:
        self.delete_histories_batch_nonblocking(
            [record_id], delete_local_file=delete_local_file
        )

    def delete_histories_batch_nonblocking(
        self, record_ids: list[str], delete_local_file: bool = False
    ) -> None:
        """Remove history cards from UI immediately and delete SQLite rows (+ optional files) asynchronously."""
        id_set = set(record_ids)
        items = [(r.id, r.file_path) for r in self.history if r.id in id_set]
        if not items:
            return
        self.history = [r for r in self.history if r.id not in id_set]
        self._history_selected_ids.difference_update(id_set)
        if not self.history:
            self._history_select_mode = False
        self._rebuild_history_cards()

        threading.Thread(
            target=self.storage.delete_histories_batch,
            args=(items, delete_local_file),
            name="OtoshioriHistoryDelete",
            daemon=True,
        ).start()

    def _on_delete_history_requested(self, record_id: str) -> None:
        target = next((r for r in self.history if r.id == record_id), None)
        if target is None:
            return
        has_file = bool(
            target.file_path.strip() and Path(target.file_path).is_file()
        )
        dlg = DeleteHistoryDialog(
            target.nickname or target.username, has_local_file=has_file, parent=self
        )
        if dlg.exec() == DeleteHistoryDialog.DialogCode.Accepted:
            self.delete_history_nonblocking(
                record_id, delete_local_file=dlg.should_delete_file
            )

    # --- MonitorEngine Signal Receivers ---

    def _toggle_net_popover(self) -> None:
        if self.net_popover.isVisible():
            self.net_popover.hide()
            return
        self.monitor_engine.request_connectivity_check()
        self.net_popover.show_anchored_below(self.tt_badge, self)

    def _on_net_diagnostics_updated(self, snap) -> None:
        self.net_popover.update_snapshot(snap)
        rtt = snap.cdn_rtt_ms if snap.cdn_rtt_ms is not None else snap.api_rtt_ms
        self.tt_badge.set_net_summary(snap.country_code, rtt, grade=snap.grade)

    def _on_tiktok_conn_changed(self, state: str) -> None:
        self.tt_badge.set_state(state)

    def _on_obs_conn_changed(self, connected: bool) -> None:
        self.settings.obs_connected = connected
        self.obs_badge.set_connected(connected)

    def _on_obs_profiles_updated(
        self, profiles: list[str], current_prof: str
    ) -> None:
        self.settings.obs_profiles_cache = list(profiles)
        if current_prof:
            self.settings.obs_current_profile = current_prof
        self.storage.save_settings(self.settings)
        for card in self._card_widgets.values():
            card.update_obs_profiles(
                self.settings.obs_profiles_cache,
                self.settings.obs_current_profile,
            )

    def _on_alert_requested(
        self, title_key: str, msg_key: str, params: dict
    ) -> None:
        title = i18n.t(title_key)
        try:
            body = i18n.t(msg_key).format(**(params or {}))
        except Exception:
            body = i18n.t(msg_key)
        self.last_alert = (title, body)
        if self._suppress_modal_alerts:
            return
        dlg = AlertDialog(title, body, self)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _on_profile_fetched(
        self, streamer_id: str, display_name: str, avatar_path: str
    ) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        changed = False
        if display_name and not s.nickname_custom and s.nickname != display_name:
            s.nickname = display_name
            changed = True
        if avatar_path and s.avatar_path != avatar_path:
            s.avatar_path = avatar_path
            changed = True
        if changed:
            self.storage.upsert_streamer(s)
            # Ensure `<录制根目录>/<主播名称>/` subfolder is created for updated streamer name
            try:
                base = s.custom_save_dir.strip() or self.settings.save_dir.strip()
                if base:
                    resolve_streamer_archive_dir(
                        base, s.nickname, s.username, create=True
                    )
            except Exception:
                pass
            card = self._card_widgets.get(s.id)
            if card is not None:
                card.refresh_from_model()
            self.mini_window.refresh_snapshot()

    def _on_status_updated(
        self,
        streamer_id: str,
        new_status: str,
        room_title: str,
        room_id: str,
        create_time: int = 0,
    ) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        prev = s.status
        status_diff = prev != new_status
        s.status = new_status
        if room_title:
            s.room_title = room_title
        if room_id:
            s.room_id = room_id
        if create_time > 0:
            s.live_create_time = create_time
        if new_status != "status_offline":
            s.live_clock_offset = self.monitor_engine.get_clock_offset(streamer_id)
            if s.live_detected_mono is None:
                s.live_detected_mono = time.monotonic()

        if new_status == "status_recording" and prev != "status_recording":
            # Preserve continuous recording timer across transient 'status_away' grace dips
            if s.recording_started_at is None:
                s.start_recording_clock(0)
        elif (
            new_status not in ("status_recording", "status_away")
            and prev in ("status_recording", "status_away")
        ):
            s.stop_recording_clock()

        if new_status == "status_offline":
            s.stop_recording_clock()
            s.room_title = ""
            s.room_id = ""
            s.live_create_time = 0
            s.live_clock_offset = 0
            s.live_detected_mono = None

        if status_diff and (
            self.settings.sort_mode == "status" or bool(self.settings.active_group)
        ):
            self._apply_sort_and_rebuild_cards()
        else:
            card = self._card_widgets.get(s.id)
            if card is not None:
                card.refresh_from_model()
            self._sync_ui_timers()
            self.mini_window.refresh_snapshot()

        if new_status == "status_live" and prev == "status_offline":
            self._maybe_auto_open_watch_page(s)

    def _on_last_live_updated(
        self,
        streamer_id: str,
        room_id: str,
        start_time: int,
        finish_time: int,
        room_title: str,
    ) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        if room_id:
            s.last_room_id = room_id
        if start_time > 0:
            s.last_start_time = start_time
        if finish_time > 0:
            s.last_finish_time = finish_time
        self.storage.update_streamer_last_live(
            s.id,
            last_room_id=s.last_room_id,
            last_start_time=s.last_start_time,
            last_finish_time=s.last_finish_time,
        )
        if room_id and (start_time > 0 or finish_time > 0):
            self.storage.upsert_live_session(
                room_id=room_id,
                username=s.username,
                start_time=start_time,
                finish_time=finish_time,
                title=room_title,
            )
        card = self._card_widgets.get(s.id)
        if card is not None:
            card._refresh_last_offline_label()

    def _on_toggle_watch_streamer(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        prev_id = self.settings.watch_streamer_id
        if prev_id == streamer_id:
            self.settings.watch_streamer_id = ""
            msg = i18n.t("watch_disabled")
        elif prev_id:
            self.settings.watch_streamer_id = streamer_id
            msg = i18n.t("watch_switched")
        else:
            self.settings.watch_streamer_id = streamer_id
            msg = i18n.t("watch_enabled")

        self.storage.set_preference(
            "watch_streamer_id", self.settings.watch_streamer_id
        )
        for cid, card in self._card_widgets.items():
            card.set_watched(cid == self.settings.watch_streamer_id)
        self._show_toast(msg)

    def _is_streamer_open_in_browser(self, s: Streamer) -> bool:
        """Check if the configured browser already has a visible window open for this streamer."""
        try:
            exe_name = Path(self.settings.browser_path or "").name
            win_map = enumerate_visible_browser_windows(exe_name)
            u_low = s.username.lstrip("@").strip().lower()
            n_low = (s.nickname or "").strip().lower()
            for info in win_map.values():
                t_low = (info.title or "").lower()
                if not t_low:
                    continue
                if (u_low and u_low in t_low) or (
                    n_low and len(n_low) >= 2 and n_low in t_low
                ):
                    if "tiktok" in t_low or "live" in t_low:
                        return True
        except Exception:
            pass
        return False

    def _maybe_auto_open_watch_page(self, s: Streamer) -> None:
        if not self.settings.watch_streamer_id or s.id != self.settings.watch_streamer_id:
            return
        session_token = s.room_id or (
            str(s.live_create_time) if s.live_create_time > 0 else "live"
        )
        key = (s.id, session_token)
        if self._watch_opened_session == key:
            return
        self._watch_opened_session = key
        # Do NOT open a duplicate browser window if the user (or OBS) already has this live room open!
        if self._is_streamer_open_in_browser(s):
            return
        open_url_in_configured_browser(
            self.settings.browser_path, s.live_page_url, new_window=True
        )

    def _on_streamer_went_live(
        self, streamer_id: str, room_title: str, extra_note_key: str
    ) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        self._maybe_auto_open_watch_page(s)
        if not s.monitor_enabled and not extra_note_key:
            return
        self.show_live_notification(s, room_title, extra_note_key)

    def _on_recording_completed(self, rec_obj: object) -> None:
        if not isinstance(rec_obj, RecordingRecord):
            return
        self.storage.insert_history(rec_obj)
        self.history.insert(0, rec_obj)
        self._rebuild_history_cards()

    def show_live_notification(
        self,
        streamer: Streamer,
        room_title: str = "",
        extra_note_key: str = "",
    ) -> None:
        if self.tray is None:
            return
        name = streamer.nickname or streamer.display_handle
        title = i18n.t("notify_live_title").format(name=name)
        base_body = (
            room_title.strip()
            or streamer.room_title.strip()
            or f"{streamer.display_handle} · {i18n.t('notify_live_default_body')}"
        )
        body = (
            f"{base_body}\n{i18n.t(extra_note_key)}"
            if extra_note_key
            else base_body
        )
        self.tray.showMessage(title, body, self.app_icon, 6000)

    # --- Interactive Handlers ---

    def _on_search_add_streamer(self, username: str, nickname: str) -> None:
        self.add_streamer_programmatic(
            raw_username=username,
            raw_nickname=nickname,
            mode="mode_local_m4a",
            group_name=self.settings.active_group,
        )
        self._show_toast(f"+ @{username}")

    def _on_tab_changed(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        if idx == 2 and hasattr(self, "page_search"):
            self.page_search.sync_monitored_state()
            self.page_search.focus_input()
        self._sync_ui_timers()

    def _on_sort_mode_changed(self, mode: str) -> None:
        self.settings.sort_mode = mode
        self.storage.set_preference("sort_mode", mode)
        self._apply_sort_and_rebuild_cards()

    def _on_open_live_page(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        open_url_in_configured_browser(
            self.settings.browser_path, s.live_page_url, new_window=True
        )

    def resolve_streamer_target_folder(self, streamer_id: str) -> Path | None:
        """
        Compute exact absolute streamer subfolder `<录制根目录>\\<主播名称>`
        (auto-creating it if the root is valid, or falling back to configured root; NEVER CWD).
        """
        s = self._find_streamer(streamer_id)
        if s is None:
            return None
        raw_root = s.custom_save_dir.strip() or self.settings.save_dir.strip()
        root_path = resolve_configured_root_dir(raw_root)
        try:
            sub_dir = resolve_streamer_archive_dir(
                root_path, s.nickname, s.username, create=True
            )
            return sub_dir
        except Exception:
            try:
                root_path.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            return root_path

    def _on_open_streamer_folder(self, streamer_id: str) -> None:
        target = self.resolve_streamer_target_folder(streamer_id)
        if target is not None:
            open_directory_in_explorer(target)

    def _on_toggle_pin(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        s.is_pinned = not s.is_pinned
        self.storage.upsert_streamer(s)
        self._apply_sort_and_rebuild_cards()

    def _on_streamer_config_changed(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        self.storage.upsert_streamer(s)
        self.monitor_engine.sync_streamers(self.streamers)
        if s.monitor_enabled:
            self.monitor_engine.enqueue_immediate_fetch(
                streamer_id, fetch_profile=False
            )

    def _sync_ui_timers(self) -> None:
        if not self.isVisible():
            self._clock.stop()
            self._speed_timer.stop()
            return

        need_1s_clock = any(
            s.status in ("status_recording", "status_live", "status_away")
            for s in self.streamers
        )
        if self.stack.currentIndex() == 0 and need_1s_clock:
            if not self._clock.isActive():
                self._clock.start()
        else:
            self._clock.stop()

        any_rec = any(s.status == "status_recording" for s in self.streamers)
        target_interval = 1500 if any_rec else 3000
        if self._speed_timer.interval() != target_interval:
            self._speed_timer.setInterval(target_interval)
        if not self._speed_timer.isActive():
            self._speed_sampler.reset()
            self._tick_net_speed()
            self._speed_timer.start()

    def _tick_net_speed(self) -> None:
        any_rec = any(s.status == "status_recording" for s in self.streamers)
        rec_bytes = self.monitor_engine.active_recording_bytes()
        text = self._speed_sampler.sample(rec_bytes)
        self.speed_badge.set_speed(text, recording_active=any_rec)

    def _tick_visible_clocks(self) -> None:
        for s in self.streamers:
            if s.status in ("status_recording", "status_live", "status_away"):
                card = self._card_widgets.get(s.id)
                if card is not None and card.isVisible():
                    card.refresh_clocks_only()

    def _find_streamer(self, streamer_id: str) -> Streamer | None:
        for s in self.streamers:
            if s.id == streamer_id:
                return s
        return None

    def _find_by_username(self, username: str) -> Streamer | None:
        clean = username.lower().strip()
        for s in self.streamers:
            if s.username.lower() == clean:
                return s
        return None

    def _on_manual_refresh(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        self.monitor_engine.sync_streamers(self.streamers)
        self.monitor_engine.enqueue_immediate_fetch(streamer_id, fetch_profile=True)

    def _request_obs_profiles_async(self) -> None:
        """Non-blocking OBS profile refresh triggered from StreamerDialog."""
        self.monitor_engine.request_obs_check()

    def add_streamer_programmatic(
        self,
        raw_username: str,
        raw_nickname: str = "",
        mode: str = "mode_local_mp3",
        obs_profile: str = "",
        group_name: str = "",
    ) -> Streamer:
        clean = extract_tiktok_username(raw_username)
        existing = self._find_by_username(clean)
        if existing is not None:
            # If user re-adds an existing streamer (e.g. hidden by active group), reveal & refresh it
            if self.settings.active_group and existing.group_name != self.settings.active_group:
                self.settings.active_group = ""
                self.storage.set_preference("active_group", "")
                self.group_bar.set_groups(self.groups, "")
                self._apply_sort_and_rebuild_cards()
            self.monitor_engine.sync_streamers(self.streamers)
            self.monitor_engine.enqueue_immediate_fetch(existing.id, fetch_profile=True)
            return existing

        nick = raw_nickname.strip()
        is_custom = bool(nick)
        effective_nick = nick if is_custom else clean
        norm_mode = normalize_mode_key(mode)
        color = AVATAR_PALETTE[len(self.streamers) % len(AVATAR_PALETTE)]

        new_s = Streamer(
            id=str(uuid.uuid4()),
            username=clean,
            nickname=effective_nick,
            status="status_offline",
            mode=norm_mode,
            obs_profile=obs_profile.strip()
            or (
                self.settings.obs_current_profile
                if norm_mode == "mode_obs"
                else ""
            ),
            group_name=group_name.strip(),
            monitor_enabled=True,
            auto_record=False,
            is_pinned=False,
            nickname_custom=is_custom,
            avatar_color=color,
            created_at=time.time(),
        )
        self.storage.upsert_streamer(new_s)
        # Immediately create `<录制根目录>/<主播名称>/` subfolder if valid name is set
        try:
            if self.settings.save_dir.strip():
                resolve_streamer_archive_dir(
                    self.settings.save_dir,
                    new_s.nickname,
                    new_s.username,
                    create=True,
                )
        except Exception:
            pass

        if self.settings.active_group and new_s.group_name != self.settings.active_group:
            self.settings.active_group = ""
            self.storage.set_preference("active_group", "")
            self.group_bar.set_groups(self.groups, "")

        self.streamers.append(new_s)
        self._apply_sort_and_rebuild_cards()
        self.monitor_engine.sync_streamers(self.streamers)
        self.monitor_engine.enqueue_immediate_fetch(new_s.id, fetch_profile=True)
        return new_s

    def _open_add_streamer(self) -> None:
        dlg = StreamerDialog(
            self,
            streamer=None,
            groups=self.groups,
            default_group=self.settings.active_group,
            obs_profiles=self.settings.obs_profiles_cache,
            current_obs_profile=self.settings.obs_current_profile,
            on_refresh_obs_profiles=self._request_obs_profiles_async,
        )
        self.monitor_engine.obs_profiles_updated.connect(dlg.apply_obs_profiles)
        try:
            if dlg.exec() == StreamerDialog.DialogCode.Accepted:
                username, nickname, is_custom, mode, obs_prof, grp = dlg.result_data()
                self.add_streamer_programmatic(
                    username,
                    nickname if is_custom else "",
                    mode=mode,
                    obs_profile=obs_prof,
                    group_name=grp,
                )
                self.nav_tabs.set_index(0)
                self.stack.setCurrentIndex(0)
                self.page_monitor.verticalScrollBar().setValue(0)
        finally:
            try:
                self.monitor_engine.obs_profiles_updated.disconnect(
                    dlg.apply_obs_profiles
                )
            except Exception:
                pass
            dlg.deleteLater()

    def _open_edit_streamer(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        dlg = StreamerDialog(
            self,
            streamer=s,
            groups=self.groups,
            obs_profiles=self.settings.obs_profiles_cache,
            current_obs_profile=self.settings.obs_current_profile,
            on_refresh_obs_profiles=self._request_obs_profiles_async,
        )
        self.monitor_engine.obs_profiles_updated.connect(dlg.apply_obs_profiles)
        try:
            if dlg.exec() == StreamerDialog.DialogCode.Accepted:
                username, nickname, is_custom, mode, obs_prof, grp = dlg.result_data()
                clash = self._find_by_username(username)
                if clash is not None and clash.id != s.id:
                    self._show_toast(
                        i18n.t("err_duplicate_username").format(username=username)
                    )
                    return
                handle_changed = username.lower() != s.username.lower()
                s.username = username
                s.nickname = nickname
                s.nickname_custom = is_custom
                s.mode = normalize_mode_key(mode)
                s.obs_profile = obs_prof
                s.group_name = grp
                if handle_changed:
                    s.avatar_path = ""
                self.storage.upsert_streamer(s)
                try:
                    base = s.custom_save_dir.strip() or self.settings.save_dir.strip()
                    if base:
                        resolve_streamer_archive_dir(
                            base, s.nickname, s.username, create=True
                        )
                except Exception:
                    pass

                self._apply_sort_and_rebuild_cards()
                self.mini_window.refresh_snapshot()
                self.monitor_engine.sync_streamers(self.streamers)
                if handle_changed or not is_custom or not s.avatar_path:
                    self.monitor_engine.enqueue_immediate_fetch(
                        s.id, fetch_profile=True
                    )
        finally:
            try:
                self.monitor_engine.obs_profiles_updated.disconnect(
                    dlg.apply_obs_profiles
                )
            except Exception:
                pass
            dlg.deleteLater()

    def _delete_streamer(self, streamer_id: str) -> None:
        if self.settings.watch_streamer_id == streamer_id:
            self.settings.watch_streamer_id = ""
            self.storage.set_preference("watch_streamer_id", "")
        self.monitor_engine.request_manual_stop_record(streamer_id)
        self.storage.delete_streamer(streamer_id)
        self.streamers = [s for s in self.streamers if s.id != streamer_id]
        self._apply_sort_and_rebuild_cards()
        self.monitor_engine.sync_streamers(self.streamers)

    def _toggle_manual_record(self, streamer_id: str) -> None:
        s = self._find_streamer(streamer_id)
        if s is None:
            return
        if s.status == "status_preparing":
            return

        if s.status == "status_recording":
            self.monitor_engine.sync_streamers(self.streamers)
            self.monitor_engine.request_manual_stop_record(streamer_id)
            return

        if not self.monitor_engine.is_running() and s.status == "status_offline":
            self._on_alert_requested("alert_title", "err_manual_not_live", {})
            return

        # Immediate visual feedback ('准备中... / 準備中...') + disable repeat clicks while verifying live status & starting
        s.pre_prepare_status = s.status
        s.status = "status_preparing"
        card = self._card_widgets.get(s.id)
        if card is not None:
            card.refresh_from_model()
        self.mini_window.refresh_snapshot()

        self.monitor_engine.sync_streamers(self.streamers)
        self.monitor_engine.request_manual_start_record(streamer_id)

    def _rescan_browsers_now(self):
        self._cached_browsers = self.storage.load_or_scan_browsers(
            force_rescan=True
        )
        return self._cached_browsers

    def _open_settings(self) -> None:
        prev_proxy = self.settings.proxy_url
        prev_obs = (self.settings.obs_port, self.settings.obs_password)
        dlg = SettingsDialog(
            self.settings,
            browsers=self._cached_browsers,
            on_rescan_browsers=self._rescan_browsers_now,
            on_mini_toggle=self.set_mini_window_visible,
            parent=self,
        )
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            self.storage.save_settings(self.settings)
            self.set_mini_window_visible(self.settings.mini_window_enabled)
            if self.settings.proxy_url != prev_proxy:
                self.monitor_engine.request_connectivity_check()
            if (self.settings.obs_port, self.settings.obs_password) != prev_obs:
                self.monitor_engine.request_obs_check()

    # --- Tray Hibernation & Low-Memory Lifecycle ---

    def _hibernate_to_tray(self) -> None:
        self._clock.stop()
        self._speed_timer.stop()
        self.hide()
        for card in self._card_widgets.values():
            card.release_cache()
        QPixmapCache.clear()
        gc.collect()
        if sys.platform == "win32":
            try:
                k32 = ctypes.windll.kernel32
                k32.GetCurrentProcess.restype = wintypes.HANDLE
                psapi = ctypes.windll.psapi
                psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
                psapi.EmptyWorkingSet.restype = wintypes.BOOL
                psapi.EmptyWorkingSet(k32.GetCurrentProcess())
            except Exception:
                pass

    def _on_tray_activated(
        self, reason: QSystemTrayIcon.ActivationReason
    ) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_from_tray()

    def restore_from_tray(self) -> None:
        self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._tick_visible_clocks()
        self._sync_ui_timers()

    def quit_application(self) -> None:
        self._force_quit = True
        self._clock.stop()
        self._speed_timer.stop()
        self.mini_window.close_floating()
        self.monitor_engine.stop()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._force_quit and self.tray is not None and self.tray.isVisible():
            event.ignore()
            self._hibernate_to_tray()
            return
        self._clock.stop()
        self._speed_timer.stop()
        self.mini_window.close_floating()
        self.monitor_engine.stop()
        if self.tray is not None:
            self.tray.hide()
        super().closeEvent(event)
