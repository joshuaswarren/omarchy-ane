#!/usr/bin/env bash
# Second registered row of lab entry g3-ane-profile/20261223T1935Z-jw16-chain-list-20: the 2-member fixture chain
# add -> matvec through ane-session built from omarchy-ane origin/main b57b3a20 (the binary the first row built),
# serial against list, with the driver's ring saved after every arm run. It answers where the time between two
# members goes: per ioctl (a batch removes it) or per member (it does not).
#
# What this row changes on the host: nothing but files in its run directory. No build, no module, no register, no
# parameter. Runs as an idle-guard ANE ticket tagged holds-ane-lock; the session inherits the guard's lock fd.
set -u
W=/home/joshuawarren/scratch/g3-list
KREL=7.3.0-6-2-egpu-ARCH
DEV=/sys/devices/platform/soc/285c04000.ane
PARM=/sys/module/ane/parameters
SESS=$W/base/tools/ane-session
FIX=$W/fixtures/h13-anec
WANT_VERSION=0.5.15.be0e5dc
WANT_SESS=8078b5ff91b55c0c
OUT=$W/pair-$(date -u +%Y%m%dT%H%M%SZ)
N0=

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$OUT/run.log"; }
die() { log "ABORT: $*"; exit 1; }

finish() {
  local bad=NA
  if [ -n "$N0" ]; then
    sudo -n dmesg | tail -n +$((N0 + 1)) > "$OUT/dmesg-delta.txt"
    bad=$(grep -ciE 'Oops|BUG:|KASAN|Unable to handle|kernel panic|wedge|DART fault|tm completion slow|timed out|PS-ACK|SError' "$OUT/dmesg-delta.txt")
  fi
  {
    echo "loaded version: $(cat /sys/module/ane/version 2>&1)"
    echo "parameters: dvfs_level=$(cat "$PARM/dvfs_level" 2>&1) boost_idle_ms=$(cat "$PARM/boost_idle_ms" 2>&1)"
    echo "ane_stats: $(tr '\n' ' ' < "$DEV/ane_stats")"
    echo "leftover ane-session processes: $(pgrep -xc ane-session)"
  } > "$OUT/post-state.txt" 2>&1
  log "finish: bad_lines=$bad"
  ( cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "G3PAIR-DONE out=$OUT bad_lines=$bad"
  echo "---- post-state"; cat "$OUT/post-state.txt"
  echo "---- result"; tail -12 "$OUT/pair.out.txt" 2>/dev/null
}

mkdir -p "$OUT" || exit 1
log "start boot=$(cut -c1-8 /proc/sys/kernel/random/boot_id) kernel=$(uname -r) host=$(hostname)"
[ "$(hostname)" = jw16-linux ] || die "host is $(hostname)"
[ "$(uname -r)" = "$KREL" ] || die "kernel is $(uname -r)"
[ -n "${ANE_LOCK_HELD_FD:-}" ] && [ -e "/proc/self/fd/$ANE_LOCK_HELD_FD" ] || die "the guard does not hold the ANE lock for this run (ANE_LOCK_HELD_FD unset or closed)"
sudo -n true || die "no passwordless sudo"
for f in "$SESS" "$FIX/add/program-0.anec" "$FIX/matvec/program-0.anec" "$W/g3pair.py"; do [ -r "$f" ] || die "missing $f"; done
[ "$(sha256sum "$SESS" | cut -c1-16)" = "$WANT_SESS" ] || die "ane-session is not the first row's base build"
[ "$(cat /sys/module/ane/version 2>/dev/null)" = "$WANT_VERSION" ] || die "loaded ane version is $(cat /sys/module/ane/version 2>&1)"
[ "$(cat "$PARM/dvfs_level")" = 5 ] || die "dvfs_level is $(cat "$PARM/dvfs_level") at start"
[ "$(cat /sys/devices/system/cpu/cpufreq/policy2/related_cpus)" = "2 3 4 5" ] || die "policy2 is not cpus 2-5"
pgrep -x ane-session > /dev/null && die "an ane-session process is already running"
N0=$(sudo -n dmesg | wc -l)
{
  for f in "$SESS" "$FIX/add/program-0.anec" "$FIX/matvec/program-0.anec" "$W/g3pair.py" "$W/g3pair.sh"; do
    echo "$f sha256 $(sha256sum "$f" | cut -d' ' -f1)"
  done
  echo "ane.ko $(modinfo -n ane) version $(cat /sys/module/ane/version)"
  for p in "$PARM"/*; do echo "param $(basename "$p")=$(cat "$p")"; done
  echo "busiest processes: $(ps -eo psr,pcpu,rss,comm --sort=-pcpu | sed -n 2,7p | tr -s ' ' | tr '\n' ';')"
  uptime
} > "$OUT/identity.txt" 2>&1
trap finish EXIT
trap 'log "signal"; exit 130' INT TERM
timeout 240 python3 "$W/g3pair.py" "$SESS" "$FIX" "$OUT" > "$OUT/pair.out.txt" 2>&1
log "harness rc=$?"
