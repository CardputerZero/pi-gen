import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGE_DIR = REPO_ROOT / "stage2" / "05-cardputerzero"
RUN_SCRIPT = STAGE_DIR / "02-run.sh"
VERIFY_IMAGE = REPO_ROOT / "tools" / "verify-image.sh"
GUARD_IMAGE = STAGE_DIR / "files" / "cardputerzero-guard.img"
ADB_HELPER_REL = Path("usr/share/APPLaunch/adb/cardputer-adb")
MARKER_REL = Path("etc/cardputerzero-guard")
PLYMOUTH_UNITS = (
    "plymouth-reboot.service",
    "plymouth-poweroff.service",
    "plymouth-halt.service",
    "plymouth-kexec.service",
)

BASE_CONFIG = """# fixture config
dtparam=i2c_arm=on
dtparam=spi=on
auto_initramfs=1
dtoverlay=vc4-kms-v3d,cma-64
arm_64bit=1
[cm4]
otg_mode=1
[cm5]
dtoverlay=dwc2,dr_mode=host
[all]
dtoverlay=cardputerzero-v5-overlay
"""
EXPECTED_PRE_GUARD = "splash_screen=CardputerZero_splash_custom.bin\ngpu_mem=128\n\n" + BASE_CONFIG
EXPECTED_CONFIG = "kernel=cardputerzero-guard.img\ndisable_splash=1\ngpu_mem=128\n\n\n" + BASE_CONFIG
EXPECTED_TRYBOOT = EXPECTED_CONFIG.replace("kernel=cardputerzero-guard.img\n", "kernel=kernel8.img\n", 1)

VALID_ADB_HELPER = """#!/bin/sh
set -e
CONFIG_TXT=/boot/firmware/config.txt
[ -f "$CONFIG_TXT" ] || CONFIG_TXT=/boot/config.txt
TRYBOOT_TXT=/boot/firmware/tryboot.txt
[ -f "$TRYBOOT_TXT" ] || TRYBOOT_TXT=/boot/tryboot.txt
host_config_edit() {
    cfg=$1
    sed -i '/^[[:space:]]*dtoverlay=dwc2,dr_mode=peripheral/d' "$cfg"
    sed -i 's/^[[:space:]]*#[[:space:]]*otg_mode=1.*disabled by cardputer-adb.*/otg_mode=1/' "$cfg"
    sed -i 's/^[[:space:]]*#[[:space:]]*dtoverlay=dwc2,dr_mode=host/dtoverlay=dwc2,dr_mode=host/' "$cfg"
}
write_config_files() {
    for cfg in "$CONFIG_TXT" "$TRYBOOT_TXT"; do
        [ -f "$cfg" ] || continue
        "$@" "$cfg"
    done
}
peripheral_config_edit() {
    cfg=$1
    printf '\n[all]\ndtoverlay=dwc2,dr_mode=peripheral\n' >> "$cfg"
}
case "${1:-disable}" in
    enable) write_config_files peripheral_config_edit ;;
    *) write_config_files host_config_edit ;;
esac
"""

OLD_ADB_HELPER = """#!/bin/sh
set -e
CONFIG_TXT=/boot/firmware/config.txt
[ -f "$CONFIG_TXT" ] || CONFIG_TXT=/boot/config.txt
host_config_edit() {
    cfg=$1
    sed -i '/^[[:space:]]*dtoverlay=dwc2,dr_mode=peripheral/d' "$cfg"
    sed -i 's/^[[:space:]]*#[[:space:]]*otg_mode=1.*disabled by cardputer-adb.*/otg_mode=1/' "$cfg"
    sed -i 's/^[[:space:]]*#[[:space:]]*dtoverlay=dwc2,dr_mode=host/dtoverlay=dwc2,dr_mode=host/' "$cfg"
}
host_config_edit "$CONFIG_TXT"
"""


def extract_function(text, name):
    match = re.search(rf"(?ms)^{re.escape(name)}\(\) \{{\n.*?^\}}\n", text)
    if match is None:
        raise AssertionError(f"missing shell function {name}()")
    return match.group(0)


def make_boot_dir(tmp, config_text):
    boot = Path(tmp) / "boot" / "firmware"
    boot.mkdir(parents=True)
    (boot / "config.txt").write_text(config_text, encoding="utf-8")
    return boot


