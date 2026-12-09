"""Zero-thread ultra-lightweight Windows downlink / recording bitrate sampler via iphlpapi."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import time


MAXLEN_PHYSADDR = 8
MAXLEN_IFDESCR = 256
MAX_INTERFACE_NAME_LEN = 256
MIB_IF_TYPE_LOOPBACK = 24


class MIB_IFROW(ctypes.Structure):
    _fields_ = [
        ("wszName", wintypes.WCHAR * MAX_INTERFACE_NAME_LEN),
        ("dwIndex", wintypes.DWORD),
        ("dwType", wintypes.DWORD),
        ("dwMtu", wintypes.DWORD),
        ("dwSpeed", wintypes.DWORD),
        ("dwPhysAddrLen", wintypes.DWORD),
        ("bPhysAddr", ctypes.c_ubyte * MAXLEN_PHYSADDR),
        ("dwAdminStatus", wintypes.DWORD),
        ("dwOperStatus", wintypes.DWORD),
        ("dwLastChange", wintypes.DWORD),
        ("dwInOctets", wintypes.DWORD),
        ("dwInUcastPkts", wintypes.DWORD),
        ("dwInNUcastPkts", wintypes.DWORD),
        ("dwInDiscards", wintypes.DWORD),
        ("dwInErrors", wintypes.DWORD),
        ("dwInUnknownProtos", wintypes.DWORD),
        ("dwOutOctets", wintypes.DWORD),
        ("dwOutUcastPkts", wintypes.DWORD),
        ("dwOutNUcastPkts", wintypes.DWORD),
        ("dwOutDiscards", wintypes.DWORD),
        ("dwOutErrors", wintypes.DWORD),
        ("dwOutQLen", wintypes.DWORD),
        ("dwDescrLen", wintypes.DWORD),
        ("bDescr", ctypes.c_char * MAXLEN_IFDESCR),
    ]


def _read_win32_rx_bytes() -> int:
    """Read total non-loopback NIC received octets in ~15 microseconds via iphlpapi.GetIfTable."""
    if sys.platform != "win32":
        return 0
    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = wintypes.ULONG(0)
        # First call queries required buffer size (returns ERROR_INSUFFICIENT_BUFFER = 122)
        iphlpapi.GetIfTable(None, ctypes.byref(size), False)
        if size.value <= 0:
            return 0
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetIfTable(buf, ctypes.byref(size), False)
        if ret != 0:
            return 0

        num_entries = ctypes.c_ulong.from_buffer(buf, 0).value
        row_size = ctypes.sizeof(MIB_IFROW)
        offset = ctypes.sizeof(wintypes.DWORD)
        total_rx = 0
        for i in range(num_entries):
            row_offset = offset + i * row_size
            if row_offset + row_size > size.value:
                break
            row = MIB_IFROW.from_buffer(buf, row_offset)
            if row.dwType != MIB_IF_TYPE_LOOPBACK and row.dwInOctets > 0:
                total_rx += int(row.dwInOctets)
        return total_rx
    except Exception:
        return 0


def format_speed(bytes_per_sec: float) -> str:
    """Format byte rate compactly, e.g. '↓ 0 KB/s', '↓ 340 KB/s', '↓ 2.4 MB/s'."""
    bps = max(0.0, bytes_per_sec)
    if bps < 1024.0:
        return "↓ 0 KB/s"
    kbps = bps / 1024.0
    if kbps < 1000.0:
        return f"↓ {kbps:.0f} KB/s"
    mbps = kbps / 1024.0
    return f"↓ {mbps:.1f} MB/s"


class NetSpeedSampler:
    """Stateful delta calculator called from an existing UI QTimer (0 background threads)."""

    def __init__(self) -> None:
        self._last_rx: int | None = None
        self._last_rec_bytes: int | None = None
        self._last_ts: float = 0.0

    def reset(self) -> None:
        self._last_rx = None
        self._last_rec_bytes = None
        self._last_ts = 0.0

    def sample(self, active_rec_bytes: int | None = None) -> str:
        """
        Compute current speed text:
        - If `active_rec_bytes` is provided (> 0), prefer active recording write bitrate
          (or max of write rate & NIC rx if buffered) so live recording throughput is clear.
        - Otherwise compute system downlink rate via NIC rx delta.
        """
        now = time.monotonic()
        rx = _read_win32_rx_bytes()

        if self._last_ts <= 0.0 or (now - self._last_ts) <= 0.05:
            self._last_ts = now
            self._last_rx = rx
            self._last_rec_bytes = active_rec_bytes
            return "↓ 0 KB/s"

        dt = now - self._last_ts
        self._last_ts = now

        # NIC downlink delta (handle 32-bit interface counter wraparound gracefully)
        nic_rate = 0.0
        if self._last_rx is not None and rx >= self._last_rx:
            nic_rate = (rx - self._last_rx) / dt
        self._last_rx = rx

        rec_rate = 0.0
        if (
            active_rec_bytes is not None
            and self._last_rec_bytes is not None
            and active_rec_bytes >= self._last_rec_bytes
        ):
            rec_rate = (active_rec_bytes - self._last_rec_bytes) / dt
        self._last_rec_bytes = active_rec_bytes

        effective = rec_rate if (active_rec_bytes is not None and rec_rate > 0) else nic_rate
        return format_speed(effective)
