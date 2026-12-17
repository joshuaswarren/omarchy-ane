#!/bin/bash
# Build libane and the ane-pin harness in a staged tree.
#   usage: build-pin.sh <tree containing libane/, ane/ and scripts/ane-pin.c>
set -eu
SRC=${1:?staged tree}
cd "$SRC"
make -C libane libane > build-libane.log 2>&1
# shellcheck disable=SC2046
gcc -O2 -Wall -Wextra -std=gnu99 -Ilibane -Iane/src/uapi/drm $(pkg-config --cflags libdrm) \
  -o ane-pin scripts/ane-pin.c libane/libane.a $(pkg-config --libs libdrm) -lm
ls -l ane-pin
sha256sum ane-pin libane/libane.a
