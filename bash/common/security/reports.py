"""Seal private assessment evidence and compare verified completed reports."""

import hashlib
import hmac
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from artifacts import TrustedDirectory


DATA = Path(__file__).absolute().parent / "data"
REPORT_NAME = "assessment.json"
MANIFEST_NAME = "integrity.json"
MAX_REPORT_BYTES = 64 * 1024 * 1024
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024
MAX_ARTIFACTS = 8192
PART = re.compile(r"[A-Za-z0-9_.-]+")


class InvalidPolicy(ValueError):
    """The trusted shared resolver rejected the submitted policy or exceptions."""


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def unique_fields(pairs):
    value = {}
    for key, entry in pairs:
        if key in value:
            raise ValueError("Duplicate assessment JSON field")
        value[key] = entry
    return value


def decoded(raw):
    return json.loads(raw, object_pairs_hook=unique_fields)


def checked_digest(raw):
    return hashlib.sha256(raw).hexdigest()


def filter_result(tools, payload, *, filter_name="compare-assessments.jq"):
    """Use the PDS-pinned jq runtime and checked-in report contract."""
    if filter_name not in ("resolve-policy.jq", "assessment-policy.jq", "compare-assessments.jq"):
        raise ValueError("Unsupported PDS assessment contract")
    with TrustedDirectory(DATA) as data:
        for name in ("support.jq", "assessment-common.jq", filter_name):
            data.read(name)
        arguments = ["-e", "-L", str(data.path), "-f", str(data.path / filter_name)]
        result = subprocess.run([sys.executable, "-E", "-s", "-B", str(data.path.parent / "dependencies.py"),
                                 "run-jq", str(tools), "--", *arguments], input=encoded(payload),
                                capture_output=True, check=False, timeout=120)
    if result.returncode:
        if filter_name == "resolve-policy.jq" and result.returncode in (4, 5):
            raise InvalidPolicy("The security policy or exceptions are invalid or incompatible")
        raise ValueError("PDS report validation or comparison failed")
    return decoded(result.stdout)


def validate_report(report, tools):
    if filter_result(tools, {"validate": report}) is not True:
        raise ValueError("Malformed PDS assessment report")


