"""Acquire exact OpenSCAP distribution packages using signed APT metadata."""

import argparse
import hashlib
import io
import json
import platform
import re
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

from artifacts import TrustedDirectory
from dependencies import MAX_ASSET_BYTES


SOURCES = {
    ("ubuntu", "22.04"): ("https://archive.ubuntu.com/ubuntu", "jammy-updates", "universe", "ubuntu-archive-keyring.gpg"),
    ("ubuntu", "24.04"): ("https://archive.ubuntu.com/ubuntu", "noble", "universe", "ubuntu-archive-keyring.gpg"),
    ("debian", "12"): ("https://deb.debian.org/debian", "bookworm", "main", "debian-archive-keyring.gpg"),
    ("debian", "13"): ("https://deb.debian.org/debian", "trixie", "main", "debian-archive-keyring.pgp"),
}
PACKAGE_NAMES = {"libopenscap8", "libopenscap25", "libopenscap25t64", "libopenscap33", "openscap-common", "openscap-scanner"}
SHA256 = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class AptPackagePin:
    distribution: str
    release: str
    registry: str
    name: str
    version: str
    architecture: str
    sha256: str
    executable_sha256: str = ""

    def __post_init__(self):
        source = SOURCES.get((self.distribution, self.release))
        if source is None or self.name not in PACKAGE_NAMES or self.architecture not in ("amd64", "all"):
            raise ValueError("Unsupported OpenSCAP distribution package identity")
        url, suite, component, _ = source
        if self.registry != f"{url}?suite={suite}&components={component}&binaryArch=amd64":
            raise ValueError("Unexpected distribution package registry")
        if not re.fullmatch(r"[0-9][A-Za-z0-9.+~-]*", self.version):
            raise ValueError("Invalid exact package version")
        if self.sha256 and not SHA256.fullmatch(self.sha256):
            raise ValueError("Invalid distribution package checksum")
        if self.executable_sha256 and not SHA256.fullmatch(self.executable_sha256):
            raise ValueError("Invalid package executable checksum")

    @property
    def filename(self):
        return f"{self.name}_{self.version}_{self.architecture}.deb"


def load_lock(data_directory=None):
    path = data_directory or Path(__file__).absolute().parent / "data"
    with TrustedDirectory(path) as directory:
        data = json.loads(directory.read("apt-packages.json"))
    if data.get("schema_version") != 1:
        raise ValueError("Unsupported APT package lock schema")
    return data


def load_pins(data_directory=None):
    data = load_lock(data_directory)
    pins = [AptPackagePin(**record) for record in data["packages"]]
    identities = [(pin.distribution, pin.release, pin.name) for pin in pins]
    if len(identities) != len(set(identities)):
        raise ValueError("Duplicate distribution package identity")
    return pins


def paragraphs(text):
    """Return Debian control metadata fields without using continuation prose."""
    records = []
    fields = {}
    for line in text.splitlines() + [""]:
        if not line:
            if fields:
                records.append(fields)
                fields = {}
            continue
        if line.startswith((" ", "\t")):
            continue
        key, separator, value = line.partition(":")
        if not separator or key in fields:
            raise ValueError("Malformed or duplicate package metadata field")
        fields[key] = value.strip()
    return records


def resolve_metadata(pin, text):
    """Select one exact package record from an authenticated APT index."""
    records = [record for record in paragraphs(text) if (
        record.get("Package") == pin.name and record.get("Version") == pin.version
        and record.get("Architecture") == pin.architecture
    )]
    if len(records) != 1:
        raise ValueError("Expected one exact package version and architecture in signed metadata")
    record = records[0]
    digest = record.get("SHA256", "")
    filename = record.get("Filename", "")
    _, _, component, _ = SOURCES[(pin.distribution, pin.release)]
    if filename != f"pool/{component}/o/openscap/{pin.filename}" or not SHA256.fullmatch(digest):
        raise ValueError("Invalid package filename or checksum in signed metadata")
    if pin.sha256 and pin.sha256 != digest:
        raise ValueError("Signed package metadata differs from the independently pinned checksum")
    try:
        size = int(record.get("Size", ""))
    except ValueError as error:
        raise ValueError("Invalid package size in signed metadata") from error
    if not 0 < size <= MAX_ASSET_BYTES:
        raise ValueError("Package size exceeds the acquisition limit")
    return {"name": pin.name, "version": pin.version, "architecture": pin.architecture,
            "filename": pin.filename, "repository_path": filename, "sha256": digest, "size": size}


