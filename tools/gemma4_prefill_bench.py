#!/usr/bin/env python3
r"""Measure full Gemma 4 E2B blocked prefill via a Linux ANE runtime adapter.

Example (external adapter and local model/capture files required):
    flock -w 60 /var/tmp/ane-run.lock python tools/gemma4_prefill_bench.py \\
        --adapter gemma_ane:load --config model.json --reference coreai.npz \\
        --block-size 128 --atol ABS_TOL --rtol REL_TOL

Adapter contract:
  load(config: Path, *, block_size: int) loads/compiles/wires the model once.
  With --attention-plan, the factory must additionally accept attention_plans
  (a tuple of ane_blocked_attention plan dicts, one per attention geometry).
  For a same-boot ABBA run, --control-attention-plan also supplies
  control_attention_plans; select_attention_arm("control"|"candidate")
  switches between the two schedules on the same loaded weights and device.
  Lower both schedules before timing or refuse; no implicit fallback.
  The returned object's metadata is a JSON-serializable dict with model
  (google/gemma-4-E2B-it), checkpoint (immutable upstream weights revision),
  runtime/build, hardware and candidate weights/precision identifiers.
  reset() synchronously clears all KV/position state, retaining loaded
  programs. close() releases resources. The outer command owns the lock.
  prefill_block(ids, *, start, logit_positions) extends the existing KV
  cache using the full model, preserving Gemma's sliding/global causal
  attention, including shared KV. `start` and `logit_positions` are absolute
  zero-based prompt indices. Mask any internal pack padding: only real
  tokens enter the cache. Return (logits, ane_attention_layers) after all
  block work completes. Count the layers whose entire attention ran on
  ANE from actual dispatches, not from the configured backend preference.
  Logits are None when not requested, otherwise a [positions, vocabulary]
  array of post-softcap logits in tokenizer order, with no decode step.
  Taps may add output readback/projection but must not change the prefill
  implementation. No setup, decode, KV reset or parity readback is timed.

  With --decoder MODULE:FACTORY, the prefill adapter also exposes
  kv_descriptor() and export_kv_surface(dir, idx) for the completed cache
  (owned DMA-BUF descriptors, e.g. libane ane_io_export_fd). The decoder
  factory takes the config path and returns a model with close() and
  bind_kv(descriptor, surfaces) returning a context-managed decode session.
  Import the borrowed FDs as GPU external memory; do not stage a host copy.
  The session's synchronous step(token, *, position) returns the next token
  after consuming the seed from the final prefill logit row. Decode and its
  buffer imports are outside timed prefill.

Core AI capture contract:
  Export with np.savez(..., token_ids=ids, positions=positions, logits=logits,
                       checkpoint=revision, source=provenance).
  Include the exact unpadded token IDs seen by Core AI (including tokenizer-
  inserted tokens), sorted unique absolute positions, full 262144-wide float
  logit rows, and string scalars for weights revision and Core AI provenance
  (artifact/runtime and capture identifier). Capture both sides of the first
  block seam, both sides of the first sliding-window rollover (if reached)
  and the last prompt token. Do not substitute generated text, top-k tokens
  or the public timing data for logits.
  Set tolerances for the compared weight formats before running. Every
  sampled row must pass elementwise atol + rtol*abs(reference) and top-1.

The public 7,308 tok/s ceiling is a separate, independently measured M5 Pro
LiteRT/Core AI result (4K context bucket, 4,085 actual prefill tokens). The
ratio is only emitted at that token count; it is not a speedup claim or a
same-device comparison. The published result does not contain parity logits.
This tool ships neither model artifacts nor a Gemma runtime.
"""

import argparse
import hashlib
import importlib
import json
import platform
import statistics
import time
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from ane_blocked_attention import PLAN_SCHEMA
from kv_handoff_descriptor import export_kv_surfaces