class BootGuardConfigTests(unittest.TestCase):
    def run_config_function(self, functions, boot):
        script = "set -euo pipefail\n" + functions + f'write_boot_guard_config "{boot}"\n'
        return subprocess.run(
            ["bash", "-c", script],
            cwd=STAGE_DIR,
            capture_output=True,
            text=True,
        )

    def test_scripts_syntax_and_executable(self):
        for script in (RUN_SCRIPT, VERIFY_IMAGE):
            with self.subTest(script=script.name):
                self.assertTrue(script.stat().st_mode & 0o111)
                result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_generates_guard_config_tryboot_and_pre_guard(self):
        text = RUN_SCRIPT.read_text(encoding="utf-8")
        functions = extract_function(text, "write_boot_guard_config")
        with tempfile.TemporaryDirectory() as tmp:
            boot = make_boot_dir(tmp, BASE_CONFIG)
            result = self.run_config_function(functions, boot)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((boot / "config.txt").read_text(encoding="utf-8"), EXPECTED_CONFIG)
            self.assertEqual((boot / "tryboot.txt").read_text(encoding="utf-8"), EXPECTED_TRYBOOT)
            self.assertEqual((boot / "config.txt.pre-guard").read_text(encoding="utf-8"), EXPECTED_PRE_GUARD)
            self.assertEqual((boot / "cardputerzero-guard.img").read_bytes(), GUARD_IMAGE.read_bytes())
            self.assertEqual((boot / "config.txt").read_text(encoding="utf-8").count("\nkernel="), 0)
            self.assertEqual((boot / "tryboot.txt").read_text(encoding="utf-8").count("\nkernel="), 0)

    def test_rerun_keeps_pre_guard_idempotent(self):
        text = RUN_SCRIPT.read_text(encoding="utf-8")
        functions = extract_function(text, "write_boot_guard_config")
        with tempfile.TemporaryDirectory() as tmp:
            boot = make_boot_dir(tmp, BASE_CONFIG)
            first = self.run_config_function(functions, boot)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            second = self.run_config_function(functions, boot)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertEqual((boot / "config.txt").read_text(encoding="utf-8"), EXPECTED_CONFIG)
            self.assertEqual((boot / "tryboot.txt").read_text(encoding="utf-8"), EXPECTED_TRYBOOT)
            self.assertEqual((boot / "config.txt.pre-guard").read_text(encoding="utf-8"), EXPECTED_PRE_GUARD)

    def test_rerun_repairs_corrupted_pre_guard(self):
        text = RUN_SCRIPT.read_text(encoding="utf-8")
        functions = extract_function(text, "write_boot_guard_config")
        with tempfile.TemporaryDirectory() as tmp:
            boot = make_boot_dir(tmp, EXPECTED_CONFIG)
            corrupted = EXPECTED_PRE_GUARD.replace(
                "# fixture config\n",
                "kernel=cardputerzero-guard.img\ndisable_splash=1\n\n# fixture config\n",
            )
            (boot / "config.txt.pre-guard").write_text(corrupted, encoding="utf-8")
            result = self.run_config_function(functions, boot)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            pre_guard = (boot / "config.txt.pre-guard").read_text(encoding="utf-8")
            self.assertNotIn("kernel=", pre_guard)
            self.assertNotIn("disable_splash=", pre_guard)
            self.assertIn("splash_screen=CardputerZero_splash_custom.bin\n", pre_guard)
            self.assertIn("gpu_mem=128\n", pre_guard)
            self.assertIn("dtoverlay=cardputerzero-v5-overlay\n", pre_guard)
            config = (boot / "config.txt").read_text(encoding="utf-8")
            tryboot = (boot / "tryboot.txt").read_text(encoding="utf-8")
            self.assertTrue(config.startswith("kernel=cardputerzero-guard.img\n"))
            self.assertTrue(tryboot.startswith("kernel=kernel8.img\n"))
            self.assertEqual(config.count("kernel="), 1)
            self.assertEqual(tryboot.count("kernel="), 1)
            self.assertIn("disable_splash=1\n", config)
            self.assertIn("gpu_mem=128\n", config)
            self.assertIn("gpu_mem=128\n", tryboot)
            third = self.run_config_function(functions, boot)
            self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
            self.assertEqual((boot / "config.txt.pre-guard").read_text(encoding="utf-8"), pre_guard)
            self.assertEqual((boot / "config.txt").read_text(encoding="utf-8"), config)
            self.assertEqual((boot / "tryboot.txt").read_text(encoding="utf-8"), tryboot)

    def test_marker_and_plymouth_masks(self):
        text = RUN_SCRIPT.read_text(encoding="utf-8")
        function = extract_function(text, "write_boot_guard_marker")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/systemd/system").mkdir(parents=True)
            script = "set -euo pipefail\n" + function + f'write_boot_guard_marker "{root}"\n'
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            marker = root / MARKER_REL
            self.assertEqual(marker.read_text(encoding="utf-8"), "1\n")
            self.assertEqual(marker.stat().st_mode & 0o777, 0o644)

            function = extract_function(text, "mask_plymouth_shutdown_services")
            script = "set -euo pipefail\n" + function + f'mask_plymouth_shutdown_services "{root}"\n'
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for unit in PLYMOUTH_UNITS:
                link = root / "etc/systemd/system" / unit
                self.assertTrue(link.is_symlink(), f"{unit} not masked")
                self.assertEqual(str(link.readlink()), "/dev/null")

    def test_02_run_checks_installed_adb_helper(self):
        text = RUN_SCRIPT.read_text(encoding="utf-8")
        function = extract_function(text, "require_guard_adb_helper")
        self.assertIn('require_guard_adb_helper "${ROOTFS_DIR}/usr/share/APPLaunch/adb/cardputer-adb"', text)
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "cardputer-adb"
            for content, expected_rc in ((VALID_ADB_HELPER, 0), (OLD_ADB_HELPER, 1)):
                helper.write_text(content, encoding="utf-8")
                script = "set -euo pipefail\n" + function + f'require_guard_adb_helper "{helper}"\n'
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
                self.assertEqual(result.returncode, expected_rc, result.stdout + result.stderr)
                if expected_rc:
                    self.assertIn("does not update tryboot.txt", result.stderr)


