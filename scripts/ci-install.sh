#!/bin/sh
# What CI's Python 3.14 jobs install (the `install` input of the `ci` job in
# .github/workflows/ci.yml): the Home Assistant lock, the bridge, and a shallow checkout of
# ha-bigscreen-bridge for tests/integration, outside the workspace in $RUNNER_TEMP.
#
# The integration branch: the same-named branch (a stacked pair tests together), else the
# branch named in .github/ha-integration-ref, else main. BIGSCREEN_INTEGRATION is written to
# $GITHUB_ENV for the test steps.
set -eu

repository=https://github.com/Plasma-Bigscreen-Suite/ha-bigscreen-bridge.git
target="${RUNNER_TEMP:?}/ha-bigscreen-bridge"
wanted="${GITHUB_HEAD_REF:-${GITHUB_REF_NAME:-}}"
pinned=$(cat .github/ha-integration-ref 2>/dev/null || true)

ref=
for candidate in "$wanted" "$pinned" main; do
    if [ -n "$candidate" ] && git ls-remote --exit-code --heads "$repository" "$candidate" > /dev/null; then
        ref=$candidate
        break
    fi
done
[ -n "$ref" ] || { echo "No integration branch found" >&2; exit 1; }
echo "Integration branch: $ref"

rm -rf "$target"
git clone --quiet --depth 1 --branch "$ref" "$repository" "$target"
echo "BIGSCREEN_INTEGRATION=$target" >> "${GITHUB_ENV:?}"

python -m pip install -r requirements-test-ha.txt
python -m pip install --no-deps -e .
