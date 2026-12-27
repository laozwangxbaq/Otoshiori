"""Engine A: Local hidden-process FFmpeg / yt-dlp recorder with per-streamer subfolder archiving."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import aiohttp

try:
    from curl_cffi import requests as _curl_requests
except Exception:
    _curl_requests = None

from .models import (
    LOCAL_BIN_DIR,
    TEMP_SEGMENTS_DIR,
    AppSettings,
    RecordingRecord,
    Streamer,
    format_duration_hms,
    resolve_configured_root_dir,
    resolve_streamer_archive_dir,
    sanitize_streamer_folder_name,
)
from .tiktok_client import (
    _HEADERS,
    _SIGI_RE,
    _UNIVERSAL_RE,
    extract_stream_url_from_live_room,
    normalize_tiktok_cookie,
    resolve_proxy_url,
)


CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
logger = logging.getLogger("otoshiori.recorder_local")

MIN_START_FREE_MB = 500.0
MIN_ACTIVE_FREE_MB = 300.0


def get_free_disk_mb(path: Path) -> float | None:
    """Return available free disk space in MiB for `path` (or its nearest existing parent)."""
    try:
        cur = path
        while not cur.exists() and cur.parent != cur:
            cur = cur.parent
        usage = shutil.disk_usage(str(cur))
        return usage.free / (1024.0 * 1024.0)
    except OSError:
        return None


def recover_orphaned_segments_sync(
    save_root: Path, active_work_dirs: set[str] | None = None
) -> list[Path]:
    """
    Scan `TEMP_SEGMENTS_DIR` for orphaned segment folders left behind by a prior crash.
    Losslessly recovers valid `.ts`/`.mp3` segments into `<save_root>/_Recovered/` and cleans empty leftovers.
    """
    recovered: list[Path] = []
    if not TEMP_SEGMENTS_DIR.is_dir():
        return recovered
    active_norm = {os.path.normcase(os.path.abspath(d)) for d in (active_work_dirs or set())}
    ffmpeg_bin = find_ffmpeg_binary()
    now_ts = time.time()

    try:
        entries = list(TEMP_SEGMENTS_DIR.iterdir())
    except OSError:
        return recovered

    for entry in entries:
        if not entry.is_dir():
            continue
        if os.path.normcase(os.path.abspath(str(entry))) in active_norm:
            continue
        try:
            ts_segs = sorted(
                p for p in entry.glob("seg_*.ts") if p.is_file() and p.stat().st_size > 512
            )
            mp3_segs = sorted(
                p for p in entry.glob("seg_*.mp3") if p.is_file() and p.stat().st_size > 512
            )
        except OSError:
            continue

        valid_segs = ts_segs or mp3_segs
        if not valid_segs:
            try:
                if (now_ts - entry.stat().st_mtime) > 60.0:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                pass
            continue

        if not ffmpeg_bin:
            continue

        mode_key = "mode_local_mp4" if ts_segs else "mode_local_mp3"
        ext = "mp4" if ts_segs else "mp3"
        rec_dir = save_root / "_Recovered"
        try:
            rec_dir.mkdir(parents=True, exist_ok=True)
            mtime = valid_segs[0].stat().st_mtime
            stamp = datetime.fromtimestamp(mtime).strftime("%Y%m%d_%H%M%S")
            dest_file = _unique_dest_path(rec_dir / f"recovered_{stamp}.{ext}")
            if finalize_segments_sync(ffmpeg_bin, valid_segs, dest_file, mode_key):
                recovered.append(dest_file)
                shutil.rmtree(entry, ignore_errors=True)
                logger.info("Recovered orphaned recording segments to %s", dest_file)
        except Exception as exc:
            logger.warning("Failed to recover orphaned dir %s: %s", entry, exc)

    return recovered

_JOB_HANDLE: int | None = None
_JOB_INIT_TRIED = False


def _get_kill_on_close_job() -> int | None:
    """Create a Windows Job Object with KILL_ON_JOB_CLOSE so child FFmpeg processes die if app crashes."""
    global _JOB_HANDLE, _JOB_INIT_TRIED
    if sys.platform != "win32":
        return None
    if _JOB_INIT_TRIED:
        return _JOB_HANDLE
    _JOB_INIT_TRIED = True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        info.BasicLimitInformation.LimitFlags = 0x2000
        # JobObjectExtendedLimitInformation = 9
        ok = kernel32.SetInformationJobObject(
            h_job, 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            kernel32.CloseHandle(h_job)
            return None
        _JOB_HANDLE = int(h_job)
    except Exception as exc:
        logger.debug("Windows Job Object unavailable: %s", exc)
        _JOB_HANDLE = None
    return _JOB_HANDLE


def _assign_process_to_job(proc: subprocess.Popen) -> None:
    h_job = _get_kill_on_close_job()
    if not h_job or sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        proc_handle = getattr(proc, "_handle", None)
        if proc_handle:
            kernel32.AssignProcessToJobObject(wintypes.HANDLE(h_job), wintypes.HANDLE(int(proc_handle)))
    except Exception as exc:
        logger.debug("AssignProcessToJobObject failed: %s", exc)


_BUNDLED_APP_HINTS = (
    "tecplot",
    "matlab",
    "blender",
    "obs-studio",
    "davinci",
    "capcut",
    "jianying",
    "wechat",
    "discord",
)


def find_ffmpeg_binary() -> str:
    local_exe = LOCAL_BIN_DIR / "ffmpeg.exe"
    if local_exe.is_file():
        return str(local_exe)

    # Scan all PATH directories to prefer standalone FFmpeg over old third-party bundled copies
    candidates: list[str] = []
    seen: set[str] = set()
    exe_names = ("ffmpeg.exe", "ffmpeg") if sys.platform == "win32" else ("ffmpeg",)
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        d = raw_dir.strip().strip('"')
        if not d:
            continue
        for ename in exe_names:
            cand = os.path.join(d, ename)
            if os.path.isfile(cand):
                norm = os.path.abspath(os.path.normpath(cand))
                low = norm.lower()
                if low not in seen:
                    seen.add(low)
                    candidates.append(norm)

    if candidates:
        # 1) Dedicated ffmpeg folder (e.g. D:\develop\ffmpeg\bin\ffmpeg.exe)
        for c in candidates:
            low = c.lower()
            if "ffmpeg" in os.path.dirname(low) and not any(
                h in low for h in _BUNDLED_APP_HINTS
            ):
                return c
        # 2) Any non-third-party-bundled ffmpeg
        for c in candidates:
            low = c.lower()
            if not any(h in low for h in _BUNDLED_APP_HINTS):
                return c
        return candidates[0]

    found = shutil.which("ffmpeg")
    return found or ""


def find_ffprobe_binary(ffmpeg_bin: str = "") -> str:
    if ffmpeg_bin:
        cand = Path(ffmpeg_bin).resolve().parent / (
            "ffprobe.exe" if sys.platform == "win32" else "ffprobe"
        )
        if cand.is_file():
            return str(cand)
    local_exe = LOCAL_BIN_DIR / "ffprobe.exe"
    if local_exe.is_file():
        return str(local_exe)
    return shutil.which("ffprobe") or ""


def probe_media_duration_seconds(ffmpeg_bin: str, media_path: Path) -> float | None:
    """Read true encoded media duration (seconds) via ffprobe; returns None if unavailable."""
    ffprobe = find_ffprobe_binary(ffmpeg_bin)
    if not ffprobe or not media_path.is_file():
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-hide_banner",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            val = float(proc.stdout.strip().splitlines()[0])
            if val > 0:
                return val
    except Exception:
        pass
    return None


def find_ytdlp_binary() -> str:
    local_exe = LOCAL_BIN_DIR / "yt-dlp.exe"
    if local_exe.is_file():
        return str(local_exe)
    found = shutil.which("yt-dlp")
    if found:
        return found
    py_scripts = Path(sys.executable).resolve().parent / "Scripts" / "yt-dlp.exe"
    if py_scripts.is_file():
        return str(py_scripts)
    return ""


def _read_err_log_tail(log_path: Path | None, max_chars: int = 420) -> str:
    if log_path is None or not log_path.is_file():
        return "Unknown FFmpeg error (no stderr output)."
    try:
        raw = log_path.read_bytes()
        try:
            txt = raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            txt = raw.decode("gbk", errors="replace").strip()
        if not txt:
            return "Unknown FFmpeg error (empty stderr)."
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        joined = "\n".join(lines[-6:])
        return joined[-max_chars:] if len(joined) > max_chars else joined
    except Exception as exc:
        return str(exc)


async def resolve_tiktok_stream_url_detailed(
    username: str,
    configured_proxy: str = "",
    mode_key: str = "mode_local_mp3",
    session: aiohttp.ClientSession | None = None,
    known_room_id: str = "",
    tiktok_cookie: str = "",
    prefer_protocol: str = "flv",
    prefer_quality: str = "origin",
) -> tuple[str, str]:
    """
    Fast multi-tier live stream URL resolver returning `(stream_url, err_detail)`:
    0) Direct `webcast.tiktok.com/webcast/room/info/` when `known_room_id` is provided (~200ms, zero WAF)
    1) `/api-live/user/room/` JSON via `curl_cffi` (with 403 retry) — aborts immediately if offline (`status == 4`)
    2) `webcast.tiktok.com/webcast/room/info/` JSON fallback when `room_id` is discovered
    3) `@username/live` HTML hydration (`__UNIVERSAL_DATA_FOR_REHYDRATION__` / `SIGI_STATE`)
    4) Fast `yt-dlp -f b/best -g` fallback (12s cap)
    """
    clean = username.lstrip("@").strip()
    if not clean:
        return "", "Empty username"
    proxy = resolve_proxy_url(configured_proxy)
    cookie_hdr = normalize_tiktok_cookie(tiktok_cookie)
    prefer_video = mode_key == "mode_local_mp4"
    room_id = str(known_room_id or "").strip()
    if room_id in ("0", "None", "null", "false"):
        room_id = ""
    api_rate_limited = False
    login_required = False

    proxies = {"http": proxy, "https": proxy} if proxy else None

    async def _http_get(
        url: str,
        headers: dict | None = None,
        timeout_s: float = 6.0,
        aio_sess=None,
    ) -> tuple[int, bytes]:
        if _curl_requests is not None and aio_sess is None:
            req_headers = dict(headers) if headers else None

            def _do_get():
                return _curl_requests.get(
                    url,
                    proxies=proxies,
                    headers=req_headers,
                    impersonate="chrome",
                    allow_redirects=True,
                    timeout=timeout_s,
                )

            r = await asyncio.to_thread(_do_get)
            return int(r.status_code), bytes(r.content or b"")
        assert aio_sess is not None
        async with aio_sess.get(
            url,
            proxy=proxy,
            headers=headers or _HEADERS,
            timeout=aiohttp.ClientTimeout(total=timeout_s, connect=min(4.0, timeout_s)),
        ) as resp:
            return int(resp.status), await resp.read()

    async def _query_webcast_room(rid: str, aio_sess) -> tuple[str, str]:
        wc_url = (
            f"https://webcast.tiktok.com/webcast/room/info/"
            f"?aid=1988&room_id={rid}"
        )
        hdrs = {"Accept": "application/json, text/plain, */*"}
        if cookie_hdr:
            hdrs["Cookie"] = cookie_hdr
        try:
            code, raw = await _http_get(
                wc_url,
                headers=hdrs,
                timeout_s=5.5,
                aio_sess=aio_sess,
            )
            if code == 200 and raw:
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(payload, dict) and payload.get("status_code") in (
                    4003110,
                    20003,
                ):
                    return "", "login_required"
                r_data = (
                    (payload.get("data") or {})
                    if isinstance(payload, dict)
                    else {}
                )
                if isinstance(r_data, dict):
                    if r_data.get("status") == 4:
                        return "", "offline"
                    picked = extract_stream_url_from_live_room(
                        r_data,
                        prefer_video=prefer_video,
                        prefer_protocol=prefer_protocol,
                        prefer_quality=prefer_quality,
                    )
                    if picked:
                        return picked, ""
        except Exception:
            pass
        return "", ""

    own_aio = False
    aio_sess = session
    if _curl_requests is None and aio_sess is None:
        own_aio = True
        aio_sess = aiohttp.ClientSession(headers=_HEADERS)

    try:
        # Tier 0: Direct webcast/room/info if known_room_id is already available (zero WAF, zero 403!)
        if room_id:
            picked, wc_err = await _query_webcast_room(room_id, aio_sess)
            if picked:
                return picked, ""
            if wc_err == "login_required":
                login_required = True
            if wc_err == "offline":
                # Previous room_id ended; clear it and check Tier 1 in case streamer restarted a new room
                room_id = ""

        # Tier 1: ~2 KB room JSON API (fresh connection per attempt on transient 403)
        api_url = (
            f"https://www.tiktok.com/api-live/user/room/"
            f"?aid=1988&sourceType=54&uniqueId={clean}"
        )
        api_hdrs = {"Accept": "application/json, text/plain, */*"}
        if cookie_hdr:
            api_hdrs["Cookie"] = cookie_hdr
        for attempt in range(3):
            try:
                if attempt > 0:
                    await asyncio.sleep(0.45 * attempt)
                code, raw = await _http_get(
                    api_url,
                    headers=api_hdrs,
                    timeout_s=6.0,
                    aio_sess=aio_sess,
                )
                if code == 403:
                    api_rate_limited = True
                    continue
                if code == 200 and raw:
                    api_rate_limited = False
                    payload = json.loads(raw.decode("utf-8", errors="replace"))
                    d_obj = (payload.get("data") or {}) if isinstance(payload, dict) else {}
                    lr = (d_obj.get("liveRoom") or {}) if isinstance(d_obj, dict) else {}
                    u_obj = (d_obj.get("user") or {}) if isinstance(d_obj, dict) else {}
                    lr_status = lr.get("status")
                    u_status = u_obj.get("status")
                    if lr_status == 4 or (lr_status is None and u_status == 4):
                        return "", "offline"

                    picked = extract_stream_url_from_live_room(
                        lr,
                        prefer_video=prefer_video,
                        prefer_protocol=prefer_protocol,
                        prefer_quality=prefer_quality,
                    )
                    if picked:
                        return picked, ""

                    cand_rid = str(lr.get("roomId") or u_obj.get("roomId") or "").strip()
                    if cand_rid and cand_rid not in ("0", "None", "null"):
                        room_id = cand_rid
                    break
            except Exception:
                pass

        # Tier 2: Webcast room/info JSON API if room_id was discovered in Tier 1
        if room_id:
            picked, wc_err = await _query_webcast_room(room_id, aio_sess)
            if picked:
                return picked, ""
            if wc_err == "login_required":
                login_required = True
            if wc_err == "offline":
                return "", "offline"

        if login_required:
            return "", "login_required"

        # Tier 3: Live room HTML hydration fallback
        live_page = f"https://www.tiktok.com/@{clean}/live"
        try:
            if _curl_requests is not None and aio_sess is None:
                html_hdrs = {"Cookie": cookie_hdr} if cookie_hdr else None
            else:
                html_hdrs = dict(_HEADERS)
                if cookie_hdr:
                    html_hdrs["Cookie"] = cookie_hdr
            code, raw = await _http_get(
                live_page,
                headers=html_hdrs,
                timeout_s=6.0,
                aio_sess=aio_sess,
            )
            if code == 200 and raw:
                html_text = raw.decode("utf-8", errors="replace")
                if "_wafchallengeid" not in html_text and "SlardarWAF" not in html_text:
                    m_uni = _UNIVERSAL_RE.search(html_text)
                    if m_uni:
                        uni = json.loads(m_uni.group(1))
                        scope = uni.get("__DEFAULT_SCOPE__", {})
                        if isinstance(scope, dict):
                            for lk in ("webapp.live-detail", "webapp.i18n.live-detail"):
                                ld = scope.get(lk)
                                if isinstance(ld, dict):
                                    lri = (
                                        ld.get("liveRoomUserInfo")
                                        or ld.get("roomInfo")
                                        or ld
                                    )
                                    lr_h = (
                                        lri.get("liveRoom")
                                        if isinstance(lri, dict)
                                        else None
                                    )
                                    if isinstance(lr_h, dict):
                                        if lr_h.get("status") == 4:
                                            return "", "offline"
                                        picked = extract_stream_url_from_live_room(
                                            lr_h,
                                            prefer_video=prefer_video,
                                            prefer_protocol=prefer_protocol,
                                            prefer_quality=prefer_quality,
                                        )
                                        if picked:
                                            return picked, ""
                    m_sigi = _SIGI_RE.search(html_text)
                    if m_sigi:
                        sigi = json.loads(m_sigi.group(1))
                        lmod = sigi.get("LiveRoom") if isinstance(sigi, dict) else None
                        if isinstance(lmod, dict):
                            lri = lmod.get("liveRoomUserInfo") or lmod
                            lr_s = (
                                lri.get("liveRoom")
                                if isinstance(lri, dict)
                                else None
                            )
                            picked = extract_stream_url_from_live_room(
                                lr_s,
                                prefer_video=prefer_video,
                                prefer_protocol=prefer_protocol,
                                prefer_quality=prefer_quality,
                            )
                            if picked:
                                return picked, ""
        except Exception:
            pass
    finally:
        if own_aio and aio_sess is not None:
            await aio_sess.close()

    # Tier 4: Fast `yt-dlp` fallback (12s cap)
    ytdlp_bin = find_ytdlp_binary()
    if not ytdlp_bin and getattr(sys, "frozen", False):
        if api_rate_limited:
            return "", "TikTok API temporarily rate-limited (HTTP 403)"
        return "", ""
    live_page = f"https://www.tiktok.com/@{clean}/live"
    cmd = [ytdlp_bin] if ytdlp_bin else [sys.executable, "-m", "yt_dlp"]
    cmd.extend(["--no-warnings", "--no-playlist", "-f", "b/best", "-g"])
    if _curl_requests is not None:
        cmd.extend(["--impersonate", "chrome"])
    if proxy:
        cmd.extend(["--proxy", proxy])
    if cookie_hdr:
        cmd.extend(["--add-header", f"Cookie:{cookie_hdr}"])
    cmd.append(live_page)

    def _run_ytdlp() -> tuple[str, str]:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=12,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    u = line.strip()
                    if u.startswith("http"):
                        return u, ""
            err_s = (proc.stderr or "").strip()
            if err_s:
                last_ln = err_s.splitlines()[-1].strip()
                if api_rate_limited and "not currently live" in last_ln.lower():
                    return "", "TikTok API temporarily rate-limited (HTTP 403 / WAF), please retry in a few seconds."
                return "", last_ln[:200]
        except subprocess.TimeoutExpired:
            return "", "yt-dlp timeout"
        except Exception as exc:
            return "", str(exc)[:160]
        if api_rate_limited:
            return "", "TikTok API temporarily rate-limited (HTTP 403)"
        return "", ""

    return await asyncio.to_thread(_run_ytdlp)


async def resolve_tiktok_stream_url(
    username: str,
    configured_proxy: str = "",
    session: aiohttp.ClientSession | None = None,
    known_room_id: str = "",
) -> str:
    """Resolve direct FLV/HLS stream URL for `@username` via Webcast JSON or `yt-dlp -g`."""
    url, _ = await resolve_tiktok_stream_url_detailed(
        username=username,
        configured_proxy=configured_proxy,
        session=session,
        known_room_id=known_room_id,
    )
    return url


def build_ffmpeg_record_cmd(
    ffmpeg_bin: str,
    input_source: str,
    segment_path: Path,
    mode_key: str,
    proxy_url: str | None = None,
) -> list[str]:
    cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y"]

    is_http = input_source.startswith(("http://", "https://"))
    if is_http:
        if proxy_url and proxy_url.lower().startswith(("http://", "https://")):
            cmd.extend(["-http_proxy", proxy_url])
        is_hls = ".m3u8" in input_source.lower().split("?", 1)[0]
        if is_hls:
            # Chunked HLS supports clean HTTP reconnect without corrupting container framing
            cmd.extend(
                [
                    "-reconnect",
                    "1",
                    "-reconnect_at_eof",
                    "1",
                    "-reconnect_on_network_error",
                    "1",
                    "-reconnect_delay_max",
                    "5",
                ]
            )
        # NOTE: For non-seekable live FLV, NEVER pass `-reconnect_streamed 1`!
        # Reconnecting mid-stream splices a new FLV header into the active demuxer,
        # causing endless `Packet mismatch` corruption. Instead let `-rw_timeout` exit cleanly
        # so `maintain_session_on_live()` spawns a fresh clean `.ts` segment within ~3s.
        cmd.extend(
            [
                "-rw_timeout",
                "15000000",
                "-user_agent",
                _HEADERS["User-Agent"],
                "-headers",
                "Referer: https://www.tiktok.com/\r\n",
            ]
        )

    cmd.extend(["-i", input_source])

    if mode_key == "mode_local_mp4":
        cmd.extend(["-c", "copy", "-f", "mpegts", str(segment_path)])
    elif mode_key == "mode_local_m4a":
        # Zero-transcode lossless AAC audio capture into crash-safe MPEG-TS segments
        cmd.extend(["-vn", "-c:a", "copy", "-f", "mpegts", str(segment_path)])
    else:
        cmd.extend(
            [
                "-vn",
                "-acodec",
                "libmp3lame",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                str(segment_path),
            ]
        )
    return cmd


def _unique_dest_path(dest_file: Path) -> Path:
    if not dest_file.exists():
        return dest_file
    stem = dest_file.stem
    suffix = dest_file.suffix
    parent = dest_file.parent
    idx = 1
    while True:
        cand = parent / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


def _compute_mux_timeout_seconds(segments: list[Path]) -> int:
    total_bytes = 0
    for p in segments:
        try:
            total_bytes += p.stat().st_size
        except OSError:
            pass
    total_mb = total_bytes / (1024 * 1024)
    # At least 180s, scaling up to 1800s (30 min) for multi-GB long streams
    return max(180, min(1800, int(total_mb * 1.5) + 180))


def _run_ffmpeg_mux(cmd: list[str], timeout_s: int, dest_file: Path) -> bool:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_s,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and dest_file.is_file() and dest_file.stat().st_size > 512:
            return True
        if proc.stderr:
            logger.warning(
                "FFmpeg mux returned %s for %s: %s",
                proc.returncode,
                dest_file.name,
                proc.stderr.decode("utf-8", errors="replace").strip()[-300:],
            )
    except subprocess.TimeoutExpired:
        logger.error("FFmpeg mux timed out after %ss for %s", timeout_s, dest_file)
    except OSError as exc:
        logger.error("FFmpeg mux OS error for %s: %s", dest_file, exc)
    return False


def finalize_segments_sync(
    ffmpeg_bin: str,
    segments: list[Path],
    dest_file: Path,
    mode_key: str,
) -> bool:
    """Merge 1..N recorded segments losslessly into `<SaveRoot>/<StreamerName>/<File>`."""
    valid = [p for p in segments if p.is_file() and p.stat().st_size > 512]
    if not valid:
        return False

    dest_file.parent.mkdir(parents=True, exist_ok=True)
    timeout_s = _compute_mux_timeout_seconds(valid)

    if len(valid) == 1 and mode_key == "mode_local_mp3":
        try:
            shutil.move(str(valid[0]), str(dest_file))
            return dest_file.is_file() and dest_file.stat().st_size > 512
        except OSError as exc:
            logger.error("Failed to move MP3 segment to %s: %s", dest_file, exc)
            return False

    if len(valid) == 1 and mode_key in ("mode_local_mp4", "mode_local_m4a"):
        extra_out = (
            ["-vn", "-c:a", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"]
            if mode_key == "mode_local_m4a"
            else ["-c", "copy", "-movflags", "+faststart"]
        )
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(valid[0]),
            *extra_out,
            str(dest_file),
        ]
        if _run_ffmpeg_mux(cmd, timeout_s, dest_file):
            return True
        # Resilient retry for streams cut off mid-packet
        retry_out = (
            ["-vn", "-c:a", "copy", "-movflags", "+faststart"]
            if mode_key == "mode_local_m4a"
            else ["-c", "copy", "-movflags", "+faststart"]
        )
        retry_cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-err_detect",
            "ignore_err",
            "-fflags",
            "+genpts+igndts",
            "-i",
            str(valid[0]),
            *retry_out,
            str(dest_file),
        ]
        return _run_ffmpeg_mux(retry_cmd, timeout_s, dest_file)

    concat_txt = valid[0].parent / "concat_list.txt"
    # Use POSIX forward slashes in concat demuxer list to avoid Windows backslash escaping issues
    lines = [
        "file '" + p.resolve().as_posix().replace("'", "'\\''") + "'"
        for p in valid
    ]
    concat_txt.write_text("\n".join(lines), encoding="utf-8")

    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_txt),
        "-c",
        "copy",
    ]
    if mode_key == "mode_local_mp4":
        cmd.extend(["-movflags", "+faststart"])
    elif mode_key == "mode_local_m4a":
        cmd.extend(["-vn", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"])
    cmd.append(str(dest_file))

    if _run_ffmpeg_mux(cmd, timeout_s, dest_file):
        return True

    # Resilient retry for multi-segment streams with corrupt boundary packets
    retry_cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-err_detect",
        "ignore_err",
        "-fflags",
        "+genpts+igndts",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_txt),
        "-c",
        "copy",
    ]
    if mode_key in ("mode_local_mp4", "mode_local_m4a"):
        if mode_key == "mode_local_m4a":
            retry_cmd.append("-vn")
        retry_cmd.extend(["-movflags", "+faststart"])
    retry_cmd.append(str(dest_file))
    return _run_ffmpeg_mux(retry_cmd, timeout_s, dest_file)


@dataclass
class LocalStartOutcome:
    ok: bool
    err_key: str = ""
    err_params: dict[str, str] = field(default_factory=dict)


@dataclass
class LocalRecordSession:
    session_id: str
    streamer_id: str
    username: str
    nickname: str
    mode_key: str               # "mode_local_mp3" | "mode_local_mp4"
    avatar_color: str
    avatar_path: str
    streamer_dir: Path          # `<录制根目录>\<主播名称>`
    work_dir: Path
    started_wall: datetime
    started_mono: float
    room_id: str = ""
    segments: list[Path] = field(default_factory=list)
    process: subprocess.Popen | None = None
    last_err_log: Path | None = None
    stopping: bool = False
    last_spawn_attempt: float = 0.0
    last_rate_check_mono: float = 0.0
    last_rate_check_bytes: int = 0
    low_rate_streak: int = 0
    low_rate_notified: bool = False

    def total_written_bytes(self) -> int:
        total = 0
        for seg in self.segments:
            try:
                if seg.is_file():
                    total += seg.stat().st_size
            except OSError:
                pass
        return total


class LocalRecorderManager:
    """Manages multi-stream concurrent hidden FFmpeg recording sessions with streamer subfolder output."""

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings
        self._sessions: dict[str, LocalRecordSession] = {}
        self._starting_ids: set[str] = set()
        self._short_duration_warnings: list[tuple[str, str]] = []

    def pop_short_duration_warnings(self) -> list[tuple[str, str]]:
        out = list(self._short_duration_warnings)
        self._short_duration_warnings.clear()
        return out

    def has_session(self, streamer_id: str) -> bool:
        return streamer_id in self._sessions or streamer_id in self._starting_ids

    def active_streamer_ids(self) -> list[str]:
        return list(self._sessions.keys())

    def total_written_bytes(self) -> int | None:
        if not self._sessions:
            return None
        return sum(s.total_written_bytes() for s in self._sessions.values())

    def has_any_session(self) -> bool:
        return bool(self._sessions)

    async def start_session_checked(
        self,
        streamer: Streamer,
        direct_source_override: str = "",
        prefetched_stream_url: str = "",
    ) -> LocalStartOutcome:
        """Fast start hidden FFmpeg recording into `<Root>/<Streamer>/` and report stderr on non-zero exit."""
        if streamer.id in self._sessions or streamer.id in self._starting_ids:
            return LocalStartOutcome(ok=True)
        self._starting_ids.add(streamer.id)
        try:
            return await self._start_session_checked_impl(
                streamer,
                direct_source_override=direct_source_override,
                prefetched_stream_url=prefetched_stream_url,
            )
        finally:
            self._starting_ids.discard(streamer.id)

    async def _start_session_checked_impl(
        self,
        streamer: Streamer,
        direct_source_override: str = "",
        prefetched_stream_url: str = "",
    ) -> LocalStartOutcome:

        ffmpeg_bin = find_ffmpeg_binary()
        if not ffmpeg_bin:
            return LocalStartOutcome(ok=False, err_key="err_ffmpeg_missing")

        raw_root = streamer.custom_save_dir.strip() or self._settings.save_dir.strip()
        resolved_root = resolve_configured_root_dir(raw_root)
        try:
            streamer_dir = await asyncio.to_thread(
                resolve_streamer_archive_dir,
                resolved_root,
                streamer.nickname,
                streamer.username,
                True,
            )
        except Exception:
            return LocalStartOutcome(
                ok=False,
                err_key="err_save_dir_invalid",
                err_params={"path": raw_root or str(resolved_root)},
            )

        # Disk space guard before starting recording
        for chk_dir in (streamer_dir, TEMP_SEGMENTS_DIR):
            free_mb = await asyncio.to_thread(get_free_disk_mb, chk_dir)
            if free_mb is not None and free_mb < MIN_START_FREE_MB:
                return LocalStartOutcome(
                    ok=False,
                    err_key="err_disk_space_low",
                    err_params={"path": str(chk_dir), "free_mb": f"{free_mb:.0f}"},
                )

        err_detail = ""
        use_prefetched = (
            self._settings.stream_protocol == "flv"
            and self._settings.stream_quality == "origin"
        )
        stream_url = (
            direct_source_override
            or (prefetched_stream_url if use_prefetched else "")
        ).strip()
        if not stream_url:
            stream_url, err_detail = await resolve_tiktok_stream_url_detailed(
                streamer.username,
                self._settings.proxy_url,
                mode_key=streamer.mode,
                known_room_id=streamer.room_id,
                tiktok_cookie=self._settings.tiktok_cookie,
                prefer_protocol=self._settings.stream_protocol,
                prefer_quality=self._settings.stream_quality,
            )

        if err_detail == "offline":
            return LocalStartOutcome(ok=False, err_key="err_manual_not_live")
        if err_detail == "login_required":
            return LocalStartOutcome(ok=False, err_key="err_local_login_required")

        if not stream_url:
            return LocalStartOutcome(
                ok=False,
                err_key="err_local_stream_url_failed",
                err_params={
                    "detail": f"\n{err_detail}" if err_detail else "",
                },
            )

        sid = str(uuid.uuid4())
        work_dir = TEMP_SEGMENTS_DIR / sid
        work_dir.mkdir(parents=True, exist_ok=True)

        sess = LocalRecordSession(
            session_id=sid,
            streamer_id=streamer.id,
            username=streamer.username,
            nickname=streamer.nickname,
            mode_key=streamer.mode,
            avatar_color=streamer.avatar_color,
            avatar_path=streamer.avatar_path,
            streamer_dir=streamer_dir,
            work_dir=work_dir,
            started_wall=datetime.now(),
            started_mono=time.monotonic(),
            room_id=streamer.room_id,
        )
        ok, spawn_err = await asyncio.to_thread(
            self._spawn_segment_process, sess, ffmpeg_bin, stream_url
        )
        if not ok:
            shutil.rmtree(work_dir, ignore_errors=True)
            return LocalStartOutcome(
                ok=False,
                err_key="err_ffmpeg_exit_nonzero",
                err_params={"code": "-1", "stderr": spawn_err or "Failed to spawn FFmpeg"},
            )

        # Quick startup health check (~0.6s): catch immediate FFmpeg non-zero exit (e.g. HLS 404)
        # If an HLS `.m3u8` URL failed immediately, automatically fall back to FLV once!
        def _is_hls_url(u: str) -> bool:
            return ".m3u8" in u.lower().split("?", 1)[0]

        for _attempt_idx in range(2):
            failed_rc: int | None = None
            for _ in range(12):
                await asyncio.sleep(0.05)
                proc = sess.process
                if proc is None:
                    break
                rc = proc.poll()
                if rc is not None:
                    if rc != 0:
                        failed_rc = int(rc)
                    break

            if failed_rc is None:
                break

            stderr_msg = await asyncio.to_thread(
                _read_err_log_tail, sess.last_err_log
            )
            if _attempt_idx == 0 and _is_hls_url(stream_url):
                logger.warning(
                    "HLS startup failed for @%s (rc=%s), falling back to FLV automatically.",
                    streamer.username,
                    failed_rc,
                )
                flv_url, _ = await resolve_tiktok_stream_url_detailed(
                    streamer.username,
                    self._settings.proxy_url,
                    mode_key=streamer.mode,
                    known_room_id=streamer.room_id,
                    tiktok_cookie=self._settings.tiktok_cookie,
                    prefer_protocol="flv",
                    prefer_quality=self._settings.stream_quality,
                )
                if flv_url and flv_url != stream_url:
                    stream_url = flv_url
                    sess.segments.clear()
                    ok2, spawn_err2 = await asyncio.to_thread(
                        self._spawn_segment_process, sess, ffmpeg_bin, stream_url
                    )
                    if ok2:
                        continue
                    stderr_msg = spawn_err2 or stderr_msg

            shutil.rmtree(work_dir, ignore_errors=True)
            return LocalStartOutcome(
                ok=False,
                err_key="err_ffmpeg_exit_nonzero",
                err_params={"code": str(failed_rc), "stderr": stderr_msg},
            )

        self._sessions[streamer.id] = sess
        return LocalStartOutcome(ok=True)

    async def start_session(
        self,
        streamer: Streamer,
        direct_source_override: str = "",
    ) -> bool:
        outcome = await self.start_session_checked(
            streamer, direct_source_override=direct_source_override
        )
        return outcome.ok

    def _spawn_segment_process(
        self, sess: LocalRecordSession, ffmpeg_bin: str, stream_url: str
    ) -> tuple[bool, str]:
        idx = len(sess.segments)
        ext = "ts" if sess.mode_key in ("mode_local_mp4", "mode_local_m4a") else "mp3"
        seg_path = sess.work_dir / f"seg_{idx:03d}.{ext}"
        err_log_path = sess.work_dir / f"ffmpeg_{idx:03d}.err.log"
        is_http = stream_url.startswith(("http://", "https://"))
        proxy = (
            resolve_proxy_url(self._settings.proxy_url) if is_http else None
        )
        cmd = build_ffmpeg_record_cmd(
            ffmpeg_bin=ffmpeg_bin,
            input_source=stream_url,
            segment_path=seg_path,
            mode_key=sess.mode_key,
            proxy_url=proxy,
        )
        env = None
        if proxy:
            env = os.environ.copy()
            env["http_proxy"] = proxy
            env["https_proxy"] = proxy
            env["HTTP_PROXY"] = proxy
            env["HTTPS_PROXY"] = proxy

        err_fh = None
        try:
            err_fh = open(err_log_path, "wb")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=err_fh,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            _assign_process_to_job(proc)
            sess.process = proc
            sess.last_err_log = err_log_path
            sess.segments.append(seg_path)
            sess.last_spawn_attempt = time.monotonic()
            return True, ""
        except Exception as exc:
            return False, str(exc)
        finally:
            if err_fh is not None:
                try:
                    err_fh.close()
                except Exception:
                    pass

    def check_low_disk_sessions(self) -> list[tuple[str, str, float]]:
        """Check active sessions' target & temp drives; return sessions below `MIN_ACTIVE_FREE_MB`."""
        low: list[tuple[str, str, float]] = []
        temp_free = get_free_disk_mb(TEMP_SEGMENTS_DIR)
        for sid, sess in list(self._sessions.items()):
            if sess.stopping:
                continue
            if temp_free is not None and temp_free < MIN_ACTIVE_FREE_MB:
                low.append((sid, str(TEMP_SEGMENTS_DIR), temp_free))
                continue
            dest_free = get_free_disk_mb(sess.streamer_dir)
            if dest_free is not None and dest_free < MIN_ACTIVE_FREE_MB:
                low.append((sid, str(sess.streamer_dir), dest_free))
        return low

    def check_stalled_sessions(self) -> list[tuple[str, str, float]]:
        """
        Detect active recordings whose sustained write rate is abnormally low
        (<25 KB/s for MP4 video or <2 KB/s for audio across two consecutive 30s windows).
        Returns `[(streamer_id, display_name, avg_KB_per_sec), ...]` once per session.
        """
        now = time.monotonic()
        stalled: list[tuple[str, str, float]] = []
        for sid, sess in list(self._sessions.items()):
            if sess.stopping or sess.low_rate_notified:
                continue
            if sess.process is None or sess.process.poll() is not None:
                continue
            cur_bytes = sess.total_written_bytes()
            if sess.last_rate_check_mono <= 0.0:
                sess.last_rate_check_mono = now
                sess.last_rate_check_bytes = cur_bytes
                continue
            dt = now - sess.last_rate_check_mono
            if dt < 15.0:
                continue
            delta_kb = max(0.0, (cur_bytes - sess.last_rate_check_bytes) / 1024.0)
            rate_kbps = delta_kb / dt
            sess.last_rate_check_mono = now
            sess.last_rate_check_bytes = cur_bytes

            min_kbps = 65.0 if sess.mode_key == "mode_local_mp4" else 2.0
            if rate_kbps < min_kbps:
                sess.low_rate_streak += 1
                if sess.low_rate_streak >= 2:
                    sess.low_rate_notified = True
                    stalled.append((sid, sess.nickname or sess.username, rate_kbps))
            else:
                sess.low_rate_streak = 0
        return stalled

    async def check_unexpected_exits(self) -> list[tuple[str, int, str]]:
        """
        Inspect active FFmpeg sessions; if a process exited with non-zero code
        before writing meaningful media data (<= 1024 bytes), abort session and return
        `[(streamer_id, returncode, stderr_text), ...]` so UI alerts immediately.
        """
        failed: list[tuple[str, int, str]] = []
        for sid in list(self._sessions.keys()):
            sess = self._sessions.get(sid)
            if sess is None or sess.stopping or sess.process is None:
                continue
            rc = sess.process.poll()
            if rc is not None and rc != 0:
                if sess.total_written_bytes() <= 1024:
                    self._sessions.pop(sid, None)
                    stderr_msg = await asyncio.to_thread(
                        _read_err_log_tail, sess.last_err_log
                    )
                    await asyncio.to_thread(
                        shutil.rmtree, sess.work_dir, True
                    )
                    failed.append((sid, int(rc), stderr_msg))
        return failed

    async def maintain_session_on_live(self, streamer: Streamer) -> None:
        sess = self._sessions.get(streamer.id)
        if sess is None or sess.stopping:
            return
        if sess.process is not None and sess.process.poll() is None:
            return

        now = time.monotonic()
        if (now - sess.last_spawn_attempt) < 3.0:
            return
        # Update timestamp before network call to avoid hammering API if stream resolution fails
        sess.last_spawn_attempt = now

        ffmpeg_bin = find_ffmpeg_binary()
        if not ffmpeg_bin:
            return
        stream_url, _ = await resolve_tiktok_stream_url_detailed(
            sess.username,
            self._settings.proxy_url,
            mode_key=sess.mode_key,
            known_room_id=streamer.room_id or sess.room_id,
            tiktok_cookie=self._settings.tiktok_cookie,
            prefer_protocol=self._settings.stream_protocol,
            prefer_quality=self._settings.stream_quality,
        )
        if stream_url:
            await asyncio.to_thread(
                self._spawn_segment_process, sess, ffmpeg_bin, stream_url
            )

    async def stop_and_finalize(
        self, streamer_id: str
    ) -> RecordingRecord | None:
        """Stop FFmpeg, merge segments directly into `<录制根目录>/<主播名称>/`, and return record."""
        sess = self._sessions.pop(streamer_id, None)
        if sess is None:
            return None
        sess.stopping = True

        def _stop_and_mux() -> RecordingRecord | None:
            proc = sess.process
            if proc is not None and proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write(b"q\n")
                        proc.stdin.flush()
                        proc.stdin.close()
                    proc.wait(timeout=6.0)
                except Exception:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3.0)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=3.0)
                        except Exception:
                            pass

            ended_wall = datetime.now()
            elapsed_secs = max(1, int(time.monotonic() - sess.started_mono))

            ffmpeg_bin = find_ffmpeg_binary()
            ext = (
                "mp4"
                if sess.mode_key == "mode_local_mp4"
                else ("m4a" if sess.mode_key == "mode_local_m4a" else "mp3")
            )
            # Re-compute subfolder using latest sanitized nickname in case nickname auto-filled mid-stream
            final_dir = sess.streamer_dir
            final_dir.mkdir(parents=True, exist_ok=True)

            safe_nick = sanitize_streamer_folder_name(
                sess.nickname, fallback_username=sess.username
            )
            stamp = sess.started_wall.strftime("%Y%m%d_%H%M%S")
            dest_file = _unique_dest_path(final_dir / f"{safe_nick}_{stamp}.{ext}")

            has_valid_segments = any(
                p.is_file() and p.stat().st_size > 512 for p in sess.segments
            )
            mux_ok = False
            if ffmpeg_bin and has_valid_segments:
                mux_ok = finalize_segments_sync(
                    ffmpeg_bin, sess.segments, dest_file, sess.mode_key
                )

            if mux_ok or not has_valid_segments:
                shutil.rmtree(sess.work_dir, ignore_errors=True)
            else:
                logger.error(
                    "Segment finalization failed for @%s; preserving raw segments in %s",
                    sess.username,
                    sess.work_dir,
                )

            if not mux_ok:
                return None

            # Probe true media duration via ffprobe so history reflects real playable length
            probed_secs = probe_media_duration_seconds(ffmpeg_bin, dest_file)
            final_dur_secs = (
                max(1, int(round(probed_secs)))
                if probed_secs is not None and probed_secs > 0
                else elapsed_secs
            )
            if (
                elapsed_secs >= 180
                and probed_secs is not None
                and probed_secs < elapsed_secs * 0.70
            ):
                logger.warning(
                    "Short media duration for @%s: media=%.1fs vs wall=%ds (%s)",
                    sess.username,
                    probed_secs,
                    elapsed_secs,
                    dest_file.name,
                )
                self._short_duration_warnings.append(
                    (
                        format_duration_hms(final_dur_secs),
                        format_duration_hms(elapsed_secs),
                    )
                )

            abs_file = os.path.abspath(os.path.normpath(str(dest_file)))
            abs_folder = os.path.abspath(os.path.normpath(os.path.dirname(abs_file)))
            return RecordingRecord(
                id=sess.session_id,
                nickname=sess.nickname,
                username=sess.username,
                engine="LOCAL",
                file_format=ext.upper(),
                mode=sess.mode_key,
                started_at=sess.started_wall.strftime("%Y-%m-%d %H:%M:%S"),
                ended_at=ended_wall.strftime("%Y-%m-%d %H:%M:%S"),
                duration=format_duration_hms(final_dur_secs),
                file_path=abs_file,
                folder_path=abs_folder,
                avatar_color=sess.avatar_color,
                avatar_path=sess.avatar_path,
            )

        return await asyncio.to_thread(_stop_and_mux)

    async def stop_all(self) -> list[RecordingRecord]:
        records: list[RecordingRecord] = []
        for sid in list(self._sessions.keys()):
            rec = await self.stop_and_finalize(sid)
            if rec is not None:
                records.append(rec)
        return records
