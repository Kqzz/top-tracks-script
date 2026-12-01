import time

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth, SpotifyOauthError

from logging_config import LogLevel, log

SCOPE = (
    "playlist-read-private playlist-modify-private playlist-modify-public "
    "user-read-recently-played user-top-read"
)

# Singleton Spotipy client
_sp = None


def get_spotify_client():
    global _sp
    if _sp is None:
        _sp = spotipy.Spotify(
            auth_manager=SpotifyOAuth(scope=SCOPE, open_browser=False),
            requests_timeout=20,
            retries=5,
            status_retries=5,
            backoff_factor=0.5,
        )
    return _sp


def _is_retryable(e):
    if isinstance(e, spotipy.SpotifyException):
        status = e.http_status
        return status is None or status == 429 or status >= 500
    return True  # RequestException, SpotifyOauthError


def with_retries(fn, *args, attempts=4, **kwargs):
    """Call fn, retrying transient Spotify/network errors with exponential backoff."""
    for attempt in range(1, attempts + 1):
        try:
            return fn(*args, **kwargs)
        except (
            spotipy.SpotifyException,
            requests.exceptions.RequestException,
            SpotifyOauthError,
        ) as e:
            if attempt >= attempts or not _is_retryable(e):
                raise
            delay = 2**attempt
            log(
                f"Spotify call failed (attempt {attempt}/{attempts}): {e}. Retrying in {delay}s",
                LogLevel.INFO,
            )
            time.sleep(delay)


def get_spotify_top_tracks(time_range="short_term", limit=50):
    """Spotify's own top tracks (ids only) for short_term/medium_term/long_term."""
    sp = get_spotify_client()
    resp = with_retries(
        sp.current_user_top_tracks, limit=limit, time_range=time_range
    )
    return [t["id"] for t in resp.get("items", []) if t and t.get("id")]


def get_top_n_tracks(playlist_id, n):
    sp = get_spotify_client()
    tracks = []
    offset = 0
    limit = 100

    while len(tracks) < n:
        page_size = min(limit, n - len(tracks))
        resp = with_retries(
            sp.playlist_items, playlist_id, offset=offset, limit=page_size
        )
        items = resp.get("items", [])
        for item in items:
            track = item.get("track")
            if track and track.get("id"):
                tracks.append(track["id"])
                if len(tracks) >= n:
                    break
        if len(items) < page_size:
            break
        offset += page_size

    log(f"Fetched {len(tracks)} tracks from playlist {playlist_id}", LogLevel.DEBUG)
    return tracks


def move_tracks_to_top_of_playlist(playlist_id, track_ids):
    """
    Moves the given track_ids to the top of the playlist, preserving order.
    Tracks already in the playlist are moved with the reorder endpoint and
    missing ones are inserted, so nothing is ever removed (a failure can at
    worst leave the order slightly off, never lose tracks).
    """
    if not track_ids:
        return
    sp = get_spotify_client()

    # Local mirror of the playlist so we can track positions as we reorder
    current = []
    offset = 0
    limit = 100
    while True:
        resp = with_retries(sp.playlist_items, playlist_id, offset=offset, limit=limit)
        items = resp.get("items", [])
        if not items:
            break
        for item in items:
            track = item.get("track") or {}
            current.append(track.get("id"))
        if len(items) < limit:
            break
        offset += len(items)

    moved = added = failed = 0
    # Walk backwards so the first track ends up at position 0
    for tid in reversed(list(dict.fromkeys(track_ids))):
        try:
            if tid in current:
                pos = current.index(tid)
                if pos != 0:
                    with_retries(
                        sp.playlist_reorder_items,
                        playlist_id,
                        range_start=pos,
                        insert_before=0,
                    )
                    current.insert(0, current.pop(pos))
                moved += 1
            else:
                with_retries(
                    sp.playlist_add_items,
                    playlist_id,
                    [f"spotify:track:{tid}"],
                    position=0,
                )
                current.insert(0, tid)
                added += 1
        except Exception as e:
            failed += 1
            log(f"Failed to move/add {tid} in playlist {playlist_id}: {e}", LogLevel.INFO)

    log(
        f"Moved {moved} and added {added} tracks to top of playlist {playlist_id}"
        + (f" ({failed} failed)" if failed else ""),
        LogLevel.INFO,
    )


def replace_playlist(playlist_id, track_ids, min_tracks=1):
    if len(track_ids) < min_tracks:
        log(
            f"Refusing to replace playlist {playlist_id}: only {len(track_ids)} tracks "
            f"(minimum {min_tracks})",
            LogLevel.INFO,
        )
        return False
    sp = get_spotify_client()
    uris = [
        t if t.startswith("spotify:track:") else f"spotify:track:{t}" for t in track_ids
    ]
    # Replace up to 100 tracks, then add in batches
    with_retries(sp.playlist_replace_items, playlist_id, uris[:100])
    for i in range(100, len(uris), 100):
        with_retries(sp.playlist_add_items, playlist_id, uris[i : i + 100])
    log(f"Replaced playlist {playlist_id} with {len(uris)} tracks", LogLevel.INFO)
    return True
