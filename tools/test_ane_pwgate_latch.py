#!/usr/bin/env python3
"""Source-order guard for the T8112 PWGATE write (ane/t6021/ane_t6021_rtclient_main.c).

The probe may write the gate word at most once per boot. After a poll TIMEOUT it returns an error, and the probe wrapper latches
"reboot required" only if *hardware_touched is set; without the latch a later probe in the same boot could write again. After a
write that WORKED the latch must stay clear, so later clean failures of the same probe (-EPROBE_DEFER, -EINVAL, -ENOMEM) remain
retryable. So the latch must be set once, in the timeout branch: after the writel and the poll, before the REFUSE plan.
This is a text check of that order, not a run of the driver. Exit 0 = ordered.
"""
import re
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "ane/t6021/ane_t6021_rtclient_main.c"
with open(path) as f:
    src = f.read()
block = re.search(r"if \(plan == ANE_PWGATE_WRITE\) \{(.*?)\n\t\t\}\n", src, re.DOTALL)
if not block:
    sys.exit("FAIL: cannot find the ANE_PWGATE_WRITE block")
body = block.group(1)
write = body.find("writel(0, set + ane->soc->pwgate_off)")
poll = body.find("readl_poll_timeout(")
latch = body.find("*hardware_touched = true;")
refuse = body.find("plan = ANE_PWGATE_REFUSE;")
if min(write, poll, refuse) < 0:
    sys.exit("FAIL: write, poll or refuse not found in the write block")
if body.count("writel(") != 1:
    sys.exit("FAIL: the write block has more than one writel")
if latch < 0:
    sys.exit("FAIL: *hardware_touched is never set in the write block")
if body.count("*hardware_touched = true;") != 1:
    sys.exit("FAIL: *hardware_touched is set more than once in the write block")
if not write < poll < latch < refuse:
    sys.exit("FAIL: the latch must sit in the poll-timeout branch (after the write and poll, before the REFUSE plan)")

pwgate_block = re.search(r"if \(ane->soc->pwgate_off\) \{(.*?)\n\t\}\n", src, re.DOTALL)
if not pwgate_block:
    sys.exit("FAIL: cannot find the pwgate_off block")
pw_body = pwgate_block.group(1)
if "ioremap_np(" not in pw_body:
    sys.exit("FAIL: PWGATE set window must be mapped non-posted with ioremap_np")
if "devm_of_iomap(" in pw_body:
    sys.exit("FAIL: PWGATE set window must not use devm_of_iomap directly")
if "iounmap(set)" not in pw_body:
    sys.exit("FAIL: PWGATE set window mapping must be unmapped after the check")

stop_block = re.search(r"if \(stop_after_pwgate\) \{(.*?)\n\t\}\n", src, re.DOTALL)
if not stop_block:
    sys.exit("FAIL: cannot find the stop_after_pwgate early-stop block")
stop_body = stop_block.group(1)
if "pm_runtime_put_sync_suspend(dev)" not in stop_body or "pm_runtime_disable(dev)" not in stop_body:
    sys.exit("FAIL: stop_after_pwgate must power down and disable runtime PM before returning")
if "return -ENODEV;" not in stop_body:
    sys.exit("FAIL: stop_after_pwgate must return -ENODEV (no deferred re-probe, no bind)")
if "*hardware_touched" in stop_body:
    sys.exit("FAIL: stop_after_pwgate clean exit must not set *hardware_touched")

reads_pos = src.find("ANE_ASC_RVBAR")
stop_pos = stop_block.start()
fw_pos = src.find("ane_t6021_fwload_probe(")
boot_pos = src.find("ane_t6021_boot_start(")
rtk_pos = src.find("devm_apple_rtkit_init(")
if min(reads_pos, fw_pos, boot_pos, rtk_pos) < 0:
    sys.exit("FAIL: missing expected probe landmarks")
if not reads_pos < stop_pos < min(fw_pos, boot_pos, rtk_pos):
    sys.exit("FAIL: stop_after_pwgate must sit after CPU_STATUS/RVBAR reads and before firmware/RTKit paths")

print("ok: latch order, ioremap_np PWGATE map, and stop_after_pwgate placement verified")
