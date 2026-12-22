"""Discover candidate policies without starting any third-party tool."""

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import sys
from pathlib import Path

from artifacts import TrustedDirectory
from dependencies import load_release_manifest


DATA = Path(__file__).absolute().parent / "data"


class UnsupportedHost(ValueError):
    """The native operating system is outside the declared target matrix."""


class UnsupportedProvider(ValueError):
    """The selected provider lacks a qualified local adapter."""


def linux_release():
    """Read release identity with the Python 3.9 runtime supplied by EL9."""
    if hasattr(platform, "freedesktop_os_release"):
        return platform.freedesktop_os_release()
    path = Path("/etc/os-release")
    if not path.exists():
        path = Path("/usr/lib/os-release")
    identity = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key in ("ID", "VERSION_ID"):
            tokens = shlex.split(value, comments=False, posix=True)
            if key in identity or len(tokens) != 1 or not re.fullmatch(r"[A-Za-z0-9._-]+", tokens[0]):
                raise ValueError("Invalid native OS release identity")
            identity[key] = tokens[0]
    if "ID" not in identity:
        raise ValueError("Missing native OS release identity")
    return identity


def local_host(role, host_id):
    system = platform.system()
    architecture = platform.machine()
    if system == "Linux":
        distribution = linux_release()
        identifier = distribution["ID"]
        release = "rolling" if identifier == "arch" else distribution.get("VERSION_ID", "")
        if identifier in ("rocky", "ol"):
            release = release.split(".", 1)[0]
        identity = {"family": "linux", "distribution": identifier, "release": release,
                    "architecture": {"x86_64": "amd64", "aarch64": "arm64"}.get(architecture, architecture)}
    elif system == "Darwin":
        identity = {"family": "macos", "release": platform.mac_ver()[0].split(".", 1)[0],
                    "architecture": "x64" if architecture == "x86_64" else architecture}
    else:
        raise ValueError("Unsupported Unix assessment host")
    return {"id": host_id, "role": role, **identity}


def validate_host(host):
    if not isinstance(host, dict):
        raise ValueError("Invalid host identity")
    fields = {"id", "family", "release", "architecture", "role"}
    if not fields <= host.keys() or host.keys() - fields - {"edition", "distribution"}:
        raise ValueError("Invalid host identity fields")
    if not isinstance(host["id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}", host["id"]):
        raise ValueError("Invalid host identifier")
    if not isinstance(host["release"], str) or not host["release"].strip():
        raise ValueError("Invalid host release")
    if host["architecture"] not in ("amd64", "x64", "arm64") or host["role"] not in (
        "workstation", "server", "container", "kubernetes", "virtualization", "vpn"
    ):
        raise ValueError("Invalid host architecture or role")
    if host["family"] not in ("linux", "windows", "macos"):
        raise ValueError("Invalid host family")
    field = {"linux": "distribution", "windows": "edition", "macos": None}[host["family"]]
    if field and (not isinstance(host.get(field), str) or not host[field].strip()):
        raise ValueError("Invalid host family or distribution")
    return host


def provider_candidate(provider, release, role, sources):
    candidate = dict(provider)
    source_id = candidate.get("source_id")
    if "content_by_release" in candidate:
        content = dict(candidate.pop("content_by_release")[release])
        if "profile_by_role" in content:
            content["native_profile"] = content.pop("profile_by_role")[role]
        candidate["native_content"] = content
        source_id = content["source_id"]
    if source_id is None:
        return candidate
    identity = {"id": source_id, "qualification": "required"}
    if source_id in sources.assets:
        asset = sources.assets[source_id]
        identity.update(release=asset.release, sha256=asset.sha256)
    elif source_id in sources.repositories:
        repository = sources.repositories[source_id]
        identity.update(release=repository["release"], commit=repository["commit"])
    elif source_id in sources.references:
        reference = sources.references[source_id]
        identity.update(release=reference["release"], sha256=reference["sha256"])
    elif source_id in sources.unqualified:
        identity["reason"] = sources.unqualified[source_id]
    else:
        raise ValueError("Unrecognized provider source")
    candidate["source_identity"] = identity
    return candidate


def read_json(path):
    path = Path(path).absolute()
    with TrustedDirectory(path.parent) as directory:
        return json.loads(directory.read(path.name))


def runtime_revision():
    digest = hashlib.sha256()
    for directory_path in (DATA.parent, DATA):
        with TrustedDirectory(directory_path) as directory:
            for name in sorted(os.listdir(directory.fd)):
                if directory_path == DATA or name.endswith((".py", ".sh")):
                    raw = directory.read(name, max_bytes=8 * 1024 * 1024)
                    digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(raw).digest())
    return "sha256-" + digest.hexdigest()


