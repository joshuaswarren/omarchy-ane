#!/usr/bin/env bash
# One registered run (lab entry g3-ane-profile/20261223T1456Z-jw16-egpu-module-package): install the
# omarchy-ane-modules-aurora-egpu-6.2 package built by g3pkg-build.sh, load its updates/ane.ko in place of the
# kernel's own ane module, and measure the clock level A/B on it. The package stays installed and loaded.
#
# Runs as an idle-guard ANE ticket tagged loads-ane-driver: the guard holds the ANE lock for the whole run and names
# its fd in ANE_LOCK_HELD_FD. This script takes no lock of its own.
#
# If the packaged module does not load or does not run a job, the run removes the package, reloads the kernel's own
# module and exits 1. Manual rollback afterwards:
#   sudo pacman -R --noconfirm omarchy-ane-modules-aurora-egpu-6.2 && sudo rmmod ane && sudo modprobe ane
set -u
W=/home/joshuawarren/scratch/g3-spin
SRC=$W/omarchy-ane
PKGNAME=omarchy-ane-modules-aurora-egpu-6.2
PKG=$(readlink -f "$W/egpu-6.2.pkg")
KREL=7.3.0-6-2-egpu-ARCH
INTREE=/lib/modules/$KREL/kernel/drivers/accel/ane/ane.ko
UPD=/lib/modules/$KREL/updates/ane.ko
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
SESS=$SRC/tools/ane-session
ANERUN=$SRC/tools/ane-run
MLP=$SRC/tools/qwen4/session_mlp.py
PACKS=/home/joshuawarren/qwen4-ane
X=/home/joshuawarren/.local/share/apple-silicon-lab/artifacts/g3-ane-profile/20261223-mlp-groups/input/x.npy
ANEC=/home/joshuawarren/.local/share/coreglass/whole-bundle/program-0.anec
OUT=$W/deploy-$(date -u +%Y%m%dT%H%M%SZ)
RES=$OUT/results.tsv
INSTALLED=0
KEEP=0
N0=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }
file_id() { readelf -n "$1" | awk '/Build ID:/{print $3; exit}'; }
loaded_id() { od -An -tx1 /sys/module/ane/notes/.note.gnu.build-id 2>/dev/null | tr -d ' \n' | tail -c 40; }
refcount() { awk '$1=="ane"{print $3}' /proc/modules; }
stats_snap() { awk '$1=="busy_ns"{b=$2} $1=="jobs"{j=$2} END{printf "%s %s", b+0, j+0}' "$DEV/ane_stats"; }
level_now() {
  local st
  st=$(awk '$1=="dvfs_level"{d=$2} $1=="boost_held"{b=$2} END{printf "dvfs_level=%s,boost_held=%s", (d==""?"none":d), (b==""?"none":b)}' "$DEV/ane_stats" 2>/dev/null)
  echo "perf_state=$(cat "$DEV/perf_state" 2>/dev/null || echo none),$st,runtime=$(cat "$DEV/power/runtime_status")"
}
level_mode() { grep -v 'runtime=suspended' "$1" | awk '{print $2}' | sort | uniq -c | sort -rn | head -1 | awk '{print $2}'; }
sampler_start() { ( while :; do echo "$(date -u +%T.%N | cut -c1-12) $(level_now)"; sleep 0.25; done > "$1" 2>&1 ) & SAMPLER=$!; }
sampler_stop() { kill "$SAMPLER" 2>/dev/null; wait "$SAMPLER" 2>/dev/null; }
set_param() { echo "$2" | sudo -n tee "$PARM/$1" > /dev/null && [ "$(cat "$PARM/$1")" = "$2" ]; }
wait_suspended() { local i; for i in $(seq 1 40); do [ "$(cat "$DEV/power/runtime_status")" = suspended ] && return 0; sleep 0.25; done; return 1; }

mlp_leg() { # $1 arm  $2 leg index
  local key="mlp_$1_$2" t0 b0 j0 b1 j1 rc d nj bpj wmed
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
  wmed=$(grep -o 'wall [0-9.]* ms' "$OUT/logs/$key.out" | awk '{print $2}' | sort -n | awk '{a[NR]=$1} END {if(NR) printf "%.4f", (NR%2)? a[(NR+1)/2] : (a[NR/2]+a[NR/2+1])/2; else printf "NA"}')
  printf 'mlp\t%s\t%s\t%s\trc=%s\t%s\tjobs=%s\tbusy_per_job_ms=%s\twall_median_ms=%s\tlevel=%s\n' \
    "$1" "$2" "$t0" "$rc" "${d:-none}" "$nj" "$bpj" "$wmed" "$(level_mode "$OUT/logs/$key.level")" >> "$RES"
  log "mlp $1 leg $2 rc=$rc digest=${d:-none} jobs=$nj busy/job=$bpj wall_median=$wmed level: $(level_mode "$OUT/logs/$key.level") load: $(cut -d' ' -f1-3 /proc/loadavg)"
  return "$rc"
}

encoder_run() { # $1 arm  $2 index
  local key="enc_$1_$2" rc b0 j0 b1 j1 med d0 d1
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
  printf 'enc\t%s\t%s\t%s\trc=%s\t%s-%s\tjobs=%s\tmedian_ms=%s\tlevel=%s\n' \
    "$1" "$2" "$(date -u +%FT%TZ)" "$rc" "${d0:-none}" "${d1:-none}" "$((j1 - j0))" "${med:-NA}" "$(level_mode "$OUT/logs/$key.level")" >> "$RES"
  log "enc $1 run $2 rc=$rc out=${d0:-none}-${d1:-none} median_ms=${med:-NA} level: $(level_mode "$OUT/logs/$key.level")"
  return "$rc"
}

