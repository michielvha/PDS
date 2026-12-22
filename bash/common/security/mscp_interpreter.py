"""Provision the exact relocatable, private macOS mSCP Python interpreter."""

import argparse
import io
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
from pathlib import Path

from artifacts import TrustedDirectory, stage_verified_tree, verify_source_tree
from dependencies import MAX_ASSET_BYTES, load_release_manifest, stage_release_asset


PYTHON_VERSION = "3.14.11"
MAX_TREE_BYTES = 128 * 1024 * 1024
MAX_ENTRIES = 4096
PATH_COMPONENT = re.compile(r"[A-Za-z0-9._+-]+")


def interpreter_pin():
    if platform.system() != "Darwin" or platform.machine() not in ("arm64", "x86_64"):
        raise ValueError("An explicitly matched native Apple architecture is required")
    architecture = "arm64" if platform.machine() == "arm64" else "x64"
    return load_release_manifest().require_asset(f"mscp-python-macos-{architecture}")


def read_bundle(pin, directory):
    if pin.id not in ("mscp-python-macos-arm64", "mscp-python-macos-x64") or pin.repository != "astral-sh/python-build-standalone":
        raise ValueError("Expected the pinned relocatable macOS Python distribution")
    with TrustedDirectory(directory) as trusted:
        raw = pin.verify(trusted.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES))
    files, aliases, directories, seen = {}, {}, {()}, set()
    total_bytes = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r|gz") as archive:
        for member in archive:
            parts = tuple(member.name.split("/"))
            folded = tuple(part.casefold() for part in parts)
            if (parts[0] != "python" or not all(part not in ("", ".", "..") and PATH_COMPONENT.fullmatch(part) for part in parts)
                    or folded in seen or len(seen) >= MAX_ENTRIES):
                raise ValueError("Unsafe or duplicate relocatable Python archive path")
            seen.add(folded)
            relative = parts[1:]
            directories.update(relative[:depth] for depth in range(len(relative)))
            if member.isdir():
                directories.add(relative)
            elif member.isfile() and relative:
                total_bytes += member.size
                if not 0 <= member.size <= MAX_TREE_BYTES or total_bytes > MAX_TREE_BYTES:
                    raise ValueError("Relocatable Python archive exceeds its verified size limit")
                with archive.extractfile(member) as stream:
                    content = stream.read(member.size + 1)
                if len(content) != member.size:
                    raise ValueError("Incomplete relocatable Python archive member")
                files[relative] = (content, bool(member.mode & 0o100))
            elif member.issym() and relative and member.linkname not in (".", "..") and PATH_COMPONENT.fullmatch(member.linkname):
                aliases[relative] = relative[:-1] + (member.linkname,)
            else:
                raise ValueError("Unsupported relocatable Python archive member type")
    if any(entry in directories for entry in (*files, *aliases)):
        raise ValueError("A relocatable Python file conflicts with a directory")
    # The verified upstream archives contain only same-directory aliases. Copy
    # their regular target bytes so the private installed tree has no links.
    for alias, target in aliases.items():
        if target not in files:
            raise ValueError("The relocatable Python alias has no regular archive target")
        files[alias] = files[target]
    if sum(len(content) for content, _ in files.values()) > MAX_TREE_BYTES:
        raise ValueError("Expanded relocatable Python alias inventory exceeds its limit")
    if ("bin", "python3.14") not in files or not files[("bin", "python3.14")][1]:
        raise ValueError("The pinned native Python entry point is missing")
    return {"files": files, "directories": directories}


def verify_runtime(directory, pin=None):
    pin = pin or interpreter_pin()
    bundle = read_bundle(pin, directory)
    root = Path(directory).absolute() / "python"
    verify_source_tree(bundle, root, max_file_bytes=MAX_TREE_BYTES)
    interpreter = root / "bin/python3.14"
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "HOME": str(directory), "TMPDIR": str(directory)}
    command = [str(interpreter), "-I", "-B", "-c", "import json,platform; print(json.dumps([platform.python_version(),platform.machine()]))"]
    result = subprocess.run(command, cwd=directory, env=environment, capture_output=True, timeout=30, check=False, umask=0o077)
    if result.returncode or json.loads(result.stdout) != [PYTHON_VERSION, platform.machine()]:
        raise ValueError("Native private Python runtime does not match the pinned version and architecture")
    verify_source_tree(bundle, root, max_file_bytes=MAX_TREE_BYTES)
    return interpreter


def provision(directory, *, offline=None):
    pin = interpreter_pin()
    with TrustedDirectory(directory, private=True) as trusted:
        try:
            pin.verify(trusted.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES))
        except FileNotFoundError:
            stage_release_asset(pin, trusted.path, offline=offline)
        bundle = read_bundle(pin, trusted.path)
        if "python" not in os.listdir(trusted.fd):
            with stage_verified_tree(bundle, trusted.path, "python", max_file_bytes=MAX_TREE_BYTES):
                pass
        return verify_runtime(trusted.path, pin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--offline")
    parser.add_argument("--verify", action="store_true")
    options = parser.parse_args()
    try:
        path = verify_runtime(options.directory) if options.verify else provision(options.directory, offline=options.offline)
        print(path)
        return 0
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        print(f"PDS security private Python: {type(error).__name__}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
