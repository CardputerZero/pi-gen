import re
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
        match = re.search(r"(?ms)^REQUIRED_MODULES=\(\n.*?^done\n", verify_text)
        self.assertIsNotNone(match, "verify-image.sh has no required module check block")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            extra = root / "lib" / "modules" / KVER / "extra"
            extra.mkdir(parents=True)
            for module in modules:
                (extra / module).write_bytes(b"\x7fELF" + module.encode() + b"\0" * 32)
            image = Path(tmp) / "root.ext4"
            subprocess.run(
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
                check=True,
                capture_output=True,
            )
            harness = (
                "set -euo pipefail\n"
                "ERRORS=0\n"
                'pass() { echo "  OK $1"; }\n'
                'fail() { echo "  FAIL $1"; ERRORS=$((ERRORS + 1)); }\n'
                f"TMPDIR='{tmp}'\n" + match.group(0) + 'exit "$ERRORS"\n'
            )
            return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)

    def test_accepts_renamed_m5_battery_modules(self):
        result = self.run_module_check(NEW_BATTERY_MODULES + OTHER_MODULES)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK m5_bq27xxx_battery.ko", result.stdout)
        self.assertIn("OK m5_bq27xxx_battery_i2c.ko", result.stdout)

    def test_accepts_legacy_battery_module_names(self):
        result = self.run_module_check(LEGACY_BATTERY_MODULES + OTHER_MODULES)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK bq27xxx_battery.ko", result.stdout)
        self.assertIn("OK bq27xxx_battery_i2c.ko", result.stdout)

    def test_rejects_missing_battery_modules(self):
        result = self.run_module_check(OTHER_MODULES)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        failures = [line for line in result.stdout.splitlines() if "FAIL " in line]
        self.assertEqual(len(failures), 2, result.stdout)
        self.assertTrue(any("bq27xxx_battery" in line for line in failures), result.stdout)

    def test_rejects_missing_other_module(self):
        modules = NEW_BATTERY_MODULES + tuple(m for m in OTHER_MODULES if m != "m5ioe1.ko")
        result = self.run_module_check(modules)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FAIL m5ioe1.ko MISSING", result.stdout)


if __name__ == "__main__":
    unittest.main()
