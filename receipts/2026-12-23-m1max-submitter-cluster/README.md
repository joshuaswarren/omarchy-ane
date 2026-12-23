# M1 Max: the two pass times of a lean chain are the P cluster the submitter shares; the fabric p-state follows the ANE, the DRAM controller state never moves

2026-12-23, 16-inch M1 Max (T6001, H13), Linux `7.3.0-6-2-egpu-ARCH`, one boot, driver `updates/ane.ko`
0.5.15.be0e5dc at clock level 5. Seven guarded runs, all read-only for the driver: no module load, no register
write. Other people's jobs ran on the machine the whole time.

Two questions were open. `docs/parakeet-encoder-pairs.md` put the rest of the encoder's gap to macOS (199.0 against
137.4 ms) on memory-side p-states, without a measurement on this chip. And `2026-12-23-jw16-mlp-two-groups` left
the two pass times of the 20-program MLP chain (about 12 percent apart) without a cause.

## What the memory side does (rows 1 and 2)

The kernel exposes the fabric and DRAM-controller p-state words in debugfs. A sampler read both every 5 ms, 1 ms and
0.6 ms beside the Parakeet whole encoder and beside the MLP chain.

| workload | fabric p-state while a job runs | DRAM controller p-state |
|---|---|---|
| idle | 3 | 7 |
| encoder, clock level 5 | 13 for 5.2 ms, then 9 for 2.9 ms, repeating (65 and 35 percent of the call) | 7 |
| encoder, `dvfs_level=0` | 3 in 62 percent of samples, with short steps to 13, 9, 7 and 4 | 7 |
| 20-program MLP chain, level 5 | 3 in every sample | 7 |

- The DRAM controller word read state 7 in all 41,896 samples. The kernel's power-manager driver lists 5, 6, 7 and
  9 as valid states on this chip family and says the performance controller owns both words once it runs. Nothing
  on Linux raised it, during ANE work or during two CPU memory-copy processes.
- The fabric state is moved with the ANE's traffic: a cycle of 8.0 ms (median of 498 periods) between 13 and 9
  through the whole level-5 call, about 50 changes per call.
- A spinning P core, a spinning E core and two memory-copy processes beside the encoder changed neither word nor
  the encoder time: 198.986, 198.963 and 199.066 ms against 198.967 to 198.989 ms for the three control arms. Output
  hashes are identical in every arm.
- Dispatch is not in the gap either: `coreglass xray` (joshuaswarren/coreglass #150, the first run of it on a dump
  from hardware) reads the driver's ring as 3.2 us of dispatch per 199 ms call (`data/coreglass/`).

Not measured: whether DRAM-controller state 9, or a fabric held at 13, would shorten the encoder. Both need a write
to a word the performance controller owns. What macOS holds these words at during the encoder has not been read.
So the sentence in the encoder document is now a statement of what Linux does, not of what the gap is.

## The two pass times (rows 3 and 4)

With 200 passes per leg the two times alternate inside a leg: 1.189 ms of device time per pass (fast) and 1.332 ms
(slow), runs of 4 to 170 ms, with the fabric at 3 and the DRAM controller at 7 in both. The earlier "per-leg groups"
were this process seen through 40-pass legs. In the slow state each job takes 2 to 4 us longer and the host's gap
between two jobs grows from about 16 to about 21 us.

`ane-session` pins itself to both P clusters, cpus 2-5 and 6-9. A 1 ms sampler of the session thread's CPU, and
`taskset` masks, give:

| mask | legs | device ms per pass (leg medians) | slow share of passes |
|---|---|---|---|
| inside cpus 2-5 (2-5, 4,5, 2,3) | 10 | 1.168 to 1.188 | 0.0 to 6.5 % |
| inside cpus 6-9 (6-9, 8,9, 6,7) | 10 | 1.324 to 1.332 | 100 % |
| the tool's own, cpus 2-9 | 4 | 1.181 to 1.325 | 18 to 66 % |

Under the tool's own mask a pass is slow when the thread was sampled on cpus 7 to 9 (94 to 100 percent of those
passes) and fast on cpus 2 to 5 (0 to 16 percent). The clocks of the two clusters read 3,228 and 3,132 MHz and a
pure CPU loop ran within 5 percent on both, so it is not the clock. A process of the test spinning at 100 percent
on cpu 3 left the 4,5 legs fast.

## The cause: memory traffic in the same cluster (rows 5 and 6)

| session and driver on | memory-copy processes on | device ms per pass | wall ms per pass |
|---|---|---|---|
| 4,5 | none | 1.174, 1.180 | 1.250, 1.250 |
| 4,5 | 6,7 (the other cluster) | 1.194, 1.200 | 1.280, 1.310 |
| 4,5 | 2,3 (the same cluster) | 1.389, 1.397 | 1.780, 1.790 |
| 4,5 | 2 alone | 1.435, 1.438 | 1.790, 1.780 |
| 8,9 | none | 1.327, 1.327 | 1.400, 1.400 |
| 8,9 | 2,3 (the other cluster) | 1.332, 1.326 | 1.400, 1.400 |
| 8,9 | 6,7 (the same cluster) | 1.539, 1.520 | 1.900, 1.880 |

