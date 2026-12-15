#!/usr/bin/env python3
import os
import sys
import tempfile
from pathlib import Path, PurePosixPath

SOURCE_REL = "usr/lib/firmware/brcm/brcmfmac43439-sdio.raspberrypi,0-compute-module.txt"
TARGET_DIR_REL = "usr/lib/firmware/updates/brcm"
TARGET_NAME = "brcmfmac43439-sdio.raspberrypi,0-compute-module.txt"
VALUES = {
    "btc_mode": "1",
    "btc_params8": "0x4e20",
    "btc_params1": "0x7530",
}
PARAMS = ("btc_params8", "btc_params1")


class NvramError(Exception):
    pass


def split_eol(line):
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def active_key(body):
    stripped = body.lstrip()
    if stripped.startswith("#"):
        return None
    for key in VALUES:
        if body.startswith(key + "="):
            return key
        if stripped.startswith(key + "="):
            raise NvramError(f"managed key line has leading whitespace: {body!r}")
    return None


def resolve_in_root(root, relpath):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise NvramError(f"rootfs is not a directory: {root}")
    stack = []
    queue = list(PurePosixPath(relpath).parts)
    hops = 0
    while queue:
        part = queue.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                raise NvramError(f"{relpath} escapes rootfs")
            stack.pop()
            continue
        candidate = root.joinpath(*stack, part)
        if candidate.is_symlink():
            hops += 1
            if hops > 40:
                raise NvramError(f"too many symlinks resolving {relpath}")
            target = os.readlink(candidate)
            target_parts = [p for p in PurePosixPath(target).parts if p != "/"]
            if target.startswith("/"):
                stack = []
            queue = target_parts + queue
            continue
        stack.append(part)
    result = root.joinpath(*stack)
    try:
        result.relative_to(root)
    except ValueError as exc:
        raise NvramError(f"{relpath} escapes rootfs") from exc
    return result


def verify(text):
    counts = {key: 0 for key in VALUES}
    for line in text.splitlines():
        key = active_key(line)
        if key is None:
            continue
        if line != f"{key}={VALUES[key]}":
            raise NvramError(f"unexpected active line in generated NVRAM: {line!r}")
        counts[key] += 1
    for key in VALUES:
        if counts[key] != 1:
            raise NvramError(f"expected exactly one active {key} line, found {counts[key]}")


def transform(text):
    lines = text.splitlines(keepends=True)
    if not lines:
        raise NvramError("source NVRAM is empty")
    counts = {key: 0 for key in VALUES}
    for line in lines:
        body, _ = split_eol(line)
        key = active_key(body)
        if key is not None:
            counts[key] += 1
    if counts["btc_mode"] != 1:
        raise NvramError(f"expected exactly one btc_mode line, found {counts['btc_mode']}")
    for key in PARAMS:
        if counts[key] > 1:
            raise NvramError(f"expected at most one {key} line, found {counts[key]}")
    missing = [key for key in PARAMS if counts[key] == 0]
    out = []
    for line in lines:
        body, eol = split_eol(line)
        key = active_key(body)
        if key is None:
            out.append(line)
            continue
        if key == "btc_mode":
            if missing and eol == "":
                eol = "\n"
            out.append(f"{key}={VALUES[key]}{eol}")
            for param in missing:
                out.append(f"{param}={VALUES[param]}\n")
            continue
        out.append(f"{key}={VALUES[key]}{eol}")
    result = "".join(out)
    verify(result)
    return result


def write_target(root, text):
    target_dir = resolve_in_root(root, TARGET_DIR_REL)
    old_umask = os.umask(0o022)
    try:
        target_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    finally:
        os.umask(old_umask)
    if not target_dir.is_dir():
        raise NvramError(f"target directory is not a directory: {target_dir}")
    os.chmod(target_dir, 0o755)
    target = target_dir / TARGET_NAME
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target_dir, prefix=".nvram-", suffix=".tmp", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(text.encode("utf-8"))
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def run(root_arg):
    if not root_arg:
        raise NvramError("ROOTFS_DIR is required")
    rootfs = Path(root_arg)
    try:
        if not rootfs.is_dir():
            raise NvramError(f"ROOTFS_DIR is not a directory: {root_arg}")
        source = resolve_in_root(rootfs, SOURCE_REL)
        if not source.is_file():
            raise NvramError(f"source NVRAM not found: {source}")
        try:
            text = source.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise NvramError(f"cannot read source NVRAM {source}: {exc}") from exc
        result = transform(text)
        write_target(rootfs, result)
    except OSError as exc:
        raise NvramError(f"cannot update NVRAM under {root_arg}: {exc}") from exc


def main(argv):
    if len(argv) != 2:
        print("ERROR: usage: update_nvram.py ROOTFS_DIR", file=sys.stderr)
        return 2
    try:
        run(argv[1])
    except NvramError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
