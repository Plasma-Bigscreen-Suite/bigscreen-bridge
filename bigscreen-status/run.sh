#!/bin/sh
# Start the Bridge status screen inside the Plasma session as its own user unit.
# One instance: starting it again replaces the running one (and brings it to the front).
#   run.sh                         live, from org.bigscreen.Bridge.Status
#   run.sh 2:sources               live, starting on card 2 with its data sources open
#   run.sh --fixtures [scenario[:card[:sources]]]   fixture mode
#   ... --shot FILE                  draw the screen to FILE and quit (see main.qml)
here="$(dirname "$(readlink -f "$0")")"
# Qt's QML runner is qml6 or qml-qt6; where neither is on PATH, Qt says where its programs are.
runner=
for name in qml6 qml-qt6; do
    if command -v "$name" >/dev/null 2>&1; then runner=$name; break; fi
done
for name in qtpaths6 qtpaths-qt6; do
    [ -z "$runner" ] || break
    folder=$("$name" --query QT_INSTALL_BINS 2>/dev/null) || continue
    if [ -x "$folder/qml" ]; then runner="$folder/qml"; fi
done
[ -n "$runner" ] || { echo "Bridge Status needs Qt's QML runner (qml6 or qml-qt6), which is not installed" >&2; exit 1; }
systemctl --user stop bigscreen-status 2>/dev/null
systemctl --user reset-failed bigscreen-status 2>/dev/null
# The page needs KDE Bigscreen UI. A build installed with Qt needs nothing; the suite's private
# build (bigscreen-suite doctor explains it) goes first on QML_IMPORT_PATH when there is one.
imports=${QML_IMPORT_PATH:-}
prefix="${XDG_DATA_HOME:-$HOME/.local/share}/bigscreen-suite/bigscreen-ui"
for qml in "$prefix"/lib*/*/qml "$prefix"/lib*/qml; do
    if [ -f "$qml/org/kde/bigscreen/ui/qmldir" ]; then
        case ":$imports:" in *":$qml:"*) ;; *) imports="$qml${imports:+:$imports}" ;; esac
        break
    fi
done
# Fixture mode reads JSON with XMLHttpRequest, which needs file reads enabled.
exec systemd-run --user --quiet --collect --unit=bigscreen-status --description="Bridge status screen" \
    --setenv=QML_XHR_ALLOW_FILE_READ=1 ${imports:+"--setenv=QML_IMPORT_PATH=$imports"} \
    "$runner" "$here/main.qml" -- "$@"