def verify_bytes(pin, content, metadata=None):
    expected = metadata["sha256"] if metadata is not None else pin.sha256
    if not expected:
        raise ValueError("No independently pinned checksum for this offline package")
    if pin.sha256 and expected != pin.sha256:
        raise ValueError("Package checksum differs from the independent pin")
    if len(content) > MAX_ASSET_BYTES or (metadata is not None and len(content) != metadata["size"]):
        raise ValueError("Package bytes differ from the expected size")
    if hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("Package bytes differ from the expected SHA-256")
    return content


def keyring_bytes(package_tar, filename):
    """Read the single public archive keyring from a verified package."""
    names = (f"./usr/share/keyrings/{filename}", f"usr/share/keyrings/{filename}")
    with tarfile.open(fileobj=io.BytesIO(package_tar), mode="r:") as archive:
        members = [member for member in archive if member.name in names]
        if len(members) != 1 or not members[0].isfile() or not 0 < members[0].size <= 1024 * 1024:
            raise ValueError("Pinned package does not contain one regular archive keyring")
        with archive.extractfile(members[0]) as stream:
            return stream.read()


def stage_keyring(directory, pin):
    url, _, _, keyring = SOURCES[(pin.distribution, pin.release)]
    candidates = [record for record in load_lock()["keyrings"]
                  if record["distribution"] == pin.distribution and pin.release in record["releases"]]
    if len(candidates) != 1:
        raise ValueError("Expected one exact distribution keyring pin")
    record = candidates[0]
    name = "ubuntu-keyring" if pin.distribution == "ubuntu" else "debian-archive-keyring"
    version = record["version"]
    if record["name"] != name or not re.fullmatch(r"[0-9][A-Za-z0-9.+~-]*", version) or not SHA256.fullmatch(record["sha256"]):
        raise ValueError("Invalid archive keyring package pin")
    filename = f"{name}_{version}_all.deb"
    request = Request(f"{url}/pool/main/{name[0]}/{name}/{filename}", headers={"User-Agent": "PDS-security-compliance"})
    with urlopen(request, timeout=60) as response:
        content = response.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024 or hashlib.sha256(content).hexdigest() != record["sha256"]:
        raise ValueError("Archive keyring package differs from the independently pinned SHA-256")
    directory.write_new(filename, content)
    package_tar = native_command(["/usr/bin/dpkg-deb", "--fsys-tarfile", str(directory.path / filename)], binary=True)
    # Debian 13 publishes the packet file under .pgp with .gpg as a link.
    # APT can use the same verified packet bytes as a private regular .gpg file.
    directory.write_new("archive-keyring.gpg", keyring_bytes(package_tar, keyring))
    return directory.path / "archive-keyring.gpg"


def apt_environment(directory, pin):
    """Build an isolated APT configuration with an independently pinned public keyring."""
    url, suite, component, _ = SOURCES[(pin.distribution, pin.release)]
    if any(character.isspace() or character in '"\\[],#' for character in str(directory.path)):
        raise ValueError("Unsupported APT metadata directory path")
    keyring_path = stage_keyring(directory, pin)
    for name in ("empty", "lists", "cache", "archives"):
        with directory.create_run(name):
            pass
    root = directory.path
    directory.write_new("status", b"")
    directory.write_new("sources.list", f"deb [arch=amd64 signed-by={keyring_path}] {url} {suite} {component}\n".encode())
    config = f'''Dir::Etc::parts "{root / 'empty'}";
Dir::Etc::main "/dev/null";
Dir::Etc::sourcelist "{root / 'sources.list'}";
Dir::Etc::sourceparts "{root / 'empty'}";
Dir::State::lists "{root / 'lists'}";
Dir::State::status "{root / 'status'}";
Dir::Cache "{root / 'cache'}";
Dir::Cache::archives "{root / 'archives'}";
Dir::Cache::pkgcache "";
Dir::Cache::srcpkgcache "";
APT::Architecture "amd64";
APT::Architectures {{ "amd64"; }};
APT::Get::AllowUnauthenticated "false";
APT::Update::Error-Mode "any";
Acquire::AllowInsecureRepositories "false";
Acquire::AllowDowngradeToInsecureRepositories "false";
Acquire::Languages "none";
Acquire::IndexTargets::deb::DEP-11::DefaultEnabled "false";
'''
    directory.write_new("apt.conf", config.encode())
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "APT_CONFIG": str(root / "apt.conf")}