def artifact_inventory(run):
    """Hash the complete native evidence tree without following any links."""
    if not run.private:
        raise ValueError("Assessment evidence requires a private run directory")
    inventory = []
    pending = [("native",)]
    entries = 0
    while pending:
        parts = pending.pop()
        run.verify()
        # Native engines can create readable nested directories. The held
        # private run and native roots protect those descendants, and every
        # nested directory must still prohibit untrusted writers and links.
        with TrustedDirectory(run.path.joinpath(*parts), private=parts == ("native",)) as directory:
            for name in sorted(os.listdir(directory.fd)):
                if name in (".", "..") or not PART.fullmatch(name):
                    raise ValueError("Unsupported private evidence filename")
                child = (*parts, name)
                entries += 1
                if len(child) > 24 or entries > MAX_ARTIFACTS:
                    raise ValueError("Private assessment evidence inventory exceeds its limit")
                info = os.stat(name, dir_fd=directory.fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(child)
                else:
                    raw = directory.read(name, max_bytes=MAX_ARTIFACT_BYTES)
                    inventory.append({"path": "/".join(child), "sha256": checked_digest(raw)})
            directory.verify()
    run.verify()
    return sorted(inventory, key=lambda item: item["path"])


def seal(run, report, tools):
    """Finalize an existing private per-assessment run with a commit manifest.

    Callers write all scanner output into the run's private native directory.
    Only normalized report fields reach the assessment document. The raw
    diagnostics stay in the local run and are never returned by this function.
    """
    if not run.private or report.get("run_id") != run.path.name or "artifacts" in report:
        raise ValueError("The report must bind its run and derive its evidence inventory")
    inventory = artifact_inventory(run)
    completed = {**report, "artifacts": inventory}
    validate_report(completed, tools)
    raw = encoded(completed)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("Assessment report exceeds its size limit")
    manifest = {"schema_version": 1, "report": {"path": REPORT_NAME, "sha256": checked_digest(raw)}, "artifacts": inventory}
    run.write_new(REPORT_NAME, raw)
    # The final manifest is the commit marker. A run interrupted before this
    # point retains its evidence but cannot be used as a completed report.
    if artifact_inventory(run) != inventory:
        raise ValueError("Native evidence changed before report sealing")
    run.write_new(MANIFEST_NAME, encoded(manifest))
    return run.path / REPORT_NAME


def load(report_path, tools):
    """Read and validate the same immutable bytes consumed by report diff."""
    path = Path(report_path).absolute()
    if path.name != REPORT_NAME:
        raise ValueError("Expected the canonical completed assessment filename")
    with TrustedDirectory(path.parent, private=True) as run:
        manifest_raw = run.read(MANIFEST_NAME, max_bytes=MAX_REPORT_BYTES)
        manifest = decoded(manifest_raw)
        raw = run.read(REPORT_NAME, max_bytes=MAX_REPORT_BYTES)
        report = decoded(raw)
        if not isinstance(manifest, dict) or set(manifest) != {"schema_version", "report", "artifacts"} or manifest["schema_version"] != 1:
            raise ValueError("Invalid assessment integrity manifest")
        if manifest["report"] != {"path": REPORT_NAME, "sha256": checked_digest(raw)}:
            raise ValueError("Assessment report digest differs from its manifest")
        validate_report(report, tools)
        if report["run_id"] != run.path.name or report["artifacts"] != manifest["artifacts"] or artifact_inventory(run) != manifest["artifacts"]:
            raise ValueError("Assessment evidence differs from its completed inventory")
        if run.read(MANIFEST_NAME, max_bytes=MAX_REPORT_BYTES) != manifest_raw or run.read(REPORT_NAME, max_bytes=MAX_REPORT_BYTES) != raw:
            raise ValueError("Completed assessment changed during verification")
        return report


def finish_assessment(run, resolved, host, scope, providers, tools, *, revision, started_at, finished_at):
    """Reconcile exact verified provider observations with an already resolved policy."""
    normalized = filter_result(tools, {"resolved": resolved, "providers": providers}, filter_name="assessment-policy.jq")
    policy = resolved["policy"]
    report = {
        "schema_version": 1, "run_id": run.path.name, "started_at": started_at, "finished_at": finished_at,
        "pds_revision": revision, "host": host, "scope": scope,
        "policy": {"id": policy["id"], "revision": policy["revision"], "digest": checked_digest(encoded(policy))},
        **normalized,
    }
    return seal(run, report, tools)


def compare(before, after, tools):
    first = load(before, tools)
    second = load(after, tools)
    return filter_result(tools, {"before": first, "after": second})


def assessment_policy_inputs(policy_path, exceptions_path):
    """Read exact trusted consumer input bytes before resolving an actionable report."""
    records, documents = {}, {}
    for key, path in (("policy", policy_path), ("exceptions", exceptions_path)):
        location = Path(path).absolute()
        with TrustedDirectory(location.parent, owner_uid=0) as directory:
            raw = directory.read(location.name, max_bytes=MAX_REPORT_BYTES)
        records[key] = {"path": str(location), "sha256": checked_digest(raw)}
        documents[key] = decoded(raw)
    return {"schema_version": 1, **records}, documents


def read_sealed_native_json(report_path, report, filename, *, max_bytes=MAX_REPORT_BYTES):
    matches = [item for item in report["artifacts"] if item["path"] == "native/" + filename]
    if len(matches) != 1:
        raise ValueError("The completed report has no verified required native artifact")
    with TrustedDirectory(Path(report_path).absolute().parent / "native", private=True, owner_uid=0) as native:
        raw = native.read(filename, max_bytes=max_bytes)
    if not hmac.compare_digest(matches[0]["sha256"], checked_digest(raw)):
        raise ValueError("A required sealed native artifact changed")
    return decoded(raw)


def load_bound_report(report_path, tools, binding):
    """Verify a completed elevated report against the private local host binding."""
    if not isinstance(binding, str) or not re.fullmatch(r"[a-f0-9]{64}", binding):
        raise ValueError("Invalid current administrative host binding")
    report = load(report_path, tools)
    if report["scope"]["privilege"] != "elevated":
        raise ValueError("An actionable report must record elevated scope")
    recorded = read_sealed_native_json(report_path, report, "host-binding.json", max_bytes=1024)
    if (not isinstance(recorded, dict) or set(recorded) != {"schema_version", "binding"} or recorded["schema_version"] != 1
            or not isinstance(recorded["binding"], str) or not re.fullmatch(r"[a-f0-9]{64}", recorded["binding"])
            or not hmac.compare_digest(recorded["binding"], binding)):
        raise ValueError("The completed report belongs to a different administrative host binding")
    return report
