"""Lightweight async TikTok profile, LIVE status & `create_time` fetcher (zero headless browsers)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import email.utils
import html as html_lib
import json
import os
from pathlib import Path
import re
import time
import urllib.parse
import urllib.request

import aiohttp
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

try:
    from curl_cffi import requests as _curl_requests
except Exception:
    _curl_requests = None

from .models import AVATAR_CACHE_DIR, extract_tiktok_username


_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "ja,zh-CN;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

_UNIVERSAL_RE = re.compile(
    r'<script[^>]+id=["\']__UNIVERSAL_DATA_FOR_REHYDRATION__["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_SIGI_RE = re.compile(
    r'<script[^>]+id=["\']SIGI_STATE["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


def normalize_tiktok_cookie(raw_cookie: str = "") -> str:
    """
    Normalize user-supplied TikTok Cookie / sessionid into a clean HTTP `Cookie` header value.
    Accepts raw `sessionid` value (no '='), `sessionid=...`, or full `Cookie: ...` header string.
    """
    s = (raw_cookie or "").strip()
    if not s:
        return ""
    if s.lower().startswith("cookie:"):
        s = s[7:].strip()
    # Strip newlines/CR to keep HTTP header strictly valid
    s = s.replace("\r", "").replace("\n", "").strip()
    if not s:
        return ""
    if "=" not in s:
        return f"sessionid={s}"
    return s


def resolve_proxy_url(configured_proxy: str = "") -> str | None:
    """Resolve explicit proxy or Windows system proxy; support 'direct'/'none' to bypass."""
    raw = configured_proxy.strip()
    if raw:
        if raw.lower() in ("direct", "none", "off"):
            return None
        if "://" not in raw:
            return f"http://{raw}"
        return raw

    try:
        proxies = urllib.request.getproxies()
        proxy = proxies.get("https") or proxies.get("http")
        if proxy:
            if "://" not in proxy:
                proxy = f"http://{proxy}"
            return proxy
    except Exception:
        pass
    return None


def _is_valid_room_id(value: object) -> bool:
    if value is None:
        return False
    s = str(value).strip()
    return bool(s) and s not in ("0", "None", "null", "false")


def _normalize_unix_seconds(raw_ts: object) -> int:
    """Normalize Unix timestamp (int/str, seconds or milliseconds) to integer seconds."""
    if raw_ts is None:
        return 0
    try:
        val = int(float(str(raw_ts).strip()))
        if val <= 0:
            return 0
        # Convert milliseconds -> seconds if needed
        if val > 10_000_000_000:
            val //= 1000
        return val if val > 1_500_000_000 else 0
    except (ValueError, TypeError):
        return 0


def _parse_http_date_seconds(date_hdr: str) -> int:
    if not date_hdr:
        return 0
    try:
        dt = email.utils.parsedate_to_datetime(date_hdr)
        return _normalize_unix_seconds(int(dt.timestamp()))
    except Exception:
        return 0


def extract_stream_url_from_live_room(
    lr_obj: object,
    prefer_video: bool = True,
    prefer_protocol: str = "flv",
    prefer_quality: str = "origin",
) -> str:
    """
    Extract direct HTTP FLV / HLS stream URL from TikTok `liveRoom` or Webcast `room` object.
    Defaults to FLV because many TikTok live rooms return HTTP 404 on HLS `.m3u8` URLs.
    """
    if not isinstance(lr_obj, dict):
        return ""

    proto_order = ("flv", "hls") if prefer_protocol == "flv" else ("hls", "flv")

    if prefer_quality == "sd":
        base_q = ["sd", "ld", "hd", "hd_60", "origin", "uhd", "uhd_60"]
        map_q = ("SD1", "SD2", "HD1", "FULL_HD1", "ORIGIN", "ORIGION")
    elif prefer_quality == "hd":
        base_q = ["hd_60", "hd", "origin", "uhd_60", "uhd", "sd", "ld"]
        map_q = ("HD1", "FULL_HD1", "ORIGIN", "ORIGION", "SD1", "SD2")
    else:
        base_q = ["origin", "uhd_60", "uhd", "hd_60", "hd", "sd", "ld"]
        map_q = ("ORIGIN", "ORIGION", "FULL_HD1", "HD1", "SD1", "SD2")

    def _pick_from_sdk_json(raw_sd: object) -> str:
        if not isinstance(raw_sd, str) or not raw_sd.strip():
            return ""
        try:
            sd = json.loads(raw_sd)
        except Exception:
            return ""
        qualities = sd.get("data")
        if not isinstance(qualities, dict) or not qualities:
            return ""
        ordered_keys = list(base_q)
        for k in qualities.keys():
            if k not in ordered_keys and k != "ao":
                ordered_keys.append(k)
        if "ao" in qualities:
            ordered_keys.append("ao")

        for q_key in ordered_keys:
            if prefer_video and q_key == "ao" and len(qualities) > 1:
                continue
            q_blk = qualities.get(q_key)
            if not isinstance(q_blk, dict):
                continue
            for branch in ("main", "backup"):
                b_obj = q_blk.get(branch)
                if not isinstance(b_obj, dict):
                    continue
                for proto in proto_order:
                    u = b_obj.get(proto)
                    if isinstance(u, str) and u.startswith(("http://", "https://")):
                        return u
        return ""

    sd_outer = ((lr_obj.get("streamData") or {}).get("pull_data") or {}).get(
        "stream_data"
    )
    picked = _pick_from_sdk_json(sd_outer)
    if picked:
        return picked

    su = lr_obj.get("streamUrl") or lr_obj.get("stream_url")
    if isinstance(su, dict):
        sdk_str = (
            (su.get("live_core_sdk_data") or {}).get("pull_data") or {}
        ).get("stream_data")
        picked = _pick_from_sdk_json(sdk_str)
        if picked:
            return picked

        def _pick_hls() -> str:
            hls_map = su.get("hls_pull_url_map")
            if isinstance(hls_map, dict):
                for k in (*map_q, *hls_map.keys()):
                    u = hls_map.get(k)
                    if isinstance(u, str) and u.startswith(("http://", "https://")):
                        return u
            hls_u = su.get("hls_pull_url")
            if isinstance(hls_u, str) and hls_u.startswith(("http://", "https://")):
                return hls_u
            return ""

        def _pick_flv() -> str:
            flv_map = su.get("flv_pull_url")
            if isinstance(flv_map, dict):
                for k in (*map_q, *flv_map.keys()):
                    u = flv_map.get(k)
                    if isinstance(u, str) and u.startswith(("http://", "https://")):
                        return u
            rtmp_u = su.get("rtmp_pull_url")
            if isinstance(rtmp_u, str) and rtmp_u.startswith(("http://", "https://")):
                return rtmp_u
            return ""

        pickers = (_pick_flv, _pick_hls) if prefer_protocol == "flv" else (_pick_hls, _pick_flv)
        for fn in pickers:
            u = fn()
            if u:
                return u

    return ""


def save_cropped_avatar_96(raw_bytes: bytes, dest_path: Path) -> bool:
    """Center-crop and smooth-scale avatar bytes to 96x96 PNG via C++ QImage."""
    img = QImage.fromData(raw_bytes)
    if img.isNull():
        return False
    w, h = img.width(), img.height()
    side = min(w, h)
    if side <= 0:
        return False
    cropped = img.copy((w - side) // 2, (h - side) // 2, side, side)
    scaled = cropped.scaled(
        96,
        96,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".png.tmp")
    ok = scaled.save(str(tmp_path), "PNG")
    if ok and tmp_path.is_file():
        try:
            os.replace(str(tmp_path), str(dest_path))
            return True
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return False
    return False


@dataclass
class TikTokProbeResult:
    ok: bool
    username: str
    probe_status: str = "offline"   # "live" | "away" | "offline"
    display_name: str = ""
    avatar_url: str = ""
    room_id: str = ""
    room_title: str = ""
    create_time: int = 0            # Live session start Unix timestamp (seconds)
    server_now: int = 0             # TikTok server Unix timestamp (seconds)
    stream_url: str = ""            # Pre-extracted direct HTTP FLV/HLS URL when live
    last_room_id: str = ""          # Most recent room_id (even when offline)
    last_start_time: int = 0        # Most recent stream start Unix timestamp (seconds)
    last_finish_time: int = 0       # Most recent stream finish Unix timestamp (seconds)
    last_room_title: str = ""       # Most recent room title
    not_found: bool = False
    error: str = ""
    retry_after: float = 0.0        # Suggested delay (seconds) when paced/rate-limited


class TikTokHttpClient:
    """Lightweight HTTP client for TikTok metadata, live status & `create_time`."""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._cffi_session: Any = None

    def _ensure_cffi_session(self):
        if _curl_requests is None:
            return None
        if self._cffi_session is None:
            async_cls = getattr(_curl_requests, "AsyncSession", None)
            if async_cls is not None:
                self._cffi_session = async_cls(
                    impersonate="chrome",
                    max_clients=8,
                )
        return self._cffi_session

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(
                limit=6,
                ttl_dns_cache=300,
                enable_cleanup_closed=True,
            )
            timeout = aiohttp.ClientTimeout(total=14, connect=8)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                headers=_HEADERS,
                cookie_jar=aiohttp.CookieJar(),
            )
        return self._session

    async def close(self) -> None:
        if self._cffi_session is not None:
            try:
                await self._cffi_session.close()
            except Exception:
                pass
            self._cffi_session = None
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _get_with_retry(
        self,
        url: str,
        proxy: str | None,
        headers: dict | None = None,
        total_timeout: float = 12.0,
        retries: int = 2,
        retry_on_403: bool = False,
    ) -> tuple[int, str, bytes, int]:
        last_exc: Exception | None = None
        attempts = max(1, int(retries))
        proxies = {"http": proxy, "https": proxy} if proxy else None
        for attempt in range(attempts):
            try:
                if _curl_requests is not None:
                    req_headers = dict(headers) if headers else None
                    cffi_sess = self._ensure_cffi_session()
                    if cffi_sess is not None:
                        resp = await cffi_sess.get(
                            url,
                            proxies=proxies,
                            headers=req_headers,
                            allow_redirects=True,
                            timeout=total_timeout,
                        )
                    else:
                        def _do_cffi_get():
                            return _curl_requests.get(
                                url,
                                proxies=proxies,
                                headers=req_headers,
                                impersonate="chrome",
                                allow_redirects=True,
                                timeout=total_timeout,
                            )

                        resp = await asyncio.to_thread(_do_cffi_get)
                    status = int(resp.status_code)
                    final_url = str(resp.url)
                    raw = bytes(resp.content or b"")
                    hdr_ts = _parse_http_date_seconds(
                        resp.headers.get("date", "")
                        or resp.headers.get("Date", "")
                    )
                    if status == 403:
                        # Reset shared cffi session on 403 so a WAF-flagged cookie doesn't poison subsequent polls
                        if self._cffi_session is not None:
                            old_sess = self._cffi_session
                            self._cffi_session = None
                            try:
                                await old_sess.close()
                            except Exception:
                                pass
                        if retry_on_403 and attempt + 1 < attempts:
                            await asyncio.sleep(0.45 * (attempt + 1))
                            continue
                    return status, final_url, raw, hdr_ts

                session = await self._ensure_session()
                async with session.get(
                    url,
                    proxy=proxy,
                    headers=headers,
                    allow_redirects=True,
                    timeout=aiohttp.ClientTimeout(
                        total=total_timeout, connect=min(6.0, total_timeout)
                    ),
                ) as resp:
                    raw = await resp.read()
                    hdr_ts = _parse_http_date_seconds(resp.headers.get("Date", ""))
                    if resp.status == 403 and retry_on_403 and attempt + 1 < attempts:
                        await asyncio.sleep(0.45 * (attempt + 1))
                        continue
                    return resp.status, str(resp.url), raw, hdr_ts
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_exc = exc
                # Reset persistent cffi session on transport error (e.g. after TUN/proxy node switch)
                if self._cffi_session is not None:
                    old_sess = self._cffi_session
                    self._cffi_session = None
                    try:
                        await old_sess.close()
                    except Exception:
                        pass
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.45)
        assert last_exc is not None
        raise last_exc

    async def check_connectivity(self, configured_proxy: str = "") -> bool:
        """Check TikTok reachability via lightweight webcast endpoint (does NOT touch www.tiktok.com rate limit)."""
        proxy = resolve_proxy_url(configured_proxy)
        try:
            code, _, _, _ = await self._get_with_retry(
                "https://webcast.tiktok.com/webcast/room/check_alive/?aid=1988&region=JP&room_ids=0",
                proxy=proxy,
                headers={"Accept": "application/json"},
                total_timeout=8.0,
                retries=1,
            )
            return code < 500
        except Exception:
            return False

    async def _check_webcast_alive(
        self, room_id: str, proxy: str | None
    ) -> bool | None:
        if not _is_valid_room_id(room_id):
            return None
        url = (
            f"https://webcast.tiktok.com/webcast/room/check_alive/"
            f"?aid=1988&region=JP&room_ids={room_id}"
        )
        try:
            code, _, raw, _ = await self._get_with_retry(
                url,
                proxy=proxy,
                headers={"Accept": "application/json"},
                total_timeout=7.0,
            )
            if code != 200:
                return None
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            items = payload.get("data")
            if isinstance(items, list) and items:
                alive_val = items[0].get("alive")
                if isinstance(alive_val, bool):
                    return alive_val
        except Exception:
            pass
        return None

    async def fetch_webcast_room_info(
        self,
        room_id: str,
        proxy: str | None,
        prefer_video: bool = True,
        total_timeout: float = 7.0,
        cookie_header: str = "",
    ) -> dict | None:
        """
        Query `webcast.tiktok.com/webcast/room/info/` (no WAF, no 403 burst limit):
        returns authoritative `probe_status`, `create_time`, `server_now`, `room_title`,
        `display_name`, `avatar_url`, and direct `stream_url`.
        """
        if not _is_valid_room_id(room_id):
            return None
        url = f"https://webcast.tiktok.com/webcast/room/info/?aid=1988&room_id={room_id}"
        hdrs = {"Accept": "application/json, text/plain, */*"}
        if cookie_header:
            hdrs["Cookie"] = cookie_header
        try:
            code, _, raw, hdr_ts = await self._get_with_retry(
                url,
                proxy=proxy,
                headers=hdrs,
                total_timeout=total_timeout,
                retries=2,
            )
            if code != 200 or not raw:
                return None
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(payload, dict):
                return None
            if payload.get("status_code") in (4003110, 20003):
                return {
                    "login_required": True,
                    "status_code": int(payload.get("status_code") or 0),
                }
            r_data = payload.get("data")
            if not isinstance(r_data, dict):
                return None

            extra_now = _normalize_unix_seconds(
                (payload.get("extra") or {}).get("now")
                if isinstance(payload.get("extra"), dict)
                else 0
            )
            server_now = extra_now or hdr_ts

            st_code = r_data.get("status")
            if st_code == 2:
                probe_status = "live"
            elif st_code == 3:
                probe_status = "away"
            elif st_code == 4:
                probe_status = "offline"
            else:
                return None

            ct = _normalize_unix_seconds(
                r_data.get("create_time")
                or r_data.get("startTime")
                or r_data.get("createTime")
            )
            ft = _normalize_unix_seconds(
                r_data.get("finish_time")
                or r_data.get("finishTime")
            )
            title = r_data.get("title")
            room_title = (
                html_lib.unescape(title).strip()
                if isinstance(title, str) and title.strip()
                else ""
            )

            display_name = ""
            avatar_url = ""
            owner = r_data.get("owner")
            if isinstance(owner, dict):
                nick = owner.get("nickname")
                if isinstance(nick, str) and nick.strip():
                    display_name = html_lib.unescape(nick).strip()
                for av_key in ("avatar_medium", "avatar_thumb", "avatar_large"):
                    av_obj = owner.get(av_key)
                    if isinstance(av_obj, dict):
                        url_list = av_obj.get("url_list")
                        if isinstance(url_list, list) and url_list:
                            first_u = url_list[0]
                            if isinstance(first_u, str) and first_u.startswith("http"):
                                avatar_url = first_u
                                break

            stream_url = ""
            if probe_status != "offline":
                stream_url = extract_stream_url_from_live_room(
                    r_data, prefer_video=prefer_video
                )

            rid_clean = str(room_id).strip()
            return {
                "probe_status": probe_status,
                "room_id": rid_clean if probe_status != "offline" else "",
                "room_title": room_title if probe_status != "offline" else "",
                "create_time": ct if probe_status != "offline" else 0,
                "last_room_id": rid_clean,
                "last_start_time": ct,
                "last_finish_time": ft if probe_status == "offline" else 0,
                "last_room_title": room_title,
                "server_now": server_now,
                "display_name": display_name,
                "avatar_url": avatar_url,
                "stream_url": stream_url,
            }
        except asyncio.CancelledError:
            raise
        except Exception:
            return None

    async def _fetch_oembed_nickname(
        self, username: str, proxy: str | None
    ) -> str:
        """Lightweight oembed fallback to resolve creator nickname even if api-live is throttled."""
        url = f"https://www.tiktok.com/oembed?url=https://www.tiktok.com/@{username}"
        try:
            code, _, raw, _ = await self._get_with_retry(
                url,
                proxy=proxy,
                headers={"Accept": "application/json"},
                total_timeout=6.0,
                retries=1,
            )
            if code == 200 and raw:
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(payload, dict):
                    name = payload.get("author_name")
                    if isinstance(name, str) and name.strip():
                        return html_lib.unescape(name).strip()
        except Exception:
            pass
        return ""

    async def _probe_via_api_live_room(
        self,
        username: str,
        proxy: str | None,
        total_timeout: float = 6.5,
        retries: int = 2,
        prefer_video: bool = True,
        is_priority: bool = False,
        cookie_header: str = "",
    ) -> dict | None:
        url = (
            f"https://www.tiktok.com/api-live/user/room/"
            f"?aid=1988&sourceType=54&uniqueId={username}"
        )
        eff_retries = max(retries, 3) if is_priority else max(retries, 2)
        hdrs = {"Accept": "application/json, text/plain, */*"}
        if cookie_header:
            hdrs["Cookie"] = cookie_header
        code, _, raw, hdr_ts = await self._get_with_retry(
            url,
            proxy=proxy,
            headers=hdrs,
            total_timeout=total_timeout,
            retries=eff_retries,
            retry_on_403=True,
        )
        if code == 403:
            return {"rate_limited": True, "retry_after": 12.0}
        if code != 200 or not raw:
            return None
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            return None

        extra_now = _normalize_unix_seconds(
            (payload.get("extra") or {}).get("now")
            if isinstance(payload.get("extra"), dict)
            else 0
        )
        resp_server_now = extra_now or hdr_ts

        status_code = payload.get("statusCode")
        data = payload.get("data")
        if status_code == 19881007 or data is None:
            return {"api_user_missing": True, "server_now": resp_server_now}
        if not isinstance(data, dict):
            return None

        extracted = {
            "found_payload": True,
            "not_found": False,
            "display_name": "",
            "avatar_url": "",
            "user_room_id": "",
            "live_room_id": "",
            "live_status_code": None,
            "user_status_code": None,
            "room_title": "",
            "create_time": 0,
            "server_now": resp_server_now,
            "stream_url": "",
            "prefer_video": prefer_video,
        }
        self._consume_live_room_info(data, extracted)
        if extracted["display_name"]:
            extracted["display_name"] = html_lib.unescape(
                extracted["display_name"]
            ).strip()
        if extracted["room_title"]:
            extracted["room_title"] = html_lib.unescape(
                extracted["room_title"]
            ).strip()
        return extracted

    def _parse_hydration_html(
        self, html_text: str, username: str, server_now: int = 0
    ) -> dict:
        extracted = {
            "found_payload": False,
            "not_found": False,
            "display_name": "",
            "avatar_url": "",
            "user_room_id": "",
            "live_room_id": "",
            "live_status_code": None,
            "user_status_code": None,
            "room_title": "",
            "create_time": 0,
            "server_now": server_now,
            "stream_url": "",
            "prefer_video": True,
        }

        m_uni = _UNIVERSAL_RE.search(html_text)
        if m_uni:
            try:
                uni_data = json.loads(m_uni.group(1))
                scope = uni_data.get("__DEFAULT_SCOPE__", {})
                if isinstance(scope, dict):
                    u_detail = scope.get("webapp.user-detail")
                    if isinstance(u_detail, dict):
                        extracted["found_payload"] = True
                        status_code = u_detail.get("statusCode")
                        if status_code in (10202, 10221, 10222):
                            extracted["not_found"] = True
                        u_info = u_detail.get("userInfo") or {}
                        user_obj = (
                            u_info.get("user") if isinstance(u_info, dict) else None
                        )
                        if isinstance(user_obj, dict):
                            extracted["display_name"] = (
                                user_obj.get("nickname") or extracted["display_name"]
                            )
                            extracted["avatar_url"] = (
                                user_obj.get("avatarMedium")
                                or user_obj.get("avatarLarger")
                                or user_obj.get("avatarThumb")
                                or extracted["avatar_url"]
                            )
                            rid = user_obj.get("roomId")
                            if _is_valid_room_id(rid):
                                extracted["user_room_id"] = str(rid).strip()
                            if isinstance(user_obj.get("status"), int):
                                extracted["user_status_code"] = user_obj.get("status")
                            # NOTE: Do NOT read `user_obj.get("create_time")` here — that is the
                            # TikTok account registration timestamp, NOT the live stream start time!
                            ct = _normalize_unix_seconds(
                                user_obj.get("roomCreateTime")
                            )
                            if ct > 0:
                                extracted["create_time"] = ct

                    for live_key in ("webapp.live-detail", "webapp.i18n.live-detail"):
                        l_detail = scope.get(live_key)
                        if isinstance(l_detail, dict):
                            extracted["found_payload"] = True
                            lr_info = (
                                l_detail.get("liveRoomUserInfo")
                                or l_detail.get("roomInfo")
                                or l_detail
                            )
                            self._consume_live_room_info(lr_info, extracted)
            except Exception:
                pass

        m_sigi = _SIGI_RE.search(html_text)
        if m_sigi:
            try:
                sigi_data = json.loads(m_sigi.group(1))
                if isinstance(sigi_data, dict):
                    live_mod = sigi_data.get("LiveRoom")
                    if isinstance(live_mod, dict):
                        extracted["found_payload"] = True
                        lr_info = live_mod.get("liveRoomUserInfo") or live_mod
                        self._consume_live_room_info(lr_info, extracted)

                    user_mod = sigi_data.get("UserModule")
                    if isinstance(user_mod, dict):
                        users = user_mod.get("users") or {}
                        if isinstance(users, dict) and users:
                            extracted["found_payload"] = True
                            u_obj = users.get(username) or users.get(username.lower())
                            if u_obj is None:
                                u_obj = next(iter(users.values()), None)
                            if isinstance(u_obj, dict):
                                extracted["display_name"] = (
                                    u_obj.get("nickname") or extracted["display_name"]
                                )
                                extracted["avatar_url"] = (
                                    u_obj.get("avatarMedium")
                                    or u_obj.get("avatarLarger")
                                    or u_obj.get("avatarThumb")
                                    or extracted["avatar_url"]
                                )
                                rid = u_obj.get("roomId")
                                if _is_valid_room_id(rid):
                                    extracted["user_room_id"] = str(rid).strip()
            except Exception:
                pass

        if extracted["display_name"]:
            extracted["display_name"] = html_lib.unescape(
                extracted["display_name"]
            ).strip()
        if extracted["room_title"]:
            extracted["room_title"] = html_lib.unescape(
                extracted["room_title"]
            ).strip()
        return extracted

    @staticmethod
    def _consume_live_room_info(lr_info: object, extracted: dict) -> None:
        if not isinstance(lr_info, dict):
            return
        u_obj = lr_info.get("user")
        if isinstance(u_obj, dict):
            extracted["display_name"] = (
                u_obj.get("nickname") or extracted["display_name"]
            )
            extracted["avatar_url"] = (
                u_obj.get("avatarThumb")
                or u_obj.get("avatarMedium")
                or u_obj.get("avatarLarger")
                or extracted["avatar_url"]
            )
            rid = u_obj.get("roomId")
            if _is_valid_room_id(rid):
                extracted["user_room_id"] = str(rid).strip()
            if isinstance(u_obj.get("status"), int):
                extracted["user_status_code"] = u_obj.get("status")

        lr_obj = lr_info.get("liveRoom")
        if isinstance(lr_obj, dict):
            if isinstance(lr_obj.get("status"), int):
                extracted["live_status_code"] = lr_obj.get("status")
            title = lr_obj.get("title")
            if isinstance(title, str) and title.strip():
                extracted["room_title"] = title.strip()
            l_rid = lr_obj.get("roomId")
            if _is_valid_room_id(l_rid):
                extracted["live_room_id"] = str(l_rid).strip()
            # Extract live stream start Unix timestamp (`startTime` / `create_time` / `createTime`)
            ct = _normalize_unix_seconds(
                lr_obj.get("startTime")
                or lr_obj.get("create_time")
                or lr_obj.get("createTime")
            )
            if ct > 0:
                extracted["create_time"] = ct
            su = extract_stream_url_from_live_room(
                lr_obj, prefer_video=bool(extracted.get("prefer_video", True))
            )
            if su and not extracted.get("stream_url"):
                extracted["stream_url"] = su

    async def _resolve_dual_fallback_status(
        self, parsed: dict, proxy: str | None
    ) -> tuple[str, str]:
        room_id = parsed["user_room_id"] or parsed["live_room_id"]
        l_code = parsed["live_status_code"]
        u_code = parsed["user_status_code"]

        if l_code == 4 or (l_code is None and u_code == 4):
            return "offline", ""
        if l_code == 3 or (l_code is None and u_code == 3):
            return "away", room_id
        if l_code == 2 or (l_code is None and u_code == 2):
            return "live", room_id

        if _is_valid_room_id(room_id):
            alive = await self._check_webcast_alive(room_id, proxy)
            if alive is True:
                return "live", room_id
            return "offline", ""

        return "offline", ""

    async def _enrich_live_from_webcast(
        self,
        result: TikTokProbeResult,
        proxy: str | None,
        prefer_video: bool = True,
        total_timeout: float = 6.0,
        cookie_header: str = "",
    ) -> TikTokProbeResult:
        """
        Ensure authoritative `create_time`, `server_now`, and `stream_url` by querying
        `webcast.tiktok.com/webcast/room/info/` whenever a live/away room_id is known.
        """
        if result.probe_status == "offline" or not _is_valid_room_id(result.room_id):
            return result
        need_enrich = (
            result.create_time <= 0
            or result.server_now <= 0
            or not result.stream_url
        )
        if not need_enrich:
            return result
        wc = await self.fetch_webcast_room_info(
            result.room_id,
            proxy=proxy,
            prefer_video=prefer_video,
            total_timeout=total_timeout,
            cookie_header=cookie_header,
        )
        if not wc or wc.get("login_required"):
            return result
        if wc["probe_status"] == "offline":
            return TikTokProbeResult(
                ok=True,
                username=result.username,
                probe_status="offline",
                display_name=result.display_name or wc["display_name"],
                avatar_url=result.avatar_url or wc["avatar_url"],
                last_room_id=wc.get("last_room_id", ""),
                last_start_time=wc.get("last_start_time", 0),
                last_finish_time=wc.get("last_finish_time", 0),
                last_room_title=wc.get("last_room_title", ""),
                server_now=wc["server_now"] or result.server_now,
            )
        if wc["create_time"] > 0:
            result.create_time = wc["create_time"]
        if wc["server_now"] > 0:
            result.server_now = wc["server_now"]
        if wc["stream_url"]:
            result.stream_url = wc["stream_url"]
        if wc["room_title"] and not result.room_title:
            result.room_title = wc["room_title"]
        if wc["display_name"] and not result.display_name:
            result.display_name = wc["display_name"]
        if wc["avatar_url"] and not result.avatar_url:
            result.avatar_url = wc["avatar_url"]
        return result

    async def probe_streamer(
        self,
        raw_username: str,
        configured_proxy: str = "",
        need_profile_meta: bool = False,
        prefer_live_endpoint: bool = False,
        known_room_id: str = "",
        prefer_video: bool = True,
        is_priority: bool = False,
        fetch_offline_history: bool = False,
        known_last_room_id: str = "",
        tiktok_cookie: str = "",
    ) -> TikTokProbeResult:
        username = extract_tiktok_username(raw_username)
        if not username:
            return TikTokProbeResult(ok=False, username="", error="empty_username")

        proxy = resolve_proxy_url(configured_proxy)
        cookie_hdr = normalize_tiktok_cookie(tiktok_cookie)

        try:
            # Tier 0: Direct webcast/room/info when we already know an active room_id
            # (zero WAF, zero 403 rate-limit, exact create_time + server_now + stream_url)
            wc_confirmed_ended = False
            ended_wc_info: dict | None = None
            if _is_valid_room_id(known_room_id):
                wc_info = await self.fetch_webcast_room_info(
                    known_room_id,
                    proxy=proxy,
                    prefer_video=prefer_video,
                    total_timeout=7.0,
                    cookie_header=cookie_hdr,
                )
                if wc_info is not None and not wc_info.get("login_required"):
                    if wc_info["probe_status"] in ("live", "away"):
                        return TikTokProbeResult(
                            ok=True,
                            username=username,
                            probe_status=wc_info["probe_status"],
                            display_name=wc_info["display_name"],
                            avatar_url=wc_info["avatar_url"],
                            room_id=wc_info["room_id"],
                            room_title=wc_info["room_title"],
                            create_time=wc_info["create_time"],
                            last_room_id=wc_info["room_id"],
                            last_start_time=wc_info["create_time"],
                            last_finish_time=0,
                            last_room_title=wc_info["room_title"],
                            server_now=wc_info["server_now"],
                            stream_url=wc_info["stream_url"],
                        )
                    wc_confirmed_ended = True
                    ended_wc_info = wc_info

            # Tier 1: ~2 KB JSON room endpoint
            api_parsed = await self._probe_via_api_live_room(
                username,
                proxy,
                retries=1,
                prefer_video=prefer_video,
                is_priority=is_priority,
                cookie_header=cookie_hdr,
            )
            if api_parsed and api_parsed.get("found_payload"):
                status, active_rid = await self._resolve_dual_fallback_status(
                    api_parsed, proxy
                )
                cand_last_rid = str(
                    api_parsed.get("user_room_id")
                    or api_parsed.get("live_room_id")
                    or ""
                ).strip()
                last_rid = active_rid if status != "offline" else cand_last_rid
                last_st = int(api_parsed.get("create_time") or 0)
                last_ft = 0
                last_title = str(api_parsed.get("room_title") or "")

                if status == "offline":
                    # Reuse ended_wc_info if same room_id; otherwise query webcast/room/info
                    # ONLY when startup sync requested OR a brand-new room_id appeared
                    if (
                        ended_wc_info is not None
                        and ended_wc_info.get("last_room_id")
                        and (not last_rid or ended_wc_info.get("last_room_id") == last_rid)
                    ):
                        last_rid = ended_wc_info["last_room_id"]
                        last_st = ended_wc_info.get("last_start_time") or last_st
                        last_ft = ended_wc_info.get("last_finish_time") or 0
                        last_title = ended_wc_info.get("last_room_title") or last_title
                    elif _is_valid_room_id(last_rid) and (
                        fetch_offline_history
                        or (known_last_room_id and last_rid != known_last_room_id)
                        or (not known_last_room_id)
                    ):
                        wc_off = await self.fetch_webcast_room_info(
                            last_rid,
                            proxy=proxy,
                            prefer_video=False,
                            total_timeout=6.0,
                            cookie_header=cookie_hdr,
                        )
                        if wc_off is not None and not wc_off.get("login_required"):
                            last_st = wc_off.get("last_start_time") or last_st
                            last_ft = wc_off.get("last_finish_time") or 0
                            last_title = wc_off.get("last_room_title") or last_title

                res = TikTokProbeResult(
                    ok=True,
                    username=username,
                    probe_status=status,
                    display_name=api_parsed["display_name"],
                    avatar_url=api_parsed["avatar_url"],
                    room_id=active_rid,
                    room_title=api_parsed["room_title"] if status != "offline" else "",
                    create_time=api_parsed["create_time"] if status != "offline" else 0,
                    last_room_id=last_rid,
                    last_start_time=last_st,
                    last_finish_time=last_ft,
                    last_room_title=last_title,
                    server_now=api_parsed.get("server_now", 0),
                    stream_url=api_parsed.get("stream_url", "") if status != "offline" else "",
                )
                return await self._enrich_live_from_webcast(
                    res,
                    proxy=proxy,
                    prefer_video=prefer_video,
                    cookie_header=cookie_hdr,
                )

            if api_parsed and api_parsed.get("rate_limited"):
                # If webcast already confirmed the previous room ended, don't stay stuck in live
                if wc_confirmed_ended:
                    return TikTokProbeResult(
                        ok=True,
                        username=username,
                        probe_status="offline",
                        last_room_id=(ended_wc_info or {}).get("last_room_id", ""),
                        last_start_time=(ended_wc_info or {}).get("last_start_time", 0),
                        last_finish_time=(ended_wc_info or {}).get("last_finish_time", 0),
                        last_room_title=(ended_wc_info or {}).get("last_room_title", ""),
                    )
                fallback_nick = ""
                if need_profile_meta:
                    fallback_nick = await self._fetch_oembed_nickname(username, proxy)
                return TikTokProbeResult(
                    ok=False,
                    username=username,
                    display_name=fallback_nick,
                    error="rate_limited",
                    retry_after=float(api_parsed.get("retry_after", 12.0)),
                )

            # Tier 2: HTML hydration fallback
            profile_url = f"https://www.tiktok.com/@{username}"
            live_url = f"https://www.tiktok.com/@{username}/live"
            first_url = (
                live_url
                if prefer_live_endpoint and not need_profile_meta
                else profile_url
            )
            http_code, _, raw_html, hdr_ts = await self._get_with_retry(
                first_url, proxy
            )
            if http_code == 404:
                return TikTokProbeResult(
                    ok=True, username=username, probe_status="offline", not_found=True
                )
            if http_code == 403:
                return TikTokProbeResult(
                    ok=False, username=username, error="rate_limited"
                )
            if http_code >= 500:
                return TikTokProbeResult(
                    ok=False, username=username, error=f"http_{http_code}"
                )

            html_body = raw_html.decode("utf-8", errors="replace")
            if "_wafchallengeid" in html_body or "SlardarWAF" in html_body:
                if wc_confirmed_ended:
                    return TikTokProbeResult(
                        ok=True, username=username, probe_status="offline"
                    )
                return TikTokProbeResult(
                    ok=False, username=username, error="rate_limited"
                )

            parsed = self._parse_hydration_html(
                html_body, username, server_now=hdr_ts
            )

            if first_url == profile_url and _is_valid_room_id(parsed["user_room_id"]):
                try:
                    lc, _, lraw, lhdr_ts = await self._get_with_retry(live_url, proxy)
                    if lc < 500:
                        lhtml = lraw.decode("utf-8", errors="replace")
                        if "_wafchallengeid" not in lhtml:
                            lparsed = self._parse_hydration_html(
                                lhtml, username, server_now=lhdr_ts or hdr_ts
                            )
                            if lparsed["live_status_code"] is not None:
                                parsed["live_status_code"] = lparsed["live_status_code"]
                            parsed["room_title"] = (
                                lparsed["room_title"] or parsed["room_title"]
                            )
                            parsed["live_room_id"] = (
                                lparsed["live_room_id"] or parsed["live_room_id"]
                            )
                            if lparsed["create_time"] > 0:
                                parsed["create_time"] = lparsed["create_time"]
                            if lparsed.get("stream_url"):
                                parsed["stream_url"] = lparsed["stream_url"]
                            if lparsed.get("server_now", 0) > 0:
                                parsed["server_now"] = lparsed["server_now"]
                except Exception:
                    pass

            if not parsed["found_payload"]:
                if api_parsed and api_parsed.get("api_user_missing"):
                    return TikTokProbeResult(
                        ok=True, username=username, probe_status="offline"
                    )
                return TikTokProbeResult(
                    ok=False, username=username, error="unparsed_or_challenged"
                )

            if parsed["not_found"]:
                return TikTokProbeResult(
                    ok=True, username=username, probe_status="offline", not_found=True
                )

            status, active_rid = await self._resolve_dual_fallback_status(
                parsed, proxy
            )
            res = TikTokProbeResult(
                ok=True,
                username=username,
                probe_status=status,
                display_name=parsed["display_name"],
                avatar_url=parsed["avatar_url"],
                room_id=active_rid,
                room_title=parsed["room_title"] if status != "offline" else "",
                create_time=parsed["create_time"] if status != "offline" else 0,
                server_now=parsed.get("server_now", 0),
                stream_url=parsed.get("stream_url", "") if status != "offline" else "",
            )
            return await self._enrich_live_from_webcast(
                res,
                proxy=proxy,
                prefer_video=prefer_video,
                cookie_header=cookie_hdr,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return TikTokProbeResult(
                ok=False, username=username, error=type(exc).__name__
            )

    async def probe_streamer_fast_for_record(
        self,
        raw_username: str,
        configured_proxy: str = "",
        prefer_video: bool = True,
        known_room_id: str = "",
        tiktok_cookie: str = "",
    ) -> TikTokProbeResult:
        """
        Low-latency real-time live verification right before manual recording:
        0) Direct `webcast/room/info/` if `known_room_id` is already known (~200ms, zero WAF)
        1) `/api-live/user/room/` with 403 retry & webcast enrichment
        2) Fast live-page HTML fallback only if JSON endpoint didn't respond
        """
        username = extract_tiktok_username(raw_username)
        if not username:
            return TikTokProbeResult(ok=False, username="", error="empty_username")
        proxy = resolve_proxy_url(configured_proxy)
        cookie_hdr = normalize_tiktok_cookie(tiktok_cookie)
        try:
            # Tier 0: Direct webcast/room/info if room_id is already known
            if _is_valid_room_id(known_room_id):
                wc_info = await self.fetch_webcast_room_info(
                    known_room_id,
                    proxy=proxy,
                    prefer_video=prefer_video,
                    total_timeout=5.0,
                    cookie_header=cookie_hdr,
                )
                if (
                    wc_info is not None
                    and not wc_info.get("login_required")
                    and wc_info["probe_status"] in ("live", "away")
                ):
                    return TikTokProbeResult(
                        ok=True,
                        username=username,
                        probe_status=wc_info["probe_status"],
                        display_name=wc_info["display_name"],
                        avatar_url=wc_info["avatar_url"],
                        room_id=wc_info["room_id"],
                        room_title=wc_info["room_title"],
                        create_time=wc_info["create_time"],
                        server_now=wc_info["server_now"],
                        stream_url=wc_info["stream_url"],
                    )

            api_parsed = await self._probe_via_api_live_room(
                username,
                proxy,
                total_timeout=6.0,
                retries=1,
                prefer_video=prefer_video,
                is_priority=True,
                cookie_header=cookie_hdr,
            )
            if api_parsed and api_parsed.get("found_payload"):
                status, active_rid = await self._resolve_dual_fallback_status(
                    api_parsed, proxy
                )
                res = TikTokProbeResult(
                    ok=True,
                    username=username,
                    probe_status=status,
                    display_name=api_parsed["display_name"],
                    avatar_url=api_parsed["avatar_url"],
                    room_id=active_rid,
                    room_title=api_parsed["room_title"] if status != "offline" else "",
                    create_time=api_parsed["create_time"] if status != "offline" else 0,
                    server_now=api_parsed.get("server_now", 0),
                    stream_url=api_parsed.get("stream_url", "") if status != "offline" else "",
                )
                return await self._enrich_live_from_webcast(
                    res,
                    proxy=proxy,
                    prefer_video=prefer_video,
                    total_timeout=5.0,
                    cookie_header=cookie_hdr,
                )
            if api_parsed and api_parsed.get("api_user_missing"):
                return TikTokProbeResult(
                    ok=True,
                    username=username,
                    probe_status="offline",
                    server_now=api_parsed.get("server_now", 0),
                )
            if api_parsed and api_parsed.get("rate_limited"):
                return TikTokProbeResult(
                    ok=False, username=username, error="rate_limited"
                )

            live_url = f"https://www.tiktok.com/@{username}/live"
            http_code, _, raw_html, hdr_ts = await self._get_with_retry(
                live_url, proxy, total_timeout=5.0, retries=1
            )
            if http_code == 404:
                return TikTokProbeResult(
                    ok=True, username=username, probe_status="offline", not_found=True
                )
            if http_code >= 500:
                return TikTokProbeResult(
                    ok=False, username=username, error=f"http_{http_code}"
                )
            html_text = raw_html.decode("utf-8", errors="replace")
            if "_wafchallengeid" in html_text or "SlardarWAF" in html_text:
                return TikTokProbeResult(
                    ok=False, username=username, error="rate_limited"
                )
            parsed = self._parse_hydration_html(
                html_text, username, server_now=hdr_ts
            )
            if not parsed["found_payload"]:
                return TikTokProbeResult(
                    ok=False, username=username, error="unparsed"
                )
            status, active_rid = await self._resolve_dual_fallback_status(
                parsed, proxy
            )
            res = TikTokProbeResult(
                ok=True,
                username=username,
                probe_status=status,
                display_name=parsed["display_name"],
                avatar_url=parsed["avatar_url"],
                room_id=active_rid,
                room_title=parsed["room_title"] if status != "offline" else "",
                create_time=parsed["create_time"] if status != "offline" else 0,
                server_now=parsed.get("server_now", 0),
                stream_url=parsed.get("stream_url", "") if status != "offline" else "",
            )
            return await self._enrich_live_from_webcast(
                res,
                proxy=proxy,
                prefer_video=prefer_video,
                total_timeout=5.0,
                cookie_header=cookie_hdr,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return TikTokProbeResult(
                ok=False, username=username, error=type(exc).__name__
            )

    async def fetch_recent_live_info(
        self,
        raw_username: str,
        configured_proxy: str = "",
        known_room_id: str = "",
        tiktok_cookie: str = "",
    ) -> dict:
        """
        Real-time lookup of a streamer's latest live session (start_time, finish_time,
        live status, title, room_id) invoked each time the user clicks the clock icon.
        """
        username = extract_tiktok_username(raw_username)
        if not username:
            return {"ok": False, "error": "empty_username"}
        proxy = resolve_proxy_url(configured_proxy)
        cookie_hdr = normalize_tiktok_cookie(tiktok_cookie)
        try:
            api_parsed = await self._probe_via_api_live_room(
                username,
                proxy,
                total_timeout=7.0,
                retries=2,
                prefer_video=False,
                is_priority=True,
                cookie_header=cookie_hdr,
            )
            rid = ""
            is_live = False
            start_time = 0
            finish_time = 0
            title = ""
            display_name = ""
            avatar_url = ""

            if api_parsed and api_parsed.get("found_payload"):
                display_name = api_parsed.get("display_name", "")
                avatar_url = api_parsed.get("avatar_url", "")
                title = api_parsed.get("room_title", "")
                start_time = int(api_parsed.get("create_time") or 0)
                rid = str(
                    api_parsed.get("user_room_id")
                    or api_parsed.get("live_room_id")
                    or ""
                ).strip()
                l_code = api_parsed.get("live_status_code")
                u_code = api_parsed.get("user_status_code")
                is_live = (l_code in (2, 3)) or (l_code is None and u_code in (2, 3))
            elif _is_valid_room_id(known_room_id):
                rid = str(known_room_id).strip()
            else:
                err_code = (
                    "rate_limited"
                    if (api_parsed and api_parsed.get("rate_limited"))
                    else "fetch_failed"
                )
                return {"ok": False, "error": err_code}

            if _is_valid_room_id(rid):
                wc = await self.fetch_webcast_room_info(
                    rid,
                    proxy=proxy,
                    prefer_video=False,
                    total_timeout=6.5,
                    cookie_header=cookie_hdr,
                )
                if wc is not None:
                    is_live = wc["probe_status"] in ("live", "away")
                    start_time = wc.get("last_start_time") or start_time
                    finish_time = (
                        0 if is_live else (wc.get("last_finish_time") or finish_time)
                    )
                    title = wc.get("last_room_title") or title
                    display_name = display_name or wc.get("display_name", "")
                    avatar_url = avatar_url or wc.get("avatar_url", "")

            return {
                "ok": True,
                "username": username,
                "is_live": is_live,
                "room_id": rid if _is_valid_room_id(rid) else "",
                "start_time": int(start_time or 0),
                "finish_time": int(finish_time or 0),
                "title": title,
                "display_name": display_name,
                "avatar_url": avatar_url,
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return {"ok": False, "error": type(exc).__name__}

    async def download_and_cache_avatar(
        self, username: str, avatar_url: str, configured_proxy: str = ""
    ) -> str:
        clean_user = extract_tiktok_username(username)
        if not clean_user or not avatar_url:
            return ""
        dest = AVATAR_CACHE_DIR / f"{clean_user}.png"
        proxy = resolve_proxy_url(configured_proxy)
        try:
            code, _, raw, _ = await self._get_with_retry(
                avatar_url, proxy=proxy, total_timeout=12.0
            )
            if code != 200 or not raw:
                return ""
            saved = await asyncio.to_thread(save_cropped_avatar_96, raw, dest)
            return str(dest) if saved else ""
        except Exception:
            return ""

    async def search_users(
        self,
        keyword: str,
        cursor: int = 0,
        count: int = 15,
        configured_proxy: str = "",
        tiktok_cookie: str = "",
        warm_session: bool = False,
    ) -> dict:
        """
        On-demand TikTok user search (`/api/search/user/full/`) with pagination (`cursor`, `has_more`).
        Runs independently of monitor polling and returns basic profile fields only.
        """
        kw = (keyword or "").strip().lstrip("@")
        if not kw:
            return {"ok": True, "users": [], "has_more": False, "cursor": 0}
        cookie_hdr = normalize_tiktok_cookie(tiktok_cookie)
        if not cookie_hdr:
            return {"ok": False, "error": "need_cookie", "users": [], "has_more": False, "cursor": 0}

        proxy = resolve_proxy_url(configured_proxy)
        q_enc = urllib.parse.quote(kw)
        hdrs = {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.tiktok.com/",
            "Cookie": cookie_hdr,
        }
        api_url = (
            f"https://www.tiktok.com/api/search/user/full/"
            f"?aid=1988&keyword={q_enc}&cursor={int(cursor)}&count={int(count)}&from_page=search"
        )
        try:
            async def _fetch_api() -> tuple[int, dict | None]:
                c, _, raw_b, _ = await self._get_with_retry(
                    api_url,
                    proxy=proxy,
                    headers=hdrs,
                    total_timeout=12.0,
                    retries=2,
                    retry_on_403=True,
                )
                if c != 200 or not raw_b:
                    return c, None
                parsed = json.loads(raw_b.decode("utf-8", errors="replace"))
                return c, parsed if isinstance(parsed, dict) else None

            code, data = await _fetch_api()
            # If first call returned empty or non-200/non-zero, warm up session cookies once and retry
            if (
                code != 200
                or data is None
                or (int(data.get("status_code") or 0) != 0)
                or (warm_session and not (data.get("user_list") or []))
            ):
                try:
                    await self._get_with_retry(
                        f"https://www.tiktok.com/search/user?q={q_enc}",
                        proxy=proxy,
                        headers={"Referer": "https://www.tiktok.com/", "Cookie": cookie_hdr},
                        total_timeout=10.0,
                        retries=1,
                    )
                except Exception:
                    pass
                code, data = await _fetch_api()

            if code != 200 or data is None:
                return {
                    "ok": False,
                    "error": f"http_{code}",
                    "users": [],
                    "has_more": False,
                    "cursor": cursor,
                }
            ul = data.get("user_list") or []
            users: list[dict] = []
            for item in ul:
                if not isinstance(item, dict):
                    continue
                ui = item.get("user_info") or item
                if not isinstance(ui, dict):
                    continue
                uid = str(ui.get("unique_id") or "").strip()
                if not uid:
                    continue
                av_obj = ui.get("avatar_thumb") or {}
                av_urls = av_obj.get("url_list") if isinstance(av_obj, dict) else []
                av_url = str(av_urls[0]) if av_urls else ""
                rid = str(ui.get("room_id") or "").strip()
                is_live = bool(rid and rid not in ("0", "None", "null"))
                users.append(
                    {
                        "username": uid,
                        "nickname": str(ui.get("nickname") or uid).strip(),
                        "signature": str(ui.get("signature") or "").strip(),
                        "follower_count": int(ui.get("follower_count") or 0),
                        "avatar_url": av_url,
                        "is_live": is_live,
                    }
                )
            has_more = bool(data.get("has_more")) and len(users) > 0
            next_cursor = int(data.get("cursor") or (cursor + len(users)))
            return {
                "ok": True,
                "users": users,
                "has_more": has_more,
                "cursor": next_cursor,
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return {
                "ok": False,
                "error": type(exc).__name__,
                "users": [],
                "has_more": False,
                "cursor": cursor,
            }
