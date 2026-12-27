#!/usr/bin/env bash
# Sample ANE activity for a fixed window without making any ANE call.
# Purpose: decide whether anything outside the guard is using the engines.
# Writes probe.txt (start and end counters) and samples.tsv (per-second stats).
set -u

OUT=${OUTDIR:?OUTDIR is required}
DUR=${DUR:-180}
WARN_PAT="is not in a buffer the firmware was given"
mkdir -p "$OUT"

warnings() { journalctl -k -b --no-pager 2>/dev/null | grep -c "$WARN_PAT"; }
held() { journalctl -k -b --no-pager 2>/dev/null | grep -c "slot HELD"; }
pair() {
  local f="/sys/class/accel/accel$1/device/ane_stats"
  local b j
  b=$(awk '/^busy_ns/{print $2}' "$f" 2>/dev/null)
  j=$(awk '/^jobs/{print $2}' "$f" 2>/dev/null)
  echo "${b:-NA} ${j:-NA}"
}

w0=$(warnings); h0=$(held)
read -r b0 j0 <<<"$(pair 0)"
read -r b1 j1 <<<"$(pair 1)"

{
  echo "window_seconds=$DUR"
  echo "start warnings=$w0 held=$h0"
  echo "start accel0 busy_ns=$b0 jobs=$j0"
  echo "start accel1 busy_ns=$b1 jobs=$j1"
  echo "--- lsof at start ---"
  lsof /dev/accel/accel0 /dev/accel/accel1 2>/dev/null | head -5
} > "$OUT/probe.txt"

printf 't\tbusy0\tjobs0\tbusy1\tjobs1\n' > "$OUT/samples.tsv"

i=0
while [ "$i" -lt "$DUR" ]; do
  sleep 1
  i=$((i + 1))
  read -r cb0 cj0 <<<"$(pair 0)"
  read -r cb1 cj1 <<<"$(pair 1)"
  printf '%s\t%s\t%s\t%s\t%s\n' "$i" "$cb0" "$cj0" "$cb1" "$cj1" >> "$OUT/samples.tsv"
done

w1=$(warnings); h1=$(held)
read -r e0 f0 <<<"$(pair 0)"
read -r e1 f1 <<<"$(pair 1)"

{
  echo "end warnings=$w1 held=$h1"
  echo "end accel0 busy_ns=$e0 jobs=$f0"
  echo "end accel1 busy_ns=$e1 jobs=$f1"
  echo "--- lsof at end ---"
  lsof /dev/accel/accel0 /dev/accel/accel1 2>/dev/null | head -5
  echo "--- deltas ---"
  delta() { case "$1$2" in *[!0-9]*) echo "NA";; *) echo "$(( $2 - $1 ))";; esac; }
  echo "warnings_delta=$(delta "$w0" "$w1")"
  echo "held_delta=$(delta "$h0" "$h1")"
  echo "accel0_busy_delta=$(delta "$b0" "$e0") accel0_jobs_delta=$(delta "$j0" "$f0")"
  echo "accel1_busy_delta=$(delta "$b1" "$e1") accel1_jobs_delta=$(delta "$j1" "$f1")"
} >> "$OUT/probe.txt"

echo "probe done rc=0"
