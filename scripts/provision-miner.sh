#!/usr/bin/env bash
# Runs as root inside the Lima VM or the WSL distro: installs the official Linux miner.
# Usage: provision-miner.sh /opt/atveno/atveno-miner
set -euo pipefail

TARGET="${1:-/opt/atveno/atveno-miner}"
RELEASE="https://github.com/atveno/atveno-miner/releases/latest/download"
export DEBIAN_FRONTEND=noninteractive

if [ -x "$TARGET" ] && "$TARGET" --version >/dev/null 2>&1; then
  echo "Miner already installed: $("$TARGET" --version)"
  exit 0
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "Error: this guest is not Ubuntu/Debian (apt-get not found)." >&2
  exit 1
fi

APT=(apt-get -o DPkg::Lock::Timeout=300 -o Acquire::Retries=3)

# The official miner is x86-64 only. On an ARM guest (Apple silicon) the CPU
# translation comes from the VM; the x86-64 C library has to be added here.
if [ "$(dpkg --print-architecture)" = "arm64" ]; then
  . /etc/os-release
  # Lima's plain mode shares Rosetta with the VM but does not register it.
  ROSETTA=/mnt/lima-rosetta
  if [ ! -e /proc/sys/fs/binfmt_misc/rosetta ]; then
    mkdir -p "$ROSETTA" /etc/systemd/system/systemd-binfmt.service.d
    grep -q '^vz-rosetta ' /etc/fstab || echo "vz-rosetta $ROSETTA virtiofs ro,nofail 0 0" >>/etc/fstab
    mountpoint -q "$ROSETTA" || mount -t virtiofs -o ro vz-rosetta "$ROSETTA" || {
      echo "Error: Rosetta is not enabled for this virtual machine." >&2
      exit 1
    }
    cat >/etc/binfmt.d/rosetta.conf <<'EOF'
:rosetta:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x3e\x00:\xff\xff\xff\xff\xff\xfe\xfe\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/mnt/lima-rosetta/rosetta:OCF
EOF
    printf '[Unit]\nRequiresMountsFor=%s\n' "$ROSETTA" >/etc/systemd/system/systemd-binfmt.service.d/rosetta.conf
    systemctl daemon-reload
    systemctl restart systemd-binfmt
  fi
  dpkg --add-architecture amd64
  if [ -f /etc/apt/sources.list.d/ubuntu.sources ] && ! grep -q '^Architectures:' /etc/apt/sources.list.d/ubuntu.sources; then
    sed -i '/^Types:/a Architectures: arm64' /etc/apt/sources.list.d/ubuntu.sources
  fi
  cat >/etc/apt/sources.list.d/atveno-amd64.sources <<EOF
Types: deb
Architectures: amd64
URIs: http://archive.ubuntu.com/ubuntu
Suites: ${VERSION_CODENAME} ${VERSION_CODENAME}-updates
Components: main universe
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
EOF
  "${APT[@]}" update
  "${APT[@]}" install -y curl ca-certificates python3 procps libc6:amd64 libgcc-s1:amd64 libstdc++6:amd64
else
  "${APT[@]}" update
  "${APT[@]}" install -y curl ca-certificates python3 procps
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
curl -fL --retry 3 -sS -o atveno-miner "$RELEASE/atveno-miner"
curl -fL --retry 3 -sS -o SHA256SUMS "$RELEASE/SHA256SUMS"
sha256sum -c SHA256SUMS
install -D -m 0755 atveno-miner "$TARGET"
"$TARGET" --version
