# A Plasma Bigscreen "TV" for integration tests: Fedora's own Plasma Bigscreen packages,
# systemd as PID 1 and a lingering user `tv` whose session is a headless KWin
# (`--virtual`, software rendering) running the Bigscreen shell.
# Run privileged: docker run --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw
# neon-live.yml builds the same image from the live KDE neon archive.
# The build context is the repository: docker build -f tests/integration/tv/Dockerfile --target tv .

# `plasma`: the desktop libraries and shell, shared with the status-screen tests.
FROM fedora:45@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c AS plasma
RUN dnf -y -q install --setopt=install_weak_deps=False \
      dbus dbus-daemon kwin plasma-workspace plasma-bigscreen xorg-x11-server-Xwayland \
      mesa-dri-drivers mesa-libEGL libglvnd-gles google-noto-sans-fonts plasma-breeze breeze-icon-theme \
      qt6-qtdeclarative \
 && dnf -q clean all

# `status`: the Bridge Status key tests (bigscreen-status/tests): Qt Quick Test, KDE Bigscreen UI
# built at the suite's pinned commit, and the bridge's runtime from the TV's hashed lock, for the
# stand-in bridge and the test against the real one (its source is mounted): on the TV's Python 3.12,
# and on Fedora's own python3 (3.15) with -e BRIDGE_PYTHON=/opt/bridge-fedora/bin/python:
#   docker build -f tests/integration/tv/Dockerfile --target status -t bigscreen-status-test .
#   docker run --rm -v "$PWD/bigscreen-status:/status:ro" \
#       -v "$PWD/bigscreen-bridge/src:/bridge-src:ro" bigscreen-status-test
# The library is built in a stage of its own, so that the image does without the compiler, on the
# same `qt-tests` layer, so that both have the same Qt when CI loads that layer from its cache.
FROM plasma AS qt-tests
RUN dnf -y -q install --setopt=install_weak_deps=False \
      qt6-qtdeclarative-devel dbus-daemon python3 python3.12 \
 && dnf -q clean all

FROM qt-tests AS bigscreen-ui
COPY bigscreen-status/tests/build-bigscreen-ui.sh /tmp/build-bigscreen-ui.sh
RUN dnf -y -q install --setopt=install_weak_deps=False \
      qt6-qtbase-devel cmake gcc-c++ git gettext extra-cmake-modules kf6-kirigami-devel kf6-ki18n-devel \
      kf6-kcolorscheme-devel kf6-kcoreaddons-devel kf6-kconfig-devel \
 && dnf -q clean all \
 && DESTDIR=/built sh /tmp/build-bigscreen-ui.sh

FROM qt-tests AS status
COPY requirements-tv.txt /tmp/requirements-tv.txt
RUN python3.12 -m venv /opt/bridge \
 && /opt/bridge/bin/pip install --quiet --require-hashes --only-binary :all: -r /tmp/requirements-tv.txt \
 && /usr/bin/python3 -m venv /opt/bridge-fedora \
 && /opt/bridge-fedora/bin/pip install --quiet --require-hashes --only-binary :all: -r /tmp/requirements-tv.txt \
 && useradd -m tester
COPY --from=bigscreen-ui /built/usr /usr
ENV BRIDGE_PYTHON=/opt/bridge/bin/python BRIDGE_SRC=/bridge-src PATH=/opt/bridge/bin:$PATH
USER tester
CMD ["sh", "/status/tests/run.sh"]

# `tv`: systemd, audio, Flatpak, and what install.sh needs. `python3` is Python 3.12, the
# television's, for everything that looks it up on PATH (install.sh builds the bridge's venv
# with it); Fedora's own tools name /usr/bin/python3.
FROM plasma AS tv
RUN dnf -y -q install --setopt=install_weak_deps=False \
      systemd systemd-pam authselect pipewire pipewire-pulseaudio wireplumber flatpak bubblewrap \
      xdg-desktop-portal xdg-desktop-portal-kde python3.12 jq curl tar \
 && dnf -q clean all \
 && ln -s /usr/bin/python3.12 /usr/local/bin/python3 \
 && systemctl mask getty@tty1.service
# The container's PAM files are bare; an installed Fedora has authselect's `local` profile, whose
# pam_systemd gives the user's systemd its XDG_RUNTIME_DIR.
RUN authselect select local --force && grep -q pam_systemd /etc/pam.d/system-auth
RUN useradd -m -u 1000 -s /bin/bash tv \
 && (getent group render >/dev/null || groupadd -r render) && usermod -aG video,render tv \
 && mkdir -p /var/lib/systemd/linger && touch /var/lib/systemd/linger/tv
COPY tests/integration/tv/session.sh /usr/local/bin/tv-session
COPY tests/integration/tv/tv-session.service /etc/systemd/user/tv-session.service
RUN chmod 755 /usr/local/bin/tv-session && systemctl --global enable tv-session.service
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
