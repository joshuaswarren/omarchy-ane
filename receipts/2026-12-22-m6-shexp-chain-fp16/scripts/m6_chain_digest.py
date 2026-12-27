#!/usr/bin/env python3
"""Digest of the seeded fused chain, per layer: m6_chain_digest.py TREE PIN SPEC...

PIN is 1 to call pcore_mask.pin_fast_cluster() first, 0 not to. Per-layer
finiteness and max magnitude show whether a chained layer saw real values.
"""
import glob
import hashlib
import json
import sys
from pathlib import Path

tree, pin, specs = sys.argv[1], sys.argv[2] == "1", sys.argv[3:]
sys.path.insert(0, str(Path(tree) / "tools"))
import numpy as np

import ane_chain
import ane_shexp_layer as L
import pcore_mask

print("pinned", pcore_mask.pin_fast_cluster() if pin else None)
docs = [json.loads(Path(p).read_text()) for p in specs]
s = docs[0]["rows"]
paths = sorted(glob.glob("/sys/kernel/debug/*/resident"))[:2]
nodes = [L.Node(ane_chain.open_resident(p).open()) for p in paths]
layers = L.load_layers(nodes, docs, s)
x = (np.random.default_rng(11).standard_normal((s, 2048)) * 0.5
     ).astype(np.float16)
for i, layer in enumerate(layers):
    x = layer.run(x)
    print(i, hashlib.sha256(x.tobytes()).hexdigest()[:16],
          "finite", bool(np.isfinite(x).all()), "absmax",
          float(np.nanmax(np.abs(x))))
