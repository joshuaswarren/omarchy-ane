# Coreglass x-ray: xray

Tools: omarchy-ane:ring-timeline, driver-stats:ane-counters

## Compiler pressure / caveats
- [ring-timeline] jobs ran at different clock levels: compare exec times level by level, not by the ring's median
- [ane-counters] single snapshot: a busy fraction needs a second dump and the wall time between captures — `coreglass xray --diff` two captures gives the raw since-boot deltas (e.g. delta ms and delta jobs), not a fraction or a rate
- [ane-counters] dvfs_level -1: the driver held no clock level when the file was read, which is also what an idle ANE reads; ane_timeline has the level of each job

## Roofline headroom (largest factor first)
| factor | achieved | ceiling | headroom | label | prov | src |
|---|---|---|---|---|---|---|
| 125.0x | 0.8 % | 100.0 % | 99.2% | ane busy in the ring window | modeled | `../l0/ane_timeline` |
| – | 0.0 % | 100.0 % | 100.0% | ane dispatch share of a call | modeled | `../l0/ane_timeline` |

## Bottleneck attribution
| share | value | component | label | note | src |
|---|---|---|---|---|---|
| – | 236 ring-jobs | ane | jobs at clock level 5 | median exec 198877 us; the level the driver asked for, not a measured clock | `../l0/ane_timeline` |
| – | 20 ring-jobs | ane | jobs with no clock level held | median exec 438438 us | `../l0/ane_timeline` |
| – | 54556.145 ms | ane | cumulative engine busy | counter since boot | `../l0/ane_stats` |
| – | 8200 jobs | ane | completed jobs | counter since boot | `../l0/ane_stats` |
| – | 0 flag | ane | CPU-cluster boost held | 1 = held when the file was read | `../l0/ane_stats` |

## Timeline
| track | spans | busy | wall | busy share | median | p99 | tool | src |
|---|---|---|---|---|---|---|---|---|
| ane · exec | 256 | 32656.1 ms | 4.26565e+06 ms | 0.8% | 198919 us | 438446 us | omarchy-ane | `../l0/ane_timeline` |
| ane · dispatch | 256 | 0.682411 ms | 0.682411 ms | 100% | 3.21 us | 4.17 us | omarchy-ane | `../l0/ane_timeline` |
| ane · host-gap | 255 | 4.23299e+06 ms | 4.23299e+06 ms | 100% | 18.04 us | 3.26063e+06 us | omarchy-ane | `../l0/ane_timeline` |
| ane · exec at clock level 5 | 236 | 23887.4 ms | 4.26565e+06 ms | 0.6% | 198877 us | 199651 us | omarchy-ane | `../l0/ane_timeline` |
| ane · exec with no clock level held | 20 | 8768.7 ms | 4.26565e+06 ms | 0.2% | 438438 us | 438454 us | omarchy-ane | `../l0/ane_timeline` |

prov: measured = parsed counter; modeled = derived by a stated rule. No stand-in values: a missing ceiling renders as 'no ceiling'.
