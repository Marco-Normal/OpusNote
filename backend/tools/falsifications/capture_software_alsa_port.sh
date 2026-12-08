#!/usr/bin/env bash
#
# Break: stop filtering out user-space/software ALSA ports in port_matches.
#
# CHECK: backend/.venv/bin/pytest -q backend/tests/test_midi_capture.py
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/backend/app/practice/midi_capture.py"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = "    return not looks_software(name)"
assert needle in text, "looks_software guard is not where this script expects it"
path.write_text(text.replace(needle, "    return True", 1))
PY
