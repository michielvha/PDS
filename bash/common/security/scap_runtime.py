"""Qualify the installed, pinned OpenSCAP scanner against its native content."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import uuid
from collections import Counter
from contextlib import contextmanager

from artifacts import TrustedDirectory
from apt_packages import load_pins, native_command
from dependencies import MAX_ASSET_BYTES, load_release_manifest, stage_release_asset
from profile_discovery import discover_profiles, local_host
from rpm_packages import RpmPackagePin, load_pins as load_rpm_pins, stage_reference
from scap_content import MAX_DATASTREAM_BYTES, inspect_datastream, stage_datastream
from scap_results import MAX_XCCDF_RESULT_BYTES, parse_results


def distribution_packages(host):
    """Resolve exact package pins for an already validated local target."""
    distribution, release = host["distribution"], host["release"]
    if distribution in ("fedora", "ol", "rocky"):
        architecture = {"amd64": "x86_64", "arm64": "aarch64"}.get(host["architecture"])
        return load_rpm_pins(distribution, release, architecture)
    if host["architecture"] != "amd64":
        return None, []
    return None, [pin for pin in load_pins() if (pin.distribution, pin.release) == (distribution, release)]


def installed_scanner_pin(pins):
    scanner_pins = [pin for pin in pins if pin.name in ("libopenscap8", "openscap-scanner")]
    if len(scanner_pins) != 1 or not scanner_pins[0].executable_sha256:
        raise ValueError("No qualified native OpenSCAP executable checksum")
    for pin in pins:
        if not pin.sha256:
            raise ValueError("No independently verified distribution package checksum")
        if isinstance(pin, RpmPackagePin):
            identity = native_command(["/usr/bin/rpm", "-q", "--qf", "%{NAME}\t%{EPOCH}\t%{VERSION}-%{RELEASE}\t%{ARCH}", pin.name])
            expected = f"{pin.name}\t{pin.epoch}\t{pin.version}\t{pin.architecture}"
        else:
            identity = native_command(["/usr/bin/dpkg-query", "-W", "-f=${Status}\t${Version}\t${Architecture}", pin.name])
            expected = f"install ok installed\t{pin.version}\t{pin.architecture}"
        if identity != expected:
            raise ValueError(f"Installed package differs from the exact pin: {pin.name}")
    return scanner_pins[0]


@contextmanager
def verified_scanner(pin):
    with TrustedDirectory("/usr/bin") as tools:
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
            yield descriptor
            tools.verify()
        finally:
            os.close(descriptor)


def native_scanner_command(descriptor, arguments, *, timeout=180, cwd=None):
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}
    if cwd is not None:
        environment.update(HOME=str(cwd), TMPDIR=str(cwd))
    return subprocess.run([f"/proc/self/fd/{descriptor}", *arguments], pass_fds=(descriptor,), env=environment,
                          cwd=cwd, capture_output=True, timeout=timeout, check=False, umask=0o077)


def stage_profile_content(content, archive, destination, offline=None):
    manifest = load_release_manifest()
    name = content["archive_member"].rsplit("/", 1)[-1]
    reference = manifest.references.get(content["source_id"])
    if reference is not None:
        if reference["source"] != "rpm-scap-reference":
            raise ValueError("Unsupported OpenSCAP reference artifact source")
        try:
            return inspect_datastream(destination.read(name, max_bytes=MAX_DATASTREAM_BYTES), content)
        except FileNotFoundError:
            with archive.create_run("rpm-reference-" + uuid.uuid4().hex) as verified:
                return stage_reference(reference, content, verified.path, destination.path, offline)
    pin = manifest.require_asset(content["source_id"])
    try:
        pin.verify(archive.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES))
    except FileNotFoundError:
        stage_release_asset(pin, archive.path, offline=offline)
    try:
        return inspect_datastream(destination.read(name, max_bytes=MAX_DATASTREAM_BYTES), content)
    except FileNotFoundError:
        return stage_datastream(pin, content, archive.path, destination.path)


def inspect_runtime(pins, content_directory, content_profiles):
    """Verify native payload and profile identity without running an assessment."""
    pin = installed_scanner_pin(pins)
    filename = content_profiles[0]["archive_member"].rsplit("/", 1)[-1]
    with TrustedDirectory(content_directory, private=True) as content, verified_scanner(pin) as descriptor:
        datastream = content.read(filename, max_bytes=MAX_DATASTREAM_BYTES)
        inventories = [inspect_datastream(datastream, profile) for profile in content_profiles]
        expected_profiles = {inventory["profile_id"] for inventory in inventories}
        path = str(content.path / filename)
        queries = (["--version"], ["ds", "sds-validate", path], ["info", path])
        output = []
        for arguments in queries:
            content.verify()
            result = native_scanner_command(descriptor, arguments)
            if result.returncode:
                raise ValueError(f"OpenSCAP {arguments[0]} failed (exit {result.returncode}): {result.stderr.decode(errors='replace').strip()[-500:]}")
            output.append(result.stdout.decode(errors="replace"))
        version = re.match(r"OpenSCAP command line tool \(oscap\) ([0-9.]+)", output[0])
        if not version or version.group(1) != re.split(r"[-+]", pin.version, maxsplit=1)[0]:
            raise ValueError("OpenSCAP reported an unexpected native tool version")
        actual_profiles = set(re.findall(r"^\s*Id:\s*(xccdf_\S+)$", output[2], re.MULTILINE))
        if not expected_profiles <= actual_profiles:
            raise ValueError("OpenSCAP could not identify every pinned native role profile")
        content.verify()
        return {"version": version.group(1), "executable_sha256": pin.executable_sha256,
                "content_sha256": inventories[0]["sha256"], "profiles": sorted(expected_profiles)}


def audit_native_profile(pins, content_directory, content_profile, destination):
    """Evaluate one verified local profile and preserve its isolated native evidence."""
    pin = installed_scanner_pin(pins)
    filename = content_profile["archive_member"].rsplit("/", 1)[-1]
    with TrustedDirectory(content_directory, private=True) as content, verified_scanner(pin) as descriptor:
        datastream = content.read(filename, max_bytes=MAX_DATASTREAM_BYTES)
        inventory = inspect_datastream(datastream, content_profile)
        with TrustedDirectory(destination, private=True) as directory, directory.create_run("native") as native:
            arguments = ["xccdf", "eval", "--profile", inventory["profile_id"], "--results", str(native.path / "result.xml"),
                         str(content.path / filename)]
            try:
                result = native_scanner_command(descriptor, arguments, timeout=600, cwd=native.path)
                code, stdout, stderr = result.returncode, result.stdout, result.stderr
            except subprocess.TimeoutExpired as error:
                code, stdout, stderr = 124, error.stdout or b"", error.stderr or b""
            native.write_new("stdout.txt", stdout)
            native.write_new("stderr.txt", stderr)
            try:
                result_descriptor = native.open_input("result.xml")
                try:
                    result_size = os.fstat(result_descriptor).st_size
                finally:
                    os.close(result_descriptor)
                if result_size > MAX_XCCDF_RESULT_BYTES:
                    raise ValueError(f"Native XCCDF result is {result_size} bytes and exceeds the result size limit")
                raw = native.read("result.xml", max_bytes=MAX_XCCDF_RESULT_BYTES)
            except FileNotFoundError:
                raw = b""
                result_size = 0
            normalized = parse_results(raw, inventory, code, elevated=os.geteuid() == 0)
            estimated = inventory["selected_rules"]
            observed = {rule["id"] for rule in normalized["rules"] if rule["selected"] is True}
            selection_known = all(rule["selected"] is not None for rule in normalized["rules"])
            normalized["selection_qualified"] = estimated is not None and selection_known and set(estimated) == observed
            normalized["selected_rule_count"] = len(observed)
            normalized["selection_mismatches"] = None if estimated is None else sorted(set(estimated) ^ observed)
            normalized["selection_mismatch_count"] = None if estimated is None else len(normalized["selection_mismatches"])
            normalized["results_bytes"] = result_size
            native.write_new("normalized.json", json.dumps(normalized, indent=2).encode())
            content.verify()
            native.verify()
            return normalized


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--offline")
    parser.add_argument("--audit-role", choices=("workstation", "server"))
    options = parser.parse_args()
    try:
        if platform.system() != "Linux":
            raise ValueError("Unsupported native scanner qualification target")
        host = local_host("server", "qualification")
        _, pins = distribution_packages(host)
        installed_scanner_pin(pins)
        profiles = discover_profiles(host)
        profile_by_role = {profile["role"]: provider["native_content"] for profile in profiles for provider in profile["providers"]
                           if provider["id"] == "openscap"}
        content_profiles = list(profile_by_role.values())
        if not content_profiles or any(profile["availability"] != "candidate" for profile in content_profiles):
            raise ValueError("No pinned native content for this distribution")
        with TrustedDirectory(options.destination, private=True) as destination:
            with destination.create_run("archive") as archive, destination.create_run("content") as content:
                stage_profile_content(content_profiles[0], archive, content, options.offline)
                print(json.dumps(inspect_runtime(pins, content.path, content_profiles), indent=2))
                if options.audit_role:
                    result = audit_native_profile(pins, content.path, profile_by_role[options.audit_role], destination.path)
                    summary = {"profile": result["profile"], "coverage": result["coverage"], "outcome": result["outcome"],
                               "exit_code": result["exit_code"], "errors": result["errors"],
                               "results_bytes": result["results_bytes"],
                               "source_rule_count": len(result["rules"]), "assessment_counts": Counter(rule["assessment"] for rule in result["rules"]),
                               "selection_qualified": result["selection_qualified"], "selected_rule_count": result["selected_rule_count"],
                               "selection_mismatch_count": result["selection_mismatch_count"]}
                    print(json.dumps(summary, indent=2))
                    if result["coverage"] == "unavailable" or set(result["errors"]) - {"insufficient_privilege"}:
                        return 3
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PDS security OpenSCAP: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
