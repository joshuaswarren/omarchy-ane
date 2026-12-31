# SPDX-License-Identifier: MIT
"""The three Coreglass spec gates pin one commit, as a full sha, on every pull request.

`coreglass-hw-spec.yml`, `coreglass-ane-safety-spec.yml` and
`coreglass-numerics-spec.yml` each carry their own `COREGLASS_PIN`, and each
one's comment says it is the same pin the others use. Nothing else checks
that: a bump that lands in one file leaves the other two judging this repo
against a different coreglass, and the two bundle gates only notice when the
vendored pack's recorded commit disagrees with their own copy.

The pin is also a commit, not a name. Every gate resolves it with
`git checkout`, which accepts a branch, a tag or a short sha just as happily,
and the hardware gate compared nothing it resolved — so `COREGLASS_PIN: main`
would have passed while judging against whatever coreglass main held that
minute. The hardware gate now refuses a pin that is not a full sha and
compares it to the commit it checked out; that guard is asserted here so an
edit cannot quietly drop it.

No YAML parser: the test suite has none, and these three keys are single
lines. Fails on a missing key rather than skipping, so a renamed workflow is
a test failure and not a silent hole.
"""
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO / ".github" / "workflows"

GATES = (
    "coreglass-hw-spec.yml",
    "coreglass-ane-safety-spec.yml",
    "coreglass-numerics-spec.yml",
)
# the bundles that record which coreglass commit they were refreshed from
BUNDLES = (
    "specs/coreglass/bundle.json",
    "specs/coreglass/numerics-bundle.json",
)
PIN_LINE = re.compile(r"^\s*COREGLASS_PIN:\s*(\S*)\s*$", re.MULTILINE)
SHA = re.compile(r"[0-9a-f]{40}")


def workflow(name):
    path = WORKFLOWS / name
    assert path.is_file(), f"{path} is gone; the Coreglass gate moved"
    return path.read_text()


def pin_of(name):
    found = PIN_LINE.findall(workflow(name))
    assert len(found) == 1, f"{name}: expected one COREGLASS_PIN, found {found!r}"
    return found[0]


def test_every_gate_pins_a_full_commit_sha():
    for name in GATES:
        pin = pin_of(name)
        assert SHA.fullmatch(pin), (
            f"{name}: COREGLASS_PIN {pin!r} is not a full 40-character lowercase "
            "commit sha. A branch, tag or short sha resolves at `git checkout` "
            "and the gate then judges against a moving target, not a pin."
        )


def test_the_three_gates_pin_the_same_commit():
    pins = {name: pin_of(name) for name in GATES}
    assert len(set(pins.values())) == 1, (
        "the Coreglass gates disagree about the pinned coreglass commit, so each "
        f"judges this repo against a different spec pack: {pins}"
    )


def test_the_vendored_bundles_pin_that_commit():
    pin = pin_of(GATES[0])
    for name in BUNDLES:
        meta = json.loads((REPO / name).read_text())
        assert meta["coreglass_commit"] == pin, (
            f"{name} was refreshed from coreglass {meta['coreglass_commit']} but "
            f"the gates pin {pin} — bump the pin and refresh the bundle together"
        )


def test_the_hardware_gate_rejects_a_pin_it_did_not_check_out():
    """A name that resolves to a commit is still not a pin."""
    body = workflow("coreglass-hw-spec.yml")
    assert 'case "$COREGLASS_PIN"' in body, (
        "coreglass-hw-spec.yml no longer refuses a COREGLASS_PIN that is not a "
        "full sha before it clones"
    )
    assert '[ "$resolved" = "$COREGLASS_PIN" ]' in body, (
        "coreglass-hw-spec.yml no longer compares the commit it checked out to "
        "COREGLASS_PIN, so a floating pin passes"
    )


def test_every_gate_runs_on_every_pull_request():
    """No paths filter: the gate is the enforcement, not an optimisation target."""
    for name in GATES:
        body = workflow(name)
        assert re.search(r"^  pull_request:", body, re.MULTILINE), (
            f"{name}: no pull_request trigger, so the gate does not run on PRs"
        )
        assert not re.search(r"^\s+paths:", body, re.MULTILINE), (
            f"{name}: a paths filter lets the edit this gate exists for skip it"
        )
