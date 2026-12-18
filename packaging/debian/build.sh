#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")/../.."
output="$PWD/packaging/debian/dist"
mkdir -p -- "$output"

# Stage Debian's required top-level directory inside the container.
git ls-files -z -- . ':(exclude)packaging/debian' |
  while IFS= read -r -d '' path; do
    if [[ -e "$path" || -L "$path" ]]; then
      printf '%s\0' "$path"
    fi
  done |
  tar --exclude=packaging/debian/dist --null -T - -cf - packaging/debian |
  docker run --rm -i \
    --mount "type=bind,src=$output,dst=/out" \
    -e "BUILD_UID=$(id -u)" -e "BUILD_GID=$(id -g)" debian:13 sh -ec '
      mkdir -p /tmp/build/tivu
      cd /tmp/build/tivu
      tar -xf -
      cp -a packaging/debian debian

      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get build-dep -qy --no-install-recommends .

      chown -R nobody:nogroup /tmp/build
      runuser -u nobody -- dpkg-buildpackage -us -uc -b
      install -o "$BUILD_UID" -g "$BUILD_GID" -m 644 ../*.deb /out/
    '
