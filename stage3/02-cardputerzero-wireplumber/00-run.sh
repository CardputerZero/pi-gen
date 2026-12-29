#!/bin/bash -e

set -o pipefail

# Require WirePlumber >= 0.5.12 for CardputerZero issue #287: WirePlumber 0.5.8
# could drop the speaker sink volume attribute before the ALSA node was bound.
# If the installed version is already 0.5.12 or newer, leave the packages untouched. This
# stage runs after stage3/00-install-packages, which installs WirePlumber via
# rpd-common, and is skipped on lite builds because stage3 is skipped there.

: "${ROOTFS_DIR:?ROOTFS_DIR is required}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="${SCRIPT_DIR}/files/wireplumber-packages.sha256"
PREF="${SCRIPT_DIR}/files/wireplumber.pref"
PRIMARY_URL="https://deb.debian.org/debian/pool/main/w/wireplumber/"
SNAPSHOT_URL="https://snapshot.debian.org/archive/debian/20260101T000000Z/pool/main/w/wireplumber/"
WIREPLUMBER_VERSION="0.5.12-1~bpo13+1"
MIN_VERSION="0.5.12"

install -d -m 0755 "${ROOTFS_DIR}/etc/apt/preferences.d"
install -m 644 "${PREF}" "${ROOTFS_DIR}/etc/apt/preferences.d/cardputerzero-wireplumber"

installed_version="$(on_chroot << 'EOF' | tr -d '\r\n'
dpkg-query -W -f='${Version}' wireplumber 2>/dev/null || true
EOF
)"
if [ -n "$installed_version" ] && dpkg --compare-versions "$installed_version" ge "$MIN_VERSION"; then
    echo "WirePlumber ${installed_version} is >= ${MIN_VERSION}; skipping pinned ${WIREPLUMBER_VERSION}"
    exit 0
fi

install -d "${ROOTFS_DIR}/var/tmp"
DOWNLOAD_DIR=$(mktemp -d "${ROOTFS_DIR}/var/tmp/cardputerzero-wireplumber.XXXXXX")
trap 'rm -rf "$DOWNLOAD_DIR"' EXIT

while read -r checksum filename; do
    case "$checksum" in
        ''|\#*) continue ;;
    esac
    primary="${PRIMARY_URL}${filename}"
    snapshot="${SNAPSHOT_URL}${filename}"
    if ! curl --fail --location --silent --show-error --retry 3 \
        --connect-timeout 30 --max-time 600 \
        "$primary" -o "${DOWNLOAD_DIR}/${filename}"; then
        echo "Primary download failed for ${filename}; trying Debian snapshot ${snapshot}"
        curl --fail --location --silent --show-error --retry 3 \
            --connect-timeout 30 --max-time 600 \
            "$snapshot" -o "${DOWNLOAD_DIR}/${filename}"
    fi
done < "$MANIFEST"

(cd "$DOWNLOAD_DIR" && sha256sum --check "$MANIFEST")

for deb in "$DOWNLOAD_DIR"/*.deb; do
    package="$(dpkg-deb -f "$deb" Package)"
    version="$(dpkg-deb -f "$deb" Version)"
    arch="$(dpkg-deb -f "$deb" Architecture)"
    echo "Pinned package: ${package} ${version} ${arch}"
    if [ "$arch" != "arm64" ] || [ "$version" != "$WIREPLUMBER_VERSION" ]; then
        echo "ERROR: unexpected package metadata in ${deb}" >&2
        exit 1
    fi
    case "$package" in
        wireplumber|libwireplumber-0.5-0) ;;
        *)
            echo "ERROR: unexpected package name ${package} in ${deb}" >&2
            exit 1
            ;;
    esac
done

CHROOT_DOWNLOAD_DIR="${DOWNLOAD_DIR#"${ROOTFS_DIR}"}"
on_chroot << EOF
set -e
cd '${CHROOT_DOWNLOAD_DIR}'
apt-get install -y --no-install-recommends ./*.deb
for package in wireplumber libwireplumber-0.5-0; do
    version="\$(dpkg-query -W -f='\${Version}' "\$package")"
    echo "Installed \$package version: \$version"
    if [ "\$version" != "${WIREPLUMBER_VERSION}" ]; then
        echo "ERROR: \$package installed version \$version, expected ${WIREPLUMBER_VERSION}" >&2
        exit 1
    fi
done
EOF
