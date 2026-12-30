import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUN_SCRIPT = REPO_ROOT / "export-image" / "03-cyw43439-coexistence" / "01-run.sh"
VERIFY_IMAGE = REPO_ROOT / "tools" / "verify-image.sh"
SOURCE_REL = Path("usr/lib/firmware/cypress/cyfmac43439-sdio.txt")
LINK_REL = Path("usr/lib/firmware/brcm/brcmfmac43439-sdio.raspberrypi,0-compute-module.txt")
TARGET_REL = Path("usr/lib/firmware/updates/brcm/brcmfmac43439-sdio.raspberrypi,0-compute-module.txt")

DEFAULT_NVRAM = (
    "# synthetic nvram\n"
    "# btc_mode=0\n"
    "# btc_params8=0x0\n"
    "manfid=0x2d0\n"
    "btc_mode=0\n"
    "bt_default_ant=0\n"
    "tempbased_duty_cycle_en=0"
)

DEFAULT_EXPECTED = (
    "# synthetic nvram\n"
    "# btc_mode=0\n"
    "# btc_params8=0x0\n"
    "manfid=0x2d0\n"
    "btc_mode=1\n"
    "btc_params8=0x4e20\n"
    "btc_params1=0x7530\n"
    "bt_default_ant=0\n"
    "tempbased_duty_cycle_en=0"
)


class Cyw43439NvramTests(unittest.TestCase):
    def make_rootfs(self, content=DEFAULT_NVRAM, link_target="../cypress/cyfmac43439-sdio.txt"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "root"
        root.mkdir()
        source = root / SOURCE_REL
        source.parent.mkdir(parents=True)
        source.write_text(content, encoding="utf-8")
        link = root / LINK_REL
        link.parent.mkdir(parents=True)
        os.symlink(link_target, link)
        os.symlink("usr/lib", root / "lib")
        return root

    def run_script(self, rootfs=None):
        env = os.environ.copy()
        if rootfs is None:
            env.pop("ROOTFS_DIR", None)
        else:
            env["ROOTFS_DIR"] = str(rootfs)
        return subprocess.run([str(RUN_SCRIPT)], env=env, capture_output=True, text=True)

    def test_script_is_executable(self):
        self.assertTrue(RUN_SCRIPT.is_file())
        self.assertTrue(os.access(RUN_SCRIPT, os.X_OK))

    def test_generates_override_and_preserves_source(self):
        root = self.make_rootfs()
        source_bytes = (root / SOURCE_REL).read_bytes()
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        target = root / TARGET_REL
        self.assertTrue(target.is_file())
        self.assertFalse(target.is_symlink())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(target.parent.parent.stat().st_mode), 0o755)
        self.assertEqual(target.read_text(encoding="utf-8"), DEFAULT_EXPECTED)
        self.assertTrue((root / "lib").is_symlink())
        self.assertEqual(
            (root / "lib" / "firmware/updates/brcm" / TARGET_REL.name).read_text(encoding="utf-8"),
            DEFAULT_EXPECTED,
        )
        self.assertEqual((root / SOURCE_REL).read_bytes(), source_bytes)
        self.assertTrue((root / LINK_REL).is_symlink())
        self.assertEqual(os.readlink(root / LINK_REL), "../cypress/cyfmac43439-sdio.txt")

    def test_is_idempotent(self):
        root = self.make_rootfs()
        self.assertEqual(self.run_script(root).returncode, 0)
        target = root / TARGET_REL
        first = target.read_bytes()
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(target.read_bytes(), first)

    def test_btc_mode_at_eof_without_newline(self):
        root = self.make_rootfs("manfid=0x2d0\nbtc_mode=0")
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (root / TARGET_REL).read_text(encoding="utf-8"),
            "manfid=0x2d0\nbtc_mode=1\nbtc_params8=0x4e20\nbtc_params1=0x7530\n",
        )

    def test_replaces_existing_parameters_once(self):
        root = self.make_rootfs("btc_mode=0\nbtc_params1=0x1\nbtc_params8=0x2\nfoo=bar\n")
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (root / TARGET_REL).read_text(encoding="utf-8"),
            "btc_mode=1\nbtc_params1=0x7530\nbtc_params8=0x4e20\nfoo=bar\n",
        )

    def test_absolute_symlink_is_resolved_inside_rootfs(self):
        root = self.make_rootfs(link_target="/usr/lib/firmware/cypress/cyfmac43439-sdio.txt")
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((root / TARGET_REL).read_text(encoding="utf-8"), DEFAULT_EXPECTED)

    def test_symlink_escaping_rootfs_fails(self):
        root = self.make_rootfs(link_target="../../../../../etc/hostname")
        (root / "etc").mkdir()
        (root / "etc" / "hostname").write_text(DEFAULT_NVRAM, encoding="utf-8")
        outside = root.parent / "etc"
        outside.mkdir()
        (outside / "hostname").write_text(DEFAULT_NVRAM, encoding="utf-8")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("escapes rootfs", result.stderr)
        self.assertFalse((root / TARGET_REL).exists())

    def test_missing_source_fails(self):
        root = self.make_rootfs()
        (root / SOURCE_REL).unlink()
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / TARGET_REL).exists())

    def test_empty_source_fails(self):
        root = self.make_rootfs("")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / TARGET_REL).exists())

    def test_missing_btc_mode_fails(self):
        root = self.make_rootfs("manfid=0x2d0\n")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / TARGET_REL).exists())

    def test_duplicate_btc_mode_fails(self):
        root = self.make_rootfs("btc_mode=0\nbtc_mode=0\n")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / TARGET_REL).exists())

    def test_duplicate_parameter_fails(self):
        root = self.make_rootfs("btc_mode=0\nbtc_params8=0x1\nbtc_params8=0x2\n")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / TARGET_REL).exists())

    def test_permissions_ignore_umask(self):
        root = self.make_rootfs()
        old_umask = os.umask(0o077)
        try:
            result = self.run_script(root)
        finally:
            os.umask(old_umask)
        self.assertEqual(result.returncode, 0, result.stderr)
        target = root / TARGET_REL
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(target.parent.parent.stat().st_mode), 0o755)

    def test_replaces_existing_target_symlink_without_following(self):
        root = self.make_rootfs()
        target = root / TARGET_REL
        target.parent.mkdir(parents=True)
        sentinel = root / "sentinel.txt"
        sentinel.write_text("keep\n", encoding="utf-8")
        os.symlink(sentinel.resolve(), target)
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), DEFAULT_EXPECTED)

    def test_failed_replace_leaves_no_temp_file(self):
        root = self.make_rootfs()
        target = root / TARGET_REL
        target.mkdir(parents=True)
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(target.is_dir())
        self.assertEqual(list(target.parent.glob(".nvram-*.tmp")), [])

    def test_leading_whitespace_managed_line_fails(self):
        root = self.make_rootfs("btc_mode=0\n btc_mode=0\n")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / TARGET_REL).exists())

    def test_requires_rootfs_dir(self):
        result = self.run_script(None)
        self.assertNotEqual(result.returncode, 0)


