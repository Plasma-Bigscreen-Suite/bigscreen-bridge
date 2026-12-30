# The Bridge Status key tests: Plasma's QML modules from the TV image's `plasma` stage
# (Fedora), plus Qt Quick Test, KDE Bigscreen UI built at the suite's pinned commit
# (build-bigscreen-ui.sh), and the bridge's runtime from the TV's hashed lock on the TV's Python
# 3.12, for the stand-in bridge and the test against the real one (its source is mounted). Build
# the base first:
#   docker build --target plasma -t bigscreen-plasma tests/integration/tv
#   docker build --build-context repo=. -t bigscreen-status-test bigscreen-status/tests
#   docker run --rm -v "$PWD/bigscreen-status:/status:ro" \
#       -v "$PWD/bigscreen-bridge/src:/bridge-src:ro" bigscreen-status-test
ARG BASE=bigscreen-plasma
FROM ${BASE}
COPY build-bigscreen-ui.sh /tmp/build-bigscreen-ui.sh
COPY --from=repo requirements-tv.txt /tmp/requirements-tv.txt
RUN dnf -y -q install --setopt=install_weak_deps=False \
      qt6-qtdeclarative-devel qt6-qtbase-devel dbus-daemon python3.12 \
      cmake gcc-c++ git gettext extra-cmake-modules kf6-kirigami-devel kf6-ki18n-devel \
      kf6-kcolorscheme-devel kf6-kcoreaddons-devel kf6-kconfig-devel \
 && sh /tmp/build-bigscreen-ui.sh && rm /tmp/build-bigscreen-ui.sh \
 && dnf -q clean all \
 && python3.12 -m venv /opt/bridge \
 && /opt/bridge/bin/pip install --quiet --require-hashes --only-binary :all: -r /tmp/requirements-tv.txt
ENV BRIDGE_PYTHON=/opt/bridge/bin/python BRIDGE_SRC=/bridge-src PATH=/opt/bridge/bin:$PATH
RUN useradd -m tester
USER tester
CMD ["sh", "/status/tests/run.sh"]
