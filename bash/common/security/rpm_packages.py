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
from scap_content import MAX_DATASTREAM_BYTES, inspect_datastream


LOCATIONS = {
    ("fedora", "43"): "https://dl.fedoraproject.org/pub/fedora/linux/updates/43/Everything/{arch}/Packages/o/",
    ("ol", "9"): "https://yum.oracle.com/repo/OracleLinux/OL9/appstream/{arch}/getPackage/",
    ("rocky", "9"): "https://download.rockylinux.org/pub/rocky/9/AppStream/x86_64/os/Packages/{initial}/",
}
FEDORA_KEY = Path("/etc/pki/rpm-gpg/RPM-GPG-KEY-fedora-43-primary")
PUBLISHER_KEYS = {"ol": "https://yum.oracle.com/RPM-GPG-KEY-oracle-ol9",
                  "rocky": "https://download.rockylinux.org/pub/rocky/RPM-GPG-KEY-Rocky-9"}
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
        reference = self.name == "scap-security-guide"
        if (self.distribution, self.release) not in LOCATIONS or self.architecture not in ({"noarch"} if reference else {"x86_64", "aarch64"}):
            raise ValueError("Unsupported RPM distribution identity")
        if reference and (self.distribution, self.release) != ("rocky", "9"):
            raise ValueError("Unexpected data-only RPM source")
        if self.name not in {"openscap", "openscap-scanner", "scap-security-guide"} or self.epoch != (0 if reference else 1) or not re.fullmatch(r"[0-9][A-Za-z0-9._+-]*", self.version):
            raise ValueError("Invalid OpenSCAP RPM package identity")
        expected_registry = LOCATIONS[(self.distribution, self.release)].format(arch=self.architecture, initial=self.name[0])
        suffix = "getPackage/" if self.distribution == "ol" else f"Packages/{self.name[0]}/"
        if self.registry != expected_registry.removesuffix(suffix) + "repodata/":
            raise ValueError("Unexpected RPM repository metadata location")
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
        return LOCATIONS[(self.distribution, self.release)].format(arch=self.architecture, initial=self.name[0]) + self.filename


def load_pins(distribution, release, architecture, *, include_reference=False):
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
    if include_reference:
        references = [pin for pin in all_pins if (pin.distribution, pin.release, pin.name) == (distribution, release, "scap-security-guide")]
        if len(references) != 1:
            raise ValueError("No exact Rocky Linux reference package")
        pins.extend(references)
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
    identifier = matches[0].lower()
    return next(fingerprint for fingerprint in fingerprints if fingerprint.endswith(identifier)), identifier


def verify_installed_keyring(path, source, directory, gpg):
    """Use the native read-only keyring only when the exact signer is proven."""
    command = ["/usr/bin/rpmkeys", "--checksig", "--verbose", path]
    output = native_command(command)
    signer, identifier = verified_signature(output, source["fingerprints"])
    if len(identifier) == 40:
        return signer
    # RPM 4 reports only a key ID. Qualify every installed matching public key
    # before accepting that shorter identity, then repeat native verification.
    raw = native_command(["/usr/bin/rpm", "-q", "--qf", "%{DESCRIPTION}\n", "gpg-pubkey-" + identifier[-8:]])
    if not raw.strip() or len(raw.encode()) > 1024 * 1024:
        raise ValueError("The installed RPM publisher key could not be independently identified")
    filename = "installed-" + Path(path).name + ".key"
    directory.write_new(filename, raw.encode())
    listed = native_command(["/usr/bin/gpg", "--batch", "--no-options", "--homedir", str(gpg.path), "--with-colons", "--show-keys", str(directory.path / filename)])
    if primary_fingerprints(listed) != {signer} or verified_signature(native_command(command), source["fingerprints"]) != (signer, identifier):
        raise ValueError("The installed RPM key ID does not uniquely bind the pinned publisher key")
    return signer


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
                key = download(PUBLISHER_KEYS[source["distribution"]], 1024 * 1024)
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
            try:
                native_command(["/usr/bin/rpm", *db_options, "--initdb"])
                native_command(["/usr/bin/rpmkeys", *db_options, "--import", key_path])
            except ValueError as error:
                # A native enforcing distribution can deny creating a private RPM
                # transaction database. Preserve OS policy and require the exact
                # independently verified publisher key in the installed keyring.
                if "Permission denied" not in str(error):
                    raise
                db_options = []
            for pin, _ in packages:
                path = str(directory.path / pin.filename)
                directory.verify()
                if db_options:
                    output = native_command(["/usr/bin/rpmkeys", *db_options, "--checksig", "--verbose", path])
                    signer, _ = verified_signature(output, source["fingerprints"])
                else:
                    signer = verify_installed_keyring(path, source, directory, gpg)
                identity = native_command(["/usr/bin/rpm", *db_options, "-qp", "--qf", "%{NAME}\t%{EPOCHNUM}\t%{VERSION}-%{RELEASE}\t%{ARCH}", path])
                if identity != f"{pin.name}\t{pin.epoch}\t{pin.version}\t{pin.architecture}":
                    raise ValueError("RPM header differs from the pinned package identity")
                checked_bytes(directory.read(pin.filename, max_bytes=MAX_ASSET_BYTES), pin.sha256, MAX_ASSET_BYTES, pin.size)
                identities.append({"filename": pin.filename, "sha256": pin.sha256, "signature_fingerprint": signer, "keyring": "private" if db_options else "installed-verified",
                                   "epoch": pin.epoch, "version": pin.version, "architecture": pin.architecture,
                                   "executable_sha256": pin.executable_sha256})
            database.verify()
            gpg.verify()
        directory.verify()
        return identities


