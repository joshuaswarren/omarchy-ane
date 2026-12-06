#!/bin/bash
# w82 matched dual-ANE bench: post-#667 backoff measurement vs the
# 2026-12-06 pre-#667 baseline (boot 3f5734d3, dual 10s = 3039.0 calls/s,
# 1.72x single-engine, digest b93a0c83ce3b6325, IRQ71=0).
# Preconditions: ane_h18 loaded with owned_fw+keep_alive, both engines
# core-live-ready, /sys/kernel/debug/ane/resident + ane1/resident present.
set -u
B=/tmp/w82-bench.py
grep -q 'ane1/resident' $B || sed -i 's|481600000.ane/resident|ane1/resident|' $B
echo "=== IRQ71 before ==="; grep -E '\b71:' /proc/interrupts
dmesg | grep -ciE 'dart.*fault|translation fault' | sed 's/^/dart-fault lines: /'
echo "=== single0 5s ==="; python3 $B single0 w82-q0.anep 5
echo "=== single1 5s ==="; python3 $B single1 w82-q0.anep 5
echo "=== dual 5s ===";   python3 $B dual    w82-q0.anep 5
echo "=== dual 10s ===";  python3 $B dual    w82-q0.anep 10
echo "=== IRQ71 after ==="; grep -E '\b71:' /proc/interrupts
dmesg | grep -ciE 'dart.*fault|translation fault' | sed 's/^/dart-fault lines: /'
