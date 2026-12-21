"""Minimalist bilingual (Simplified Chinese / Japanese) real-time i18n manager."""

from PySide6.QtCore import QObject, Signal


TRANSLATIONS: dict[str, dict[str, str]] = {
    "zh": {
        "app_title": "音栞 · Otoshiori",
        "nav_monitor": "监控列表",
        "nav_history": "录制记录",
        # Connectivity & Speed micro-badges
        "obs_connected": "OBS 已连接",
        "obs_disconnected": "OBS 未连接",
        "tt_connected": "TikTok 已连接",
        "tt_checking": "TikTok 检测中",
        "tt_error": "TikTok 异常",
        # Top bar, groups bar, sort bar & dialogs
        "mini_window": "悬浮窗",
        "mini_close": "关闭悬浮窗",
        "float_title": "音栞",
        "float_live_count": "{count} 直播中",
        "float_idle": "暂无主播直播",
        "float_tip_start_rec": "开始录制",
        "float_tip_stop_rec": "停止录制",
        "group_all": "全部",
        "group_none": "未分组",
        "group_new": "新建分组",
        "group_rename": "重命名分组",
        "group_delete": "删除分组",
        "group_set": "设置分组",
        "group_name_placeholder": "分组名称",
        "sort_status": "状态优先",
        "sort_added": "添加时间",
        "add_streamer": "+ 添加主播",
        "edit_streamer": "编辑主播",
        "new_streamer": "添加主播",
        "settings": "设置",
        # Theme modes
        "field_theme": "外观模式",
        "theme_dark": "深色",
        "theme_light": "浅色",
        "theme_system": "跟随系统",
        # Streamer statuses & live elapsed duration
        "status_offline": "未开播",
        "status_live": "直播中",
        "status_live_elapsed": "已播 {time}",
        "status_away": "暂离中",
        "status_preparing": "准备中...",
        "status_recording": "录制中",
        "last_offline_inline": "上一次下播时间为{time}",
        "live_history_title": "近期开播记录",
        "live_history_loading": "正在实时查询...",
        "live_history_empty": "暂无开播记录",
        "live_history_start": "开播",
        "live_history_end": "下播",
        "live_history_ongoing": "直播中",
        "live_history_tip": "查看近期开播时间",
        "live_history_fetch_failed": "实时查询受限，以下为已保存记录",
        "btn_start_rec": "开始录制",
        "btn_preparing_rec": "准备中...",
        "btn_stop_rec": "停止录制",
        # Streamer controls & simplified 3 modes
        "monitor": "监控",
        "auto_record": "自动录制",
        "mode_obs": "OBS",
        "mode_local_mp3": "本地 MP3",
        "mode_local_mp4": "本地 MP4",
        # Legacy mode keys compatibility
        "mode_obs_mp3": "OBS · MP3",
        "mode_obs_mp4": "OBS · MP4",
        "obs_profile_label": "OBS 配置",
        "obs_profile_placeholder": "未获取配置",
        "obs_profile_current": "当前激活",
        "btn_refresh": "刷新",
        # Context menu
        "action_open_live": "打开直播间",
        "action_open_dir": "打开录制目录",
        "action_pin": "置顶",
        "action_unpin": "取消置顶",
        "action_refresh": "立即检测",
        "action_start_rec": "手动录制",
        "action_stop_rec": "停止录制",
        "action_edit": "编辑",
        "action_delete": "删除",
        # Add / Edit dialog
        "field_username": "TikTok 账号",
        "field_nickname": "备注昵称",
        "field_group": "所属分组",
        "field_default_mode": "录制模式",
        "field_obs_profile": "OBS 配置文件",
        "placeholder_username": "@username / 主页链接",
        "placeholder_nickname": "留空自动抓取",
        # History view & non-blocking deletion
        "open_file": "打开文件",
        "open_folder": "打开目录",
        "history_delete_title": "删除录制记录",
        "history_delete_msg": "确认删除「{name}」的该条录制记录？",
        "history_delete_also_file": "同时删除本地录制文件",
        "empty_streamers": "暂无监控主播",
        "empty_history": "暂无录制记录",
        # Settings dialog & browser scanner
        "field_save_dir": "保存目录",
        "field_proxy": "代理地址",
        "placeholder_proxy": "自动 (跟随系统代理)",
        "field_obs_port": "OBS 端口",
        "field_obs_password": "OBS 密码",
        "field_browser_path": "浏览器",
        "browser_default_tag": "默认",
        "browser_custom": "自定义...",
        "field_grace_seconds": "下播宽限 (秒)",
        "btn_browse": "浏览",
        "btn_cancel": "取消",
        "btn_save": "保存",
        "btn_confirm": "确定",
        "btn_continue_anyway": "仍然启动",
        # Health check, 403 page guard, 15s silence circuit-breaker & Anti-fake recording alerts
        "alert_title": "录制异常提醒",
        "alert_warn_title": "浏览器源匹配提醒",
        "err_manual_not_live": "主播当前未开播，无法录制",
        "err_ffmpeg_missing": "未检测到本地 FFmpeg，请将 ffmpeg.exe 放入程序 bin 目录或加入系统环境变量 PATH。",
        "err_local_stream_url_failed": "无法获取当前直播流地址，请检查网络/代理设置或稍后重试。{detail}",
        "err_ffmpeg_exit_nonzero": "本地 FFmpeg 进程异常退出（退出码 {code}）：\n{stderr}",
        "err_save_dir_invalid": "本地保存目录无效或无写入权限：\n{path}",
        "err_obs_disconnected": "无法连接 OBS WebSocket（端口 {port}），请确认 OBS 已启动并开启 WebSocket 服务。",
        "err_obs_profile_missing": "OBS 中不存在目标配置文件「{profile}」，请刷新并重新选择。",
        "err_obs_busy_conflict": "OBS 当前正在录制其他任务，已中止启动以避免覆盖现有录制。",
        "err_obs_fake_start": "已向 OBS 发送录制指令，但 OBS 未能成功启动录制（可能由于输出路径无效、编码器错误或磁盘已满）。已中止计时并重置状态。",
        "err_browser_page_403": "直播间网页打开失败（访问被拒绝 HTTP 403 或页面异常），已中止录制，请检查网络或浏览器登录状态",
        "err_obs_silence_15s": "未检测到直播间有效声音或画面，已自动停止录制",
        "warn_obs_exe_mismatch": "检测到当前 OBS 场景采集的进程为「{obs_exe}」，与音栞所选浏览器「{app_exe}」不一致，可能导致录制无声或黑屏。",
        # Tray & Notification
        "tray_show": "显示主窗口",
        "tray_quit": "退出",
        "notify_live_title": "{name} 直播中",
        "notify_live_default_body": "TikTok LIVE",
        "notify_obs_busy": "OBS 通道占用，未自动开启录制",
        "notify_obs_offline": "OBS 未连接，未自动开启录制",
    },
    "ja": {
        "app_title": "音栞 · Otoshiori",
        "nav_monitor": "監視リスト",
        "nav_history": "録画履歴",
        # Connectivity & Speed micro-badges
        "obs_connected": "OBS 接続済",
        "obs_disconnected": "OBS 未接続",
        "tt_connected": "TikTok 接続済",
        "tt_checking": "TikTok 確認中",
        "tt_error": "TikTok 異常",
        # Top bar, groups bar, sort bar & dialogs
        "mini_window": "ミニ窓",
        "mini_close": "ミニ窓を閉じる",
        "float_title": "音栞",
        "float_live_count": "{count} 配信中",
        "float_idle": "現在配信中の枠はありません",
        "float_tip_start_rec": "録画開始",
        "float_tip_stop_rec": "録画停止",
        "group_all": "すべて",
        "group_none": "未分類",
        "group_new": "グループ追加",
        "group_rename": "名前変更",
        "group_delete": "グループ削除",
        "group_set": "グループ設定",
        "group_name_placeholder": "グループ名",
        "sort_status": "状態順",
        "sort_added": "追加順",
        "add_streamer": "+ 配信者追加",
        "edit_streamer": "配信者編集",
        "new_streamer": "配信者追加",
        "settings": "設定",
        # Theme modes
        "field_theme": "外観モード",
        "theme_dark": "ダーク",
        "theme_light": "ライト",
        "theme_system": "システム",
        # Streamer statuses & live elapsed duration
        "status_offline": "オフライン",
        "status_live": "配信中",
        "status_live_elapsed": "配信中 {time}",
        "status_away": "一時離席",
        "status_preparing": "準備中...",
        "status_recording": "録画中",
        "last_offline_inline": "前回終了 {time}",
        "live_history_title": "最近の配信履歴",
        "live_history_loading": "リアルタイム取得中...",
        "live_history_empty": "配信履歴はまだありません",
        "live_history_start": "開始",
        "live_history_end": "終了",
        "live_history_ongoing": "配信中",
        "live_history_tip": "最近の配信日時を表示",
        "live_history_fetch_failed": "取得制限中（保存済み履歴を表示）",
        "btn_start_rec": "録画開始",
        "btn_preparing_rec": "準備中...",
        "btn_stop_rec": "録画停止",
        # Streamer controls & simplified 3 modes
        "monitor": "監視",
        "auto_record": "自動録画",
        "mode_obs": "OBS",
        "mode_local_mp3": "ローカル MP3",
        "mode_local_mp4": "ローカル MP4",
        # Legacy mode keys compatibility
        "mode_obs_mp3": "OBS · MP3",
        "mode_obs_mp4": "OBS · MP4",
        "obs_profile_label": "OBS プロファイル",
        "obs_profile_placeholder": "プロファイル未取得",
        "obs_profile_current": "現在有効",
        "btn_refresh": "更新",
        # Context menu
        "action_open_live": "配信ページを開く",
        "action_open_dir": "保存先を開く",
        "action_pin": "ピン留め",
        "action_unpin": "ピン解除",
        "action_refresh": "今すぐ確認",
        "action_start_rec": "手動録画",
        "action_stop_rec": "録画停止",
        "action_edit": "編集",
        "action_delete": "削除",
        # Add / Edit dialog
        "field_username": "TikTok ID",
        "field_nickname": "ニックネーム",
        "field_group": "グループ",
        "field_default_mode": "録画モード",
        "field_obs_profile": "OBS プロファイル",
        "placeholder_username": "@username / URL",
        "placeholder_nickname": "空欄で自動取得",
        # History view & non-blocking deletion
        "open_file": "ファイルを開く",
        "open_folder": "フォルダ",
        "history_delete_title": "録画履歴の削除",
        "history_delete_msg": "「{name}」の録画履歴を削除しますか？",
        "history_delete_also_file": "ローカルの録画ファイルも同時に削除する",
        "empty_streamers": "監視中の配信者はいません",
        "empty_history": "録画履歴はありません",
        # Settings dialog & browser scanner
        "field_save_dir": "保存先",
        "field_proxy": "プロキシ",
        "placeholder_proxy": "自動 (システム設定)",
        "field_obs_port": "OBS ポート",
        "field_obs_password": "OBS パスワード",
        "field_browser_path": "ブラウザ",
        "browser_default_tag": "既定",
        "browser_custom": "カスタム...",
        "field_grace_seconds": "終了猶予 (秒)",
        "btn_browse": "参照",
        "btn_cancel": "キャンセル",
        "btn_save": "保存",
        "btn_confirm": "OK",
        "btn_continue_anyway": "そのまま開始",
        # Health check, 403 page guard, 15s silence circuit-breaker & Anti-fake recording alerts
        "alert_title": "録画エラー通知",
        "alert_warn_title": "ブラウザソース不一致の警告",
        "err_manual_not_live": "現在配信していないため、録画できません",
        "err_ffmpeg_missing": "ローカル FFmpeg が見つかりません。bin フォルダに配置するかシステム PATH に追加してください。",
        "err_local_stream_url_failed": "ライブ配信ストリーム URL を取得できませんでした。通信やプロキシ設定を確認してください。{detail}",
        "err_ffmpeg_exit_nonzero": "ローカル FFmpeg が異常終了しました（終了コード {code}）：\n{stderr}",
        "err_save_dir_invalid": "保存先フォルダが無効、または書き込み権限がありません：\n{path}",
        "err_obs_disconnected": "OBS WebSocket（ポート {port}）に接続できません。OBS の起動と WebSocket 設定を確認してください。",
        "err_obs_profile_missing": "OBS に対象プロファイル「{profile}」が存在しません。更新して再選択してください。",
        "err_obs_busy_conflict": "OBS は現在別の録画を実行中です。上書き防止のため開始を中止しました。",
        "err_obs_fake_start": "OBS に録画開始を送信しましたが、録画が開始されませんでした（保存先無効・エンコーダエラー等）。タイマーを停止し状態をリセットしました。",
        "err_browser_page_403": "ライブ配信ページの読み込みに失敗しました（HTTP 403 またはアクセス拒否）。録画を中止しました。",
        "err_obs_silence_15s": "ライブ配信の有効な音声または映像が検出されなかったため、録画を自動停止しました。",
        "warn_obs_exe_mismatch": "現在の OBS シーンのキャプチャ対象「{obs_exe}」が、選択中のブラウザ「{app_exe}」と一致していません。無音や黒画面になる可能性があります。",
        # Tray & Notification
        "tray_show": "ウィンドウ表示",
        "tray_quit": "終了",
        "notify_live_title": "{name} 配信中",
        "notify_live_default_body": "TikTok LIVE",
        "notify_obs_busy": "OBS 使用中のため自動録画スキップ",
        "notify_obs_offline": "OBS 未接続のため自動録画不可",
    },
}


class I18nManager(QObject):
    """Reactive language state emitting `language_changed` on switch."""

    language_changed = Signal(str)

    def __init__(self, initial_lang: str = "zh") -> None:
        super().__init__()
        self._lang = initial_lang if initial_lang in TRANSLATIONS else "zh"

    @property
    def lang(self) -> str:
        return self._lang

    def toggle(self) -> str:
        self._lang = "ja" if self._lang == "zh" else "zh"
        self.language_changed.emit(self._lang)
        return self._lang

    def set_lang(self, lang: str) -> None:
        if lang in TRANSLATIONS and lang != self._lang:
            self._lang = lang
            self.language_changed.emit(self._lang)

    def t(self, key: str) -> str:
        return TRANSLATIONS[self._lang].get(key, key)


i18n = I18nManager("zh")