MODEL = "google/gemma-4-E2B-it"
VOCAB_SIZE = 262_144
ATTENTION_LAYERS = 35
SLIDING_WINDOW = 512
COREAI_4K = {
    "source": "https://huggingface.co/datasets/pratikgx/gemma-4-e2b-coreai-m5-pro-mac-mini-bench",
    "hardware": "Apple M5 Pro, macOS 27.2.1",
    "model_artifact": "gemma-4-E2B-it_coreai_4k_32k.litertlm",
    "context_bucket": 4096,
    "prefill_tokens": 4085,
    "median_tok_s": 7307.97,
}


@dataclass(frozen=True)
class Reference:
    token_ids: np.ndarray
    positions: np.ndarray
    logits: np.ndarray
    checkpoint: str
    source: str

    @classmethod
    def load(cls, path):
        with np.load(path, allow_pickle=False) as data:
            return cls(data["token_ids"], data["positions"], data["logits"],
                       str(data["checkpoint"].item()), str(data["source"].item()))

    def validate(self, block_size):
        n = self.token_ids.size
        if self.token_ids.ndim != 1 or self.token_ids.dtype.kind not in "iu":
            raise ValueError("reference token_ids must be a 1-D integer array")
        if np.any(self.token_ids >= VOCAB_SIZE) or np.any(self.token_ids < 0):
            raise ValueError("reference token_ids must be Gemma 4 vocabulary IDs")
        if not 0 < block_size < n:
            raise ValueError("block size must split the prompt into multiple blocks")
        if (self.positions.ndim != 1 or self.positions.dtype.kind not in "iu"
                or np.any(self.positions >= n) or np.any(self.positions < 0)
                or np.any(self.positions[1:] <= self.positions[:-1])):
            raise ValueError("reference positions must be sorted, unique prompt indices")
        required = {block_size - 1, block_size, n - 1}
        if n > SLIDING_WINDOW:
            required.update((SLIDING_WINDOW - 1, SLIDING_WINDOW))
        if not required.issubset(self.positions):
            raise ValueError(f"capture logits at prompt positions {sorted(required)} (block/window seams and last token)")
        if (self.logits.shape != (self.positions.size, VOCAB_SIZE)
                or self.logits.dtype.kind != "f" or not np.isfinite(self.logits).all()):
            raise ValueError("reference must contain finite, full-vocabulary logits at each position")


def prefill(adapter, token_ids, block_size, positions=()):
    """Feed contiguous blocks against one KV cache, including the unpadded tail."""
    rows = []
    i = 0
    for start in range(0, len(token_ids), block_size):
        stop = min(start + block_size, len(token_ids))
        j = i
        while j < len(positions) and positions[j] < stop:
            j += 1
        capture = tuple(int(p) for p in positions[i:j])
        logits, ane_attention_layers = adapter.prefill_block(
            token_ids[start:stop], start=start, logit_positions=capture)
        if ane_attention_layers != ATTENTION_LAYERS:
            raise RuntimeError(f"block at {start}: {ane_attention_layers}/{ATTENTION_LAYERS} "
                               "attention layers executed on ANE; no native throughput result")
        if capture:
            # Copy now: adapters can return views into a reusable device surface.
            logits = np.array(logits, dtype=np.float64, copy=True)
            if logits.shape != (len(capture), VOCAB_SIZE):
                raise ValueError(f"block at {start}: expected {len(capture)} full-vocabulary logit rows")
            rows.extend(logits)
        i = j
    return rows


