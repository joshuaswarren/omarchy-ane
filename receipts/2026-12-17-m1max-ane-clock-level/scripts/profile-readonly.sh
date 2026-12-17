#!/bin/bash
# Read-only look at how the loaded driver handles the ANE clock on an M1 Max: sysfs, kernel log, device tree, module metadata and
# whether the running kernel has a build tree. No ANE job runs and nothing is written or loaded.
set -u
DEV=$(find /sys/devices/platform/soc -maxdepth 1 -name '*.ane' | head -1)
DT=$(find /sys/firmware/devicetree/base/soc -maxdepth 1 -name 'ane@*' | head -1)
echo "kernel $(uname -r)"
echo "== sysfs"
for f in performance_level performance_error memory_vote; do echo "$f: $(stat -c %A "$DEV/$f" 2>&1) $(cat "$DEV/$f" 2>&1)"; done
echo "attributes: $(ls "$DEV" | grep -v -E '^(supplier|power|subsystem|driver|of_node|iommu|accel|uevent|modalias|driver_override)' | tr '\n' ' ')"
echo "== kernel log lines about the performance controller"
sudo -n dmesg | grep -i -E 'ane .*(perf|level|dvfs|controller|clock)' | cut -c1-200
echo "== loaded module"
modinfo -F filename ane | sed 's#^.*/lib/modules/#/lib/modules/#'
echo "intree: $(modinfo -F intree ane)   parameters: $(modinfo -p ane | cut -d: -f1 | tr '\n' ' ')"
echo "has dvfs_level parameter: $(modinfo -p ane | grep -c '^dvfs_level')"
echo "== device tree"
echo "ane node properties: $(ls "$DT" | tr '\n' ' ')"
echo "ane reg-names: $(tr '\0' ' ' < "$DT/reg-names")"
for n in pmp pmp_report; do
  p=$(find /sys/firmware/devicetree/base/soc -maxdepth 1 -name "$n@*" | head -1)
  a=$(basename "$p" | sed 's/.*@//')
  st=okay-by-default; [ -f "$p/status" ] && st=$(tr -d '\0' < "$p/status")
  echo "$n: status=$st compatible=$(tr -d '\0' < "$p/compatible") driver=$(basename "$(readlink /sys/bus/platform/devices/$a.$n/driver 2>/dev/null)" 2>/dev/null)"
done
echo "apple-pmp module present: $(find /lib/modules/"$(uname -r)" -name 'apple-pmp.ko*' | wc -l)"
echo "== build tree for the running kernel"
b=/usr/lib/modules/$(uname -r)/build
echo "build symlink: $(test -L "$b" && echo yes || echo no)  Makefile: $(test -f "$b/Makefile" && echo present || echo missing)  Module.symvers: $(test -f "$b/Module.symvers" && echo present || echo missing)"
