#!/usr/bin/env bash
#
# Break: allow every request token to look current, even after a newer request has started.
#
# Without the LatestRequest token check, an out-of-order response from an earlier read (for
# example rapid piece A -> B -> A navigation) can resolve after the newer request and overwrite
# the active view with stale data.
#
# The unit test that must catch it is in `requestGuard.test.ts`:
#
#   backend/tools/falsify.sh backend/tools/falsifications/allow_stale_request_guard.sh \
#     "cd frontend && npm test" \
#     --expect "rapid A -> B -> A supersession leaves only the newest token current"
# CHECK: cd frontend && npm test
# EXPECT: rapid A -> B -> A supersession leaves only the newest token current
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/frontend/src/lib/requestGuard.ts"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = """  isCurrent(token: number): boolean {
    return token === this.latest;
  }"""
assert text.count(needle) == 1, "isCurrent(token: number): boolean is not where this script expects it"
path.write_text(
    text.replace(
        needle,
        """  isCurrent(token: number): boolean {
    void token;
    return true;
  }""",
        1,
    )
)
PY
