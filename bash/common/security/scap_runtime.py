"""Qualify the installed, pinned OpenSCAP scanner against its native content."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys

from artifacts import TrustedDirectory
from apt_packages import load_pins, native_command
from dependencies import load_release_manifest, stage_release_asset
from profile_discovery import discover_profiles
from scap_content import MAX_DATASTREAM_BYTES, inspect_datastream, stage_datastream


def installed_scanner_pin(pins):
    scanner_pins = [pin for pin in pins if pin.name in ("libopenscap8", "openscap-scanner")]
    if len(scanner_pins) != 1 or not scanner_pins[0].executable_sha256:
        raise ValueError("No qualified native OpenSCAP executable checksum")
    for pin in pins:
        if not pin.sha256:
            raise ValueError("No independently verified distribution package checksum")
        identity = native_command(["/usr/bin/dpkg-query", "-W", "-f=${Status}\t${Version}\t${Architecture}", pin.name])
        if identity != f"install ok installed\t{pin.version}\t{pin.architecture}":
            raise ValueError(f"Installed package differs from the exact pin: {pin.name}")
    return scanner_pins[0]


def inspect_runtime(pins, content_directory, content_profiles):
    """Verify native payload and profile identity without running an assessment."""
    pin = installed_scanner_pin(pins)
    filename = content_profiles[0]["archive_member"].rsplit("/", 1)[-1]
    with TrustedDirectory(content_directory, private=True) as content, TrustedDirectory("/usr/bin") as tools:
        datastream = content.read(filename, max_bytes=MAX_DATASTREAM_BYTES)
        inventories = [inspect_datastream(datastream, profile) for profile in content_profiles]
        expected_profiles = {inventory["profile_id"] for inventory in inventories}
        descriptor = tools.open_input("oscap")
        try:
            before = os.fstat(descriptor)
            with os.fdopen(os.dup(descriptor), "rb") as stream:
                executable = stream.read(16 * 1024 * 1024 + 1)
            after = os.fstat(descriptor)
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size) or before.st_uid != 0:
                raise ValueError("OpenSCAP executable identity is unsafe or changed during verification")
            if len(executable) > 16 * 1024 * 1024 or hashlib.sha256(executable).hexdigest() != pin.executable_sha256:
                raise ValueError("Installed OpenSCAP executable differs from the pinned SHA-256")
            tools.verify()
            environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}
            scanner = f"/proc/self/fd/{descriptor}"
            path = str(content.path / filename)
            queries = (["--version"], ["ds", "sds-validate", path], ["info", path])
            output = []
            for arguments in queries:
                content.verify()
                result = subprocess.run([scanner, *arguments], pass_fds=(descriptor,), env=environment,
                                        capture_output=True, text=True, timeout=180, check=False)
                if result.returncode:
                    raise ValueError(f"OpenSCAP {arguments[0]} failed (exit {result.returncode}): {result.stderr.strip()[-500:]}")
                output.append(result.stdout)
            version = re.match(r"OpenSCAP command line tool \(oscap\) ([0-9.]+)", output[0])
            if not version or version.group(1) != re.split(r"[-+]", pin.version, maxsplit=1)[0]:
                raise ValueError("OpenSCAP reported an unexpected native tool version")
            actual_profiles = set(re.findall(r"^\s*Id:\s*(xccdf_\S+)$", output[2], re.MULTILINE))
            if not expected_profiles <= actual_profiles:
                raise ValueError("OpenSCAP could not identify every pinned native role profile")
            content.verify()
            tools.verify()
            return {"version": version.group(1), "executable_sha256": pin.executable_sha256,
                    "content_sha256": inventories[0]["sha256"], "profiles": sorted(expected_profiles)}
        finally:
            os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--offline")
    options = parser.parse_args()
    try:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise ValueError("Unsupported native APT qualification target")
        release = platform.freedesktop_os_release()
        host = {"id": "qualification", "family": "linux", "distribution": release["ID"],
                "release": release["VERSION_ID"], "role": "workstation", "architecture": "amd64"}
        pins = [pin for pin in load_pins() if (pin.distribution, pin.release) == (host["distribution"], host["release"])]
        installed_scanner_pin(pins)
        profiles = discover_profiles(host)
        content_profiles = [provider["native_content"] for profile in profiles for provider in profile["providers"]
                            if provider["id"] == "openscap"]
        if not content_profiles or any(profile["availability"] != "candidate" for profile in content_profiles):
            raise ValueError("No pinned native content for this distribution")
        manifest = load_release_manifest()
        pin = manifest.require_asset(content_profiles[0]["source_id"])
        with TrustedDirectory(options.destination, private=True) as destination:
            with destination.create_run("archive") as archive, destination.create_run("content") as content:
                stage_release_asset(pin, archive.path, offline=options.offline)
                stage_datastream(pin, content_profiles[0], archive.path, content.path)
                print(json.dumps(inspect_runtime(pins, content.path, content_profiles), indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PDS security OpenSCAP: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
