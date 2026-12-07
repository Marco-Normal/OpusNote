#!/usr/bin/env bash
#
# Break: drop the `Cache-Control` headers from `_CachedStaticFiles.get_response`
# so hashed SPA assets and `index.html` are served without browser caching policy.
#
# Without `Cache-Control`, the SPA still loads and executes identically, so only
# tests inspecting the response headers catch the regression.
#
# The tests that must catch it are
# test_root_and_index_serve_no_cache and test_hashed_asset_serves_immutable_and_gzip.
#
#   backend/tools/falsify.sh backend/tools/falsifications/drop_static_asset_cache_control.sh
# CHECK: cd backend && .venv/bin/python -m pytest -q tests/test_static_caching.py
# EXPECT: test_hashed_asset_serves_immutable_and_gzip
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/backend/app/main.py"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = """    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code < 400:"""
assert needle in text, "the _CachedStaticFiles header guard is not where this script expects it"
path.write_text(
    text.replace(
        needle,
        """    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if False:""",
        1,
    )
)
PY
