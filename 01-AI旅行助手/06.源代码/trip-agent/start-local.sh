#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ -z "${TRIP_AGENT_PYTHON:-}" ] && [ -x "$HOME/.trip-agent/venv/bin/python" ]; then
    TRIP_AGENT_PYTHON="$HOME/.trip-agent/venv/bin/python"
fi
exec "${TRIP_AGENT_PYTHON:-python3}" -B -X utf8 server.py
