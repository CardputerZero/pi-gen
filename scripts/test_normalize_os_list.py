import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from normalize_os_list import FALLBACK_TAG, MIN_LATEST_TAG, normalize_os_list


def image(tag, *, alias=False, beta=False):
    return {
        "name": "CardputerZero OS (Trixie arm64)",
        "description": "Debian Trixie arm64 desktop for CardputerZero. (建议)",
        "tag": tag,
        "release_date": f"{tag[:4]}-{tag[4:6]}-{tag[6:8]}",
        "is_prerelease": beta,
        "url": "https://example.com/cardputerzero-trixie-arm64-" + ("stable" if alias else tag) + ".img.xz",
        "extract_sha256": "preserve checksum",
    }


class NormalizeTests(unittest.TestCase):
    def setUp(self):
        self.other = {"name": "CM4StackOS", "url": "https://example.com/cm4stack.img.xz"}
        self.entries = [
            image(MIN_LATEST_TAG, alias=True), image(FALLBACK_TAG),
            image("20261118-100933-3b0e6f6", beta=True), image(MIN_LATEST_TAG),
            self.other,
        ]

    def test_normalize(self):
        data = {"imager": {"devices": []}, "os_list": self.entries}
        self.assertEqual(normalize_os_list(data), MIN_LATEST_TAG)
        self.assertEqual([e.get("tag") for e in data["os_list"]], [MIN_LATEST_TAG, FALLBACK_TAG, None])
        for e in data["os_list"][:2]:
            self.assertNotIn("建议", e["description"])
            self.assertNotIn("stable.img.xz", e["url"])
            self.assertEqual(e["extract_sha256"], "preserve checksum")
        self.assertEqual(data["os_list"][2], self.other)
        self.assertEqual(data["imager"], {"devices": []})
        snapshot = copy.deepcopy(data)
        normalize_os_list(data)
        self.assertEqual(data, snapshot)

    def test_future_stable_replaces_latest(self):
        future = "20261203-000000-abcdef0"
        data = {"os_list": self.entries + [image(future)]}
        self.assertEqual(normalize_os_list(data), future)
        self.assertEqual([e.get("tag") for e in data["os_list"]], [future, FALLBACK_TAG, None])

    def test_missing_fallback_does_not_mutate(self):
        data = {"os_list": [image(MIN_LATEST_TAG), self.other]}
        original = copy.deepcopy(data)
        with self.assertRaises(ValueError):
            normalize_os_list(data)
        self.assertEqual(data, original)

    def test_missing_versioned_current_does_not_mutate(self):
        data = {"os_list": [image(MIN_LATEST_TAG, alias=True), image(FALLBACK_TAG)]}
        original = copy.deepcopy(data)
        with self.assertRaises(ValueError):
            normalize_os_list(data)
        self.assertEqual(data, original)

    def test_release_script_ignores_beta_and_publishes_future_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "os-list.json"
            manifest.write_text(json.dumps({"os_list": self.entries}), encoding="utf-8")
            script = Path(__file__).with_name("update_os_list.py")

            def publish(tag, beta):
                subprocess.run([
                    sys.executable, str(script), "--json", str(manifest),
                    "--tag", tag, "--release-date", "2026-12-03",
                    "--is-prerelease", str(beta).lower(), "--release-url", "https://example.com",
                    "--oss-filename", f"cardputerzero-trixie-arm64-{tag}.img.xz",
                    "--download-size", "123", "--download-sha256", "hash1",
                    "--extract-size", "456", "--extract-sha256", "hash2",
                ], check=True, capture_output=True)
                return json.loads(manifest.read_text(encoding="utf-8"))["os_list"]

            self.assertEqual([e.get("tag") for e in publish("20261203-000000-abcdef0", True)],
                             [MIN_LATEST_TAG, FALLBACK_TAG, None])
            future = "20261203-111111-abcdef0"
            self.assertEqual([e.get("tag") for e in publish(future, False)],
                             [future, FALLBACK_TAG, None])


if __name__ == "__main__":
    unittest.main()
