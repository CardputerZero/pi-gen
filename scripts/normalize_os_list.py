#!/usr/bin/env python3
"""Keep exactly one latest stable and one pinned fallback CardputerZero entry."""

import argparse
import json
import re

FALLBACK_TAG = "20260929-070146-5f4c44f"
MIN_LATEST_TAG = "20261119-094529-3b0e6f6"
TAG_PATTERN = re.compile(r"\d{8}-\d{6}-[0-9a-f]+")


def is_cardputerzero_entry(entry):
    return any("cardputerzero" in str(entry.get(k, "")).lower() for k in ("name", "url"))


def normalize_os_list(data):
    """Preserve unrelated entries; fail closed if either required image is absent."""
    other_entries = []
    stable_by_tag = {}
    for entry in data["os_list"]:
        if not is_cardputerzero_entry(entry):
            other_entries.append(entry)
            continue
        tag = entry.get("tag", "")
        if entry.get("is_prerelease") is not False or not TAG_PATTERN.fullmatch(tag):
            continue
        # Select immutable, versioned URLs only; never select mutable alias entries.
        if not str(entry.get("url", "")).endswith(f"-arm64-{tag}.img.xz"):
            continue
        cleaned = dict(entry)
        cleaned["description"] = re.sub(
            r"\s*\((?:建议|推荐|Recommended)\)", "", entry.get("description", ""), flags=re.IGNORECASE
        ).strip()
        stable_by_tag[tag] = cleaned

    latest_tag = max(stable_by_tag, default="")
    if latest_tag < MIN_LATEST_TAG:
        raise ValueError(f"Missing current stable image (at least {MIN_LATEST_TAG})")
    if FALLBACK_TAG not in stable_by_tag:
        raise ValueError(f"Missing pinned fallback image: {FALLBACK_TAG}")
    data["os_list"] = [stable_by_tag[latest_tag], stable_by_tag[FALLBACK_TAG]] + other_entries
    return latest_tag


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", required=True, help="Manifest path (read and overwrite)")
    args = parser.parse_args()
    with open(args.json, encoding="utf-8") as f:
        data = json.load(f)
    latest_tag = normalize_os_list(data)
    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"Current stable: {latest_tag}\nPinned fallback: {FALLBACK_TAG}")


if __name__ == "__main__":
    main()
