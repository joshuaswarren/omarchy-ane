#!/bin/bash
# wG2: build libane and the ane-scale harness in a staged tree.
#   usage: build-scale.sh <tree containing libane/, ane/ and scripts/ane-scale.c>
set -eu
SRC=${1:?staged tree}
cd "$SRC"
make -C libane libane > build-libane.log 2>&1
# shellcheck disable=SC2046
gcc -O2 -Wall -Wextra -std=gnu99 -Ilibane -Iane/src/uapi/drm $(pkg-config --cflags libdrm) \
  -o ane-scale scripts/ane-scale.c libane/libane.a $(pkg-config --libs libdrm) -lm
ls -l ane-scale
sha256sum ane-scale libane/libane.a