class VerifyBootFilesTests(unittest.TestCase):
    def setUp(self):
        self.verify_text = VERIFY_IMAGE.read_text(encoding="utf-8")

    def make_valid_boot(self, tmp):
        boot = Path(tmp) / "boot"
        boot.mkdir()
        (boot / "kernel8.img").write_bytes(b"kernel")
        guard = boot / "cardputerzero-guard.img"
        guard.write_bytes(b"guard-binary")
        (boot / "config.txt").write_text(EXPECTED_CONFIG, encoding="utf-8")
        (boot / "tryboot.txt").write_text(EXPECTED_TRYBOOT, encoding="utf-8")
        (boot / "config.txt.pre-guard").write_text(EXPECTED_PRE_GUARD, encoding="utf-8")
        return boot, hashlib.sha256(b"guard-binary").hexdigest()

    def run_boot_check(self, boot, guard_sha):
        function = extract_function(self.verify_text, "check_guard_boot_files")
        harness = (
            "set -euo pipefail\n"
            "ERRORS=0\n"
            'pass() { echo "  PASS $1"; }\n'
            'fail() { echo "  FAIL $1"; ERRORS=$((ERRORS+1)); }\n'
            'CARDPUTERZERO_OVERLAYS=("cardputerzero-v3-overlay" "cardputerzero-v5-overlay" "cardputerzero-overlay")\n'
            f"EXPECTED_GUARD_SHA256={guard_sha}\n" + function + f'check_guard_boot_files "{boot}"\n'
            'exit "$ERRORS"\n'
        )
        return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)

    def test_accepts_valid_boot_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            result = self.run_boot_check(boot, sha)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("FAIL", result.stdout)

    def test_guard_sha256_pins_repo_binary(self):
        match = re.search(
            r'EXPECTED_GUARD_SHA256="\$\{EXPECTED_GUARD_SHA256:-([0-9a-f]{64})\}"',
            self.verify_text,
        )
        self.assertIsNotNone(match, "EXPECTED_GUARD_SHA256 default not found")
        self.assertEqual(match.group(1), hashlib.sha256(GUARD_IMAGE.read_bytes()).hexdigest())

    def test_rejects_missing_gpu_mem_in_both_configs(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            for name in ("config.txt", "tryboot.txt"):
                path = boot / name
                path.write_text(path.read_text(encoding="utf-8").replace("gpu_mem=128\n", ""), encoding="utf-8")
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL config.txt: gpu_mem=128 missing", result.stdout)
            self.assertIn("FAIL tryboot.txt: gpu_mem=128 missing", result.stdout)

    def test_rejects_incomplete_pre_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            pre = boot / "config.txt.pre-guard"
            pre.write_text(
                "\n".join(
                    line
                    for line in pre.read_text(encoding="utf-8").splitlines()
                    if "cardputerzero-v5-overlay" not in line
                )
                + "\n",
                encoding="utf-8",
            )
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL config.txt.pre-guard backup missing or incomplete", result.stdout)

    def test_rejects_pre_guard_with_guard_settings(self):
        for extra in ("kernel=cardputerzero-guard.img\n", "disable_splash=1\n"):
            with self.subTest(extra=extra.strip()), tempfile.TemporaryDirectory() as tmp:
                boot, sha = self.make_valid_boot(tmp)
                with (boot / "config.txt.pre-guard").open("a", encoding="utf-8") as fh:
                    fh.write(extra)
                result = self.run_boot_check(boot, sha)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FAIL config.txt.pre-guard backup missing or incomplete", result.stdout)

    def test_rejects_duplicate_kernel_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            for name in ("config.txt", "tryboot.txt"):
                with (boot / name).open("a", encoding="utf-8") as fh:
                    fh.write("kernel=kernel8.img\n")
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL config.txt: expected exactly one kernel= line, found 2", result.stdout)
            self.assertIn("FAIL tryboot.txt: expected exactly one kernel= line, found 2", result.stdout)

    def test_missing_guard_file_still_reports_other_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            (boot / "cardputerzero-guard.img").unlink()
            result = self.run_boot_check(boot, sha)
            self.assertEqual(result.returncode, 1)
            self.assertIn("FAIL cardputerzero-guard.img MISSING or empty", result.stdout)
            self.assertIn("PASS config.txt: first line kernel=cardputerzero-guard.img", result.stdout)
            self.assertIn("PASS tryboot.txt: first line kernel=kernel8.img", result.stdout)

    def test_rejects_wrong_guard_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            result = self.run_boot_check(boot, "0" * 64)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL cardputerzero-guard.img sha256", result.stdout)

    def test_rejects_config_tryboot_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            with (boot / "tryboot.txt").open("a", encoding="utf-8") as fh:
                fh.write("dtparam=debug=1\n")
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL config.txt and tryboot.txt differ beyond kernel line", result.stdout)

    def test_rejects_wrong_tryboot_kernel_and_splash(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            tryboot = boot / "tryboot.txt"
            tryboot.write_text(
                tryboot.read_text(encoding="utf-8").replace(
                    "kernel=kernel8.img\n", "kernel=kernel8.img\nsplash_screen=foo.bin\n", 1
                ),
                encoding="utf-8",
            )
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL tryboot.txt: splash_screen should be removed", result.stdout)

    def test_rejects_wrong_first_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            (boot / "config.txt").write_text(
                EXPECTED_CONFIG.replace(
                    "kernel=cardputerzero-guard.img\ndisable_splash=1\n",
                    "disable_splash=1\nkernel=cardputerzero-guard.img\n",
                    1,
                ),
                encoding="utf-8",
            )
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL config.txt: first line must be kernel=cardputerzero-guard.img", result.stdout)

    def test_rejects_missing_tryboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            (boot / "tryboot.txt").unlink()
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL tryboot.txt MISSING or empty", result.stdout)
            self.assertIn("PASS config.txt: first line kernel=cardputerzero-guard.img", result.stdout)

    def test_rejects_missing_disable_splash_and_auto_initramfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            boot, sha = self.make_valid_boot(tmp)
            for name in ("config.txt", "tryboot.txt"):
                path = boot / name
                path.write_text(path.read_text(encoding="utf-8").replace("disable_splash=1\n", ""), encoding="utf-8")
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL config.txt: disable_splash=1 missing", result.stdout)
            self.assertIn("FAIL tryboot.txt: disable_splash=1 missing", result.stdout)
            (boot / "tryboot.txt").write_text(EXPECTED_TRYBOOT.replace("auto_initramfs=1\n", ""), encoding="utf-8")
            result = self.run_boot_check(boot, sha)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL tryboot.txt: auto_initramfs=1 missing", result.stdout)


class VerifyRootfsTests(unittest.TestCase):
    def setUp(self):
        self.verify_text = VERIFY_IMAGE.read_text(encoding="utf-8")
        self.stat_path = shutil.which("stat") or "/usr/bin/stat"

    def make_rootfs(self, tmp, helper=VALID_ADB_HELPER, marker="1\n", stat_value="0:0 644", skip_units=()):
        root = Path(tmp) / "rootfs"
        systemd = root / "etc/systemd/system"
        systemd.mkdir(parents=True)
        marker_path = root / MARKER_REL
        marker_path.write_text(marker, encoding="utf-8")
        marker_path.chmod(0o644)
        helper_path = root / ADB_HELPER_REL
        helper_path.parent.mkdir(parents=True)
        helper_path.write_text(helper, encoding="utf-8")
        helper_path.chmod(0o755)
        for unit in PLYMOUTH_UNITS:
            if unit not in skip_units:
                (systemd / unit).symlink_to("/dev/null")
        bin_dir = Path(tmp) / "stubbin"
        bin_dir.mkdir()
        stat_stub = bin_dir / "stat"
        stat_stub.write_text(
            "#!/bin/sh\n"
            'if [ "$#" -eq 3 ] && [ "$1" = "-c" ] && [ "$2" = "%u:%g %a" ]; then\n'
            '    printf "%s\\n" "${FAKE_STAT_VALUE}"\n'
            "    exit 0\n"
            "fi\n"
            f'exec "{self.stat_path}" "$@"\n',
            encoding="utf-8",
        )
        stat_stub.chmod(0o755)
        return root, bin_dir, stat_value

    def run_rootfs_check(self, root, bin_dir, stat_value):
        function = extract_function(self.verify_text, "check_guard_rootfs")
        harness = (
            "set -euo pipefail\n"
            "ERRORS=0\n"
            'pass() { echo "  PASS $1"; }\n'
            'fail() { echo "  FAIL $1"; ERRORS=$((ERRORS+1)); }\n' + function + f'check_guard_rootfs "{root}"\n'
            'exit "$ERRORS"\n'
        )
        run_env = dict(os.environ)
        run_env["PATH"] = f"{bin_dir}:{run_env['PATH']}"
        run_env["FAKE_STAT_VALUE"] = stat_value
        return subprocess.run(
            ["bash", "-c", harness],
            capture_output=True,
            text=True,
            env=run_env,
        )

    def test_accepts_valid_rootfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, bin_dir, stat_value = self.make_rootfs(tmp)
            result = self.run_rootfs_check(root, bin_dir, stat_value)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS boot guard capability marker present", result.stdout)
            self.assertIn("PASS cardputer-adb updates config.txt and tryboot.txt", result.stdout)
            self.assertIn("PASS plymouth-halt.service masked", result.stdout)
            self.assertIn("PASS plymouth-kexec.service masked", result.stdout)

    def test_rejects_wrong_marker_content_or_mode(self):
        for marker, stat_value in (("0\n", "0:0 644"), ("1\n", "0:0 600"), ("1\n", "1000:1000 644")):
            with self.subTest(marker=marker, stat_value=stat_value), tempfile.TemporaryDirectory() as tmp:
                root, bin_dir, value = self.make_rootfs(tmp, marker=marker, stat_value=stat_value)
                result = self.run_rootfs_check(root, bin_dir, value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FAIL boot guard capability marker", result.stdout)

    def test_rejects_old_adb_helper_without_tryboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, bin_dir, stat_value = self.make_rootfs(tmp, helper=OLD_ADB_HELPER)
            result = self.run_rootfs_check(root, bin_dir, stat_value)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL cardputer-adb missing or does not update tryboot.txt", result.stdout)

    def test_rejects_adb_helper_that_only_touches_config(self):
        helper = VALID_ADB_HELPER.replace('for cfg in "$CONFIG_TXT" "$TRYBOOT_TXT"; do', 'for cfg in "$CONFIG_TXT"; do')
        with tempfile.TemporaryDirectory() as tmp:
            root, bin_dir, stat_value = self.make_rootfs(tmp, helper=helper)
            result = self.run_rootfs_check(root, bin_dir, stat_value)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL cardputer-adb missing or does not update tryboot.txt", result.stdout)

    def test_rejects_each_unmasked_plymouth_service(self):
        for unit in PLYMOUTH_UNITS:
            with self.subTest(unit=unit), tempfile.TemporaryDirectory() as tmp:
                root, bin_dir, stat_value = self.make_rootfs(tmp, skip_units=(unit,))
                result = self.run_rootfs_check(root, bin_dir, stat_value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"FAIL {unit} not masked", result.stdout)


if __name__ == "__main__":
    unittest.main()
