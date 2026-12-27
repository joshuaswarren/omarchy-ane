#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Preflight Core ML shards for per-block INT4 convolution fallback (ane-book)."""

from __future__ import annotations

import argparse
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

BLOCKWISE = "constexpr_blockwise_shift_scale"
WEIGHT_LAYOUT_OPS = {"cast", "expand_dims", "identity", "reshape", "squeeze", "transpose"}
COMPUTE_DEVICES = {
    "MLCPUComputeDevice": "CPU",
    "MLGPUComputeDevice": "GPU",
    "MLNeuralEngineComputeDevice": "ANE",
}


class AuditUnavailable(Exception):
    """The requested inspection did not produce placement evidence."""


@dataclass(frozen=True)
class Placement:
    projection: str
    preferred: str
    supported: tuple[str, ...]


def _kind(name):
    # Compute plans can qualify the same op with their opset (e.g. ios18.conv).
    return name.rsplit(".", 1)[-1]


def _site(scope, index, kind, outputs):
    return f"{scope}/{index}:{kind}({','.join(out.name for out in outputs)})"


def _tensor_dtype(value_type):
    return value_type.tensorType.dataType if value_type.HasField("tensorType") else None


def _bindings(op, role):
    return op.inputs[role].arguments if role in op.inputs else ()


def _input_names(op, role):
    return (binding.name for binding in _bindings(op, role) if binding.WhichOneof("binding") == "name")


def _data_dtype(op, types):
    bindings = _bindings(op, "data")
    if len(bindings) == 1:
        binding = bindings[0]
        if binding.WhichOneof("binding") == "value":
            return _tensor_dtype(binding.value.type)
        return types.get(binding.name)
    return None


def static_risks(program, four_bit_types):
    """Return named convs whose weight comes from a typed linear 4-bit decode.

    Inspect only the active MIL specialization of each function. Read types
    and SSA edges, not weight payloads or the name of the package. Follow
    direct weight edges and common weight layout ops, not activation paths.
    """
    risks = []

    def walk(block, scope, types, origins):
        types, origins = types.copy(), origins.copy()
        for arg in block.inputs:
            types[arg.name] = _tensor_dtype(arg.type)
            origins.pop(arg.name, None)
        for index, op in enumerate(block.operations):
            kind = _kind(op.type)
            site = _site(scope, index, kind, op.outputs)
            origin = None
            if kind == BLOCKWISE:
                dtype = four_bit_types.get(_data_dtype(op, types))
                if dtype:
                    origin = f"{site} ({dtype})"
            elif kind in WEIGHT_LAYOUT_OPS:
                origin = next((origins[name] for name in _input_names(op, "x") if name in origins), None)
            elif kind == "conv":
                for weight in _input_names(op, "weight"):
                    if weight in origins:
                        risks.append(f"{site}: weight {weight} from {origins[weight]}")
            for branch, nested in enumerate(op.blocks):
                walk(nested, f"{site}/block[{branch}]", types, origins)
            for out in op.outputs:
                types[out.name] = _tensor_dtype(out.type)
                if origin:
                    origins[out.name] = origin
                else:
                    origins.pop(out.name, None)

    if not program.functions:
        raise AuditUnavailable("the package has no ML Program functions")
    for name, fn in sorted(program.functions.items()):
        if fn.opset not in fn.block_specializations:
            raise AuditUnavailable(f"function {name} has no active MIL block for {fn.opset}")
        types = {arg.name: _tensor_dtype(arg.type) for arg in fn.inputs}
        walk(fn.block_specializations[fn.opset], name, types, {})
    return risks


def _device_name(device):
    return COMPUTE_DEVICES.get(type(device).__name__, "unknown")


def projection_placements(plan):
    """Inspect preferred, not merely supported, devices for every plan conv."""
    program = plan.model_structure.program
    if program is None:
        raise AuditUnavailable("the compiled shard is not an ML Program")
    rows = []

    def walk(block, scope):
        for index, op in enumerate(block.operations):
            kind = _kind(op.operator_name)
            site = _site(scope, index, kind, op.outputs)
            if kind == "conv":
                usage = plan.get_compute_device_usage_for_mlprogram_operation(op)
                if usage is None:
                    rows.append(Placement(site, "unknown", ()))
                else:
                    preferred = _device_name(usage.preferred_compute_device)
                    supported = tuple(sorted({_device_name(device) for device in usage.supported_compute_devices}))
                    rows.append(Placement(site, preferred, supported))
            for branch, nested in enumerate(op.blocks):
                walk(nested, f"{site}/block[{branch}]")

    for name, fn in sorted(program.functions.items()):
        walk(fn.block, name)
    if not rows:
        raise AuditUnavailable("no conv ops in the compute plan; this gate cannot verify the shard")
    return rows


def _check_artifact(path):
    if path.suffix not in {".mlpackage", ".mlmodelc"} or not path.is_dir():
        raise AuditUnavailable("expected an existing .mlpackage or .mlmodelc directory")


def inspect_package(path):
    from coremltools.models.utils import load_spec
    from coremltools.proto.MIL_pb2 import INT4, UINT4

    spec = load_spec(str(path))
    if spec.WhichOneof("Type") != "mlProgram":
        raise AuditUnavailable("the package is not an ML Program")
    return static_risks(spec.mlProgram, {INT4: "INT4", UINT4: "UINT4"})


