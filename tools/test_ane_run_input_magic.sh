#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
#
# Offline checks for the ane-run input magic guard (no device opened):
#   1. an ANEP program container is refused with exit 2 under --hwx; under
#      --anec it stays on the load path (the h18 backend takes packs);
#   2. an .anec model is refused under --hwx but reaches the load under --anec;
#   3. the selected mode follows the LAST of --anec/--hwx: an earlier --hwx
#      overridden by a later --anec must not fire the --hwx mismatch;
#   4. a missing file stays on the load path (ane_init failed, exit 1).
# Usage: test_ane_run_input_magic.sh ./ane-run
set -u
run=${1:-./ane-run}
bad=0
check() { # check NAME EXPECTED_RC ACTUAL_RC
	if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: exit $3, wanted $2"; bad=1; fi
}
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
printf 'ANEP\000\000\000\000' > "$d/container.anep"
printf '\000\102\000\000\000\000\000\000' > "$d/model.anec"

out=$("$run" --hwx "$d/container.anep" --repeat 1 2>&1); check "anep under hwx refused" 2 $?
case $out in *"ANEP program container"*) echo "PASS anep hwx message" ;; *) echo "FAIL anep hwx message: $out"; bad=1 ;; esac
printf 'ANEP' > "$d/container4.anep"
out=$("$run" --hwx "$d/container4.anep" --repeat 1 2>&1); check "four-byte anep refused" 2 $?
case $out in *"ANEP program container"*) echo "PASS four-byte anep message" ;; *) echo "FAIL four-byte anep message: $out"; bad=1 ;; esac
out=$("$run" --anec "$d/container4.anep" --repeat 1 2>&1); check "four-byte anep under anec reaches load" 1 $?
case $out in *"ane_init failed"*) echo "PASS four-byte anep load error" ;; *) echo "FAIL four-byte anep output: $out"; bad=1 ;; esac
out=$("$run" --anec "$d/container.anep" --repeat 1 2>&1); check "anep under anec reaches load" 1 $?
case $out in *"ane_init failed"*) echo "PASS anep under anec load error" ;; *) echo "FAIL anep under anec output: $out"; bad=1 ;; esac
out=$("$run" --hwx "$d/model.anec" --repeat 1 2>&1); check "anec under hwx refused" 2 $?
case $out in *"--hwx takes a raw"*) echo "PASS anec hwx message" ;; *) echo "FAIL anec hwx message: $out"; bad=1 ;; esac

# The parser's last flag wins: --hwx overridden by --anec must run as
# --anec (load path), not as --hwx (magic mismatch).
out=$("$run" --hwx "$d/model.anec" --anec "$d/model.anec" --repeat 1 2>&1); rc=$?
check "late anec overrides early hwx" 1 "$rc"
case $out in *"ane_init failed"*) echo "PASS override reaches the load" ;; *) echo "FAIL override output: $out"; bad=1 ;; esac
case $out in *"--hwx takes a raw"*) echo "FAIL override fired hwx mismatch"; bad=1 ;; *) echo "PASS override not mislabelled" ;; esac

out=$("$run" --anec "$d/model.anec" --repeat 1 2>&1); check "anec alone reaches the load" 1 $?
case $out in *"ane_init failed"*) echo "PASS anec alone load error" ;; *) echo "FAIL anec alone output: $out"; bad=1 ;; esac

out=$("$run" --anec "$d/missing.anec" --repeat 1 2>&1); check "missing file reaches the load" 1 $?
case $out in *"ane_init failed"*) echo "PASS missing file load error" ;; *) echo "FAIL missing file output: $out"; bad=1 ;; esac

exit $bad
