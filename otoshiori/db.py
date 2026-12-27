"""SQLite local persistence with strict Windows backslash absolute path normalization & auto-relocation repair."""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Iterator

from .browser_scanner import (
    BrowserEntry,
    deserialize_browsers,
    scan_installed_browsers,
    serialize_browsers,
)
from .models import (
    DATA_DIR,
    AppSettings,
    LiveSessionRecord,
    RecordingRecord,
    Streamer,
    norm_abs_win_path,
    normalize_mode_key,
    resolve_configured_root_dir,
    resolve_streamer_archive_dir,
)


DEFAULT_DB_PATH = DATA_DIR / "otoshiori.db"
DEFAULT_SECRETS_PATH = DATA_DIR / "secrets.local.json"

logger = logging.getLogger("otoshiori.db")


class StorageManager:
    """Thread-safe SQLite database + auto-migrating schema + normalized absolute path storage."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        secrets_path: Path = DEFAULT_SECRETS_PATH,
    ) -> None:
        self.db_path = Path(norm_abs_win_path(db_path))
        self.secrets_path = Path(norm_abs_win_path(secrets_path))
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_and_migrate_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_and_migrate_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS streamers (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    nickname TEXT NOT NULL,
                    nickname_custom INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'mode_local_mp3',
                    obs_profile TEXT NOT NULL DEFAULT '',
                    group_name TEXT NOT NULL DEFAULT '',
                    custom_save_dir TEXT NOT NULL DEFAULT '',
                    monitor_enabled INTEGER NOT NULL DEFAULT 1,
                    auto_record INTEGER NOT NULL DEFAULT 0,
                    is_pinned INTEGER NOT NULL DEFAULT 0,
                    avatar_color TEXT NOT NULL DEFAULT '#5A6B5E',
                    avatar_path TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS streamer_groups (
                    name TEXT PRIMARY KEY,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS recording_history (
                    id TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    username TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    file_format TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    obs_profile TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL,
                    ended_at TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    folder_path TEXT NOT NULL,
                    avatar_color TEXT NOT NULL DEFAULT '#5A6B5E',
                    avatar_path TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_sessions (
                    room_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    start_time INTEGER NOT NULL DEFAULT 0,
                    finish_time INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_live_sessions_user
                    ON live_sessions(username, start_time DESC);
                """
            )

            s_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(streamers)").fetchall()
            }
            for col_name, col_def in (
                ("obs_profile", "TEXT NOT NULL DEFAULT ''"),
                ("group_name", "TEXT NOT NULL DEFAULT ''"),
                ("custom_save_dir", "TEXT NOT NULL DEFAULT ''"),
                ("last_room_id", "TEXT NOT NULL DEFAULT ''"),
                ("last_start_time", "INTEGER NOT NULL DEFAULT 0"),
                ("last_finish_time", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in s_cols:
                    conn.execute(
                        f"ALTER TABLE streamers ADD COLUMN {col_name} {col_def}"
                    )

            h_cols = {
                r["name"]
                for r in conn.execute(
                    "PRAGMA table_info(recording_history)"
                ).fetchall()
            }
            if "obs_profile" not in h_cols:
                conn.execute(
                    "ALTER TABLE recording_history ADD COLUMN obs_profile TEXT NOT NULL DEFAULT ''"
                )

            mig_row = conn.execute(
                "SELECT value FROM preferences WHERE key = 'migrated_grace_45'"
            ).fetchone()
            if mig_row is None:
                g_row = conn.execute(
                    "SELECT value FROM preferences WHERE key = 'grace_seconds'"
                ).fetchone()
                if g_row is not None and g_row["value"] == "180":
                    conn.execute(
                        "UPDATE preferences SET value = '45' WHERE key = 'grace_seconds'"
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO preferences (key, value) VALUES ('migrated_grace_45', '1')"
                )

    def _get_configured_save_root_unlocked(self, conn: sqlite3.Connection) -> str:
        row = conn.execute(
            "SELECT value FROM preferences WHERE key = 'save_dir'"
        ).fetchone()
        raw = str(row["value"]).strip() if row is not None else ""
        return str(resolve_configured_root_dir(raw))

    # --- Settings & Gitignored Secrets ---

    def load_settings(self) -> AppSettings:
        settings = AppSettings()
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute("SELECT key, value FROM preferences").fetchall()
                prefs = {r["key"]: r["value"] for r in rows}

            sec_raw: dict | None = None
            if self.secrets_path.is_file():
                try:
                    parsed = json.loads(self.secrets_path.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        sec_raw = parsed
                except Exception as exc:
                    logger.warning("Failed to read secrets file: %s", exc)

        if "save_dir" in prefs and prefs["save_dir"].strip():
            settings.save_dir = norm_abs_win_path(prefs["save_dir"])
        else:
            settings.save_dir = norm_abs_win_path(settings.save_dir)

        if "obs_port" in prefs:
            try:
                settings.obs_port = int(prefs["obs_port"])
            except ValueError:
                pass
        if "browser_path" in prefs and prefs["browser_path"].strip():
            settings.browser_path = norm_abs_win_path(prefs["browser_path"])
        if "grace_seconds" in prefs:
            try:
                settings.grace_seconds = max(5, int(prefs["grace_seconds"]))
            except ValueError:
                pass
        if prefs.get("theme_mode") in ("dark", "light", "system"):
            settings.theme_mode = prefs["theme_mode"]
        if prefs.get("language") in ("zh", "ja"):
            settings.language = prefs["language"]
        if prefs.get("sort_mode") in ("status", "added"):
            settings.sort_mode = prefs["sort_mode"]
        if "active_group" in prefs:
            settings.active_group = prefs["active_group"]
        if "mini_window_enabled" in prefs:
            settings.mini_window_enabled = prefs["mini_window_enabled"] == "1"
        if "watch_streamer_id" in prefs:
            settings.watch_streamer_id = str(prefs["watch_streamer_id"]).strip()
        if "obs_profiles_cache" in prefs:
            try:
                arr = json.loads(prefs["obs_profiles_cache"])
                if isinstance(arr, list):
                    settings.obs_profiles_cache = [
                        str(x) for x in arr if str(x).strip()
                    ]
            except Exception:
                pass
        if "obs_current_profile" in prefs:
            settings.obs_current_profile = prefs["obs_current_profile"]
        if prefs.get("stream_quality") in ("origin", "hd", "sd"):
            settings.stream_quality = prefs["stream_quality"]

        if sec_raw is not None:
            settings.obs_password = str(sec_raw.get("obs_password", ""))
            settings.proxy_url = str(sec_raw.get("proxy_url", ""))
            settings.tiktok_cookie = str(sec_raw.get("tiktok_cookie", ""))
        return settings

    def save_settings(self, settings: AppSettings) -> None:
        if settings.save_dir.strip():
            settings.save_dir = norm_abs_win_path(settings.save_dir)
        if settings.browser_path.strip():
            settings.browser_path = norm_abs_win_path(settings.browser_path)

        items = [
            ("save_dir", settings.save_dir),
            ("obs_port", str(settings.obs_port)),
            ("browser_path", settings.browser_path),
            ("grace_seconds", str(settings.grace_seconds)),
            ("theme_mode", settings.theme_mode),
            ("language", settings.language),
            ("sort_mode", settings.sort_mode),
            ("active_group", settings.active_group),
            ("mini_window_enabled", "1" if settings.mini_window_enabled else "0"),
            ("watch_streamer_id", settings.watch_streamer_id),
            (
                "obs_profiles_cache",
                json.dumps(settings.obs_profiles_cache, ensure_ascii=False),
            ),
            ("obs_current_profile", settings.obs_current_profile),
            ("stream_protocol", settings.stream_protocol),
            ("stream_quality", settings.stream_quality),
        ]
        with self._lock:
            with self._connect() as conn:
                conn.executemany(
                    "INSERT INTO preferences (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    items,
                )

            self.secrets_path.parent.mkdir(parents=True, exist_ok=True)
            sec_payload = {
                "obs_password": settings.obs_password,
                "proxy_url": settings.proxy_url,
                "tiktok_cookie": settings.tiktok_cookie,
            }
            tmp_path = self.secrets_path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(sec_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(str(tmp_path), str(self.secrets_path))

    def set_preference(self, key: str, value: str) -> None:
        if key in ("save_dir", "browser_path") and value.strip():
            value = norm_abs_win_path(value)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO preferences (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_preference(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM preferences WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else default

    # --- Cached Browser Scanner ---

    def load_or_scan_browsers(
        self, force_rescan: bool = False
    ) -> list[BrowserEntry]:
        if not force_rescan:
            cached_raw = self.get_preference("browser_cache_json", "")
            cached = deserialize_browsers(cached_raw)
            if cached:
                return cached

        scanned = scan_installed_browsers()
        self.set_preference("browser_cache_json", serialize_browsers(scanned))
        return scanned

    # --- Streamer Groups CRUD ---

    def load_groups(self) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT name FROM streamer_groups ORDER BY sort_order ASC, created_at ASC"
            ).fetchall()
        return [str(r["name"]) for r in rows if str(r["name"]).strip()]

    def add_group(self, name: str) -> bool:
        clean = name.strip()
        if not clean:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 AS nxt FROM streamer_groups"
            ).fetchone()
            nxt = int(cur["nxt"]) if cur else 0
            conn.execute(
                "INSERT OR IGNORE INTO streamer_groups (name, sort_order, created_at) "
                "VALUES (?, ?, ?)",
                (clean, nxt, time.time()),
            )
        return True

    def rename_group(self, old_name: str, new_name: str) -> bool:
        old_clean = old_name.strip()
        new_clean = new_name.strip()
        if not old_clean or not new_clean or old_clean == new_clean:
            return False
        with self._lock, self._connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM streamer_groups WHERE name = ?", (new_clean,)
            ).fetchone()
            if exists:
                return False
            conn.execute(
                "UPDATE streamer_groups SET name = ? WHERE name = ?",
                (new_clean, old_clean),
            )
            conn.execute(
                "UPDATE streamers SET group_name = ? WHERE group_name = ?",
                (new_clean, old_clean),
            )
        return True

    def delete_group(self, name: str) -> None:
        clean = name.strip()
        if not clean:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM streamer_groups WHERE name = ?", (clean,))
            conn.execute(
                "UPDATE streamers SET group_name = '' WHERE group_name = ?",
                (clean,),
            )

    # --- Streamers CRUD ---

    def load_streamers(self) -> list[Streamer]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM streamers ORDER BY is_pinned DESC, created_at DESC"
            ).fetchall()
        result: list[Streamer] = []
        for r in rows:
            keys = r.keys()
            c_dir = r["custom_save_dir"] if "custom_save_dir" in keys else ""
            av_p = r["avatar_path"]
            result.append(
                Streamer(
                    id=r["id"],
                    username=r["username"],
                    nickname=r["nickname"],
                    status="status_offline",
                    mode=normalize_mode_key(r["mode"]),
                    obs_profile=r["obs_profile"] if "obs_profile" in keys else "",
                    group_name=r["group_name"] if "group_name" in keys else "",
                    custom_save_dir=norm_abs_win_path(c_dir) if c_dir else "",
                    monitor_enabled=bool(r["monitor_enabled"]),
                    auto_record=bool(r["auto_record"]),
                    is_pinned=bool(r["is_pinned"]),
                    nickname_custom=bool(r["nickname_custom"]),
                    avatar_color=r["avatar_color"],
                    avatar_path=norm_abs_win_path(av_p) if av_p else "",
                    created_at=float(r["created_at"]),
                    last_room_id=str(r["last_room_id"]) if "last_room_id" in keys else "",
                    last_start_time=int(r["last_start_time"] or 0) if "last_start_time" in keys else 0,
                    last_finish_time=int(r["last_finish_time"] or 0) if "last_finish_time" in keys else 0,
                )
            )
        return result

    def upsert_streamer(self, s: Streamer) -> None:
        s.mode = normalize_mode_key(s.mode)
        if s.custom_save_dir.strip():
            s.custom_save_dir = norm_abs_win_path(s.custom_save_dir)
        if s.avatar_path.strip():
            s.avatar_path = norm_abs_win_path(s.avatar_path)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO streamers (
                    id, username, nickname, nickname_custom, mode,
                    obs_profile, group_name, custom_save_dir,
                    monitor_enabled, auto_record, is_pinned,
                    avatar_color, avatar_path, created_at,
                    last_room_id, last_start_time, last_finish_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    username=excluded.username,
                    nickname=excluded.nickname,
                    nickname_custom=excluded.nickname_custom,
                    mode=excluded.mode,
                    obs_profile=excluded.obs_profile,
                    group_name=excluded.group_name,
                    custom_save_dir=excluded.custom_save_dir,
                    monitor_enabled=excluded.monitor_enabled,
                    auto_record=excluded.auto_record,
                    is_pinned=excluded.is_pinned,
                    avatar_color=excluded.avatar_color,
                    avatar_path=excluded.avatar_path,
                    last_room_id=CASE WHEN excluded.last_room_id != '' THEN excluded.last_room_id ELSE streamers.last_room_id END,
                    last_start_time=CASE WHEN excluded.last_start_time > 0 THEN excluded.last_start_time ELSE streamers.last_start_time END,
                    last_finish_time=CASE WHEN excluded.last_finish_time > 0 THEN excluded.last_finish_time ELSE streamers.last_finish_time END
                """,
                (
                    s.id,
                    s.username.lower(),
                    s.nickname,
                    1 if s.nickname_custom else 0,
                    s.mode,
                    s.obs_profile,
                    s.group_name,
                    s.custom_save_dir,
                    1 if s.monitor_enabled else 0,
                    1 if s.auto_record else 0,
                    1 if s.is_pinned else 0,
                    s.avatar_color,
                    s.avatar_path,
                    s.created_at,
                    s.last_room_id,
                    int(s.last_start_time or 0),
                    int(s.last_finish_time or 0),
                ),
            )

    def update_streamer_last_live(
        self,
        streamer_id: str,
        last_room_id: str = "",
        last_start_time: int = 0,
        last_finish_time: int = 0,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE streamers
                SET last_room_id = CASE WHEN ? != '' THEN ? ELSE last_room_id END,
                    last_start_time = CASE WHEN ? > 0 THEN ? ELSE last_start_time END,
                    last_finish_time = CASE WHEN ? > 0 THEN ? ELSE last_finish_time END
                WHERE id = ?
                """,
                (
                    last_room_id,
                    last_room_id,
                    int(last_start_time or 0),
                    int(last_start_time or 0),
                    int(last_finish_time or 0),
                    int(last_finish_time or 0),
                    streamer_id,
                ),
            )

    def upsert_live_session(
        self,
        room_id: str,
        username: str,
        start_time: int = 0,
        finish_time: int = 0,
        title: str = "",
    ) -> None:
        rid = str(room_id or "").strip()
        uname = str(username or "").lstrip("@").strip().lower()
        if not rid or not uname or (int(start_time or 0) <= 0 and int(finish_time or 0) <= 0):
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO live_sessions (room_id, username, start_time, finish_time, title, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    username = excluded.username,
                    start_time = CASE WHEN excluded.start_time > 0 THEN excluded.start_time ELSE live_sessions.start_time END,
                    finish_time = CASE WHEN excluded.finish_time > 0 THEN excluded.finish_time ELSE live_sessions.finish_time END,
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE live_sessions.title END,
                    updated_at = excluded.updated_at
                """,
                (
                    rid,
                    uname,
                    int(start_time or 0),
                    int(finish_time or 0),
                    str(title or "").strip(),
                    time.time(),
                ),
            )

    def load_live_sessions(
        self, username: str, limit: int = 50
    ) -> list[LiveSessionRecord]:
        uname = str(username or "").lstrip("@").strip().lower()
        if not uname:
            return []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT room_id, username, start_time, finish_time, title, updated_at
                FROM live_sessions
                WHERE username = ?
                ORDER BY COALESCE(NULLIF(start_time, 0), finish_time) DESC
                LIMIT ?
                """,
                (uname, int(limit)),
            ).fetchall()
        return [
            LiveSessionRecord(
                room_id=str(r["room_id"]),
                username=str(r["username"]),
                start_time=int(r["start_time"] or 0),
                finish_time=int(r["finish_time"] or 0),
                title=str(r["title"] or ""),
                updated_at=float(r["updated_at"] or 0.0),
            )
            for r in rows
        ]

    def delete_streamer(self, streamer_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM streamers WHERE id = ?", (streamer_id,))

    # --- Recording History CRUD (Strict Backslash AbsPath + Load-Time Relocation Repair) ---

    def _normalize_and_repair_record_paths(
        self,
        raw_fp: str,
        raw_folder: str,
        nickname: str,
        username: str,
        save_root: str,
    ) -> tuple[str, str]:
        """
        Normalize historical `file_path` & `folder_path` to strict Windows backslash absolute paths:
        - Resolves legacy relative paths against `save_root` (if matching file/dir exists there) or `APP_ROOT`.
        - If `abs_fp` does not exist on disk, searches `<save_root>\\<主播名称>\\<文件名>` (and `<folder_path>\\<主播名称>\\<文件名>`)
          to auto-repair relocated archives!
        """
        fp_s = (raw_fp or "").strip().strip('"').strip("'")
        fd_s = (raw_folder or "").strip().strip('"').strip("'")

        abs_fp = ""
        if fp_s and fp_s != ".":
            if os.path.isabs(fp_s):
                abs_fp = os.path.abspath(os.path.normpath(fp_s))
            else:
                # Relative legacy path: check under `save_root` first, then `APP_ROOT`
                cand_save = os.path.abspath(
                    os.path.normpath(os.path.join(save_root, fp_s))
                )
                cand_app = norm_abs_win_path(fp_s)
                if os.path.exists(cand_save):
                    abs_fp = cand_save
                elif os.path.exists(cand_app):
                    abs_fp = cand_app
                else:
                    abs_fp = cand_save

        abs_fd = ""
        if fd_s and fd_s != ".":
            if os.path.isabs(fd_s):
                abs_fd = os.path.abspath(os.path.normpath(fd_s))
            else:
                cand_fd_save = os.path.abspath(
                    os.path.normpath(os.path.join(save_root, fd_s))
                )
                cand_fd_app = norm_abs_win_path(fd_s)
                abs_fd = (
                    cand_fd_save
                    if os.path.exists(cand_fd_save)
                    else (
                        cand_fd_app
                        if os.path.exists(cand_fd_app)
                        else cand_fd_save
                    )
                )

        # Auto-relocate check if original file was moved into `<录制根目录>\<主播名称>\<文件名>`
        if abs_fp and not os.path.isfile(abs_fp):
            fname = os.path.basename(abs_fp)
            if fname and (nickname or username):
                search_roots = [save_root]
                if abs_fd and abs_fd not in search_roots:
                    search_roots.append(abs_fd)
                for r_base in search_roots:
                    sub_dir = str(
                        resolve_streamer_archive_dir(
                            r_base, nickname, username, create=False
                        )
                    )
                    relocated = os.path.abspath(
                        os.path.normpath(os.path.join(sub_dir, fname))
                    )
                    if os.path.isfile(relocated):
                        abs_fp = relocated
                        abs_fd = os.path.abspath(
                            os.path.normpath(os.path.dirname(relocated))
                        )
                        break

        if abs_fp and not abs_fd:
            abs_fd = os.path.abspath(os.path.normpath(os.path.dirname(abs_fp)))
        if not abs_fd:
            if nickname or username:
                sub = str(
                    resolve_streamer_archive_dir(
                        save_root, nickname, username, create=False
                    )
                )
                abs_fd = sub if os.path.isdir(sub) else save_root
            else:
                abs_fd = save_root

        return abs_fp, abs_fd

    def load_history(self, limit: int = 300) -> list[RecordingRecord]:
        repaired_updates: list[tuple[str, str, str]] = []
        out: list[RecordingRecord] = []

        with self._lock, self._connect() as conn:
            save_root = self._get_configured_save_root_unlocked(conn)
            rows = conn.execute(
                "SELECT * FROM recording_history ORDER BY ended_at DESC LIMIT ?",
                (limit,),
            ).fetchall()

        # Perform filesystem path verification/repair outside the DB lock
        for r in rows:
            keys = r.keys()
            orig_fp = r["file_path"] or ""
            orig_fd = r["folder_path"] or ""
            norm_fp, norm_fd = self._normalize_and_repair_record_paths(
                orig_fp,
                orig_fd,
                r["nickname"],
                r["username"],
                save_root,
            )
            if norm_fp != orig_fp or norm_fd != orig_fd:
                repaired_updates.append((norm_fp, norm_fd, r["id"]))

            av_p = r["avatar_path"] or ""
            out.append(
                RecordingRecord(
                    id=r["id"],
                    nickname=r["nickname"],
                    username=r["username"],
                    engine=r["engine"],
                    file_format=r["file_format"],
                    mode=r["mode"],
                    started_at=r["started_at"],
                    ended_at=r["ended_at"],
                    duration=r["duration"],
                    file_path=norm_fp,
                    folder_path=norm_fd,
                    avatar_color=r["avatar_color"],
                    avatar_path=norm_abs_win_path(av_p) if av_p else "",
                    obs_profile=(
                        r["obs_profile"] if "obs_profile" in keys else ""
                    ),
                )
            )

        if repaired_updates:
            with self._lock, self._connect() as conn:
                conn.executemany(
                    "UPDATE recording_history SET file_path = ?, folder_path = ? WHERE id = ?",
                    repaired_updates,
                )
        return out

    def insert_history(self, rec: RecordingRecord) -> None:
        with self._lock, self._connect() as conn:
            save_root = self._get_configured_save_root_unlocked(conn)
            norm_fp, norm_fd = self._normalize_and_repair_record_paths(
                rec.file_path,
                rec.folder_path,
                rec.nickname,
                rec.username,
                save_root,
            )
            rec.file_path = norm_fp
            rec.folder_path = norm_fd
            if rec.avatar_path:
                rec.avatar_path = norm_abs_win_path(rec.avatar_path)

            conn.execute(
                """
                INSERT OR REPLACE INTO recording_history (
                    id, nickname, username, engine, file_format, mode, obs_profile,
                    started_at, ended_at, duration, file_path, folder_path,
                    avatar_color, avatar_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.id,
                    rec.nickname,
                    rec.username,
                    rec.engine,
                    rec.file_format,
                    rec.mode,
                    rec.obs_profile,
                    rec.started_at,
                    rec.ended_at,
                    rec.duration,
                    rec.file_path,
                    rec.folder_path,
                    rec.avatar_color,
                    rec.avatar_path,
                ),
            )

    def update_history_file_path(
        self, record_id: str, final_file_path: str, final_folder_path: str
    ) -> None:
        with self._lock, self._connect() as conn:
            save_root = self._get_configured_save_root_unlocked(conn)
            fp_norm = (
                norm_abs_win_path(final_file_path, base_dir=save_root)
                if final_file_path.strip()
                else ""
            )
            fd_norm = (
                norm_abs_win_path(final_folder_path, base_dir=save_root)
                if final_folder_path.strip()
                else (
                    os.path.abspath(os.path.normpath(os.path.dirname(fp_norm)))
                    if fp_norm
                    else save_root
                )
            )
            conn.execute(
                "UPDATE recording_history SET file_path = ?, folder_path = ? WHERE id = ?",
                (fp_norm, fd_norm, record_id),
            )

    def delete_history(
        self,
        record_id: str,
        file_path: str = "",
        delete_local_file: bool = False,
    ) -> None:
        self.delete_histories_batch(
            [(record_id, file_path)], delete_local_file=delete_local_file
        )

    def delete_histories_batch(
        self,
        items: list[tuple[str, str]],
        delete_local_file: bool = False,
    ) -> None:
        if not items:
            return
        ids = [(rid,) for rid, _ in items if rid]
        with self._lock, self._connect() as conn:
            save_root = self._get_configured_save_root_unlocked(conn)
            conn.executemany(
                "DELETE FROM recording_history WHERE id = ?", ids
            )
        if delete_local_file:
            for _rid, fp in items:
                if fp and fp.strip():
                    try:
                        abs_fp = norm_abs_win_path(fp, base_dir=save_root)
                        if abs_fp and os.path.isfile(abs_fp):
                            os.remove(abs_fp)
                    except Exception:
                        pass
