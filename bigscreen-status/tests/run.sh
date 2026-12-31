#!/bin/sh
# Run the Bridge Status key tests, each file on its own private session bus:
#   tst_live.qml, tst_live_back.qml, tst_update.qml  against the stand-in bridge (fake_status.py)
#   tst_nostatus.qml                 against a stand-in without the Status interface
#   tst_absent.qml                   with no bridge at all
#   tst_fixtures.qml                 fixture mode (no bus needed)
#   qml-missing/tst_missing_module.qml  KDE Bigscreen UI hidden by qml-shadow: the message page
#   qml-integration/tst_bridge_flow.qml  against the real bridge's interfaces (bridge_service.py)
# then the self-test (`qml6 main.qml -- --self-test`): 0 with the library, 1 without; and --shot.
# A file passes only if every one of its test functions ran and passed.
# Needs qmltestrunner, qml6, Plasma's QML modules, KDE Bigscreen UI (org.kde.bigscreen.ui:
# installed with Qt, or on QML_IMPORT_PATH, which is passed on) and, as BRIDGE_PYTHON (default:
# python3), a Python with the bridge's dependencies (see tests/integration/tv/Dockerfile).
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
# Qt 6's tools have other names and folders on every distribution: ask Qt itself where they are.
qtpaths=$(command -v qtpaths6 || command -v qtpaths-qt6 || echo qtpaths6)
qtbin=$("$qtpaths" --query QT_INSTALL_BINS 2>/dev/null || echo /usr/lib/qt6/bin)
runner=$(command -v qmltestrunner6 || command -v qmltestrunner-qt6 || command -v "$qtbin/qmltestrunner" \
    || command -v qmltestrunner || echo "$qtbin/qmltestrunner")
qml=$(command -v qml6 || command -v qml-qt6 || echo "$qtbin/qml")
# An org.kde.bigscreen.ui without types, ahead of the real one wherever that is installed.
echo "$(QT_QPA_PLATFORM=offscreen "$qml" --version 2>&1 | head -n 1); Qt's QML: $("$qtpaths" --query QT_INSTALL_QML 2>/dev/null || echo unknown)${QML_IMPORT_PATH:+; QML_IMPORT_PATH=$QML_IMPORT_PATH}"
echo "The bridge's side: $("${BRIDGE_PYTHON:-python3}" --version)"
shadow="$here/qml-shadow${QML_IMPORT_PATH:+:$QML_IMPORT_PATH}"
status=0

# with IMPORT_PATH COMMAND...: runs COMMAND with that QML_IMPORT_PATH ("" leaves it as it is).
with() {
    if [ -n "$1" ]; then imports=$1; shift; env QML_IMPORT_PATH="$imports" "$@"; else shift; "$@"; fi
}

run() { # test file, stand-in: live | no-status | none | bridge, QML_IMPORT_PATH ("" to keep it)
    file=$1 mode=$2 imports=${3:-} began=$(date +%s)
    : > "$calls"
    rm -f "$calls.ready"
    expected=$(( $(grep -c 'function test_' "$here/$file") + 2 ))   # plus initTestCase/cleanupTestCase
    log=$(mktemp)
    # The stand-in writes nothing to our output (or the capture would wait for it) and is
    # stopped with the bus; each file gets at most three minutes.
    # shellcheck disable=SC2016 # the inner script gets its values as arguments
    with "$imports" dbus-run-session -- sh -c '
        here=$1 file=$2 mode=$3 calls=$4 runner=$5 sandbox=$6
        if [ "$mode" = bridge ]; then
            PYTHONPATH="${BRIDGE_SRC:-$here/../../bigscreen-bridge/src}" "${BRIDGE_PYTHON:-python3}" \
                "$here/bridge_service.py" --state "$sandbox/bridge" --calls "$calls" > "$sandbox/bridge.log" 2>&1 &
            fake=$!
            i=0; until [ -e "$calls.ready" ]; do
                i=$((i + 1)); [ $i -lt 150 ] || { cat "$sandbox/bridge.log"; exit 3; }; sleep 0.1
            done
        elif [ "$mode" != none ]; then
            flag=; [ "$mode" = no-status ] && flag=--no-status
            "${BRIDGE_PYTHON:-python3}" "$here/fake_status.py" --fixture "$here/../fixtures/healthy.json" --calls "$calls" $flag \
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
    ' sh "$here" "$file" "$mode" "$calls" "$runner" "$sandbox" > "$log" 2>&1 || true
    out=$(cat "$log")
    rm -f "$log"
    echo "$out" | grep -E '^(PASS|FAIL|SKIP|XFAIL|QWARN|Totals)|^   ' || true
    passed=$(echo "$out" | sed -n 's/^Totals: \([0-9]*\) passed, \([0-9]*\) failed.*/\1 \2/p' | tail -n 1)
    if [ "${passed% *}" = "$expected" ] && [ "${passed#* }" = 0 ]; then
        echo "ok   $file ($expected, $(($(date +%s) - began)) s)"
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
run qml-missing/tst_missing_module.qml none "$shadow"
# The whole screen against the real bridge's interfaces: needs the bridge's dependencies in
# BRIDGE_PYTHON (default python3) and its source in BRIDGE_SRC (default ../../bigscreen-bridge/src).
run qml-integration/tst_bridge_flow.qml bridge

# The self-test: 0 when the page loads, 1 when it does not. Live mode, but no bridge is read.
selftest() { # expected status, what, QML_IMPORT_PATH
    set +e
    with "$3" timeout 60 dbus-run-session -- "$qml" "$here/../main.qml" -- --self-test > "$sandbox/selftest.log" 2>&1
    code=$?
    set -e
    if [ "$code" -eq "$1" ]; then echo "ok   self-test $2 exits $1"; else
        echo "FAIL self-test $2 exits $code, expected $1"; cat "$sandbox/selftest.log"; status=1; fi
}
selftest 0 "with the library" ""
selftest 1 "without the library" "$shadow"

# --shot: a picture of the screen, at the window's size, and the screen quits by itself.
rm -f "$sandbox/shot.png"
timeout 60 dbus-run-session -- "$qml" "$here/../main.qml" -- --fixtures healthy --shot "$sandbox/shot.png" \
    > "$sandbox/shot.log" 2>&1 || true
if [ "$(head -c 8 "$sandbox/shot.png" 2>/dev/null | od -An -c | tr -d ' ')" = '211PNG\r\n032\n' ] \
    && [ "$(od -An -tu1 -j16 -N8 "$sandbox/shot.png" | tr -s ' ')" = " 0 0 7 128 0 0 4 56" ]; then
    echo "ok   --shot draws the screen at 1920x1080"
else
    echo "FAIL --shot: no 1920x1080 picture"; cat "$sandbox/shot.log"; status=1
fi
exit "$status"
