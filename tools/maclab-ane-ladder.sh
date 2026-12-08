#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only OR MIT
# maclab-ane-ladder.sh — ANE qualification ladder for a maclab device.
#
# Runs under `lab run <device> --script maclab-ane-ladder.sh` as root.
# Two halves, each rung prints one line:
#
#     LADDER R<n> PASS|FAIL|SKIP <evidence>
#
# Probe rungs (read-only, no module, no register access):
#   R0 machine identity, R1 ANE node in the live device tree,
#   R2 an ANE driver bound, R3 a userspace device node, R4 an IRQ wired.
#
# Module rung (H15 experimental path — the m3-ane-kit mechanism):
#   R5 kernel headers present for $(uname -r),
#   R6 ane_h15.ko built natively from the pinned omarchy-ane commit,
#   R7 insmod ane_h15.ko optin=<soc> stage=status (read-only: powers the
#      ANE domains and logs PS ACTUAL; the module applies its own DT
#      overlay — no kernel-side node needed),
#   R8 rmmod returns the machine to its previous state.
#
# Safety: nothing past stage=status runs here. Stages that write
# registers or start the core (wrapper/boot/dart/run/rtkit/chan) are out
# of scope for this ladder; a volunteer Mac keeps its known-good kernel
# and reboots back after the job.
#
# Results land in $MACLAB_OUT (lab convention); stdout is also the job
# log. Environment overrides for a non-H15 board or a different repo
# ref: ANE_LADDER_SOC, ANE_LADDER_REF, ANE_LADDER_REPO.

set -u
OUT=${MACLAB_OUT:-/var/tmp/ane-ladder}
LOCAL=/var/tmp/ane-ladder-work
mkdir -p "$OUT" "$LOCAL"
exec > >(tee -a "$OUT/ladder.log") 2>&1

emit() { echo "LADDER $*"; }

echo "== maclab-ane-ladder v2 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
uname -a
echo "boot_id=$(cat /proc/sys/kernel/random/boot_id)"

# R0 — machine identity: model string + the SoC compatible.
MODEL=$(tr '\000' ' ' </proc/device-tree/model 2>/dev/null | sed 's/ *$//')
COMPAT=$(tr '\000' ' ' </proc/device-tree/compatible 2>/dev/null | sed 's/ *$//')
echo "R0 model: $MODEL"
echo "R0 compatible: $COMPAT"
if [ -n "$MODEL" ] && [ -n "$COMPAT" ]; then
	emit "R0 PASS model='$MODEL' compat='$COMPAT'"
else
	emit "R0 FAIL no device-tree identity"
fi

# SoC for the module rung: auto-detected from the compatible, or forced
# via ANE_LADDER_SOC. H15 family only (t8122/t6030/t6031 — the m3 kit
# targets); anything else skips the module rungs.
SOC=${ANE_LADDER_SOC:-}
if [ -z "$SOC" ]; then
	case "$COMPAT" in
	*apple,t8122*) SOC=t8122 ;;
	*apple,t6030*) SOC=t6030 ;;
	*apple,t6031*) SOC=t6031 ;;
	esac
fi
echo "R0 soc: ${SOC:-not-an-H15-target}"

# R1 — ANE node in the live DT: an apple,t*-ane / ascwrap / dart-ane
# compatible with its status string. A disabled/absent node is fine —
# the module rung applies its own overlay; this rung only documents
# what the booted kernel ships.
ANE_NODE=""; STATUS=""
while IFS= read -r c; do
	v=$(tr '\000' ' ' <"$c" 2>/dev/null)
	case "$v" in
	*ane|*ascwrap*)
		ANE_NODE=$(dirname "$c")
		[ -f "$ANE_NODE/status" ] &&
			STATUS=$(tr '\000' ' ' <"$ANE_NODE/status" | sed 's/ *$//')
		echo "R1 node: ${ANE_NODE#/proc/device-tree} compatible='$v' status='${STATUS:-okay}'"
		break
		;;
	esac
done <<EOF
$(find /proc/device-tree -name compatible 2>/dev/null)
EOF
if [ -n "$ANE_NODE" ]; then
	emit "R1 PASS node=${ANE_NODE#/proc/device-tree} status='${STATUS:-okay}'"
else
	emit "R1 FAIL no ane/ascwrap node in the live device tree"
fi

# R2 — a driver already bound (in-tree probe, accel registration).
BOUND=""
for d in /sys/bus/platform/drivers/*/ /sys/bus/accel/drivers/*/; do
	case "$(basename "$d")" in
	*ane*|*accel*|*ascwrap*)
		for l in "$d"*:*/; do
			[ -e "$l" ] && BOUND="$BOUND $(basename "$l")"
		done
		;;
	esac
