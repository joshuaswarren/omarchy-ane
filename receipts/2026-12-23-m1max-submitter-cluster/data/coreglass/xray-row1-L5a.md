# Coreglass x-ray: xray

Tools: omarchy-ane:ring-timeline, driver-stats:ane-counters

## Compiler pressure / caveats
- [ane-counters] single snapshot: a busy fraction needs a second dump and the wall time between captures — `coreglass xray --diff` two captures gives the raw since-boot deltas (e.g. delta ms and delta jobs), not a fraction or a rate

## Roofline headroom (largest factor first)
| factor | achieved | ceiling | headroom | label | prov | src |
|---|---|---|---|---|---|---|
| 500.0x | 0.2 % | 100.0 % | 99.8% | ane busy in the ring window | modeled | `../l5a/ane_timeline` |
| – | 0.0 % | 100.0 % | 100.0% | ane dispatch share of a call | modeled | `../l5a/ane_timeline` |

## Bottleneck attribution
| share | value | component | label | note | src |
|---|---|---|---|---|---|
| – | 256 ring-jobs | ane | jobs at clock level 5 | median exec 53.54 us; the level the driver asked for, not a measured clock | `../l5a/ane_timeline` |
| – | 29864.948 ms | ane | cumulative engine busy | counter since boot | `../l5a/ane_stats` |
| – | 8100 jobs | ane | completed jobs | counter since boot | `../l5a/ane_stats` |
| – | 5 level | ane | clock level held | the level the driver asked for when the file was read, not a measured clock; ane_timeline has the level of each job | `../l5a/ane_stats` |
| – | 0 flag | ane | CPU-cluster boost held | 1 = held when the file was read | `../l5a/ane_stats` |

## Timeline
| track | spans | busy | wall | busy share | median | p99 | tool | src |
|---|---|---|---|---|---|---|---|---|
| ane · exec | 256 | 7969.66 ms | 4.22406e+06 ms | 0.2% | 53.54 us | 199069 us | omarchy-ane | `../l5a/ane_timeline` |
| ane · dispatch | 256 | 0.806036 ms | 0.806036 ms | 100% | 3.25 us | 4.17 us | omarchy-ane | `../l5a/ane_timeline` |
| ane · host-gap | 255 | 4.21609e+06 ms | 4.21609e+06 ms | 100% | 17.58 us | 150.79 us | omarchy-ane | `../l5a/ane_timeline` |

prov: measured = parsed counter; modeled = derived by a stated rule. No stand-in values: a missing ceiling renders as 'no ceiling'.