def verify_installation_keyring(source, pins, packages, check_name):
    """Recheck exact package signatures through the native installation keyring."""
    with packages.create_run(check_name) as evidence, evidence.create_run("gpg") as gpg:
        return [verify_installed_keyring(str(packages.path / pin.filename), source, evidence, gpg) for pin in pins]


def prepare_installation_keyring(source, pins, packages):
    """Explicit setup may import only the previously verified distribution key."""
    try:
        signers = verify_installation_keyring(source, pins, packages, "native-key-before")
        imported = False
    except ValueError:
        name = source["key_filename"]
        checked_bytes(packages.read(name, max_bytes=1024 * 1024), source["key_sha256"], 1024 * 1024)
        native_command(["/usr/bin/rpmkeys", "--import", str(packages.path / name)])
        signers = verify_installation_keyring(source, pins, packages, "native-key-after")
        imported = True
    packages.write_new("installation-keyring.json", json.dumps({"key_sha256": source["key_sha256"], "signature_fingerprints": signers,
                                                               "imported_verified_distribution_key": imported}, indent=2).encode())


def stage_reference(reference, content, archive_directory, destination, offline=None):
    """Verify the signed publisher RPM and read one exact XML member to stdout."""
    source, packages = load_pins("rocky", "9", "x86_64", include_reference=True)
    package = next(pin for pin in packages if pin.name == "scap-security-guide")
    expected_member = "usr/share/xml/scap/ssg/content/ssg-rl9-ds.xml"
    if (reference["id"] != content["source_id"] or reference["release"] != package.version
            or reference["sha256"] != package.sha256 or content["archive_member"] != expected_member):
        raise ValueError("Rocky data-only source differs from its pinned publisher identity")
    identities = qualify(source, [package], archive_directory, offline)
    with TrustedDirectory(archive_directory, private=True) as archive:
        checked_bytes(archive.read(package.filename, max_bytes=MAX_ASSET_BYTES), package.sha256, MAX_ASSET_BYTES, package.size)
        payload = native_command(["/usr/bin/rpm2cpio", str(archive.path / package.filename)], binary=True)
        result = subprocess.run(["/usr/bin/cpio", "-i", "--quiet", "--to-stdout", "./" + expected_member], input=payload,
                                capture_output=True, timeout=60, check=False, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        if result.returncode or len(result.stdout) > MAX_DATASTREAM_BYTES:
            raise ValueError("The signed Rocky reference package has no verified data stream")
        inventory = inspect_datastream(result.stdout, content)
        archive.write_new("identities.json", json.dumps(identities, indent=2).encode())
    with TrustedDirectory(destination, private=True) as directory:
        directory.write_new(expected_member.rsplit("/", 1)[-1], result.stdout)
    return inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--offline")
    options = parser.parse_args()
    try:
        host = linux_release()
        release = host["VERSION_ID"].split(".", 1)[0] if host["ID"] in ("ol", "rocky") else host["VERSION_ID"]
        source, pins = load_pins(host["ID"], release, platform.machine(), include_reference=host["ID"] == "rocky")
        print(json.dumps(qualify(source, pins, options.destination, options.offline), indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PDS security RPM: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
