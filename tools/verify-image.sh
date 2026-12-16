#!/bin/bash
# Verify CardputerZero image contains all required customizations.
# Usage: ./tools/verify-image.sh <image.img>
# Exit 0 = all checks pass, Exit 1 = failure (breaks CI)

set -euo pipefail

IMG="${1:?Usage: $0 <image.img>}"
ERRORS=0
TMPDIR=$(mktemp -d)
trap "rm -rf $TMPDIR" EXIT

fail() { echo "  ✗ $1"; ERRORS=$((ERRORS + 1)); }
pass() { echo "  ✓ $1"; }

IMG_SIZE_BYTES=$(stat -c%s "$IMG" 2>/dev/null || stat -f%z "$IMG")
EXPECTED_GUARD_SHA256="${EXPECTED_GUARD_SHA256:-c4b9dcc543b26ad204a8fcbacd3980b31cb22aa50393520e1dfca2c6ca140454}"
MAX_IMG_SIZE="${MAX_IMG_SIZE:-15888023552}"           # 14.8 GiB product cap
EXPECTED_IMG_SIZE="${EXPECTED_IMG_SIZE:-15888023552}" # 0 = skip exact check
IS_LITE=0
case "$(basename "$IMG")" in
  *-lite*) IS_LITE=1 ;;
esac

echo "=========================================="
echo " CardputerZero Image Verification"
echo "=========================================="
echo " Image: $IMG"
echo ""

# --- Extract partitions ---
# Get partition offsets (sectors, 512 bytes each)
BOOT_START=$(fdisk -l "$IMG" 2>/dev/null | grep "W95 FAT32\|FAT32" | awk '{print $2}')
BOOT_END=$(fdisk -l "$IMG" 2>/dev/null | grep "W95 FAT32\|FAT32" | awk '{print $3}')
ROOT_START=$(fdisk -l "$IMG" 2>/dev/null | grep "Linux" | awk '{print $2}')
ROOT_END=$(fdisk -l "$IMG" 2>/dev/null | grep "Linux" | awk '{print $3}')

BOOT_SECTORS=$((BOOT_END - BOOT_START + 1))
ROOT_SECTORS=$((ROOT_END - ROOT_START + 1))

echo "[1/7] Image size and partition layout"
case "$(basename "$IMG")" in
  *-lite*)
    if [ "$IMG_SIZE_BYTES" -le "$MAX_IMG_SIZE" ]; then
        pass "lite image size $IMG_SIZE_BYTES <= $MAX_IMG_SIZE (auto-sized)"
    else
        fail "lite image size $IMG_SIZE_BYTES exceeds $MAX_IMG_SIZE"
    fi ;;
  *)
    if [ "$EXPECTED_IMG_SIZE" = "0" ]; then
        pass "image size check skipped (EXPECTED_IMG_SIZE=0)"
    elif [ "$IMG_SIZE_BYTES" -eq "$EXPECTED_IMG_SIZE" ]; then
        pass "image size fixed at $IMG_SIZE_BYTES bytes (14.8 GiB)"
    else
        fail "image size $IMG_SIZE_BYTES != expected $EXPECTED_IMG_SIZE (check IMAGE_TOTAL_SIZE)"
    fi ;;
esac

if [ -n "${ROOT_END:-}" ] && [ $((ROOT_END + 1)) -eq $((IMG_SIZE_BYTES / 512)) ]; then
    pass "root partition ends at the last sector of the image"
else
    fail "root partition does not end at the last sector (ROOT_END=${ROOT_END:-unset})"
fi

DISK_ID=$(dd if="$IMG" bs=1 skip=440 count=4 status=none | xxd -e | cut -f 2 -d' ' || true)
if [ -n "$DISK_ID" ] && [ "$DISK_ID" != "00000000" ]; then
    pass "MBR disk ID 0x$DISK_ID"
else
    fail "MBR disk ID is empty or zero"
fi

echo ""
echo "  Extracting partitions..."
dd if="$IMG" of="$TMPDIR/boot.fat" bs=512 skip="$BOOT_START" count="$BOOT_SECTORS" 2>/dev/null
dd if="$IMG" of="$TMPDIR/root.ext4" bs=512 skip="$ROOT_START" count="$ROOT_SECTORS" 2>/dev/null

