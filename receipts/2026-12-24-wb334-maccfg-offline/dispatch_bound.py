#!/usr/bin/env python3
"""How large a cost per submit, and per task descriptor, the Parakeet encoder's gap to macOS could hold.

usage: dispatch_bound.py [REPO_ROOT]

Arithmetic over figures already in this repo. Nothing is run or measured.

  docs/parakeet-encoder-pairs.md                           Linux and macOS encoder times per chip
  receipts/2026-10-03-ane-cold-start/README.md             the encoder program's task-descriptor count
  receipts/2026-12-23-m1max-lean-job-fixed-cost/out.txt    doorbell-to-completion time per lean job, M1 Max

The encoder is one submit per call. A cost paid once per submit can hold no more of the gap than one
whole lean job takes, and the script prints that share. It also prints what a cost paid once per
task descriptor would have to be to fill the gap: a size for a hardware row to test, not a finding.
"""
import pathlib
import re
import sys

PAIRS = "docs/parakeet-encoder-pairs.md"
COLD_START = "receipts/2026-10-03-ane-cold-start/README.md"
LEAN_JOBS = "receipts/2026-12-23-m1max-lean-job-fixed-cost/out.txt"
PROGRAMS = 20  # members of the MLP chain in LEAN_JOBS


def encoder_pairs(text):
    """{chip: (Linux ms, macOS ms, "Linux takes" as printed)} from the first table of the pairs doc."""
    rows = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 5 and cells[1].endswith(" ms") and cells[2].endswith(" ms") and cells[3].endswith(" times"):
            linux, macos = float(cells[1][:-3]), float(cells[2][:-3])
            if linux <= 0 or macos <= 0:
                raise ValueError(
                    f"{cells[0]}: non-positive encoder time {linux}/{macos} ms; "
                    "times are measured, not placeholders")
            rows[cells[0]] = (linux, macos, float(cells[3][:-6]))
    if not rows:
        raise ValueError("no row of the form | chip | N ms | N ms | N times | N percent |")
    return rows


def task_descriptors(text):
    """The encoder program's task-descriptor count: the one 'N task descriptors' figure of the file."""
    found = {int(number.replace(",", "")) for number in re.findall(r"\b([\d,]+) task descriptors\b", text)}
    if len(found) != 1:
        raise ValueError(f"expected one task-descriptor count, found {sorted(found)}")
    count = found.pop()
    if count <= 0:
        raise ValueError(f"task-descriptor count must be positive, found {count}")
    return count


def lean_jobs(text):
    """[(set label, [median us per program])] from the per-program table of the lean-job receipt."""
    sets = []
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) == 4 + PROGRAMS and cells[1].isdigit():
            sets.append((cells[0], [float(cell) for cell in cells[4:]]))
    if not sets:
        raise ValueError(f"no row with a set label, legs, two sums and {PROGRAMS} per-program times")
    return sets


def bound(pairs, descriptors, sets, chip, reference):
    """The figures the report prints for `chip`, with `reference` the chip whose Linux-to-macOS ratio
    the last two are measured against."""
    if descriptors <= 0:
        raise ValueError(f"task-descriptor count must be positive, found {descriptors}")
    linux, macos, _ = pairs[chip]
    ref_linux, ref_macos, _ = pairs[reference]
    gap_ms = linux - macos
    if gap_ms <= 0:
        raise ValueError(f"{chip}: dispatch share requires a positive Linux-to-macOS gap")
    longest = max(us for _, programs in sets for us in programs)
    shortest = min(us for _, programs in sets for us in programs)
    beyond_ms = linux - macos * ref_linux / ref_macos
    return {
        "gap_ms": gap_ms,
        "gap_us_per_descriptor": gap_ms * 1e3 / descriptors,
        "linux_us_per_descriptor": linux * 1e3 / descriptors,
        "longest_job_us": longest,
        "shortest_job_us": shortest,
        "longest_job_share_percent": longest / (gap_ms * 1e3) * 100,
        "beyond_reference_ms": beyond_ms,
        "beyond_reference_us_per_descriptor": beyond_ms * 1e3 / descriptors,
    }


def inconsistencies(pairs):
    """Rows whose printed 'Linux takes' is not Linux / macOS to the two decimals printed."""
    return [chip for chip, (linux, macos, takes) in pairs.items() if abs(linux / macos - takes) > 0.005 + 1e-9]


def select_rows(pairs):
    """(reference chip, M1-Max level-5 chip) with a named refusal when the
    pairs table does not carry both — next() without a default would escape
    main()'s handler as a raw StopIteration traceback."""
    m1 = next((chip for chip in pairs if "M1 Max" not in chip), None)
    level5 = next((chip for chip in pairs if "M1 Max" in chip and "level 5" in chip), None)
    if m1 is None or level5 is None:
        raise ValueError(
            f"{PAIRS}: expected a non-M1-Max row and an 'M1 Max ... level 5' row; "
            f"found {sorted(pairs)}")
    return m1, level5


def report(root):
    root = pathlib.Path(root)
    pairs = encoder_pairs((root / PAIRS).read_text())
    descriptors = task_descriptors((root / COLD_START).read_text())
    sets = lean_jobs((root / LEAN_JOBS).read_text())
    wrong = inconsistencies(pairs)
    if wrong:
        raise ValueError(f"{PAIRS}: 'Linux takes' is not Linux / macOS for {wrong}")
    m1, level5 = select_rows(pairs)
    lines = [f"Parakeet encoder: one submit of {descriptors:,} task descriptors per call",
             "",
             "chip\tLinux ms\tmacOS ms\tgap ms\tLinux us per task descriptor\tgap us per task descriptor"]
    for chip, (linux, macos, _) in pairs.items():
        lines.append(f"{chip}\t{linux:.2f}\t{macos:.2f}\t{linux - macos:.2f}\t{linux * 1e3 / descriptors:.2f}\t"
                     f"{(linux - macos) * 1e3 / descriptors:.2f}")
    numbers = bound(pairs, descriptors, sets, level5, m1)
    lines += [
        "",
        f"M1 Max at level 5, gap to macOS: {numbers['gap_ms']:.2f} ms.",
        (f"Per submit: a whole lean job on the M1 Max takes {numbers['shortest_job_us']:.1f} to "
         f"{numbers['longest_job_us']:.1f} us from doorbell to completion ({len(sets)} sets, {PROGRAMS} programs each). "
         f"The longest is {numbers['longest_job_share_percent']:.3f} percent of the gap. The encoder pays it once."),
        (f"Per task descriptor: a cost of {numbers['gap_us_per_descriptor']:.2f} us on each of the {descriptors:,} would "
         f"fill the gap; the encoder's mean time per task descriptor is {numbers['linux_us_per_descriptor']:.2f} us."),
        (f"Beyond the M1's ratio: at the 13-inch M1's Linux-to-macOS ratio the M1 Max would take "
         f"{pairs[level5][0] - numbers['beyond_reference_ms']:.2f} ms. It takes {numbers['beyond_reference_ms']:.2f} ms more, "
         f"{numbers['beyond_reference_us_per_descriptor']:.2f} us per task descriptor."),
    ]
    return lines


def main(argv):
    root = argv[1] if len(argv) > 1 else pathlib.Path(__file__).resolve().parents[2]
    try:
        print("\n".join(report(root)))
    except (OSError, ValueError) as error:
        print(f"dispatch_bound: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
