#!/usr/bin/env python3
"""Recurrent/looped-block program reuse over the H18G resident-slot model.

A looped reasoning model (Inkling-2-Mini, GLM-5.4 looped blocks) runs the
same compiled block again and again. On H18G a compiled block program is a
package of slot-resident programs (16 resident slots per engine, per
plugins/H18G/H18GProgram.h) and one PROCEDURE_CALL per resident program per
decode step. The win: iterations after the first must not re-LOAD_PROGRAM
anything - the weights are already resident, the palettized LUT tables are
already hot, and every loop pass pays only the call.

This module is the host-side policy that makes that true and proves it:

  - every block's program set is keyed by a content fingerprint (sha256 over
    the program image plus each weight descriptor's descriptor_id, so a
    palettized-table change or a weight change changes the key);
  - binding iteration N of a loop reuses everything already resident under
    the same fingerprint and names exactly what must be LOAD_PROGRAMmed;
  - a block whose weights changed between iterations refuses by name rather
    than silently reloading a new identity into a live loop (pass
    allow_reload=True to model a weight-updated loop leg);
  - the resident table is an LRU over the 16 H18G slots, and evictions are
    counted so a loop that overflows residency shows it in the stats.
"""
import hashlib
from collections import OrderedDict


class ProgramPackage:
    """One compiled block: the program image plus its weight descriptors.

    `programs` is a sequence of opaque images (the LOAD_PROGRAM payloads);
    `descriptors` is a sequence of objects carrying .descriptor_id (the
    palettized weight records from tools/ane_pal_lut.py). The fingerprint
    covers both, so two blocks with the same image but different lowered
    weights are different residents.
    """

    def __init__(self, block_id, programs, descriptors=()):
        self.block_id = block_id
        self.programs = tuple(programs)
        self.descriptors = tuple(descriptors)
        h = hashlib.sha256()
        for image in self.programs:
            h.update(hashlib.sha256(image).digest())
        for d in self.descriptors:
            h.update(getattr(d, "descriptor_id", d if isinstance(d, str) else "").encode())
        self.fingerprint = h.hexdigest()
        self.slot_cost = len(self.programs)


class LoopProgramCache:
    """The resident-slot LRU a looped model binds its blocks against."""

    def __init__(self, slot_count=16):
        if slot_count <= 0:
            raise ValueError(f"slot_count must be positive, got {slot_count!r}")
        self.slot_count = slot_count
        self._resident = OrderedDict()  # fingerprint -> ProgramPackage
        self.stats = {"reused": 0, "loads": 0, "evictions": 0, "refusals": 0}

    def _evict(self, need):
        while len(self._resident) + need > self.slot_count and self._resident:
            self._resident.popitem(last=False)
            self.stats["evictions"] += 1

    def bind(self, package: ProgramPackage, allow_reload: bool = False):
        """Bind one loop iteration: reuse what is resident, name the loads.

        Returns a dict with the fingerprint, the programs to LOAD_PROGRAM
        this iteration (empty when the whole block is already resident) and
        the resident fingerprints after binding.
        """
        resident = self._resident.get(package.fingerprint)
        if resident is not None:
            self.stats["reused"] += 1
            self._resident.move_to_end(package.fingerprint)
            return {"fingerprint": package.fingerprint, "block_id": package.block_id,
                    "loads": (), "reused": True, "resident": tuple(self._resident)}
        same_block = [fp for fp, pkg in self._resident.items() if pkg.block_id == package.block_id]
        if same_block and not allow_reload:
            self.stats["refusals"] += 1
            raise ValueError(
                f"block {package.block_id!r} already holds a resident identity "
                f"({same_block[0][:12]}) and this iteration presents a different one "
                f"({package.fingerprint[:12]}): a looped block's weights changed mid-loop; "
                f"pass allow_reload=True to model a weight-updated leg")
        if package.slot_cost > self.slot_count:
            raise ValueError(
                f"block {package.block_id!r} needs {package.slot_cost} resident programs, "
                f"the engine holds {self.slot_count} slots: the block cannot be resident at all")
        self._evict(package.slot_cost)
        self._resident[package.fingerprint] = package
        self.stats["loads"] += package.slot_cost
        return {"fingerprint": package.fingerprint, "block_id": package.block_id,
                "loads": tuple(range(package.slot_cost)), "reused": False,
                "resident": tuple(self._resident)}

    def run_loop(self, package: ProgramPackage, iterations: int, allow_reload: bool = False):
        """Bind `iterations` passes of one block; returns the per-iteration
        plan list. The steady state of a stable looped block is zero loads."""
        if iterations <= 0:
            raise ValueError(f"iterations must be positive, got {iterations!r}")
        return [self.bind(package, allow_reload=allow_reload) for _ in range(iterations)]
