#!/usr/bin/env bash
#
# Break: remove `self.warm()` from `JobRunner._loop()` so the worker thread no
# longer warms reference caches on startup.
#
# Skipping startup warming leaves every route functional and only shows up as a
# cold-cache stall on the first identification request unless startup warming is
# explicitly verified.
#
# The test that must catch it is
# test_loop_warms_reference_caches_on_startup.
#
#   backend/tools/falsify.sh backend/tools/falsifications/skip_startup_reference_warm.sh
# CHECK: cd backend && .venv/bin/python -m pytest -q tests/test_jobs.py
# EXPECT: test_loop_warms_reference_caches_on_startup
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/backend/app/practice/jobs.py"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = """    def _loop(self) -> None:
        self.warm()
        while not self._stop.is_set():"""
assert needle in text, "the self.warm() call in JobRunner._loop is not where this script expects it"
path.write_text(
    text.replace(
        needle,
        """    def _loop(self) -> None:
        while not self._stop.is_set():""",
        1,
    )
)
PY