def plan_rows(compiled):
    """Preflight an exact compiled artifact: placement rows plus the requested units."""
    from coremltools import ComputeUnit
    from coremltools.models.compute_plan import MLComputePlan

    compute_units = ComputeUnit.CPU_AND_NE
    plan = MLComputePlan.load_from_path(str(compiled), compute_units=compute_units)
    return projection_placements(plan), compute_units


def inspect_compute_plan(path):
    if sys.platform != "darwin":
        raise AuditUnavailable("compute plans need an ANE-capable Mac; use --static-only for source MIL triage")

    from coremltools.models.utils import compile_model

    if path.suffix == ".mlmodelc":
        return plan_rows(path)[0]
    with tempfile.TemporaryDirectory(prefix="ane-shard-audit-") as temp:
        compiled = compile_model(str(path), destination_path=str(Path(temp) / "shard.mlmodelc"))
        return plan_rows(compiled)[0]


def gate(path, rows):
    """Print the CLI diagnostics for placement rows and return the audit exit code."""
    for row in rows:
        if row.preferred != "ANE":
            print(f"{path}: {row.projection}: preferred={row.preferred}; supported={','.join(row.supported) or 'none reported'}")
    non_ane = [row for row in rows if row.preferred not in {"ANE", "unknown"}]
    unknown = [row for row in rows if row.preferred == "unknown"]
    if non_ane:
        print(f"{path}: REFUSED: {len(non_ane)} conv(s) prefer a non-ANE device under CPU_AND_NE. "
              "For linear INT4 shards, try INT8 per-tensor and re-audit; compare output quality separately.")
    if unknown:
        print(f"{path}: UNVERIFIED: {len(unknown)} conv(s) have no known preferred device. "
              "Inspect on the deployment Mac with a supported Core ML version before benchmarking.")
        return 2
    if non_ane:
        return 1
    print(f"{path}: PASS: all {len(rows)} conv(s) prefer ANE under CPU_AND_NE (compute plan, not a runtime trace)")
    return 0


def audit(path, static_only):
    _check_artifact(path)
    if static_only and path.suffix != ".mlpackage":
        raise AuditUnavailable("--static-only requires a source .mlpackage; compiled plans omit MIL tensor types")
    risks = []
    if path.suffix == ".mlpackage":
        risks = inspect_package(path)
        for risk in risks:
            print(f"{path}: MIL RISK: {risk}")
    if static_only:
        if risks:
            print(f"{path}: REFUSED for static-only use: re-export with INT8 per-tensor or obtain a "
                  "compute plan on the deployment Mac before approving the shard")
            return 1
        print(f"{path}: no linear 4-bit convolution weight pattern found (placement NOT checked)")
        return 0

    rows = inspect_compute_plan(path)
    return gate(path, rows)
class ShardLoadError(Exception):
    """The loader refused to construct a model; the gate never certified a shard."""


@contextmanager
def load_ane_shards(paths):
    """Context-managed production loader for audited INT4 shards.

    Compile each source package exactly once, keep the temporary compiled
    packages alive until the context exits, preflight every compiled artifact
    under CPU_AND_NE, and only after every projection plan passes construct
    the ``CompiledMLModel`` instances with those exact artifacts and the same
    configuration, yielding them in input order. Any CPU or unknown preferred
    device, and any bridge failure, fails closed: no fallback configuration
    and no retry.
    """
    from coremltools import ComputeUnit
    from coremltools.models import CompiledMLModel

    compute_units = ComputeUnit.CPU_AND_NE
    temp = None
    seen = {}
    paths = [Path(raw) for raw in paths]
    try:
        compiled = []
        for path in paths:
            _check_artifact(path)
            if path.suffix == ".mlmodelc":
                compiled.append(path)
                continue
            if path not in seen:
                if temp is None:
                    temp = tempfile.TemporaryDirectory(prefix="ane-shard-load-")
                from coremltools.models.utils import compile_model

                seen[path] = Path(compile_model(
                    str(path), destination_path=str(Path(temp.name) / f"shard-{len(seen)}.mlmodelc")))
            compiled.append(seen[path])
        units = compute_units
        for path, artifact in zip(paths, compiled):
            rows, planned_units = plan_rows(artifact)
            if planned_units is not compute_units or gate(artifact, rows):
                raise ShardLoadError(
                    f"{path}: loader refused: placement gate did not pass; see diagnostics above")
        # Only now, with every gate green, open the models: one construction
        # attempt per shard with the audited artifact and identical
        # configuration; never retried, never a fallback configuration.
        yield tuple(CompiledMLModel(str(artifact), compute_units=units) for artifact in compiled)
    finally:
        if temp is not None:
            temp.cleanup()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shards", nargs="+", type=Path, help=".mlpackage or compiled .mlmodelc directories")
    parser.add_argument("--static-only", action="store_true", help="scan source MIL; never certify ANE placement")
    args = parser.parse_args(argv)
    status = 0
    for path in args.shards:
        try:
            status = max(status, audit(path, args.static_only))
        except AuditUnavailable as error:
            print(f"{path}: UNVERIFIED: {error}", file=sys.stderr)
            status = 2
        except Exception as error:
            # Core ML's protobuf and native bridge can raise different errors
            # between versions. No bridge failure may certify a placement.
            print(f"{path}: UNVERIFIED: {error}. Check the artifact and coremltools installation; "
                  "compute plans require Apple silicon with macOS 14.4 or newer.", file=sys.stderr)
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main())
