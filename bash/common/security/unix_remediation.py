"""Bind reviewed typed Unix actions to a verified local assessment and approval."""

import hashlib
import hmac
import json
import os
import re
import uuid
from pathlib import Path

import apt_packages
import lynis_bundle
import mscp_provider
import scap_runtime
from artifacts import TrustedDirectory
from dependencies import load_release_manifest
from host_identity import current_host_binding
from host_store import host_store_paths
from profile_discovery import discover_profiles, local_host, policy_documents, runtime_revision
from reports import REPORT_NAME, InvalidPolicy, assessment_policy_inputs, checked_digest, decoded, encoded, filter_result, load_bound_report, read_sealed_native_json
from transactions import Conflict, MAX_LEDGER_BYTES, TransactionStore, canonical, equal, now, require_id
from unix_setup import tool_directory
from unix_actions import adapter_for, available_actions, resource_for


SCOPE = {"kind": "machine", "principal": None, "privilege": "elevated"}


def require_admin():
    if os.geteuid() != 0:
        raise PermissionError("Approved host remediation requires elevated local ownership")


def verify_provider_tools(host, resolved, report, tools):
    candidates = next(profile["providers"] for profile in discover_profiles(host) if profile["role"] == host["role"])
    versions = {provider["id"]: provider for provider in report["providers"]}
    if set(versions) != {reference["id"] for reference in resolved["policy"]["providers"]}:
        raise Conflict("The assessed native provider inventory differs from the resolved policy")
    for reference in resolved["policy"]["providers"]:
        provider_id = reference["id"]
        observed = versions[provider_id]
        if observed["content_digest"] != reference["digest"] or observed["profile"] != reference["profile"]:
            raise Conflict("The native assessment content binding changed")
        if provider_id == "pds":
            if observed["version"] != reference["version"]:
                raise Conflict("The native PDS control catalogue changed")
        elif provider_id == "lynis":
            pin = load_release_manifest().require_asset("lynis")
            bundle = lynis_bundle.read_bundle(pin, tools)
            lynis_bundle.verify_bundle(bundle, tools / "lynis")
            if observed["version"] != pin.release:
                raise Conflict("The local Lynis release differs from the assessed release")
        elif provider_id == "openscap":
            candidate = next(item for item in candidates if item["id"] == provider_id)
            pins = [pin for pin in apt_packages.load_pins() if (pin.distribution, pin.release) == (host["distribution"], host["release"])]
            scanner = scap_runtime.installed_scanner_pin(pins)
            if scanner.version != observed["version"]:
                raise Conflict("The local OpenSCAP executable version changed")
            scap_runtime.inspect_runtime(pins, tools / "scap-content", [candidate["native_content"]])
        elif provider_id == "mscp":
            prepared = mscp_provider.prepared(host, tools)
            content = prepared["content"]
            if observed["version"] != content["source_release"] or observed["content_digest"] != content["sha256"]:
                raise Conflict("The local verified mSCP source differs from the assessed release")
        else:
            raise Conflict("The assessed provider is unavailable for approved local mutation")


def report_context(report_path, tools, state_directory):
    binding = current_host_binding(state_directory)
    report = load_bound_report(report_path, tools, binding)
    host = local_host(report["host"]["role"], report["host"]["id"])
    if report["scope"] != SCOPE or report["host"] != host or report["pds_revision"] != runtime_revision():
        raise Conflict("The elevated machine, selected role or PDS source revision changed")
    resolved = read_sealed_native_json(report_path, report, "resolved-policy.json")
    policy = resolved["policy"]
    if report["policy"] != {"id": policy["id"], "revision": policy["revision"], "digest": checked_digest(encoded(policy))}:
        raise Conflict("The sealed policy reference differs from the assessment")
    recorded_inputs = read_sealed_native_json(report_path, report, "policy-input-binding.json")
    current_inputs, documents = assessment_policy_inputs(recorded_inputs["policy"]["path"], recorded_inputs["exceptions"]["path"])
    if current_inputs != recorded_inputs:
        raise Conflict("The consumer policy or exceptions changed since assessment")
    payload = policy_documents(host, documents["policy"], documents["exceptions"], now().split("T")[0])
    try:
        verified = filter_result(tools, payload, filter_name="resolve-policy.jq")
    except InvalidPolicy as error:
        raise Conflict("The approved policy or exceptions are no longer applicable") from error
    if verified != resolved:
        raise Conflict("The assessed policy or exceptions are no longer current")
    verify_provider_tools(host, resolved, report, tools)
    with TrustedDirectory(Path(report_path).parent, private=True, owner_uid=0) as directory:
        raw = directory.read(REPORT_NAME, max_bytes=MAX_LEDGER_BYTES)
        manifest = decoded(directory.read("integrity.json", max_bytes=MAX_LEDGER_BYTES))
        digest = checked_digest(raw)
        if decoded(raw) != report or manifest["report"] != {"path": REPORT_NAME, "sha256": digest}:
            raise Conflict("The completed assessment changed after verification")
    references = [{key: provider[key] for key in ("id", "version", "content_digest")} for provider in report["providers"]]
    return {"host_binding": binding, "scope": SCOPE, "policy": report["policy"], "report_id": report["run_id"],
            "report_digest": digest, "tools": references}, report


