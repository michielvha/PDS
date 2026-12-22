"""Coordinate verified local Unix assessment providers in one private report."""

import json
import os
import subprocess
import uuid
from datetime import datetime, timezone

import lynis_audit
import macos_management
import mscp_provider
import native_controls
import scap_runtime
from artifacts import OperationLock, TrustedDirectory
from apt_packages import load_pins
from dependencies import load_release_manifest
from host_identity import current_host_binding
from profile_discovery import DATA, UnsupportedProvider, discover_profiles, local_host, policy_documents, policy_input
from reports import assessment_policy_inputs, checked_digest, encoded, filter_result, finish_assessment
from transactions import Conflict, Ledger, equal
from unix_actions import adapter_for, available_actions, resource_for


def timestamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalized_checks(rules, evidence):
    return [{"id": rule["id"], "assessment": rule["assessment"], "remediation": "manual",
             "expected": None, "observed": None, "evidence": evidence} for rule in rules]


def collect_pds(host, directory, ssh_scope, owners=None):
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
    allowed = available_actions(host) if owners is not None else set()
    for check in checks:
        control = check["id"]
        if host["family"] == "macos" and evidence["native"]["management"]["settings"].get(control, {}).get("forced") is True:
            check["remediation"] = "externally_managed"
        elif control in allowed and check["assessment"] in ("pass", "fail"):
            try:
                action = adapter_for({"id": control}).plan_action(owners.get(resource_for(control)))
                if equal(action["before"]["value"], check["observed"]):
                    check["remediation"] = "automated"
            except (Conflict, OSError, ValueError, subprocess.SubprocessError):
                pass
    expected_ids = {item["id"] for item in controls.values() if item["platform"] == host["family"]}
    if {check["id"] for check in checks} != expected_ids or len(checks) != len(expected_ids):
        raise ValueError("PDS native assessment does not cover the exact platform catalogue")
    known = [check for check in checks if check["assessment"] in ("pass", "fail", "not_applicable")]
    complete = len(known) == len(checks)
    coverage = "complete" if complete else "partial" if known else "unavailable"
    outcome = "incomplete" if not complete else "unsatisfied" if any(check["assessment"] == "fail" for check in checks) else "satisfied"
    return {"id": "pds", "version": "1", "source_version": "1", "profile": host["role"], "content_digest": checked_digest(raw),
            "outcome": outcome, "coverage": coverage, "checks": checks}


def collect_lynis(host, directory, tool_directory, execution_directory):
    pin = load_release_manifest().require_asset("lynis")
    role = "workstation" if host["role"] == "workstation" else "server"
    result = lynis_audit.audit(tool_directory, directory.path, role, execution_directory=execution_directory)
    evidence = "native/lynis/native/normalized.json"
    return {"id": "lynis", "version": result["version"], "source_version": pin.release, "profile": "system", "content_digest": pin.sha256,
            "outcome": result["outcome"], "coverage": result["coverage"], "checks": normalized_checks(result["rules"], evidence)}


def collect_openscap(host, candidate, directory, content_directory, require_native_selection=False):
    pins = [pin for pin in load_pins() if (pin.distribution, pin.release) == (host["distribution"], host["release"])]
    scanner = scap_runtime.installed_scanner_pin(pins)
    content = candidate["native_content"]
    result = scap_runtime.audit_native_profile(pins, content_directory, content, directory.path)
    if require_native_selection and not result["selection_qualified"]:
        raise ValueError("The native OpenSCAP selection differs from the built-in policy inventory")
    return {"id": "openscap", "version": scanner.version, "source_version": content["source_release"], "profile": result["profile"],
            "content_digest": result["content_sha256"], "outcome": result["outcome"], "coverage": result["coverage"],
            "checks": normalized_checks(result["rules"], "native/openscap/native/normalized.json")}


def audit(policy_path, exceptions_path, role, host_id, output, lock_path, tools, *, revision, lynis_directory=None,
          openscap_directory=None, ssh_scope=None, lock_owner=0, binding_directory=None, require_native_selection=False,
          target_user=None):
    """Run machine-scope assessment with explicitly provisioned dependencies.

    This coordinator is internal until the supported provider and principal
    matrix, setup and public command contracts are qualified.
    """
    host = local_host(role, host_id)
    candidates = next((profile["providers"] for profile in discover_profiles(host) if profile["role"] == role), None)
    if candidates is None:
        raise UnsupportedProvider("The local operating system does not support this assessment role")
    with OperationLock(lock_path, owner_uid=lock_owner), TrustedDirectory(output) as parent:
        with parent.create_run("audit-" + uuid.uuid4().hex) as run, run.create_run("native") as native, run.create_run("execution") as execution:
            started = timestamp()
            binding = None
            inputs = None
            owners = None
            if binding_directory is not None:
                if os.geteuid() != 0 or lock_owner != 0:
                    raise PermissionError("A private administrative host binding requires root ownership")
                binding = current_host_binding(binding_directory)
                with TrustedDirectory(binding_directory, private=True, owner_uid=0) as state:
                    owners = Ledger(state).owners
                native.write_new("host-binding.json", encoded({"schema_version": 1, "binding": binding}))
            host_path = native.path / "host.json"
            native.write_new("host.json", encoded(host))
            if binding is not None:
                inputs, documents = assessment_policy_inputs(policy_path, exceptions_path)
                native.write_new("policy-input-binding.json", encoded(inputs))
                payload = policy_documents(host, documents["policy"], documents["exceptions"], started.split("T")[0])
            else:
                payload = policy_input(policy_path, host_path, exceptions_path, started.split("T")[0])
            resolved = filter_result(tools, payload, filter_name="resolve-policy.jq")
            native.write_new("resolved-policy.json", encoded(resolved))
            scope = {"kind": "machine", "principal": None, "privilege": "elevated" if os.geteuid() == 0 else "unprivileged"}
            if target_user is not None:
                if host["family"] != "macos" or not any(reference["id"] == "mscp" for reference in resolved["policy"]["providers"]):
                    raise UnsupportedProvider("The selected target principal requires its native mSCP assessment adapter")
                scope = mscp_provider.principal_scope(target_user)
                owners = None
            providers = []
            for reference in resolved["policy"]["providers"]:
                provider_id = reference["id"]
                with native.create_run(provider_id) as directory:
                    if provider_id == "pds":
                        result = collect_pds(host, directory, ssh_scope, owners)
                    elif provider_id == "lynis" and lynis_directory is not None:
                        result = collect_lynis(host, directory, lynis_directory, execution.path)
                    elif provider_id == "openscap" and openscap_directory is not None:
                        candidate = next(item for item in candidates if item["id"] == provider_id)
                        result = collect_openscap(host, candidate, directory, openscap_directory, require_native_selection)
                    elif provider_id == "mscp":
                        candidate = next(item for item in candidates if item["id"] == provider_id)
                        result = mscp_provider.collect(host, candidate, directory, tools, target_user)
                    else:
                        raise UnsupportedProvider("The requested assessment provider lacks a qualified local adapter or provisioned dependency")
                    providers.append(result)
            if target_user is not None and mscp_provider.principal_scope(target_user) != scope:
                raise ValueError("The selected native Apple principal changed during assessment")
            if binding is not None:
                if current_host_binding(binding_directory) != binding:
                    raise ValueError("The native administrative host binding changed during assessment")
                if assessment_policy_inputs(policy_path, exceptions_path)[0] != inputs:
                    raise ValueError("The consumer policy or exceptions changed during assessment")
            return finish_assessment(run, resolved, host, scope, providers, tools, revision=revision, started_at=started, finished_at=timestamp())
