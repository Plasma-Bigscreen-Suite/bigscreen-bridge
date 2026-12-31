#!/bin/sh
# scripts/install-tv.sh against a throwaway HOME: no systemd, no network, no pip.
# Run from the repository root: sh tests/test_install.sh
set -eu
repo=$(pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
real_python=$(command -v python3)
export HOME="$work/home" LOG="$work/calls.log"
mkdir -p "$HOME" "$work/bin"
: > "$LOG"

# Stubs on PATH. python3 only fakes `-m venv` (unless REAL_VENV is set); everything else is the
# real one. The fake pip logs its arguments and directory, and fails when they contain $FAIL_PIP.
cat > "$work/bin/python3" <<EOF
#!/bin/sh
if [ -z "\$REAL_VENV" ] && [ "\$1" = -m ] && [ "\$2" = venv ]; then
    mkdir -p "\$3/bin"
    printf '#!/bin/sh\necho "pip \$* [\$(pwd)]" >> "$LOG"\ncase "\$*" in *"\$FAIL_PIP"*) [ -z "\$FAIL_PIP" ] || exit 1 ;; esac\n' > "\$3/bin/pip"
    printf '#!/bin/sh\nPYTHONPATH="$repo/bigscreen-bridge/src" exec "$real_python" "\$@"\n' > "\$3/bin/python"
    chmod +x "\$3/bin/pip" "\$3/bin/python"
    exit 0
fi
exec "$real_python" "\$@"
EOF
printf '#!/bin/sh\necho "systemctl $*" >> "%s"\n' "$LOG" > "$work/bin/systemctl"
printf '#!/bin/sh\nexit 0\n' > "$work/bin/update-desktop-database"
# Qt's QML folder is $STUB_QT_QML; KDE Bigscreen UI is found only where a test puts it.
cat > "$work/bin/qtpaths6" <<'EOF'
#!/bin/sh
[ -z "$STUB_QT_QML" ] || echo "$STUB_QT_QML"
EOF
unset QML_IMPORT_PATH XDG_DATA_HOME STUB_QT_QML
chmod +x "$work/bin/"*
export PATH="$work/bin:$PATH"

fail() { echo "FAIL: $*"; exit 1; }
sum_of() { "$real_python" -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$1"; }
share="$HOME/.local/share/bigscreen-bridge"
config="$HOME/.config/bigscreen-bridge/config.json"
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)

# An existing install from before releases: a real venv directory and a config.
mkdir -p "$share/venv/bin" "$(dirname "$config")"
echo old > "$share/venv/marker"
echo '{"device_id": "kept", "token": "kept-token", "port": 8765}' > "$config"
echo '{"clients": []}' > "$(dirname "$config")/clients.json"

sh scripts/install-tv.sh > "$work/out.log" 2>&1 || { cat "$work/out.log"; fail "install-tv.sh exited non-zero"; }

linked() { readlink "$share/venv"; }
[ -L "$share/venv" ] || fail "venv is not a symlink"
case "$(linked)" in "$share/venvs/$version-"*) ;; *) fail "venv points at $(linked)" ;; esac
[ "$(cat "$share/venvs/previous/marker")" = old ] || fail "the old venv was not kept as venvs/previous"
"$real_python" - "$config" <<'PY' || fail "config not merged"
import json, sys
c = json.load(open(sys.argv[1]))
assert c["device_id"] == "kept" and c["token"] == "kept-token", c
assert c["update"] == {"channel": "stable", "auto": True}, c["update"]
PY
[ -f "$(dirname "$config")/clients.json" ] || fail "clients.json lost"
[ "$(stat -c %a "$config" 2>/dev/null || stat -f %Lp "$config")" = 600 ] || fail "config is not 0600"
[ -f "$HOME/.local/share/bigscreen-status/main.qml" ] && [ -f "$HOME/.local/share/bigscreen-status/App.qml" ] \
    || fail "status screen not installed"
for words in "KDE Bigscreen UI (org.kde.bigscreen.ui) is not installed" "The bridge itself keeps working" \
             "run: bigscreen-suite doctor"; do
    grep -q "$words" "$work/out.log" || { cat "$work/out.log"; fail "no warning that the status screen lacks KDE Bigscreen UI"; }
