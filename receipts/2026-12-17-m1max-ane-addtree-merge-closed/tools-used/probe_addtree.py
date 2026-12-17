"""Does mil-hwxc (build-4515672, H13) emit the four-partial add tree ((p0+p1)+(p2+p3)) as ONE program, under
the default per-op schedule or --schedule chain? One program = one submit, so it would replace three."""
import json
import os
import sys
import subprocess
from pathlib import Path

HWXC = os.environ["MIL_HWXC"]  # path to the mil-hwxc binary (build 4515672)
ROOT = Path(sys.argv[1]) / "addtree"  # work dir

MIL = '''program(1.3)
[buildInfo = dict<string, string>({})]
{
  func main<ios18>(tensor<fp16, [1, 512]> p0, tensor<fp16, [1, 512]> p1, tensor<fp16, [1, 512]> p2, tensor<fp16, [1, 512]> p3) {
    tensor<fp16, [1, 512]> s01 = add(x = p0, y = p1)[name = string("s01")];
    tensor<fp16, [1, 512]> s23 = add(x = p2, y = p3)[name = string("s23")];
    tensor<fp16, [1, 512]> product = add(x = s01, y = s23)[name = string("product")];
  } -> (product);
}
'''

for sched in ("per-op", "chain"):
    work = ROOT / sched
    (work / "model").mkdir(parents=True, exist_ok=True)
    (work / "op.mil").write_text(MIL)
    out = work / "out"
    r = subprocess.run([HWXC, "--mil", str(work / "op.mil"), "--model-root", str(work / "model") + "/",
                        "--target", "H13", "--schedule", sched, "--output", str(out) + "/"],
                       capture_output=True, text=True, check=False)
    progs = sorted(p.name for p in out.glob("program-*.anec")) if out.exists() else []
    print("schedule=%s rc=%d programs=%d %s" % (sched, r.returncode, len(progs), progs))
    if r.returncode or not progs:
        print("  " + (r.stdout + r.stderr).strip().replace("\n", "\n  ")[-500:])
        continue
    with open(out / "manifest.json") as f:
        m = json.load(f)
    for p in m["programs"]:
        print("  %s op=%s td=%s inputs=%s" % (p["file"], p["operation"], p["taskDescriptors"],
                                              [i["name"] for i in p["inputs"]]))
