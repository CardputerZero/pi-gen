import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUN_SCRIPT = REPO_ROOT / "export-image" / "03-cyw43439-coexistence" / "01-run.sh"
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
        root = Path(tmp.name)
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
        (root / "etc" / "hostname").write_text("host\n", encoding="utf-8")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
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


if __name__ == "__main__":
    unittest.main()