done
desktop="$HOME/.local/share/applications/bigscreen-status.desktop"
grep -q "$HOME/.local/share/bigscreen-status" "$desktop" || fail "status launcher not written"
! grep -q @DIR@ "$desktop" || fail "@DIR@ left in the launcher"
[ -f "$HOME/.config/systemd/user/bigscreen-bridge-update.timer" ] || fail "timer not installed"
grep -q "enable --now bigscreen-bridge-update.timer" "$LOG" || fail "timer not enabled"
grep -q "restart bigscreen-bridge.service" "$LOG" || fail "bridge not restarted"
# Only the hashed runtime lock, then the bridge itself without dependencies or an index.
grep -Fqx "pip install --quiet --require-hashes --only-binary :all: -r requirements-tv.txt [$repo]" "$LOG" \
    || fail "the runtime lock was not installed with hashes: $(grep '^pip ' "$LOG")"
grep -Fqx "pip install --quiet --no-deps --no-index --no-build-isolation . [$repo]" "$LOG" \
    || fail "the bridge was not installed on its own: $(grep '^pip ' "$LOG")"
[ "$(grep -c '^pip ' "$LOG")" = 2 ] || fail "pip ran other installs: $(grep '^pip ' "$LOG")"
[ "$(readlink "$HOME/.local/bin/bigscreen-bridge")" = "$share/venv/bin/bigscreen-bridge" ] \
    || fail "bigscreen-bridge is not linked into ~/.local/bin through the venv link"

# Following pre-releases, without automatic updates: settings change, timer goes.
: > "$LOG"
BIGSCREEN_UPDATE_CHANNEL=prerelease BIGSCREEN_AUTO_UPDATE=0 sh scripts/install-tv.sh > "$work/out.log" 2>&1 \
    || { cat "$work/out.log"; fail "second install exited non-zero"; }
"$real_python" -c "import json,sys; u=json.load(open(sys.argv[1]))['update']; assert u == {'channel': 'prerelease', 'auto': False}, u" "$config" \
    || fail "flags not written"
grep -q "disable --now bigscreen-bridge-update.timer" "$LOG" || fail "timer not disabled"

