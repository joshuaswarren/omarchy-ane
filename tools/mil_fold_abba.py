#!/usr/bin/env python3
"""Matched ABBA benchmark for tools/mil_fold_prepass.py against a PR base."""

import argparse
import importlib.util
import json
import platform
import statistics
import sys
from pathlib import Path
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import mil_fold_prepass as candidate  # noqa: E402


def load_baseline(path: Path):
    spec = importlib.util.spec_from_file_location("mil_fold_prepass_before", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def build_transformer_block_mil(*, layers: int = 24, const_chain: int = 8) -> str:
    """Realistic multi-layer ANE transformer MIL with BLOBFILE weights, const chains, and transposes."""
    lines = [
        "program(1.3)",
        "{",
        "    func main<ios18>(tensor<fp16, [1, 64, 1, 64]> x) {",
        '        tensor<int32, [4]> perm_id = const()[name = string("perm_id"), val = tensor<int32, [4]>([0, 1, 2, 3])];',
        '        tensor<int32, [4]> perm_sw = const()[name = string("perm_sw"), val = tensor<int32, [4]>([0, 1, 3, 2])];',
        '        tensor<fp16, [2, 2]> c_seed = const()[name = string("c_seed"), val = tensor<fp16, [2, 2]>([1.0, 2.0, 3.0, 4.0])];',
        '        tensor<fp16, [2, 2]> c_step = const()[name = string("c_step"), val = tensor<fp16, [2, 2]>([0.5, 0.5, 0.5, 0.5])];',
    ]
    cur = "x"
    live_consts = []
    for layer in range(layers):
        # BLOBFILE weight tensors (present in every real Core ML / ANE layer)
        for tag in ("wq", "wk", "wv", "wo", "w1", "w2", "w3"):
            lines.append(
                f'        tensor<fp16, [64, 64, 1, 1]> l{layer}_{tag} = const()'
                f'[name = string("l{layer}_{tag}"), val = BLOBFILE(path = string("@model_path/weights/weight.bin"), offset = uint64({layer * 4096}))];'
            )
        # Constant scale chain folded at compile time
        prev_c = "c_seed"
        for k in range(const_chain):
            cname = f"l{layer}_c{k}"
            lines.append(
                f'        tensor<fp16, [2, 2]> {cname} = add(x = {prev_c}, y = c_step)[name = string("{cname}")];'
            )
            prev_c = cname
        live_consts.append(prev_c)
        # Identity + inverse transpose pairs + matmul flag absorption
        t1 = f"l{layer}_t1"
        t2 = f"l{layer}_t2"
        t3 = f"l{layer}_t3"
        mm = f"l{layer}_mm"
        scaled = f"l{layer}_scaled"
        add = f"l{layer}_out"
        lines.append(
            f'        tensor<fp16, [1, 64, 1, 64]> {t1} = transpose(perm = perm_id, x = {cur})[name = string("{t1}")];'
        )
        lines.append(
            f'        tensor<fp16, [1, 64, 64, 1]> {t2} = transpose(perm = perm_sw, x = {t1})[name = string("{t2}")];'
        )
        lines.append(
            f'        tensor<fp16, [1, 64, 1, 64]> {t3} = transpose(perm = perm_sw, x = {t2})[name = string("{t3}")];'
        )
        # A 1x64 row times its 64x1 column. Scale the dot product by
        # 1/4096 before broadcasting it over the residual to keep 24 layers finite.
        lines.append(
            f'        tensor<fp16, [1, 64, 1, 1]> {mm} = matmul(transpose_x = bool(true), transpose_y = bool(false), x = {t2}, y = {t2})[name = string("{mm}")];'
        )
        lines.append(
            f'        tensor<fp16, [1, 64, 1, 1]> {scaled} = mul(x = {mm}, y = fp16(0.000244140625))[name = string("{scaled}")];'
        )
        lines.append(
            f'        tensor<fp16, [1, 64, 1, 64]> {add} = add(x = {t3}, y = {scaled})[name = string("{add}")];'
        )
        cur = add
    lines.append(f"    }} -> ({', '.join([cur, *live_consts])});")
    lines.append("}")
    return "\n".join(lines) + "\n"


def build_const_fold_heavy_mil(*, blocks: int = 120) -> str:
    """Graph with many inline constant folds (triggers O(N^2) ops.index in baseline)."""
    lines = [
        "program(1.3)",
        "{",
        "    func main<ios18>(tensor<fp16, [4, 4]> x) {",
        '        tensor<fp16, [4, 4]> base = const()[name = string("base"), val = tensor<fp16, [4, 4]>(['
        + ", ".join("1.0" for _ in range(16)) + "])];",
        '        tensor<fp16, [4, 4]> inc = const()[name = string("inc"), val = tensor<fp16, [4, 4]>(['
        + ", ".join("0.25" for _ in range(16)) + "])];",
    ]
    cur = "x"
    for i in range(blocks):
        c_a = f"ca_{i}"
        c_b = f"cb_{i}"
        c_c = f"cc_{i}"
        out = f"y_{i}"
        lines.append(f'        tensor<fp16, [4, 4]> {c_a} = add(x = base, y = inc)[name = string("{c_a}")];')
        lines.append(f'        tensor<fp16, [4, 4]> {c_b} = mul(x = {c_a}, y = inc)[name = string("{c_b}")];')
        lines.append(f'        tensor<fp16, [4, 4]> {c_c} = add(x = {c_b}, y = base)[name = string("{c_c}")];')
        lines.append(f'        tensor<fp16, [4, 4]> {out} = add(x = {cur}, y = {c_c})[name = string("{out}")];')
        cur = out
    lines.append(f"    }} -> ({cur});")
    lines.append("}")
    return "\n".join(lines) + "\n"


def build_relative_positions_mil(n: int) -> str:
    """Two short position vectors broadcast to a live, over-budget attention grid."""
    positions = ", ".join(map(str, range(n)))
    return f"""program(1.3)
{{
    func main<ios18>() {{
        tensor<int32, [{n}, 1]> q = const()[name = string("q"), val = tensor<int32, [{n}, 1]>([{positions}])];
        tensor<int32, [1, {n}]> k = const()[name = string("k"), val = tensor<int32, [1, {n}]>([{positions}])];
        tensor<int32, [{n}, {n}]> delta = sub(x = q, y = k)[name = string("delta")];
    }} -> (delta);
}}
"""


def run_once(mod, text: str):
    header, _ = mod.split_text(text)
    ops, rets, rep = mod.fold_program(text)
    out = mod.emit_text(ops, rets, header)
    return out, rep


def abba(before, after, rounds: int) -> dict:
    calls, samples = (before, after), [[], []]
    for call in calls:
        call()
    for _ in range(rounds):
        for idx in (0, 1, 1, 0):
            start = perf_counter_ns()
            calls[idx]()
            samples[idx].append((perf_counter_ns() - start) / 1e6)
    b_med, a_med = map(statistics.median, samples)
    return {
        "before_ms": b_med,
        "after_ms": a_med,
        "speedup": b_med / a_med,
        "before_samples_ms": samples[0],
        "after_samples_ms": samples[1],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True, help="Base SHA tools/mil_fold_prepass.py")
    ap.add_argument("--rounds", type=int, default=7)
    args = ap.parse_args()

    base = load_baseline(args.baseline)
    fixtures_dir = ROOT / "tests" / "fixtures" / "hwx-fold"
    workloads = {
        "transformer_24l_blobfile_transposes": build_transformer_block_mil(layers=24, const_chain=6),
        "const_fold_heavy_120_blocks": build_const_fold_heavy_mil(blocks=120),
        "relative_positions_2048": build_relative_positions_mil(2048),
    }
    for name in ("fused.mil", "readout-mlp-input.mil", "state-block.mil"):
        p = fixtures_dir / name
        if p.exists():
            workloads[f"fixture_{p.stem}"] = p.read_text()

    cases = {}
    verified_rewrites = {}
    for name, text in workloads.items():
        out_b, rep_b = run_once(base, text)
        out_a, rep_a = run_once(candidate, text)
        if name in ("fixture_fused", "fixture_readout-mlp-input") and not hasattr(base, "pass_identity_views"):
            # Only the beta/decay reshapes and their two shape constants disappear.
            assert rep_a == {**rep_b, "identity_view_uses_bypassed": 2,
                             "dce_removed": rep_b["dce_removed"] + 4, "ops_after": rep_b["ops_after"] - 4}
            assert base.parse_ops(out_b)[1] == candidate.parse_ops(out_a)[1]
            diffs = candidate.parity_check(out_b, out_a)
            assert all(diff == 0 for diff in diffs.values()), diffs
            verified_rewrites[name] = {"ops_before": rep_b["ops_after"], "ops_after": rep_a["ops_after"],
                                       "max_abs_diff": diffs}
        else:
            assert out_b == out_a, f"Emitted MIL mismatch on {name}"
            assert rep_b == rep_a, f"Report mismatch on {name}: {rep_b} != {rep_a}"
        if name == "transformer_24l_blobfile_transposes":
            assert rep_a["matmul_flags_absorbed"] == 2 * 24
            diffs = candidate.parity_check(text, out_a)
            assert all(diff == 0 for diff in diffs.values()), diffs
        cases[name] = abba(
            lambda t=text: run_once(base, t),
            lambda t=text: run_once(candidate, t),
            args.rounds,
        )

    def run_all(mod):
        for text in workloads.values():
            run_once(mod, text)

    print(json.dumps({
        "scope": "tools/mil_fold_prepass.py fold_program + emit_text on ANE MIL graphs",
        "platform": platform.platform(),
        "python": platform.python_version(),
        "order": "ABBA",
        "rounds": args.rounds,
        "bit_exact_mil_and_report": not verified_rewrites,
        "verified_rewrites": verified_rewrites,
        "suite_total": abba(lambda: run_all(base), lambda: run_all(candidate), args.rounds),
        "cases": cases,
    }, indent=2))


if __name__ == "__main__":
    main()
