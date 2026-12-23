#!/usr/bin/env bash
# One registered run (lab entry g3-ane-profile/20261223T1445Z-jw16-tm-poll-spin): the completion-wait spin head of
# omarchy-ane g3/tm-poll-spin, measured on the 16-inch M1 Max under a reversible module swap.
#
# Runs as an idle-guard ANE ticket tagged loads-ane-driver: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD, which ane-session and session_mlp.py honor. This script takes no lock of its own.
#
#   phase A  loaded in-tree module, untouched: MLP chain, Parakeet encoder
#   swap     rmmod ane; insmod the branch build
#   phase B  poll_spin_us sweep on the MLP chain (mirrored order), the 2-member fixture chain, the Parakeet encoder,
#            and one dvfs_level=0 arm
#   restore  rmmod ane; insmod the original module; verify; sanity call
# The restore also runs from the exit trap, so a failure in phase B still ends on the original module.
set -u
W=/home/joshuawarren/scratch/g3-spin
SRC=$W/omarchy-ane
NEW=$W/kbuild/ane/ane.ko
KREL=7.3.0-6-2-egpu-ARCH
ORIG=/lib/modules/$KREL/kernel/drivers/accel/ane/ane.ko
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
SESS=$SRC/tools/ane-session
ANERUN=$SRC/tools/ane-run
MLP=$SRC/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
ANEC=/home/joshuawarren/.local/share/coreglass/whole-bundle/program-0.anec
OUT=$W/run-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
SWAPPED=0
RESTORED=0
N0=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }

mkdir -p "$OUT/outs" "$OUT/logs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions: nothing below this block runs unless every one holds
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$NEW" "$ORIG" "$SESS" "$ANERUN" "$MLP" "$X" "$ANEC" "$W/chain_abba.py"; do [ -r "$f" ] || die "missing $f"; done
[ -d "$PACKS/mm_gate" ] || die "missing MLP packs under $PACKS"
modinfo -F vermagic "$NEW" | grep -q "^$KREL " || die "new module vermagic"
# Module identity is the GNU build id: the in-tree module exports no srcversion.
file_id() { readelf -n "$1" | awk '/Build ID:/{print $3; exit}'; }
loaded_id() { od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id 2>/dev/null | tr -d ' \n' | tail -c 40; }
ORIG_ID=$(file_id "$ORIG")
NEW_ID=$(file_id "$NEW")
[ "${#ORIG_ID}" = 40 ] && [ "${#NEW_ID}" = 40 ] || die "cannot read the module build ids"
[ "$(loaded_id)" = "$ORIG_ID" ] || die "the loaded ane module is not $ORIG (build id $(loaded_id))"
[ "$NEW_ID" != "$ORIG_ID" ] || die "new and original modules are the same build"
[ "$(awk '$1=="ane"{print $3}' /proc/modules)" = 0 ] || die "ane module is in use"
N0=$(sudo -n dmesg | wc -l)
{
  echo "orig $ORIG build-id $ORIG_ID sha256 $(sha256sum "$ORIG" | cut -d' ' -f1)"
  echo "new $NEW build-id $NEW_ID sha256 $(sha256sum "$NEW" | cut -d' ' -f1) version $(modinfo -F version "$NEW")"
  echo "checkout $(git -C "$SRC" rev-parse HEAD)"
  echo "ane-session sha256 $(sha256sum "$SESS" | cut -d' ' -f1)"
  echo "ane-run sha256 $(sha256sum "$ANERUN" | cut -d' ' -f1)"
  echo "anec bytes $(stat -c %s "$ANEC") sha256 $(sha256sum "$ANEC" | cut -d' ' -f1)"
  echo "x.npy sha256 $(sha256sum "$X" | cut -d' ' -f1)"
  echo "pmp $(ls /sys/bus/platform/drivers/apple_pmp/ 2>/dev/null | tr '\n' ' ')"
  uptime
} > "$OUT/identity.txt" 2>&1

stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
level_now() { # what the loaded driver says about the clock, as one token; sampled while a job runs
  local st
  st=$(awk '$1=="dvfs_level"{d=$2} $1=="boost_held"{b=$2} END{printf "dvfs_level=%s,boost_held=%s", (d==""?"none":d), (b==""?"none":b)}' "$DEV/ane_stats" 2>/dev/null)
  echo "perf_state=$(cat "$DEV/perf_state" 2>/dev/null || echo none),performance_level=$(cat "$DEV/performance_level" 2>/dev/null || echo none),$st,runtime=$(cat "$DEV/power/runtime_status")"
}
level_mode() { grep -v 'runtime=suspended' "$1" | awk '{print $2}' | sort | uniq -c | sort -rn | head -1 | awk '{print $2}'; }
sampler_start() { ( while :; do echo "$(date -u +%T.%N | cut -c1-12) $(level_now)"; sleep 0.25; done > "$1" 2>&1 ) & SAMPLER=$!; }
sampler_stop() { kill "$SAMPLER" 2>/dev/null; wait "$SAMPLER" 2>/dev/null; }
set_param() { echo "$2" | sudo -n tee "$PARM/$1" > /dev/null && [ "$(cat "$PARM/$1")" = "$2" ]; }
wait_suspended() { local i; for i in $(seq 1 40); do [ "$(cat "$DEV/power/runtime_status")" = suspended ] && return 0; sleep 0.25; done; return 1; }