# --- Mount boot ---
mkdir -p "$TMPDIR/boot"
mount -o loop,ro "$TMPDIR/boot.fat" "$TMPDIR/boot" 2>/dev/null

echo ""
echo "[2/7] Boot partition (FAT32)"

for firmware_file in start.elf splash.bmp; do
    if [ -s "$TMPDIR/boot/$firmware_file" ]; then
        pass "$firmware_file exists ($(stat -c%s "$TMPDIR/boot/$firmware_file" 2>/dev/null || stat -f%z "$TMPDIR/boot/$firmware_file") bytes)"
    else
        fail "$firmware_file MISSING or empty"
    fi
done

if [ -s "$TMPDIR/boot/initramfs8" ]; then
    pass "initramfs8 exists ($(stat -c%s "$TMPDIR/boot/initramfs8" 2>/dev/null || stat -f%z "$TMPDIR/boot/initramfs8") bytes)"
else
    fail "initramfs8 MISSING or empty"
fi

if [ -s "$TMPDIR/boot/kernel8.img" ]; then
    pass "kernel8.img exists ($(stat -c%s "$TMPDIR/boot/kernel8.img" 2>/dev/null || stat -f%z "$TMPDIR/boot/kernel8.img") bytes)"
else
    fail "kernel8.img MISSING or empty"
fi

if [ -s "$TMPDIR/boot/cardputerzero-guard.img" ]; then
    pass "cardputerzero-guard.img exists ($(stat -c%s "$TMPDIR/boot/cardputerzero-guard.img" 2>/dev/null || stat -f%z "$TMPDIR/boot/cardputerzero-guard.img") bytes)"
else
    fail "cardputerzero-guard.img MISSING or empty"
fi

GUARD_SHA256=$(sha256sum "$TMPDIR/boot/cardputerzero-guard.img" 2>/dev/null | awk '{print $1}')
if [ "$GUARD_SHA256" = "$EXPECTED_GUARD_SHA256" ]; then
    pass "cardputerzero-guard.img matches production sha256"
else
    fail "cardputerzero-guard.img sha256 $GUARD_SHA256 != expected $EXPECTED_GUARD_SHA256"
fi

if [ -s "$TMPDIR/boot/tryboot.txt" ]; then
    pass "tryboot.txt exists"
else
    fail "tryboot.txt MISSING or empty"
fi

if [ -s "$TMPDIR/boot/config.txt.pre-guard" ] &&
   grep -q '^splash_screen=CardputerZero_splash_custom.bin$' "$TMPDIR/boot/config.txt.pre-guard" 2>/dev/null &&
   grep -q '^gpu_mem=128$' "$TMPDIR/boot/config.txt.pre-guard" 2>/dev/null &&
   ! grep -q '^kernel=cardputerzero-guard.img$' "$TMPDIR/boot/config.txt.pre-guard" 2>/dev/null; then
    pass "config.txt.pre-guard contains pre-guard splash and gpu_mem"
else
    fail "config.txt.pre-guard backup missing or incomplete"
fi

if [ "$(head -n1 "$TMPDIR/boot/config.txt" 2>/dev/null)" = "kernel=cardputerzero-guard.img" ]; then
    pass "config.txt: first line kernel=cardputerzero-guard.img"
else
    fail "config.txt: first line must be kernel=cardputerzero-guard.img"
fi

if [ "$(head -n1 "$TMPDIR/boot/tryboot.txt" 2>/dev/null)" = "kernel=kernel8.img" ]; then
    pass "tryboot.txt: first line kernel=kernel8.img"
else
    fail "tryboot.txt: first line must be kernel=kernel8.img"
fi

if diff -q <(grep -v '^kernel=' "$TMPDIR/boot/config.txt" 2>/dev/null) \
            <(grep -v '^kernel=' "$TMPDIR/boot/tryboot.txt" 2>/dev/null) >/dev/null 2>&1; then
    pass "config.txt and tryboot.txt match except kernel line"
else
    fail "config.txt and tryboot.txt differ beyond kernel line"
