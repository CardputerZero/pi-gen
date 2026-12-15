#!/bin/bash -e
set -uo pipefail

# Override the CYW43439 NVRAM so WiFi/Bluetooth coexistence is enabled
# (CardputerZero issue #295). The kernel firmware loader searches updates/
# before the package's brcm/. This generated file is a snapshot: after a
# firmware-brcm80211 upgrade on the device, delete this file and reboot to
# fall back to the package NVRAM.

: "${ROOTFS_DIR:?ROOTFS_DIR is required}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 "${SCRIPT_DIR}/files/update_nvram.py" "${ROOTFS_DIR}"
