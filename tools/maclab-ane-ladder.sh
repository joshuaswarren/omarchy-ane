#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only OR MIT
# maclab-ane-ladder.sh — ANE qualification ladder for a maclab device.
#
# Runs under `lab run <device> --kernel <k> --script maclab-ane-ladder.sh`
# as root after the test kernel boots. Each rung prints one line:
#
#     LADDER R<n> PASS|FAIL|SKIP <evidence>
#
# Rungs: R0 machine identity, R1 ANE node in the live device tree,
# R2 an ANE driver bound (platform probe or accel device registered),
# R3 a userspace device node, R4 an IRQ wired to the engine.
# A rung that fails ends the ladder; later rungs are reported SKIP.
#
# Read-only: no MMIO access, no register writes, no module loads. The
# kernel under test does all the hardware work; this script only reads
# /proc, /sys and dmesg. Safe on a volunteer Mac: the lab job reboots
# back to the known-good kernel when it finishes.

set +e
u() { uname -a; }
emit() { echo "LADDER $*"; }

echo "== maclab-ane-ladder $(date -u +%Y-%m-%dT%H:%M:%SZ)"
u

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

# R1 — ANE node in the live DT: an apple,t*-ane / ascwrap / dart-ane
# compatible with its status string.
ANE_NODE=""
STATUS=""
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
	emit "R2 SKIP"
	emit "R3 SKIP"
	emit "R4 SKIP"
	echo "== end"
	exit 1
fi

# R2 — a driver bound: an ane/ascwrap platform-driver probe, an accel
# device registered, or an eiln/omarchy-ane module attached.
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
DMESG_ANE=$(dmesg 2>/dev/null | grep -iE 'ane|accel|ascwrap|apple-rtkit' | head -40)
echo "R2 bound set:${BOUND:- none}"
echo "R2 dmesg:"; echo "$DMESG_ANE" | sed 's/^/    /'
if [ -n "$BOUND" ] || echo "$DMESG_ANE" | grep -qiE 'register|bound|probe.*ane|ane.*probe'; then
	emit "R2 PASS bound='${BOUND# }'"
else
	emit "R2 FAIL no ANE driver bound"
	emit "R3 SKIP"
	emit "R4 SKIP"
	echo "== end"
	exit 1
fi

# R3 — a userspace device node: /dev/accel/accel*, /dev/dri accel or an
# omarchy-ane chardev.
DEVS=$(ls -d /dev/accel/* /dev/ane* 2>/dev/null | tr '\n' ' ')
DRI=$(ls -d /dev/dri/card* /dev/dri/render* 2>/dev/null | tr '\n' ' ')
echo "R3 accel/ane nodes: ${DEVS:-none}; dri: ${DRI:-none}"
if [ -n "$DEVS" ]; then
	emit "R3 PASS devs='$DEVS'"
else
	emit "R3 FAIL no /dev/accel or /dev/ane node"
	emit "R4 SKIP"
	echo "== end"
	exit 1
fi

# R4 — an interrupt wired to the engine (mailbox/DART/ANE irq line).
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
echo "== end"