fi

if grep -q '^disable_splash=1$' "$TMPDIR/boot/config.txt" 2>/dev/null; then
    pass "config.txt: disable_splash=1"
else
    fail "config.txt: disable_splash=1 missing"
fi

if grep -q '^splash_screen=' "$TMPDIR/boot/config.txt" 2>/dev/null; then
    fail "config.txt: splash_screen should be removed for boot guard"
else
    pass "config.txt: no splash_screen"
fi

if grep -q '^kernel=kernel8\.img$' "$TMPDIR/boot/tryboot.txt" 2>/dev/null; then
    pass "tryboot.txt: kernel=kernel8.img"
else
    fail "tryboot.txt: kernel=kernel8.img missing"
fi

if grep -q '^auto_initramfs=1$' "$TMPDIR/boot/tryboot.txt" 2>/dev/null; then
    pass "tryboot.txt: auto_initramfs=1"
else
    fail "tryboot.txt: auto_initramfs=1 missing"
fi

if grep -q '^disable_splash=1$' "$TMPDIR/boot/tryboot.txt" 2>/dev/null; then
    pass "tryboot.txt: disable_splash=1"
else
    fail "tryboot.txt: disable_splash=1 missing"
fi

if grep -q '^splash_screen=' "$TMPDIR/boot/tryboot.txt" 2>/dev/null; then
    fail "tryboot.txt: splash_screen should be removed for boot guard"
else
    pass "tryboot.txt: no splash_screen"
fi

if grep -q '^auto_initramfs=1' "$TMPDIR/boot/config.txt" 2>/dev/null; then
    pass "config.txt: auto_initramfs=1"
else
    fail "config.txt: auto_initramfs=1 missing"
fi

if grep -qw 'resize' "$TMPDIR/boot/cmdline.txt" 2>/dev/null; then
    fail "cmdline.txt still contains the resize token"
else
    pass "cmdline.txt: no resize token"
fi

if grep -Eq '^[[:space:]]*kernel[[:space:]]*=[[:space:]]*u-boot\.bin([[:space:]]*(#.*)?)?$' \
    "$TMPDIR/boot/config.txt" 2>/dev/null; then
    fail "config.txt: U-Boot kernel override should be removed"
else
    pass "config.txt: no U-Boot kernel override"
fi

if [ -e "$TMPDIR/boot/u-boot.bin" ]; then
    fail "u-boot.bin should be removed from boot partition"
else
    pass "u-boot.bin absent"
fi

# Check config.txt. Newer m5stack-linux-dtoverlays split the legacy
# cardputerzero-overlay into board-revision specific overlays.
CARDPUTERZERO_OVERLAYS=(
    "cardputerzero-v3-overlay"
    "cardputerzero-v5-overlay"
    "cardputerzero-overlay"
)

FOUND_CARDPUTERZERO_OVERLAY=""
for overlay in "${CARDPUTERZERO_OVERLAYS[@]}"; do
    if grep -q "dtoverlay=${overlay}" "$TMPDIR/boot/config.txt" 2>/dev/null; then
        FOUND_CARDPUTERZERO_OVERLAY="$overlay"
        break
    fi
done

if [ -n "$FOUND_CARDPUTERZERO_OVERLAY" ]; then
    pass "config.txt: dtoverlay=${FOUND_CARDPUTERZERO_OVERLAY}"
else
    fail "config.txt: missing CardputerZero dtoverlay"
fi

if [ -n "$FOUND_CARDPUTERZERO_OVERLAY" ]; then
    if grep -q "dtoverlay=${FOUND_CARDPUTERZERO_OVERLAY}" "$TMPDIR/boot/tryboot.txt" 2>/dev/null; then
        pass "tryboot.txt: dtoverlay=${FOUND_CARDPUTERZERO_OVERLAY}"
    else
        fail "tryboot.txt: missing CardputerZero dtoverlay"
    fi
fi

if grep -q "dtparam=spi=on" "$TMPDIR/boot/config.txt" 2>/dev/null; then
    pass "config.txt: dtparam=spi=on"
else
    fail "config.txt: missing dtparam=spi=on"
fi

