import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGE_DIR = REPO_ROOT / "stage2" / "05-cardputerzero"
RULE_FILE = STAGE_DIR / "files" / "70-cardputerzero-usb-autosuspend.rules"
STAGE_SCRIPT = STAGE_DIR / "04-run.sh"
VERIFY_IMAGE = REPO_ROOT / "tools" / "verify-image.sh"
RULE_REL = "etc/udev/rules.d/70-cardputerzero-usb-autosuspend.rules"
RULE_NAME = "70-cardputerzero-usb-autosuspend.rules"
EXPECTED_RULE = (
    'ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", '
    'ATTR{idVendor}=="0fe6", ATTR{idProduct}=="9900", '
    'TEST=="power/control", ATTR{power/control}="auto"'
)


class UsbAutosuspendRuleTests(unittest.TestCase):
    def test_rule_file_content(self):
        self.assertTrue(RULE_FILE.is_file(), f"missing rule file: {RULE_FILE}")
        self.assertFalse(RULE_FILE.stat().st_mode & 0o111, "rule file must not be executable")
        text = RULE_FILE.read_text(encoding="utf-8")
        self.assertNotIn("\r", text)
        self.assertTrue(text.endswith("\n"), "rule file must end with newline")
        active = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        self.assertEqual(active, [EXPECTED_RULE])

    def test_scripts_syntax_and_executable(self):
        for script in (STAGE_SCRIPT, VERIFY_IMAGE):
            with self.subTest(script=script.name):
                self.assertTrue(script.is_file(), f"missing script: {script}")
                self.assertTrue(script.stat().st_mode & 0o111, f"script must be executable: {script}")
                result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_rule_syntax_with_udevadm(self):
        udevadm = shutil.which("udevadm")
        if udevadm is None:
            self.skipTest("udevadm not installed")
        help_result = subprocess.run([udevadm, "verify", "--help"], capture_output=True, text=True)
        if help_result.returncode != 0:
            self.skipTest("udevadm verify not supported")
        result = subprocess.run([udevadm, "verify", str(RULE_FILE)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stage_script_installs_rule(self):
        self.assertTrue(STAGE_SCRIPT.stat().st_mode & 0o111, "stage script must be executable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("var", "usr/share/applications", "usr/bin", "etc/udev/rules.d"):
                (root / rel).mkdir(parents=True, exist_ok=True)
            env = dict(os.environ)
            env["ROOTFS_DIR"] = str(root)
            result = subprocess.run(
                [str(STAGE_SCRIPT)],
                cwd=STAGE_DIR,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            installed = root / RULE_REL
            self.assertTrue(installed.is_file(), f"rule not installed: {installed}")
            self.assertFalse(installed.is_symlink())
            self.assertEqual(stat.S_IMODE(installed.stat().st_mode), 0o644)
            self.assertEqual(installed.read_text(encoding="utf-8"), RULE_FILE.read_text(encoding="utf-8"))
            wrong_dir = root / "usr/lib/udev/rules.d" / RULE_NAME
            self.assertFalse(wrong_dir.exists(), "rule must be installed in /etc/udev/rules.d")

    def test_stage_script_fails_when_rules_dir_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("var", "usr/share/applications", "usr/bin"):
                (root / rel).mkdir(parents=True, exist_ok=True)
            env = dict(os.environ)
            env["ROOTFS_DIR"] = str(root)
            result = subprocess.run(
                [str(STAGE_SCRIPT)],
                cwd=STAGE_DIR,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((root / RULE_REL).exists())

    def make_ext4(self, files, modes=None, dirs=(), symlinks=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "root"
        root.mkdir()
        for rel in dirs:
            (root / rel).mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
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

    def run_usb_check(self, files, modes=None, dirs=(), symlinks=None, env=None):
        verify_text = VERIFY_IMAGE.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^check_usb_autosuspend_image\(\) \{\n.*?^\}\n", verify_text)
        self.assertIsNotNone(match, "verify-image.sh has no check_usb_autosuspend_image()")
        tmp, image = self.make_ext4(files, modes=modes, dirs=dirs, symlinks=symlinks)
        harness = (
            "set -euo pipefail\n"
            "ERRORS=0\n"
            'pass() { echo "  OK $1"; }\n'
            'fail() { echo "  FAIL $1"; ERRORS=$((ERRORS+1)); }\n'
            + match.group(0)
            + f"check_usb_autosuspend_image '{image}'\n"
            'exit "$ERRORS"\n'
        )
        run_env = dict(os.environ)
        if env:
            run_env.update(env)
        return subprocess.run(["bash", "-c", harness], env=run_env, capture_output=True, text=True)

    @staticmethod
    def previous_code_line(lines, line_number):
        index = line_number - 2
        while index >= 0:
            stripped = lines[index].strip()
            if stripped and not stripped.startswith("#"):
                return stripped
            index -= 1
        return None

    def test_verify_image_accepts_valid_rule(self):
        result = self.run_usb_check({RULE_REL: EXPECTED_RULE + "\n"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_accepts_rule_with_comment(self):
        content = "# CardputerZero built-in SR9900\n\n" + EXPECTED_RULE + "\n"
        result = self.run_usb_check({RULE_REL: content})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_main_calls_usb_check_once(self):
        text = VERIFY_IMAGE.read_text(encoding="utf-8")
        call = 'check_usb_autosuspend_image "$TMPDIR/root.ext4"'
        lines = text.splitlines()
        self.assertEqual(len(re.findall(r"\bcheck_usb_autosuspend_image\b", text)), 2)
        call_pattern = re.compile(r"^\s*check_usb_autosuspend_image(?:\s|$)")
        call_lines = [i for i, line in enumerate(lines, 1) if call_pattern.match(line)]
        self.assertEqual(len(call_lines), 1, f"expected one check call, found {len(call_lines)}")
        call_line = call_lines[0]
        self.assertEqual(lines[call_line - 1], call)
        definition_pattern = re.compile(r"^check_usb_autosuspend_image\(\) \{$")
        def_lines = [i for i, line in enumerate(lines, 1) if definition_pattern.match(line)]
        self.assertEqual(len(def_lines), 1, f"expected one check definition, found {len(def_lines)}")
        def_line = def_lines[0]
        extract_line = next(i for i, line in enumerate(lines, 1) if 'of="$TMPDIR/root.ext4"' in line)
        summary_line = next(i for i, line in enumerate(lines, 1) if "if [ $ERRORS -eq 0 ]; then" in line)
        self.assertGreater(call_line, extract_line)
        self.assertGreater(call_line, def_line)
        self.assertLess(call_line, summary_line)
        self.assertEqual(self.previous_code_line(lines, def_line), "fi")
        self.assertEqual(self.previous_code_line(lines, call_line), "}")

    def test_verify_image_checks_lite_image_too(self):
        lite_env = {"IMG": "cardputerzero-test-lite.img", "IS_LITE": "1"}
        missing = self.run_usb_check({}, env=lite_env)
        self.assert_usb_check_fails(missing)
        valid = self.run_usb_check({RULE_REL: EXPECTED_RULE + "\n"}, env=lite_env)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

    def assert_usb_check_fails(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FAIL udev:", result.stdout, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_rule(self):
        result = self.run_usb_check({})
        self.assert_usb_check_fails(result)

    def test_verify_image_rejects_wrong_mode(self):
        for mode in (0o600, 0o755):
            with self.subTest(mode=oct(mode)):
                result = self.run_usb_check({RULE_REL: EXPECTED_RULE + "\n"}, modes={RULE_REL: mode})
                self.assert_usb_check_fails(result)

    def test_verify_image_rejects_wrong_directory(self):
        result = self.run_usb_check({"usr/lib/udev/rules.d/" + RULE_NAME: EXPECTED_RULE + "\n"})
        self.assert_usb_check_fails(result)

    def test_verify_image_rejects_directory_at_rule_path(self):
        result = self.run_usb_check({}, dirs=(RULE_REL,))
        self.assert_usb_check_fails(result)

    def test_verify_image_rejects_symlink(self):
        result = self.run_usb_check(
            {"etc/udev/rules.d/real.rules": EXPECTED_RULE + "\n"},
            symlinks={RULE_REL: "real.rules"},
        )
        self.assert_usb_check_fails(result)

    def test_verify_image_rejects_invalid_rules(self):
        bad_rules = {
            "wrong_vendor": EXPECTED_RULE.replace('"0fe6"', '"0fe7"') + "\n",
            "wrong_product": EXPECTED_RULE.replace('"9900"', '"9901"') + "\n",
            "autosuspend_on": EXPECTED_RULE.replace('="auto"', '="on"') + "\n",
            "wrong_action": EXPECTED_RULE.replace('ACTION=="add"', 'ACTION=="bind"') + "\n",
            "wrong_subsystem": EXPECTED_RULE.replace('SUBSYSTEM=="usb"', 'SUBSYSTEM=="net"') + "\n",
            "missing_test": EXPECTED_RULE.replace(' TEST=="power/control",', "") + "\n",
            "attrs": EXPECTED_RULE.replace("ATTR{idVendor}", "ATTRS{idVendor}") + "\n",
            "uppercase_ids": EXPECTED_RULE.replace('"0fe6"', '"0FE6"') + "\n",
            "commented": "# " + EXPECTED_RULE + "\n",
            "extra_conflict": (
                EXPECTED_RULE
                + '\nACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="0fe6", '
                + 'ATTR{idProduct}=="9900", ATTR{power/control}="on"\n'
            ),
            "crlf": EXPECTED_RULE + "\r\n",
        }
        for name, rule in bad_rules.items():
            with self.subTest(name=name):
                result = self.run_usb_check({RULE_REL: rule})
                self.assert_usb_check_fails(result)


if __name__ == "__main__":
    unittest.main()
