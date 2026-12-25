#!/usr/bin/env sh
set -eu

# Portable launcher: CPU encoding, data inside this directory.
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export TIVU_DATA_DIR="$ROOT/tivu-data/data"
export TIVU_EPG_DIR="$ROOT/tivu-data/epg"
export TIVU_UID="$(id -u)"
export TIVU_GID="$(id -g)"

mkdir -p "$TIVU_DATA_DIR" "$TIVU_EPG_DIR"

# --- CPU (active) ---
exec docker compose -f compose.yaml up -d --build

# --- VAAPI ---
# export TIVU_RENDER_DEVICE=/dev/dri/renderD128
# export TIVU_RENDER_GID="$(stat -Lc '%g' "$TIVU_RENDER_DEVICE")"
# exec docker compose -f compose.yaml -f compose.vaapi.yaml up -d --build

# --- NVIDIA ---
# exec docker compose -f compose.yaml -f compose.nvidia.yaml up -d --build
