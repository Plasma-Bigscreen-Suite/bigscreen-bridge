# A Plasma Bigscreen "TV" for integration tests: Fedora's own Plasma Bigscreen packages,
# systemd as PID 1 and a lingering user `tv` whose session is a headless KWin
# (`--virtual`, software rendering) running the Bigscreen shell.
# Run privileged: docker run --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw
# neon-live.yml builds the same image from the live KDE neon archive.

# `plasma`: the desktop libraries and shell, shared with the status-screen tests.
FROM fedora:45@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c AS plasma
RUN dnf -y -q install --setopt=install_weak_deps=False \
      dbus dbus-daemon kwin plasma-workspace plasma-bigscreen xorg-x11-server-Xwayland \
      mesa-dri-drivers mesa-libEGL libglvnd-gles google-noto-sans-fonts plasma-breeze breeze-icon-theme \
      qt6-qtdeclarative \
 && dnf -q clean all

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
COPY session.sh /usr/local/bin/tv-session
COPY tv-session.service /etc/systemd/user/tv-session.service
RUN chmod 755 /usr/local/bin/tv-session && systemctl --global enable tv-session.service
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