# Pruning keeps the new venv and the one that was linked before it, even when another
# venv is newer (a release that failed and was rolled back from).
before=$(linked)
sleep 1; mkdir -p "$share/venvs/0.0.1"; sleep 1; mkdir -p "$share/venvs/9.0.0-failed"
sh scripts/install-tv.sh > "$work/out.log" 2>&1 || { cat "$work/out.log"; fail "third install exited non-zero"; }
count=$(find "$share/venvs" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ')
[ "$count" = 2 ] || fail "$count venvs kept, expected 2: $(ls "$share/venvs")"
[ -d "$before" ] || fail "the previously linked venv was pruned"
if [ ! -d "$(linked)" ] || [ "$(linked)" = "$before" ]; then fail "no new venv linked"; fi

# A command of someone else's in ~/.local/bin is left alone.
rm "$HOME/.local/bin/bigscreen-bridge"
echo '#!/bin/sh' > "$HOME/.local/bin/bigscreen-bridge"
sh scripts/install-tv.sh > "$work/out.log" 2>&1 || { cat "$work/out.log"; fail "install with a foreign command exited non-zero"; }
[ ! -L "$HOME/.local/bin/bigscreen-bridge" ] && [ "$(cat "$HOME/.local/bin/bigscreen-bridge")" = '#!/bin/sh' ] \
    || fail "a foreign bigscreen-bridge command was replaced"
grep -q "is not a link; left as it is" "$work/out.log" || fail "no message about the foreign command"
rm "$HOME/.local/bin/bigscreen-bridge"

# A re-run whose pip fails, on the lock or on the bridge, leaves the working venv linked and in place.
before=$(linked)
venv_count() { find "$share/venvs" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' '; }
for step in requirements-tv.txt --no-index; do
    if FAIL_PIP=$step sh scripts/install-tv.sh > "$work/out.log" 2>&1; then fail "a failed pip ($step) was not reported"; fi
    if [ "$(linked)" != "$before" ] || [ ! -d "$before" ]; then fail "a failed pip ($step) broke the linked venv"; fi
    [ "$(venv_count)" = 2 ] || fail "a failed pip ($step) left a venv behind"
done

# A real venv and pip, offline: a lock whose hash does not match the download installs nothing
# and the working venv stays linked. The same lock with the right hash gets past pip's hash
# check (and then stops at the bridge, whose locked setuptools is not offered offline).
wheels="$work/wheels"
tampered="$work/tampered"
mkdir -p "$wheels" "$tampered"
"$real_python" - "$wheels/tinydep-1.0-py3-none-any.whl" <<'WHEEL'
import base64, hashlib, sys, zipfile
info = "tinydep-1.0.dist-info"
files = {
    "tinydep.py": b"VALUE = 1\n",
    f"{info}/METADATA": b"Metadata-Version: 2.1\nName: tinydep\nVersion: 1.0\n",
    f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
}
digest = lambda data: base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
record = "".join(f"{name},sha256={digest(data)},{len(data)}\n" for name, data in files.items())
with zipfile.ZipFile(sys.argv[1], "w") as wheel:
    for name, data in files.items():
        wheel.writestr(name, data)
    wheel.writestr(f"{info}/RECORD", record + f"{info}/RECORD,,\n")
WHEEL
good=$(sum_of "$wheels/tinydep-1.0-py3-none-any.whl")
tar -cf - --exclude ./.git --exclude ./.venv --exclude ./.superpowers . | tar -xf - -C "$tampered"
for hash in 0000000000000000000000000000000000000000000000000000000000000000 "$good"; do
    printf 'tinydep==1.0 \\\n    --hash=sha256:%s\n' "$hash" > "$tampered/requirements-tv.txt"
    if REAL_VENV=1 PIP_NO_INDEX=1 PIP_FIND_LINKS="$wheels" PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
        sh "$tampered/scripts/install-tv.sh" > "$work/out.log" 2>&1; then
        fail "an offline install with hash $hash succeeded"
    fi
    grep -q "the bridge still runs the previous version" "$work/out.log" || { cat "$work/out.log"; fail "no rollback message"; }
    if [ "$(linked)" != "$before" ] || [ ! -d "$before" ]; then fail "a refused install broke the linked venv"; fi
    [ "$(venv_count)" = 2 ] || fail "a refused install left a venv behind"
    if [ "$hash" = "$good" ]; then
        ! grep -q "DO NOT MATCH THE HASHES" "$work/out.log" || { cat "$work/out.log"; fail "the right hash was refused"; }
    else
        grep -q "DO NOT MATCH THE HASHES" "$work/out.log" || { cat "$work/out.log"; fail "a wrong hash was not refused"; }
    fi
done
"$real_python" -c "import json,sys; u=json.load(open(sys.argv[1]))['update']; assert u == {'channel': 'prerelease', 'auto': False}, u" "$config" \
    || fail "a plain re-run changed the update settings"

# KDE Bigscreen UI installed with Qt, in the suite's private build, or on QML_IMPORT_PATH: no
# warning. Missing or not, the bridge is installed and started.
module() { mkdir -p "$1/org/kde/bigscreen/ui" && echo "module org.kde.bigscreen.ui" > "$1/org/kde/bigscreen/ui/qmldir"; }
module "$work/qt-qml"
module "$work/elsewhere"
for where in "STUB_QT_QML=$work/qt-qml" "QML_IMPORT_PATH=/nothing:$work/elsewhere" private; do
    : > "$LOG"
    if [ "$where" = private ]; then
        module "$HOME/.local/share/bigscreen-suite/bigscreen-ui/lib/x86_64-linux-gnu/qml"
        set --
    else
        set -- "$where"
    fi
    env "$@" sh scripts/install-tv.sh > "$work/out.log" 2>&1 || { cat "$work/out.log"; fail "install ($where) exited non-zero"; }
    ! grep -q "Bigscreen UI" "$work/out.log" || { cat "$work/out.log"; fail "warned although KDE Bigscreen UI is there ($where)"; }
    grep -q "restart bigscreen-bridge.service" "$LOG" || fail "bridge not restarted ($where)"
done

# The installed screen's run.sh hands the private build to its systemd-run unit, which does not
# inherit the script's environment, and passes nothing when there is no private build.
cat > "$work/bin/systemd-run" <<'EOF'
#!/bin/sh
for a in "$@"; do echo "systemd-run-arg $a" >> "$LOG"; done
EOF
chmod +x "$work/bin/systemd-run"
# No QML runner of the machine's own: only tools this test puts there, and what the scripts need.
mkdir "$work/tools"
for tool in sh dirname readlink systemctl systemd-run; do ln -s "$(command -v "$tool")" "$work/tools/$tool"; done
status_screen() { PATH="$work/runner:$work/tools" sh "$HOME/.local/share/bigscreen-status/run.sh" "$@"; }
runner() { # NAME...: the only QML runners there are
    rm -rf "$work/runner"; mkdir "$work/runner"
    for name in "$@"; do printf '#!/bin/sh\n' > "$work/runner/$name"; chmod +x "$work/runner/$name"; done
}
runner qml6
private="$HOME/.local/share/bigscreen-suite/bigscreen-ui/lib/x86_64-linux-gnu/qml"
: > "$LOG"
status_screen --fixtures healthy
grep -qx "systemd-run-arg --setenv=QML_IMPORT_PATH=$private" "$LOG" || { cat "$LOG"; fail "run.sh did not pass the private build"; }
grep -qx "systemd-run-arg --setenv=QML_XHR_ALLOW_FILE_READ=1" "$LOG" || fail "run.sh lost the file-read switch"
grep -qx "systemd-run-arg --fixtures" "$LOG" || fail "run.sh lost its arguments"
: > "$LOG"
(export QML_IMPORT_PATH=/opt/qml; status_screen)
grep -qx "systemd-run-arg --setenv=QML_IMPORT_PATH=$private:/opt/qml" "$LOG" || { cat "$LOG"; fail "run.sh dropped QML_IMPORT_PATH"; }
rm -rf "$HOME/.local/share/bigscreen-suite"
: > "$LOG"
status_screen
! grep -q "QML_IMPORT_PATH" "$LOG" || { cat "$LOG"; fail "run.sh set QML_IMPORT_PATH without a private build"; }
grep -qx "systemd-run-arg qml6" "$LOG" || fail "run.sh did not start qml6"

# The runner is found by looking for it: qml-qt6 is its other name, and where neither is on PATH
# Qt says where its programs are.
: > "$LOG"
runner qml-qt6
status_screen --fixtures
grep -qx "systemd-run-arg qml-qt6" "$LOG" || { cat "$LOG"; fail "run.sh did not start qml-qt6"; }
: > "$LOG"
runner qtpaths-qt6
mkdir "$work/qt-bin"
printf '#!/bin/sh\n[ "$*" = "--query QT_INSTALL_BINS" ] && echo "%s"\n' "$work/qt-bin" > "$work/runner/qtpaths-qt6"
printf '#!/bin/sh\n' > "$work/qt-bin/qml"
chmod +x "$work/qt-bin/qml"
status_screen
grep -qx "systemd-run-arg $work/qt-bin/qml" "$LOG" || { cat "$LOG"; fail "run.sh did not ask Qt for its runner"; }
# Without one it says so and leaves a running screen alone.
: > "$LOG"
runner
if status_screen > "$work/out.log" 2>&1; then fail "run.sh succeeded without a QML runner"; fi
grep -q "qml6 or qml-qt6" "$work/out.log" || { cat "$work/out.log"; fail "run.sh did not name the missing runner"; }
[ ! -s "$LOG" ] || { cat "$LOG"; fail "run.sh touched the running screen without a QML runner"; }

echo "install-tv.sh: all checks passed"

# Without an override install.sh asks the repository's current home, not the old owner's redirect.
grep -qx 'repo=Plasma-Bigscreen-Suite/bigscreen-bridge' install.sh || fail "install.sh asks the wrong repository"

# install.sh against a fake release served from file:// URLs.
fake="$work/release"
mkdir -p "$fake/stage/bigscreen-bridge-9.9.9"
tar -cf - --exclude ./.git --exclude ./.venv --exclude ./.superpowers . \
    | tar -xf - -C "$fake/stage/bigscreen-bridge-9.9.9"
sed -i.bak 's/^version = ".*"$/version = "9.9.9"/' "$fake/stage/bigscreen-bridge-9.9.9/pyproject.toml"
tar -czf "$fake/bigscreen-bridge-9.9.9.tar.gz" -C "$fake/stage" bigscreen-bridge-9.9.9
echo "$(sum_of "$fake/bigscreen-bridge-9.9.9.tar.gz")  bigscreen-bridge-9.9.9.tar.gz" > "$fake/SHA256SUMS"
cat > "$fake/latest" <<EOF
{"tag_name": "v9.9.9", "draft": false, "prerelease": false, "assets": [
 {"name": "bigscreen-bridge-9.9.9.tar.gz", "browser_download_url": "file://$fake/bigscreen-bridge-9.9.9.tar.gz"},
 {"name": "SHA256SUMS", "browser_download_url": "file://$fake/SHA256SUMS"}]}
EOF
# The checksum needs no program of its own: neither name of the usual ones works here.
for tool in sha256sum shasum; do printf '#!/bin/sh\nexit 127\n' > "$work/bin/$tool"; chmod +x "$work/bin/$tool"; done
# Read from standard input, as `curl ... | sh` does, in a folder whose files are named like the
# modules it uses (a downloads folder, say): Python must not run those.
mkdir "$work/planted"
for module in hashlib json os; do echo "open('$work/planted-ran', 'a').write('$module ')" > "$work/planted/$module.py"; done
(cd "$work/planted" && BIGSCREEN_RELEASES_API="file://$fake" sh < "$repo/install.sh") > "$work/out.log" 2>&1 || { cat "$work/out.log"; fail "install.sh exited non-zero"; }
[ ! -e "$work/planted-ran" ] || fail "install.sh ran a module of the working directory: $(cat "$work/planted-ran")"
case "$(linked)" in "$share/venvs/9.9.9-"*) ;; *) fail "install.sh did not install 9.9.9" ;; esac
grep -Fq -- "--require-hashes --only-binary :all: -r requirements-tv.txt [$share/releases/9.9.9]" "$LOG" \
    || fail "the release was not installed from its own lock: $(grep '^pip ' "$LOG")"
