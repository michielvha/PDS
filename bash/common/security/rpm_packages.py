"""Qualify exact OpenSCAP RPM artifacts against the distribution signing keys."""

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

from apt_packages import native_command
from artifacts import TrustedDirectory
from dependencies import MAX_ASSET_BYTES
from profile_discovery import linux_release


LOCATIONS = {
    ("fedora", "43"): "https://dl.fedoraproject.org/pub/fedora/linux/updates/43/Everything/{arch}/Packages/o/",
    ("ol", "9"): "https://yum.oracle.com/repo/OracleLinux/OL9/appstream/{arch}/getPackage/",
}
FEDORA_KEY = Path("/etc/pki/rpm-gpg/RPM-GPG-KEY-fedora-43-primary")
ORACLE_KEY = "https://yum.oracle.com/RPM-GPG-KEY-oracle-ol9"
SHA256 = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class RpmPackagePin:
    distribution: str
    release: str
    architecture: str
    epoch: int
    registry: str
    version: str
    name: str
    size: int
    sha256: str
    executable_sha256: str

    def __post_init__(self):
        if (self.distribution, self.release) not in LOCATIONS or self.architecture not in {"x86_64", "aarch64"}:
            raise ValueError("Unsupported RPM distribution identity")
        expected_registry = LOCATIONS[(self.distribution, self.release)].format(arch=self.architecture)
        suffix = "Packages/o/" if self.distribution == "fedora" else "getPackage/"
        if self.registry != expected_registry.removesuffix(suffix) + "repodata/":
            raise ValueError("Unexpected RPM repository metadata location")
        if self.name not in {"openscap", "openscap-scanner"} or self.epoch != 1 or not re.fullmatch(r"[0-9][A-Za-z0-9._+-]*", self.version):
            raise ValueError("Invalid OpenSCAP RPM package identity")
        if not 0 < self.size <= MAX_ASSET_BYTES or not SHA256.fullmatch(self.sha256):
            raise ValueError("Invalid RPM package size or checksum")
        if self.name == "openscap-scanner" and not SHA256.fullmatch(self.executable_sha256):
            raise ValueError("Scanner has no executable checksum")
        if self.name != "openscap-scanner" and self.executable_sha256:
            raise ValueError("Unexpected scanner identity on library package")

    @property
    def filename(self):
        return f"{self.name}-{self.version}.{self.architecture}.rpm"

    @property
    def url(self):
        return LOCATIONS[(self.distribution, self.release)].format(arch=self.architecture) + self.filename


def load_pins(distribution, release, architecture):
    with TrustedDirectory(Path(__file__).absolute().parent / "data") as directory:
        lock = json.loads(directory.read("rpm-packages.json"))
    if lock.get("schema_version") != 1:
        raise ValueError("Unsupported RPM package lock schema")
    source = [record for record in lock["sources"] if (record["distribution"], record["release"]) == (distribution, release)]
    all_pins = [RpmPackagePin(**record) for record in lock["packages"]]
    pins = [pin for pin in all_pins if (pin.distribution, pin.release, pin.architecture) == (distribution, release, architecture)]
    if len(source) != 1 or sorted(pin.name for pin in pins) != ["openscap", "openscap-scanner"]:
        raise ValueError("No exact release and architecture RPM package set")
    source = source[0]
    fingerprints = source["fingerprints"]
    if not SHA256.fullmatch(source["key_sha256"]) or not fingerprints or len(fingerprints) != len(set(fingerprints)) or any(not re.fullmatch(r"[a-f0-9]{40}", value) for value in fingerprints):
        raise ValueError("Invalid RPM publisher key pin")
    return source, pins


def download(url, limit):
    with urlopen(Request(url, headers={"User-Agent": "PDS-security-compliance"}), timeout=90) as response:
        if not response.url.startswith("https://"):
            raise ValueError("RPM acquisition did not use HTTPS")
        return response.read(limit + 1)


def checked_bytes(content, digest, limit, exact_size=None):
    if len(content) > limit or (exact_size is not None and len(content) != exact_size):
        raise ValueError("RPM artifact differs from the expected size")
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("RPM artifact differs from the pinned SHA-256")
    return content


