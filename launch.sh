#!/usr/bin/env sh
set -eu

# Portable launcher: CPU encoding, data inside this directory.
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export TIVU_DATA_DIR="$ROOT/tivu-data/data"
export TIVU_EPG_DIR="$ROOT/tivu-data/epg"
export TIVU_UID="$(id -u)"
export TIVU_GID="$(id -g)"

mkdir -p "$TIVU_DATA_DIR" "$TIVU_EPG_DIR"
exec docker compose -f compose.yaml up -d --build
