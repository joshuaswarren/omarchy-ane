# Double-buffered pipeline crossover law (ane-stream 3-arm ABBA)

Measured 2026-12-15 on two live Apple-Silicon-Linux ANE hosts with
`tools/ane-stream` (identical binary: sha256
844f0b54d60015282b91090c300fbbd6d4aeb2661515d2f6ae054d6d74515cb8).
Every arm runs the same seeded request stream through the same program;
per-request wall ms + output digests from one process, parity direct.

## Results

| host | program | exec (ms) | classic | zero-copy | pipeline wall | parity |
|------|---------|-----------|---------|-----------|---------------|--------|
| jw16 M1 Max (aa0879b1) | h13 island-attn-a-kt, s42   | ~3.7 | 4.876 | 4.594 | **4.499** | 300/300 |
| jw16 M1 Max            | h13 island-attn-a-kt, s1337 | ~3.6 | 4.821 | 4.632 | **4.346** | 300/300 |
| jw16 M1 Max            | h13 matvec, s42             | ~0.1 | 0.107 | 0.104 | 0.138       | 500/500 |
| jwm1 M1-class (0327692c) | h13 k01, s42              | ~0.04 | 0.050 | 0.050 | 0.078      | 500/500 |
| jwm1                   | h13 k01, s1337              | ~0.05 | 0.052 | 0.059 | 0.073      | 500/500 |
| jwm1                   | h13 an23 head_g1, s42       | ~0.05 | 0.068 | 0.061 | 0.076      | 500/500 |

- Exec-heavy (island-attn-a-kt, exec ~3.6-3.8 ms, fill ~0.28 ms):
  **pipeline wins** — 8.4% (s42) / 10.9% (s1337) under classic,
  2.1% / 6.2% under zero-copy.
- Micro-exec (matvec, k01, head_g1; exec ~0.04-0.1 ms, fill ~0.002-0.006 ms):
  pipeline loses 25-66%; zero-copy ~= classic (within ~13% noise).

## Law

The double-buffered pipeline wins iff `exec >> fill + read`: its fill
thread only pays for input generation while the exec thread waits in the
synchronous submit; when exec is sub-100us there is nothing to hide and
the second BO set costs more than it saves. The crossover sits between
~0.1 ms and ~3.6 ms of per-request exec on M1-class ANE. Zero-copy alone
saves the send+read copies but measured within noise at every depth.

Consequence for #803-style pipelined dispatch: route the double-buffered
path only at exec-heavy workloads (real matmul/attention programs);
classic or zero-copy for micro programs.

## Reproduce

    tools/ane-stream <prog.anec> 300 42    # jw16 attn leg
    tools/ane-stream fixtures/h13-anec/matvec/program-0.anec 500 42

Receipts: stream-attnkt-s42.txt, stream-attnkt-s1337.txt (jw16),
stream-matvec-s42.txt (jw16), stream-k01-*.txt, stream-head-s42.txt (jwm1).
island-pv excluded: constant output across distinct inputs (bench flags
STUCK; unusable for this measurement).
