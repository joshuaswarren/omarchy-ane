#!/usr/bin/env python3
"""Device ioctls of one ane-session load list, per binary (strace).

ioctl_census.py PACK_OUT_DIR N_PROGRAMS NAMES_PER_FILE BIN [BIN ...]

LOADIDXes the pack's programs NAMES_PER_FILE times under different names. A
program shared through the content key adds no ioctl, so equal counts between
binaries mean the sharing is the same.
"""
import collections
import re
import subprocess
import sys
import tempfile

out_dir, n, copies = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
cmds = ["LOCK"] + [f"LOADIDX r{r}p{i} {out_dir}/program-{i}.anec 0 0"
                   for r in range(copies) for i in range(n)] + ["QUIT"]
for binary in sys.argv[4:]:
    with tempfile.NamedTemporaryFile("r") as tr:
        p = subprocess.run(["strace", "-f", "-e", "trace=ioctl", "-o", tr.name, binary,
                            "--lock", "/var/tmp/ane-run.lock"], input="\n".join(cmds) + "\n",
                           capture_output=True, text=True, timeout=120, check=False)
        nrs = collections.Counter()
        for line in tr:
            m = re.search(r"ioctl\(\d+, ([^,]+)(?:, |\))", line)
            if m:
                nrs[m.group(1)] += 1
    ok = p.stdout.count("OK LOADIDX")
    print(f"{binary}: rc={p.returncode} loads={ok} ioctls={sum(nrs.values())} {dict(sorted(nrs.items()))}")
