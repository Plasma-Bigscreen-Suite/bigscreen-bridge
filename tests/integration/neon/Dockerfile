# The television's own distribution, for .github/workflows/neon-live.yml only: the TV image of
# tests/integration/tv/Dockerfile built from the live KDE neon archive on Ubuntu 24.04. Never used
# by a required check or a release (`forbid-hosts` in ci.yml): that archive can be down.
# The build context is the repository: docker build -f tests/integration/neon/Dockerfile --target tv .
# Run privileged: docker run --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw

# `plasma`: the KDE neon desktop libraries and shell, shared with the status-screen tests.
FROM ubuntu:24.04 AS plasma
ARG DEBIAN_FRONTEND=noninteractive
# The neon archive is often slow from runners: retry downloads rather than fail the build.
RUN echo 'Acquire::Retries "5"; Acquire::http::Timeout "60";' > /etc/apt/apt.conf.d/80retries \
 && apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && curl -fsSL --retry 5 --retry-all-errors --connect-timeout 30 -o /tmp/neon.key https://archive.neon.kde.org/public.key \
 && gpg --dearmor -o /usr/share/keyrings/neon.gpg /tmp/neon.key && rm /tmp/neon.key \
 && echo "deb [signed-by=/usr/share/keyrings/neon.gpg] http://archive.neon.kde.org/user noble main" \
      > /etc/apt/sources.list.d/neon.list \
 && apt-get update && apt-get install -y --no-install-recommends \
      dbus dbus-user-session kwin-wayland plasma-workspace plasma-bigscreen xwayland \
      libgl1-mesa-dri libegl-mesa0 fonts-noto-core breeze breeze-icon-theme qml6-module-qtquick-controls \
 && rm -rf /var/lib/apt/lists/*

# `status`: the Bridge Status key tests, as in tests/integration/tv/Dockerfile.
FROM plasma AS status
ARG DEBIAN_FRONTEND=noninteractive
COPY bigscreen-status/tests/build-bigscreen-ui.sh /tmp/build-bigscreen-ui.sh
COPY requirements-tv.txt /tmp/requirements-tv.txt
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

# `tv`: systemd, audio, Flatpak, and what install.sh needs.
FROM plasma AS tv
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      systemd systemd-sysv pipewire pipewire-pulse wireplumber flatpak bubblewrap \
      xdg-desktop-portal xdg-desktop-portal-kde python3 python3-venv jq \
 && rm -rf /var/lib/apt/lists/* \
 && systemctl mask getty@tty1.service systemd-networkd-wait-online.service
RUN userdel -r ubuntu 2>/dev/null; useradd -m -u 1000 -s /bin/bash tv \
 && (getent group render >/dev/null || groupadd -r render) && usermod -aG video,render tv \
 && mkdir -p /var/lib/systemd/linger && touch /var/lib/systemd/linger/tv
COPY tests/integration/tv/session.sh /usr/local/bin/tv-session
COPY tests/integration/tv/tv-session.service /etc/systemd/user/tv-session.service
RUN chmod 755 /usr/local/bin/tv-session && systemctl --global enable tv-session.service
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