def primary_fingerprints(output):
    fingerprints = set()
    primary = False
    for line in output.splitlines():
        fields = line.split(":")
        if fields[0] in {"pub", "sub"}:
            primary = fields[0] == "pub"
        elif fields[0] == "fpr" and primary:
            fingerprints.add(fields[9].lower())
            primary = False
    return fingerprints


def verified_signature(output, fingerprints):
    # RPM 4 emits a short key ID while RPM 6 emits a complete fingerprint.
    # The independent private RPM database contains only the exact pinned keys.
    matches = re.findall(r"(?im)^\s*Header\s+.*?signature,\s*key (?:ID|fingerprint)\s*:?\s*([a-f0-9]{8,40}):\s*OK\s*$", output)
    if len(matches) != 1 or sum(fingerprint.endswith(matches[0].lower()) for fingerprint in fingerprints) != 1:
        raise ValueError("RPM has no unambiguous verified publisher signature")
    if re.search(r"(?i)\b(?:NOKEY|NOT OK|NOTTRUSTED|BAD)\b", output):
        raise ValueError("RPM signature or digest verification reported a failure")
    return next(fingerprint for fingerprint in fingerprints if fingerprint.endswith(matches[0].lower()))


def qualify(source, pins, destination, offline=None):
    with TrustedDirectory(destination, private=True) as directory:
        if offline is not None:
            with TrustedDirectory(offline) as cached:
                key = cached.read(source["key_filename"], max_bytes=1024 * 1024)
                packages = [(pin, cached.read(pin.filename, max_bytes=MAX_ASSET_BYTES)) for pin in pins]
        else:
            if source["distribution"] == "fedora":
                with TrustedDirectory(FEDORA_KEY.parent) as keys:
                    key = keys.read(FEDORA_KEY.name, max_bytes=1024 * 1024)
            else:
                key = download(ORACLE_KEY, 1024 * 1024)
            packages = [(pin, download(pin.url, pin.size)) for pin in pins]
        directory.write_new(source["key_filename"], checked_bytes(key, source["key_sha256"], 1024 * 1024))
        for pin, content in packages:
            directory.write_new(pin.filename, checked_bytes(content, pin.sha256, MAX_ASSET_BYTES, pin.size))
        key_path = str(directory.path / source["key_filename"])
        identities = []
        with directory.create_run("gpg") as gpg, directory.create_run("rpmdb") as database:
            listed = native_command(["/usr/bin/gpg", "--batch", "--no-options", "--homedir", str(gpg.path), "--with-colons", "--show-keys", key_path])
            if primary_fingerprints(listed) != set(source["fingerprints"]):
                raise ValueError("RPM publisher key fingerprints differ from the independently pinned set")
            db_options = ["--dbpath", str(database.path)]
            native_command(["/usr/bin/rpm", *db_options, "--initdb"])
            native_command(["/usr/bin/rpmkeys", *db_options, "--import", key_path])
            for pin, _ in packages:
                path = str(directory.path / pin.filename)
                directory.verify()
                output = native_command(["/usr/bin/rpmkeys", *db_options, "--checksig", "--verbose", path])
                signer = verified_signature(output, source["fingerprints"])
                identity = native_command(["/usr/bin/rpm", *db_options, "-qp", "--qf", "%{NAME}\t%{EPOCH}\t%{VERSION}-%{RELEASE}\t%{ARCH}", path])
                if identity != f"{pin.name}\t{pin.epoch}\t{pin.version}\t{pin.architecture}":
                    raise ValueError("RPM header differs from the pinned package identity")
                checked_bytes(directory.read(pin.filename, max_bytes=MAX_ASSET_BYTES), pin.sha256, MAX_ASSET_BYTES, pin.size)
                identities.append({"filename": pin.filename, "sha256": pin.sha256, "signature_fingerprint": signer,
                                   "epoch": pin.epoch, "version": pin.version, "architecture": pin.architecture,
                                   "executable_sha256": pin.executable_sha256})
            database.verify()
            gpg.verify()
        directory.verify()
        return identities


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--offline")
    options = parser.parse_args()
    try:
        host = linux_release()
        release = host["VERSION_ID"].split(".", 1)[0] if host["ID"] == "ol" else host["VERSION_ID"]
        source, pins = load_pins(host["ID"], release, platform.machine())
        print(json.dumps(qualify(source, pins, options.destination, options.offline), indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PDS security RPM: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
