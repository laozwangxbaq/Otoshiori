"""Engine B: Real browser launcher, 8s HTTP-403/title guard, OBS window-list refresh & escaped window lock, 15s silence circuit-breaker."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import uuid

from .browser_scanner import _detect_default_https_exe, scan_installed_browsers
from .models import (
    AppSettings,
    RecordingRecord,
    Streamer,
    format_duration_hms,
    norm_abs_win_path,
    resolve_streamer_archive_dir,
)


WM_CLOSE = 0x0010
SW_SHOWNORMAL = 1
SW_SHOWMINNOACTIVE = 7
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

PURE_AUDIO_FORMATS = {
    "mp3",
    "aac",
    "adts",
    "flac",
    "wav",
    "ogg",
    "opus",
    "m4a",
    "alac",
}

# Strict pure-blacklist error keywords ONLY (Section I-1):
# Never require 'LIVE' or reject 'tiktok.com' / '@username' titles!
_EXPLICIT_ERROR_KEYWORDS = (
    "403 forbidden",
    "http 403",
    "error 403",
    "access denied",
    "アクセスが拒否",
    "err_",
    "无法访问",
    "页面不存在",
    "page not found",
)


# --- OBS Window Identifier Escape Helpers (Section III-2) ---

def escape_obs_window_token(raw: str) -> str:
    """
    Escape '#' and ':' per OBS Studio `window-helpers.c` (`encode_dstr`):
    '#' -> '#22' MUST run before ':' -> '#3A'.
    """
    return (raw or "").replace("#", "#22").replace(":", "#3A")


def format_obs_window_identifier(
    window_title: str, window_class: str, exe_name: str
) -> str:
    """Construct standard OBS window string `<escaped_title>:<escaped_class>:<escaped_exe>`."""
    return (
        f"{escape_obs_window_token(window_title)}:"
        f"{escape_obs_window_token(window_class)}:"
        f"{escape_obs_window_token(exe_name)}"
    )


# --- Real Browser Executable Resolver & Foreground Launcher (Section II-1) ---

def resolve_real_browser_executable(configured_browser_path: str = "") -> str:
    """
    Resolve a real desktop browser `.exe` path (e.g. `msedge.exe`, `chrome.exe`, `firefox.exe`).
    If configured path is empty/default/missing, resolves system default HTTPS browser `.exe` directly
    from Windows Registry (never using intermediate shell/launcher wrappers).
    """
    cand = (configured_browser_path or "").strip().strip('"')
    if cand and cand.lower() not in ("default", "system", "auto"):
        abs_cand = norm_abs_win_path(cand)
        if abs_cand and os.path.isfile(abs_cand) and abs_cand.lower().endswith(".exe"):
            return abs_cand

    reg_default = _detect_default_https_exe()
    if reg_default and os.path.isfile(reg_default):
        return norm_abs_win_path(reg_default)

    scanned = scan_installed_browsers()
    if scanned:
        return norm_abs_win_path(scanned[0].path)

    return ""


def open_url_in_configured_browser(
    browser_path: str, url: str, new_window: bool = True
) -> tuple[int, str]:
    """
    Launch real browser `.exe` directly in normal foreground visible mode (`--new-window <url>`),
    strictly reusing the user's normal profile/cookies (NO --incognito, --guest, --user-data-dir, or automation flags).
    Returns `(spawned_pid, real_exe_path)`.
    """
    real_exe = resolve_real_browser_executable(browser_path)
    if real_exe and os.path.isfile(real_exe):
        is_firefox = os.path.basename(real_exe).lower() == "firefox.exe"
        args = [real_exe]
        if new_window:
            args.append("-new-window" if is_firefox else "--new-window")
        args.append(url)
        proc = subprocess.Popen(args)
        return int(proc.pid), real_exe

    # Ultimate OS fallback only if no .exe found anywhere
    import webbrowser

    webbrowser.open(url, new=1)
    return 0, ""


# --- Win32 Window Inspection & Title Authenticity Verification (Section II-2) ---

def get_pid_exe_path(pid: int) -> str:
    """Return full executable path for `pid` via Win32 `QueryFullProcessImageNameW`."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    h_proc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        return ""
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if k32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_len)):
            return buf.value
        return ""
    except Exception:
        return ""
    finally:
        k32.CloseHandle(h_proc)


def get_hwnd_pid(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 0
    pid = wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(
        wintypes.HWND(hwnd), ctypes.byref(pid)
    )
    return int(pid.value)


def get_hwnd_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 2)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 2)
    return buf.value


def get_hwnd_class_name(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    ctypes.windll.user32.GetClassNameW(wintypes.HWND(hwnd), buf, 128)
    return buf.value


@dataclass
class BrowserWindowInfo:
    hwnd: int
    pid: int
    title: str
    class_name: str
    exe_name: str


def enumerate_visible_browser_windows(
    target_exe_name: str = "",
) -> dict[int, BrowserWindowInfo]:
    """
    Enumerate visible (`IsWindowVisible`), non-empty-title top-level windows belonging to
    `target_exe_name` (or standard browser window classes if `target_exe_name` is empty).
    """
    if sys.platform != "win32":
        return {}
    results: dict[int, BrowserWindowInfo] = {}
    user32 = ctypes.windll.user32
    target_lower = target_exe_name.strip().lower()

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        title = get_hwnd_title(hwnd).strip()
        if not title:
            return True
        cls_name = get_hwnd_class_name(hwnd)
        pid = get_hwnd_pid(hwnd)
        exe_full = get_pid_exe_path(pid)
        exe_base = os.path.basename(exe_full).lower() if exe_full else ""

        if target_lower:
            if exe_base != target_lower:
                return True
        else:
            if cls_name not in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
                return True

        results[int(hwnd)] = BrowserWindowInfo(
            hwnd=int(hwnd),
            pid=pid,
            title=title,
            class_name=cls_name,
            exe_name=os.path.basename(exe_full) if exe_full else target_exe_name,
        )
        return True

    proc = WNDENUMPROC(_cb)
    user32.EnumWindows(proc, 0)
    return results


def is_explicit_error_window_title(
    title: str, username: str = "", nickname: str = ""
) -> bool:
    """
    Pure blacklist error detector (Section I-1):
    Returns True ONLY when `title` explicitly contains one of the real error keywords:
    `403`, `Access Denied`, `アクセスが拒否`, `ERR_`, `无法访问`, `页面不存在`, `Page Not Found`.
    Never treats missing 'LIVE', `tiktok.com`, or `@username` titles as errors!
    """
    raw = (title or "").strip()
    if not raw:
        return False

    core = raw
    for sep in (
        " - Microsoft",
        " - Google Chrome",
        " — Mozilla Firefox",
        " - Brave",
        " - Opera",
        " - Vivaldi",
    ):
        idx = core.find(sep)
        if idx > 0:
            core = core[:idx].strip()
            break

    scrubbed = core.lower()
    u_clean = username.lstrip("@").strip().lower()
    n_clean = nickname.strip().lower()
    if u_clean:
        scrubbed = scrubbed.replace(u_clean, "")
    if n_clean:
        scrubbed = scrubbed.replace(n_clean, "")

    for kw in _EXPLICIT_ERROR_KEYWORDS:
        if kw in scrubbed:
            return True
    return False


def classify_live_window_title(
    title: str, username: str = "", nickname: str = ""
) -> str:
    """
    Backwards-compatible classifier using strict pure-blacklist rule:
    Returns `"error"` ONLY on explicit blacklist match; otherwise `"valid"` (or `"loading"` if empty).
    """
    if not (title or "").strip():
        return "loading"
    if is_explicit_error_window_title(title, username, nickname):
        return "error"
    return "valid"


def minimize_hwnd_no_activate(hwnd: int) -> None:
    if sys.platform == "win32" and hwnd:
        try:
            ctypes.windll.user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOWMINNOACTIVE)
        except Exception:
            pass