A process that copies memory in the submitter's own P cluster slows the pass; the same process in the other cluster
does not. Cluster 6-9 was the slow one that afternoon because someone else's work sat in it: `/proc/stat` shows one
of its cores fully busy in every leg of rows 4 and 6, including the legs whose own processes were on cpus 2 to 5.
The cluster is not slow by itself. What the cores of a cluster share that carries this (a cache is the obvious
candidate) is not measured.

## What it is worth (row 5)

Ten legs with the session confined to cpus 2-5 by a wrapper (`taskset` on the session only, the driver left free)
against ten with the same binary under its own mask, alternating, 200 passes each:

| | own mask, cpus 2-9 | session on cpus 2-5 |
|---|---|---|
| mean wall per pass, mean of legs | 1.4105 ms | 1.2844 ms |
| device time per pass, mean of leg medians | 1.2943 ms | 1.1793 ms |
| slow share of passes | 34 to 79 % (mean 58) | 0 to 3 % |

Wall per pass: -8.94 percent (95 percent interval over legs -10.70 to -7.01). All 22 outputs are bit-identical
(715b3244779915ac). The encoder is unaffected: 198.985 ms plainly, 199.009 ms under the 2-5 mask, same hashes. The
size belongs to this afternoon: it is the share of passes the unconfined session spent in the slow state, times
about 12 percent.

## What changed in the tools, and what did not

No default changes. A fixed cluster would have been right that afternoon and wrong on a day when the other work sits
in cpus 2-5: the legs with memory traffic there are 100 percent slow, worse than the mixture. An earlier branch that
made cpus 2-5 the default on this chip was withdrawn for that reason before it was ever built on the machine.

`tools/ane_session_cpus.py` adds `ANE_SESSION_CPUS`: a CPU list (`2-5`, `4,5`). `session_mlp.Session` and
`qwen_prog_run.ResidentSession` start the session child on those CPUs; the launching process keeps its own mask.
Unset, nothing changes. A malformed list, or a CPU outside the caller's mask, stops the launch.

Row 7 ran the branch's `session_mlp.py` on the machine:

| check | result |
|---|---|
| `ANE_SESSION_CPUS=2-5`, 4 legs: session thread sampled only on cpus 2 to 5 | yes, 225 to 249 samples per leg |
| the same legs: slow share under 5 percent | **failed**: 3.0, 0.0, 0.0 and 6.5 percent |
| the driver is not confined | yes, sampled on cpus 7 or 9 in 3 of the 4 legs |
| unset, 4 legs: session thread on both clusters | yes; slow share 17.6 to 71.4 percent |
| `ANE_SESSION_CPUS=6-9`: session thread only on cpus 6 to 9 | yes; 100 percent slow, 1.326 ms |
| `ANE_SESSION_CPUS=2,11` (no cpu 11) | exit 1, the message names cpu 11, no job submitted |
| mean wall per pass, 2-5 against unset | 1.2828 against 1.3788 ms (-7.0 percent, 4 legs each) |

The failed line: the 13 passes over the 1.26 ms split in that leg lie between 1.26 and 1.66 ms and come in groups of
one to three passes spread over the leg (numbers 71, 92, 97 to 99, 132, 133, 136, 145, 151, 161, 173 and 189 of the
199 measured passes, counted from 0), not as a run at 1.33 ms; the leg's median is 1.186 ms. The limit was set before
the run and the leg is over it.

## Limits

- One Mac, one boot, one afternoon, one lean chain and one long program, with other jobs on the machine throughout.
  Cluster 6-9 was never seen without a busy neighbour.
- The samplers are a load: wall per pass with a 1 ms sampler is 0 to 0.1 ms above the unsampled legs of the morning.
- The session binary is the morning's build of main in every row; the C tools are unchanged by this pull request.
- Nothing chooses the quiet cluster for the caller. CPU busy time would not be enough to choose on: a spinning
  neighbour is harmless, a memory-copying one is not.
- No other chip was measured.

## Data

`data/row1-encoder-pstates` to `data/row7-session-cpus` hold each run's `identity.txt`, `results.tsv`, `summary.txt`
or `verdict.txt`, `run.log`, `post-state.txt` and per-leg logs; sampler and ring files are gzipped. `data/scripts`
holds the script of every row. `data/SHA256SUMS` covers all of it. Saved output tensors are left out (their digests
are in `results.tsv`), as are the kernel log deltas (0 flagged lines in every row; the lines belong to other
processes).

```
python3 data/scripts/row5/g3pin-verdict2.py <copy of data/row5-mask-ab with the .gz files unpacked>
python3 tools/test_ane_session_cpus.py
```