def compare_logits(candidate, reference, positions, atol, rtol):
    """Compare every vocabulary entry plus greedy choices at sampled prompt positions."""
    rows = []
    for pos, got, want in zip(positions, candidate, reference, strict=True):
        if not np.isfinite(got).all():
            rows.append({"position": int(pos), "passed": False, "reason": "non-finite logits"})
            continue
        want = want.astype(np.float64)
        delta = np.abs(got - want)
        mismatches = int(np.count_nonzero(delta > atol + rtol * np.abs(want)))
        got_top1, want_top1 = int(got.argmax()), int(want.argmax())
        rows.append({
            "position": int(pos), "max_abs": float(delta.max()),
            "rmse": float(np.sqrt(np.mean(delta ** 2))),
            "outside_tolerance": mismatches,
            "candidate_top1": got_top1, "coreai_top1": want_top1,
            "passed": mismatches == 0 and got_top1 == want_top1,
        })
    return {"passed": all(row["passed"] for row in rows), "atol": atol, "rtol": rtol, "rows": rows}


def benchmark(adapter, reference, *, block_size, warmup, rounds, atol, rtol,
              matched=False, decoder=None, clock=time.perf_counter_ns):
    reference.validate(block_size)
    metadata = adapter.metadata
    if metadata["model"] != MODEL or metadata["checkpoint"] != reference.checkpoint:
        raise ValueError("adapter and Core AI capture must use the same Gemma 4 E2B-it checkpoint")
    tokens = reference.token_ids.astype("<i4")
    tokens.flags.writeable = False
    arms = ("control", "candidate") if matched else ("candidate",)
    samples = {arm: [] for arm in arms}

    def prepare(arm):
        if matched:
            adapter.select_attention_arm(arm)
        adapter.reset()

    for arm in arms:
        for _ in range(warmup):
            prepare(arm)
            prefill(adapter, tokens, block_size)
    order = ("control", "candidate", "candidate", "control") if matched else arms
    for _ in range(rounds):
        for arm in order:
            prepare(arm)
            start = clock()
            prefill(adapter, tokens, block_size)
            samples[arm].append((clock() - start) / 1e9)

    # Candidate goes last so the cache used for the optional GPU step is
    # exactly the cache that produced the candidate parity logits.
    parity_by_arm = {}
    for arm in arms:
        prepare(arm)
        rows = prefill(adapter, tokens, block_size, reference.positions)
        parity_by_arm[arm] = compare_logits(rows, reference.logits, reference.positions, atol, rtol)
    parity = parity_by_arm["candidate"]
    rates = [len(tokens) / elapsed for elapsed in samples["candidate"]]
    median = statistics.median(rates)
    ratio = (median / COREAI_4K["median_tok_s"]
             if parity["passed"] and len(tokens) == COREAI_4K["prefill_tokens"] else None)
    host = platform.uname()
    result = {
        "model": MODEL, "candidate": metadata,
        "host": {"kernel": host.release, "machine": host.machine},
        "coreai_capture_source": reference.source,
        "input": {"tokens": len(tokens), "sha256_le_i32": hashlib.sha256(tokens.tobytes()).hexdigest()},
        "block_size": block_size, "blocks_per_prefill": (len(tokens) + block_size - 1) // block_size,
        "ane_attention_layers_per_block": ATTENTION_LAYERS,
        "warmup": warmup, "rounds": rounds,
        "prefill_wall_s": samples["candidate"], "prefill_tok_s": rates, "median_prefill_tok_s": median,
        "coreai_4k_reference": COREAI_4K,
        "fraction_of_coreai_4k_reference": ratio,
        "parity": parity,
    }
    if matched:
        control = samples["control"]
        control_rates = [len(tokens) / elapsed for elapsed in control]
        both_pass = all(report["passed"] for report in parity_by_arm.values())
        # Pair the adjacent A/B and B/A runs before taking a median.
        speedup = statistics.median(a / b for a, b in zip(control, samples["candidate"], strict=True))
        result["matched"] = {
            "order": order,
            "control_prefill_wall_s": control,
            "control_prefill_tok_s": control_rates,
            "control_median_prefill_tok_s": statistics.median(control_rates),
            "control_parity": parity_by_arm["control"],
            "candidate_speedup": speedup if both_pass else None,
        }
    if decoder is not None and all(report["passed"] for report in parity_by_arm.values()):
        seed = parity["rows"][-1]["candidate_top1"]
        descriptor = adapter.kv_descriptor()
        if (descriptor.model_id, descriptor.n_layers, descriptor.tokens) != (MODEL, ATTENTION_LAYERS, len(tokens)):
            raise ValueError("GPU handoff does not describe this Gemma prompt")
        with (export_kv_surfaces(descriptor, adapter.export_kv_surface) as surfaces,
              decoder.bind_kv(descriptor, surfaces) as session):
            token = session.step(seed, position=len(tokens))
        result["gpu_decode"] = {"seed_token": seed, "position": len(tokens), "next_token": int(token)}
    return result


