#!/usr/bin/env bash
#
# Break: replace `effective_sitting_note_count_sql` with the per-note `NOT EXISTS`
# subquery over `segments` (`non_ignored_note_sql('e')`), restoring the
# O(notes * segments_per_sitting) SQLite regression from commit 8ecdc9b.
#
# Every functional equivalence test still passes because the returned note counts
# are identical; only the VM-instruction scaling test catches that the work now
# multiplies every note by every segment on the sitting.
#
# The test that must catch it is
# test_summary_and_sittings_note_counts_do_not_scan_segments_per_note.
#
#   backend/tools/falsify.sh backend/tools/falsifications/check_ignored_segments_per_note.sh
# CHECK: cd backend && .venv/bin/python -m pytest -q tests/test_practice_store.py
# EXPECT: test_summary_and_sittings_note_counts_do_not_scan_segments_per_note
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/backend/app/practice/store_core.py"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = """    return (
        f"MAX(0, (SELECT COUNT(*) FROM note_events e WHERE e.sitting_id = {alias}.id)"
        f" - COALESCE((SELECT SUM((SELECT COUNT(*) FROM note_events e"
        f" WHERE e.sitting_id = _ig_n.sitting_id"
        f" AND e.onset_ms BETWEEN _ig_n.start_ms AND _ig_n.end_ms))"
        f" FROM segments _ig_n WHERE _ig_n.sitting_id = {alias}.id"
        f" AND _ig_n.disposition = 'ignored'), 0))"
    )"""
assert needle in text, "effective_sitting_note_count_sql is not where this script expects it"
broken = "    return f\"(SELECT COUNT(*) FROM note_events e WHERE e.sitting_id = {alias}.id AND {non_ignored_note_sql('e')})\""
path.write_text(text.replace(needle, broken, 1))
PY