rollback() {
  [ "$INSTALLED" = 1 ] && [ "$KEEP" = 0 ] || return 0
  log "rollback: removing $PKGNAME and reloading the kernel's own module"
  wait_suspended || log "rollback: device not suspended after 10 s"
  sudo -n rmmod ane 2>> "$OUT/run.log"
  sudo -n pacman -R --noconfirm "$PKGNAME" >> "$OUT/run.log" 2>&1
  sudo -n modprobe ane 2>> "$OUT/run.log"
  log "rollback: modinfo -n ane = $(modinfo -n ane 2>&1), loaded build id $(loaded_id)"
}
finish() {
  rollback
  local bad=NA
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK' "$OUT/dmesg-delta.txt")
  fi
  rm -f "$OUT/in0.bin" "$OUT/in1.bin" "$OUT/out0.bin" "$OUT/out1.bin"
  {
    echo "modinfo -n ane: $(modinfo -n ane 2>&1)"
    echo "loaded build id: $(loaded_id) refcount $(refcount)"
    echo "package: $(pacman -Q "$PKGNAME" 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
  } > "$OUT/post-state.txt" 2>&1
  log "finish: installed=$INSTALLED kept=$KEEP bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3PKG-DEPLOY-DONE out=$OUT installed=$INSTALLED kept=$KEEP bad_lines=$bad"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- results.tsv"; cat "$RES" 2>/dev/null
}

mkdir -p "$OUT/outs" "$OUT/logs" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"

# ---- preconditions
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$PKG" "$INTREE" "$SESS" "$ANERUN" "$MLP" "$X" "$ANEC"; do [ -r "$f" ] || die "missing $f"; done
[ ! -e "$UPD" ] || die "$UPD already exists"
pacman -Q "$PKGNAME" > /dev/null 2>&1 && die "$PKGNAME is already installed"
INTREE_ID=$(file_id "$INTREE")
[ "$(loaded_id)" = "$INTREE_ID" ] || die "the loaded ane module is not the kernel's own (build id $(loaded_id))"
[ "$(refcount)" = 0 ] || die "ane module is in use"
wait_suspended || die "ANE not suspended"
N0=$(sudo -n dmesg | wc -l)
{
  echo "package $PKG sha256 $(sha256sum "$PKG" | cut -d' ' -f1)"
  echo "in-tree $INTREE build-id $INTREE_ID"
  echo "ane-session sha256 $(sha256sum "$SESS" | cut -d' ' -f1)"
  echo "ane-run sha256 $(sha256sum "$ANERUN" | cut -d' ' -f1)"
  echo "anec bytes $(stat -c %s "$ANEC") sha256 $(sha256sum "$ANEC" | cut -d' ' -f1)"
  echo "x.npy sha256 $(sha256sum "$X" | cut -d' ' -f1)"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM

# ---- before: the kernel's own module, one encoder run (expected to fail on this boot: PMP is running)
encoder_run intree 1

# ---- install and load
wait_suspended || die "ANE not suspended before the install"
log "install: pacman -U $PKG"
INSTALLED=1
sudo -n pacman -U --noconfirm "$PKG" >> "$OUT/run.log" 2>&1 || { log "pacman -U failed"; exit 1; }
[ "$(readlink -f "$(modinfo -n ane)")" = "$(readlink -f "$UPD")" ] || { log "modinfo -n ane names $(modinfo -n ane), not $UPD"; exit 1; }
UPD_ID=$(file_id "$UPD")
[ "${#UPD_ID}" = 40 ] && [ "$UPD_ID" != "$INTREE_ID" ] || { log "updates/ane.ko build id unreadable or equal to the kernel's own"; exit 1; }
log "load: rmmod ane; modprobe ane"
sudo -n rmmod ane 2>> "$OUT/run.log" || { log "rmmod failed"; exit 1; }
sudo -n modprobe ane 2>> "$OUT/run.log" || { log "modprobe failed"; exit 1; }
[ "$(loaded_id)" = "$UPD_ID" ] || { log "the loaded build id is not updates/ane.ko"; exit 1; }
log "load: OK, version $(cat /sys/module/ane/version) build id $UPD_ID dvfs_level=$(cat $PARM/dvfs_level)"

# ---- after: level 5 (default), level 0, level 0, level 5 on the encoder; MLP chain legs around them
encoder_run level5 1 || { log "the packaged module does not run the encoder"; exit 1; }
for i in 1 2 3 4; do mlp_leg level5 "$i" || { log "the packaged module does not run the MLP chain"; exit 1; }; done
set_param dvfs_level 0 || { log "cannot set dvfs_level"; exit 1; }
wait_suspended || log "not suspended before the level-0 arm"
encoder_run level0 1
encoder_run level0 2
for i in 1 2; do mlp_leg level0 "$i"; done
set_param dvfs_level 5 || { log "cannot restore dvfs_level=5"; exit 1; }
wait_suspended || log "not suspended after the level-0 arm"
for i in 5 6 7 8; do mlp_leg level5 "$i"; done
encoder_run level5 2 || { log "the packaged module failed the last encoder run"; exit 1; }
[ "$(grep -c 'rc=0' "$RES")" = 14 ] || { log "not all 14 rows on the packaged module passed"; exit 1; }
KEEP=1
log "done: the packaged module stays installed and loaded"
