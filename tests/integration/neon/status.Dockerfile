# bigscreen-status/tests/Dockerfile on KDE neon, for .github/workflows/neon-live.yml only: its base
# is the `plasma` stage of the Dockerfile next to this one. The context is bigscreen-status/tests.
ARG BASE=bigscreen-plasma
FROM ${BASE}
ARG DEBIAN_FRONTEND=noninteractive
COPY build-bigscreen-ui.sh /tmp/build-bigscreen-ui.sh
COPY --from=repo requirements-tv.txt /tmp/requirements-tv.txt
RUN apt-get update && apt-get install -y --no-install-recommends \
      qt6-declarative-dev qml6-module-qttest python3 python3-dbus-next python3-venv dbus \
      cmake g++ git gettext kf6-extra-cmake-modules qt6-base-dev kf6-kirigami-dev kf6-ki18n-dev \
      kf6-kcolorscheme-dev kf6-kcoreaddons-dev kf6-kconfig-dev \
 && sh /tmp/build-bigscreen-ui.sh && rm /tmp/build-bigscreen-ui.sh \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/bridge \
 && /opt/bridge/bin/pip install --quiet --require-hashes --only-binary :all: -r /tmp/requirements-tv.txt
ENV BRIDGE_PYTHON=/opt/bridge/bin/python BRIDGE_SRC=/bridge-src
RUN useradd -m tester
USER tester
CMD ["sh", "/status/tests/run.sh"]
