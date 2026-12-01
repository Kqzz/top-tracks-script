# top-tracks-script


## Usage

Listening history is recorded locally (SQLite) from Spotify's recently-played endpoint
and used to build the weekly/monthly playlists.

```
./loop.sh 30 --record --top-songs --recommend --min-hours-between-updates 2
```

- `--record` runs every iteration; `--top-songs` / `--recommend` run at most once per
  `--min-hours-between-updates` hours (state in `.last_update`).
- Spotify's recently-played only returns the last 50 plays, so the polling interval must
  be short (30-60 minutes at most) or plays will be missed.
- Until the history covers 7 (weekly) / 28 (monthly) days, Spotify's own short-term top
  tracks are used as a fallback.
- The scopes changed (`user-read-recently-played`, `user-top-read`): re-authorize once.
- `HISTORY_DB` optionally overrides the database path.
