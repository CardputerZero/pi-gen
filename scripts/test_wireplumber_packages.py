import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGE_DIR = REPO_ROOT / "stage3" / "02-cardputerzero-wireplumber"
RUN_SCRIPT = STAGE_DIR / "00-run.sh"
MANIFEST = STAGE_DIR / "files" / "wireplumber-packages.sha256"
PREF = STAGE_DIR / "files" / "wireplumber.pref"
VERIFY_IMAGE = REPO_ROOT / "tools" / "verify-image.sh"
VERSION = "0.5.12-1~bpo13+1"

EXPECTED_PACKAGES = {
    "wireplumber_0.5.12-1~bpo13+1_arm64.deb": ("c5a9322f3821ef9612b359650362d0270e0cf6c6a6d2f19f8e6ecda1f3687731"),
    "libwireplumber-0.5-0_0.5.12-1~bpo13+1_arm64.deb": (
        "34191657066170413bb7710a58ee9894f86e0d6a7ed427b2a3a747610f86eb71"
    ),
}

ALSA_FIXED = "parent:set_managed_pending(id)\nparent:set_managed_pending(id)\nparent:store_managed_object(id, node)\n"
ALSA_OLD = "parent:set_managed_pending(id)\nparent:store_managed_object(id, node)\n"
VOLUME_CONF = "wireplumber.settings = {\n  device.routes.default-sink-volume = 0.216\n}\n"


def package_status(name, version="0.5.12-1~bpo13+1", status="install ok installed"):
    return f"Package: {name}\nStatus: {status}\nVersion: {version}\nArchitecture: arm64\n\n"


