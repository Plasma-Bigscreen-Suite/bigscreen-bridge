#!/bin/sh
# Builds KDE Bigscreen UI at the commit the suite pins (plasma-bigscreen-suite versions.toml,
# [libraries.bigscreen-ui]) and installs it into the container's Qt, or below DESTDIR when that is
# set, for the status screen's tests (tests/integration/tv/Dockerfile). Test containers only: on a
# television the library comes from the distribution or the owner (bigscreen-suite doctor says how),
# never from this repository.
set -eu
commit=ef7d939b8de6485ae2a64a7bce21182cd7991df6
src=$(mktemp -d)
git clone -q https://github.com/KDE/bigscreen-ui.git "$src"
git -C "$src" checkout -q "$commit"
cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr \
    -DBUILD_TESTING=OFF > "$src/configure.log"
cmake --build "$src/build" -j4 > "$src/build.log"
cmake --install "$src/build" > "$src/install.log"
test -f "${DESTDIR:-}$(qtpaths6 --query QT_INSTALL_QML)/org/kde/bigscreen/ui/qmldir"
rm -rf "$src"
