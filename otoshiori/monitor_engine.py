"""Single-loop background monitor & dual-engine recording coordinator (45s FSM + OBS two-way sync)."""

from __future__ import annotations

import asyncio
import ctypes
import os
import random
import sys
import threading
import time

from PySide6.QtCore import QObject, Signal

from .fsm import FSMTransition, StreamerFSM
from .models import (
    AppSettings,
    Streamer,
    resolve_configured_root_dir,
    resolve_streamer_archive_dir,
)
from .net_monitor import NetworkDiagnosticsSampler
from .recorder_local import LocalRecorderManager, recover_orphaned_segments_sync
from .recorder_obs import ObsRecorderManager
from .tiktok_client import TikTokHttpClient, TikTokProbeResult


def _set_windows_sleep_inhibited(active: bool) -> None:
    """Prevent Windows idle sleep while recording is active (`ES_CONTINUOUS | ES_SYSTEM_REQUIRED`)."""
    if sys.platform != "win32":
        return
    try:
        # ES_CONTINUOUS = 0x80000000, ES_SYSTEM_REQUIRED = 0x00000001
        flags = 0x80000001 if active else 0x80000000
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


class MonitorEngine(QObject):
    """
    Single background worker running ONE asyncio event loop coordinating:
    1) TikTok live status polling, `create_time` tracking & 45s grace debounce FSM
    2) Async 96x96 avatar & Display Name fetching + automatic `<SaveRoot>/<Streamer>/` folder creation
    3) Engine A (Local FFmpeg/yt-dlp) & Engine B (OBS dynamic profile switch, 1.5s anti-fake verify & 3s two-way sync)
    """

    connectivity_changed = Signal(str)
    obs_connectivity_changed = Signal(bool)
    # (profiles_list, current_profile_name)
    obs_profiles_updated = Signal(list, str)
    # (streamer_id, display_name, avatar_local_path)
    profile_fetched = Signal(str, str, str)
    # (streamer_id, new_status_key, room_title, room_id, create_time)
    status_updated = Signal(str, str, str, str, int)
    # (streamer_id, room_id, start_time, finish_time, room_title)
    last_live_updated = Signal(str, str, int, int, str)
    # (streamer_id, result_dict) — emitted on real-time clock button lookup
    live_history_fetched = Signal(str, dict)
    # (streamer_id, room_title, extra_i18n_note_key)
    streamer_went_live = Signal(str, str, str)
    # (RecordingRecord)
    recording_completed = Signal(object)
    # (title_i18n_key, err_or_warn_i18n_key, params_dict)
    alert_requested = Signal(str, str, dict)
    # NetDiagnosticsSnapshot emitted on demand when popover is open or refreshed
    net_diagnostics_updated = Signal(object)

    def __init__(
        self,
        settings: AppSettings,
        local_recorder: LocalRecorderManager | None = None,
        obs_recorder: ObsRecorderManager | None = None,
        tiktok_client: TikTokHttpClient | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self.local_rec = local_recorder or LocalRecorderManager(settings)
        self.obs_rec = obs_recorder or ObsRecorderManager(settings)
        self._injected_client = tiktok_client
        self.obs_rec.set_external_stop_wake_callback(self.request_wake)

        self._lock = threading.Lock()
        self._snapshots: dict[str, Streamer] = {}
        self._fsms: dict[str, StreamerFSM] = {}
        self._manual_cmd_queue: list[tuple[str, str, str]] = []
        self._starting_ids: set[str] = set()
        self._starting_tasks: dict[str, asyncio.Task] = {}
        self._poll_sem: asyncio.Semaphore | None = None
        self._in_flight_polls: set[str] = set()
        self._poll_tasks: set[asyncio.Task] = set()
        self._initial_history_synced: set[str] = set()
        self._history_lookup_queue: list[str] = []

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._wake_event: asyncio.Event | None = None
        self._stopping = False

        self._conn_state = "checking"
        self._obs_connected: bool | None = None
        self._conn_error_streak = 0
        self._next_heartbeat_at = 0.0
        self._next_obs_probe_at = 0.0
        self._next_obs_sync_at = 0.0
        self._force_heartbeat = True
        self._force_obs_probe = True
        self._net_diag = NetworkDiagnosticsSampler()
        self._net_diag_requested = True   # One lightweight startup probe for top-bar badge
        self._net_diag_force_ip = True
        self._net_diag_running = False
        self._next_net_diag_at: float = 0.0

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_clock_offset(self, streamer_id: str) -> int:
        with self._lock:
            snap = self._snapshots.get(streamer_id)
            return int(snap.live_clock_offset) if snap is not None else 0

    def active_recording_bytes(self) -> int | None:
        try:
            return self.local_rec.total_written_bytes()
        except Exception:
            return None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopping = False
        self._thread = threading.Thread(
            target=self._run_loop_thread,
            name="OtoshioriMonitorLoop",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stopping = True
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._trigger_wake)
        if self._thread is not None and self._thread.is_alive():
            # Allow enough time for active FFmpeg/OBS recordings to finalize cleanly
            self._thread.join(timeout=25.0)
        self._thread = None

    def _trigger_wake(self) -> None:
        if self._wake_event is not None:
            self._wake_event.set()

    def request_wake(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._trigger_wake)

    def sync_streamers(self, streamers: list[Streamer]) -> None:
        now = time.monotonic()
        with self._lock:
            valid_ids = set()
            for idx, s in enumerate(streamers):
                valid_ids.add(s.id)
                prev = self._snapshots.get(s.id)
                keep_ct = s.live_create_time
                keep_off = s.live_clock_offset
                keep_mono = s.live_detected_mono
                if prev is not None and s.status != "status_offline":
                    if keep_ct <= 0 and prev.live_create_time > 0:
                        keep_ct = prev.live_create_time
                    if keep_off == 0 and prev.live_clock_offset != 0:
                        keep_off = prev.live_clock_offset
                    if keep_mono is None and prev.live_detected_mono is not None:
                        keep_mono = prev.live_detected_mono

                eff_status = (
                    "status_preparing"
                    if s.id in self._starting_ids
                    else s.status
                )
                pre_st = s.pre_prepare_status
                if (
                    prev is not None
                    and eff_status == "status_preparing"
                    and prev.status != "status_preparing"
                ):
                    pre_st = prev.status

                self._snapshots[s.id] = Streamer(
                    id=s.id,
                    username=s.username,
                    nickname=s.nickname,
                    status=eff_status,
                    mode=s.mode,
                    obs_profile=s.obs_profile,
                    group_name=s.group_name,
                    custom_save_dir=s.custom_save_dir,
                    monitor_enabled=s.monitor_enabled,
                    auto_record=s.auto_record,
                    is_pinned=s.is_pinned,
                    nickname_custom=s.nickname_custom,
                    avatar_color=s.avatar_color,
                    avatar_path=s.avatar_path,
                    created_at=s.created_at,
                    room_title=s.room_title or (prev.room_title if prev and s.status != "status_offline" else ""),
                    room_id=s.room_id or (prev.room_id if prev and s.status != "status_offline" else ""),
                    live_create_time=keep_ct,
                    live_clock_offset=keep_off,
                    live_detected_mono=keep_mono,
                    last_room_id=s.last_room_id or (prev.last_room_id if prev else ""),
                    last_start_time=s.last_start_time or (prev.last_start_time if prev else 0),
                    last_finish_time=s.last_finish_time or (prev.last_finish_time if prev else 0),
                    pre_prepare_status=pre_st,
                )
                if s.id not in self._fsms:
                    self._fsms[s.id] = StreamerFSM(
                        streamer_id=s.id,
                        active_create_time=keep_ct,
                        next_poll_at=now + 0.15 + idx * 0.25,
                    )
            for stale_id in list(self._fsms.keys()):
                if stale_id not in valid_ids:
                    self._fsms.pop(stale_id, None)
                    self._snapshots.pop(stale_id, None)
                    self._manual_cmd_queue.append(("stop", stale_id, ""))
        self.request_wake()

    def enqueue_immediate_fetch(
        self, streamer_id: str, fetch_profile: bool = True
    ) -> None:
        with self._lock:
            fsm = self._fsms.get(streamer_id)
            if fsm is None:
                fsm = StreamerFSM(streamer_id=streamer_id)
                self._fsms[streamer_id] = fsm
            fsm.next_poll_at = 0.0
            fsm.error_streak = 0
            if fetch_profile:
                fsm.force_profile_fetch = True
        self.request_wake()

    def request_manual_start_record(
        self, streamer_id: str, direct_source_override: str = ""
    ) -> None:
        with self._lock:
            self._manual_cmd_queue.append(
                ("start", streamer_id, direct_source_override)
            )
        self.request_wake()

    def request_manual_stop_record(self, streamer_id: str) -> None:
        with self._lock:
            self._manual_cmd_queue.append(("stop", streamer_id, ""))
        self.request_wake()

    def request_net_diagnostics(self, force_exit_ip: bool = False) -> None:
        """Queue an on-demand lightweight route/IP/CDN stability probe."""
        with self._lock:
            self._net_diag_requested = True
            if force_exit_ip:
                self._net_diag_force_ip = True
        self.request_wake()

    def request_connectivity_check(self) -> None:
        with self._lock:
            self._force_heartbeat = True
            self._next_heartbeat_at = 0.0
        self._set_conn_state("checking")
        self.request_wake()

    def request_obs_check(self) -> None:
        """Probe OBS connection & refresh `GetProfileList` profiles immediately."""
        with self._lock:
            self._force_obs_probe = True
            self._next_obs_probe_at = 0.0
        self.request_wake()

    def request_live_history_lookup(self, streamer_id: str) -> None:
        """Trigger a real-time TikTok lookup for a streamer's recent live start/finish times."""
        with self._lock:
            if streamer_id not in self._history_lookup_queue:
                self._history_lookup_queue.append(streamer_id)
        self.request_wake()

    def _set_conn_state(self, state: str) -> None:
        if state != self._conn_state:
            self._conn_state = state
            self.connectivity_changed.emit(state)

    def _set_obs_state(self, connected: bool) -> None:
        if connected != self._obs_connected:
            self._obs_connected = connected
            self.obs_connectivity_changed.emit(connected)

    def _ensure_streamer_subfolder_safe(self, nickname: str, username: str, custom_dir: str = "") -> None:
        base = custom_dir.strip() or self._settings.save_dir.strip()
        if not base:
            return
        try:
            resolve_streamer_archive_dir(base, nickname, username, create=True)
        except Exception:
            pass

    def _run_loop_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_main())
        finally:
            loop.close()
            self._loop = None

    async def _run_start_record_task(
        self,
        client: TikTokHttpClient,
        streamer_id: str,
        direct_source: str,
        is_manual: bool,
    ) -> None:
        try:
            await self._handle_start_record(
                streamer_id,
                direct_source=direct_source,
                is_manual=is_manual,
                client=client,
            )
        finally:
            with self._lock:
                self._starting_ids.discard(streamer_id)
            self._starting_tasks.pop(streamer_id, None)
            self.request_wake()

    async def _run_poll_task(
        self,
        client: TikTokHttpClient,
        snap: Streamer,
        need_prof: bool,
        proxy: str,
        is_priority: bool,
    ) -> None:
        sid = snap.id
        try:
            assert self._poll_sem is not None
            if is_priority:
                # Priority user actions (add streamer / manual refresh) run immediately without waiting
                await self._poll_one_streamer(
                    client, snap, need_prof, proxy, is_priority=True
                )
            else:
                async with self._poll_sem:
                    if self._stopping:
                        return
                    await self._poll_one_streamer(
                        client, snap, need_prof, proxy, is_priority=False
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            with self._lock:
                self._in_flight_polls.discard(sid)
            self.request_wake()

    async def _run_net_diag_task(self, force_exit_ip: bool) -> None:
        try:
            active_summary = ""
            if self.local_rec.has_any_session():
                sess_list = list(self.local_rec._sessions.values())
                if sess_list:
                    seg_cnt = sum(len(s.segments) for s in sess_list)
                    proto = self._settings.stream_protocol.upper()
                    active_summary = f"● {proto} · {len(sess_list)} active · segs: {seg_cnt}"
            snap = await self._net_diag.probe_once(
                configured_proxy=self._settings.proxy_url,
                force_exit_ip=force_exit_ip,
                active_rec_summary=active_summary,
            )
            if snap.api_rtt_ms is not None or snap.cdn_rtt_ms is not None:
                self._conn_error_streak = 0
                self._set_conn_state("connected")
            self.net_diagnostics_updated.emit(snap)
        except Exception:
            pass
        finally:
            self._net_diag_running = False

    async def _run_history_lookup_task(
        self, client: TikTokHttpClient, streamer_id: str
    ) -> None:
        with self._lock:
            snap = self._snapshots.get(streamer_id)
        if snap is None:
            return
        known_rid = snap.room_id or snap.last_room_id
        info = await client.fetch_recent_live_info(
            snap.username,
            configured_proxy=self._settings.proxy_url,
            known_room_id=known_rid,
            tiktok_cookie=self._settings.tiktok_cookie,
        )
        if info.get("ok") and info.get("room_id"):
            rid = str(info["room_id"])
            st = int(info.get("start_time") or 0)
            ft = int(info.get("finish_time") or 0)
            ti = str(info.get("title") or "")
            with self._lock:
                cur = self._snapshots.get(streamer_id)
                if cur is not None:
                    if rid:
                        cur.last_room_id = rid
                    if st > 0:
                        cur.last_start_time = st
                    if ft > 0:
                        cur.last_finish_time = ft
                    self._initial_history_synced.add(streamer_id)
            if st > 0 or ft > 0:
                self.last_live_updated.emit(streamer_id, rid, st, ft, ti)
        self.live_history_fetched.emit(streamer_id, info)

    async def _async_main(self) -> None:
        self._wake_event = asyncio.Event()
        # Run up to 2 background polls concurrently (fast startup scan without triggering WAF bursts)
        self._poll_sem = asyncio.Semaphore(2)
        own_client = self._injected_client is None
        client = self._injected_client or TikTokHttpClient()
        next_disk_check_at = 0.0
        sleep_inhibited = False
        try:
            # Startup orphan-segment recovery (rescues segments left by prior unexpected crash)
            try:
                save_root = resolve_configured_root_dir(self._settings.save_dir)
                recovered = await asyncio.to_thread(
                    recover_orphaned_segments_sync, save_root
                )
                if recovered:
                    self.alert_requested.emit(
                        "alert_title",
                        "info_segments_recovered",
                        {
                            "count": str(len(recovered)),
                            "folder": str(recovered[0].parent),
                        },
                    )
            except Exception:
                pass

            while not self._stopping:
                self._wake_event.clear()
                now = time.monotonic()
                next_wake = now + 25.0
                proxy = self._settings.proxy_url

                # Clean up finished background start & poll tasks
                for done_sid in [
                    k for k, t in self._starting_tasks.items() if t.done()
                ]:
                    self._starting_tasks.pop(done_sid, None)
                    with self._lock:
                        self._starting_ids.discard(done_sid)
                self._poll_tasks = {t for t in self._poll_tasks if not t.done()}

                # 0. Process queued manual start/stop recording commands & real-time history lookups
                with self._lock:
                    cmds = list(self._manual_cmd_queue)
                    self._manual_cmd_queue.clear()
                    hist_ids = list(self._history_lookup_queue)
                    self._history_lookup_queue.clear()

                for h_sid in hist_ids:
                    t_hist = asyncio.create_task(
                        self._run_history_lookup_task(client, h_sid)
                    )
                    self._poll_tasks.add(t_hist)

                now_nd = time.monotonic()
                with self._lock:
                    if not self._net_diag_requested and now_nd >= self._next_net_diag_at:
                        self._net_diag_requested = True
                        self._net_diag_force_ip = False
                    do_net_diag = self._net_diag_requested and not self._net_diag_running
                    force_ip_flag = self._net_diag_force_ip
                    if do_net_diag:
                        self._net_diag_requested = False
                        self._net_diag_force_ip = False
                        self._net_diag_running = True
                        self._next_net_diag_at = now_nd + 15.0
                if do_net_diag:
                    t_diag = asyncio.create_task(
                        self._run_net_diag_task(force_ip_flag)
                    )
                    self._poll_tasks.add(t_diag)

                for action, sid, extra in cmds:
                    if action == "start":
                        existing_t = self._starting_tasks.get(sid)
                        if existing_t is not None and not existing_t.done():
                            continue
                        with self._lock:
                            self._starting_ids.add(sid)
                        self._starting_tasks[sid] = asyncio.create_task(
                            self._run_start_record_task(
                                client, sid, extra, True
                            )
                        )
                    elif action == "stop":
                        existing_t = self._starting_tasks.pop(sid, None)
                        if existing_t is not None and not existing_t.done():
                            existing_t.cancel()
                            try:
                                await existing_t
                            except (asyncio.CancelledError, Exception):
                                pass
                        with self._lock:
                            self._starting_ids.discard(sid)
                        await self._handle_stop_record(
                            sid, target_after_stop="keep_live_or_offline"
                        )

                # 0.5 Local FFmpeg unexpected non-zero exit monitor -> immediately popup stderr & restore status!
                if self.local_rec.has_any_session():
                    failed_locals = await self.local_rec.check_unexpected_exits()
                    for f_sid, rc, stderr_txt in failed_locals:
                        with self._lock:
                            snap_f = self._snapshots.get(f_sid)
                            fsm_f = self._fsms.get(f_sid)
                            if fsm_f is not None:
                                fsm_f.was_recording = False
                            if snap_f is not None:
                                rst_f = (
                                    "status_live"
                                    if snap_f.status in ("status_recording", "status_preparing")
                                    else snap_f.status
                                )
                                snap_f.status = rst_f
                                self.status_updated.emit(
                                    f_sid,
                                    rst_f,
                                    snap_f.room_title,
                                    snap_f.room_id,
                                    snap_f.live_create_time,
                                )
                        self.alert_requested.emit(
                            "alert_title",
                            "err_ffmpeg_exit_nonzero",
                            {"code": str(rc), "stderr": stderr_txt},
                        )
                    if self.local_rec.has_any_session():
                        # Fast segment recovery: if FFmpeg exited mid-stream on a TCP drop,
                        # respawn a clean new segment within ~1.5-3s instead of waiting for next 18s poll!
                        for act_sid in self.local_rec.active_streamer_ids():
                            with self._lock:
                                act_snap = self._snapshots.get(act_sid)
                            if act_snap is not None and act_snap.status == "status_recording":
                                await self.local_rec.maintain_session_on_live(act_snap)

                        now_dc = time.monotonic()
                        if now_dc >= next_disk_check_at:
                            next_disk_check_at = now_dc + 15.0
                            low_disks = await asyncio.to_thread(
                                self.local_rec.check_low_disk_sessions
                            )
                            for ld_sid, ld_path, ld_free in low_disks:
                                await self._handle_stop_record(
                                    ld_sid, target_after_stop="keep_live_or_offline"
                                )
                                self.alert_requested.emit(
                                    "alert_title",
                                    "err_disk_space_low_stopped",
                                    {
                                        "path": ld_path,
                                        "free_mb": f"{ld_free:.0f}",
                                    },
                                )
                            stalled = await asyncio.to_thread(
                                self.local_rec.check_stalled_sessions
                            )
                            for _st_sid, st_name, st_kbps in stalled:
                                self.alert_requested.emit(
                                    "alert_title",
                                    "warn_recording_low_bitrate",
                                    {
                                        "name": st_name,
                                        "kbps": f"{st_kbps:.0f}",
                                    },
                                )
                        next_wake = min(next_wake, time.monotonic() + 1.5)

                # 1. OBS first-15s silence/error-page circuit-breaker & 3s two-way manual stop sync!
                if self.obs_rec.has_any_session():
                    tripped = await self.obs_rec.check_15s_circuit_breaker()
                    if tripped is not None:
                        tripped_sid, err_k = tripped
                        with self._lock:
                            snap_t = self._snapshots.get(tripped_sid)
                            fsm_t = self._fsms.get(tripped_sid)
                            if fsm_t is not None:
                                fsm_t.was_recording = False
                            if snap_t is not None:
                                rst = (
                                    "status_live"
                                    if snap_t.status == "status_recording"
                                    else snap_t.status
                                )
                                snap_t.status = rst
                                self.status_updated.emit(
                                    tripped_sid,
                                    rst,
                                    snap_t.room_title,
                                    snap_t.room_id,
                                    snap_t.live_create_time,
                                )
                        self.alert_requested.emit("alert_title", err_k, {})
                    else:
                        stopped_sid = await self.obs_rec.poll_external_stop()
                        if stopped_sid:
                            await self._handle_stop_record(
                                stopped_sid, target_after_stop="keep_live_or_offline"
                            )
                        else:
                            poll_step = (
                                1.0
                                if self.obs_rec.is_in_15s_silence_guard()
                                else 3.0
                            )
                            next_wake = min(next_wake, time.monotonic() + poll_step)

                # 2. Periodic OBS WebSocket connection & GetProfileList discovery (every 30s or forced)
                now = time.monotonic()
                with self._lock:
                    do_obs = self._force_obs_probe or (now >= self._next_obs_probe_at)
                    if do_obs:
                        self._force_obs_probe = False
                        self._next_obs_probe_at = now + 30.0
                if do_obs:
                    obs_ok, profiles, cur_prof = (
                        await self.obs_rec.check_connection_and_profiles()
                    )
                    self._set_obs_state(obs_ok)
                    if obs_ok:
                        self.obs_profiles_updated.emit(profiles, cur_prof)

                # 3. Collect due streamer tasks (priority: manual/new -> live webcast -> offline)
                now = time.monotonic()
                due_items: list[tuple[int, Streamer, bool, bool]] = []
                active_monitors = 0
                with self._lock:
                    force_hb = self._force_heartbeat
                    hb_at = self._next_heartbeat_at
                    for sid, snap in self._snapshots.items():
                        if sid in self._starting_ids or sid in self._in_flight_polls:
                            continue
                        fsm = self._fsms.get(sid)
                        if fsm is None:
                            continue
                        is_forced = bool(fsm.force_profile_fetch)
                        need_prof = (
                            is_forced
                            or (not snap.avatar_path)
                            or (not os.path.isfile(snap.avatar_path))
                        )
                        if not snap.monitor_enabled and not need_prof:
                            continue
                        active_monitors += 1
                        if fsm.next_poll_at <= now:
                            is_live_like = snap.status in (
                                "status_live",
                                "status_away",
                                "status_recording",
                            )
                            prio = 0 if is_forced else (1 if is_live_like else 2)
                            due_items.append((prio, snap, need_prof, is_forced))
                        else:
                            next_wake = min(next_wake, fsm.next_poll_at)
                due_items.sort(key=lambda item: item[0])

                # 4. TikTok connectivity heartbeat
                should_probe_hb = force_hb or (
                    (active_monitors == 0 or self._conn_state != "connected")
                    and now >= hb_at
                )
                if should_probe_hb and not due_items:
                    with self._lock:
                        self._force_heartbeat = False
                    ok = await client.check_connectivity(proxy)
                    now = time.monotonic()
                    if ok:
                        self._conn_error_streak = 0
                        self._set_conn_state("connected")
                        with self._lock:
                            self._next_heartbeat_at = now + 90.0
                        next_wake = min(next_wake, now + 90.0)
                    else:
                        self._conn_error_streak += 1
                        if self._conn_error_streak >= 2:
                            self._set_conn_state("error")
                        backoff = min(
                            120.0, 15.0 * (2 ** min(self._conn_error_streak - 1, 3))
                        )
                        with self._lock:
                            self._next_heartbeat_at = now + backoff
                        next_wake = min(next_wake, now + backoff)

                # 5. Dispatch due streamers concurrently (non-blocking! priority tasks run immediately)
                for _prio, snap, need_prof, is_forced in due_items:
                    if self._stopping:
                        break
                    with self._lock:
                        if snap.id in self._in_flight_polls:
                            continue
                        self._in_flight_polls.add(snap.id)
                    task = asyncio.create_task(
                        self._run_poll_task(
                            client, snap, need_prof, proxy, is_priority=is_forced
                        )
                    )
                    self._poll_tasks.add(task)

                if self._stopping:
                    break

                if self.obs_rec.has_any_session():
                    poll_step = (
                        1.0 if self.obs_rec.is_in_15s_silence_guard() else 3.0
                    )
                    next_wake = min(next_wake, time.monotonic() + poll_step)

                if self.local_rec.has_any_session():
                    next_wake = min(next_wake, time.monotonic() + 1.5)

                any_rec = self.local_rec.has_any_session() or self.obs_rec.has_any_session()
                if any_rec != sleep_inhibited:
                    _set_windows_sleep_inhibited(any_rec)
                    sleep_inhibited = any_rec

                sleep_for = max(0.25, min(20.0, next_wake - time.monotonic()))
                if not self._wake_event.is_set():
                    try:
                        await asyncio.wait_for(
                            self._wake_event.wait(), timeout=sleep_for
                        )
                    except asyncio.TimeoutError:
                        pass
        finally:
            pending_tasks: list[asyncio.Task] = []
            for t in list(self._starting_tasks.values()):
                if not t.done():
                    t.cancel()
                    pending_tasks.append(t)
            self._starting_tasks.clear()
            for t in list(self._poll_tasks):
                if not t.done():
                    t.cancel()
                    pending_tasks.append(t)
            self._poll_tasks.clear()
            if pending_tasks:
                await asyncio.gather(*pending_tasks, return_exceptions=True)
            for rec in await self.local_rec.stop_all():
                self.recording_completed.emit(rec)
            obs_rec = await self.obs_rec.stop_and_finalize()
            if obs_rec is not None:
                self.recording_completed.emit(obs_rec)
            await asyncio.to_thread(self.obs_rec.close_req_client_sync)
            if own_client:
                await client.close()
            if sleep_inhibited:
                _set_windows_sleep_inhibited(False)

    async def _handle_start_record(
        self,
        streamer_id: str,
        direct_source: str = "",
        is_manual: bool = False,
        client: TikTokHttpClient | None = None,
    ) -> str:
        with self._lock:
            snap = self._snapshots.get(streamer_id)
            fsm = self._fsms.get(streamer_id)
        if snap is None:
            return "missing"

        # Already actively recording this streamer
        if self.local_rec.has_session(streamer_id) or self.obs_rec.has_session(
            streamer_id
        ):
            return "started"

        raw_pre = (
            snap.pre_prepare_status
            if snap.status == "status_preparing"
            else snap.status
        )
        fallback_st = (
            raw_pre
            if raw_pre in ("status_live", "status_away", "status_offline")
            else "status_live"
        )
        prefetched_stream_url = ""

        # Manual start: 1) Emit 'status_preparing' immediately, 2) Verify real-time live status FIRST!
        if is_manual:
            with self._lock:
                cur_s = self._snapshots.get(streamer_id)
                if cur_s is not None and cur_s.status != "status_preparing":
                    cur_s.pre_prepare_status = fallback_st
                    cur_s.status = "status_preparing"
                    self.status_updated.emit(
                        streamer_id,
                        "status_preparing",
                        cur_s.room_title,
                        cur_s.room_id,
                        cur_s.live_create_time,
                    )

            if not direct_source:
                own_tmp = client is None
                probe_client = (
                    client or self._injected_client or TikTokHttpClient()
                )
                own_tmp = own_tmp and (self._injected_client is None)
                try:
                    probe = await probe_client.probe_streamer_fast_for_record(
                        snap.username,
                        configured_proxy=self._settings.proxy_url,
                        prefer_video=(snap.mode == "mode_local_mp4"),
                        known_room_id=snap.room_id,
                        tiktok_cookie=self._settings.tiktok_cookie,
                    )
                finally:
                    if own_tmp:
                        await probe_client.close()

                if (probe.ok and probe.probe_status == "offline") or (
                    not probe.ok and fallback_st == "status_offline"
                ):
                    with self._lock:
                        fsm_o = self._fsms.get(streamer_id)
                        if fsm_o is not None:
                            fsm_o.reset_to_offline()
                        cur_o = self._snapshots.get(streamer_id)
                        if cur_o is not None:
                            cur_o.status = "status_offline"
                            cur_o.room_title = ""
                            cur_o.room_id = ""
                            cur_o.live_create_time = 0
                            cur_o.live_clock_offset = 0
                            cur_o.live_detected_mono = None
                    self.status_updated.emit(
                        streamer_id, "status_offline", "", "", 0
                    )
                    self.alert_requested.emit(
                        "alert_title", "err_manual_not_live", {}
                    )
                    return "offline_streamer"

                if probe.ok and probe.probe_status in ("live", "away"):
                    fallback_st = (
                        "status_away"
                        if probe.probe_status == "away"
                        else "status_live"
                    )
                    prefetched_stream_url = probe.stream_url
                    with self._lock:
                        cur_l = self._snapshots.get(streamer_id)
                        fsm_l = self._fsms.get(streamer_id)
                        if cur_l is not None:
                            if probe.room_title:
                                cur_l.room_title = probe.room_title
                            if probe.room_id:
                                cur_l.room_id = probe.room_id
                            if probe.create_time > 0:
                                cur_l.live_create_time = probe.create_time
                                if fsm_l is not None and fsm_l.active_create_time == 0:
                                    fsm_l.active_create_time = probe.create_time
                            if probe.server_now > 0:
                                cur_l.live_clock_offset = (
                                    int(time.time()) - int(probe.server_now)
                                )
                            else:
                                cur_l.live_clock_offset = 0
                            if cur_l.live_detected_mono is None:
                                cur_l.live_detected_mono = time.monotonic()
                            snap = cur_l

        # Engine B: OBS mode
        if snap.mode == "mode_obs":
            res = await self.obs_rec.start_session_detailed(snap)
            if res.warn_key:
                self.alert_requested.emit(
                    "alert_warn_title", res.warn_key, res.warn_params
                )

            if res.status in ("started", "already_active"):
                self._set_obs_state(True)
                with self._lock:
                    if streamer_id in self._snapshots:
                        cur = self._snapshots[streamer_id]
                        cur.status = "status_recording"
                        if cur.live_detected_mono is None:
                            cur.live_detected_mono = time.monotonic()
                        self.status_updated.emit(
                            streamer_id,
                            "status_recording",
                            cur.room_title,
                            cur.room_id,
                            cur.live_create_time,
                        )
                return "started"

            # Reset UI cleanly from 'status_preparing' / 'status_recording' back to real live/offline state!
            with self._lock:
                if streamer_id in self._snapshots:
                    cur = self._snapshots[streamer_id]
                    restore_st = (
                        fallback_st
                        if cur.status in ("status_preparing", "status_recording")
                        else cur.status
                    )
                    cur.status = restore_st
                    self.status_updated.emit(
                        streamer_id,
                        restore_st,
                        cur.room_title,
                        cur.room_id,
                        cur.live_create_time if restore_st != "status_offline" else 0,
                    )

            if res.status == "offline":
                self._set_obs_state(False)

            if res.err_key and (
                is_manual
                or res.err_key
                in (
                    "err_obs_fake_start",
                    "err_obs_profile_missing",
                    "err_obs_busy_conflict",
                    "err_browser_page_403",
                )
            ):
                if is_manual or fsm is None or not fsm.obs_conflict_notified:
                    if fsm is not None and res.status == "busy":
                        fsm.obs_conflict_notified = True
                    self.alert_requested.emit(
                        "alert_title", res.err_key, res.err_params
                    )

            if res.status in ("busy", "offline"):
                note_key = (
                    "notify_obs_busy"
                    if res.status == "busy"
                    else "notify_obs_offline"
                )
                if fsm is not None and not fsm.obs_conflict_notified:
                    fsm.obs_conflict_notified = True
                    self.streamer_went_live.emit(
                        streamer_id, snap.room_title, note_key
                    )
            return res.status

        # Engine A: Local MP3 / MP4
        loc_res = await self.local_rec.start_session_checked(
            snap,
            direct_source_override=direct_source,
            prefetched_stream_url=prefetched_stream_url,
        )
        if loc_res.ok:
            with self._lock:
                if streamer_id in self._snapshots:
                    cur = self._snapshots[streamer_id]
                    cur.status = "status_recording"
                    if cur.live_detected_mono is None:
                        cur.live_detected_mono = time.monotonic()
                    self.status_updated.emit(
                        streamer_id,
                        "status_recording",
                        cur.room_title,
                        cur.room_id,
                        cur.live_create_time,
                    )
            return "started"

        # Restore UI status from 'status_preparing' and popup exact error reason!
        restore_local_st = (
            "status_offline"
            if loc_res.err_key == "err_manual_not_live"
            else fallback_st
        )
        emit_restore: tuple[str, str, str, str, int] | None = None
        should_alert_local = False
        with self._lock:
            if streamer_id in self._snapshots:
                cur = self._snapshots[streamer_id]
                cur.status = restore_local_st
                if restore_local_st == "status_offline":
                    cur.room_title = ""
                    cur.room_id = ""
                    cur.live_create_time = 0
                    cur.live_clock_offset = 0
                    cur.live_detected_mono = None
                emit_restore = (
                    streamer_id,
                    restore_local_st,
                    cur.room_title,
                    cur.room_id,
                    cur.live_create_time if restore_local_st != "status_offline" else 0,
                )
            if loc_res.err_key:
                if is_manual:
                    should_alert_local = True
                else:
                    fsm_local = self._fsms.get(streamer_id)
                    if fsm_local is None or not fsm_local.local_err_notified:
                        if fsm_local is not None:
                            fsm_local.local_err_notified = True
                        should_alert_local = True

        if emit_restore is not None:
            self.status_updated.emit(*emit_restore)

        if should_alert_local and loc_res.err_key:
            self.alert_requested.emit(
                "alert_title", loc_res.err_key, loc_res.err_params
            )
        return "failed"

    async def _handle_stop_record(
        self, streamer_id: str, target_after_stop: str = "status_offline"
    ) -> None:
        with self._lock:
            latest_nick = (
                self._snapshots[streamer_id].nickname
                if streamer_id in self._snapshots
                else ""
            )

        rec1 = await self.local_rec.stop_and_finalize(streamer_id)
        if rec1 is not None:
            self.recording_completed.emit(rec1)
        for media_dur, wall_dur in self.local_rec.pop_short_duration_warnings():
            self.alert_requested.emit(
                "alert_title",
                "warn_recording_short_duration",
                {"media_dur": media_dur, "wall_dur": wall_dur},
            )

        rec2 = await self.obs_rec.stop_and_finalize(
            streamer_id, latest_nickname=latest_nick
        )
        if rec2 is not None:
            self.recording_completed.emit(rec2)

        emit_stop: tuple[str, str, str, str, int] | None = None
        with self._lock:
            snap = self._snapshots.get(streamer_id)
            fsm = self._fsms.get(streamer_id)
            if fsm is not None:
                fsm.was_recording = False
            if snap is not None:
                if target_after_stop == "keep_live_or_offline":
                    if snap.status in ("status_recording", "status_preparing"):
                        new_st = (
                            snap.pre_prepare_status
                            if snap.status == "status_preparing"
                            and snap.pre_prepare_status in ("status_live", "status_away", "status_offline")
                            else "status_live"
                        )
                    else:
                        new_st = snap.status
                else:
                    new_st = target_after_stop
                snap.status = new_st
                emit_stop = (
                    streamer_id,
                    new_st,
                    snap.room_title,
                    snap.room_id,
                    snap.live_create_time if new_st != "status_offline" else 0,
                )
        if emit_stop is not None:
            self.status_updated.emit(*emit_stop)

    async def _poll_one_streamer(
        self,
        client: TikTokHttpClient,
        snap: Streamer,
        need_prof: bool,
        proxy: str,
        is_priority: bool = False,
    ) -> None:
        sid = snap.id
        prefer_live = snap.status in (
            "status_live",
            "status_away",
            "status_recording",
        )
        with self._lock:
            need_startup_hist = sid not in self._initial_history_synced
            known_last_rid = snap.last_room_id
        res: TikTokProbeResult = await client.probe_streamer(
            snap.username,
            configured_proxy=proxy,
            need_profile_meta=need_prof,
            prefer_live_endpoint=prefer_live,
            known_room_id=snap.room_id if prefer_live else "",
            prefer_video=(snap.mode == "mode_local_mp4"),
            is_priority=is_priority,
            fetch_offline_history=need_startup_hist,
            known_last_room_id=known_last_rid,
            tiktok_cookie=self._settings.tiktok_cookie,
        )
        now = time.monotonic()

        if not res.ok:
            if res.display_name:
                self.profile_fetched.emit(sid, res.display_name, "")
            if res.error == "rate_limited" and res.retry_after > 0:
                # Gentle backoff on 403/rate-limit (18s -> 28s -> 40s -> cap 55s) so live detection stays responsive
                with self._lock:
                    fsm = self._fsms.get(sid)
                    if fsm is not None:
                        fsm.error_streak += 1
                        step_delays = (18.0, 28.0, 40.0, 55.0)
                        backoff = step_delays[min(fsm.error_streak - 1, len(step_delays) - 1)]
                        fsm.next_poll_at = (
                            now + backoff + random.uniform(1.0, 4.0)
                        )
                return

            with self._lock:
                fsm = self._fsms.get(sid)
                if fsm is not None:
                    fsm.error_streak += 1
                    backoff = min(
                        180.0, 15.0 * (2 ** min(fsm.error_streak - 1, 4))
                    )
                    fsm.next_poll_at = now + backoff
                    streak = fsm.error_streak
                else:
                    streak = 1
            self._conn_error_streak += 1
            if streak >= 2 and self._conn_error_streak >= 4:
                self._set_conn_state("error")
                with self._lock:
                    self._next_heartbeat_at = min(
                        self._next_heartbeat_at, now + 20.0
                    )
            return

        self._conn_error_streak = 0
        self._set_conn_state("connected")
        with self._lock:
            self._next_heartbeat_at = now + 90.0

        avatar_path = ""
        if res.avatar_url and (
            need_prof
            or not snap.avatar_path
            or not os.path.isfile(snap.avatar_path)
        ):
            avatar_path = await client.download_and_cache_avatar(
                snap.username, res.avatar_url, configured_proxy=proxy
            )
        if res.display_name or avatar_path:
            self.profile_fetched.emit(sid, res.display_name, avatar_path)

        # Record & emit last live session timestamps (startup sync, live start, or stream end)
        emit_last_live: tuple[str, str, int, int, str] | None = None
        with self._lock:
            self._initial_history_synced.add(sid)
            live_snap_h = self._snapshots.get(sid)
            if live_snap_h is not None:
                l_rid = res.last_room_id or res.room_id
                l_st = res.last_start_time or res.create_time
                l_ft = res.last_finish_time
                l_ti = res.last_room_title or res.room_title
                changed_last = False
                if l_rid and l_rid != live_snap_h.last_room_id:
                    live_snap_h.last_room_id = l_rid
                    changed_last = True
                if l_st > 0 and l_st != live_snap_h.last_start_time:
                    live_snap_h.last_start_time = l_st
                    changed_last = True
                if l_ft > 0 and l_ft != live_snap_h.last_finish_time:
                    live_snap_h.last_finish_time = l_ft
                    changed_last = True
                if l_rid and (l_st > 0 or l_ft > 0) and (changed_last or need_startup_hist):
                    emit_last_live = (sid, l_rid, l_st, l_ft, l_ti)
        if emit_last_live is not None:
            self.last_live_updated.emit(*emit_last_live)

        prev_status = snap.status
        transition = FSMTransition(new_status=prev_status)
        auto_rec_enabled = False
        effective_nick = snap.nickname
        custom_dir = snap.custom_save_dir
        effective_ct = snap.live_create_time
        status_payload_changed = False
        emit_ended_live: tuple[str, str, int, int, str] | None = None

        with self._lock:
            fsm = self._fsms.get(sid)
            live_snap = self._snapshots.get(sid)
            if fsm is not None and live_snap is not None:
                fsm.error_streak = 0
                fsm.force_profile_fetch = False
                if avatar_path:
                    live_snap.avatar_path = avatar_path
                if res.display_name and not live_snap.nickname_custom:
                    live_snap.nickname = res.display_name
                effective_nick = live_snap.nickname
                custom_dir = live_snap.custom_save_dir

                prev_room_title = live_snap.room_title
                prev_room_id = live_snap.room_id
                prev_ct = live_snap.live_create_time

                if res.room_title:
                    live_snap.room_title = res.room_title
                if res.room_id:
                    live_snap.room_id = res.room_id
                if res.create_time > 0:
                    live_snap.live_create_time = res.create_time
                if res.server_now > 0:
                    live_snap.live_clock_offset = int(time.time()) - int(res.server_now)
                else:
                    live_snap.live_clock_offset = 0

                prev_status = live_snap.status
                auto_rec_enabled = live_snap.auto_record
                status_payload_changed = True
                if live_snap.monitor_enabled:
                    transition = fsm.apply_probe(
                        prev_status,
                        res.probe_status,
                        grace_seconds=self._settings.grace_seconds,
                        probe_create_time=res.create_time,
                        now=now,
                    )
                    live_snap.status = transition.new_status
                    if transition.new_status == "status_offline":
                        # If the streamer just finished a live session in this app, update last_finish_time
                        # immediately (zero extra polling / zero extra memory!)
                        if prev_status in (
                            "status_live",
                            "status_away",
                            "status_recording",
                            "status_preparing",
                        ):
                            grace_offset = (
                                max(0, int(self._settings.grace_seconds))
                                if prev_status == "status_away"
                                else 0
                            )
                            approx_end = max(1, int(time.time()) - grace_offset)
                            ended_ft = (
                                int(res.last_finish_time)
                                if int(res.last_finish_time or 0) > 0
                                else approx_end
                            )
                            ended_st = int(
                                live_snap.live_create_time
                                or live_snap.last_start_time
                                or res.last_start_time
                                or 0
                            )
                            if ended_st > 0 and ended_ft < ended_st:
                                ended_ft = int(time.time())
                            ended_rid = (
                                live_snap.room_id
                                or live_snap.last_room_id
                                or res.last_room_id
                                or ""
                            )
                            ended_title = (
                                live_snap.room_title
                                or res.last_room_title
                                or ""
                            )
                            live_snap.last_finish_time = ended_ft
                            if ended_rid:
                                live_snap.last_room_id = ended_rid
                            if ended_st > 0:
                                live_snap.last_start_time = ended_st
                            emit_ended_live = (
                                sid,
                                ended_rid,
                                ended_st,
                                ended_ft,
                                ended_title,
                            )
                        live_snap.live_create_time = 0
                        live_snap.live_clock_offset = 0
                        live_snap.live_detected_mono = None
                    else:
                        if live_snap.live_detected_mono is None or transition.is_new_session:
                            live_snap.live_detected_mono = time.monotonic()
                    effective_ct = live_snap.live_create_time
                    status_payload_changed = (
                        transition.new_status != prev_status
                        or transition.is_new_session
                        or (
                            transition.new_status != "status_offline"
                            and (
                                live_snap.room_id != prev_room_id
                                or live_snap.room_title != prev_room_title
                                or effective_ct != prev_ct
                            )
                        )
                    )

                if live_snap.status in (
                    "status_live",
                    "status_away",
                    "status_recording",
                ):
                    fsm.next_poll_at = now + random.uniform(14.0, 18.0)
                elif live_snap.is_pinned or live_snap.id == self._settings.watch_streamer_id:
                    # Poll pinned / starred-watch streamers faster (~18-24s) so you catch them live quickly
                    fsm.next_poll_at = now + random.uniform(18.0, 24.0)
                else:
                    fsm.next_poll_at = now + random.uniform(32.0, 45.0)

        # Ensure `<录制根目录>/<主播名称>/` subfolder exists automatically once effective name is known
        if effective_nick:
            await asyncio.to_thread(
                self._ensure_streamer_subfolder_safe,
                effective_nick,
                snap.username,
                custom_dir,
            )

        new_ui_status = transition.new_status

        # If `create_time` changed mid-session (`is_new_session`), finalize previous recording cleanly first!
        if transition.is_new_session and (
            self.local_rec.has_session(sid) or self.obs_rec.has_session(sid)
        ):
            await self._handle_stop_record(sid, target_after_stop=new_ui_status)

        if emit_ended_live is not None:
            self.last_live_updated.emit(*emit_ended_live)

        if status_payload_changed:
            self.status_updated.emit(
                sid, new_ui_status, res.room_title, res.room_id, effective_ct
            )

        # Case A: Stream confirmed ended (after 45s grace) -> finalize active recording!
        if new_ui_status == "status_offline" and (
            self.local_rec.has_session(sid) or self.obs_rec.has_session(sid)
        ):
            await self._handle_stop_record(sid, target_after_stop="status_offline")
            return

        # Case B: Stream recovered from 45s AWAY back to RECORDING -> ensure FFmpeg segment active!
        if new_ui_status == "status_recording" and self.local_rec.has_session(sid):
            with self._lock:
                cur_snap = self._snapshots.get(sid)
            if cur_snap is not None:
                await self.local_rec.maintain_session_on_live(cur_snap)

        # Case C: Stream is LIVE & Auto-Record is ON -> start Engine A or Engine B!
        should_notify = transition.should_notify_live
        if new_ui_status == "status_live" and auto_rec_enabled:
            with self._lock:
                already_starting = sid in self._starting_ids
                if not already_starting:
                    self._starting_ids.add(sid)
            if not already_starting:
                try:
                    outcome = await self._handle_start_record(
                        sid,
                        direct_source=res.stream_url if snap.mode != "mode_obs" else "",
                        is_manual=False,
                        client=client,
                    )
                    if outcome in ("busy", "offline"):
                        should_notify = False
                finally:
                    with self._lock:
                        self._starting_ids.discard(sid)

        if should_notify:
            self.streamer_went_live.emit(sid, res.room_title, "")