if grep -q "dtparam=i2c_arm=on" "$TMPDIR/boot/config.txt" 2>/dev/null; then
    pass "config.txt: dtparam=i2c_arm=on"
else
    fail "config.txt: missing dtparam=i2c_arm=on"
fi


# Check overlay dtbo
FOUND_CARDPUTERZERO_DTBO=""
for overlay in "${CARDPUTERZERO_OVERLAYS[@]}"; do
    dtbo="$TMPDIR/boot/overlays/${overlay}.dtbo"
    if [ -f "$dtbo" ]; then
        FOUND_CARDPUTERZERO_DTBO="$dtbo"
        break
    fi
done

if [ -n "$FOUND_CARDPUTERZERO_DTBO" ]; then
    pass "overlays/$(basename "$FOUND_CARDPUTERZERO_DTBO") exists ($(stat -c%s "$FOUND_CARDPUTERZERO_DTBO" 2>/dev/null || stat -f%z "$FOUND_CARDPUTERZERO_DTBO") bytes)"
else
    fail "CardputerZero overlay dtbo MISSING"
fi

# Check cmdline.txt
if awk '
{
    for (i = 1; i <= NF; i++) {
        if ($i == "quiet") {
            ok = 1
            break
        }
    }
}
END {
    exit (ok ? 0 : 1)
}
' "$TMPDIR/boot/cmdline.txt" 2>/dev/null; then
    pass "cmdline.txt: quiet present"
else
    fail "cmdline.txt: quiet missing"
fi

if awk '
{
    for (i = 1; i <= NF; i++) {
        if ($i == "splash") {
            ok = 1
            break
        }
    }
}
END {
    exit (ok ? 0 : 1)
}
' "$TMPDIR/boot/cmdline.txt" >/dev/null 2>&1; then
    fail "cmdline.txt: splash should be removed for CardputerZero"
else
    pass "cmdline.txt: splash removed"
fi

if grep -q "plymouth.ignore-serial-consoles" "$TMPDIR/boot/cmdline.txt" 2>/dev/null; then
    fail "cmdline.txt: plymouth.ignore-serial-consoles should be removed for CardputerZero"
else
    pass "cmdline.txt: plymouth.ignore-serial-consoles removed"
fi

if grep -q "console=serial0,115200" "$TMPDIR/boot/cmdline.txt" 2>/dev/null; then
    fail "cmdline.txt: console=serial0,115200 should be removed for CardputerZero"
else
    pass "cmdline.txt: console=serial0,115200 removed"
fi

if grep -q "PARTUUID=${DISK_ID}-02" "$TMPDIR/boot/cmdline.txt" 2>/dev/null; then
    pass "cmdline.txt: root PARTUUID matches disk ID"
else
    fail "cmdline.txt: root PARTUUID does not match disk ID 0x$DISK_ID"
fi

umount "$TMPDIR/boot" 2>/dev/null || true

echo ""
echo "[3/7] No first-boot resize chain"

ROOTFS_MOUNT="$TMPDIR/rootfs"
mkdir -p "$ROOTFS_MOUNT"
ROOTFS_MOUNTED=0
if mount -o loop,ro "$TMPDIR/root.ext4" "$ROOTFS_MOUNT" 2>/dev/null; then
    ROOTFS_MOUNTED=1
else
    fail "root.ext4 could not be mounted for first-boot checks"
fi

