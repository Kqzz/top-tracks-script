import os
import sqlite3
from datetime import datetime, timedelta, timezone

from logging_config import LogLevel, log
from spotify_utils import with_retries

DB_PATH = os.getenv("HISTORY_DB") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "history.db"
)

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _connect():
    conn = sqlite3.connect(os.getenv("HISTORY_DB") or DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS plays ("
        "played_at TEXT PRIMARY KEY, track_id TEXT NOT NULL, "
        "track_name TEXT, artists TEXT)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_played_at ON plays(played_at)")
    return conn


def _normalize_ts(value):
    """Spotify ISO string (with or without ms) -> 'YYYY-MM-DDTHH:MM:SS.ffffffZ' in UTC."""
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1]
    if "+" in s[10:]:  # explicit offset, e.g. +00:00
        dt = datetime.fromisoformat(s)
    else:
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"Unrecognized timestamp: {value!r}")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime(_TS_FORMAT)


def _now():
    return datetime.now(timezone.utc)


def record_recent_plays(sp):
    """Store Spotify's recently-played items. Returns number of newly inserted rows."""
    resp = with_retries(sp.current_user_recently_played, limit=50)
    rows = []
    for item in (resp or {}).get("items", []):
        track = item.get("track") or {}
        if not track.get("id") or not item.get("played_at"):
            continue
        rows.append(
            (
                _normalize_ts(item["played_at"]),
                track["id"],
                track.get("name"),
                ", ".join(a.get("name", "") for a in track.get("artists") or []),
            )
        )

    conn = _connect()
    try:
        newest_before = conn.execute("SELECT MAX(played_at) FROM plays").fetchone()[0]
        before = conn.total_changes
        with conn:
            conn.executemany(
                "INSERT OR IGNORE INTO plays (played_at, track_id, track_name, artists) "
                "VALUES (?, ?, ?, ?)",
                rows,
            )
        new = conn.total_changes - before
        total = conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
    finally:
        conn.close()

    if rows and newest_before is not None and min(r[0] for r in rows) > newest_before:
        log(
            "WARNING: oldest recently-played entry is newer than the newest stored play; "
            "plays may have been missed (poll more often)",
            LogLevel.INFO,
        )
    log(f"Recorded {new} new plays ({total} total in history)", LogLevel.INFO)
    return new


def history_span_days():
    conn = _connect()
    try:
        oldest = conn.execute("SELECT MIN(played_at) FROM plays").fetchone()[0]
    finally:
        conn.close()
    if oldest is None:
        return 0
    oldest_dt = datetime.strptime(oldest, _TS_FORMAT).replace(tzinfo=timezone.utc)
    return (_now() - oldest_dt).total_seconds() / 86400


def top_tracks_from_history(days, limit=50):
    cutoff = (_now() - timedelta(days=days)).strftime(_TS_FORMAT)
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT track_id FROM plays WHERE played_at >= ? GROUP BY track_id "
            "ORDER BY COUNT(*) DESC, MAX(played_at) DESC LIMIT ?",
            (cutoff, limit),
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]
