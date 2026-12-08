#!/usr/bin/env bash
#
# Break: stop filtering disallowed MIDI channels in MidiCaptureBuffer.handle_message.
#
# CHECK: backend/.venv/bin/pytest -q backend/tests/test_midi_capture.py
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/backend/app/practice/midi_capture.py"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = """        if self._allowed_channels is not None and channel not in self._allowed_channels:
            return
"""
assert needle in text, "allowed_channels guard is not where this script expects it"
path.write_text(text.replace(needle, "", 1))
PY
