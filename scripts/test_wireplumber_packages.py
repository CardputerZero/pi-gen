import hashlib
import os
import re
import shutil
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
ALSA_FIXED_NEWER = (
    "parent:set_managed_pending(id)\nparent:set_managed_pending(id)\nparent:store_managed_object(id, n)\n"
)
ALSA_OLD = "parent:set_managed_pending(id)\nparent:store_managed_object(id, node)\n"
ALSA_NO_STORE = "parent:set_managed_pending(id)\nparent:set_managed_pending(id)\n"
ALSA_DECOY_STORE = (
    "parent:set_managed_pending(id)\n"
    "parent:set_managed_pending(id)\n"
    "parent:store_managed_object(id, nil)\n"
    "parent:store_managed_object(id, device)\n"
)
VOLUME_CONF = "wireplumber.settings = {\n  device.routes.default-sink-volume = 0.216\n}\n"
PIN_CONF = "Package: wireplumber libwireplumber-0.5-0\nPin: version 0.5.8*\nPin-Priority: -1\n"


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
        root, result = self.run_stage_script_full(corrupt_artifact=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", (result.stdout + result.stderr).upper())
        self.assertFalse((root.parent / "apt.log").exists())
        leftovers = list((root / "var/tmp").glob("cardputerzero-wireplumber.*"))
        self.assertEqual(leftovers, [])

    def run_stage_script_full(
        self,
        installed_version="0.5.8-2",
        after_version="0.5.12-1~bpo13+1",
        after_lib_version=None,
        deb_arch="arm64",
        deb_version="0.5.12-1~bpo13+1",
        package_name="wireplumber",
        apt_rc="0",
        fail_primary=False,
        corrupt_artifact=False,
    ):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        root = base / "rootfs"
        root.mkdir()
        stage = base / "stage"
        (stage / "files").mkdir(parents=True)
        shutil.copy2(RUN_SCRIPT, stage / "00-run.sh")
        shutil.copy2(PREF, stage / "files" / "wireplumber.pref")
        artifacts = base / "artifacts"
        artifacts.mkdir()
        manifest_lines = []
        for filename in EXPECTED_PACKAGES:
            clean_content = f"fixture {filename}\n".encode()
            content = f"corrupted {filename}\n".encode() if corrupt_artifact else clean_content
            (artifacts / filename).write_bytes(content)
            manifest_lines.append(f"{hashlib.sha256(clean_content).hexdigest()}  {filename}")
        (stage / "files" / "wireplumber-packages.sha256").write_text(
            "\n".join(manifest_lines) + "\n",
            encoding="utf-8",
        )
        bin_dir = base / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text(
            "#!/bin/bash\n"
            "out=''\n"
            "url=''\n"
            "while [ $# -gt 0 ]; do\n"
            '  case "$1" in\n'
            '    -o) out="$2"; shift 2 ;;\n'
            "    --retry|--connect-timeout|--max-time) shift 2 ;;\n"
            "    --*) shift ;;\n"
            '    *) url="$1"; shift ;;\n'
            "  esac\n"
            "done\n"
            'if [ "${FAKE_FAIL_PRIMARY:-0}" = 1 ] && [[ "$url" != *"/snapshot.debian.org/"* ]]; then exit 22; fi\n'
            'cp "${FAKE_ARTIFACTS}/${url##*/}" "$out"\n',
            encoding="utf-8",
        )
        (bin_dir / "dpkg-deb").write_text(
            "#!/bin/bash\n"
            "deb=''\n"
            "field=''\n"
            'for a in "$@"; do\n'
            '  case "$a" in\n'
            '    *.deb) deb="$a" ;;\n'
            '    Package|Version|Architecture) field="$a" ;;\n'
            "  esac\n"
            "done\n"
            'base="${deb##*/}"\n'
            'case "$field" in\n'
            "  Package)\n"
            '    case "$base" in\n'
            '      wireplumber_*) echo "${FAKE_PACKAGE_NAME}" ;;\n'
            "      libwireplumber-*) echo libwireplumber-0.5-0 ;;\n"
            "    esac ;;\n"
            '  Version) echo "${FAKE_DEB_VERSION}" ;;\n'
            '  Architecture) echo "${FAKE_DEB_ARCH}" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        apt_log = base / "apt.log"
        (bin_dir / "apt-get").write_text(
            '#!/bin/bash\nprintf \'%s\\n\' "$*" >> "${FAKE_APT_LOG}"\nexit "${FAKE_APT_RC}"\n',
            encoding="utf-8",
        )
        (bin_dir / "dpkg-query").write_text(
            "#!/bin/bash\n"
            'case "$*" in\n'
            '  *libwireplumber*) echo "${FAKE_AFTER_LIB_VERSION:-${FAKE_AFTER_VERSION}}" ;;\n'
            '  *wireplumber*) echo "${FAKE_AFTER_VERSION}" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        for tool in ("curl", "dpkg-deb", "apt-get", "dpkg-query"):
            (bin_dir / tool).chmod(0o755)
        wrapper = base / "wrapper.sh"
        wrapper.write_text(
            "#!/bin/bash\n"
            "on_chroot() {\n"
            "  local input\n"
            "  input=$(cat)\n"
            '  case "$input" in\n'
            '    *"apt-get install"*)\n'
            "      input=$(printf '%s\\n' \"$input\" | sed \"s#cd '/var/tmp/#cd '${ROOTFS_DIR}/var/tmp/#\")\n"
            '      PATH="${FAKE_BIN}:${PATH}" bash -e <<< "$input"\n'
            "      ;;\n"
            "    *) printf '%s\\n' \"${FAKE_INSTALLED}\" ;;\n"
            "  esac\n"
            "}\n"
            "export -f on_chroot\n"
            'export ROOTFS_DIR="$1"\n'
            'exec "$2"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        env = dict(os.environ)
        env.update(
            {
                "PATH": f"{bin_dir}:{env['PATH']}",
                "LC_ALL": "C",
                "FAKE_BIN": str(bin_dir),
                "FAKE_ARTIFACTS": str(artifacts),
                "FAKE_INSTALLED": installed_version,
                "FAKE_AFTER_VERSION": after_version,
                "FAKE_AFTER_LIB_VERSION": after_lib_version or after_version,
                "FAKE_APT_LOG": str(apt_log),
                "FAKE_DEB_ARCH": deb_arch,
                "FAKE_DEB_VERSION": deb_version,
                "FAKE_PACKAGE_NAME": package_name,
                "FAKE_APT_RC": apt_rc,
                "FAKE_FAIL_PRIMARY": "1" if fail_primary else "0",
            }
        )
        env.pop("https_proxy", None)
        env.pop("http_proxy", None)
        result = subprocess.run(
            [str(wrapper), str(root), str(stage / "00-run.sh")],
            capture_output=True,
            text=True,
            env=env,
        )
        return root, result

    def test_run_script_installs_and_verifies_pinned_packages(self):
        root, result = self.run_stage_script_full()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Pinned package: wireplumber 0.5.12-1~bpo13+1 arm64", result.stdout)
        self.assertIn("Installed wireplumber version: 0.5.12-1~bpo13+1", result.stdout)
        self.assertTrue((root / "etc/apt/preferences.d/cardputerzero-wireplumber").is_file())
        leftovers = list((root / "var/tmp").glob("cardputerzero-wireplumber.*"))
        self.assertEqual(leftovers, [])
        apt_log = (root.parent / "apt.log").read_text(encoding="utf-8")
        self.assertIn("install -y --no-install-recommends", apt_log)
        self.assertIn("wireplumber_0.5.12-1~bpo13+1_arm64.deb", apt_log)
        self.assertIn("libwireplumber-0.5-0_0.5.12-1~bpo13+1_arm64.deb", apt_log)

    def test_run_script_installs_0_5_11(self):
        root, result = self.run_stage_script_full(installed_version="0.5.11-1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installed wireplumber version: 0.5.12-1~bpo13+1", result.stdout)
        self.assertTrue((root.parent / "apt.log").exists())

    def test_run_script_skips_exact_minimum_version(self):
        root, result = self.run_stage_script_full(installed_version="0.5.12")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skipping pinned", result.stdout)
        self.assertFalse((root.parent / "apt.log").exists())

    def test_run_script_installs_prerelease_below_minimum(self):
        root, result = self.run_stage_script_full(installed_version="0.5.12~rc1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installed wireplumber version: 0.5.12-1~bpo13+1", result.stdout)
        self.assertTrue((root.parent / "apt.log").exists())

    def test_run_script_installs_when_not_installed(self):
        root, result = self.run_stage_script_full(installed_version="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installed wireplumber version: 0.5.12-1~bpo13+1", result.stdout)
        self.assertTrue((root.parent / "apt.log").exists())

    def test_run_script_skips_newer_than_fixed_version(self):
        root, result = self.run_stage_script_full(installed_version="0.5.13-1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skipping pinned", result.stdout)
        self.assertFalse((root.parent / "apt.log").exists())

    def test_run_script_installs_buggy_boundary_version(self):
        root, result = self.run_stage_script_full(installed_version="0.5.10-2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installed wireplumber version: 0.5.12-1~bpo13+1", result.stdout)
        self.assertTrue((root.parent / "apt.log").exists())

    def test_run_script_falls_back_to_snapshot(self):
        root, result = self.run_stage_script_full(fail_primary=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Primary download failed", result.stdout)
        self.assertIn("Installed wireplumber version: 0.5.12-1~bpo13+1", result.stdout)

    def test_run_script_rejects_wrong_deb_architecture(self):
        root, result = self.run_stage_script_full(deb_arch="armhf")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected package metadata", result.stderr)
        self.assertFalse((root.parent / "apt.log").exists())
        self.assertEqual(list((root / "var/tmp").glob("cardputerzero-wireplumber.*")), [])

    def test_run_script_rejects_unexpected_package_name(self):
        root, result = self.run_stage_script_full(package_name="evil-package")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected package name", result.stderr)
        self.assertFalse((root.parent / "apt.log").exists())

    def test_run_script_rejects_wrong_deb_version(self):
        root, result = self.run_stage_script_full(deb_version="0.5.8-2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected package metadata", result.stderr)
        self.assertFalse((root.parent / "apt.log").exists())

    def test_run_script_rejects_post_install_version_mismatch(self):
        root, result = self.run_stage_script_full(after_version="0.5.11-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected 0.5.12-1~bpo13+1", result.stdout + result.stderr)
        self.assertEqual(list((root / "var/tmp").glob("cardputerzero-wireplumber.*")), [])

    def test_run_script_rejects_post_install_library_version_mismatch(self):
        root, result = self.run_stage_script_full(after_lib_version="0.5.11-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("libwireplumber-0.5-0", result.stdout + result.stderr)
        self.assertEqual(list((root / "var/tmp").glob("cardputerzero-wireplumber.*")), [])

    def test_run_script_rejects_apt_install_failure(self):
        root, result = self.run_stage_script_full(apt_rc="1")
        self.assertNotEqual(result.returncode, 0)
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

    def run_wireplumber_check(
        self,
        packages,
        alsa=ALSA_FIXED,
        volume=VOLUME_CONF,
        pin=PIN_CONF,
        is_lite="0",
    ):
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
        if pin is not None:
            files["etc/apt/preferences.d/cardputerzero-wireplumber"] = pin
        tmp, image = self.make_ext4(files)
        status = Path(tmp.name) / "dpkg_status"
        status.write_text(packages or "", encoding="utf-8")
        harness = (
            "set -euo pipefail\n"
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

    def test_verify_image_main_calls_wireplumber_check(self):
        text = VERIFY_IMAGE.read_text(encoding="utf-8")
        self.assertIn('check_wireplumber_image "$TMPDIR/root.ext4" "$TMPDIR/dpkg_status" "$IS_LITE"', text)

    def test_verify_image_rejects_buggy_desktop_version(self):
        packages = package_status("wireplumber", version="0.5.8-2") + package_status(
            "libwireplumber-0.5-0", version="0.5.8-2"
        )
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_older_than_fixed_version(self):
        packages = package_status("wireplumber", version="0.5.11-1") + package_status(
            "libwireplumber-0.5-0", version="0.5.11-1"
        )
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_old_wireplumber_with_new_library(self):
        packages = package_status("wireplumber", version="0.5.11-1") + package_status(
            "libwireplumber-0.5-0", version="0.5.12-1~bpo13+1"
        )
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_new_wireplumber_with_old_library(self):
        packages = package_status("wireplumber", version="0.5.12-1~bpo13+1") + package_status(
            "libwireplumber-0.5-0", version="0.5.8-2"
        )
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_accepts_exact_minimum_version(self):
        packages = package_status("wireplumber", version="0.5.12") + package_status(
            "libwireplumber-0.5-0", version="0.5.12"
        )
        result = self.run_wireplumber_check(packages)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_prerelease_below_minimum(self):
        packages = package_status("wireplumber", version="0.5.12~rc1") + package_status(
            "libwireplumber-0.5-0", version="0.5.12~rc1"
        )
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_accepts_newer_than_fixed_version(self):
        packages = package_status("wireplumber", version="0.5.13-1") + package_status(
            "libwireplumber-0.5-0", version="0.5.13-1"
        )
        result = self.run_wireplumber_check(packages)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_accepts_newer_without_legacy_checks(self):
        packages = package_status("wireplumber", version="0.5.13-1")
        result = self.run_wireplumber_check(packages, alsa=None, pin=None)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_accepts_exact_newer_series_version(self):
        packages = package_status("wireplumber", version="0.5.13")
        result = self.run_wireplumber_check(packages, alsa=None, pin=None)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_unconfigured_desktop_package(self):
        packages = package_status(
            "wireplumber",
            status="deinstall ok config-files",
        ) + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_library_package(self):
        result = self.run_wireplumber_check(package_status("wireplumber"))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_alsa_fix(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, alsa=ALSA_OLD)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_alsa_script(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, alsa=None)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_accepts_newer_alsa_variable_name(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, alsa=ALSA_FIXED_NEWER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_alsa_without_store_call(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, alsa=ALSA_NO_STORE)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_alsa_with_only_decoy_store_calls(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, alsa=ALSA_DECOY_STORE)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_default_volume_config(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, volume=None)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_commented_default_volume_config(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        commented = "# device.routes.default-sink-volume = 0.216\n"
        result = self.run_wireplumber_check(packages, volume=commented)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_wrong_default_volume_config(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        wrong = VOLUME_CONF.replace("0.216", "0.064")
        result = self.run_wireplumber_check(packages, volume=wrong)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_missing_apt_pin(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        result = self.run_wireplumber_check(packages, pin=None)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_rejects_bad_apt_pin(self):
        packages = package_status("wireplumber") + package_status("libwireplumber-0.5-0")
        bad_pins = (
            "Package: wireplumber libwireplumber-0.5-0\nPin: version 0.5.8*\nPin-Priority: 500\n",
            "Package: wireplumber libwireplumber-0.5-0\nPin: version 0.5.12*\nPin-Priority: -1\n",
            "Package: wireplumber\nPin: version 0.5.8*\nPin-Priority: -1\n",
            "Package: libwireplumber-0.5-0\nPin: version 0.5.8*\nPin-Priority: -1\n",
        )
        for bad_pin in bad_pins:
            with self.subTest(bad_pin=bad_pin):
                result = self.run_wireplumber_check(packages, pin=bad_pin)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_skips_wireplumber_on_lite_image(self):
        result = self.run_wireplumber_check("", alsa=None, pin=None, is_lite="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_image_lite_still_requires_default_volume_config(self):
        result = self.run_wireplumber_check("", alsa=None, pin=None, volume=None, is_lite="1")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
