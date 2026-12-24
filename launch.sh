#!/usr/bin/env sh
set -eu

# Common paths and permissions.
export TIVU_DATA_DIR=/srv/tivu/tivu-data
export TIVU_EPG_DIR=/srv/tivu/tivu-data/epg
export TIVU_UID="$(id -u)"
export TIVU_GID="$(id -g)"

# --- CPU ---
# exec docker compose -f compose.yaml up -d --build

# --- VAAPI (active) ---
export TIVU_RENDER_DEVICE=/dev/dri/renderD128
export TIVU_RENDER_GID="$(stat -Lc '%g' "$TIVU_RENDER_DEVICE")"
exec docker compose -f compose.yaml -f compose.vaapi.yaml up -d --build

# --- NVIDIA ---
# exec docker compose -f compose.yaml -f compose.nvidia.yaml up -d --build
