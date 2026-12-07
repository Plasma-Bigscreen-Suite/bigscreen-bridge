#!/bin/sh
# Run the Bridge Status key tests, each file on its own private session bus:
#   tst_live.qml, tst_live_back.qml, tst_update.qml  against the stand-in bridge (fake_status.py)
#   tst_nostatus.qml                 against a stand-in without the Status interface
#   tst_absent.qml                   with no bridge at all
#   tst_fixtures.qml                 fixture mode (no bus needed)
# A file passes only if every one of its test functions ran and passed.
# Needs qmltestrunner, Plasma's QML modules and python3-dbus-next (see Dockerfile).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
export QT_QPA_PLATFORM=offscreen QML_XHR_ALLOW_FILE_READ=1 QT_QUICK_BACKEND=software
# Run outside the container too, on a desktop or the television: a throwaway home and XDG
# directories, no display, and each file's own bus from dbus-run-session.
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
for name in home config data cache state runtime; do mkdir -m 700 "$sandbox/$name"; done
export HOME="$sandbox/home" XDG_CONFIG_HOME="$sandbox/config" XDG_DATA_HOME="$sandbox/data" \
       XDG_CACHE_HOME="$sandbox/cache" XDG_STATE_HOME="$sandbox/state" XDG_RUNTIME_DIR="$sandbox/runtime"
unset WAYLAND_DISPLAY DISPLAY DBUS_SESSION_BUS_ADDRESS
calls=/tmp/bigscreen-status-calls
mkdir -p /tmp/bigscreen-status-shots   # tst_update.qml saves a picture of each Update state here
runner=$(command -v qmltestrunner6 || command -v qmltestrunner || echo /usr/lib/qt6/bin/qmltestrunner)
status=0

run() { # test file, stand-in mode: live | no-status | none
    file=$1 mode=$2
    : > "$calls"
    rm -f "$calls.ready"
    expected=$(( $(grep -c 'function test_' "$here/$file") + 2 ))   # plus initTestCase/cleanupTestCase
    log=$(mktemp)
    # The stand-in writes nothing to our output (or the capture would wait for it) and is
    # stopped with the bus; each file gets at most three minutes.
    # shellcheck disable=SC2016 # the inner script gets its values as arguments
    dbus-run-session -- sh -c '
        here=$1 file=$2 mode=$3 calls=$4 runner=$5
        if [ "$mode" != none ]; then
            flag=; [ "$mode" = no-status ] && flag=--no-status
            python3 "$here/fake_status.py" --fixture "$here/../fixtures/healthy.json" --calls "$calls" $flag \
                > /tmp/fake_status.log 2>&1 &
            fake=$!
            i=0; until [ -e "$calls.ready" ]; do
                i=$((i + 1)); [ $i -lt 100 ] || { cat /tmp/fake_status.log; exit 3; }; sleep 0.1
            done
        fi
        timeout 180 "$runner" -input "$here/$file"
        code=$?
        [ -z "${fake:-}" ] || kill "$fake" 2>/dev/null
        exit $code
    ' sh "$here" "$file" "$mode" "$calls" "$runner" > "$log" 2>&1 || true
    out=$(cat "$log")
    rm -f "$log"
    echo "$out" | grep -E '^(PASS|FAIL|SKIP|XFAIL|QWARN|Totals)|^   ' || true
    passed=$(echo "$out" | sed -n 's/^Totals: \([0-9]*\) passed, \([0-9]*\) failed.*/\1 \2/p' | tail -n 1)
    if [ "${passed% *}" = "$expected" ] && [ "${passed#* }" = 0 ]; then
        echo "ok   $file ($expected)"
    else
        echo "FAIL $file: expected $expected passed, got '${passed:-no totals}'"
        echo "$out" | tail -n 40
        status=1
    fi
}

run tst_live.qml live
run tst_live_back.qml live
run tst_update.qml live
run tst_nostatus.qml no-status
run tst_absent.qml none
run tst_fixtures.qml none
exit "$status"
