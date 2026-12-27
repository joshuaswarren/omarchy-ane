#!/usr/bin/env bash
# One registered run (lab entry g3-ane-profile/20261223T2005Z-jw16-tq-bar-shadow): the tq_bar_cache parameter of
# omarchy-ane g3/tq-bar-shadow d0658ea3, on the 16-inch M1 Max under a reversible module swap.
#
# Runs as an idle-guard ANE ticket tagged loads-ane-driver: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD, which ane-session, ane-run and session_mlp.py honor. This script takes no lock.
#
#   build    ane.ko for the running kernel and ane-run / ane-session, from the staged tree, at nice 10, 2 jobs
#   phase A  the loaded module (updates/ane.ko 0.5.15.be0e5dc), untouched: MLP chain, fixture pair, encoder
#   swap     rmmod ane; insmod the branch build (tq_bar_cache=0 is its default)
#   phase B  B0 mode 0 sanity; B1 mode 3 (audit: the engine sees what it sees at 0) over the MLP chain, the fixture
#            pair, the encoder and one runtime suspend; ONLY IF the audit counted no mismatch: B2 mode 1 against
#            mode 0 on the MLP chain, B3 the fixture pair at 0 and at 1, B4 the encoder at 0 / 1 / 1 / 0.
#            Mode 2 (skipping non-zero words) is NOT run.
#   restore  rmmod ane; insmod the original module; verify; one sanity leg
# The restore also runs from the exit trap, so a failure in phase B still ends on the original module.
set -u
W=/home/joshuawarren/scratch/g3-bar
SRC=$W/src
KB=$W/kbuild
NEW=$KB/ane/ane.ko
KDIR=/usr/src/linux-aurora
KREL=7.3.0-6-2-egpu-ARCH
ORIG=/lib/modules/$KREL/updates/ane.ko
WANT_ORIG_ID=f6797638b173faee1b73c9af1f1210ec76251faf
WANT_VERSION=0.5.15.be0e5dc
COMMIT8=d0658ea3
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
TL=/sys/kernel/debug/ane/ane_timeline
SESS=$SRC/tools/ane-session
ANERUN=$SRC/tools/ane-run
MLP=$SRC/tools/qwen4/session_mlp.py
FIX=$SRC/fixtures/h13-anec
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
ANEC=/home/joshuawarren/.local/share/coreglass/whole-bundle/program-0.anec
MLP_DIGEST=715b3244779915ac
ROUNDS=200
OUT=$W/run-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
SWAPPED=0
RESTORED=0
N0=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
file_id() { readelf -n "$1" | awk '/Build ID:/{print $3; exit}'; }
loaded_id() { od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id 2>/dev/null | tr -d ' \n' | tail -c 40; }
# The two counters as the driver prints them (no float conversion: an awk that prints 2.1e+09 breaks $(( ))).
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{print (b ~ /^[0-9]+$/ ? b : 0), (j ~ /^[0-9]+$/ ? j : 0)}' "$DEV/ane_stats"; }
mono_ns() { python3 -c 'import time; print(time.monotonic_ns())'; }
tq_snap() { if [ -r "$DEV/tq_bar" ]; then tr '\n' ' ' < "$DEV/tq_bar" | sed 's/ $//; s/ /,/g'; else echo none; fi; }
tq_field() { awk -v k="$1" '$1==k{print $2}' "$DEV/tq_bar" 2>/dev/null; }
params_snap() { for p in "$PARM"/*; do echo "$(basename "$p")=$(cat "$p")"; done; }
set_mode() { echo "$1" | sudo -n tee "$PARM/tq_bar_cache" > /dev/null && [ "$(cat "$PARM/tq_bar_cache")" = "$1" ]; }
wait_suspended() { local i; for i in $(seq 1 40); do [ "$(cat "$DEV/power/runtime_status")" = suspended ] && return 0; sleep 0.25; done; return 1; }
wedged() { [ "$(cat "$DEV/wedged" 2>/dev/null)" != 0 ]; }

# One 20-member MLP chain leg, the session confined to cpus 2-5.
# Columns: mlp phase mode leg rc digest jobs busy_ns t0_ns tq-before tq-after
mlp_leg() { # $1 phase  $2 mode label  $3 leg index
  local key="mlp_$1_$2_$3" rc b0 j0 b1 j1 d t0 q0 q1
  q0=$(tq_snap)
  read -r b0 j0 <<< "$(stats_snap)"
  t0=$(mono_ns)
  env -u ANE_PIN_FAST -u ANE_SESSION_CHAIN_SERIAL ANE_SESSION_CPUS=2-5 timeout 180 python3 "$MLP" "$SESS" "$PACKS" "$X" \
    --blocks 1 --rounds "$ROUNDS" --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  read -r b1 j1 <<< "$(stats_snap)"
  q1=$(tq_snap)
  sudo -n cat "$TL" > "$OUT/logs/$key.timeline" 2>/dev/null
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  printf 'mlp\t%s\t%s\t%s\trc=%s\t%s\tjobs=%s\tbusy_ns=%s\tt0_ns=%s\ttq0=%s\ttq1=%s\n' \
    "$1" "$2" "$3" "$rc" "${d:-none}" "$((j1 - j0))" "$((b1 - b0))" "$t0" "$q0" "$q1" >> "$RES"
  log "mlp $1 $2 leg $3 rc=$rc digest=${d:-none} jobs=$((j1 - j0)) busy_ns=$((b1 - b0)) load: $(cut -d' ' -f1-3 /proc/loadavg)"
  [ "$rc" = 0 ] && [ "${d:-none}" = "$MLP_DIGEST" ]
}

# The whole Parakeet encoder, 20 calls on zero inputs (the 2026-12-17 level probe's call).
# Columns: enc phase mode index rc out-digests jobs busy_ns median_ms tq-before tq-after
encoder_run() { # $1 phase  $2 mode label  $3 index
  local key="enc_$1_$2_$3" rc b0 j0 b1 j1 med d0 d1 q0 q1
  head -c 16777216 /dev/zero > "$OUT/in0.bin"; head -c 16777216 /dev/zero > "$OUT/in1.bin"
  q0=$(tq_snap)
  read -r b0 j0 <<< "$(stats_snap)"
  timeout 240 "$ANERUN" --anec "$ANEC" --in 0="$OUT/in0.bin" --in 1="$OUT/in1.bin" --out 0="$OUT/out0.bin" --out 1="$OUT/out1.bin" \
    --tile-shift 9 --time --repeat 20 > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  read -r b1 j1 <<< "$(stats_snap)"
  q1=$(tq_snap)
  d0=$(sha256sum "$OUT/out0.bin" 2>/dev/null | cut -c1-16); d1=$(sha256sum "$OUT/out1.bin" 2>/dev/null | cut -c1-16)
  med=$(grep -o 'median [0-9.]*' "$OUT/logs/$key.out.txt" | head -1 | awk '{print $2}')
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  printf 'enc\t%s\t%s\t%s\trc=%s\t%s-%s\tjobs=%s\tbusy_ns=%s\tmedian_ms=%s\ttq0=%s\ttq1=%s\n' \
    "$1" "$2" "$3" "$rc" "${d0:-none}" "${d1:-none}" "$((j1 - j0))" "$((b1 - b0))" "${med:-NA}" "$q0" "$q1" >> "$RES"
  log "enc $1 $2 run $3 rc=$rc out=${d0:-none}-${d1:-none} median_ms=${med:-NA}"
  return "$rc"
}

# The 2-member fixture chain, serial against list, with the ring per leg (g3pair.py, the harness of this
# afternoon's second row). Its list arm stamps submit before ane_tm_enqueue and its serial arm after it, so the
# difference of the two submit-to-start times is the time of one enqueue.
pair_run() { # $1 phase  $2 mode label
  local key="pair_$1_$2" rc q0 q1
  q0=$(tq_snap)
  mkdir -p "$OUT/$key"
  timeout 240 python3 "$W/g3pair.py" "$SESS" "$FIX" "$OUT/$key" > "$OUT/logs/$key.out.txt" 2>&1
  rc=$?
  q1=$(tq_snap)
  printf 'pair\t%s\t%s\trc=%s\ttq0=%s\ttq1=%s\tP1=%s\tP2=%s\n' "$1" "$2" "$rc" "$q0" "$q1" \
    "$(grep -q '^P1 .*: PASS' "$OUT/logs/$key.out.txt" && echo PASS || echo FAIL)" \
    "$(grep -q '^P2 .*: PASS' "$OUT/logs/$key.out.txt" && echo PASS || echo FAIL)" >> "$RES"
  log "pair $1 $2 rc=$rc $(grep -E '^(serial, ring|list, ring)' "$OUT/logs/$key.out.txt" | tr '\n' ' ' | cut -c1-260)"
  return "$rc"
}

restore() {
  [ "$SWAPPED" = 1 ] && [ "$RESTORED" = 0 ] || return 0
  log "restore: rmmod ane; insmod $ORIG"
  wait_suspended || log "restore: device not suspended after 10 s, removing anyway"
  if sudo -n rmmod ane 2>> "$OUT/run.log" && sudo -n insmod "$ORIG" 2>> "$OUT/run.log" &&
     [ "$(loaded_id)" = "$WANT_ORIG_ID" ]; then
    RESTORED=1
    params_snap > "$OUT/params-after.txt"
    log "restore: OK, loaded build id $(loaded_id), version $(cat /sys/module/ane/version), refcount $(awk '$1=="ane"{print $3}' /proc/modules), parameters $(cmp -s "$OUT/params-before.txt" "$OUT/params-after.txt" && echo unchanged || echo CHANGED)"
  else
    log "RESTORE-FAILED: loaded build id $(loaded_id); the original is $ORIG"
  fi
}
finish() {
  restore
  local bad=NA
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError|TQ_BAR1' "$OUT/dmesg-delta.txt")
  else
    : > "$OUT/dmesg-delta.txt"
  fi
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "loaded build id: $(loaded_id)"
    echo "parameters: $(params_snap | tr '\n' ' ')"
    echo "wedged: $(cat "$DEV/wedged" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "leftover ane-session processes: $(pgrep -xc ane-session)"
  } > "$OUT/post-state.txt" 2>&1
  log "finish: swapped=$SWAPPED restored=$RESTORED dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad"
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  python3 "$W/g3bar-verdict.py" "$OUT" > "$OUT/verdict.txt" 2>&1
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3BAR-RUN-DONE out=$OUT swapped=$SWAPPED restored=$RESTORED bad_lines=$bad"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- verdict"; tail -40 "$OUT/verdict.txt"
}

mkdir -p "$OUT/outs" "$OUT/logs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions: nothing below this block runs unless every one holds
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$ORIG" "$SRC/ane/src/ane_tm.c" "$SRC/tools/ane-session.c" "$MLP" "$X" "$ANEC" "$FIX/add/program-0.anec" \
         "$FIX/matvec/program-0.anec" "$W/g3pair.py" "$W/g3bar-verdict.py" "$KDIR/Module.symvers"; do [ -r "$f" ] || die "missing $f"; done
[ -d "$PACKS/mm_gate" ] || die "missing MLP packs under $PACKS"
grep -q 'tq_bar_cache' "$SRC/ane/src/ane_tm.c" || die "the staged tree is not the branch"
[ "$(file_id "$ORIG")" = "$WANT_ORIG_ID" ] || die "the installed module is not build id $WANT_ORIG_ID"
[ "$(loaded_id)" = "$WANT_ORIG_ID" ] || die "the loaded ane module is not $ORIG (build id $(loaded_id))"
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
[ "$(cat "$DEV/wedged")" = 0 ] || die "the ANE is wedged at start"
[ "$(awk '$1=="ane"{print $3}' /proc/modules)" = 0 ] || die "ane module is in use"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy2/related_cpus)" = "2 3 4 5" ] || die "policy2 is not cpus 2-5"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"
TREE_REL=$(sed -n 's/^#define UTS_RELEASE "\(.*\)"/\1/p' "$KDIR/include/generated/utsrelease.h")
[ "$TREE_REL" = "$KREL" ] || die "$KDIR is prepared for $TREE_REL"

# ---- build (nothing is loaded here)
mkdir -p "$KB/ane" || die "mkdir kbuild"
cp -r "$SRC/ane/Makefile" "$SRC/ane/src" "$SRC/ane/include" "$SRC/ane/ane_stats_show.c" "$KB/ane/" || die "copy of the driver sources"
nice -n 10 make -C "$KDIR" M="$KB/ane" ANE_VERSION="g3bar.$COMMIT8" modules -j2 > "$OUT/build-module.log" 2>&1 || die "module build failed: $(tail -3 "$OUT/build-module.log" | tr '\n' ' ' | cut -c1-300)"
modinfo -F vermagic "$NEW" | grep -q "^$KREL " || die "ane.ko vermagic is not $KREL"
modinfo -p "$NEW" | grep -q '^tq_bar_cache:' || die "ane.ko has no tq_bar_cache parameter"
( cd "$SRC/tools" && nice -n 10 make -j2 ane-run ane-session ) > "$OUT/build-tools.log" 2>&1 || die "tools build failed: $(tail -3 "$OUT/build-tools.log" | tr '\n' ' ' | cut -c1-300)"
[ -x "$SESS" ] && [ -x "$ANERUN" ] || die "no ane-session or ane-run after the build"
NEW_ID=$(file_id "$NEW")
[ "${#NEW_ID}" = 40 ] && [ "$NEW_ID" != "$WANT_ORIG_ID" ] || die "the new module has no build id of its own"
log "built: ane.ko build id $NEW_ID version $(modinfo -F version "$NEW"), ane-session $(sha256sum "$SESS" | cut -c1-16), ane-run $(sha256sum "$ANERUN" | cut -c1-16)"

N0=$(sudo -n dmesg | wc -l)
params_snap > "$OUT/params-before.txt"
{
  echo "orig $ORIG build-id $WANT_ORIG_ID sha256 $(sha256sum "$ORIG" | cut -d' ' -f1)"
  echo "new $NEW build-id $NEW_ID sha256 $(sha256sum "$NEW" | cut -d' ' -f1) version $(modinfo -F version "$NEW")"
  for f in "$SESS" "$ANERUN" "$MLP" "$X" "$W/g3bar-run.sh" "$W/g3bar-verdict.py" "$W/g3pair.py" "$W/bar-src.tgz"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "anec bytes $(stat -c %s "$ANEC")"
  echo "cc: $(cc --version | head -1)"
  echo "busiest processes: $(ps -eo psr,pcpu,rss,comm --sort=-pcpu | sed -n 2,7p | tr -s ' ' | tr '\n' ';')"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

# ---- phase A: the loaded module, untouched
log "phase A: the installed module (build id $WANT_ORIG_ID)"
mlp_leg A orig 1 || die "MLP leg failed on the installed module"
mlp_leg A orig 2 || die "MLP leg failed on the installed module"
pair_run A orig || log "pair run failed on the installed module"
encoder_run A orig 1 || log "encoder run failed on the installed module"

# ---- swap
wait_suspended || die "ANE not suspended before the swap"
[ "$(awk '$1=="ane"{print $3}' /proc/modules)" = 0 ] || die "ane module is in use before the swap"
log "swap: rmmod ane; insmod $NEW"
SWAPPED=1
sudo -n rmmod ane 2>> "$OUT/run.log" || { SWAPPED=0; die "rmmod failed; the original module is still loaded"; }
sudo -n insmod "$NEW" 2>> "$OUT/run.log" || { log "insmod of the new module failed"; exit 1; }
[ "$(loaded_id)" = "$NEW_ID" ] || { log "the loaded build id is not the new build"; exit 1; }
[ "$(cat "$PARM/tq_bar_cache")" = 0 ] || { log "tq_bar_cache is not 0 after load"; exit 1; }
log "swap: OK, version $(cat /sys/module/ane/version) tq_bar_cache=$(cat "$PARM/tq_bar_cache") dvfs_level=$(cat "$PARM/dvfs_level") tq_bar: $(tq_snap)"

# ---- B0: mode 0, the new build as the old code
mlp_leg B mode0 1 || { log "MLP leg failed under the new module at mode 0"; exit 1; }

# ---- B1: audit. Mode 3 writes every word and reads back the ones mode 2 would skip.
set_mode 3 || { log "cannot set tq_bar_cache=3"; exit 1; }
tq_snap > "$OUT/tq-audit-before.txt"
mlp_leg B audit 1 || { log "MLP leg failed in the audit"; exit 1; }
mlp_leg B audit 2 || { log "MLP leg failed in the audit"; exit 1; }
pair_run B audit || log "pair run failed in the audit"
encoder_run B audit 1 || log "encoder run failed in the audit"
wait_suspended || log "not suspended inside the audit"
mlp_leg B audit 3 || { log "MLP leg failed in the audit after a suspend"; exit 1; }
tq_snap > "$OUT/tq-audit-after.txt"
MISMATCH=$(tq_field mismatch)
VERIFIED=$(tq_field verified)
log "audit: verified=$VERIFIED verified_nonzero=$(tq_field verified_nonzero) mismatch=$MISMATCH written=$(tq_field written)"
wedged && { log "wedged after the audit"; exit 1; }

if [ "${MISMATCH:-1}" = 0 ] && [ "${VERIFIED:-0}" -gt 0 ]; then
  # ---- B2: mode 1 against mode 0 on the MLP chain, mirrored
  i=0
  for m in 0 1 1 0 0 1 1 0 0 1 1 0 0 1 1 0; do
    i=$((i + 1))
    set_mode "$m" || { log "cannot set tq_bar_cache=$m"; exit 1; }
    mlp_leg B "mode$m" "$((i + 1))" || { log "MLP leg failed at mode $m"; exit 1; }
    wedged && { log "wedged at mode $m"; exit 1; }
  done
  [ "$(tq_field skipped_nonzero)" = 0 ] || log "skipped_nonzero is $(tq_field skipped_nonzero) after mode 1"
  # ---- B3: the fixture pair at 0 and at 1: the time of one enqueue in each mode
  set_mode 0 || exit 1
  pair_run B mode0 || log "pair run failed at mode 0"
  set_mode 1 || exit 1
  pair_run B mode1 || log "pair run failed at mode 1"
  # ---- B4: the encoder, one long job: nothing to gain, nothing may change
  i=0
  for m in 0 1 1 0; do
    i=$((i + 1))
    set_mode "$m" || exit 1
    encoder_run B "mode$m" "$i" || log "encoder run $i failed at mode $m"
  done
else
  log "the audit counted mismatch=$MISMATCH verified=$VERIFIED: modes 1 and 2 are not run"
fi
set_mode 0 || log "cannot set tq_bar_cache back to 0"
tq_snap > "$OUT/tq-final.txt"

# ---- restore, then one sanity leg on the original module
restore
[ "$RESTORED" = 1 ] || exit 1
mlp_leg C orig-after 1 || log "MLP leg failed after the restore"
log "done"
