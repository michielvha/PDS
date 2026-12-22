"""Materialize an exact built-in policy from verified local native content."""

import json
from pathlib import Path

import mscp_provider

from artifacts import TrustedDirectory
from dependencies import load_release_manifest
from lynis_audit import core_inventory
from lynis_bundle import read_bundle, verify_bundle
from profile_discovery import DATA, UnsupportedProvider, discover_profiles, local_host, validate_host
from reports import checked_digest, encoded
from scap_content import MAX_DATASTREAM_BYTES, inspect_datastream


def select_profile(profile_id, host_id):
    host = validate_host(local_host("workstation", host_id))
    matches = [candidate for candidate in discover_profiles(host) if candidate["id"] == profile_id]
    if len(matches) != 1:
        raise UnsupportedProvider("The built-in profile does not match the native host")
    candidate = matches[0]
    host["role"] = candidate["role"]
    linux = host["family"] == "linux"
    apt = (linux and (host["distribution"], host["release"]) in (("ubuntu", "22.04"), ("ubuntu", "24.04"), ("debian", "12"), ("debian", "13"))
           and host["architecture"] == "amd64" and host["role"] in ("workstation", "server", "container", "kubernetes"))
    fedora = (linux and host["distribution"] == "fedora" and host["release"] == "43" and host["architecture"] == "amd64"
              and host["role"] in ("workstation", "server", "container", "virtualization", "vpn"))
    oracle = (linux and host["distribution"] == "ol" and host["release"] == "9"
              and host["architecture"] in ("amd64", "arm64") and host["role"] == "server")
    rocky = (linux and host["distribution"] == "rocky" and host["release"] == "9" and host["architecture"] == "amd64" and host["role"] == "server")
    arch = (linux and host["distribution"] == "arch" and host["release"] == "rolling" and host["architecture"] == "amd64"
            and host["role"] in ("workstation", "server"))
    apple = (host["family"] == "macos" and host["role"] == "workstation"
             and (host["release"], host["architecture"]) in (("26", "arm64"), ("26", "x64"), ("27", "arm64")))
    if not (apt or fedora or oracle or rocky or arch or apple):
        raise UnsupportedProvider("The built-in profile requires qualified native source selection evidence")
    return host, candidate


def source_rule(provider, identifier, *, selected=True, required=False, expected=None):
    return {"provider": provider, "id": identifier, "selected": selected, "required": required, "expected": expected}


def materialize(host, profile, tools):
    providers, rules = [], []
    for candidate in profile["providers"]:
        identifier = candidate["id"]
        if identifier == "pds":
            with TrustedDirectory(DATA) as data:
                raw = data.read("controls.json", max_bytes=1024 * 1024)
            catalogue = json.loads(raw)
            providers.append({"id": "pds", "profile": host["role"], "version": str(catalogue["schema_version"]), "digest": checked_digest(raw)})
            for control in catalogue["controls"]:
                if control["platform"] != host["family"]:
                    continue
                ssh = control["id"].startswith("linux.ssh-")
                rules.append(source_rule("pds", control["id"], selected=not ssh or host["role"] == "server", required=not ssh, expected=control["expected"]))
        elif identifier == "lynis":
            pin = load_release_manifest().require_asset("lynis")
            bundle = read_bundle(pin, tools)
            verify_bundle(bundle, tools / "lynis")
            providers.append({"id": "lynis", "profile": candidate["profile"], "version": pin.release, "digest": pin.sha256})
            rules.extend(source_rule("lynis", rule) for rule in sorted(core_inventory(bundle)))
        elif identifier == "openscap":
            content = candidate["native_content"]
            filename = content["archive_member"].rsplit("/", 1)[-1]
            with TrustedDirectory(tools / "scap-content", private=True) as directory:
                inventory = inspect_datastream(directory.read(filename, max_bytes=MAX_DATASTREAM_BYTES), content)
            if not inventory["selected_rules"]:
                raise UnsupportedProvider("The verified native profile has no independently resolved selection")
            selected = set(inventory["selected_rules"])
            advisory = {rule for item in profile.get("role_advisories", []) if item["provider"] == "openscap" for rule in item["rules"]}
            providers.append({"id": "openscap", "profile": inventory["profile_id"], "version": content["source_release"], "digest": inventory["sha256"]})
            rules.extend(source_rule("openscap", rule, selected=rule in selected, required=rule in selected and rule not in advisory) for rule in inventory["rules"])
        elif identifier == "mscp":
            prepared = mscp_provider.prepared(host, tools)
            content = prepared["content"]
            providers.append({"id": "mscp", "profile": candidate["profile"], "version": content["source_release"], "digest": content["sha256"]})
            rules.extend(source_rule("mscp", rule, required=True) for rule in prepared["inventory"])
        else:
            raise UnsupportedProvider("The built-in provider lacks qualified local content")
    policy = {"schema_version": 1, "id": profile["id"], "target": {key: value for key, value in host.items() if key != "id"},
              "providers": providers, "rules": rules}
    policy["revision"] = "sha256-" + checked_digest(encoded(policy))
    return policy


def materialized_path(host, candidate, tools, *, directory=None):
    tools = Path(tools).absolute()
    policy = materialize(host, candidate, tools)
    raw = encoded(policy)
    name = f"{candidate['id']}-{checked_digest(raw)}.json"
    if directory is not None:
        try:
            previous = directory.read(name)
        except FileNotFoundError:
            directory.write_new(name, raw)
        else:
            if previous != raw:
                raise ValueError("An existing built-in policy differs from its verified materialization")
        return directory.path / name
    with TrustedDirectory(tools / "profiles", private=True) as existing:
        if existing.read(name) != raw:
            raise ValueError("The cached built-in policy differs from its verified materialization")
        return existing.path / name