if [ "$ROOTFS_MOUNTED" = 1 ]; then
    RESIZE_EARLY="$ROOTFS_MOUNT/usr/share/initramfs-tools/scripts/local-premount/resize_early"
    if grep -q 'resize2fs' "$RESIZE_EARLY" 2>/dev/null; then
        fail "initramfs resize_early still grows the filesystem"
    else
        pass "no initramfs resize2fs (upstream resize_early is token-gated)"
    fi

    if [ -e "$ROOTFS_MOUNT/usr/share/initramfs-tools/hooks/cardputerzero-resize" ]; then
        fail "custom initramfs resize hook still installed"
    else
        pass "no custom initramfs resize hook"
    fi

    if [ -f "$ROOTFS_MOUNT/etc/cardputerzero-guard" ] &&
        [ "$(cat "$ROOTFS_MOUNT/etc/cardputerzero-guard" 2>/dev/null)" = "1" ] &&
        [ "$(stat -c '%u:%g %a' "$ROOTFS_MOUNT/etc/cardputerzero-guard" 2>/dev/null)" = "0:0 644" ]; then
        pass "boot guard capability marker present (root:root 644)"
    else
        fail "boot guard capability marker missing, invalid, or wrong ownership/mode"
    fi

    ADB_HELPER="$ROOTFS_MOUNT/usr/share/APPLaunch/adb/cardputer-adb"
    if [ -f "$ADB_HELPER" ] &&
        grep -q '^TRYBOOT_TXT=/boot/firmware/tryboot.txt$' "$ADB_HELPER" &&
        grep -q 'write_config_files peripheral_config_edit' "$ADB_HELPER" &&
        grep -q 'write_config_files host_config_edit' "$ADB_HELPER"; then
        pass "cardputer-adb updates config.txt and tryboot.txt"
    else
        fail "cardputer-adb missing or does not update tryboot.txt"
    fi

    for plymouth_unit in plymouth-reboot.service plymouth-poweroff.service; do
        if [ "$(readlink "$ROOTFS_MOUNT/etc/systemd/system/$plymouth_unit" 2>/dev/null || true)" = "/dev/null" ]; then
            pass "$plymouth_unit masked (no shutdown/reboot display takeover)"
        else
            fail "$plymouth_unit not masked"
        fi
    done

    RPI_RESIZE_DROPIN="$ROOTFS_MOUNT/etc/systemd/system/rpi-resize.service.d/10-cardputerzero-no-growfs-fstrim.conf"
    if [ -f "$RPI_RESIZE_DROPIN" ] &&
        grep -q '^Wants=first-boot-complete.target$' "$RPI_RESIZE_DROPIN" &&
        ! grep -Eq 'systemd-growfs-root|fstrim' "$RPI_RESIZE_DROPIN"; then
        pass "rpi-resize override keeps first-boot-complete but skips growfs/fstrim"
    else
        fail "rpi-resize override missing or still pulls growfs/fstrim"
    fi

    if [ -L "$ROOTFS_MOUNT/etc/systemd/system/sysinit.target.wants/rpi-resize.service" ]; then
        pass "rpi-resize.service enabled (first-boot-complete chain present)"
    else
        fail "rpi-resize.service not enabled; first-boot-complete may never be reached"
    fi

    FSTRIM_TIMER_TARGET="$(readlink "$ROOTFS_MOUNT/etc/systemd/system/fstrim.timer" 2>/dev/null || true)"
    if [ "$FSTRIM_TIMER_TARGET" = "/dev/null" ]; then
        pass "fstrim.timer masked (no first-boot TRIM)"
    else
        fail "fstrim.timer not masked"
    fi

    if [ -L "$ROOTFS_MOUNT/etc/systemd/system/timers.target.wants/fstrim.timer" ]; then
        fail "fstrim.timer still enabled in timers.target.wants"
    else
        pass "fstrim.timer not enabled in timers.target.wants"
    fi

    FSTAB_CONTENT=$(cat "$ROOTFS_MOUNT/etc/fstab" 2>/dev/null || true)
    if printf '%s' "$FSTAB_CONTENT" | grep -q "PARTUUID=${DISK_ID}-01" &&
       printf '%s' "$FSTAB_CONTENT" | grep -q "PARTUUID=${DISK_ID}-02"; then
        pass "fstab: boot/root PARTUUIDs match disk ID"
    else
        fail "fstab: PARTUUID does not match disk ID 0x$DISK_ID"
    fi

    if printf '%s' "$FSTAB_CONTENT" | grep -qE 'ROOTDEV|BOOTDEV'; then
        fail "fstab still contains ROOTDEV/BOOTDEV placeholders"
    else
        pass "fstab: placeholders substituted"
    fi

    if [ -e "$ROOTFS_MOUNT/usr/lib/cardputerzero/randomize-disk-id" ]; then
        if [ -L "$ROOTFS_MOUNT/etc/systemd/system/multi-user.target.wants/cardputerzero-diskid.service" ]; then
            pass "first-boot per-card disk-ID randomization enabled (B1)"
        else
            fail "B1 script present but service not enabled"
        fi
        if [ -e "$ROOTFS_MOUNT/var/lib/cardputerzero/diskid-randomized" ]; then
            fail "stale disk-ID marker present in image"
        else
            pass "no stale disk-ID marker"
        fi
    else
        pass "first-boot disk-ID randomization disabled (RANDOMIZE_DISK_ID_ON_FIRST_BOOT=0)"
    fi

    umount "$ROOTFS_MOUNT" 2>/dev/null || true
