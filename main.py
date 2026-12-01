import argparse
import json
import os
import sys
import time
import traceback

from dotenv import load_dotenv

from chosic_api import ChosicClient
from history import (
    history_span_days,
    record_recent_plays,
    top_tracks_from_history,
)
from logging_config import LogLevel, log
from recommendation_logic import aggregate_recommendations, split_into_groups
from spotify_utils import (
    get_spotify_client,
    get_spotify_top_tracks,
    get_top_n_tracks,
    move_tracks_to_top_of_playlist,
    replace_playlist,
    with_retries,
)

# Load environment variables
load_dotenv()
WEEKLY_ID = os.getenv("WEEKLY_ID")
MONTHLY_ID = os.getenv("MONTHLY_ID")
RECOMMENDED_ID = os.getenv("RECOMMENDED_ID")
ARCHIVE_ID = os.getenv("ARCHIVE_ID")

RECS_PER_GROUP = 30
GROUP_SIZE = 5
FINAL_LIMIT = 30
MIN_RECS = 10
MIN_TOP_TRACKS = 10
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".last_update")


def generate_advanced_recommendations():
    """Returns True on success (or nothing to do), False on failure."""
    if not all([WEEKLY_ID, MONTHLY_ID, RECOMMENDED_ID, ARCHIVE_ID]):
        log(
            "Missing WEEKLY_ID, MONTHLY_ID, RECOMMENDED_ID, or ARCHIVE_ID in environment variables.",
            LogLevel.INFO,
        )
        return False
    try:
        # 1. Gather everything first
        log("Fetching top tracks from playlists...", LogLevel.INFO)
        weekly_tracks = get_top_n_tracks(WEEKLY_ID, 10)
        monthly_tracks = get_top_n_tracks(MONTHLY_ID, 10)
        if not weekly_tracks and not monthly_tracks:
            log("Weekly and monthly playlists are empty, aborting.", LogLevel.INFO)
            return False

        groups = split_into_groups(weekly_tracks, GROUP_SIZE) + split_into_groups(
            monthly_tracks, GROUP_SIZE
        )
        log(f"Formed {len(groups)} groups of {GROUP_SIZE} tracks each.", LogLevel.INFO)

        chosic = ChosicClient()
        try:
            chosic.initialize()
        except Exception as e:
            log(f"Chosic initialization failed: {e}", LogLevel.INFO)

        group_recs = []
        failed_groups = 0
        for idx, group in enumerate(groups):
            log(f"Getting recommendations for group {idx + 1}: {group}", LogLevel.DEBUG)
            try:
                recs = chosic.get_recommendations(group, limit=RECS_PER_GROUP)
            except Exception as e:
                log(f"Group {idx + 1} failed, skipping: {e}", LogLevel.INFO)
                failed_groups += 1
                continue
            group_recs.append([track["id"] for track in recs])
            log(
                f"Group {idx + 1} recommendations: {[track['id'] for track in recs]}",
                LogLevel.DEBUG,
            )
        if groups and failed_groups == len(groups):
            log("All recommendation groups failed, aborting.", LogLevel.INFO)
            return False

        # Exclude any tracks that are in the original weekly or monthly playlists
        exclude_ids = set(weekly_tracks + monthly_tracks)

        final_recs = aggregate_recommendations(
            group_recs, final_limit=FINAL_LIMIT, exclude_ids=exclude_ids
        )
        log(f"Final recommendations: {final_recs}", LogLevel.INFO)
        if len(final_recs) < MIN_RECS:
            log(
                f"Only {len(final_recs)} recommendations (need {MIN_RECS}), aborting without changes.",
                LogLevel.INFO,
            )
            return False

        # 2. Only now mutate playlists
        old_recs = get_top_n_tracks(RECOMMENDED_ID, 100)
        if old_recs == final_recs:
            log("Recommendations unchanged, nothing to do.", LogLevel.INFO)
            return True
        if old_recs:
            try:
                move_tracks_to_top_of_playlist(ARCHIVE_ID, old_recs)
                log(
                    f"Archived {len(old_recs)} old recommendations to archive playlist.",
                    LogLevel.INFO,
                )
            except Exception:
                log(
                    f"Archiving old recommendations failed:\n{traceback.format_exc()}",
                    LogLevel.INFO,
                )

        if not replace_playlist(RECOMMENDED_ID, final_recs, min_tracks=MIN_RECS):
            return False
        log(f"Updated recommended playlist with {len(final_recs)} tracks.", LogLevel.INFO)
        return True
    except Exception:
        log(f"Recommendation generation failed:\n{traceback.format_exc()}", LogLevel.INFO)
        return False


