import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFY_IMAGE = REPO_ROOT / "tools" / "verify-image.sh"
KVER = "6.18.39+rpt-rpi-v8"

NEW_BATTERY_MODULES = ("m5_bq27xxx_battery.ko", "m5_bq27xxx_battery_i2c.ko")
LEGACY_BATTERY_MODULES = ("bq27xxx_battery.ko", "bq27xxx_battery_i2c.ko")
OTHER_MODULES = (
    "m5ioe1.ko",
    "tca8418_keypad_m5stack.ko",
    "es8389_m5stack.ko",
    "pwm_bl_m5stack.ko",
    "st7789v_m5stack.ko",
)


class VerifyImageModulesTests(unittest.TestCase):
    def test_script_syntax_and_executable(self):
        self.assertTrue(VERIFY_IMAGE.is_file(), f"missing script: {VERIFY_IMAGE}")
        self.assertTrue(VERIFY_IMAGE.stat().st_mode & 0o111, "script must be executable")
        result = subprocess.run(["bash", "-n", str(VERIFY_IMAGE)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_module_check(self, modules):
        verify_text = VERIFY_IMAGE.read_text(encoding="utf-8")
        fail_fn = re.search(r"^fail\(\) \{[^\n]*\}\n", verify_text, re.MULTILINE)
        pass_fn = re.search(r"^pass\(\) \{[^\n]*\}\n", verify_text, re.MULTILINE)
        module_block = re.search(r"(?ms)^REQUIRED_MODULES=\(\n.*?^done\n", verify_text)
        exit_block = re.search(r"(?ms)^if \[ \$ERRORS -eq 0 \]; then\n.*?^fi\s*\Z", verify_text)
        self.assertIsNotNone(fail_fn, "verify-image.sh has no fail() definition")
        self.assertIsNotNone(pass_fn, "verify-image.sh has no pass() definition")
        self.assertIsNotNone(module_block, "verify-image.sh has no required module check block")
        self.assertIsNotNone(exit_block, "verify-image.sh has no exit summary block")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            extra = root / "lib" / "modules" / KVER / "extra"
            extra.mkdir(parents=True)
            for module in modules:
                (extra / module).write_bytes(b"\x7fELF" + module.encode() + b"\0" * 32)
            image = Path(tmp) / "root.ext4"
            mkfs = subprocess.run(
                [
                    "mke2fs",
                    "-q",
                    "-F",
                    "-t",
                    "ext4",
                    "-O",
                    "^has_journal",
                    "-d",
                    str(root),
                    str(image),
                    "4096",
                ],
                capture_output=True,
                text=True,
            )
            if mkfs.returncode != 0:
                self.fail(f"mke2fs failed ({mkfs.returncode}): {mkfs.stderr.strip()}")
            harness = (
                "set -euo pipefail\n"
                "ERRORS=0\n"
                f"TMPDIR={shlex.quote(tmp)}\n"
                + fail_fn.group(0)
                + pass_fn.group(0)
                + module_block.group(0)
                + exit_block.group(0)
            )
            return subprocess.run(
                ["bash", "-c", harness],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )

    def test_accepts_renamed_m5_battery_modules(self):
        result = self.run_module_check(NEW_BATTERY_MODULES + OTHER_MODULES)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("✓ m5_bq27xxx_battery.ko (", result.stdout)
        self.assertIn("✓ m5_bq27xxx_battery_i2c.ko (", result.stdout)

    def test_accepts_legacy_battery_module_names(self):
        result = self.run_module_check(LEGACY_BATTERY_MODULES + OTHER_MODULES)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("✓ bq27xxx_battery.ko (", result.stdout)
        self.assertIn("✓ bq27xxx_battery_i2c.ko (", result.stdout)

    def test_rejects_missing_battery_modules(self):
        result = self.run_module_check(OTHER_MODULES)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        failures = [line.strip() for line in result.stdout.splitlines() if line.startswith("  ✗ ")]
        self.assertEqual(
            failures,
            [
                "✗ bq27xxx_battery.ko or m5_bq27xxx_battery.ko MISSING",
                "✗ bq27xxx_battery_i2c.ko or m5_bq27xxx_battery_i2c.ko MISSING",
            ],
            result.stdout,
        )

    def test_rejects_missing_other_module(self):
        for module in OTHER_MODULES:
            with self.subTest(module=module):
                modules = NEW_BATTERY_MODULES + tuple(m for m in OTHER_MODULES if m != module)
                result = self.run_module_check(modules)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                failures = [line.strip() for line in result.stdout.splitlines() if line.startswith("  ✗ ")]
                self.assertEqual(failures, [f"✗ {module} MISSING"], result.stdout)


if __name__ == "__main__":
    unittest.main()
