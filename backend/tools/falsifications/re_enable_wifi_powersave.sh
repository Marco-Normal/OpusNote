#!/usr/bin/env bash
#
# Break: flip wifi.powersave from 2 (disable) to 3 (enable) in the NetworkManager
# drop-in config, re-enabling Wi-Fi power-save so LAN requests can stall again.
#
# deploy/install.test.sh must catch this on the drop-in content assertion rather than
# silently accepting an enabled power-save setting.
#
#   backend/tools/falsify.sh backend/tools/falsifications/re_enable_wifi_powersave.sh
# CHECK: bash deploy/install.test.sh
# EXPECT: FAIL disables Wi-Fi power-save (wifi.powersave = 2)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
TARGET="$ROOT/deploy/NetworkManager/conf.d/90-piano-wifi-powersave-off.conf"

python3 - "$TARGET" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
needle = "wifi.powersave = 2"
assert needle in text, "wifi.powersave = 2 is not where this script expects it"
path.write_text(text.replace(needle, "wifi.powersave = 3", 1))
PY