def load_attention_plans(paths, *, tokens, block_size):
    plans, digests = [], []
    for path in paths:
        raw = path.read_bytes()
        plan = json.loads(raw)
        if plan.get("schema") != PLAN_SCHEMA:
            raise ValueError(f"{path}: expected {PLAN_SCHEMA}")
        work = plan["workload"]
        if (work["tokens"], work["prefill_block"]) != (tokens, block_size):
            raise ValueError(f"{path}: planner prompt length and block size must match the benchmark")
        plans.append(plan)
        digests.append(hashlib.sha256(raw).hexdigest())
    return tuple(plans), digests


def load_factory(spec):
    module, factory = spec.split(":", 1)
    return getattr(importlib.import_module(module), factory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adapter", required=True, metavar="MODULE:FACTORY")
    parser.add_argument("--config", required=True, type=Path, help="local adapter configuration")
    parser.add_argument("--reference", required=True, type=Path, help="Core AI logit capture (.npz)")
    parser.add_argument("--block-size", required=True, type=int)
    parser.add_argument("--attention-plan", action="append", default=[], type=Path,
                        help="pass a compiled tile schedule request to a capable adapter (repeat per geometry)")
    parser.add_argument("--control-attention-plan", action="append", default=[], type=Path,
                        help="same-boot ABBA against a second schedule (repeat per geometry)")
    parser.add_argument("--decoder", metavar="MODULE:FACTORY",
                        help="run a GPU decode step from the verified ANE KV cache")
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--atol", required=True, type=float)
    parser.add_argument("--rtol", required=True, type=float)
    args = parser.parse_args(argv)
    if args.warmup < 1 or args.rounds < 1:
        parser.error("use at least one warmup and one timed round")
    tolerances = (args.atol, args.rtol)
    if min(tolerances) < 0 or not np.isfinite(tolerances).all():
        parser.error("tolerances must be finite and nonnegative")
    reference = Reference.load(args.reference)
    reference.validate(args.block_size)
    plan_args = {"tokens": reference.token_ids.size, "block_size": args.block_size}
    plans, digests = load_attention_plans(args.attention_plan, **plan_args)
    control, control_digests = load_attention_plans(args.control_attention_plan, **plan_args)
    if control and sorted([p["workload"] for p in control], key=json.dumps) != sorted(
            [p["workload"] for p in plans], key=json.dumps):
        parser.error("control and candidate attention plans must cover the same workloads")
    options = {"attention_plans": plans} if plans else {}
    if control:
        options["control_attention_plans"] = control
    load = load_factory(args.adapter)
    with ExitStack() as stack:
        adapter = stack.enter_context(closing(load(args.config, block_size=args.block_size, **options)))
        decoder = stack.enter_context(closing(load_factory(args.decoder)(args.config))) if args.decoder else None
        result = benchmark(adapter, reference, block_size=args.block_size,
                           warmup=args.warmup, rounds=args.rounds, atol=args.atol, rtol=args.rtol,
                           matched=bool(control), decoder=decoder)
    if plans:
        result["requested_attention_plan_sha256"] = digests
    if control:
        result["matched"]["control_attention_plan_sha256"] = control_digests
    print(json.dumps(result, indent=2, allow_nan=False))
    passed = result["parity"]["passed"] and (not control or result["matched"]["control_parity"]["passed"])
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