fi

# Fixed 14.8 GiB image: ext4 is created with -i 32768, giving ~469k inodes
# (~32700 bytes/inode) for a rootfs that uses ~141k inodes.  This keeps the
# inode table small and leaves ample inode headroom at a fixed image size.
INODE_COUNT=$(LC_ALL=C dumpe2fs -h "$TMPDIR/root.ext4" 2>/dev/null | awk -F: '/Inode count/{gsub(/[^0-9]/, "", $2); print $2; exit}' || true)
BLOCK_COUNT=$(LC_ALL=C dumpe2fs -h "$TMPDIR/root.ext4" 2>/dev/null | awk -F: '/Block count/{gsub(/[^0-9]/, "", $2); print $2; exit}' || true)
BLOCK_SIZE=$(LC_ALL=C dumpe2fs -h "$TMPDIR/root.ext4" 2>/dev/null | awk -F: '/Block size/{gsub(/[^0-9]/, "", $2); print $2; exit}' || true)
if [ -n "$INODE_COUNT" ] && [ -n "$BLOCK_COUNT" ] && [ -n "$BLOCK_SIZE" ] && [ "$INODE_COUNT" -gt 0 ]; then
    INODE_RATIO=$((BLOCK_COUNT * BLOCK_SIZE / INODE_COUNT))
    if [ "$INODE_RATIO" -ge 30000 ] && [ "$INODE_RATIO" -le 36000 ]; then
        pass "root filesystem inode ratio ~$INODE_RATIO bytes/inode"
    else
        fail "root filesystem inode ratio $INODE_RATIO, expected ~32700"
    fi
else
    fail "could not read root filesystem inode count"
fi

FREE_BLOCKS=$(LC_ALL=C dumpe2fs -h "$TMPDIR/root.ext4" 2>/dev/null | awk -F: '/Free blocks/{gsub(/[^0-9]/, "", $2); print $2; exit}' || true)
if [ "$IS_LITE" = "1" ]; then
    # Lite images are auto-sized to their contents; the 1 GiB product guard
    # only applies to the fixed-size desktop image.
    pass "lite image: free-space check skipped (auto-sized)"
elif [ -n "${FREE_BLOCKS:-}" ] && [ -n "${BLOCK_SIZE:-}" ] && [ "$FREE_BLOCKS" -gt 0 ] &&
   [ "$((FREE_BLOCKS * BLOCK_SIZE))" -ge $((1024 * 1024 * 1024)) ]; then
    pass "root filesystem free space >= 1 GiB ($((FREE_BLOCKS * BLOCK_SIZE / 1024 / 1024)) MiB)"
else
    fail "root filesystem free space below 1 GiB"
fi

echo ""
echo "[4/7] Kernel modules (/lib/modules/*/extra/)"

REQUIRED_MODULES=(
    "bq27xxx_battery.ko"  
    "bq27xxx_battery_i2c.ko"
    "m5ioe1.ko"
    "tca8418_keypad_m5stack.ko"
    "es8389_m5stack.ko"
    "pwm_bl_m5stack.ko"
    "st7789v_m5stack.ko"
)

for mod in "${REQUIRED_MODULES[@]}"; do
    if debugfs -R "ls lib/modules" "$TMPDIR/root.ext4" 2>/dev/null | grep -q .; then
        KVER=$(debugfs -R "ls lib/modules" "$TMPDIR/root.ext4" 2>/dev/null | grep -o '[0-9][^ ]*rpi-v8')
        if debugfs -R "stat lib/modules/${KVER}/extra/${mod}" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "Size:"; then
            SIZE=$(debugfs -R "stat lib/modules/${KVER}/extra/${mod}" "$TMPDIR/root.ext4" 2>/dev/null | grep "Size:" | awk '{print $2}')
            pass "$mod ($SIZE bytes)"
        else
            fail "$mod MISSING"
        fi
    fi
