"""Pinned third-party release identities and verified artifact acquisition.

Acquiring a release verifies its published bytes. Platform qualification and
permission to execute a tool are separate checks made by the provider adapter.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

from artifacts import TrustedDirectory


MAX_ASSET_BYTES = 512 * 1024 * 1024
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")


@dataclass(frozen=True)
class ReleaseAsset:
    id: str
    repository: str
    release: str
    sha256: str
    filename: str
    source: str

    def __post_init__(self):
        if not SAFE_ID.fullmatch(self.id) or not REPOSITORY.fullmatch(self.repository):
            raise ValueError("Invalid upstream release identity")
        if not SAFE_ID.fullmatch(self.release) or not re.fullmatch(r"[a-f0-9]{64}", self.sha256):
            raise ValueError("Expected an exact release and SHA-256 pin")
        if self.source not in ("github-release", "cisofy-release"):
            raise ValueError("Unsupported upstream release source")
        if self.source == "cisofy-release" and self.repository != "CISOfy/lynis":
            raise ValueError("Unexpected CISOfy release repository")
        if not SAFE_ID.fullmatch(self.asset_name):
            raise ValueError("Invalid upstream asset filename")

    @property
    def asset_name(self):
        version = self.release.removeprefix("v")
        return self.filename.replace("{version}", version)

    @property
    def url(self):
        if self.source == "cisofy-release":
            return f"https://downloads.cisofy.com/lynis/{self.asset_name}"
        return f"https://github.com/{self.repository}/releases/download/{self.release}/{self.asset_name}"

    def verify(self, content):
        if len(content) > MAX_ASSET_BYTES:
            raise ValueError(f"{self.id}: release asset exceeds the acquisition limit")
        if hashlib.sha256(content).hexdigest() != self.sha256:
            raise ValueError(f"{self.id}: release does not match the pinned SHA-256")
        return content


@dataclass(frozen=True)
class ReleaseManifest:
    assets: dict
    repositories: dict
    unqualified: dict

    def require_asset(self, asset_id):
        if asset_id not in self.assets:
            raise ValueError(f"No independently pinned release asset: {asset_id}")
        return self.assets[asset_id]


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
        if (set(record) != {"id", "source", "repository", "release", "commit"}
                or record["source"] != "github-tag"
                or not SAFE_ID.fullmatch(record["id"])
                or not REPOSITORY.fullmatch(record["repository"])
                or not SAFE_ID.fullmatch(record["release"])
                or not re.fullmatch(r"[a-f0-9]{40}", record["commit"])):
            raise ValueError("Invalid pinned source repository")
        if record["id"] in repositories or record["id"] in assets:
            raise ValueError(f"Duplicate source identity: {record['id']}")
        repositories[record["id"]] = record
    unqualified = manifest["unqualified"]
    if set(unqualified).intersection(assets) or set(unqualified).intersection(repositories):
        raise ValueError("Conflicting pinned and unqualified source identities")
    return ReleaseManifest(assets, repositories, unqualified)


def stage_release_asset(pin, destination, *, offline=None):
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
        directory.write_new(pin.asset_name, verified)
    return pin.asset_name