# One 20-member MLP chain leg: 40 passes of one block. Columns: phase arm leg utc rc digest jobs busy-per-job-ms wall-mean-ms wall-median-ms
mlp_leg() { # $1 phase  $2 arm  $3 leg index
  local key="mlp_$1_$2_$3" t0 b0 j0 b1 j1 rc d nj bpj wm wmed
  t0=$(date -u +%FT%TZ)
  read -r b0 j0 <<< "$(stats_snap)"
  sampler_start "$OUT/logs/$key.level"
  timeout 180 python3 "$MLP" "$SESS" "$PACKS" "$X" --blocks 1 --rounds 40 \
    --save-out "$OUT/outs/$key.bin" --stamps "$OUT/logs/$key.json" > "$OUT/logs/$key.out" 2>&1
  rc=$?
  sampler_stop
  read -r b1 j1 <<< "$(stats_snap)"
  d=$(sha256sum "$OUT/outs/$key.bin" 2>/dev/null | cut -c1-16)
  nj=$((j1 - j0))
  bpj=$(awk -v b=$((b1 - b0)) -v j="$nj" 'BEGIN{printf "%.4f", (j>0)? b/j/1000000.0 : -1}')
  wm=$(grep -o 'wall [0-9.]* ms' "$OUT/logs/$key.out" | awk '{s+=$2; n++} END {if(n) printf "%.4f", s/n; else printf "NA"}')
  wmed=$(grep -o 'wall [0-9.]* ms' "$OUT/logs/$key.out" | awk '{print $2}' | sort -n | awk '{a[NR]=$1} END {if(NR) printf "%.4f", (NR%2)? a[(NR+1)/2] : (a[NR/2]+a[NR/2+1])/2; else printf "NA"}')
  printf 'mlp\t%s\t%s\t%s\t%s\trc=%s\t%s\tjobs=%s\tbusy_per_job_ms=%s\twall_mean_ms=%s\twall_median_ms=%s\n' \
    "$1" "$2" "$3" "$t0" "$rc" "${d:-none}" "$nj" "$bpj" "$wm" "$wmed" >> "$RES"
  log "mlp $1 $2 leg $3 rc=$rc digest=${d:-none} jobs=$nj busy/job=$bpj wall_mean=$wm wall_median=$wmed level: $(level_mode "$OUT/logs/$key.level") load: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

# The whole Parakeet encoder, 20 calls on zero inputs (the 2026-12-17 level probe's call).
encoder_run() { # $1 phase  $2 arm  $3 index
  local key="enc_$1_$2_$3" rc b0 j0 b1 j1 med d0 d1
  head -c 16777216 /dev/zero > "$OUT/in0.bin"; head -c 16777216 /dev/zero > "$OUT/in1.bin"
  read -r b0 j0 <<< "$(stats_snap)"
  sampler_start "$OUT/logs/$key.level"
  timeout 240 "$ANERUN" --anec "$ANEC" --in 0="$OUT/in0.bin" --in 1="$OUT/in1.bin" --out 0="$OUT/out0.bin" --out 1="$OUT/out1.bin" \
    --tile-shift 9 --time --repeat 20 > "$OUT/logs/$key.out" 2>&1
  rc=$?
  sampler_stop
  read -r b1 j1 <<< "$(stats_snap)"
  d0=$(sha256sum "$OUT/out0.bin" 2>/dev/null | cut -c1-16); d1=$(sha256sum "$OUT/out1.bin" 2>/dev/null | cut -c1-16)
  med=$(grep -o 'median [0-9.]*' "$OUT/logs/$key.out" | head -1 | awk '{print $2}')
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  printf 'enc\t%s\t%s\t%s\t%s\trc=%s\t%s-%s\tjobs=%s\tbusy_per_job_ms=%s\tmedian_ms=%s\tlevel=%s\n' \
    "$1" "$2" "$3" "$(date -u +%FT%TZ)" "$rc" "${d0:-none}" "${d1:-none}" "$((j1 - j0))" \
    "$(awk -v b=$((b1 - b0)) -v j=$((j1 - j0)) 'BEGIN{printf "%.3f", (j>0)? b/j/1000000.0 : -1}')" "${med:-NA}" \
    "$(level_mode "$OUT/logs/$key.level")" >> "$RES"
  log "enc $1 $2 run $3 rc=$rc out=${d0:-none}-${d1:-none} median_ms=${med:-NA} level: $(level_mode "$OUT/logs/$key.level")"
  return "$rc"
}

# The 2-member fixture chain (add -> matvec), the 2026-12-18 protocol: serial and list arms, exec_us per chain call.
chain_run() { # $1 phase  $2 arm  $3 index
  local key="chain_$1_$2_$3" rc
  G3_REPO=$SRC REPEATS=20 ROUNDS=1 timeout 120 python3 "$W/chain_abba.py" > "$OUT/logs/$key.out" 2>&1
  rc=$?
  printf 'chain\t%s\t%s\t%s\t%s\trc=%s\t%s\n' "$1" "$2" "$3" "$(date -u +%FT%TZ)" "$rc" \
    "$(grep '^== ' "$OUT/logs/$key.out" | tr '\n' ' ')" >> "$RES"
  log "chain $1 $2 run $3 rc=$rc $(grep '^== ' "$OUT/logs/$key.out" | tr '\n' ' ')"
  return "$rc"
}

restore() {
  [ "$SWAPPED" = 1 ] && [ "$RESTORED" = 0 ] || return 0
  log "restore: rmmod ane; insmod $ORIG"
  wait_suspended || log "restore: device not suspended after 10 s, removing anyway"
  if sudo -n rmmod ane 2>> "$OUT/run.log" && sudo -n insmod "$ORIG" 2>> "$OUT/run.log" &&
     [ "$(loaded_id)" = "$ORIG_ID" ]; then
    RESTORED=1
    log "restore: OK, loaded build id $(loaded_id), refcount $(awk '$1=="ane"{print $3}' /proc/modules)"
  else
    log "RESTORE-FAILED: loaded build id $(loaded_id); the original is $ORIG"
  fi
}
finish() {
  restore
  local bad=NA
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK' "$OUT/dmesg-delta.txt")
  else
    : > "$OUT/dmesg-delta.txt"
  fi
  log "finish: swapped=$SWAPPED restored=$RESTORED dmesg_delta_lines=$(wc -l < "$OUT/dmesg-delta.txt") bad_lines=$bad"
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3SPIN-RUN-DONE out=$OUT swapped=$SWAPPED restored=$RESTORED bad_lines=$bad"
  echo "---- results.tsv"; cat "$RES" 2>/dev/null
}
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

# ---- phase A: the loaded in-tree module, untouched
log "phase A: in-tree module (build id $ORIG_ID)"
mlp_leg A intree 1
mlp_leg A intree 2
encoder_run A intree 1

# ---- swap
wait_suspended || die "ANE not suspended before the swap"
[ "$(awk '$1=="ane"{print $3}' /proc/modules)" = 0 ] || die "ane module is in use before the swap"
log "swap: rmmod ane; insmod $NEW"
SWAPPED=1
sudo -n rmmod ane 2>> "$OUT/run.log" || { SWAPPED=0; die "rmmod failed; the original module is still loaded"; }
sudo -n insmod "$NEW" 2>> "$OUT/run.log" || { log "insmod of the new module failed"; exit 1; }
[ "$(loaded_id)" = "$NEW_ID" ] || { log "the loaded build id is not the new build"; exit 1; }
log "swap: OK, version $(cat /sys/module/ane/version) poll_spin_us=$(cat $PARM/poll_spin_us) dvfs_level=$(cat $PARM/dvfs_level) perf_state(idle)=$(cat $DEV/perf_state 2>/dev/null || echo none)"

# ---- phase B1: poll_spin_us sweep on the MLP chain, mirrored so a linear drift cancels; 4 legs per value
i=0
for v in 0 32 64 128 256 512 512 256 128 64 32 0 0 32 64 128 256 512 512 256 128 64 32 0; do
  i=$((i + 1))
  set_param poll_spin_us "$v" || { log "cannot set poll_spin_us=$v"; exit 1; }
  mlp_leg B "spin$v" "$i" || { log "MLP leg failed under the new module"; exit 1; }
done

# ---- phase B2: the 2-member fixture chain, spin 0 / 256 / 256 / 0
i=0
for v in 0 256 256 0; do
  i=$((i + 1))
  set_param poll_spin_us "$v" || exit 1
  chain_run B "spin$v" "$i" || log "chain run $i failed"
done

# ---- phase B3: the whole encoder (a long job: the spin must not change it), spin 0 / 256 / 256 / 0
i=0
for v in 0 256 256 0; do
  i=$((i + 1))
  set_param poll_spin_us "$v" || exit 1
  encoder_run B "spin$v" "$i" || log "encoder run $i failed"
done

# ---- phase B4: the clock held at the boot level (dvfs_level=0 is read at the next power-up), spin 0:
# the new module's submit path against phase A at the same clock.
set_param poll_spin_us 0 || exit 1
set_param dvfs_level 0 || exit 1
wait_suspended || log "not suspended before the level-0 arm"
mlp_leg B level0-spin0 1
mlp_leg B level0-spin0 2
encoder_run B level0-spin0 1
set_param dvfs_level 5 || exit 1
set_param poll_spin_us 256 || exit 1
wait_suspended || log "not suspended after the level-0 arm"

# ---- restore, then one sanity leg on the original module
restore
[ "$RESTORED" = 1 ] || exit 1
mlp_leg C intree-after 1
log "done"