def native_command(command, *, environment=None, timeout=180, binary=False):
    result = subprocess.run(command, env=environment or {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                            capture_output=True, text=not binary, timeout=timeout, check=False)
    if result.returncode:
        diagnostic = result.stderr.decode(errors="replace") if binary else result.stderr
        raise ValueError(f"Native package command failed (exit {result.returncode}): {diagnostic.strip()[-500:]}")
    return result.stdout


def acquire_online(pins, destination):
    with TrustedDirectory(destination, private=True) as directory:
        with directory.create_run("apt-metadata") as metadata_directory:
            environment = apt_environment(metadata_directory, pins[0])
            native_command(["/usr/bin/apt-get", "update"], environment=environment)
            acquired = []
            for pin in pins:
                output = native_command(["/usr/bin/apt-cache", "show", f"{pin.name}={pin.version}"], environment=environment)
                identity = resolve_metadata(pin, output)
                url = SOURCES[(pin.distribution, pin.release)][0] + "/" + identity["repository_path"]
                request = Request(url, headers={"User-Agent": "PDS-security-compliance"})
                with urlopen(request, timeout=60) as response:
                    content = response.read(MAX_ASSET_BYTES + 1)
                acquired.append((pin, verify_bytes(pin, content, identity), identity))
            metadata_directory.verify()
        for pin, content, _ in acquired:
            directory.write_new(pin.filename, content)
        directory.verify()
    return [identity for _, _, identity in acquired]


def acquire_offline(pins, source, destination):
    with TrustedDirectory(source) as offline:
        acquired = [(pin, verify_bytes(pin, offline.read(pin.filename, max_bytes=MAX_ASSET_BYTES))) for pin in pins]
    with TrustedDirectory(destination, private=True) as directory:
        for pin, content in acquired:
            directory.write_new(pin.filename, content)
    return [{"name": pin.name, "version": pin.version, "architecture": pin.architecture,
             "filename": pin.filename, "sha256": pin.sha256, "size": len(content)} for pin, content in acquired]


def inspect_packages(directory_path, pins, identities):
    """Read package metadata and scanner executable identity without installing or running it."""
    with TrustedDirectory(directory_path, private=True) as directory:
        for pin, identity in zip(pins, identities):
            verify_bytes(pin, directory.read(pin.filename, max_bytes=MAX_ASSET_BYTES), identity)
            path = str(directory.path / pin.filename)
            control = paragraphs(native_command(["/usr/bin/dpkg-deb", "--field", path, "Package", "Version", "Architecture"]))
            expected = {"Package": pin.name, "Version": pin.version, "Architecture": pin.architecture}
            if control != [expected]:
                raise ValueError("The package's internal identity differs from signed metadata")
            if pin.name in ("libopenscap8", "openscap-scanner"):
                archive_bytes = native_command(["/usr/bin/dpkg-deb", "--fsys-tarfile", path], binary=True)
                with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
                    members = [member for member in archive if member.name in ("./usr/bin/oscap", "usr/bin/oscap")]
                    if len(members) != 1 or not members[0].isfile() or not 0 < members[0].size <= 16 * 1024 * 1024:
                        raise ValueError("Pinned package does not contain one regular OpenSCAP executable")
                    with archive.extractfile(members[0]) as stream:
                        identity["executable_sha256"] = hashlib.sha256(stream.read()).hexdigest()
                    if pin.executable_sha256 and identity["executable_sha256"] != pin.executable_sha256:
                        raise ValueError("OpenSCAP executable differs from the independently pinned SHA-256")
            directory.verify()
    return identities


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--offline")
    options = parser.parse_args()
    try:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise ValueError("Unsupported native APT qualification target")
        release = platform.freedesktop_os_release()
        pins = [pin for pin in load_pins() if (pin.distribution, pin.release) == (release.get("ID"), release.get("VERSION_ID"))]
        if not pins:
            raise ValueError("No exact APT package pins for this host release")
        if options.offline:
            identities = acquire_offline(pins, options.offline, options.destination)
        else:
            identities = acquire_online(pins, options.destination)
        print(json.dumps(inspect_packages(options.destination, pins, identities), indent=2))
        return 0
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        print(f"PDS security APT: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