VERIFY_NVRAM_REL = TARGET_REL.as_posix()
KERNEL_VERSION = "6.18.39+rpt-rpi-v8"
VALID_OVERRIDE = "manfid=0x2d0\nbtc_mode=1\nbtc_params8=0x4e20\nbtc_params1=0x7530\n"


class Cyw43439VerifyImageTests(unittest.TestCase):
    def make_ext4(self, files=None, modes=None, dirs=(), symlinks=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "root"
        root.mkdir()
        for rel in dirs:
            (root / rel).mkdir(parents=True, exist_ok=True)
        for rel, content in (files or {}).items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            path.chmod(0o644)
        for rel, mode in (modes or {}).items():
            (root / rel).chmod(mode)
        for rel, target in (symlinks or {}).items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, path)
        image = Path(tmp.name) / "root.ext4"
        subprocess.run(
            ["mke2fs", "-q", "-F", "-t", "ext4", "-O", "^has_journal", "-d", str(root), str(image), "4096"],
            check=True,
            capture_output=True,
        )
        return tmp, image

    def run_verify_check(self, files=None, modes=None, dirs=None, symlinks=None):
        verify_text = VERIFY_IMAGE.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^check_cyw43439_nvram_image\(\) \{\n.*?^\}\n", verify_text)
        self.assertIsNotNone(match, "verify-image.sh has no check_cyw43439_nvram_image()")
        if files is None:
            files = {VERIFY_NVRAM_REL: VALID_OVERRIDE}
        if dirs is None:
            dirs = (f"usr/lib/modules/{KERNEL_VERSION}",)
        if symlinks is None:
            symlinks = {"lib": "usr/lib"}
        tmp, image = self.make_ext4(files, modes=modes, dirs=dirs, symlinks=symlinks)
        harness = (
            "set -euo pipefail\n"
            "ERRORS=0\n"
            'pass() { echo "  OK $1"; }\n'
            'fail() { echo "  FAIL $1"; ERRORS=$((ERRORS+1)); }\n'
            + match.group(0)
            + f"check_cyw43439_nvram_image '{image}'\n"
            'exit "$ERRORS"\n'
        )
        return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)

    def assert_check_fails(self, result, message="FAIL "):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(message, result.stdout, result.stdout + result.stderr)

    def test_verify_image_syntax(self):
        self.assertTrue(VERIFY_IMAGE.is_file())
        result = subprocess.run(["bash", "-n", str(VERIFY_IMAGE)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_main_calls_check_once(self):
        text = VERIFY_IMAGE.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"\bcheck_cyw43439_nvram_image\b", text)), 2)
        calls = re.findall(r'(?m)^check_cyw43439_nvram_image "\$TMPDIR/root\.ext4"$', text)
        self.assertEqual(len(calls), 1)

    def test_accepts_valid_override(self):
        result = self.run_verify_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_accepts_comments_and_extra_keys(self):
        content = "# comment btc_mode=0\nmanfid=0x2d0\n" + VALID_OVERRIDE
        result = self.run_verify_check({VERIFY_NVRAM_REL: content})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rejects_missing_override(self):
        result = self.run_verify_check({})
        self.assert_check_fails(result)
        self.assertIn("empty or unreadable", result.stdout)

    def test_rejects_empty_override(self):
        result = self.run_verify_check({VERIFY_NVRAM_REL: ""})
        self.assert_check_fails(result)
        self.assertIn("empty or unreadable", result.stdout)

    def test_rejects_wrong_mode(self):
        for mode in (0o600, 0o755):
            with self.subTest(mode=oct(mode)):
                result = self.run_verify_check(modes={VERIFY_NVRAM_REL: mode})
                self.assert_check_fails(result, "FAIL brcmfmac43439 NVRAM override")

    def test_rejects_invalid_managed_lines(self):
        cases = {
            "duplicate_btc_mode": VALID_OVERRIDE + "btc_mode=0\n",
            "duplicate_param": VALID_OVERRIDE + "btc_params8=0x1\n",
            "leading_whitespace": VALID_OVERRIDE + " btc_mode=0\n",
            "spaced_equals": VALID_OVERRIDE.replace("btc_mode=1\n", "btc_mode = 1\n"),
            "wrong_param_value": VALID_OVERRIDE.replace("0x4e20", "0x4e21"),
        }
        for name, content in cases.items():
            with self.subTest(name=name):
                result = self.run_verify_check({VERIFY_NVRAM_REL: content})
                self.assert_check_fails(result)

    def test_rejects_symlink_or_directory_override(self):
        symlink_result = self.run_verify_check(
            {"usr/lib/firmware/updates/brcm/real.txt": VALID_OVERRIDE},
            symlinks={"lib": "usr/lib", VERIFY_NVRAM_REL: "real.txt"},
        )
        self.assert_check_fails(symlink_result, "FAIL brcmfmac43439 NVRAM override")
        dir_result = self.run_verify_check(
            {},
            dirs=(f"usr/lib/modules/{KERNEL_VERSION}", VERIFY_NVRAM_REL),
        )
        self.assert_check_fails(dir_result, "FAIL brcmfmac43439 NVRAM override")

    def test_rejects_versioned_shadow(self):
        for suffix in ("", ".xz", ".zst"):
            with self.subTest(suffix=suffix or "plain"):
                shadow = (
                    f"usr/lib/firmware/updates/{KERNEL_VERSION}/brcm/"
                    f"brcmfmac43439-sdio.raspberrypi,0-compute-module.txt{suffix}"
                )
                result = self.run_verify_check(
                    {VERIFY_NVRAM_REL: VALID_OVERRIDE, shadow: ""},
                )
                self.assert_check_fails(result, "FAIL higher-priority versioned NVRAM override")

    def test_rejects_shadow_for_second_kernel_version(self):
        other = "6.18.40+rpt-rpi-v8"
        shadow = f"usr/lib/firmware/updates/{other}/brcm/brcmfmac43439-sdio.raspberrypi,0-compute-module.txt.xz"
        result = self.run_verify_check(
            {VERIFY_NVRAM_REL: VALID_OVERRIDE, shadow: ""},
            dirs=(f"usr/lib/modules/{KERNEL_VERSION}", f"usr/lib/modules/{other}"),
        )
        self.assert_check_fails(result, "FAIL higher-priority versioned NVRAM override")

    def test_rejects_unknown_kernel_version(self):
        result = self.run_verify_check({VERIFY_NVRAM_REL: VALID_OVERRIDE}, dirs=("usr/lib",))
        self.assert_check_fails(result, "FAIL cannot determine kernel version")


if __name__ == "__main__":
    unittest.main()
