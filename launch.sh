#!/usr/bin/env sh
set -eu

cd "$(dirname "$0")"

exec env \
  TIVU_DATA_DIR=/srv/tivu/tivu-data \
  TIVU_EPG_DIR=/srv/tivu/tivu-data/epg \
  TIVU_UID="$(id -u)" \
  TIVU_GID="$(id -g)" \
  TIVU_RENDER_DEVICE=/dev/dri/renderD128 \
  TIVU_RENDER_GID="$(stat -Lc '%g' /dev/dri/renderD128)" \
  docker compose -f compose.yaml -f compose.vaapi.yaml up -d --build
