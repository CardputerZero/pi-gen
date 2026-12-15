#!/bin/bash -e
set -uo pipefail

# Override the CYW43439 NVRAM so WiFi/Bluetooth coexistence is enabled
# (CardputerZero issue #295). The kernel firmware loader searches updates/
# before the package's brcm/. The generated snapshot is:
#   /usr/lib/firmware/updates/brcm/brcmfmac43439-sdio.raspberrypi,0-compute-module.txt
# On the device, deleting that file and rebooting falls back to the package
# NVRAM (btc_mode=0 again). After a firmware-brcm80211 upgrade, rebuild the
# image to regenerate the override from the new package NVRAM.

: "${ROOTFS_DIR:?ROOTFS_DIR is required}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 "${SCRIPT_DIR}/files/update_nvram.py" "${ROOTFS_DIR}"