done
for a in /sys/bus/accel/devices/*/; do
	[ -d "$a" ] && BOUND="$BOUND accel:$(basename "$a")"
done
DMESG_ANE=$(dmesg 2>/dev/null | grep -iE 'ane|accel|ascwrap|apple-rtkit' | head -60)
echo "R2 bound set:${BOUND:- none}"
echo "R2 dmesg:"; echo "$DMESG_ANE" | sed 's/^/    /'
if [ -n "$BOUND" ] || echo "$DMESG_ANE" | grep -qiE 'register|bound|probe.*ane|ane.*probe'; then
	emit "R2 PASS bound='${BOUND# }'"
else
	emit "R2 FAIL no ANE driver bound"
fi

# R3 — a userspace device node.
DEVS=$(ls -d /dev/accel/* /dev/ane* 2>/dev/null | tr '\n' ' ')
DRI=$(ls -d /dev/dri/card* /dev/dri/render* 2>/dev/null | tr '\n' ' ')
echo "R3 accel/ane nodes: ${DEVS:-none}; dri: ${DRI:-none}"
if [ -n "$DEVS" ]; then
	emit "R3 PASS devs='$DEVS'"
else
	emit "R3 FAIL no /dev/accel or /dev/ane node"
fi

# R4 — an interrupt wired to the engine.
IRQ=$(grep -iE 'ane|asc' /proc/interrupts 2>/dev/null)
echo "R4 interrupts:"; echo "${IRQ:- none}" | sed 's/^/    /'
if [ -n "$IRQ" ]; then
	emit "R4 PASS $(echo "$IRQ" | wc -l) irq lines"
else
	emit "R4 FAIL no ane/asc interrupt in /proc/interrupts"
fi

echo "== genpd ane domains:"
grep -iE 'ane' /sys/kernel/debug/pm_genpd/pm_genpd_summary 2>/dev/null | sed 's/^/    /'
echo "== iomem ane/reserved:"
grep -iE 'ane|asc|reserved' /proc/iomem 2>/dev/null | sed 's/^/    /'

# ---- module rung ----------------------------------------------------
KREL=$(uname -r)

# R5 — kernel headers for the running kernel.
HDR=/lib/modules/$KREL/build
if [ -z "$SOC" ]; then
	emit "R5 SKIP not an H15 target (soc unset)"
	emit "R6 SKIP"; emit "R7 SKIP"; emit "R8 SKIP"
	echo "== end"; exit 0
fi
if [ -f "$HDR/Makefile" ]; then
	emit "R5 PASS headers=$HDR"
else
	emit "R5 FAIL no kernel headers at $HDR (install the kernel-devel package for $KREL)"
	emit "R6 SKIP"; emit "R7 SKIP"; emit "R8 SKIP"
	echo "== end"; exit 0
fi

# R6 — build ane_h15.ko natively from the pinned commit.
REPO=${ANE_LADDER_REPO:-https://github.com/joshuaswarren/omarchy-ane}
REF=${ANE_LADDER_REF:-w70/r52-j504-ladder}
SRC=$LOCAL/omarchy-ane
if ! git clone --depth 1 --branch "$REF" "$REPO" "$SRC" >"$OUT/git-clone.log" 2>&1; then
	# REF is not a branch/tag — fetch it as a commit sha instead.
	rm -rf "$SRC"
	git clone --depth 1 "$REPO" "$SRC" >>"$OUT/git-clone.log" 2>&1 &&
	  git -C "$SRC" fetch --depth 1 origin "$REF" >>"$OUT/git-clone.log" 2>&1 &&
	  git -C "$SRC" checkout FETCH_HEAD >>"$OUT/git-clone.log" 2>&1
fi
if [ ! -f "$SRC/ane/h15/Makefile" ]; then
	emit "R6 FAIL could not fetch ane/h15 sources at $REF"
	emit "R7 SKIP"; emit "R8 SKIP"
	echo "== end"; exit 1
fi
BUILD_LOG=$OUT/h15-build.log
if make -C "$SRC/ane/h15" KERNELDIR="$HDR" ARCH=arm64 modules >"$BUILD_LOG" 2>&1 && \
   [ -f "$SRC/ane/h15/ane_h15.ko" ]; then
	VERMAGIC=$(modinfo -F vermagic "$SRC/ane/h15/ane_h15.ko" 2>/dev/null | cut -d' ' -f1)
	echo "R6 built ane_h15.ko vermagic='$VERMAGIC' krel='$KREL'"
	emit "R6 PASS ko=$SRC/ane/h15/ane_h15.ko"
else
	emit "R6 FAIL module build failed — see h15-build.log"
	tail -30 "$BUILD_LOG" | sed 's/^/    /'
	emit "R7 SKIP"; emit "R8 SKIP"
	echo "== end"; exit 1
fi

# R7 — insmod at stage=status: applies the t8122/t603x overlay, powers
# the ANE power domains, reads back status. Read-only. timeout-bounded.
dmesg >"$OUT/dmesg-pre-insmod.log" 2>/dev/null || true
INSMOD_OUT=$(timeout 90 insmod "$SRC/ane/h15/ane_h15.ko" optin="$SOC" stage=status 2>&1); INS_RC=$?
sleep 2
DMESG_POST=$(dmesg 2>/dev/null)
echo "R7 insmod rc=$INS_RC out='${INSMOD_OUT:-}'"
echo "R7 dmesg after insmod:"; echo "${DMESG_POST:- none}" | sed 's/^/    /'
echo "$DMESG_POST" >"$OUT/dmesg-h15-status.log"
if [ $INS_RC -eq 0 ]; then
	emit "R7 PASS insmod optin=$SOC stage=status"
elif [ $INS_RC -eq 124 ]; then
	emit "R7 FAIL insmod timed out after 90s"
else
	emit "R7 FAIL insmod rc=$INS_RC '${INSMOD_OUT:-}'"
fi

# R8 — unload, restore prior state. remove() may refuse at some stages;
# stage=status unloads cleanly on the kit targets.
if lsmod 2>/dev/null | grep -q '^ane_h15'; then
	RMMOD_OUT=$(timeout 30 rmmod ane_h15 2>&1); RM_RC=$?
	echo "R8 rmmod rc=$RM_RC out='${RMMOD_OUT:-}'"
	if [ $RM_RC -eq 0 ]; then
		emit "R8 PASS module unloaded"
	else
		emit "R8 FAIL rmmod rc=$RM_RC '${RMMOD_OUT:-}' (reboot restores state)"
	fi
else
	emit "R8 SKIP module not resident"
fi

echo "== end"
exit 0
