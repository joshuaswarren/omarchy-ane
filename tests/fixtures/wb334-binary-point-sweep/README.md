# The ANEBinaryPoint sweep, copied for the tests

`binary_point_sweep.json` is `tests/fixtures/binary_point_sweep.json` of
[joshuaswarren/mil-hwx-compiler](https://github.com/joshuaswarren/mil-hwx-compiler) (MIT, same owner), byte for
byte, as of its main `5c852be` (added there by #124, commit `db9ad10`).

sha256 `0b51b373fdc1853f714ffd91bed9de08860284c7c5d4fd909f48909fe9698d86`

It holds KernelCfg and MacCfg of 160 task descriptors: 14 programs for each of H13 to H18, compiled by the
reference compiler without the `ANEBinaryPoint` attribute and at each value it took. `null` is a word the
stream leaves out. The file's own `note`, `mil` and `source_commit` keys say the rest.

`tests/test_wb334_binary_point_sweep.py` reads it. Nothing else does. To take a newer one, copy the file,
replace the digest here and in `SHA256SUMS`, and correct the counts in that test.
