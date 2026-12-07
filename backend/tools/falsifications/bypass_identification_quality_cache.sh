#!/usr/bin/env bash
#
# Break: bypass the cache lookup in `_cached_quality_eval`, forcing a full
# leave-one-out recomputation on every `identification_quality()` call.
#
# When the cache hit path is skipped, `identification_quality()` still returns the
# right numbers, so functional correctness looks intact — only the test spying on
# `identify` call counts catches that every poll is doing quadratic work again.
#
# The test that must catch it is
# test_identification_quality_second_call_uses_cache_with_zero_identify_calls.
#
#   backend/tools/falsify.sh backend/tools/falsifications/bypass_identification_quality_cache.sh
# CHECK: cd backend && .venv/bin/python -m pytest -q tests/test_autotag.py
# EXPECT: test_identification_quality_second_call_uses_cache_with_zero_identify_calls
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/backend/app/practice/autotag.py"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = """    if version >= 0:
        existing = _QUALITY_CACHE.get(db_name)
        if existing is not None and existing[0] == version and existing[1] == key:
            return existing[2]"""
assert needle in text, "the quality cache lookup is not where this script expects it"
path.write_text(
    text.replace(
        needle,
        """    if False:
        existing = _QUALITY_CACHE.get(db_name)
        if existing is not None and existing[0] == version and existing[1] == key:
            return existing[2]""",
        1,
    )
)
PY
