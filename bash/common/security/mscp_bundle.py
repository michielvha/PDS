"""Provision the complete independently verified macOS Security Compliance Project source."""

import argparse
import io
import json
import os
import re
import sys
import tarfile
from pathlib import Path

from artifacts import TrustedDirectory, stage_verified_tree, verify_source_tree
from dependencies import MAX_ASSET_BYTES, load_release_manifest, stage_release_asset


MAX_TREE_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 2048
PATH_COMPONENT = re.compile(r"[A-Za-z0-9._+-]+")


def path_parts(path):
    parts = tuple(path.split("/"))
    if not all(part not in ("", ".", "..") and PATH_COMPONENT.fullmatch(part) for part in parts):
        raise ValueError("Unsafe mSCP source archive member path")
    return parts


def read_bundle(manifest, source_id, archive_directory):
    source = manifest.repositories.get(source_id)
    if source is None or source_id not in ("mscp-26", "mscp-27") or source["repository"] != "usnistgov/macos_security":
        raise ValueError("Unexpected mSCP source repository identity")
    pin = manifest.require_repository_archive(source_id)
    with TrustedDirectory(archive_directory) as directory:
        data = pin.verify(directory.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES))
    lock = source["archive"]
    root = "macos_security-" + source["commit"]
    files, aliases = {}, {}
    directories, seen = {()}, set()
    directory_count, total_bytes = 0, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for member in archive:
            parts = path_parts(member.name)
            folded = tuple(part.casefold() for part in parts)
            if parts[0] != root or folded in seen or len(seen) >= MAX_ENTRIES:
                raise ValueError("Unexpected or duplicate mSCP source archive member")
            seen.add(folded)
            relative = parts[1:]
            directories.update(relative[:depth] for depth in range(len(relative)))
            if member.isdir():
                directories.add(relative)
                directory_count += 1
            elif member.isfile() and relative:
                total_bytes += member.size
                if not 0 <= member.size <= MAX_TREE_BYTES or total_bytes > MAX_TREE_BYTES:
                    raise ValueError("mSCP source archive exceeds its expanded size limit")
                with archive.extractfile(member) as stream:
                    content = stream.read(member.size + 1)
                if len(content) != member.size:
                    raise ValueError("Incomplete mSCP source archive member")
                files[relative] = (content, bool(member.mode & 0o100))
            elif member.issym() and len(relative) == 1:
                aliases[relative[0]] = member.linkname
            else:
                raise ValueError("Unsupported mSCP source archive member type")
    if (len(files) + len(aliases) != lock["files"] or directory_count != lock["directories"] or aliases != lock["aliases"]
            or any(entry in directories for entry in files)):
        raise ValueError("mSCP source archive differs from the verified Git tree inventory")
    for record in source["files"]:
        file_pin = manifest.require_repository_file(source_id, record["path"])
        if path_parts(record["path"]) not in files:
            raise ValueError("Pinned mSCP source file is missing")
        file_pin.verify(files[path_parts(record["path"])][0])
    # The 27 release has three backward-compatible directory aliases. Their
    # exact targets were verified against the pinned Git object tree. Materialize
    # copies so the private staged source tree never follows symbolic links.
    for alias, target in aliases.items():
        target_parts = path_parts(target)
        alias_parts = path_parts(alias)
        if len(alias_parts) != 1 or alias_parts in directories or alias_parts in files or target_parts not in directories:
            raise ValueError("Invalid mSCP source directory alias")
        for parts in list(directories):
            if parts[:len(target_parts)] == target_parts:
                directories.add(alias_parts + parts[len(target_parts):])
        for parts, content in list(files.items()):
            if parts[:len(target_parts)] == target_parts:
                files[alias_parts + parts[len(target_parts):]] = content
    if sum(len(content) for content, _ in files.values()) > MAX_TREE_BYTES or len(files) + len(directories) > MAX_ENTRIES:
        raise ValueError("Materialized mSCP source exceeds the verified tree limit")
    return {"files": files, "directories": directories}


def provision(directory, source_id, *, offline=None):
    manifest = load_release_manifest()
    pin = manifest.require_repository_archive(source_id)
    with TrustedDirectory(directory, private=True) as trusted:
        existing = set(os.listdir(trusted.fd))
    if pin.asset_name not in existing:
        stage_release_asset(pin, directory, offline=offline)
    bundle = read_bundle(manifest, source_id, directory)
    tree = Path(directory).absolute() / source_id
    if source_id in existing:
        verify_source_tree(bundle, tree, max_file_bytes=MAX_TREE_BYTES)
    else:
        with stage_verified_tree(bundle, directory, source_id, max_file_bytes=MAX_TREE_BYTES):
            pass
    return {"id": source_id, "release": pin.release, "commit": pin.commit,
            "archive_sha256": pin.sha256, "source_files": manifest.repositories[source_id]["archive"]["files"],
            "materialized_files": len(bundle["files"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_id", choices=("mscp-26", "mscp-27"))
    parser.add_argument("directory")
    parser.add_argument("--offline")
    options = parser.parse_args()
    try:
        print(json.dumps(provision(options.directory, options.source_id, offline=options.offline), indent=2))
        return 0
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f"PDS security mSCP: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
