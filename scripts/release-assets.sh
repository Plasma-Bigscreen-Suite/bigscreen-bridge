#!/bin/sh
# Builds a release's assets into dist/: the source archive with VERSION stamped into its
# pyproject.toml, install.sh and SHA256SUMS. .github/workflows/ci.yml runs it for a release (`build`)
# and without publishing (`release-dry-run`).
# Usage: sh scripts/release-assets.sh VERSION
set -eu
version=${1:?usage: release-assets.sh VERSION}
name="bigscreen-bridge-$version"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
python3 scripts/release_version.py stamp "$version"
mkdir -p dist
git archive --prefix="$name/" -o "$stage/source.tar" HEAD
tar -xf "$stage/source.tar" -C "$stage"
cp pyproject.toml "$stage/$name/pyproject.toml"
tar -czf "dist/$name.tar.gz" -C "$stage" "$name"
cp install.sh dist/install.sh
(cd dist && sha256sum "$name.tar.gz" install.sh > SHA256SUMS && cat SHA256SUMS)
