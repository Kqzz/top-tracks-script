#!/bin/bash

# Usage: ./loop.sh <minutes> <main.py args>

if [ "$#" -lt 2 ]; then
  echo "Usage: $0 <minutes> <main.py args>"
  exit 1
fi

MINUTES="$1"
shift

cd "$(dirname "$0")"

# Use timeout (if available) so a hang can't stall the loop
RUNNER=""
if command -v timeout >/dev/null 2>&1; then
  RUNNER="timeout 30m"
fi

while true; do
  echo "=== $(date '+%Y-%m-%d %H:%M:%S') running main.py $* ==="
  $RUNNER python3 -u main.py "$@"
  rc=$?
  echo "=== $(date '+%Y-%m-%d %H:%M:%S') main.py exited with code $rc ==="
  sleep "$((MINUTES * 60))"
done
