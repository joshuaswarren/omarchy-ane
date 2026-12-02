#!/bin/bash
# Build ane_inmem_run and run its --stage-nonce-test self-test. Requires arm64
# macOS with an Apple Neural Engine; exits 2 when skipped, propagates the
# test's exit code otherwise.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $(uname -s) != Darwin || $(uname -m) != arm64 ]]; then
    echo "stage nonce test requires arm64 macOS" >&2
    exit 2
fi
xcrun clang -O2 -Wall -fobjc-arc -mmacosx-version-min=14.0 \
    -framework Foundation -framework IOSurface \
    ane_inmem_run.m -o /tmp/ane_inmem_run_stage_nonce_test
/tmp/ane_inmem_run_stage_nonce_test --stage-nonce-test
