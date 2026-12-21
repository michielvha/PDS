"""Coordinate verified local Unix assessment providers in one private report."""

import json
import os
import platform
import uuid
from datetime import datetime, timezone

import lynis_audit
import macos_management
import native_controls
import scap_runtime
from artifacts import OperationLock, TrustedDirectory
from apt_packages import load_pins
from dependencies import load_release_manifest
from lynis_bundle import read_bundle
from profile_discovery import DATA, discover_profiles, policy_input
from reports import checked_digest, encoded, filter_result, finish_assessment


def timestamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def local_host(role, host_id):
    system = platform.system()
    architecture = platform.machine()
    if system == "Linux":
        distribution = platform.freedesktop_os_release()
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


def normalized_checks(rules, evidence):
    return [{"id": rule["id"], "assessment": rule["assessment"], "remediation": "manual",
             "expected": None, "observed": None, "evidence": evidence} for rule in rules]


def collect_pds(host, directory, ssh_scope):
    with TrustedDirectory(DATA) as data:
        raw = data.read("controls.json")
    catalogue = json.loads(raw)
    if catalogue["schema_version"] != 1:
        raise ValueError("Unsupported PDS control catalogue")
    controls = {item["id"]: item for item in catalogue["controls"]}
    evidence = native_controls.collect(ssh_scope, controls=controls)
    if host["family"] == "macos":
        evidence["native"]["management"] = macos_management.collect()
    directory.write_new("observations.json", encoded(evidence["native"]))
    checks = [{**check, "evidence": "native/pds/observations.json"} for check in evidence["checks"]]
    expected_ids = {item["id"] for item in controls.values() if item["platform"] == host["family"]}
    if {check["id"] for check in checks} != expected_ids or len(checks) != len(expected_ids):
        raise ValueError("PDS native assessment does not cover the exact platform catalogue")
    known = [check for check in checks if check["assessment"] in ("pass", "fail", "not_applicable")]
    complete = len(known) == len(checks)
    coverage = "complete" if complete else "partial" if known else "unavailable"
    outcome = "incomplete" if not complete else "unsatisfied" if any(check["assessment"] == "fail" for check in checks) else "satisfied"
    return {"id": "pds", "version": "1", "source_version": "1", "profile": host["role"], "content_digest": checked_digest(raw),
            "outcome": outcome, "coverage": coverage, "checks": checks}


def collect_lynis(host, directory, tool_directory):
    pin = load_release_manifest().require_asset("lynis")
    if os.geteuid() == 0:
        # The pinned elevated scanner cannot currently isolate its PID file.
        inventory = lynis_audit.core_inventory(read_bundle(pin, tool_directory))
        result = {"version": pin.release, "coverage": "unavailable", "outcome": "incomplete",
                  "rules": [{"id": rule, "assessment": "not_checked"} for rule in inventory],
                  "errors": ["isolated_elevated_execution_unavailable"]}
        directory.write_new("unavailable.json", encoded(result))
        evidence = "native/lynis/unavailable.json"
    else:
        role = "workstation" if host["role"] == "workstation" else "server"
        result = lynis_audit.audit(tool_directory, directory.path, role)
        evidence = "native/lynis/native/normalized.json"
    return {"id": "lynis", "version": result["version"], "source_version": pin.release, "profile": "system", "content_digest": pin.sha256,
            "outcome": result["outcome"], "coverage": result["coverage"], "checks": normalized_checks(result["rules"], evidence)}


def collect_openscap(host, candidate, directory, content_directory):
    pins = [pin for pin in load_pins() if (pin.distribution, pin.release) == (host["distribution"], host["release"])]
    scanner = scap_runtime.installed_scanner_pin(pins)
    content = candidate["native_content"]
    result = scap_runtime.audit_native_profile(pins, content_directory, content, directory.path)
    return {"id": "openscap", "version": scanner.version, "source_version": content["source_release"], "profile": result["profile"],
            "content_digest": result["content_sha256"], "outcome": result["outcome"], "coverage": result["coverage"],
            "checks": normalized_checks(result["rules"], "native/openscap/native/normalized.json")}


def audit(policy_path, exceptions_path, role, host_id, output, lock_path, tools, *, revision, lynis_directory=None,
          openscap_directory=None, ssh_scope=None, lock_owner=0):
    """Run machine-scope assessment with explicitly provisioned dependencies.

    This coordinator is internal until the supported provider and principal
    matrix, setup and public command contracts are qualified.
    """
    host = local_host(role, host_id)
    candidates = next((profile["providers"] for profile in discover_profiles(host) if profile["role"] == role), None)
    if candidates is None:
        raise ValueError("The local operating system does not support this assessment role")
    with OperationLock(lock_path, owner_uid=lock_owner), TrustedDirectory(output) as parent:
        with parent.create_run("audit-" + uuid.uuid4().hex) as run, run.create_run("native") as native:
            started = timestamp()
            host_path = native.path / "host.json"
            native.write_new("host.json", encoded(host))
            payload = policy_input(policy_path, host_path, exceptions_path, started.split("T")[0])
            resolved = filter_result(tools, payload, filter_name="resolve-policy.jq")
            native.write_new("resolved-policy.json", encoded(resolved))
            scope = {"kind": "machine", "principal": None, "privilege": "elevated" if os.geteuid() == 0 else "unprivileged"}
            providers = []
            for reference in resolved["policy"]["providers"]:
                provider_id = reference["id"]
                with native.create_run(provider_id) as directory:
                    if provider_id == "pds":
                        result = collect_pds(host, directory, ssh_scope)
                    elif provider_id == "lynis" and lynis_directory is not None:
                        result = collect_lynis(host, directory, lynis_directory)
                    elif provider_id == "openscap" and openscap_directory is not None:
                        candidate = next(item for item in candidates if item["id"] == provider_id)
                        result = collect_openscap(host, candidate, directory, openscap_directory)
                    else:
                        raise ValueError("The requested assessment provider lacks a qualified local adapter or provisioned dependency")
                    providers.append(result)
            return finish_assessment(run, resolved, host, scope, providers, tools, revision=revision, started_at=started, finished_at=timestamp())
