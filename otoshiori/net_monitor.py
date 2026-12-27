"""Lightweight on-demand network route, exit IP, and TikTok CDN stability diagnostics."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import json
import socket
import ssl
import time
from urllib.parse import urlparse

import aiohttp

from .tiktok_client import resolve_proxy_url

_DEFAULT_API_HOST = "webcast.tiktok.com"
_DEFAULT_CDN_HOST = "www.tiktok.com"
_API_PROBE_URL = "https://webcast.tiktok.com/webcast/room/check_alive/?aid=1988&room_ids=0"
_EDGE_PROBE_URL = "https://www.tiktok.com/favicon.ico"
_FAR_REGION_CODES = {
    "US", "CA", "MX", "BR", "AR", "CL", "CO",
    "GB", "UK", "DE", "FR", "NL", "IT", "ES", "SE", "CH", "PL", "FI", "IE", "RU",
    "AU", "NZ", "ZA",
}
_APAC_NEAR_CODES = {"JP", "SG", "TW", "HK", "KR", "MO"}


def mask_ip_address(ip: str) -> str:
    ip = (ip or "").strip()
    if not ip:
        return "—"
    if "." in ip:
        parts = ip.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.*.*"
    if ":" in ip:
        parts = ip.split(":")
        if len(parts) >= 3:
            return f"{parts[0]}:{parts[1]}:****"
    return ip


@dataclass
class NetDiagnosticsSnapshot:
    route_mode: str = "tun_or_direct"   # "manual" | "system" | "direct" | "tun_or_direct"
    route_detail: str = ""
    exit_ip: str = ""
    country_code: str = ""
    country_name: str = ""
    city: str = ""
    isp: str = ""
    api_host: str = _DEFAULT_API_HOST
    api_rtt_ms: int | None = None
    cdn_host: str = _DEFAULT_CDN_HOST
    cdn_ip: str = ""
    cdn_rtt_ms: int | None = None
    jitter_ms: int = 0
    loss_pct: int = 0
    samples: list[int | None] = field(default_factory=list)
    grade: str = "checking"             # "checking" | "good" | "warn" | "bad"
    advice_key: str = "net_advice_checking"
    active_rec_summary: str = ""
    updated_at: float = 0.0

    @property
    def location_label(self) -> str:
        parts = [p for p in (self.country_code, self.city or self.country_name) if p]
        return " · ".join(parts) if parts else "—"


class NetworkDiagnosticsSampler:
    """Stateful lightweight network probe that runs ONLY when the popover is open or refreshed."""

    def __init__(self) -> None:
        self._samples: deque[int | None] = deque(maxlen=20)
        self._last_exit_sig: str = ""
        self._cached_exit: dict[str, str] = {}
        self._cached_exit_proxy: str = "__unset__"
        self._cached_exit_at: float = 0.0
        self._ssl_ctx = ssl.create_default_context()
        self._http_session: aiohttp.ClientSession | None = None
        self._http_session_proxy: str = "__unset__"
        self._warmed_urls: set[str] = set()

    async def _ensure_http_session(self, proxy: str | None) -> aiohttp.ClientSession:
        pkey = proxy or ""
        if (
            self._http_session is None
            or self._http_session.closed
            or self._http_session_proxy != pkey
        ):
            if self._http_session is not None and not self._http_session.closed:
                try:
                    await self._http_session.close()
                except Exception:
                    pass
            connector = aiohttp.TCPConnector(
                family=socket.AF_INET,
                limit=4,
                keepalive_timeout=60.0,
            )
            self._http_session = aiohttp.ClientSession(
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=4.0, connect=3.0),
            )
            self._http_session_proxy = pkey
            self._warmed_urls.clear()
        return self._http_session

    async def _probe_http_rtt(
        self, url: str, proxy: str | None, method: str = "GET"
    ) -> int | None:
        """Measure warm keep-alive HTTP RTT (1 real round-trip, matching real recording traffic)."""
        try:
            sess = await self._ensure_http_session(proxy)
            if url not in self._warmed_urls:
                # Warm up TCP+TLS for this host once so the first sample isn't a cold-handshake spike
                async with sess.request(
                    method,
                    url,
                    proxy=proxy,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=4.0, connect=3.0),
                ) as w_resp:
                    await w_resp.read()
                self._warmed_urls.add(url)
            t0 = time.monotonic()
            async with sess.request(
                method,
                url,
                proxy=proxy,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=4.0, connect=3.0),
            ) as resp:
                await resp.read()
                if resp.status < 500:
                    return max(1, int((time.monotonic() - t0) * 1000))
        except Exception:
            # Reset session on transport error (e.g., node switch)
            if self._http_session is not None and not self._http_session.closed:
                try:
                    await self._http_session.close()
                except Exception:
                    pass
                self._http_session = None
        return None

    def clear_samples(self) -> None:
        self._samples.clear()

    def _detect_route(self, configured_proxy: str) -> tuple[str, str, str | None]:
        raw = (configured_proxy or "").strip()
        if raw.lower() in ("direct", "none", "off"):
            return "direct", "", None
        if raw:
            resolved = resolve_proxy_url(raw)
            return "manual", resolved or raw, resolved
        sys_p = resolve_proxy_url("")
        if sys_p:
            return "system", sys_p, sys_p
        return "tun_or_direct", "", None

    async def _fetch_exit_ip(
        self, proxy: str | None, force: bool = False
    ) -> dict[str, str]:
        now = time.monotonic()
        proxy_key = proxy or ""
        if (
            not force
            and self._cached_exit
            and self._cached_exit_proxy == proxy_key
            and (now - self._cached_exit_at) < 20.0
        ):
            return self._cached_exit

        endpoints = (
            "https://ipinfo.io/json",
            "https://ipwho.is/",
        )
        timeout = aiohttp.ClientTimeout(total=3.5, connect=2.5)
        try:
            connector = aiohttp.TCPConnector(family=socket.AF_INET)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as sess:
                for url in endpoints:
                    try:
                        async with sess.get(url, proxy=proxy) as resp:
                            if resp.status != 200:
                                continue
                            data = await resp.json(content_type=None)
                            if not isinstance(data, dict):
                                continue
                            if url.startswith("https://ipwho.is"):
                                if data.get("success") is False:
                                    continue
                                ip = str(data.get("ip") or "").strip()
                                cc = str(data.get("country_code") or "").strip().upper()
                                cn = str(data.get("country") or "").strip()
                                city = str(data.get("city") or "").strip()
                                conn_obj = data.get("connection") or {}
                                isp = str(
                                    conn_obj.get("isp") or conn_obj.get("org") or ""
                                ).strip()
                            else:
                                ip = str(data.get("ip") or "").strip()
                                cc = str(data.get("country") or "").strip().upper()
                                cn = cc
                                city = str(data.get("city") or "").strip()
                                isp = str(data.get("org") or "").strip()
                            if ip:
                                info = {
                                    "ip": ip,
                                    "country_code": cc,
                                    "country_name": cn,
                                    "city": city,
                                    "isp": isp,
                                }
                                self._cached_exit = info
                                self._cached_exit_proxy = proxy_key
                                self._cached_exit_at = now
                                return info
                    except Exception:
                        continue
        except Exception:
            pass
        return self._cached_exit if self._cached_exit_proxy == proxy_key else {}

    async def _probe_tls_host(
        self, host: str, proxy: str | None, timeout_s: float = 3.5
    ) -> tuple[int | None, str]:
        """Measure TCP+TLS handshake RTT (ms) and resolved IP without triggering TikTok API WAF."""
        t0 = time.monotonic()
        if proxy and proxy.lower().startswith(("http://", "https://")):
            # Probe via HTTP proxy CONNECT tunnel
            parsed = urlparse(proxy)
            p_host = parsed.hostname
            p_port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if not p_host:
                return None, ""
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(p_host, p_port), timeout=timeout_s
                )
                try:
                    req = (
                        f"CONNECT {host}:443 HTTP/1.1\r\n"
                        f"Host: {host}:443\r\n"
                        f"Proxy-Connection: Keep-Alive\r\n\r\n"
                    ).encode("ascii")
                    writer.write(req)
                    await writer.drain()
                    status_line = await asyncio.wait_for(
                        reader.readline(), timeout=timeout_s
                    )
                    if b"200" not in status_line:
                        return None, ""
                    # Drain proxy headers
                    while True:
                        line = await asyncio.wait_for(
                            reader.readline(), timeout=2.0
                        )
                        if not line or line in (b"\r\n", b"\n"):
                            break
                    rtt = max(1, int((time.monotonic() - t0) * 1000))
                    return rtt, f"via {p_host}"
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass
            except Exception:
                return None, ""

        # Direct or TUN transparent proxy: real TCP + TLS handshake
        resolved_ip = ""
        try:
            loop = asyncio.get_running_loop()
            infos = await asyncio.wait_for(
                loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM),
                timeout=min(3.0, timeout_s),
            )
            if infos:
                resolved_ip = str(infos[0][4][0])
        except Exception:
            pass

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    host,
                    443,
                    ssl=self._ssl_ctx,
                    server_hostname=host,
                    family=socket.AF_INET,
                ),
                timeout=timeout_s,
            )
            rtt = max(1, int((time.monotonic() - t0) * 1000))
            if not resolved_ip:
                peer = writer.get_extra_info("peername")
                if peer:
                    resolved_ip = str(peer[0])
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.2)
            except Exception:
                pass
            return rtt, resolved_ip
        except Exception:
            return None, resolved_ip

    async def probe_once(
        self,
        configured_proxy: str = "",
        cdn_host: str = "",
        force_exit_ip: bool = False,
        active_rec_summary: str = "",
    ) -> NetDiagnosticsSnapshot:
        route_mode, route_detail, proxy = self._detect_route(configured_proxy)
        target_cdn = (cdn_host or _DEFAULT_CDN_HOST).strip() or _DEFAULT_CDN_HOST

        exit_task = asyncio.create_task(
            asyncio.wait_for(
                self._fetch_exit_ip(proxy, force=force_exit_ip), timeout=4.5
            )
        )
        api_task = asyncio.create_task(
            self._probe_http_rtt(_API_PROBE_URL, proxy, method="GET")
        )
        edge_task = asyncio.create_task(
            self._probe_http_rtt(_EDGE_PROBE_URL, proxy, method="HEAD")
        )

        raw_exit, raw_api, raw_edge = await asyncio.gather(
            exit_task, api_task, edge_task, return_exceptions=True
        )
        exit_info = raw_exit if isinstance(raw_exit, dict) else (self._cached_exit or {})
        api_rtt = raw_api if isinstance(raw_api, int) else None
        cdn_rtt = raw_edge if isinstance(raw_edge, int) else None
        cdn_ip = ""

        # If exit IP or country changed (user switched proxy node!), clear stale samples from the old node!
        new_sig = f"{exit_info.get('country_code', '')}:{exit_info.get('ip', '')}"
        if new_sig != ":" and self._last_exit_sig and new_sig != self._last_exit_sig:
            self._samples.clear()
        if new_sig != ":":
            self._last_exit_sig = new_sig

        # Record true warm edge network RTT sample (avoids webcast server-side processing jitter)
        sample_val = cdn_rtt if cdn_rtt is not None else api_rtt
        self._samples.append(sample_val)

        samples_list = list(self._samples)
        # Grade & loss use recent 8 samples so recovering after a node switch turns green immediately
        recent = samples_list[-8:]
        valid_recent = [x for x in recent if x is not None]
        loss_pct = (
            int(round((len(recent) - len(valid_recent)) * 100.0 / len(recent)))
            if recent
            else 0
        )
        if len(valid_recent) >= 2:
            diffs = [abs(valid_recent[i] - valid_recent[i - 1]) for i in range(1, len(valid_recent))]
            jitter_ms = int(round(sum(diffs) / len(diffs)))
        else:
            jitter_ms = 0

        cc = exit_info.get("country_code", "")
        eff_rtt = cdn_rtt if cdn_rtt is not None else api_rtt
        # Always flag US/EU exit as cross-region detour for APAC/JP streams
        is_cross_region = cc in _FAR_REGION_CODES

        # Recording-calibrated thresholds (proxy keep-alive RTT):
        # < 400ms & low loss = smooth recording; 400-900ms or cross-region = warn; >900ms / >=25% loss = bad
        if eff_rtt is None or loss_pct >= 25 or eff_rtt >= 900:
            grade = "bad"
            advice_key = "net_advice_unstable"
        elif is_cross_region:
            grade = "warn"
            advice_key = "net_advice_cross_region"
        elif eff_rtt >= 400 or jitter_ms >= 150 or loss_pct >= 10:
            grade = "warn"
            advice_key = "net_advice_high_latency"
        else:
            grade = "good"
            advice_key = "net_advice_good"

        return NetDiagnosticsSnapshot(
            route_mode=route_mode,
            route_detail=route_detail,
            exit_ip=exit_info.get("ip", ""),
            country_code=cc,
            country_name=exit_info.get("country_name", ""),
            city=exit_info.get("city", ""),
            isp=exit_info.get("isp", ""),
            api_host=_DEFAULT_API_HOST,
            api_rtt_ms=api_rtt,
            cdn_host=target_cdn,
            cdn_ip=cdn_ip,
            cdn_rtt_ms=cdn_rtt,
            jitter_ms=jitter_ms,
            loss_pct=loss_pct,
            samples=samples_list,
            grade=grade,
            advice_key=advice_key,
            active_rec_summary=active_rec_summary,
            updated_at=time.time(),
        )
