"""Data models, Windows backslash path normalizers, Explorer launchers & sort helpers for Otoshiori."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
import time


MODE_KEYS = ("mode_obs", "mode_local_m4a", "mode_local_mp3", "mode_local_mp4")
STATUS_KEYS = (
    "status_offline",
    "status_live",
    "status_away",
    "status_preparing",
    "status_recording",
)
SORT_MODES = ("status", "added")

STATUS_PRIORITY = {
    "status_recording": 0,
    "status_preparing": 0,
    "status_live": 1,
    "status_away": 2,
    "status_offline": 3,
}

if getattr(sys, "frozen", False):
    APP_ROOT = Path(sys.executable).resolve().parent
else:
    APP_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = APP_ROOT / "data"
AVATAR_CACHE_DIR = APP_ROOT / "cache" / "avatars"
TEMP_SEGMENTS_DIR = APP_ROOT / "cache" / "segments"
LOCAL_BIN_DIR = APP_ROOT / "bin"

AVATAR_PALETTE = (
    "#5A6B5E",  # Muted sage
    "#7A6356",  # Warm clay
    "#686373",  # Ash lavender
    "#756B52",  # Dry ochre
    "#586970",  # Mist slate
    "#785B5B",  # Dusty rosewood
)

_HANDLE_URL_RE = re.compile(r"tiktok\.com/@([A-Za-z0-9._-]+)", re.IGNORECASE)
_ILLEGAL_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def norm_abs_win_path(raw_path: str | Path, base_dir: str | Path | None = None) -> str:
    """
    Convert any non-empty path into a normalized standard Windows backslash absolute path:
    `os.path.abspath(os.path.normpath(p))`.
    If `raw_path` is relative, resolves against `base_dir` (if provided) or `APP_ROOT`, never CWD '.'.
    Returns `""` if `raw_path` is empty/whitespace.
    """
    if raw_path is None:
        return ""
    s = str(raw_path).strip().strip('"').strip("'")
    if not s or s == ".":
        return ""
    s = os.path.expanduser(s)
    if not os.path.isabs(s):
        anchor = str(base_dir).strip() if base_dir else ""
        if anchor and os.path.isabs(anchor):
            s = os.path.join(anchor, s)
        else:
            s = os.path.join(str(APP_ROOT), s)
    return os.path.abspath(os.path.normpath(s))


def normalize_mode_key(raw_mode: str) -> str:
    """Normalize legacy 'mode_obs_mp3' / 'mode_obs_mp4' / 'OBS' into canonical mode keys."""
    s = (raw_mode or "").strip().lower()
    if s in ("mode_obs", "mode_obs_mp3", "mode_obs_mp4", "obs", "obs mp3", "obs mp4"):
        return "mode_obs"
    if s in ("mode_local_mp4", "local_mp4"):
        return "mode_local_mp4"
    if s in ("mode_local_m4a", "local_m4a", "m4a"):
        return "mode_local_m4a"
    return "mode_local_mp3"


def sanitize_streamer_folder_name(raw_name: str, fallback_username: str = "") -> str:
    """
    Sanitize streamer name for Windows directory creation:
    strip illegal chars (\\ / : * ? \" < > |), strip leading/trailing whitespace & trailing dots.
    """
    candidate = _ILLEGAL_WIN_CHARS_RE.sub("_", (raw_name or "").strip()).strip(" .")
    if not candidate and fallback_username:
        candidate = _ILLEGAL_WIN_CHARS_RE.sub(
            "_", fallback_username.lstrip("@").strip()
        ).strip(" .")
    if not candidate:
        candidate = "TikTok_Streamer"
    if candidate.upper() in _WIN_RESERVED_NAMES:
        candidate = f"_{candidate}"
    return candidate


def resolve_configured_root_dir(raw_dir: str) -> Path:
    """Resolve non-empty configured recording root directory safely (never falls back to CWD '.' or Documents)."""
    abs_s = norm_abs_win_path(raw_dir)
    if abs_s:
        return Path(abs_s)
    fallback = os.path.abspath(
        os.path.normpath(os.path.join(os.path.expanduser("~"), "Music", "Otoshiori"))
    )
    return Path(fallback)


def resolve_streamer_archive_dir(
    root_dir: str | Path,
    nickname: str,
    username: str = "",
    create: bool = False,
) -> Path:
    """Resolve `<录制根目录>\\<主播名称>` as a normalized Windows backslash absolute Path."""
    base_str = norm_abs_win_path(root_dir)
    base = Path(base_str) if base_str else resolve_configured_root_dir("")
    sub_name = sanitize_streamer_folder_name(nickname, fallback_username=username)
    target = Path(os.path.abspath(os.path.normpath(os.path.join(str(base), sub_name))))
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def check_directory_writable(raw_dir: str) -> tuple[bool, Path]:
    """Pre-flight check that local save directory exists (or can be created) and is writable."""
    abs_s = norm_abs_win_path(raw_dir)
    if not abs_s:
        return False, Path("")
    try:
        target = Path(abs_s)
        target.mkdir(parents=True, exist_ok=True)
        probe_file = target / f".otoshiori_write_test_{os.getpid()}"
        probe_file.write_bytes(b"ok")
        probe_file.unlink(missing_ok=True)
        return True, target
    except Exception:
        return False, Path(abs_s)


def open_directory_in_explorer(target_dir: str | Path) -> str:
    """
    Open an exact normalized Windows backslash absolute directory in Explorer.
    Returns the exact directory string launched (never CWD '.' or Documents fallback).
    """
    abs_dir = norm_abs_win_path(target_dir)
    if not abs_dir:
        abs_dir = str(resolve_configured_root_dir(""))
    os.makedirs(abs_dir, exist_ok=True)
    if sys.platform == "win32":
        subprocess.Popen(["explorer", abs_dir])
    else:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(abs_dir))
    return abs_dir


def resolve_record_open_action(
    file_path: str,
    folder_path: str,
    nickname: str = "",
    username: str = "",
    default_root: str = "",
) -> tuple[str, str]:
    """
    Determine exact Explorer command target for a RecordingRecord:
    Returns `("select_file", abs_file_path)` when file exists, or `("open_dir", abs_dir_path)` when moved/deleted.
    Follows strict fallback chain:
      1) `os.path.abspath(os.path.normpath(file_path))` if file exists
      2) Relocated `<default_root>\\<主播名称>\\<basename>` if file was moved into streamer subfolder
      3) `os.path.dirname(abs_file_path)` if that parent directory exists
      4) Normalized `folder_path` if directory exists
      5) Streamer exclusive subfolder `<default_root>\\<主播名称>` if it exists, else `<default_root>` (created if needed)
    NEVER returns empty string, relative '.', or Windows Documents!
    """
    root_abs = str(resolve_configured_root_dir(default_root))
    abs_fp = norm_abs_win_path(file_path, base_dir=root_abs)

    # 1. Exact file exists
    if abs_fp and os.path.isfile(abs_fp):
        return "select_file", abs_fp

    # 2. Check relocated `<录制根目录>\<主播名称>\<文件名>`
    if abs_fp and (nickname or username):
        fname = os.path.basename(abs_fp)
        if fname:
            streamer_sub = str(
                resolve_streamer_archive_dir(root_abs, nickname, username, create=False)
            )
            relocated = os.path.abspath(
                os.path.normpath(os.path.join(streamer_sub, fname))
            )
            if os.path.isfile(relocated):
                return "select_file", relocated

    # 3. Parent directory of `abs_fp` if it exists
    if abs_fp:
        parent_dir = os.path.abspath(os.path.normpath(os.path.dirname(abs_fp)))
        if parent_dir and os.path.isdir(parent_dir):
            return "open_dir", parent_dir

    # 4. Normalized `folder_path` if it exists
    abs_folder = norm_abs_win_path(folder_path, base_dir=root_abs)
    if abs_folder and os.path.isdir(abs_folder):
        return "open_dir", abs_folder

    # 5. Streamer exclusive subfolder (if exists) or configured recording root
    if nickname or username:
        streamer_sub = str(
            resolve_streamer_archive_dir(root_abs, nickname, username, create=False)
        )
        if os.path.isdir(streamer_sub):
            return "open_dir", streamer_sub

    os.makedirs(root_abs, exist_ok=True)
    return "open_dir", root_abs


def open_record_location_in_explorer(
    file_path: str,
    folder_path: str,
    nickname: str = "",
    username: str = "",
    default_root: str = "",
) -> list[str]:
    """
    Execute Explorer open/select for a RecordingRecord on Windows:
    - If target file exists: `subprocess.Popen(["explorer", "/select,", abs_path])`
    - Else: `subprocess.Popen(["explorer", fallback_abs_dir])`
    Returns the exact argv list executed (useful for deterministic unit verification).
    """
    action, target = resolve_record_open_action(
        file_path=file_path,
        folder_path=folder_path,
        nickname=nickname,
        username=username,
        default_root=default_root,
    )
    if sys.platform == "win32":
        if action == "select_file":
            # Use quotes around path so filenames containing commas are not split by explorer.exe
            if "," in target:
                try:
                    import ctypes
                    shell32 = ctypes.WinDLL("shell32")
                    ole32 = ctypes.WinDLL("ole32")
                    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
                    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
                    shell32.SHOpenFolderAndSelectItems.argtypes = [
                        ctypes.c_void_p,
                        ctypes.c_uint,
                        ctypes.c_void_p,
                        ctypes.c_ulong,
                    ]
                    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
                    shell32.ILFree.argtypes = [ctypes.c_void_p]
                    pidl = shell32.ILCreateFromPathW(target)
                    if pidl:
                        try:
                            ole32.CoInitialize(None)
                            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                            if hr == 0:
                                return ["SHOpenFolderAndSelectItems", target]
                        finally:
                            shell32.ILFree(pidl)
                except Exception:
                    pass
            argv = ["explorer", "/select,", target]
        else:
            argv = ["explorer", target]
        subprocess.Popen(argv)
        return argv

    open_directory_in_explorer(
        os.path.dirname(target) if action == "select_file" else target
    )
    return [action, target]


def open_record_media_file(
    file_path: str,
    folder_path: str,
    nickname: str = "",
    username: str = "",
    default_root: str = "",
) -> str:
    """Double-click / '打开文件' handler: open media file directly if present, else open folder."""
    action, target = resolve_record_open_action(
        file_path=file_path,
        folder_path=folder_path,
        nickname=nickname,
        username=username,
        default_root=default_root,
    )
    if action == "select_file" and os.path.isfile(target):
        if sys.platform == "win32":
            os.startfile(target)
        else:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            QDesktopServices.openUrl(QUrl.fromLocalFile(target))
        return target

    open_directory_in_explorer(target)
    return target


def extract_tiktok_username(raw: str) -> str:
    """Extract clean TikTok uniqueId from '@user', 'user', or full TikTok profile/live URL."""
    s = (raw or "").replace("＠", "@").strip()
    if not s:
        return ""
    m = _HANDLE_URL_RE.search(s)
    if m:
        return m.group(1).strip()
    s = s.split("?", 1)[0].split("#", 1)[0].strip("/")
    if "/" in s:
        for part in reversed(s.split("/")):
            if part.startswith("@") and len(part) > 1:
                return part.lstrip("@").strip()
        s = s.split("/")[0]
    return s.lstrip("@").strip()


def format_duration_hms(seconds: int) -> str:
    hrs, rem = divmod(max(0, int(seconds)), 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def format_live_timestamp_mdhm(unix_ts: int, lang: str = "zh") -> str:
    """Format Unix timestamp as `XX月XX日XX时XX分` (zh) or `XX月XX日XX時XX分` (ja)."""
    if not unix_ts or unix_ts <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(int(unix_ts))
        if lang == "ja":
            return f"{dt.month:02d}月{dt.day:02d}日{dt.hour:02d}時{dt.minute:02d}分"
        return f"{dt.month:02d}月{dt.day:02d}日{dt.hour:02d}时{dt.minute:02d}分"
    except Exception:
        return ""


@dataclass
class LiveSessionRecord:
    """Single historical or ongoing TikTok live session (start_time -> finish_time)."""

    room_id: str
    username: str
    start_time: int = 0
    finish_time: int = 0
    title: str = ""
    updated_at: float = field(default_factory=time.time)

    @property
    def duration_seconds(self) -> int:
        if self.start_time > 0 and self.finish_time > self.start_time:
            return int(self.finish_time - self.start_time)
        return 0


@dataclass
class Streamer:
    id: str
    username: str                 # clean uniqueId without '@'
    nickname: str
    status: str = "status_offline"
    mode: str = "mode_local_mp3"  # "mode_obs" | "mode_local_mp3" | "mode_local_mp4"
    obs_profile: str = ""
    group_name: str = ""
    custom_save_dir: str = ""
    monitor_enabled: bool = True
    auto_record: bool = False
    is_pinned: bool = False
    nickname_custom: bool = False
    avatar_color: str = "#5A6B5E"
    avatar_path: str = ""
    created_at: float = field(default_factory=time.time)
    room_title: str = ""
    room_id: str = ""
    live_create_time: int = 0
    live_clock_offset: int = 0
    live_detected_mono: float | None = None
    last_room_id: str = ""
    last_start_time: int = 0
    last_finish_time: int = 0
    pre_prepare_status: str = "status_offline"
    elapsed_base: int = 0
    recording_started_at: float | None = None

    def __post_init__(self) -> None:
        self.mode = normalize_mode_key(self.mode)
        if (
            self.status in ("status_live", "status_away", "status_preparing", "status_recording")
            and self.live_detected_mono is None
        ):
            self.live_detected_mono = time.monotonic()

    @property
    def display_handle(self) -> str:
        clean = self.username.lstrip("@").strip()
        return f"@{clean}"

    @property
    def initial(self) -> str:
        text = (self.nickname or self.username.lstrip("@")).strip()
        return text[0].upper() if text else "♪"

    @property
    def live_page_url(self) -> str:
        return f"https://www.tiktok.com/@{self.username.lstrip('@')}/live"

    @property
    def current_elapsed_seconds(self) -> int:
        total = self.elapsed_base
        if self.status == "status_recording" and self.recording_started_at is not None:
            total += int(max(0.0, time.monotonic() - self.recording_started_at))
        return max(0, total)

    @property
    def live_stream_elapsed_seconds(self) -> int | None:
        if self.status == "status_offline":
            return None
        if self.live_create_time > 0:
            now_ref = int(time.time()) - int(self.live_clock_offset)
            diff = now_ref - int(self.live_create_time)
            if 0 <= diff <= 7 * 86400:
                return diff
            if -300 <= diff < 0:
                return 0
        if self.live_detected_mono is None:
            self.live_detected_mono = time.monotonic()
        return max(0, int(time.monotonic() - self.live_detected_mono))

    @property
    def formatted_live_elapsed(self) -> str:
        secs = self.live_stream_elapsed_seconds
        return format_duration_hms(secs) if secs is not None else ""

    def start_recording_clock(self, initial_seconds: int = 0) -> None:
        self.elapsed_base = initial_seconds
        self.recording_started_at = time.monotonic()

    def stop_recording_clock(self) -> int:
        final_secs = self.current_elapsed_seconds
        self.elapsed_base = 0
        self.recording_started_at = None
        return final_secs

    @property
    def formatted_timer(self) -> str:
        return format_duration_hms(self.current_elapsed_seconds)


def sort_streamers(streamers: list[Streamer], sort_mode: str = "status") -> list[Streamer]:
    if sort_mode == "added":
        return sorted(
            streamers,
            key=lambda s: (0 if s.is_pinned else 1, -s.created_at),
        )
    return sorted(
        streamers,
        key=lambda s: (
            0 if s.is_pinned else 1,
            STATUS_PRIORITY.get(s.status, 9),
            -s.created_at,
        ),
    )


def sort_streamers_for_view(
    streamers: list[Streamer],
    sort_mode: str = "status",
    active_group: str = "",
) -> list[Streamer]:
    """
    Separate backend sorting logic for 'All' view vs specific Group views:
    - 'All' view (`active_group == ''`): honors the user's `sort_mode` ('status' | 'added').
    - Group view (`active_group != ''`): independent of the All-view sort toggle;
      always orders cleanly by pin -> live status -> added time.
    """
    if active_group:
        return sorted(
            streamers,
            key=lambda s: (
                0 if s.is_pinned else 1,
                STATUS_PRIORITY.get(s.status, 9),
                -s.created_at,
            ),
        )
    return sort_streamers(streamers, sort_mode)


@dataclass
class RecordingRecord:
    id: str
    nickname: str
    username: str
    engine: str            # "LOCAL" | "OBS"
    file_format: str       # "MP3" | "MP4" | "MKV" | ...
    mode: str
    started_at: str
    ended_at: str
    duration: str
    file_path: str
    folder_path: str
    avatar_color: str = "#5A6B5E"
    avatar_path: str = ""
    obs_profile: str = ""

    def __post_init__(self) -> None:
        if self.file_path:
            self.file_path = norm_abs_win_path(self.file_path)
        if self.folder_path:
            self.folder_path = norm_abs_win_path(self.folder_path)
        elif self.file_path:
            self.folder_path = os.path.abspath(
                os.path.normpath(os.path.dirname(self.file_path))
            )

    @property
    def initial(self) -> str:
        text = (self.nickname or self.username.lstrip("@")).strip()
        return text[0].upper() if text else "♪"

    @property
    def time_span_text(self) -> str:
        if len(self.started_at) >= 16 and len(self.ended_at) >= 16:
            return f"{self.started_at[:16]} – {self.ended_at[11:16]}"
        return self.ended_at or self.started_at


@dataclass
class AppSettings:
    save_dir: str = field(
        default_factory=lambda: os.path.abspath(
            os.path.normpath(
                os.path.join(os.path.expanduser("~"), "Music", "Otoshiori")
            )
        )
    )
    proxy_url: str = ""
    tiktok_cookie: str = ""
    obs_port: int = 4455
    obs_password: str = ""
    browser_path: str = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    grace_seconds: int = 45
    obs_connected: bool = False
    theme_mode: str = "dark"
    language: str = "zh"
    sort_mode: str = "status"
    active_group: str = ""
    mini_window_enabled: bool = False
    watch_streamer_id: str = ""
    obs_profiles_cache: list[str] = field(default_factory=list)
    obs_current_profile: str = ""
    stream_protocol: str = "flv"   # "flv" (most compatible, clean segment reconnect) | "hls"
    stream_quality: str = "origin" # "origin" | "hd" | "sd"