done

DTOVERLAYS_COMMIT=$(debugfs -R "cat etc/cardputerzero-dtoverlays.commit" \
    "$TMPDIR/root.ext4" 2>/dev/null | tr -d '\r\n' || true)
if [[ "$DTOVERLAYS_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
    pass "dtoverlays source commit recorded ($DTOVERLAYS_COMMIT)"
else
    fail "dtoverlays source commit MISSING or invalid"
fi

echo ""
echo "[5/7] APPLaunch"

if debugfs -R "stat usr/share/APPLaunch/bin/M5CardputerZero-APPLaunch" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "Size:"; then
    pass "APPLaunch binary installed"
else
    fail "APPLaunch binary MISSING"
fi

if debugfs -R "cat usr/lib/systemd/user/APPLaunch.service" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "ExecStart"; then
    pass "APPLaunch user service exists"
else
    # Try alternative path
    if debugfs -R "cat lib/systemd/user/APPLaunch.service" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "ExecStart"; then
        pass "APPLaunch user service exists"
    else
        fail "APPLaunch user service MISSING"
    fi
fi

# APPLaunch is installed but intentionally not enabled by default.
if debugfs -R "ls etc/systemd/user/default.target.wants" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "APPLaunch"; then
    fail "APPLaunch user service enabled by default"
else
    pass "APPLaunch user service not enabled by default"
fi

if debugfs -R "ls etc/systemd/system/multi-user.target.wants" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "APPLaunch"; then
    fail "APPLaunch system service enabled by default"
else
    pass "APPLaunch system service not enabled by default"
fi

echo ""
echo "[6/7] Modprobe configuration"

if debugfs -R "cat etc/modules-load.d/cardputerzero.conf" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "i2c-dev"; then
    pass "modules-load.d: i2c-dev"
else
    fail "modules-load.d: i2c-dev MISSING"
fi

if debugfs -R "cat etc/modprobe.d/blacklist-8192cu.conf" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "blacklist 8192cu"; then
    pass "modprobe.d: blacklist 8192cu"
else
    fail "modprobe.d: blacklist 8192cu MISSING"
fi

if debugfs -R "cat etc/modprobe.d/rfkill_default.conf" "$TMPDIR/root.ext4" 2>/dev/null | grep -q "rfkill"; then
    pass "modprobe.d: rfkill default_state=0"
else
    fail "modprobe.d: rfkill MISSING"
fi

echo ""
echo "[7/7] Packages"

set +e
debugfs -R "cat var/lib/dpkg/status" "$TMPDIR/root.ext4" > "$TMPDIR/dpkg_status" 2>/dev/null
echo "  dpkg_status size: $(wc -c < "$TMPDIR/dpkg_status") bytes"

if grep -q "^Package: applaunch$" "$TMPDIR/dpkg_status"; then
    APPLAUNCH_STATUS=$(sed -n '/^Package: applaunch$/,/^$/p' "$TMPDIR/dpkg_status")
    VER=$(printf '%s\n' "$APPLAUNCH_STATUS" | awk '$1 == "Version:" { print $2; exit }')
    pass "applaunch package installed (v$VER)"
else
    fail "applaunch package NOT installed"
fi

if grep -q "^Package: fastfetch$" "$TMPDIR/dpkg_status"; then
    pass "fastfetch installed"
else
    fail "fastfetch NOT installed"
fi

if grep -q "^Package: cmatrix$" "$TMPDIR/dpkg_status"; then
    pass "cmatrix installed"
else
    fail "cmatrix NOT installed"
fi
set -e

echo ""
echo "=========================================="
if [ $ERRORS -eq 0 ]; then
    echo " ✓ ALL CHECKS PASSED"
    echo "=========================================="
    exit 0
else
    echo " ✗ $ERRORS CHECK(S) FAILED"
    echo "=========================================="
    exit 1
fi
