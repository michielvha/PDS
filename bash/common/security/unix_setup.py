"""Explicit preparation of verified local tools for a custom Unix policy."""

import json
import os
import pwd
import subprocess
import uuid
from pathlib import Path

import apt_packages
import lynis_bundle
import mscp_provider
import rpm_packages
import scap_runtime
from artifacts import OperationLock, TrustedDirectory
from dependencies import MAX_ASSET_BYTES, load_release_manifest, stage_platform_jq, stage_release_asset
from host_store import ensure_directory, host_store_paths, provision_host_store
from profile_discovery import DATA, UnsupportedProvider, discover_profiles, policy_payload
from profile_materialization import materialized_path
from reports import filter_result
from scap_content import MAX_DATASTREAM_BYTES, inspect_datastream, stage_datastream
from unix_assessment import timestamp


def tool_directory(*, provision=False):
    configured = os.environ.get("PDS_SECURITY_TOOL_DIRECTORY")
    if configured:
        return Path(configured).absolute()
    if os.geteuid() == 0:
        return host_store_paths()["tools"]
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    root = home / ".pds-security"
    if provision:
        with TrustedDirectory(home) as directory:
            with ensure_directory(directory, root.name, 0o700) as private:
                with ensure_directory(private, "tools", 0o700):
                    pass
    return root / "tools"


def prepare_scanner_packages(pins, tools, offline):
    scanner = [pin for pin in pins if pin.name in ("libopenscap8", "openscap-scanner")]
    if not pins or any(not pin.sha256 for pin in pins) or len(scanner) != 1 or not scanner[0].executable_sha256:
        raise UnsupportedProvider("No independently verified distribution scanner packages")
    try:
        return scap_runtime.installed_scanner_pin(pins)
    except ValueError:
        if os.geteuid() != 0:
            raise PermissionError("The exact distribution scanner packages require elevated setup")
    # Refuse replacing an already installed divergent package. Only absent
    # packages or those matching the pinned installed version may be selected.
    for pin in pins:
        query = subprocess.run(["/usr/bin/dpkg-query", "-W", "-f=${Status}\t${Version}\t${Architecture}", pin.name],
                               env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                               capture_output=True, text=True, timeout=30, check=False)
        if query.returncode == 0 and query.stdout.startswith("install ok installed\t") and query.stdout != f"install ok installed\t{pin.version}\t{pin.architecture}":
            raise ValueError("An installed OpenSCAP package differs from the verified release")
    with tools.create_run("apt-" + uuid.uuid4().hex) as packages:
        if offline is None:
            identities = apt_packages.acquire_online(pins, packages.path)
        else:
            identities = apt_packages.acquire_offline(pins, offline, packages.path)
        apt_packages.inspect_packages(packages.path, pins, identities)
        options = ["/usr/bin/apt-get", "install", "-y", "--no-install-recommends", "--no-upgrade", "--no-remove", "--no-allow-unauthenticated"]
        if offline is not None:
            options.append("--no-download")
        options.extend(str(packages.path / pin.filename) for pin in pins)
        process = subprocess.run(options, env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"},
                                 capture_output=True, timeout=600, check=False)
        packages.write_new("installation.stdout", process.stdout)
        packages.write_new("installation.stderr", process.stderr)
        if process.returncode:
            raise ValueError("Explicit installation of the pinned scanner packages failed")
    return scap_runtime.installed_scanner_pin(pins)


