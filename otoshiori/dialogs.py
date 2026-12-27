"""Minimalist dialogs: Add/Edit Streamer (with OBS Profile & Group), Settings (with Browser Scanner), Group Input, History Delete & Alerts."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .browser_scanner import BrowserEntry
from .i18n import i18n
from .models import (
    AppSettings,
    Streamer,
    extract_tiktok_username,
    normalize_mode_key,
)
from .theme import apply_windows_titlebar_theme, theme_mgr
from .widgets import (
    LabeledToggle,
    SegmentedModePicker,
    SegmentedOptionPicker,
    VectorIconButton,
)


class AlertDialog(QDialog):
    """Minimalist warm-gray modal alert dialog matching app DWM titlebar & theme."""

    def __init__(
        self,
        title_text: str,
        body_text: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.setFixedWidth(420)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setWindowTitle(title_text)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        lbl_title = QLabel(title_text)
        lbl_title.setObjectName("DialogTitle")
        root.addWidget(lbl_title)

        lbl_body = QLabel(body_text)
        lbl_body.setWordWrap(True)
        lbl_body.setStyleSheet(
            f"font-size: 13px; line-height: 1.45; color: {theme_mgr.c('text_secondary')};"
        )
        root.addWidget(lbl_body)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_ok = QPushButton(i18n.t("btn_confirm"))
        btn_ok.setObjectName("PrimaryCoralBtn")
        btn_ok.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_ok.setMinimumWidth(84)
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)
        root.addLayout(btn_row)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()))


class GroupNameDialog(QDialog):
    """Minimalist single-field dialog for creating or renaming a streamer group."""

    def __init__(
        self,
        title_key: str = "group_new",
        initial_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title_key = title_key
        self.setModal(True)
        self.setFixedWidth(360)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = i18n.t(title_key)
        self.setWindowTitle(title)
        lbl_title = QLabel(title)
        lbl_title.setObjectName("DialogTitle")
        root.addWidget(lbl_title)

        self.inp_name = QLineEdit(initial_name)
        self.inp_name.setPlaceholderText(i18n.t("group_name_placeholder"))
        self.inp_name.selectAll()
        root.addWidget(self.inp_name)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        btn_cancel = QPushButton(i18n.t("btn_cancel"))
        btn_cancel.setObjectName("PillBtn")
        btn_cancel.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_cancel.setMinimumWidth(76)
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton(i18n.t("btn_save"))
        btn_save.setObjectName("PrimaryCoralBtn")
        btn_save.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_save.setMinimumWidth(84)
        btn_save.clicked.connect(self._on_save)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()))

    def _on_save(self) -> None:
        if not self.inp_name.text().strip():
            self.inp_name.setFocus()
            return
        self.accept()

    def group_name(self) -> str:
        return self.inp_name.text().strip()


class DeleteHistoryDialog(QDialog):
    """Confirmation dialog for non-blocking recording history deletion (+ optional local file removal)."""

    def __init__(
        self,
        streamer_name: str,
        has_local_file: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.setFixedWidth(400)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        title = i18n.t("history_delete_title")
        self.setWindowTitle(title)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        lbl_title = QLabel(title)
        lbl_title.setObjectName("DialogTitle")
        root.addWidget(lbl_title)

        lbl_msg = QLabel(
            i18n.t("history_delete_msg").format(name=streamer_name)
        )
        lbl_msg.setWordWrap(True)
        lbl_msg.setStyleSheet(
            f"font-size: 13px; color: {theme_mgr.c('text_secondary')};"
        )
        root.addWidget(lbl_msg)

        self.chk_delete_file = QCheckBox(i18n.t("history_delete_also_file"))
        self.chk_delete_file.setChecked(False)
        self.chk_delete_file.setVisible(has_local_file)
        root.addWidget(self.chk_delete_file)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        btn_cancel = QPushButton(i18n.t("btn_cancel"))
        btn_cancel.setObjectName("PillBtn")
        btn_cancel.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_cancel.setMinimumWidth(76)
        btn_cancel.clicked.connect(self.reject)

        btn_del = QPushButton(i18n.t("action_delete"))
        btn_del.setObjectName("PrimaryCoralBtn")
        btn_del.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_del.setMinimumWidth(84)
        btn_del.clicked.connect(self.accept)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_del)
        root.addLayout(btn_row)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()))

    @property
    def should_delete_file(self) -> bool:
        return self.chk_delete_file.isVisible() and self.chk_delete_file.isChecked()


class StreamerDialog(QDialog):
    """Add or edit a monitored TikTok streamer (supports Group assignment & OBS Profile binding)."""

    def __init__(
        self,
        parent: QWidget | None = None,
        streamer: Streamer | None = None,
        groups: list[str] | None = None,
        default_group: str = "",
        obs_profiles: list[str] | None = None,
        current_obs_profile: str = "",
        on_refresh_obs_profiles: Callable[[], tuple[list[str], str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._streamer = streamer
        self._groups = list(groups or [])
        self._obs_profiles = list(obs_profiles or [])
        self._current_obs_profile = current_obs_profile.strip()
        self._on_refresh_obs = on_refresh_obs_profiles

        self.setModal(True)
        self.setFixedWidth(425)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(14)

        self.lbl_title = QLabel()
        self.lbl_title.setObjectName("DialogTitle")
        root.addWidget(self.lbl_title)

        # @username or URL
        user_box = QVBoxLayout()
        user_box.setSpacing(5)
        self.lbl_username = QLabel()
        self.lbl_username.setObjectName("FormLabel")
        self.inp_username = QLineEdit()
        user_box.addWidget(self.lbl_username)
        user_box.addWidget(self.inp_username)
        root.addLayout(user_box)

        # Nickname & Group side-by-side
        ng_row = QHBoxLayout()
        ng_row.setSpacing(12)

        nick_box = QVBoxLayout()
        nick_box.setSpacing(5)
        self.lbl_nickname = QLabel()
        self.lbl_nickname.setObjectName("FormLabel")
        self.inp_nickname = QLineEdit()
        nick_box.addWidget(self.lbl_nickname)
        nick_box.addWidget(self.inp_nickname)

        grp_box = QVBoxLayout()
        grp_box.setSpacing(5)
        self.lbl_group = QLabel()
        self.lbl_group.setObjectName("FormLabel")
        self.cmb_group = QComboBox()
        self.cmb_group.setFixedWidth(145)
        grp_box.addWidget(self.lbl_group)
        grp_box.addWidget(self.cmb_group)

        ng_row.addLayout(nick_box, 1)
        ng_row.addLayout(grp_box)
        root.addLayout(ng_row)

        # Recording Mode (OBS / 本地 MP3 / 本地 MP4)
        mode_box = QVBoxLayout()
        mode_box.setSpacing(5)
        self.lbl_mode = QLabel()
        self.lbl_mode.setObjectName("FormLabel")
        initial_mode = (
            normalize_mode_key(streamer.mode) if streamer else "mode_local_mp3"
        )
        self.mode_picker = SegmentedModePicker(initial_mode=initial_mode)
        self.mode_picker.value_changed.connect(self._on_mode_switched)
        mode_box.addWidget(self.lbl_mode)
        mode_box.addWidget(self.mode_picker)
        root.addLayout(mode_box)

        # OBS Profile selector row (shown ONLY when mode == 'mode_obs')
        self.obs_prof_wrap = QWidget()
        op_col = QVBoxLayout(self.obs_prof_wrap)
        op_col.setContentsMargins(0, 0, 0, 0)
        op_col.setSpacing(5)
        self.lbl_obs_prof = QLabel()
        self.lbl_obs_prof.setObjectName("FormLabel")
        op_row = QHBoxLayout()
        op_row.setSpacing(8)
        self.cmb_obs_prof = QComboBox()
        self.btn_refresh_obs = VectorIconButton("refresh", size=35, framed=True)
        self.btn_refresh_obs.clicked.connect(self._refresh_obs_profiles)
        op_row.addWidget(self.cmb_obs_prof, 1)
        op_row.addWidget(self.btn_refresh_obs)
        op_col.addWidget(self.lbl_obs_prof)
        op_col.addLayout(op_row)
        root.addWidget(self.obs_prof_wrap)

        root.addSpacing(4)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton()
        self.btn_cancel.setObjectName("PillBtn")
        self.btn_cancel.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_cancel.setMinimumWidth(76)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_save = QPushButton()
        self.btn_save.setObjectName("PrimaryCoralBtn")
        self.btn_save.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_save.setMinimumWidth(84)
        self.btn_save.clicked.connect(self._on_save)

        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_save)
        root.addLayout(btn_row)

        if streamer:
            self.inp_username.setText(f"@{streamer.username.lstrip('@')}")
            if streamer.nickname_custom:
                self.inp_nickname.setText(streamer.nickname)
            init_group = streamer.group_name
            init_prof = streamer.obs_profile
        else:
            init_group = default_group
            init_prof = self._current_obs_profile

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._sync_titlebar)
        self.retranslate()
        self._populate_groups(init_group)
        self._populate_obs_profiles(init_prof)
        self._on_mode_switched(initial_mode)

    def _on_lang_changed(self, _lang: str) -> None:
        cur_g = self.cmb_group.currentData() or ""
        cur_p = self.cmb_obs_prof.currentData() or ""
        self.retranslate()
        self._populate_groups(cur_g)
        self._populate_obs_profiles(cur_p)

    def _sync_titlebar(self, *_args) -> None:
        if self.isVisible():
            apply_windows_titlebar_theme(int(self.winId()))

    def done(self, r: int) -> None:
        try:
            i18n.language_changed.disconnect(self._on_lang_changed)
        except Exception:
            pass
        try:
            theme_mgr.theme_changed.disconnect(self._sync_titlebar)
        except Exception:
            pass
        super().done(r)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()))

    def _populate_groups(self, selected: str = "") -> None:
        self.cmb_group.clear()
        self.cmb_group.addItem(i18n.t("group_none"), "")
        for g in self._groups:
            self.cmb_group.addItem(g, g)
        idx = self.cmb_group.findData(selected)
        self.cmb_group.setCurrentIndex(max(0, idx))

    def _populate_obs_profiles(self, selected: str = "") -> None:
        self.cmb_obs_prof.clear()
        items = list(self._obs_profiles)
        if selected and selected not in items:
            items.insert(0, selected)
        if not items:
            self.cmb_obs_prof.addItem(i18n.t("obs_profile_placeholder"), "")
            return
        for p in items:
            suffix = (
                f" ({i18n.t('obs_profile_current')})"
                if p == self._current_obs_profile
                else ""
            )
            self.cmb_obs_prof.addItem(f"{p}{suffix}", p)
        target = selected or self._current_obs_profile or items[0]
        idx = self.cmb_obs_prof.findData(target)
        self.cmb_obs_prof.setCurrentIndex(max(0, idx))

    def apply_obs_profiles(
        self, profiles: list[str], current_profile: str = ""
    ) -> None:
        """Update OBS profile dropdown asynchronously without blocking the UI thread."""
        prev = str(self.cmb_obs_prof.currentData() or "")
        self._obs_profiles = list(profiles)
        if current_profile:
            self._current_obs_profile = current_profile
        self._populate_obs_profiles(prev)

    def _refresh_obs_profiles(self) -> None:
        prev = str(self.cmb_obs_prof.currentData() or "")
        if self._on_refresh_obs is not None:
            res = self._on_refresh_obs()
            if isinstance(res, tuple) and len(res) == 2:
                profs, cur = res
                self._obs_profiles = list(profs)
                if cur:
                    self._current_obs_profile = cur
                self._populate_obs_profiles(prev)

    def _on_mode_switched(self, mode_val: str) -> None:
        self.obs_prof_wrap.setVisible(mode_val == "mode_obs")
        self.adjustSize()

    def retranslate(self) -> None:
        title_key = "edit_streamer" if self._streamer else "new_streamer"
        title = i18n.t(title_key)
        self.setWindowTitle(title)
        self.lbl_title.setText(title)
        self.lbl_username.setText(i18n.t("field_username"))
        self.lbl_nickname.setText(i18n.t("field_nickname"))
        self.lbl_group.setText(i18n.t("field_group"))
        self.lbl_mode.setText(i18n.t("field_default_mode"))
        self.lbl_obs_prof.setText(i18n.t("field_obs_profile"))
        self.inp_username.setPlaceholderText(i18n.t("placeholder_username"))
        self.inp_nickname.setPlaceholderText(i18n.t("placeholder_nickname"))
        self.btn_cancel.setText(i18n.t("btn_cancel"))
        self.btn_save.setText(i18n.t("btn_save"))

    def _on_save(self) -> None:
        clean_handle = extract_tiktok_username(self.inp_username.text())
        if not clean_handle:
            self.inp_username.setFocus()
            return
        self.accept()

    def result_data(self) -> tuple[str, str, bool, str, str, str]:
        """Return `(username, nickname, nickname_is_custom, mode_key, obs_profile, group_name)`."""
        username = extract_tiktok_username(self.inp_username.text())
        raw_nick = self.inp_nickname.text().strip()
        mode_key = self.mode_picker.mode
        obs_prof = (
            str(self.cmb_obs_prof.currentData() or "").strip()
            if mode_key == "mode_obs"
            else (self._streamer.obs_profile if self._streamer else "")
        )
        group_name = str(self.cmb_group.currentData() or "").strip()
        if raw_nick:
            return username, raw_nick, True, mode_key, obs_prof, group_name
        return username, username, False, mode_key, obs_prof, group_name


class SettingsDialog(QDialog):
    """Settings dialog with auto-cached Local Browser Dropdown (+ manual Refresh) & 45s default grace."""

    def __init__(
        self,
        settings: AppSettings,
        browsers: list[BrowserEntry],
        on_rescan_browsers: Callable[[], list[BrowserEntry]] | None = None,
        on_mini_toggle: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._browsers = list(browsers)
        self._on_rescan_browsers = on_rescan_browsers
        self._on_mini_toggle = on_mini_toggle
        self._initial_theme_mode = theme_mgr.mode
        self._initial_mini_enabled = settings.mini_window_enabled

        self.setModal(True)
        self.setFixedWidth(480)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(13)

        hdr_row = QHBoxLayout()
        self.lbl_title = QLabel()
        self.lbl_title.setObjectName("DialogTitle")
        hdr_row.addWidget(self.lbl_title)
        hdr_row.addStretch(1)
        self.tgl_mini = LabeledToggle(
            "mini_window", checked=settings.mini_window_enabled
        )
        self.tgl_mini.toggled.connect(self._preview_mini_toggle)
        hdr_row.addWidget(self.tgl_mini)
        root.addLayout(hdr_row)

        # Appearance mode
        theme_group = QVBoxLayout()
        theme_group.setSpacing(5)
        self.lbl_theme = QLabel()
        self.lbl_theme.setObjectName("FormLabel")
        self.theme_picker = SegmentedOptionPicker(
            [
                ("dark", "theme_dark"),
                ("light", "theme_light"),
                ("system", "theme_system"),
            ],
            initial_value=theme_mgr.mode,
        )
        self.theme_picker.value_changed.connect(theme_mgr.set_mode)
        theme_mgr.mode_changed.connect(self._on_external_mode_changed)
        theme_group.addWidget(self.lbl_theme)
        theme_group.addWidget(self.theme_picker)
        root.addLayout(theme_group)

        # Save directory
        dir_group = QVBoxLayout()
        dir_group.setSpacing(5)
        self.lbl_save_dir = QLabel()
        self.lbl_save_dir.setObjectName("FormLabel")
        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        self.inp_save_dir = QLineEdit(settings.save_dir)
        self.inp_save_dir.setCursorPosition(0)
        self.btn_browse_dir = QPushButton()
        self.btn_browse_dir.setObjectName("PillBtn")
        self.btn_browse_dir.setFixedHeight(35)
        self.btn_browse_dir.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_browse_dir.clicked.connect(self._pick_save_dir)
        dir_row.addWidget(self.inp_save_dir, 1)
        dir_row.addWidget(self.btn_browse_dir)
        dir_group.addWidget(self.lbl_save_dir)
        dir_group.addLayout(dir_row)
        root.addLayout(dir_group)

        # Proxy URL + Grace seconds (default 45s)
        net_row = QHBoxLayout()
        net_row.setSpacing(12)

        proxy_col = QVBoxLayout()
        proxy_col.setSpacing(5)
        self.lbl_proxy = QLabel()
        self.lbl_proxy.setObjectName("FormLabel")
        self.inp_proxy = QLineEdit(settings.proxy_url)
        self.inp_proxy.setCursorPosition(0)
        proxy_col.addWidget(self.lbl_proxy)
        proxy_col.addWidget(self.inp_proxy)

        grace_col = QVBoxLayout()
        grace_col.setSpacing(5)
        self.lbl_grace = QLabel()
        self.lbl_grace.setObjectName("FormLabel")
        self.spn_grace = QSpinBox()
        self.spn_grace.setRange(5, 3600)
        self.spn_grace.setSingleStep(5)
        self.spn_grace.setValue(settings.grace_seconds)
        self.spn_grace.setFixedWidth(128)
        grace_col.addWidget(self.lbl_grace)
        grace_col.addWidget(self.spn_grace)

        net_row.addLayout(proxy_col, 1)
        net_row.addLayout(grace_col)
        root.addLayout(net_row)

        # Optional TikTok Cookie (for login-required / 18+ live rooms)
        ck_group = QVBoxLayout()
        ck_group.setSpacing(5)
        ck_hdr = QHBoxLayout()
        ck_hdr.setContentsMargins(0, 0, 0, 0)
        ck_hdr.setSpacing(6)
        self.lbl_tt_cookie = QLabel()
        self.lbl_tt_cookie.setObjectName("FormLabel")
        self.btn_cookie_help = QPushButton("?")
        self.btn_cookie_help.setFixedSize(18, 18)
        self.btn_cookie_help.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_cookie_help.setStyleSheet(
            "QPushButton { border-radius: 9px; font-size: 11px; font-weight: 700; "
            "padding: 0px; border: 1px solid rgba(128,128,128,0.45); "
            "background: rgba(128,128,128,0.14); }"
            "QPushButton:hover { border-color: #E06C53; color: #E06C53; }"
        )
        self.btn_cookie_help.clicked.connect(self._show_cookie_help)
        ck_hdr.addWidget(self.lbl_tt_cookie)
        ck_hdr.addWidget(self.btn_cookie_help)
        ck_hdr.addStretch(1)
        self.inp_tt_cookie = QLineEdit(settings.tiktok_cookie)
        self.inp_tt_cookie.setEchoMode(QLineEdit.EchoMode.Password)
        self.inp_tt_cookie.setCursorPosition(0)
        ck_group.addLayout(ck_hdr)
        ck_group.addWidget(self.inp_tt_cookie)
        root.addLayout(ck_group)

        # Video Quality (Origin / HD / SD)
        qual_group = QVBoxLayout()
        qual_group.setSpacing(5)
        self.lbl_stream_qual = QLabel()
        self.lbl_stream_qual.setObjectName("FormLabel")
        self.cmb_stream_qual = QComboBox()
        qual_group.addWidget(self.lbl_stream_qual)
        qual_group.addWidget(self.cmb_stream_qual)
        root.addLayout(qual_group)

        # OBS Port & Password
        obs_row = QHBoxLayout()
        obs_row.setSpacing(12)

        port_col = QVBoxLayout()
        port_col.setSpacing(5)
        self.lbl_obs_port = QLabel()
        self.lbl_obs_port.setObjectName("FormLabel")
        self.spn_obs_port = QSpinBox()
        self.spn_obs_port.setRange(1, 65535)
        self.spn_obs_port.setValue(settings.obs_port)
        self.spn_obs_port.setFixedWidth(125)
        port_col.addWidget(self.lbl_obs_port)
        port_col.addWidget(self.spn_obs_port)

        pwd_col = QVBoxLayout()
        pwd_col.setSpacing(5)
        self.lbl_obs_pwd = QLabel()
        self.lbl_obs_pwd.setObjectName("FormLabel")
        self.inp_obs_pwd = QLineEdit(settings.obs_password)
        self.inp_obs_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        pwd_col.addWidget(self.lbl_obs_pwd)
        pwd_col.addWidget(self.inp_obs_pwd)

        obs_row.addLayout(port_col)
        obs_row.addLayout(pwd_col, 1)
        root.addLayout(obs_row)

        # Browser Auto-Scanned Dropdown + Refresh + Custom Browse
        br_group = QVBoxLayout()
        br_group.setSpacing(5)
        self.lbl_browser = QLabel()
        self.lbl_browser.setObjectName("FormLabel")
        br_row = QHBoxLayout()
        br_row.setSpacing(8)
        self.cmb_browser = QComboBox()
        self.btn_refresh_browser = VectorIconButton("refresh", size=35, framed=True)
        self.btn_refresh_browser.clicked.connect(self._rescan_browsers)
        self.btn_browse_browser = QPushButton()
        self.btn_browse_browser.setObjectName("PillBtn")
        self.btn_browse_browser.setFixedHeight(35)
        self.btn_browse_browser.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_browse_browser.clicked.connect(self._pick_custom_browser)
        br_row.addWidget(self.cmb_browser, 1)
        br_row.addWidget(self.btn_refresh_browser)
        br_row.addWidget(self.btn_browse_browser)
        br_group.addWidget(self.lbl_browser)
        br_group.addLayout(br_row)
        root.addLayout(br_group)

        root.addSpacing(4)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton()
        self.btn_cancel.setObjectName("PillBtn")
        self.btn_cancel.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_cancel.setMinimumWidth(76)
        self.btn_cancel.clicked.connect(self._on_cancel)

        self.btn_save = QPushButton()
        self.btn_save.setObjectName("PrimaryCoralBtn")
        self.btn_save.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_save.setMinimumWidth(84)
        self.btn_save.clicked.connect(self._apply_and_accept)

        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_save)
        root.addLayout(btn_row)

        i18n.language_changed.connect(self._on_lang_changed)
        theme_mgr.theme_changed.connect(self._sync_titlebar)
        self.retranslate()
        self._populate_browser_combo(settings.browser_path)

    def _on_lang_changed(self, _lang: str) -> None:
        cur_path = str(self.cmb_browser.currentData() or self._settings.browser_path)
        self.retranslate()
        self._populate_browser_combo(cur_path)

    def _sync_titlebar(self, *_args) -> None:
        if self.isVisible():
            apply_windows_titlebar_theme(int(self.winId()))

    def _on_external_mode_changed(self, mode: str) -> None:
        self.theme_picker.set_value(mode, emit_signal=False)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_windows_titlebar_theme(int(self.winId()))

    def _populate_browser_combo(self, selected_path: str) -> None:
        self.cmb_browser.clear()
        sel_clean = (selected_path or "").strip()
        sel_lower = sel_clean.lower()
        matched_idx = -1

        for entry in self._browsers:
            tag = f"[{i18n.t('browser_default_tag')}] " if entry.is_default else ""
            label = f"{tag}{entry.name} ({entry.exe_name})"
            self.cmb_browser.addItem(label, entry.path)
            if sel_lower and entry.path.lower() == sel_lower:
                matched_idx = self.cmb_browser.count() - 1

        if sel_clean and matched_idx < 0:
            p = Path(sel_clean)
            self.cmb_browser.addItem(f"{p.stem} ({p.name})", sel_clean)
            matched_idx = self.cmb_browser.count() - 1

        if matched_idx >= 0:
            self.cmb_browser.setCurrentIndex(matched_idx)
        elif self.cmb_browser.count() > 0:
            self.cmb_browser.setCurrentIndex(0)

    def _rescan_browsers(self) -> None:
        cur_sel = str(self.cmb_browser.currentData() or "")
        if self._on_rescan_browsers is not None:
            self._browsers = list(self._on_rescan_browsers())
        self._populate_browser_combo(cur_sel)

    def _pick_custom_browser(self) -> None:
        cur_sel = str(self.cmb_browser.currentData() or "")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            i18n.t("field_browser_path"),
            cur_sel,
            "Executable (*.exe);;All Files (*)",
        )
        if chosen:
            resolved = str(Path(chosen).resolve())
            self._populate_browser_combo(resolved)

    def retranslate(self) -> None:
        title = i18n.t("settings")
        self.setWindowTitle(title)
        self.lbl_title.setText(title)
        self.lbl_theme.setText(i18n.t("field_theme"))
        self.lbl_save_dir.setText(i18n.t("field_save_dir"))
        self.lbl_proxy.setText(i18n.t("field_proxy"))
        self.inp_proxy.setPlaceholderText(i18n.t("placeholder_proxy"))
        self.lbl_tt_cookie.setText(i18n.t("field_tiktok_cookie"))
        self.inp_tt_cookie.setPlaceholderText(i18n.t("placeholder_tiktok_cookie"))
        self.btn_cookie_help.setToolTip(i18n.t("cookie_help_body"))
        self.lbl_stream_qual.setText(i18n.t("field_stream_quality"))

        cur_qual = str(self.cmb_stream_qual.currentData() or self._settings.stream_quality or "origin")
        self.cmb_stream_qual.blockSignals(True)
        self.cmb_stream_qual.clear()
        self.cmb_stream_qual.addItem(i18n.t("quality_origin"), "origin")
        self.cmb_stream_qual.addItem(i18n.t("quality_hd"), "hd")
        self.cmb_stream_qual.addItem(i18n.t("quality_sd"), "sd")
        q_idx = self.cmb_stream_qual.findData(cur_qual)
        self.cmb_stream_qual.setCurrentIndex(q_idx if q_idx >= 0 else 0)
        self.cmb_stream_qual.blockSignals(False)
        self.lbl_obs_port.setText(i18n.t("field_obs_port"))
        self.lbl_obs_pwd.setText(i18n.t("field_obs_password"))
        self.lbl_browser.setText(i18n.t("field_browser_path"))
        self.lbl_grace.setText(i18n.t("field_grace_seconds"))
        self.btn_browse_dir.setText(i18n.t("btn_browse"))
        self.btn_browse_browser.setText(i18n.t("btn_browse"))
        self.btn_cancel.setText(i18n.t("btn_cancel"))
        self.btn_save.setText(i18n.t("btn_save"))

    def _show_cookie_help(self) -> None:
        dlg = AlertDialog(
            i18n.t("cookie_help_title"),
            i18n.t("cookie_help_body"),
            self,
        )
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _preview_mini_toggle(self, checked: bool) -> None:
        if self._on_mini_toggle is not None:
            self._on_mini_toggle(checked)

    def _pick_save_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, i18n.t("field_save_dir"), self.inp_save_dir.text()
        )
        if chosen:
            self.inp_save_dir.setText(str(Path(chosen).resolve()))

    def _on_cancel(self) -> None:
        self.reject()

    def reject(self) -> None:
        if not getattr(self, "_reverted_preview", False):
            self._reverted_preview = True
            theme_mgr.set_mode(self._initial_theme_mode)
            if self._on_mini_toggle is not None:
                self._on_mini_toggle(self._initial_mini_enabled)
        super().reject()

    def done(self, r: int) -> None:
        for sig, slot in (
            (i18n.language_changed, self._on_lang_changed),
            (theme_mgr.theme_changed, self._sync_titlebar),
            (theme_mgr.mode_changed, self._on_external_mode_changed),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        super().done(r)

    def _apply_and_accept(self) -> None:
        self._settings.theme_mode = self.theme_picker.value
        self._settings.mini_window_enabled = self.tgl_mini.switch.isChecked()
        self._settings.save_dir = (
            self.inp_save_dir.text().strip() or self._settings.save_dir
        )
        self._settings.proxy_url = self.inp_proxy.text().strip()
        self._settings.tiktok_cookie = self.inp_tt_cookie.text().strip()
        self._settings.stream_quality = str(self.cmb_stream_qual.currentData() or "origin")
        self._settings.obs_port = self.spn_obs_port.value()
        self._settings.obs_password = self.inp_obs_pwd.text()
        chosen_br = str(self.cmb_browser.currentData() or "").strip()
        if chosen_br:
            self._settings.browser_path = chosen_br
        self._settings.grace_seconds = self.spn_grace.value()
        self.accept()