def _select_weekly_ids():
    ids = top_tracks_from_history(7)
    span = history_span_days()
    if span >= 7 and len(ids) >= MIN_TOP_TRACKS:
        log(f"Weekly: using local history ({len(ids)} tracks)", LogLevel.INFO)
        return ids
    if len(ids) >= MIN_TOP_TRACKS:
        log(
            f"Weekly: history spans only {span:.1f} days, using partial history "
            f"({len(ids)} tracks)",
            LogLevel.INFO,
        )
        return ids
    log(
        f"Weekly: history too thin ({len(ids)} tracks, {span:.1f} days), "
        "falling back to Spotify short_term top tracks",
        LogLevel.INFO,
    )
    return get_spotify_top_tracks("short_term")


def _select_monthly_ids():
    if history_span_days() >= 28:
        ids = top_tracks_from_history(30)
        if len(ids) >= MIN_TOP_TRACKS:
            log(f"Monthly: using local history ({len(ids)} tracks)", LogLevel.INFO)
            return ids
    log("Monthly: using Spotify short_term top tracks", LogLevel.INFO)
    return get_spotify_top_tracks("short_term")


def _update_one_playlist(name, playlist_id, select_fn):
    """Returns True on success/no change, False on failure."""
    try:
        ids = select_fn()
        if len(ids) < MIN_TOP_TRACKS:
            log(
                f"{name}: only {len(ids)} tracks (need {MIN_TOP_TRACKS}), leaving playlist untouched",
                LogLevel.INFO,
            )
            return False
        if get_top_n_tracks(playlist_id, 100) == ids:
            log(f"{name}: playlist already up to date, skipping", LogLevel.INFO)
            return True
        return replace_playlist(playlist_id, ids, min_tracks=MIN_TOP_TRACKS)
    except Exception:
        log(f"{name} playlist update failed:\n{traceback.format_exc()}", LogLevel.INFO)
        return False


def update_playlists(already_recorded=False):
    if not all([WEEKLY_ID, MONTHLY_ID]):
        log("Missing WEEKLY_ID or MONTHLY_ID in environment variables.", LogLevel.INFO)
        return False
    if not already_recorded:
        record_plays()
    weekly_ok = _update_one_playlist("Weekly", WEEKLY_ID, _select_weekly_ids)
    monthly_ok = _update_one_playlist("Monthly", MONTHLY_ID, _select_monthly_ids)
    return weekly_ok and monthly_ok


def record_plays():
    try:
        record_recent_plays(get_spotify_client())
        return True
    except Exception:
        log(f"Recording recent plays failed:\n{traceback.format_exc()}", LogLevel.INFO)
        return False


def _read_last_update():
    try:
        with open(STATE_FILE) as f:
            return float(json.load(f)["timestamp"])
    except Exception:
        return None


def _write_last_update():
    try:
        with open(STATE_FILE, "w") as f:
            json.dump({"timestamp": time.time()}, f)
    except OSError as e:
        log(f"Could not write {STATE_FILE}: {e}", LogLevel.INFO)


def main():
    parser = argparse.ArgumentParser(
        description="Record Spotify listening history, update weekly/monthly top-track "
        "playlists from it, or generate advanced recommendations."
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="Store Spotify's recently played tracks in the local history database",
    )
    parser.add_argument(
        "--recommend",
        action="store_true",
        help="Generate a recommended playlist from weekly and monthly playlists (advanced mode)",
    )
    parser.add_argument(
        "--top-songs",
        action="store_true",
        help="Update weekly and monthly playlists from local listening history "
        "(falls back to Spotify top tracks)",
    )
    parser.add_argument(
        "--min-hours-between-updates",
        type=float,
        default=0,
        metavar="H",
        help="Skip --top-songs/--recommend if they last ran less than H hours ago "
        "(--record always runs)",
    )
    args = parser.parse_args()

    if not (args.record or args.recommend or args.top_songs):
        print("Please specify --record, --recommend, --top-songs, or a combination.")
        return

    ok = True
    if args.record:
        ok = record_plays() and ok

    if args.top_songs or args.recommend:
        last = _read_last_update()
        h = args.min_hours_between_updates
        if h > 0 and last is not None and time.time() - last < h * 3600:
            remaining = (h * 3600 - (time.time() - last)) / 60
            log(
                f"skipping playlist update, next in {remaining:.0f} min",
                LogLevel.INFO,
            )
        else:
            if args.top_songs:
                ok = update_playlists(already_recorded=args.record) and ok
            if args.recommend:
                ok = generate_advanced_recommendations() and ok
            _write_last_update()
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
