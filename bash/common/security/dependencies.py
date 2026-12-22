"""Pinned third-party release identities and verified artifact acquisition.

Acquiring a release verifies its published bytes. Platform qualification and
permission to execute a tool are separate checks made by the provider adapter.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import resource
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

from artifacts import TrustedDirectory


MAX_ASSET_BYTES = 512 * 1024 * 1024
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SAFE_ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")


@dataclass(frozen=True)
class ReleaseAsset:
    id: str
    repository: str
    release: str
    sha256: str
    filename: str
    source: str
    commit: str = ""
    source_path: str = ""
    blob: str = ""
    authenticode_sha256: str = ""

    def __post_init__(self):
        if not SAFE_ID.fullmatch(self.id) or not REPOSITORY.fullmatch(self.repository):
            raise ValueError("Invalid upstream release identity")
        if not SAFE_ID.fullmatch(self.release) or not re.fullmatch(r"[a-f0-9]{64}", self.sha256):
            raise ValueError("Expected an exact release and SHA-256 pin")
        if self.source not in ("github-release", "cisofy-release", "github-raw", "github-archive"):
            raise ValueError("Unsupported upstream release source")
        if self.source == "cisofy-release" and self.repository != "CISOfy/lynis":
            raise ValueError("Unexpected CISOfy release repository")
        if self.source == "github-raw":
            if (not re.fullmatch(r"[a-f0-9]{40}", self.commit)
                    or not re.fullmatch(r"[a-f0-9]{40}", self.blob)
                    or not all(SAFE_ID.fullmatch(part) for part in self.source_path.split("/"))
                    or self.filename != self.source_path.split("/")[-1]):
                raise ValueError("Invalid pinned Git file identity")
            if self.authenticode_sha256 and not re.fullmatch(r"[a-f0-9]{64}", self.authenticode_sha256):
                raise ValueError("Invalid pinned Authenticode certificate identity")
        elif self.source == "github-archive":
            if not re.fullmatch(r"[a-f0-9]{40}", self.commit) or self.source_path or self.blob or self.authenticode_sha256:
                raise ValueError("Invalid pinned Git source archive identity")
        elif self.commit or self.source_path or self.blob or self.authenticode_sha256:
            raise ValueError("Unexpected Git file identity on a release asset")
        if not SAFE_ASSET.fullmatch(self.asset_name):
            raise ValueError("Invalid upstream asset filename")

    @property
    def asset_name(self):
        version = self.release.removeprefix("v")
        return self.filename.replace("{version}", version)

    @property
    def url(self):
        if self.source == "github-raw":
            return f"https://raw.githubusercontent.com/{self.repository}/{self.commit}/{self.source_path}"
        if self.source == "github-archive":
            return f"https://codeload.github.com/{self.repository}/tar.gz/{self.commit}"
        if self.source == "cisofy-release":
            return f"https://downloads.cisofy.com/lynis/{self.asset_name}"
        return f"https://github.com/{self.repository}/releases/download/{self.release}/{quote(self.asset_name)}"

    def verify(self, content):
        if len(content) > MAX_ASSET_BYTES:
            raise ValueError(f"{self.id}: release asset exceeds the acquisition limit")
        if hashlib.sha256(content).hexdigest() != self.sha256:
            raise ValueError(f"{self.id}: release does not match the pinned SHA-256")
        if self.source == "github-raw":
            git_header = f"blob {len(content)}\0".encode("ascii")
            identity = hashlib.sha1(git_header + content, usedforsecurity=False).hexdigest()
            if identity != self.blob:
                raise ValueError(f"{self.id}: source does not match the pinned Git blob")
        return content


@dataclass(frozen=True)
class ReleaseManifest:
    assets: dict
    repositories: dict
    unqualified: dict
    references: dict = field(default_factory=dict)

    def require_repository_file(self, source_id, source_path):
        source = self.repositories.get(source_id)
        if source is None:
            raise ValueError(f"No independently pinned source repository: {source_id}")
        matches = [record for record in source.get("files", []) if record["path"] == source_path]
        if len(matches) != 1:
            raise ValueError(f"No independently pinned repository file: {source_path}")
        record = matches[0]
        return ReleaseAsset(
            id=source_id, repository=source["repository"], release=source["release"],
            sha256=record["sha256"], filename=source_path.split("/")[-1], source="github-raw",
            commit=source["commit"], source_path=source_path, blob=record["blob"],
            authenticode_sha256=record.get("authenticode_sha256", ""),
        )

    def require_asset(self, asset_id):
        if asset_id not in self.assets:
            raise ValueError(f"No independently pinned release asset: {asset_id}")
        return self.assets[asset_id]

    def require_repository_archive(self, source_id):
        source = self.repositories.get(source_id)
        if source is None or "archive" not in source:
            raise ValueError(f"No independently pinned source archive: {source_id}")
        return ReleaseAsset(id=source_id, repository=source["repository"], release=source["release"],
                            sha256=source["archive"]["sha256"], filename=f"{source_id}-{source['commit']}.tar.gz",
                            source="github-archive", commit=source["commit"])


def load_release_manifest(data_directory=None):
    """Read the installed source lock from a verified directory."""
    path = data_directory or Path(__file__).absolute().parent / "data"
    with TrustedDirectory(path) as directory:
        manifest = json.loads(directory.read("source-lock.json"))
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported source lock schema")
    assets = {}
    for record in manifest["assets"]:
        pin = ReleaseAsset(**record)
        if pin.id in assets:
            raise ValueError(f"Duplicate release identity: {pin.id}")
        assets[pin.id] = pin
    repositories = {}
    for record in manifest["repositories"]:
        if (set(record) - {"files", "archive"} != {"id", "source", "repository", "release", "commit"}
                or record["source"] != "github-tag"
                or not SAFE_ID.fullmatch(record["id"])
                or not REPOSITORY.fullmatch(record["repository"])
                or not SAFE_ID.fullmatch(record["release"])
                or not re.fullmatch(r"[a-f0-9]{40}", record["commit"])):
            raise ValueError("Invalid pinned source repository")
        if record["id"] in repositories or record["id"] in assets:
            raise ValueError(f"Duplicate source identity: {record['id']}")
        repositories[record["id"]] = record
    references = {}
    for record in manifest.get("references", []):
        if (set(record) != {"id", "source", "release", "sha256"} or record["source"] not in ("microsoft-sct-reference", "rpm-scap-reference")
                or not SAFE_ID.fullmatch(record["id"]) or not SAFE_ID.fullmatch(record["release"])
                or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"])):
            raise ValueError("Invalid pinned data-only reference identity")
        if record["id"] in assets or record["id"] in repositories or record["id"] in references:
            raise ValueError("Duplicate pinned source identity")
        references[record["id"]] = record
    unqualified = manifest["unqualified"]
    if set(unqualified).intersection(set(assets) | set(repositories) | set(references)):
        raise ValueError("Conflicting pinned and unqualified source identities")
    result = ReleaseManifest(assets, repositories, unqualified, references)
    for source_id, source in repositories.items():
        if "archive" in source:
            archive = source["archive"]
            if (set(archive) != {"sha256", "files", "directories", "aliases"}
                    or type(archive["files"]) is not int or type(archive["directories"]) is not int
                    or min(archive["files"], archive["directories"]) <= 0 or not isinstance(archive["aliases"], dict)):
                raise ValueError("Invalid pinned source archive inventory")
            result.require_repository_archive(source_id)
        for file in source.get("files", []):
            if set(file) - {"authenticode_sha256"} != {"path", "blob", "sha256"}:
                raise ValueError("Invalid pinned repository file record")
            result.require_repository_file(source_id, file["path"])
    return result


def stage_release_asset(pin, destination, *, offline=None, executable=False):
    """Copy verified release bytes into a private directory without execution.

    The caller selects a pin from the package's trusted manifest. A supplied
    offline directory is the only input source when offline mode is selected.
    """
    if offline is not None:
        with TrustedDirectory(offline) as source:
            content = source.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES)
    else:
        request = Request(pin.url, headers={"User-Agent": "PDS-security-compliance"})
        with urlopen(request, timeout=60) as response:
            content = response.read(MAX_ASSET_BYTES + 1)
    verified = pin.verify(content)
    with TrustedDirectory(destination, private=True) as directory:
        directory.write_new(pin.asset_name, verified, executable=executable)
    return pin.asset_name


def platform_jq_pin():
    system = platform.system()
    machine = platform.machine()
    platform_ids = {
        ("Linux", "x86_64"): "jq-linux-amd64",
        ("Linux", "aarch64"): "jq-linux-arm64",
        ("Linux", "arm64"): "jq-linux-arm64",
        ("Darwin", "x86_64"): "jq-macos-x64",
        ("Darwin", "arm64"): "jq-macos-arm64",
    }
    asset_id = platform_ids.get((system, machine))
    if asset_id is None:
        raise ValueError(f"Unsupported JSON tool platform: {system} {machine}")
    return load_release_manifest().require_asset(asset_id)


def stage_platform_jq(destination, *, offline=None):
    pin = platform_jq_pin()
    with TrustedDirectory(destination, private=True) as directory:
        try:
            content = directory.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES)
        except FileNotFoundError:
            pass
        else:
            pin.verify(content)
            info = os.stat(pin.asset_name, dir_fd=directory.fd, follow_symlinks=False)
            if stat.S_IMODE(info.st_mode) != 0o500:
                raise ValueError("Pinned jq executable has unsafe permissions")
            directory.verify()
            return pin.asset_name
    return stage_release_asset(pin, destination, offline=offline, executable=True)

def run_verified_jq(directory_path, arguments):
    """Verify the local binary again and execute that identity directly."""
    pin = platform_jq_pin()
    with TrustedDirectory(directory_path, private=True) as directory:
        descriptor = directory.open_input(pin.asset_name)
        try:
            before = os.fstat(descriptor)
            with os.fdopen(os.dup(descriptor), "rb") as stream:
                pin.verify(stream.read(MAX_ASSET_BYTES + 1))
            after = os.fstat(descriptor)
            current = os.stat(pin.asset_name, dir_fd=directory.fd, follow_symlinks=False)
            if (before.st_mtime_ns, before.st_size, before.st_mode) != (after.st_mtime_ns, after.st_size, after.st_mode):
                raise ValueError("Pinned jq executable changed during verification")
            if (current.st_dev, current.st_ino) != (after.st_dev, after.st_ino):
                raise ValueError("Pinned jq executable was replaced")
            if stat.S_IMODE(before.st_mode) != 0o500 or not stat.S_ISREG(before.st_mode):
                raise ValueError("Pinned jq executable has unsafe permissions")
            directory.verify()
            executable = str(directory.path / pin.asset_name)
            environment = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
            # Report input can contain private local evidence. Avoid core files
            # from a failed parser outside the protected assessment directory.
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            if os.execve in os.supports_fd:
                os.execve(descriptor, [executable, *arguments], environment)
            return subprocess.run([executable, *arguments], env=environment, check=False).returncode
        finally:
            os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description="Explicit acquisition and execution of PDS's pinned JSON tool")
    operations = parser.add_subparsers(dest="operation", required=True)
    install = operations.add_parser("stage-jq")
    install.add_argument("destination")
    install.add_argument("--offline")
    run = operations.add_parser("run-jq")
    run.add_argument("directory")
    run.add_argument("arguments", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        if options.operation == "stage-jq":
            print(stage_platform_jq(options.destination, offline=options.offline))
            return 0
        arguments = options.arguments
        if arguments and arguments[0] == "--":
            arguments = arguments[1:]
        return run_verified_jq(options.directory, arguments)
    except (OSError, ValueError) as error:
        print(f"PDS security dependency: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