[ -f "$share/releases/9.9.9/scripts/install-tv.sh" ] || fail "release not unpacked"
"$real_python" -c "import json,sys; c=json.load(open(sys.argv[1])); assert c['token'] == 'kept-token' and c['update']['channel'] == 'prerelease', c" "$config" \
    || fail "install.sh changed the config"

# A tampered archive installs nothing.
echo junk >> "$fake/bigscreen-bridge-9.9.9.tar.gz"
rm -rf "$share/releases/9.9.9"
if BIGSCREEN_RELEASES_API="file://$fake" sh install.sh > "$work/out.log" 2>&1; then fail "a bad checksum was accepted"; fi
grep -q "Checksum mismatch" "$work/out.log" || fail "no checksum message"
[ ! -e "$share/releases/9.9.9" ] || fail "a bad archive was unpacked"

# So does one without a checksum, or with only another file's.
for sums in "" "$(sum_of "$fake/bigscreen-bridge-9.9.9.tar.gz")  bigscreen-bridge-9.9.9.tar.gz.old"; do
    echo "$sums" > "$fake/SHA256SUMS"
    if BIGSCREEN_RELEASES_API="file://$fake" sh install.sh > "$work/out.log" 2>&1; then fail "a missing checksum was accepted"; fi
    grep -q "Checksum mismatch" "$work/out.log" || fail "no message about the missing checksum"
    [ ! -e "$share/releases/9.9.9" ] || fail "an unchecked archive was unpacked"
done

echo "install.sh: all checks passed"
