#!/usr/bin/env bash
# Cross-build tools/ane-session for aarch64 from one commit of omarchy-ane.
# Usage: xbuild.sh <commit> <outdir>   (rerun-safe: the same commit ends in the same tree)
set -euo pipefail
commit=$1
out=$2
repo=/home/joshuawarren/scratch/a1-ane-next
mkdir -p "$out/xbin"
git -C "$repo" archive "$commit" libane tools ane | tar -x -C "$out"
# libane's Makefile calls plain `ld -r` and `ar`: give it the cross ones.
ln -sf "$(command -v aarch64-linux-gnu-ld)" "$out/xbin/ld"
ln -sf "$(command -v aarch64-linux-gnu-ar)" "$out/xbin/ar"
PATH="$out/xbin:$PATH" make -C "$out/libane" libane CC=aarch64-linux-gnu-gcc
make -C "$out/tools" ane-session CC=aarch64-linux-gnu-gcc
file "$out/tools/ane-session"
sha256sum "$out/tools/ane-session"