def policy_documents(host, policy, exceptions, today):
    with TrustedDirectory(DATA) as directory:
        matrix = json.loads(directory.read("support-matrix.json"))
        catalogue_bytes = directory.read("controls.json")
        catalogue = json.loads(catalogue_bytes)
        sources = json.loads(directory.read("source-lock.json"))
        # The trusted package directory also contains the two executable jq filters.
        directory.read("support.jq")
        directory.read("resolve-policy.jq")
    return {
        "matrix": matrix, "catalogue": catalogue, "catalogue_digest": hashlib.sha256(catalogue_bytes).hexdigest(),
        "sources": sources, "host": host,
        "policy": policy, "exceptions": exceptions, "today": today,
    }

def policy_payload(policy_path, host, exceptions_path, today):
    return policy_documents(host, read_json(policy_path), read_json(exceptions_path), today)


def policy_input(policy_path, host_path, exceptions_path, today):
    return policy_payload(policy_path, read_json(host_path), exceptions_path, today)


def discover_profiles(host):
    validate_host(host)
    with TrustedDirectory(DATA) as directory:
        matrix = json.loads(directory.read("support-matrix.json"))
    if matrix.get("schema_version") != 1:
        raise ValueError("Unsupported security matrix")
    sources = load_release_manifest(DATA)
    matching = [target for target in matrix["targets"] if (
        target["family"] == host["family"]
        and target.get("distribution") == host.get("distribution")
        and host["release"] in target["release"]
        and host["architecture"] in target["architecture"]
        and ("edition" not in target or host.get("edition") in target["edition"])
    )]
    if not matching:
        raise UnsupportedHost("Unsupported host combination")
    if len(matching) != 1:
        raise ValueError("Ambiguous host combination in the trusted support matrix")
    target = matching[0]
    profiles = []
    for role in target["roles"]:
        identifiers = (host["family"], host.get("distribution") or host.get("edition"), host["release"], host["architecture"], role)
        profiles.append({
            "id": "-".join(identifier.replace(" ", "-") for identifier in identifiers if identifier is not None),
            "family": host["family"], "distribution": host.get("distribution"), "edition": host.get("edition"),
            "release": host["release"], "architecture": host["architecture"], "role": role,
            "providers": [provider_candidate(provider, host["release"], role, sources) for provider in target["providers"]],
            "role_advisories": [{key: advisory[key] for key in ("provider", "rules", "reason")} for advisory in matrix.get("role_advisories", []) if role in advisory["roles"]],
            "qualification": "required",
        })
    return profiles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="operation", required=True)
    profiles = operations.add_parser("profiles")
    profiles.add_argument("host")
    policy = operations.add_parser("policy-input")
    for field in ("policy", "host", "exceptions", "today"):
        policy.add_argument(field)
    identity = operations.add_parser("identity")
    for field in ("role", "id", "family", "distribution", "release", "architecture"):
        identity.add_argument(field)
    options = parser.parse_args()
    try:
        if options.operation == "identity":
            host = {field: getattr(options, field) for field in ("role", "id", "family", "release", "architecture")}
            if options.family == "linux":
                host["distribution"] = options.distribution
            result = validate_host(host)
        elif options.operation == "profiles":
            result = discover_profiles(read_json(options.host))
        else:
            result = policy_input(options.policy, options.host, options.exceptions, options.today)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(f"PDS security profile: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