def candidate_actions(report, ledger):
    allowed = available_actions(report["host"])
    actions, manual = [], []
    for check in report["checks"]:
        if not check["selected"] or check["waiver"] is not None or check["assessment"] in ("pass", "not_applicable"):
            continue
        if check["provider"] != "pds" or check["id"] not in allowed or check["assessment"] != "fail" or check["remediation"] != "automated":
            manual.append({"provider": check["provider"], "id": check["id"]})
            continue
        adapter = adapter_for({"id": check["id"]})
        resource = resource_for(check["id"])
        try:
            action = adapter.plan_action(ledger.owners.get(resource))
        except Conflict:
            manual.append({"provider": check["provider"], "id": check["id"]})
            continue
        if not equal(action["before"]["value"], check["observed"]):
            raise Conflict("A selected native resource changed since assessment")
        actions.append(action)
    return actions, manual


def plan(report_path, output_path):
    require_admin()
    paths = host_store_paths()
    report_path, output_path, tools = Path(report_path).absolute(), Path(output_path).absolute(), tool_directory()
    if report_path.name != REPORT_NAME or output_path.name == REPORT_NAME or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", output_path.name):
        raise ValueError("A completed report and separate safe new plan filename are required")
    context = lambda: report_context(report_path, tools, paths["transactions"])[0]
    store = TransactionStore(paths["transactions"], paths["lock"], context, adapter_for)
    with store.locked() as (directory, ledger), TrustedDirectory(output_path.parent, private=True, owner_uid=0) as output:
        try:
            os.stat(output_path.name, dir_fd=output.fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise Conflict("The selected plan output already exists")
        binding, report = report_context(report_path, tools, paths["transactions"])
        actions, manual = candidate_actions(report, ledger)
        plan_id = "plan-" + uuid.uuid4().hex
        approved = {**binding, "schema_version": 1, "plan_id": plan_id, "created_at": now(), "actions": actions}
        digest = store.register_plan_locked(directory, ledger, approved)
        directory.write_new(f"context-{plan_id}.json", canonical({"schema_version": 1, "report": str(report_path), "tools": str(tools)}))
        output.write_new(output_path.name, canonical(approved))
        return {"plan_id": plan_id, "digest": digest, "actions": len(actions), "manual": manual}


def apply(plan_path, approved_digest):
    require_admin()
    paths = host_store_paths()
    path = Path(plan_path).absolute()
    with TrustedDirectory(path.parent, private=True, owner_uid=0) as exported:
        raw = exported.read(path.name, max_bytes=MAX_LEDGER_BYTES)
    if not isinstance(approved_digest, str) or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), approved_digest):
        raise Conflict("The supplied digest does not approve the exact plan bytes")
    approved = json.loads(raw)
    plan_id = require_id(approved["plan_id"])
    with TrustedDirectory(paths["transactions"], private=True, owner_uid=0) as directory:
        reference = json.loads(directory.read(f"context-{plan_id}.json", max_bytes=16384))
    if set(reference) != {"schema_version", "report", "tools"} or reference["schema_version"] != 1:
        raise Conflict("The local registered plan context is invalid")
    context = lambda: report_context(Path(reference["report"]), Path(reference["tools"]), paths["transactions"])[0]
    store = TransactionStore(paths["transactions"], paths["lock"], context, adapter_for,
                             recovery_context=lambda: {"host_binding": current_host_binding(paths["transactions"]), "scope": SCOPE})
    return store.apply(plan_id, approved_digest)


def rollback(transaction_id):
    require_admin()
    paths = host_store_paths()
    context = lambda: {"host_binding": current_host_binding(paths["transactions"]), "scope": SCOPE}
    store = TransactionStore(paths["transactions"], paths["lock"], context, adapter_for)
    return store.rollback(transaction_id)
