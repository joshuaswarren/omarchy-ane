# Parakeet whole encoder on the packaged driver, 16-inch M1 Max, 2026-12-18

A fresh Parakeet-encoder row for the parity table on a 16-inch M1 Max (jw16), measured on
the packaged in-tree `ane` module as it ships today — not a level-ladder test build.

- Kernel `7.3.0-6-2-egpu-ARCH`; module
  `/lib/modules/7.3.0-6-2-egpu-ARCH/kernel/drivers/accel/ane/ane.ko`, version 1.0.0/1.1.0,
  parameters include `submit_qid` and `batch_poahead` (the merged exec-list/batch build).
- The driver logged `performance controller not running; running at the firmware's level`
  at both loads this boot, so the engine clocked at the firmware's own level for every
  call. There is no `dvfs_level` parameter on this build.
- Method: `mlx-omarchy-parakeet transcribe --repeat 250` on the pinned fixture. Repeats
  reuse the resident session (repeat 1 is cold: session open 546.6 ms, exec 441.3 ms;
  repeats 2-250 are warm). `encoder-exec.csv` holds the per-repeat `exec_ms` from each
  `transcribe-report.json`.
- Encoder `exec_ms`: median 439.774 ms over the 249 warm repeats (439.502-444.759); the
  all-250 median is the same. This sits on the 2026-10-30 ladder's level-0 value of
  438.75 ms. Against the macOS baseline of 137.39 ms that is 3.20 times; against the
  level-5 test-build value of 199.04 ms it is 2.21 times.
- Every repeat verified against the pin: `encoder_hidden_sha256`, `mel_sha256`,
  `token_ids`, `transcript`, `emissions`, `frame_indices` and `durations` all pass,
  250/250 reports `status: match`.
- Machine otherwise idle (load under 1 before the run); highest sensor reading during
  the run was the charge regulator at 45.9 C and the NAND at 37.8 C.

Note for the parity table: this row measures the shipped driver, whose firmware-level
clock behaves like the ladder's level 0. The 199.04 ms figure in the existing row was a
test build with its level maximum raised to 5; the packaged build does not expose that
control.
