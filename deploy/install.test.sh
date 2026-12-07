#!/usr/bin/env bash
# Cases for install.sh — verifies the NetworkManager Wi-Fi power-save drop-in,
# --check output without root, non-NetworkManager skip behaviour, and that
# NetworkManager is reloaded rather than restarted (which would drop Wi-Fi/SSH).
#
# Run: bash deploy/install.test.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
DROPIN="$HERE/NetworkManager/conf.d/90-piano-wifi-powersave-off.conf"

WORK="$ROOT/.scratch/install-test"
rm -rf "$WORK"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT

failures=0
check() {
  if [ "$2" = "$3" ]; then
    echo "  ok   $1"
  else
    echo "  FAIL $1"
    echo "       expected [$3]"
    echo "       got      [$2]"
    failures=$((failures + 1))
  fi
}

check_contains() {
  local label="$1" haystack="$2" needle="$3"
  if printf '%s\n' "$haystack" | grep -Fq "$needle"; then
    echo "  ok   $label"
  else
    echo "  FAIL $label"
    echo "       expected output to contain [$needle]"
    echo "       got:"
    printf '%s\n' "$haystack" | sed 's/^/         /'
    failures=$((failures + 1))
  fi
}

echo "NetworkManager drop-in file:"
check "drop-in file exists" "$([ -f "$DROPIN" ] && echo yes || echo no)" "yes"
check "contains [connection] section" \
  "$(grep -qx '\[connection\]' "$DROPIN" && echo yes || echo no)" "yes"
check "disables Wi-Fi power-save (wifi.powersave = 2)" \
  "$(grep -qx 'wifi\.powersave = 2' "$DROPIN" && echo yes || echo no)" "yes"

echo "install.sh static safety:"
check "never invokes restart NetworkManager" \
  "$(grep -Eq 'restart[[:space:]]+NetworkManager' "$HERE/install.sh" && echo found || echo absent)" \
  "absent"

echo "install.sh --check:"
mkdir -p "$WORK/nm-present"
check_out_present="$(NM_CONF_ROOT="$WORK/nm-present" bash "$HERE/install.sh" --check 2>&1)"
check_rc_present=$?
check "--check exits 0 without root when NetworkManager dir exists" "$check_rc_present" "0"
check_contains "--check reports NetworkManager drop-in path when present" \
  "$check_out_present" "NetworkManager : $WORK/nm-present/conf.d/90-piano-wifi-powersave-off.conf"

check_out_absent="$(NM_CONF_ROOT="$WORK/nm-absent" bash "$HERE/install.sh" --check 2>&1)"
check_rc_absent=$?
check "--check exits 0 without root when NetworkManager dir is absent" "$check_rc_absent" "0"
check_contains "--check reports NetworkManager skipped when absent" \
  "$check_out_absent" "NetworkManager : skipped ($WORK/nm-absent not found)"

check_out_default="$(bash "$HERE/install.sh" --check 2>&1)"
check_rc_default=$?
check "--check exits 0 without root under default host environment" "$check_rc_default" "0"
check_contains "--check prints NetworkManager status line by default" \
  "$check_out_default" "NetworkManager :"

# Source install.sh to exercise install_nm_dropin with stubbed PATH and temp root.
# shellcheck source=deploy/install.sh
. "$HERE/install.sh"
set +e

STUB_BIN="$WORK/bin"
STUB_LOG="$WORK/systemctl.log"
mkdir -p "$STUB_BIN"
cat >"$STUB_BIN/systemctl" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
if [ "${1:-}" = "is-active" ]; then
  [ "${STUB_NM_ACTIVE:-1}" = "1" ] && exit 0 || exit 3
fi
exit 0
EOF
chmod +x "$STUB_BIN/systemctl"

echo "install_nm_dropin on NetworkManager host (active):"
: >"$STUB_LOG"
NM_ACTIVE_DIR="$WORK/etc-nm-active"
mkdir -p "$NM_ACTIVE_DIR"
(PATH="$STUB_BIN:$PATH" STUB_LOG="$STUB_LOG" STUB_NM_ACTIVE=1 install_nm_dropin "$NM_ACTIVE_DIR")
rc=$?
installed_file="$NM_ACTIVE_DIR/conf.d/90-piano-wifi-powersave-off.conf"
check "exits 0" "$rc" "0"
check "installs drop-in file into conf.d" "$([ -f "$installed_file" ] && echo yes || echo no)" "yes"
check "installed drop-in contains wifi.powersave = 2" \
  "$(grep -qx 'wifi\.powersave = 2' "$installed_file" && echo yes || echo no)" "yes"
check "installed drop-in has mode 644" \
  "$(stat -c '%a' "$installed_file")" "644"
check "checks whether NetworkManager is active" \
  "$(grep -qx 'is-active --quiet NetworkManager' "$STUB_LOG" && echo yes || echo no)" "yes"
check "reloads NetworkManager when active" \
  "$(grep -qx 'reload NetworkManager' "$STUB_LOG" && echo yes || echo no)" "yes"
check "does not restart NetworkManager" \
  "$(grep -Eq 'restart' "$STUB_LOG" && echo yes || echo no)" "no"

echo "install_nm_dropin on NetworkManager host (inactive):"
: >"$STUB_LOG"
NM_INACTIVE_DIR="$WORK/etc-nm-inactive"
mkdir -p "$NM_INACTIVE_DIR"
(PATH="$STUB_BIN:$PATH" STUB_LOG="$STUB_LOG" STUB_NM_ACTIVE=0 install_nm_dropin "$NM_INACTIVE_DIR")
rc=$?
check "exits 0 when NetworkManager is inactive" "$rc" "0"
check "still installs drop-in file when NetworkManager is inactive" \
  "$([ -f "$NM_INACTIVE_DIR/conf.d/90-piano-wifi-powersave-off.conf" ] && echo yes || echo no)" "yes"
check "does not reload NetworkManager when inactive" \
  "$(grep -Eq 'reload' "$STUB_LOG" && echo yes || echo no)" "no"
check "does not restart NetworkManager when inactive" \
  "$(grep -Eq 'restart' "$STUB_LOG" && echo yes || echo no)" "no"

echo "install_nm_dropin on non-NetworkManager host:"
: >"$STUB_LOG"
NM_MISSING_DIR="$WORK/no-such-networkmanager"
skip_out="$(PATH="$STUB_BIN:$PATH" STUB_LOG="$STUB_LOG" install_nm_dropin "$NM_MISSING_DIR" 2>&1)"
rc=$?
check "skips cleanly with exit 0" "$rc" "0"
check "does not create missing NetworkManager directory" \
  "$([ -e "$NM_MISSING_DIR" ] && echo yes || echo no)" "no"
check "does not invoke systemctl when NetworkManager dir is absent" \
  "$([ -s "$STUB_LOG" ] && echo yes || echo no)" "no"
check_contains "prints skip message" "$skip_out" "skipping Wi-Fi power-save drop-in"

if [ "$failures" -gt 0 ]; then
  echo "install.sh: $failures case(s) failed"
  exit 1
fi
echo "install.sh: all cases pass"
