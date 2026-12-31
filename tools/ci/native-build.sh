#!/bin/bash
# Host-only build and staged ABI checks. Run from the root of a clean tree.
set -euo pipefail
make all
cd tools
make ane-staged-ab test_ane_staged_pipeline test_ane_h18res test_libane_v3
./test_libane_v3 ../fixtures/h15-hwx/add/model.hwx ../fixtures/h15-hwx/add/load/base