class WireplumberPackagesTests(unittest.TestCase):
    def test_manifest_pins_two_official_arm64_packages(self):
        self.assertTrue(MANIFEST.is_file(), f"missing manifest: {MANIFEST}")
        entries = {}
        for line in MANIFEST.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            self.assertEqual(len(parts), 2, f"bad manifest line: {line}")
            checksum, filename = parts
            self.assertRegex(checksum, r"^[0-9a-f]{64}$")
            self.assertIn("_arm64.deb", filename)
            entries[filename] = checksum
        self.assertEqual(entries, EXPECTED_PACKAGES)

    def test_apt_preferences_blocks_buggy_series_only(self):
        self.assertTrue(PREF.is_file(), f"missing pref: {PREF}")
        fields = {}
        for line in PREF.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
        self.assertEqual(
            fields.get("Package"),
            "wireplumber libwireplumber-0.5-0",
        )
        self.assertEqual(fields.get("Pin"), "version 0.5.8*")
        self.assertEqual(fields.get("Pin-Priority"), "-1")

    def test_run_script_is_executable_and_valid_bash(self):
        self.assertTrue(RUN_SCRIPT.is_file(), f"missing script: {RUN_SCRIPT}")
        self.assertTrue(RUN_SCRIPT.stat().st_mode & 0o111)
        result = subprocess.run(["bash", "-n", str(RUN_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        verify_syntax = subprocess.run(["bash", "-n", str(VERIFY_IMAGE)], capture_output=True, text=True)
        self.assertEqual(verify_syntax.returncode, 0, verify_syntax.stderr)

    def test_run_script_uses_pinned_sources_and_safe_install(self):
        self.assertTrue(RUN_SCRIPT.is_file(), f"missing script: {RUN_SCRIPT}")
        text = RUN_SCRIPT.read_text(encoding="utf-8")
        for required in (
            "https://deb.debian.org/debian/pool/main/w/wireplumber/",
            "https://snapshot.debian.org/archive/debian/20260101T000000Z/pool/main/w/wireplumber/",
            "sha256sum --check",
            "curl --fail --location --silent --show-error --retry 3",
            "dpkg-deb -f",
            "apt-get install -y --no-install-recommends",
            "dpkg --compare-versions",
            "trap 'rm -rf \"$DOWNLOAD_DIR\"' EXIT",
        ):
            self.assertIn(required, text)
        for forbidden in ("--allow-downgrades", "apt-mark hold"):
            self.assertNotIn(forbidden, text)

    def run_stage_script(self, installed_version, fake_curl_body=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "rootfs"
        root.mkdir()
        bin_dir = Path(tmp.name) / "bin"
        bin_dir.mkdir()
        wrapper = Path(tmp.name) / "wrapper.sh"
        wrapper.write_text(
            "#!/bin/bash\n"
            "on_chroot() {\n"
            "  local input\n"
            "  input=$(cat)\n"
            '  case "$input" in\n'
            f"    *\"dpkg-query -W -f='\\${{Version}}' wireplumber\"*) printf '%s\\n' '{installed_version}' ;;\n"
            '    *"apt-get install"*) echo "FAKE_CHROOT_INSTALL" >&2 ;;\n'
            '    *) echo "FAKE_CHROOT_UNEXPECTED: $input" >&2; exit 99 ;;\n'
            "  esac\n"
            "}\n"
            "export -f on_chroot\n"
            'export ROOTFS_DIR="$1"\n'
            'exec "$2"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        curl_log = Path(tmp.name) / "curl.log"
        if fake_curl_body is not None:
            fake_curl = bin_dir / "curl"
            fake_curl.write_text(
                f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> '{curl_log}'\n" + fake_curl_body,
                encoding="utf-8",
            )
            fake_curl.chmod(0o755)
        env = dict(os.environ)
        if fake_curl_body is not None:
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
        env.pop("https_proxy", None)
        env.pop("http_proxy", None)
        env["LC_ALL"] = "C"
        result = subprocess.run(
            [str(wrapper), str(root), str(RUN_SCRIPT)],
            capture_output=True,
            text=True,
            env=env,
        )
        return tmp, root, curl_log, result

    def test_run_script_skips_when_fixed_version_installed(self):
        tmp, root, curl_log, result = self.run_stage_script(
            "0.5.12-1~bpo13+1",
            "echo 'curl should not run' >&2\nexit 99\n",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skipping pinned", result.stdout)
        self.assertTrue((root / "etc/apt/preferences.d/cardputerzero-wireplumber").is_file())
        self.assertFalse(curl_log.exists(), curl_log.read_text(encoding="utf-8") if curl_log.exists() else "")

    def test_run_script_fails_and_cleans_up_when_downloads_fail(self):
        tmp, root, curl_log, result = self.run_stage_script(
            "0.5.8-2",
            "exit 22\n",
        )
        self.assertNotEqual(result.returncode, 0)
        urls = curl_log.read_text(encoding="utf-8")
        self.assertIn("https://deb.debian.org/debian/pool/main/w/wireplumber/", urls)
        self.assertIn("https://snapshot.debian.org/archive/debian/20260101T000000Z/", urls)
        leftovers = list((root / "var/tmp").glob("cardputerzero-wireplumber.*"))
        self.assertEqual(leftovers, [])

    def test_run_script_rejects_checksum_mismatch(self):
        tmp, root, curl_log, result = self.run_stage_script(
            "0.5.8-2",
            (
                "out=''\n"
                "while [ $# -gt 0 ]; do\n"
                '  case "$1" in -o) out="$2"; shift 2 ;;\n'
                "    *) shift ;;\n"
                "  esac\n"
                "done\n"
                'printf bad > "$out"\n'
            ),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", (result.stdout + result.stderr).upper())
        leftovers = list((root / "var/tmp").glob("cardputerzero-wireplumber.*"))
        self.assertEqual(leftovers, [])

    def make_ext4(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "root"
        root.mkdir()
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        image = Path(tmp.name) / "root.ext4"
        subprocess.run(
            ["mke2fs", "-q", "-F", "-t", "ext4", "-O", "^has_journal", "-d", str(root), str(image), "4096"],
            check=True,
            capture_output=True,
        )
        return tmp, image

    def run_wireplumber_check(self, packages, alsa=ALSA_FIXED, volume=VOLUME_CONF, is_lite="0"):
        verify_text = VERIFY_IMAGE.read_text(encoding="utf-8")
        match = re.search(
            r"(?ms)^check_wireplumber_image\(\) \{\n.*?^\}\n",
            verify_text,
        )
        self.assertIsNotNone(match, "verify-image.sh has no check_wireplumber_image()")
        files = {}
        if packages:
            files["var/lib/dpkg/status"] = packages
        if alsa is not None:
            files["usr/share/wireplumber/scripts/monitors/alsa.lua"] = alsa
        if volume is not None:
            files["etc/wireplumber/wireplumber.conf.d/50-cardputerzero-default-volume.conf"] = volume
        tmp, image = self.make_ext4(files)
        status = Path(tmp.name) / "dpkg_status"
        status.write_text(packages or "", encoding="utf-8")
        harness = (
            "set -u\n"
            "ERRORS=0\n"
            'pass() { echo "  OK $1"; }\n'
            'fail() { echo "  FAIL $1"; ERRORS=$((ERRORS+1)); }\n'
            + match.group(0)
            + f"check_wireplumber_image '{image}' '{status}' '{is_lite}'\n"
            'exit "$ERRORS"\n'
        )
        return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)

    def test_verify_image_accepts_fixed_desktop_packages(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_buggy_desktop_version(self):
        packages = package_status("wireplumber", version="0.5.8-2") + package_status(
            "libwireplumber-0.5-0", version="0.5.8-2"
        )
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_library_package(self):
        result = self.run_wireplumber_check(package_status("wireplumber"))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_alsa_fix(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, alsa=ALSA_OLD)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_default_volume_config(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, volume=None)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_skips_wireplumber_on_lite_image(self):
        result = self.run_wireplumber_check("", alsa=None, is_lite="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
