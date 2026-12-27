"""Per-streamer 45-second grace debounce FSM with `create_time` new-session detection."""

from __future__ import annotations

from dataclasses import dataclass
import time


@dataclass
class FSMTransition:
    new_status: str
    should_notify_live: bool = False
    is_new_session: bool = False  # True when `create_time` changed mid-away/live -> restart session!


@dataclass
class StreamerFSM:
    """
    Per-streamer debounce state machine:
    - Default grace buffer shortened to 45 seconds.
    - Tracks TikTok room `create_time` (Unix timestamp): if `create_time` changes to a newer
      positive value while in LIVE / RECORDING / AWAY, immediately treats it as a brand-new
      stream session (`is_new_session=True`), clearing any stale AWAY state.
    """

    streamer_id: str
    away_since: float | None = None
    was_recording: bool = False
    notified_this_session: bool = False
    obs_conflict_notified: bool = False
    local_err_notified: bool = False
    active_create_time: int = 0
    next_poll_at: float = 0.0
    error_streak: int = 0
    force_profile_fetch: bool = False

    def reset_to_offline(self) -> None:
        self.away_since = None
        self.was_recording = False
        self.notified_this_session = False
        self.obs_conflict_notified = False
        self.local_err_notified = False
        self.active_create_time = 0

    def apply_probe(
        self,
        current_ui_status: str,
        probe_status: str,
        grace_seconds: int = 45,
        probe_create_time: int = 0,
        now: float | None = None,
    ) -> FSMTransition:
        """
        Apply probe ('live' | 'away' | 'offline') and `probe_create_time` to `current_ui_status`.
        """
        t = now if now is not None else time.monotonic()
        grace = max(5, int(grace_seconds))
        ct = int(probe_create_time or 0)

        # Detect brand-new live session when `create_time` refreshes to a different positive timestamp!
        new_session_detected = (
            probe_status in ("live", "away")
            and ct > 0
            and self.active_create_time > 0
            and ct != self.active_create_time
        )
        if new_session_detected:
            self.active_create_time = ct
            self.away_since = None
            self.obs_conflict_notified = False
            self.local_err_notified = False
            if probe_status == "live":
                self.notified_this_session = True
                self.was_recording = False
                return FSMTransition(
                    new_status="status_live",
                    should_notify_live=True,
                    is_new_session=True,
                )
            self.away_since = t
            self.notified_this_session = False
            self.was_recording = False
            return FSMTransition(
                new_status="status_away",
                should_notify_live=False,
                is_new_session=True,
            )

        if probe_status in ("live", "away") and ct > 0 and self.active_create_time == 0:
            self.active_create_time = ct

        # 1. From OFFLINE
        if current_ui_status == "status_offline":
            if probe_status == "live":
                self.away_since = None
                self.was_recording = False
                if ct > 0:
                    self.active_create_time = ct
                should_notify = not self.notified_this_session
                self.notified_this_session = True
                return FSMTransition("status_live", should_notify_live=should_notify)
            if probe_status == "away":
                self.away_since = t
                self.was_recording = False
                if ct > 0:
                    self.active_create_time = ct
                return FSMTransition("status_away", should_notify_live=False)

            self.reset_to_offline()
            return FSMTransition("status_offline", should_notify_live=False)

        # 2. From LIVE, PREPARING, or RECORDING
        if current_ui_status in ("status_live", "status_preparing", "status_recording"):
            if probe_status == "live":
                self.away_since = None
                if not self.notified_this_session:
                    self.notified_this_session = True
                    return FSMTransition(current_ui_status, should_notify_live=True)
                return FSMTransition(current_ui_status, should_notify_live=False)

            # Anchor paused ('away') or brief stream drop ('offline') -> enter 45s grace window
            self.was_recording = current_ui_status == "status_recording"
            self.away_since = t
            return FSMTransition("status_away", should_notify_live=False)

        # 3. From AWAY (inside 45s grace window)
        if current_ui_status == "status_away":
            if probe_status == "live":
                self.away_since = None
                restored = (
                    "status_recording" if self.was_recording else "status_live"
                )
                should_notify = not self.notified_this_session
                self.notified_this_session = True
                return FSMTransition(restored, should_notify_live=should_notify)

            if self.away_since is None:
                self.away_since = t
            if (t - self.away_since) >= grace:
                self.reset_to_offline()
                return FSMTransition("status_offline", should_notify_live=False)
            return FSMTransition("status_away", should_notify_live=False)

        return FSMTransition(current_ui_status, should_notify_live=False)