def prepare_rpm_packages(source, pins, tools, offline):
    try:
        return scap_runtime.installed_scanner_pin(pins)
    except ValueError:
        if os.geteuid() != 0:
            raise PermissionError("The exact distribution scanner packages require elevated setup")
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}
    for pin in pins:
        query = subprocess.run(["/usr/bin/rpm", "-q", "--qf", "%{NAME}\t%{EPOCH}\t%{VERSION}-%{RELEASE}\t%{ARCH}", pin.name],
                               env=environment, capture_output=True, text=True, timeout=30, check=False)
        expected = f"{pin.name}\t{pin.epoch}\t{pin.version}\t{pin.architecture}"
        absent = f"package {pin.name} is not installed"
        if query.returncode == 0 and query.stdout == expected:
            continue
        if query.returncode != 1 or query.stdout.strip() != absent or query.stderr:
            raise ValueError("An installed RPM package differs from the verified release or cannot be identified")
    with tools.create_run("rpm-" + uuid.uuid4().hex) as packages:
        identities = rpm_packages.qualify(source, pins, packages.path, offline)
        packages.write_new("identities.json", json.dumps(identities, indent=2).encode())
        options = ["/usr/bin/dnf", "install", "-y", "--setopt=install_weak_deps=False", "--setopt=gpgcheck=1", "--setopt=localpkg_gpgcheck=1"]
        if offline is not None:
            options.extend(("--cacheonly", "--disablerepo=*"))
        options.extend(str(packages.path / pin.filename) for pin in pins)
        packages.verify()
        process = subprocess.run(options, env=environment, capture_output=True, timeout=600, check=False)
        packages.write_new("installation.stdout", process.stdout)
        packages.write_new("installation.stderr", process.stderr)
        if process.returncode:
            raise ValueError("Explicit installation of the pinned RPM scanner packages failed")
    return scap_runtime.installed_scanner_pin(pins)


def prepare_openscap(host, candidate, tools, offline):
    source, pins = scap_runtime.distribution_packages(host)
    if not pins:
        raise UnsupportedProvider("This release has no independently verified native OpenSCAP package set")
    if source is not None:
        prepare_rpm_packages(source, pins, tools, offline)
    else:
        prepare_scanner_packages(pins, tools, offline)
    content = candidate["native_content"]
    pin = load_release_manifest().require_asset(content["source_id"])
    with ensure_directory(tools, "scap-archive", 0o700) as archive, ensure_directory(tools, "scap-content", 0o700) as destination:
        try:
            pin.verify(archive.read(pin.asset_name, max_bytes=MAX_ASSET_BYTES))
        except FileNotFoundError:
            stage_release_asset(pin, archive.path, offline=offline)
        filename = content["archive_member"].rsplit("/", 1)[-1]
        try:
            inspect_datastream(destination.read(filename, max_bytes=MAX_DATASTREAM_BYTES), content)
        except FileNotFoundError:
            stage_datastream(pin, content, archive.path, destination.path)
        return scap_runtime.inspect_runtime(pins, destination.path, [content])


def setup(policy_path, host, offline=None, *, profile=None):
    candidates = next((profile["providers"] for profile in discover_profiles(host) if profile["role"] == host["role"]), None)
    if candidates is None:
        raise UnsupportedProvider("The selected local role has no matched policy providers")
    if os.geteuid() == 0:
        provision_host_store()
    paths = host_store_paths()
    with OperationLock(paths["lock"]), TrustedDirectory(tool_directory(provision=True), private=True) as tools:
        stage_platform_jq(tools.path, offline=offline)
        if profile is not None:
            selected = {provider["id"] for provider in profile["providers"]}
        else:
            payload = policy_payload(policy_path, host, DATA / "empty-exceptions.json", timestamp().split("T")[0])
            resolved = filter_result(tools.path, payload, filter_name="resolve-policy.jq")
            selected = {provider["id"] for provider in resolved["policy"]["providers"]}
        if selected - {"pds", "lynis", "openscap", "mscp"}:
            raise UnsupportedProvider("The selected policy contains a provider without a qualified setup adapter")
        for candidate in candidates:
            if candidate["id"] not in selected:
                continue
            if candidate["id"] == "lynis":
                lynis_bundle.provision(tools.path, offline=offline)
                lynis_bundle.qualify_version(tools.path)
            elif candidate["id"] == "openscap":
                prepare_openscap(host, candidate, tools, offline)
            elif candidate["id"] == "mscp":
                mscp_provider.prepare(host, tools, offline)
        if profile is not None:
            with ensure_directory(tools, "profiles", 0o700) as policies:
                generated = materialized_path(host, profile, tools.path, directory=policies)
                payload = policy_payload(generated, host, DATA / "empty-exceptions.json", timestamp().split("T")[0])
                resolved = filter_result(tools.path, payload, filter_name="resolve-policy.jq")
        return {"policy": resolved["policy"]["id"], "providers": sorted(selected)}
