"""Provision and qualify the checksum-pinned local Lynis release."""

import argparse
import io
import os
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

from artifacts import TrustedDirectory
from dependencies import MAX_ASSET_BYTES, load_release_manifest, stage_release_asset


MAX_TREE_BYTES = 16 * 1024 * 1024
MAX_TREE_ENTRIES = 512
PATH_COMPONENT = re.compile(r"[A-Za-z0-9+][A-Za-z0-9._+-]*")


def read_bundle(pin, archive_directory):
    """Validate every archive member before writing any tree contents.

    Lynis includes language aliases as relative symlinks. Copy the verified
    target bytes for those aliases so that the installed tree has no links.
    """
    if pin.id != "lynis":
        raise ValueError("Expected the pinned Lynis release")
    with TrustedDirectory(archive_directory) as directory:
        data = pin.verify(directory.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES))
    files = {}
    directories = {()}
    aliases = {}
    seen = set()
    total_bytes = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for member in archive:
            parts = tuple(member.name.split("/"))
            if (parts[0] != "lynis" or not all(PATH_COMPONENT.fullmatch(part) for part in parts)
                    or parts in seen or len(seen) >= MAX_TREE_ENTRIES):
                raise ValueError("Unsafe or duplicate Lynis archive member")
            seen.add(parts)
            relative = parts[1:]
            directories.update(relative[:depth] for depth in range(len(relative)))
            if member.isdir():
                directories.add(relative)
            elif member.isfile() and relative:
                total_bytes += member.size
                if not 0 <= member.size <= MAX_TREE_BYTES or total_bytes > MAX_TREE_BYTES:
                    raise ValueError("Lynis archive exceeds the expanded size limit")
                with archive.extractfile(member) as stream:
                    content = stream.read(member.size + 1)
                if len(content) != member.size:
                    raise ValueError("Incomplete Lynis archive member")
                files[relative] = (content, bool(member.mode & 0o100))
            elif (member.issym() and len(relative) == 3 and relative[:2] == ("db", "languages")
                    and PATH_COMPONENT.fullmatch(member.linkname)):
                aliases[relative] = relative[:2] + (member.linkname,)
            else:
                raise ValueError("Unsupported Lynis archive member type")
    if any(path in directories for path in (*files, *aliases)):
        raise ValueError("Lynis archive file conflicts with a directory")
    for alias, target in aliases.items():
        if target not in files:
            raise ValueError("Lynis language alias does not identify a regular member")
        files[alias] = files[target]
    if ("lynis",) not in files or not files[("lynis",)][1] or ("include", "consts") not in files:
        raise ValueError("Pinned Lynis entry point or includes are missing")
    return {"files": files, "directories": directories}


def stage_bundle(bundle, destination):
    """Create a fresh private tree from the fully verified archive bytes."""
    with TrustedDirectory(destination, private=True) as parent:
        root = parent.create_run("lynis")
    try:
        for parts in sorted(bundle["directories"] - {()}, key=lambda path: (len(path), path)):
            with TrustedDirectory(root.path.joinpath(*parts[:-1]), private=True) as directory:
                with directory.create_run(parts[-1]):
                    pass
        for parts, (content, executable) in sorted(bundle["files"].items()):
            with TrustedDirectory(root.path.joinpath(*parts[:-1]), private=True) as directory:
                directory.write_new(parts[-1], content, executable=executable)
        verify_bundle(bundle, root.path)
        return root
    except BaseException:
        root.close()
        raise


def verify_bundle(bundle, path):
    """Refuse altered file bytes, permissions, unexpected files or directories."""
    root = Path(path).absolute()
    directories = bundle["directories"]
    files = bundle["files"]
    for parts in directories:
        expected = {entry[-1] for entry in (*directories, *files) if entry and entry[:-1] == parts}
        with TrustedDirectory(root.joinpath(*parts), private=True) as directory:
            if set(os.listdir(directory.fd)) != expected:
                raise ValueError("Lynis tree differs from the verified release inventory")
            for entry in files:
                if entry[:-1] != parts:
                    continue
                content, executable = files[entry]
                actual = directory.read(entry[-1], max_bytes=MAX_TREE_BYTES)
                info = os.stat(entry[-1], dir_fd=directory.fd, follow_symlinks=False)
                if actual != content or stat.S_IMODE(info.st_mode) != (0o500 if executable else 0o600):
                    raise ValueError("Lynis tree file differs from its pinned identity")
            directory.verify()


def provision(directory, *, offline=None):
    """Explicitly acquire or locate the exact release and its private tree."""
    pin = load_release_manifest().require_asset("lynis")
    with TrustedDirectory(directory, private=True) as trusted:
        present = set(os.listdir(trusted.fd))
    if pin.asset_name not in present:
        stage_release_asset(pin, directory, offline=offline)
    bundle = read_bundle(pin, directory)
    tree = Path(directory).absolute() / "lynis"
    if "lynis" in present:
        verify_bundle(bundle, tree)
    else:
        with stage_bundle(bundle, directory):
            pass
    return tree


def qualify_version(directory):
    """Run only the pinned release's version query on the selected local OS."""
    pin = load_release_manifest().require_asset("lynis")
    bundle = read_bundle(pin, directory)
    tree = Path(directory).absolute() / "lynis"
    with TrustedDirectory(tree, private=True) as trusted:
        verify_bundle(bundle, trusted.path)
        trusted.verify()
        result = subprocess.run(
            ["/bin/sh", "./lynis", "--usecwd", "--version"], cwd=trusted.path,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
            capture_output=True, text=True, timeout=30, check=False,
        )
        if result.returncode or result.stdout.strip() != pin.release:
            diagnostic = (result.stderr or result.stdout).strip().replace("\n", " ")[:300]
            raise ValueError(f"Lynis version query did not match the pinned release (exit {result.returncode}): {diagnostic}")
    return pin.release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="operation", required=True)
    stage = operations.add_parser("stage")
    stage.add_argument("directory")
    stage.add_argument("--offline")
    version = operations.add_parser("version")
    version.add_argument("directory")
    options = parser.parse_args()
    try:
        if options.operation == "stage":
            print(provision(options.directory, offline=options.offline))
        else:
            print(qualify_version(options.directory))
        return 0
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        print(f"PDS security Lynis: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