def close_hwnd_gracefully(hwnd: int) -> None:
    if sys.platform == "win32" and hwnd:
        try:
            if ctypes.windll.user32.IsWindow(wintypes.HWND(hwnd)):
                ctypes.windll.user32.PostMessageW(
                    wintypes.HWND(hwnd), WM_CLOSE, 0, 0
                )
        except Exception:
            pass


# --- Per-Process & Endpoint WASAPI Audio Peak Meter (Section II-3) ---

class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        u = uuid.UUID(s)
        d4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
        return cls(u.time_low, u.time_mid, u.time_hi_version, d4)


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        try:
            vt = ctypes.cast(
                ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0],
                ctypes.POINTER(ctypes.c_void_p),
            )
            Release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vt[2])
            Release(ptr)
        except Exception:
            pass


def _com_query_interface(
    ptr: ctypes.c_void_p, iid: GUID
) -> ctypes.c_void_p:
    out = ctypes.c_void_p()
    if not ptr or not ptr.value:
        return out
    vt = ctypes.cast(
        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0],
        ctypes.POINTER(ctypes.c_void_p),
    )
    QI = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )(vt[0])
    if QI(ptr, ctypes.byref(iid), ctypes.byref(out)) == 0:
        return out
    return ctypes.c_void_p()


def read_browser_process_audio_peak(target_exe_name: str = "") -> float:
    """
    Read WASAPI audio peak amplitude [0.0, 1.0] specifically for `target_exe_name`
    (matching Chrome/Edge/Firefox audio utility subprocesses via `IAudioSessionManager2`),
    falling back to default endpoint meter only when `target_exe_name` is empty.
    """
    if sys.platform != "win32":
        return 0.0

    target_lower = (target_exe_name or "").strip().lower()
    ole32 = ctypes.windll.ole32
    hr_init = ole32.CoInitializeEx(None, 0x2)
    need_uninit = hr_init in (0, 1)

    enumerator = ctypes.c_void_p()
    device = ctypes.c_void_p()
    sess_mgr2 = ctypes.c_void_p()
    sess_enum = ctypes.c_void_p()
    dev_meter = ctypes.c_void_p()
    try:
        clsid_enum = GUID.from_str("BCDE0395-E52F-467C-8E3D-C4579291692E")
        iid_enum = GUID.from_str("A95664D2-9614-4F35-A746-DE8DB63617E6")
        iid_mgr2 = GUID.from_str("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
        iid_ctrl2 = GUID.from_str("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")
        iid_meter = GUID.from_str("C02216F6-8C67-4B5B-9D00-D008E73E0064")

        if (
            ole32.CoCreateInstance(
                ctypes.byref(clsid_enum),
                None,
                23,
                ctypes.byref(iid_enum),
                ctypes.byref(enumerator),
            )
            != 0
            or not enumerator.value
        ):
            return 0.0

        vt_enum = ctypes.cast(
            ctypes.cast(enumerator, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        GetDefaultEndpoint = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(vt_enum[4])
        if (
            GetDefaultEndpoint(enumerator, 0, 1, ctypes.byref(device)) != 0
            or not device.value
        ):
            return 0.0

        vt_dev = ctypes.cast(
            ctypes.cast(device, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        Activate = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(GUID),
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(vt_dev[3])

        # Per-process WASAPI session enumeration when `target_exe_name` is specified
        if target_lower:
            if (
                Activate(
                    device, ctypes.byref(iid_mgr2), 23, None, ctypes.byref(sess_mgr2)
                )
                == 0
                and sess_mgr2.value
            ):
                vt_mgr2 = ctypes.cast(
                    ctypes.cast(sess_mgr2, ctypes.POINTER(ctypes.c_void_p))[0],
                    ctypes.POINTER(ctypes.c_void_p),
                )
                GetSessionEnumerator = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(vt_mgr2[5])
                if (
                    GetSessionEnumerator(sess_mgr2, ctypes.byref(sess_enum)) == 0
                    and sess_enum.value
                ):
                    vt_se = ctypes.cast(
                        ctypes.cast(sess_enum, ctypes.POINTER(ctypes.c_void_p))[0],
                        ctypes.POINTER(ctypes.c_void_p),
                    )
                    GetCount = ctypes.WINFUNCTYPE(
                        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
                    )(vt_se[3])
                    GetSession = ctypes.WINFUNCTYPE(
                        ctypes.c_long,
                        ctypes.c_void_p,
                        ctypes.c_int,
                        ctypes.POINTER(ctypes.c_void_p),
                    )(vt_se[4])

                    count = ctypes.c_int(0)
                    if GetCount(sess_enum, ctypes.byref(count)) == 0:
                        max_peak = 0.0
                        for idx in range(count.value):
                            s_ctrl = ctypes.c_void_p()
                            if GetSession(sess_enum, idx, ctypes.byref(s_ctrl)) != 0 or not s_ctrl.value:
                                continue
                            s_ctrl2 = ctypes.c_void_p()
                            s_meter = ctypes.c_void_p()
                            try:
                                s_ctrl2 = _com_query_interface(s_ctrl, iid_ctrl2)
                                if not s_ctrl2.value:
                                    continue
                                vt_c2 = ctypes.cast(
                                    ctypes.cast(s_ctrl2, ctypes.POINTER(ctypes.c_void_p))[0],
                                    ctypes.POINTER(ctypes.c_void_p),
                                )
                                GetProcessId = ctypes.WINFUNCTYPE(
                                    ctypes.c_long,
                                    ctypes.c_void_p,
                                    ctypes.POINTER(wintypes.DWORD),
                                )(vt_c2[14])
                                pid = wintypes.DWORD(0)
                                if GetProcessId(s_ctrl2, ctypes.byref(pid)) != 0 or pid.value == 0:
                                    continue
                                exe_p = get_pid_exe_path(int(pid.value))
                                if not exe_p or os.path.basename(exe_p).lower() != target_lower:
                                    continue

                                s_meter = _com_query_interface(s_ctrl, iid_meter)
                                if s_meter.value:
                                    vt_m = ctypes.cast(
                                        ctypes.cast(s_meter, ctypes.POINTER(ctypes.c_void_p))[0],
                                        ctypes.POINTER(ctypes.c_void_p),
                                    )
                                    GetPeak = ctypes.WINFUNCTYPE(
                                        ctypes.c_long,
                                        ctypes.c_void_p,
                                        ctypes.POINTER(ctypes.c_float),
                                    )(vt_m[3])
                                    pv = ctypes.c_float(0.0)
                                    if GetPeak(s_meter, ctypes.byref(pv)) == 0:
                                        max_peak = max(max_peak, float(pv.value))
                            finally:
                                _com_release(s_meter)
                                _com_release(s_ctrl2)
                                _com_release(s_ctrl)
                        return max_peak

        # Endpoint-wide fallback
        if (
            Activate(device, ctypes.byref(iid_meter), 23, None, ctypes.byref(dev_meter))
            == 0
            and dev_meter.value
        ):
            vt_dm = ctypes.cast(
                ctypes.cast(dev_meter, ctypes.POINTER(ctypes.c_void_p))[0],
                ctypes.POINTER(ctypes.c_void_p),
            )
            GetPeak = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
            )(vt_dm[3])
            peak = ctypes.c_float(0.0)
            if GetPeak(dev_meter, ctypes.byref(peak)) == 0:
                return float(peak.value)
        return 0.0
    except Exception:
        return 0.0
    finally:
        for ptr in (dev_meter, sess_enum, sess_mgr2, device, enumerator):
            _com_release(ptr)
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


# --- OBS WebSocket Helpers & Window Source Synchronizer (Section III) ---

def _ensure_obs_tcp_open(host: str, port: int, timeout: float = 0.2) -> None:
    with socket.create_connection((host, int(port)), timeout=timeout):
        pass


def _default_obs_client_factory(host: str, port: int, password: str) -> Any:
    _ensure_obs_tcp_open(host, port)
    import obsws_python as obs

    return obs.ReqClient(host=host, port=port, password=password, timeout=3.5)


def _default_obs_event_factory(host: str, port: int, password: str) -> Any:
    _ensure_obs_tcp_open(host, port)
    import obsws_python as obs

    return obs.EventClient(host=host, port=port, password=password, timeout=3.5)


_UNSET = object()


def _read_profile_param_str(client: Any, category: str, name: str) -> str:
    try:
        resp = client.get_profile_parameter(category, name)
        val = getattr(resp, "parameter_value", None)
        if val is None or str(val).strip() == "":
            val = getattr(resp, "default_parameter_value", None)
        return str(val).strip() if val is not None else ""
    except Exception:
        return ""


def detect_obs_profile_output_format(client: Any) -> tuple[str, bool]:
    mode = _read_profile_param_str(client, "Output", "Mode").lower()
    fmt = ""

    if mode in ("advanced", "advout"):
        rec_type = _read_profile_param_str(client, "AdvOut", "RecType").lower()
        if rec_type == "ffmpeg":
            fmt = (
                _read_profile_param_str(client, "AdvOut", "FFExtension")
                or _read_profile_param_str(client, "AdvOut", "FFFormat")
            )
        if not fmt:
            fmt = (
                _read_profile_param_str(client, "AdvOut", "RecFormat2")
                or _read_profile_param_str(client, "AdvOut", "RecFormat")
            )
    if not fmt:
        fmt = (
            _read_profile_param_str(client, "SimpleOutput", "RecFormat2")
            or _read_profile_param_str(client, "SimpleOutput", "RecFormat")
            or _read_profile_param_str(client, "AdvOut", "FFFormat")
            or _read_profile_param_str(client, "AdvOut", "RecFormat2")
        )

    fmt_clean = fmt.strip().lstrip(".").lower()
    if fmt_clean == "matroska":
        fmt_clean = "mkv"
    elif fmt_clean == "adts":
        fmt_clean = "aac"
    elif fmt_clean == "mpegts":
        fmt_clean = "ts"
    elif not fmt_clean:
        fmt_clean = "mkv"

    return fmt_clean, (fmt_clean in PURE_AUDIO_FORMATS)


def _iter_active_scene_capture_sources(client: Any) -> list[tuple[str, str, dict]]:
    """
    Return `[(source_name, input_kind, input_settings_dict), ...]` for all enabled
    `wasapi_process_output_capture` and `window_capture` sources in the active OBS scene.
    """
    matched: list[tuple[str, str, dict]] = []
    try:
        sc_resp = client.get_current_program_scene()
        scene_name = (
            getattr(sc_resp, "current_program_scene_name", None)
            or getattr(sc_resp, "scene_name", None)
            or ""
        )
        if not scene_name:
            return matched

        items_resp = client.get_scene_item_list(scene_name)
        raw_items = list(getattr(items_resp, "scene_items", []) or [])

        all_items: list[dict] = []
        for it in raw_items:
            if not isinstance(it, dict) or not it.get("sceneItemEnabled", True):
                continue
            if it.get("isGroup"):
                g_name = it.get("sourceName", "")
                if g_name:
                    try:
                        g_resp = client.get_group_scene_item_list(g_name)
                        for git in getattr(g_resp, "scene_items", []) or []:
                            if isinstance(git, dict) and git.get(
                                "sceneItemEnabled", True
                            ):
                                all_items.append(git)
                    except Exception:
                        pass
            else:
                all_items.append(it)

        target_kinds = {"wasapi_process_output_capture", "window_capture"}
        for it in all_items:
            kind = str(it.get("inputKind") or "").lower()
            src_name = str(it.get("sourceName") or "")
            if not src_name:
                continue
            if kind and kind not in target_kinds:
                continue
            try:
                in_resp = client.get_input_settings(src_name)
                r_kind = str(getattr(in_resp, "input_kind", kind) or "").lower()
                if r_kind not in target_kinds:
                    continue
                settings_dict = dict(
                    getattr(in_resp, "input_settings", {}) or {}
                )
                matched.append((src_name, r_kind, settings_dict))
            except Exception:
                continue
    except Exception:
        pass
    return matched


def sync_obs_capture_sources_to_window(
    client: Any,
    window_title: str,
    window_class: str,
    exe_name: str,
) -> list[str]:
    """
    Section III:
    1) Call `GetInputPropertiesListPropertyItems(input_name, "window")` on each active
       `wasapi_process_output_capture` and `window_capture` source so OBS re-enumerates OS windows.
    2) Format escaped `<title>:<class>:<exe>` and write back via `SetInputSettings` with `priority = 2`.
    Returns list of updated OBS source names.
    """
    if not window_title or not exe_name:
        return []
    obs_win_str = format_obs_window_identifier(
        window_title, window_class or "Chrome_WidgetWin_1", exe_name
    )
    updated_sources: list[str] = []

    sources = _iter_active_scene_capture_sources(client)
    for src_name, _kind, cur_settings in sources:
        # 1. Force OBS to refresh its cached OS window list
        get_props = getattr(
            client, "get_input_properties_list_property_items", None
        )
        if callable(get_props):
            try:
                get_props(src_name, "window")
            except Exception:
                pass

        # 2. Update window identifier & executable fallback priority=2
        new_settings = dict(cur_settings)
        new_settings["window"] = obs_win_str
        new_settings["priority"] = 2
        set_in = getattr(client, "set_input_settings", None)
        if callable(set_in):
            try:
                set_in(src_name, new_settings, True)
                updated_sources.append(src_name)
            except Exception:
                pass
    return updated_sources


def archive_obs_output_file_sync(
    raw_output_path: str,
    streamer_nickname: str,
    streamer_username: str,
    custom_save_dir: str = "",
    fallback_root_dir: str = "",
    wait_release_secs: float = 7.0,
) -> tuple[str, str]:
    """
    Move OBS output file into `<OBS录制根目录>\\<主播名称>\\` and return strict
    `os.path.abspath(os.path.normpath(...))` Windows backslash paths!
    """
    cleaned = (raw_output_path or "").strip()
    if not cleaned:
        base = custom_save_dir.strip() or fallback_root_dir.strip()
        dest_dir = resolve_streamer_archive_dir(
            base, streamer_nickname, streamer_username, create=True
        )
        return "", norm_abs_win_path(dest_dir)

    src_abs = norm_abs_win_path(cleaned)
    src = Path(src_abs)
    base_root = (
        norm_abs_win_path(custom_save_dir)
        if custom_save_dir.strip()
        else os.path.abspath(os.path.normpath(os.path.dirname(src_abs)))
    )
    dest_dir = resolve_streamer_archive_dir(
        base_root, streamer_nickname, streamer_username, create=True
    )
    dest_dir_abs = norm_abs_win_path(dest_dir)

    if os.path.normcase(os.path.dirname(src_abs)) == os.path.normcase(dest_dir_abs):
        return (src_abs if src.is_file() else ""), dest_dir_abs

    deadline = time.monotonic() + max(0.5, wait_release_secs)
    while time.monotonic() < deadline:
        if src.is_file():
            try:
                with open(src, "rb+"):
                    break
            except OSError:
                pass
        time.sleep(0.25)

    if not src.is_file():
        return "", dest_dir_abs

    dest_file = Path(dest_dir_abs) / src.name
    if dest_file.exists():
        stem, suffix = src.stem, src.suffix
        idx = 1
        while True:
            cand = Path(dest_dir_abs) / f"{stem}_{idx}{suffix}"
            if not cand.exists():
                dest_file = cand
                break
            idx += 1

    dest_file_abs = os.path.abspath(os.path.normpath(str(dest_file)))
    try:
        shutil.move(src_abs, dest_file_abs)
        return dest_file_abs, dest_dir_abs
    except Exception:
        return src_abs, os.path.abspath(os.path.normpath(os.path.dirname(src_abs)))


@dataclass
class VerifiedBrowserLaunch:
    ok: bool
    hwnd: int = 0
    window_title: str = ""
    window_class: str = ""
    exe_name: str = ""
    err_key: str = ""


@dataclass
class ObsStartResult:
    status: str                  # "started" | "already_active" | "busy" | "offline" | "error"
    err_key: str = ""
    err_params: dict[str, str] = field(default_factory=dict)
    warn_key: str = ""
    warn_params: dict[str, str] = field(default_factory=dict)


@dataclass
class ObsRecordSession:
    session_id: str
    streamer_id: str
    username: str
    nickname: str
    obs_profile: str
    output_format: str
    is_audio_only: bool
    custom_save_dir: str
    avatar_color: str
    avatar_path: str
    browser_hwnd: int
    browser_exe_name: str
    started_wall: datetime
    started_mono: float
    guard_deadline_mono: float
    guard_audio_detected: bool = False
    guard_completed: bool = False
    raw_output_path: str = ""


class ObsRecorderManager:
    """
    OBS WebSocket v5 engine with:
    1) Real browser `.exe` launch + 8s pre-record window title & HTTP 403 authenticity guard
    2) Forced OBS `GetInputPropertiesListPropertyItems("window")` refresh + escaped `SetInputSettings` window lock
    3) 1.5s post-start `GetRecordStatus` anti-fake-recording verification
    4) First-15-second silence / error-page circuit breaker
    5) Two-way manual stop sync + strict Windows backslash path subfolder archiving
    """

    def __init__(
        self,
        settings: AppSettings,
        client_factory: Callable[[str, int, str], Any] | None = None,
        event_client_factory: Any = _UNSET,
        browser_verifier_fn: Callable[[Streamer, bool], Any] | None = None,
        audio_peak_fn: Callable[[str], float] | None = None,
        title_reader_fn: Callable[[int], str] | None = None,
        page_load_wait_secs: float = 2.0,
        verify_delay_secs: float = 1.0,
        silence_guard_secs: float = 25.0,
        archive_wait_secs: float = 6.0,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory or _default_obs_client_factory
        self._event_client_factory = (
            _default_obs_event_factory
            if event_client_factory is _UNSET
            else event_client_factory
        )
        self._custom_browser_verifier = browser_verifier_fn
        self._audio_peak_fn = audio_peak_fn or read_browser_process_audio_peak
        self._title_reader_fn = title_reader_fn or get_hwnd_title
        self._page_load_wait_secs = page_load_wait_secs
        self._verify_delay_secs = verify_delay_secs
        self._silence_guard_secs = silence_guard_secs
        self._archive_wait_secs = archive_wait_secs

        self._session: ObsRecordSession | None = None
        self._starting: bool = False
        self._poll_err_streak: int = 0
        self._req_lock = threading.Lock()
        self._req_client: Any = None
        self._req_sig: tuple[int, str] | None = None
        self._event_client: Any = None
        self._ext_lock = threading.Lock()
        self._externally_stopped = False
        self._event_output_path = ""
        self._on_external_stop_wake: Callable[[], None] | None = None

    def set_external_stop_wake_callback(self, cb: Callable[[], None]) -> None:
        self._on_external_stop_wake = cb

    @property
    def active_streamer_id(self) -> str | None:
        return self._session.streamer_id if self._session else None

    def has_session(self, streamer_id: str) -> bool:
        return (
            self._session is not None and self._session.streamer_id == streamer_id
        )

    def has_any_session(self) -> bool:
        return self._session is not None

    def is_in_15s_silence_guard(self) -> bool:
        return (
            self._session is not None and not self._session.guard_completed
        )

    def close_req_client_sync(self) -> None:
        with self._req_lock:
            self._disconnect_req_client_unlocked()

    def _disconnect_req_client_unlocked(self) -> None:
        cli = self._req_client
        self._req_client = None
        self._req_sig = None
        if cli is not None:
            disconnect = getattr(cli, "disconnect", None)
            if callable(disconnect):
                try:
                    disconnect()
                except Exception:
                    pass

    def _call_obs_sync(self, fn: Callable[[Any], Any]) -> Any:
        """Invoke an OBS WebSocket RPC using a persistent, auto-reconnecting ReqClient."""
        port = int(self._settings.obs_port)
        pwd = self._settings.obs_password
        sig = (port, pwd)

        with self._req_lock:
            if self._req_client is None or self._req_sig != sig:
                self._disconnect_req_client_unlocked()
                self._req_client = self._client_factory("127.0.0.1", port, pwd)
                self._req_sig = sig
            try:
                return fn(self._req_client)
            except Exception:
                # Reconnect once in case OBS restarted or the persistent socket went stale
                self._disconnect_req_client_unlocked()
                self._req_client = self._client_factory("127.0.0.1", port, pwd)
                self._req_sig = sig
                try:
                    return fn(self._req_client)
                except Exception:
                    self._disconnect_req_client_unlocked()
                    raise

    def _start_event_listener_sync(self) -> None:
        self._stop_event_listener_sync()
        if self._event_client_factory is None:
            return
        try:
            ec = self._event_client_factory(
                "127.0.0.1",
                int(self._settings.obs_port),
                self._settings.obs_password,
            )

            def on_record_state_changed(data: Any) -> None:
                out_path = str(getattr(data, "output_path", "") or "").strip()
                out_state = str(getattr(data, "output_state", "") or "").upper()
                out_active = getattr(data, "output_active", None)

                with self._ext_lock:
                    if out_path:
                        self._event_output_path = out_path
                        if (
                            self._session is not None
                            and not self._session.raw_output_path
                        ):
                            self._session.raw_output_path = out_path
                    if "STOPPED" in out_state or (
                        out_active is False and "STARTING" not in out_state
                    ):
                        self._externally_stopped = True
                        wake_cb = self._on_external_stop_wake
                    else:
                        wake_cb = None

                if wake_cb is not None:
                    try:
                        wake_cb()
                    except Exception:
                        pass

            cb_reg = getattr(ec, "callback", None)
            if cb_reg is not None and hasattr(cb_reg, "register"):
                cb_reg.register(on_record_state_changed)
            self._event_client = ec
        except Exception:
            self._event_client = None

    def _stop_event_listener_sync(self) -> None:
        ec = self._event_client
        self._event_client = None
        if ec is not None:
            disconnect = getattr(ec, "disconnect", None)
            if callable(disconnect):
                try:
                    disconnect()
                except Exception:
                    pass

    async def check_connection_and_profiles(self) -> tuple[bool, list[str], str]:
        def _probe(c: Any) -> tuple[list[str], str]:
            c.get_record_status()
            profiles: list[str] = []
            current = ""
            get_pl = getattr(c, "get_profile_list", None)
            if callable(get_pl):
                pl_resp = get_pl()
                raw_list = getattr(pl_resp, "profiles", []) or []
                profiles = [str(p) for p in raw_list if str(p).strip()]
                current = str(
                    getattr(pl_resp, "current_profile_name", "") or ""
                ).strip()
            return profiles, current

        try:
            profiles, current = await asyncio.to_thread(self._call_obs_sync, _probe)
            if profiles:
                self._settings.obs_profiles_cache = profiles
            if current:
                self._settings.obs_current_profile = current
            return True, profiles, current
        except Exception:
            return False, [], ""

    async def check_connection(self) -> bool:
        ok, _, _ = await self.check_connection_and_profiles()
        return ok

    async def _launch_and_verify_live_window(
        self, streamer: Streamer, minimize_after_load: bool
    ) -> VerifiedBrowserLaunch:
        """
        Section I-1 (Pure-Blacklist Rule):
        1) Launch real browser `.exe` with `--new-window <live_url>`.
        2) Wait 3~4 seconds (`self._page_load_wait_secs`, default 3.5s) for basic page load,
           locating the target top-level browser `hwnd`.
        3) Abort & close window ONLY if title explicitly hits a blacklist error keyword
           (`403`, `Access Denied`, `アクセスが拒否`, `ERR_`, `无法访问`, `页面不存在`, `Page Not Found`).
           NEVER fail because 'LIVE' is absent or title still shows `tiktok.com` / streamer ID!
        """
        if self._custom_browser_verifier is not None:
            res = self._custom_browser_verifier(streamer, minimize_after_load)
            if asyncio.iscoroutine(res):
                return await res
            return res

        real_exe = await asyncio.to_thread(
            resolve_real_browser_executable, self._settings.browser_path
        )
        if not real_exe:
            return VerifiedBrowserLaunch(ok=False, err_key="err_browser_page_403")

        exe_name = os.path.basename(real_exe)
        before_map = await asyncio.to_thread(
            enumerate_visible_browser_windows, exe_name
        )
        before_hwnds = set(before_map.keys())
        before_titles = {h: info.title for h, info in before_map.items()}

        live_url = streamer.live_page_url
        _pid, _ = await asyncio.to_thread(
            open_url_in_configured_browser, real_exe, live_url, True
        )

        # Fast-poll up to `self._page_load_wait_secs` (default max 2.0s, 0.2s step) to lock target HWND quickly
        wait_total = max(0.15, self._page_load_wait_secs)
        poll_step = min(0.2, wait_total)
        min_title_settle = min(0.55, wait_total)
        start_t = time.monotonic()
        target_info: BrowserWindowInfo | None = None
        u_low = streamer.username.lstrip("@").lower()

        while True:
            await asyncio.sleep(poll_step)
            cur_map = await asyncio.to_thread(
                enumerate_visible_browser_windows, exe_name
            )
            new_hwnds = [h for h in cur_map if h not in before_hwnds]
            if not new_hwnds:
                new_hwnds = [
                    h
                    for h, info in cur_map.items()
                    if before_titles.get(h) != info.title
                ]
            if new_hwnds:
                target_info = cur_map[new_hwnds[0]]
            elif target_info is not None and target_info.hwnd in cur_map:
                target_info = cur_map[target_info.hwnd]

            elapsed = time.monotonic() - start_t
            if target_info is not None and target_info.title.strip():
                t_low = target_info.title.lower()
                if (
                    elapsed >= min_title_settle
                    or u_low in t_low
                    or "tiktok" in t_low
                    or is_explicit_error_window_title(
                        target_info.title, streamer.username, streamer.nickname
                    )
                ):
                    break
            if elapsed >= wait_total:
                break

        # Fallback: if browser reused an existing active window without changing HWND set, pick most relevant window
        if target_info is None:
            cur_map = await asyncio.to_thread(
                enumerate_visible_browser_windows, exe_name
            )
            if cur_map:
                u_low = streamer.username.lstrip("@").lower()
                for info in cur_map.values():
                    if u_low in info.title.lower() or "tiktok" in info.title.lower():
                        target_info = info
                        break
                # Do NOT blindly fall back to an unrelated existing user browser window,
                # otherwise stopping/aborting could close the user's own work window.

        if target_info is not None:
            latest_title = (
                await asyncio.to_thread(self._title_reader_fn, target_info.hwnd)
            ).strip() or target_info.title
            if is_explicit_error_window_title(
                latest_title, streamer.username, streamer.nickname
            ):
                # Confirmed explicit error page (403 / Access Denied / ERR_ / 无法访问 / 页面不存在 / Page Not Found)
                await asyncio.to_thread(close_hwnd_gracefully, target_info.hwnd)
                return VerifiedBrowserLaunch(
                    ok=False,
                    hwnd=target_info.hwnd,
                    window_title=latest_title,
                    window_class=target_info.class_name,
                    exe_name=target_info.exe_name or exe_name,
                    err_key="err_browser_page_403",
                )

            return VerifiedBrowserLaunch(
                ok=True,
                hwnd=target_info.hwnd,
                window_title=latest_title,
                window_class=target_info.class_name or "Chrome_WidgetWin_1",
                exe_name=target_info.exe_name or exe_name,
            )

        # Even if OS EnumWindows couldn't isolate HWND, do NOT false-abort with 403! Proceed cleanly.
        return VerifiedBrowserLaunch(
            ok=True,
            hwnd=0,
            window_title="",
            window_class="Chrome_WidgetWin_1",
            exe_name=exe_name,
        )

    async def start_session_detailed(self, streamer: Streamer) -> ObsStartResult:
        """
        Full OBS start pipeline:
        1) Conflict check (`output_active`)
        2) Profile check & `SetCurrentProfile` switch + `GetProfileParameter` format inspection
        3) Launch real browser `.exe` & verify 8s window title authenticity (intercepting HTTP 403)
        4) Force OBS `GetInputPropertiesListPropertyItems("window")` refresh & lock escaped `<title>:<class>:<exe>` via `SetInputSettings`
        5) Audio-only minimize (after audio / window lock) vs Video normal window
        6) `StartRecord` + 1.5s delayed `GetRecordStatus` anti-fake-recording verification
        7) Arm 15-second post-start silence / error-page circuit breaker!
        """
        if self._session is not None:
            if self._session.streamer_id == streamer.id:
                return ObsStartResult(status="already_active")
            return ObsStartResult(
                status="busy", err_key="err_obs_busy_conflict"
            )
        if self._starting:
            return ObsStartResult(
                status="busy", err_key="err_obs_busy_conflict"
            )
        self._starting = True
        self._poll_err_streak = 0
        try:
            return await self._start_session_detailed_impl(streamer)
        finally:
            self._starting = False

    async def _start_session_detailed_impl(self, streamer: Streamer) -> ObsStartResult:

        target_profile = streamer.obs_profile.strip()

        def _prepare_profile(c: Any) -> dict[str, Any]:
            st = c.get_record_status()
            if bool(getattr(st, "output_active", False)):
                return {"outcome": "busy"}

            profiles: list[str] = []
            current_prof = ""
            get_pl = getattr(c, "get_profile_list", None)
            if callable(get_pl):
                pl = get_pl()
                profiles = [
                    str(p)
                    for p in (getattr(pl, "profiles", []) or [])
                    if str(p).strip()
                ]
                current_prof = str(
                    getattr(pl, "current_profile_name", "") or ""
                ).strip()

            effective_prof = target_profile or current_prof
            if target_profile and profiles and target_profile not in profiles:
                return {
                    "outcome": "profile_missing",
                    "missing": target_profile,
                    "profiles": profiles,
                }

            if target_profile and target_profile != current_prof:
                set_prof = getattr(c, "set_current_profile", None)
                if callable(set_prof):
                    set_prof(target_profile)
                    time.sleep(0.12)
                    effective_prof = target_profile

            fmt_ext, is_audio = detect_obs_profile_output_format(c)
            return {
                "outcome": "ready",
                "effective_profile": effective_prof,
                "profiles": profiles,
                "format_ext": fmt_ext,
                "is_audio": is_audio,
            }

        try:
            prep = await asyncio.to_thread(self._call_obs_sync, _prepare_profile)
        except Exception:
            return ObsStartResult(
                status="offline",
                err_key="err_obs_disconnected",
                err_params={"port": str(self._settings.obs_port)},
            )

        if prep["outcome"] == "busy":
            return ObsStartResult(
                status="busy", err_key="err_obs_busy_conflict"
            )

        if prep["outcome"] == "profile_missing":
            if prep.get("profiles"):
                self._settings.obs_profiles_cache = prep["profiles"]
            return ObsStartResult(
                status="error",
                err_key="err_obs_profile_missing",
                err_params={"profile": prep["missing"]},
            )

        if prep.get("profiles"):
            self._settings.obs_profiles_cache = prep["profiles"]
        if prep.get("effective_profile"):
            self._settings.obs_current_profile = prep["effective_profile"]

        is_audio_only = bool(prep["is_audio"])
        fmt_ext = str(prep["format_ext"])
        effective_profile = str(prep["effective_profile"])

        # Step 3: Launch real browser `.exe` & verify live room page title (intercepts HTTP 403 / blank page!)
        verified = await self._launch_and_verify_live_window(
            streamer, minimize_after_load=is_audio_only
        )
        if not verified.ok:
            return ObsStartResult(
                status="error",
                err_key=verified.err_key or "err_browser_page_403",
            )

        hwnd = verified.hwnd
        exe_name = verified.exe_name

        # Step 4: Force OBS to re-enumerate OS windows & lock escaped `<title>:<class>:<exe>` BEFORE StartRecord!
        def _sync_window_and_start(c: Any) -> str:
            st = c.get_record_status()
            if bool(getattr(st, "output_active", False)):
                return "busy"
            sync_obs_capture_sources_to_window(
                c,
                window_title=verified.window_title,
                window_class=verified.window_class,
                exe_name=exe_name,
            )
            c.start_record()
            return "sent"

        with self._ext_lock:
            self._externally_stopped = False
            self._event_output_path = ""
        await asyncio.to_thread(self._start_event_listener_sync)

        try:
            send_res = await asyncio.to_thread(
                self._call_obs_sync, _sync_window_and_start
            )
        except Exception:
            await asyncio.to_thread(self._stop_event_listener_sync)
            if hwnd and is_audio_only:
                await asyncio.to_thread(close_hwnd_gracefully, hwnd)
            return ObsStartResult(
                status="offline",
                err_key="err_obs_disconnected",
                err_params={"port": str(self._settings.obs_port)},
            )

        if send_res == "busy":
            await asyncio.to_thread(self._stop_event_listener_sync)
            if hwnd and is_audio_only:
                await asyncio.to_thread(close_hwnd_gracefully, hwnd)
            return ObsStartResult(
                status="busy", err_key="err_obs_busy_conflict"
            )

        # Step 5: Fast-polled anti-fake-recording verification (up to verify_delay_secs, exits as soon as active)
        def _verify_active(c: Any) -> tuple[bool, str]:
            st = c.get_record_status()
            return (
                bool(getattr(st, "output_active", False)),
                str(getattr(st, "output_path", "") or "").strip(),
            )

        verified_active = False
        polled_path = ""
        v_deadline = time.monotonic() + max(0.0, self._verify_delay_secs)
        first_wait = min(0.2, max(0.0, self._verify_delay_secs))
        if first_wait > 0:
            await asyncio.sleep(first_wait)

        while True:
            try:
                verified_active, polled_path = await asyncio.to_thread(
                    self._call_obs_sync, _verify_active
                )
            except Exception:
                verified_active, polled_path = False, ""
            if verified_active or time.monotonic() >= v_deadline:
                break
            await asyncio.sleep(0.18)

        if not verified_active:
            # OBS internal start failure (not a 403 browser error): NEVER close user's normal live window!
            await asyncio.to_thread(self._stop_event_listener_sync)
            return ObsStartResult(status="error", err_key="err_obs_fake_start")

        # Initial audio check; if pure-audio mode and already producing sound, minimize immediately
        init_peak = await asyncio.to_thread(self._audio_peak_fn, exe_name)
        heard_audio = init_peak > 0.0005
        if is_audio_only and heard_audio and hwnd:
            await asyncio.to_thread(minimize_hwnd_no_activate, hwnd)

        with self._ext_lock:
            initial_path = polled_path or self._event_output_path

        now_mono = time.monotonic()
        self._session = ObsRecordSession(
            session_id=str(uuid.uuid4()),
            streamer_id=streamer.id,
            username=streamer.username,
            nickname=streamer.nickname,
            obs_profile=effective_profile,
            output_format=fmt_ext,
            is_audio_only=is_audio_only,
            custom_save_dir=streamer.custom_save_dir,
            avatar_color=streamer.avatar_color,
            avatar_path=streamer.avatar_path,
            browser_hwnd=hwnd,
            browser_exe_name=exe_name,
            started_wall=datetime.now(),
            started_mono=now_mono,
            guard_deadline_mono=now_mono + max(0.2, self._silence_guard_secs),
            guard_audio_detected=heard_audio,
            guard_completed=(self._silence_guard_secs <= 0),
            raw_output_path=initial_path,
        )
        return ObsStartResult(status="started")

    async def start_session(self, streamer: Streamer) -> str:
        res = await self.start_session_detailed(streamer)
        return res.status

    async def check_15s_circuit_breaker(self) -> tuple[str, str] | None:
        """
        Section I-2: Relaxed 25-second post-start silence & error-page circuit breaker.
        - If window title explicitly jumped to a 403/blacklist error page: stops OBS AND closes the error window.
        - If 25 seconds elapse with zero audio output (normal page, e.g. muted/no audio): stops OBS & alerts,
          but NEVER closes the user's normal browser window!
        """
        sess = self._session
        if sess is None or sess.guard_completed:
            return None

        # 1. Check if browser window title explicitly hit a blacklist error keyword (403 / Access Denied / ERR_ / etc.)
        if sess.browser_hwnd:
            cur_title = await asyncio.to_thread(
                self._title_reader_fn, sess.browser_hwnd
            )
            if cur_title and is_explicit_error_window_title(
                cur_title, sess.username, sess.nickname
            ):
                sid = sess.streamer_id
                await self._abort_circuit_broken_session(
                    close_window=True
                )
                return sid, "err_browser_page_403"

        # 2. Sample target browser process audio peak (with default endpoint fallback)
        if not sess.guard_audio_detected:
            peak = await asyncio.to_thread(
                self._audio_peak_fn, sess.browser_exe_name
            )
            if peak <= 0.0005 and self._audio_peak_fn is read_browser_process_audio_peak:
                # Fallback check on default audio endpoint in case audio session routed under system host
                peak = max(
                    peak,
                    await asyncio.to_thread(read_browser_process_audio_peak, ""),
                )
            if peak > 0.0005:
                sess.guard_audio_detected = True
                if sess.is_audio_only and sess.browser_hwnd:
                    await asyncio.to_thread(
                        minimize_hwnd_no_activate, sess.browser_hwnd
                    )

        # 3. Check 25-second deadline
        if time.monotonic() >= sess.guard_deadline_mono:
            sess.guard_completed = True
            if not sess.guard_audio_detected:
                sid = sess.streamer_id
                # Re-check title one last time to decide whether window is an explicit error page
                is_err_page = False
                if sess.browser_hwnd:
                    final_t = await asyncio.to_thread(
                        self._title_reader_fn, sess.browser_hwnd
                    )
                    is_err_page = is_explicit_error_window_title(
                        final_t, sess.username, sess.nickname
                    )
                # IMPORTANT: Only close browser window if confirmed explicit error page!
                await self._abort_circuit_broken_session(
                    close_window=is_err_page
                )
                return sid, (
                    "err_browser_page_403"
                    if is_err_page
                    else "err_obs_silence_15s"
                )

            if sess.is_audio_only and sess.browser_hwnd:
                await asyncio.to_thread(
                    minimize_hwnd_no_activate, sess.browser_hwnd
                )

        return None

    async def _abort_circuit_broken_session(
        self, close_window: bool = False
    ) -> None:
        """Stop OBS, optionally close window ONLY when `close_window=True` (explicit error page), and remove stub."""
        sess = self._session
        self._session = None
        if sess is None:
            return

        stopped_path = ""
        try:
            def _stop_now(c: Any) -> str:
                st = c.get_record_status()
                if bool(getattr(st, "output_active", False)):
                    resp = c.stop_record()
                    return str(getattr(resp, "output_path", "") or "").strip()
                return ""

            stopped_path = await asyncio.to_thread(self._call_obs_sync, _stop_now)
        except Exception:
            pass

        with self._ext_lock:
            ev_path = self._event_output_path
            self._externally_stopped = False
            self._event_output_path = ""

        await asyncio.to_thread(self._stop_event_listener_sync)

        if close_window and sess.browser_hwnd:
            await asyncio.to_thread(close_hwnd_gracefully, sess.browser_hwnd)

        stub = stopped_path or ev_path or sess.raw_output_path
        if stub:
            def _unlink_stub() -> None:
                p = Path(norm_abs_win_path(stub))
                for _ in range(8):
                    if not p.is_file():
                        return
                    try:
                        p.unlink(missing_ok=True)
                        return
                    except OSError:
                        time.sleep(0.25)

            await asyncio.to_thread(_unlink_stub)

    async def poll_external_stop(self) -> str | None:
        if self._session is None:
            return None

        with self._ext_lock:
            if self._externally_stopped:
                return self._session.streamer_id

        def _poll(c: Any) -> tuple[bool, str]:
            st = c.get_record_status()
            return (
                bool(getattr(st, "output_active", False)),
                str(getattr(st, "output_path", "") or "").strip(),
            )

        try:
            active, opath = await asyncio.to_thread(self._call_obs_sync, _poll)
            self._poll_err_streak = 0
            if (
                opath
                and self._session is not None
                and not self._session.raw_output_path
            ):
                self._session.raw_output_path = opath
            if not active and self._session is not None:
                return self._session.streamer_id
        except Exception:
            self._poll_err_streak += 1
            # If OBS WebSocket is unreachable for 3 consecutive polls (~9s), assume OBS crashed/closed
            # so the app does not remain stuck in "recording" forever.
            if self._poll_err_streak >= 3 and self._session is not None:
                self._poll_err_streak = 0
                return self._session.streamer_id
        return None

    async def stop_and_finalize(
        self, streamer_id: str | None = None, latest_nickname: str = ""
    ) -> RecordingRecord | None:
        if self._session is None:
            return None
        if streamer_id is not None and self._session.streamer_id != streamer_id:
            return None

        sess = self._session
        self._session = None
        if latest_nickname.strip():
            sess.nickname = latest_nickname.strip()

        stopped_path = ""
        try:
            def _safe_stop(c: Any) -> str:
                st = c.get_record_status()
                if bool(getattr(st, "output_active", False)):
                    resp = c.stop_record()
                    return str(getattr(resp, "output_path", "") or "").strip()
                return str(getattr(st, "output_path", "") or "").strip()

            stopped_path = await asyncio.to_thread(self._call_obs_sync, _safe_stop)
        except Exception:
            stopped_path = ""

        with self._ext_lock:
            ev_path = self._event_output_path
            self._externally_stopped = False
            self._event_output_path = ""

        await asyncio.to_thread(self._stop_event_listener_sync)

        if sess.browser_hwnd and sess.is_audio_only:
            await asyncio.to_thread(close_hwnd_gracefully, sess.browser_hwnd)

        raw_output_path = stopped_path or ev_path or sess.raw_output_path
        ended_wall = datetime.now()
        elapsed_secs = max(1, int(time.monotonic() - sess.started_mono))

        final_file, final_folder = await asyncio.to_thread(
            archive_obs_output_file_sync,
            raw_output_path,
            sess.nickname,
            sess.username,
            sess.custom_save_dir,
            self._settings.save_dir,
            self._archive_wait_secs,
        )

        final_file_norm = norm_abs_win_path(final_file) if final_file else ""
        final_folder_norm = norm_abs_win_path(final_folder) if final_folder else norm_abs_win_path(self._settings.save_dir)

        if final_file_norm:
            fmt = (
                Path(final_file_norm).suffix.lstrip(".").upper()
                or sess.output_format.upper()
            )
        else:
            fmt = sess.output_format.upper() or "MP3"

        return RecordingRecord(
            id=sess.session_id,
            nickname=sess.nickname,
            username=sess.username,
            engine="OBS",
            file_format=fmt,
            mode="mode_obs",
            started_at=sess.started_wall.strftime("%Y-%m-%d %H:%M:%S"),
            ended_at=ended_wall.strftime("%Y-%m-%d %H:%M:%S"),
            duration=format_duration_hms(elapsed_secs),
            file_path=final_file_norm,
            folder_path=final_folder_norm,
            avatar_color=sess.avatar_color,
            avatar_path=sess.avatar_path,
            obs_profile=sess.obs_profile,
        )
