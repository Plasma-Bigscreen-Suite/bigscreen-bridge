#!/bin/sh
# Checks a release's assets in dist/, as scripts/release-assets.sh VERSION leaves them: the three files
# televisions download and no other, the checksums install.sh compares, and the version in the archive.
# Usage: sh scripts/check-release-assets.sh VERSION
set -eu
version=${1:?usage: check-release-assets.sh VERSION}
name="bigscreen-bridge-$version"
fail() { echo "$*" >&2; exit 1; }
cd dist
LC_ALL=C
export LC_ALL
set -- *
[ "$*" = "SHA256SUMS $name.tar.gz install.sh" ] || fail "dist/ holds: $*"
listed=$(cut -c 67- SHA256SUMS | paste -s -d ' ' -)
[ "$listed" = "$name.tar.gz install.sh" ] || fail "SHA256SUMS lists: $listed"
sha256sum --check --strict SHA256SUMS
tar -xzOf "$name.tar.gz" "$name/pyproject.toml" | grep -Fx "version = \"$version\"" \
    || fail "the archive's pyproject.toml is not version $version"
