"""Prepare and identify isolated mSCP assessments from the pinned local sources."""

import os
import pwd
import re
import subprocess
import uuid
from pathlib import Path

import mscp_bundle
import mscp_interpreter
import mscp_python
from artifacts import TrustedDirectory, verify_source_tree
from dependencies import load_release_manifest
from host_store import ensure_directory
from mscp_runtime import audit, generated_inputs
from profile_discovery import DATA, UnsupportedProvider, discover_profiles, runtime_revision
from reports import checked_digest, decoded, encoded


RUN = re.compile(r"setup-[a-f0-9]{32}")


def native_content(host):
    if host["family"] != "macos" or host["role"] != "workstation":
        raise UnsupportedProvider("mSCP requires the release-matched Apple workstation profile")
    return next(provider["native_content"] for provider in discover_profiles(host)[0]["providers"] if provider["id"] == "mscp")


def cache_name(content):
    source_id = content["source_id"]
    manifest = load_release_manifest()
    runtime = mscp_interpreter.interpreter_pin()
    with TrustedDirectory(DATA) as data:
        requirements_digest = checked_digest(data.read(f"{source_id}-requirements.txt"))
    identity = {"source": manifest.repositories[source_id], "runtime": runtime.sha256,
                "requirements": requirements_digest, "pds_revision": runtime_revision()}
    return f"{source_id}-{checked_digest(encoded(identity))}"


def verify_run(host, run):
    content = native_content(host)
    source_id = content["source_id"]
    bundle = mscp_bundle.read_bundle(load_release_manifest(), source_id, run / "source")
    verify_source_tree(bundle, run / "source" / source_id, max_file_bytes=mscp_bundle.MAX_TREE_BYTES)
    mscp_interpreter.verify_runtime(run / "runtime")
    with TrustedDirectory(DATA) as data, TrustedDirectory(run / "primary/wheelhouse", private=True) as wheels:
        pins = mscp_python.parse_wheel_lock(data.read(f"{source_id}-requirements.txt"))
        mscp_python.verify_wheels(wheels, pins)
    _, _, inventory, generated, upstream = generated_inputs(run / "inputs", source_id, owner_uid=os.geteuid())
    if len(inventory) != content["inventory_count"]:
        raise ValueError("The prepared mSCP baseline differs from its verified inventory")
    return {"content": content, "inputs": run / "inputs", "inventory": inventory, "generated": generated, "upstream_sha256": upstream}


def prepared(host, tools):
    content = native_content(host)
    cache = Path(tools).absolute() / "mscp-cache" / cache_name(content)
    with TrustedDirectory(cache, private=True) as directory:
        selection = decoded(directory.read("selected.json", max_bytes=4096))
        if set(selection) != {"schema_version", "run"} or selection["schema_version"] != 1 or not RUN.fullmatch(selection["run"]):
            raise ValueError("The local verified mSCP preparation reference is invalid")
        with TrustedDirectory(directory.path / selection["run"], private=True) as run:
            return verify_run(host, run.path)


def generate_with_runtime(runtime, source_id, source, destination, username, offline):
    script = Path(__file__).absolute().parent / "mscp_python.py"
    with TrustedDirectory(script.parent) as directory:
        directory.read(script.name)
    arguments = [str(runtime), "-E", "-s", "-B", str(script), source_id, str(source), str(destination.path), "--generate-for-user", username]
    if offline is not None:
        arguments += ["--offline", str(offline)]
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "HOME": str(destination.path), "TMPDIR": str(destination.path),
                   "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.run(arguments, cwd=destination.path, env=environment, capture_output=True, timeout=600, check=False, umask=0o077)
    destination.write_new("preparation.stdout", process.stdout)
    destination.write_new("preparation.stderr", process.stderr)
    if process.returncode:
        raise ValueError("Pinned native mSCP preparation did not complete")


def prepare(host, tools, offline):
    content = native_content(host)
    source_id = content["source_id"]
    with ensure_directory(tools, "mscp-cache", 0o700) as cache, ensure_directory(cache, cache_name(content), 0o700) as revision:
        if "selected.json" in os.listdir(revision.fd):
            return prepared(host, tools.path)
        with revision.create_run("setup-" + uuid.uuid4().hex) as run:
            with run.create_run("source") as source, run.create_run("runtime") as runtime_directory:
                mscp_bundle.provision(source.path, source_id, offline=offline)
                runtime = mscp_interpreter.provision(runtime_directory.path, offline=offline)
                username = pwd.getpwuid(os.geteuid()).pw_name
                with run.create_run("primary") as primary, run.create_run("reproduced") as replay:
                    wheels = Path(offline).absolute() / f"{source_id}-wheels" if offline is not None else None
                    generate_with_runtime(runtime, source_id, source.path, primary, username, wheels)
                    generate_with_runtime(runtime, source_id, source.path, replay, username, primary.path / "wheelhouse")
                    if primary.read("inventory.json") != replay.read("inventory.json"):
                        raise ValueError("Independent mSCP baseline generation differs")
                    with TrustedDirectory(primary.path / "generated", private=True) as first, TrustedDirectory(replay.path / "generated", private=True) as second, run.create_run("inputs") as inputs:
                        for name in ("upstream-compliance.sh", "generated-inventory.json"):
                            raw = first.read(name, max_bytes=mscp_bundle.MAX_TREE_BYTES)
                            if raw != second.read(name, max_bytes=mscp_bundle.MAX_TREE_BYTES):
                                raise ValueError("Independent native mSCP script generation differs")
                            inputs.write_new(name, raw)
                        inputs.write_new("inventory.json", primary.read("inventory.json"))
                        inputs.write_new("generator-identity.json", first.read("generator-identity.json"))
                        inputs.write_new("independent-identity.json", second.read("generator-identity.json"))
            result = verify_run(host, run.path)
            revision.write_new("selected.json", encoded({"schema_version": 1, "run": run.path.name}))
            return result


def principal_scope(username):
    """Use the established local scope contract and preserve its native UID binding."""
    try:
        principal = pwd.getpwnam(username)
    except KeyError as error:
        raise ValueError("The selected local Apple account is absent") from error
    if principal.pw_name != username or principal.pw_uid == 0:
        raise ValueError("An explicit non-root Apple account is required")
    script = DATA.parent / "profiles.sh"
    with TrustedDirectory(script.parent) as directory:
        directory.read(script.name)
    arguments = ["/bin/bash", "-c", 'source "$1"; pds_security_scope "$2"', "pds-scope", str(script), username]
    process = subprocess.run(arguments, env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}, capture_output=True, timeout=30, check=False)
    if process.returncode:
        raise ValueError("The selected local Apple account is inaccessible or ambiguous")
    scope = decoded(process.stdout)
    if scope["kind"] != "user" or scope["principal"]["id"] != str(principal.pw_uid):
        raise ValueError("The selected Apple account differs from its native scope record")
    return scope


def collect(host, candidate, directory, tools, target_user):
    verified = prepared(host, tools)
    content = verified["content"]
    if candidate["native_content"] != content:
        raise ValueError("The prepared mSCP content differs from the selected profile")
    # The upstream engine requires elevated check access and an explicitly
    # resolved target account. Machine-scope/ordinary audits retain every rule
    # with unavailable coverage instead of silently assessing the operator.
    if target_user is None or os.geteuid() != 0:
        result = {"outcome": "incomplete", "coverage": "unavailable", "rules": [{"id": rule, "assessment": "not_checked"} for rule in verified["inventory"]],
                  "source_id": content["source_id"], "upstream_sha256": verified["upstream_sha256"], "generated_check_count": len(verified["generated"]),
                  "reason": "explicit_elevated_target_principal_required"}
        directory.write_new("normalized.json", encoded(result))
        evidence = "native/mscp/normalized.json"
    else:
        result = audit(content["source_id"], verified["inputs"], directory.path, target_user)
        evidence = "native/mscp/native/normalized.json"
    checks = [{"id": rule["id"], "assessment": rule["assessment"], "remediation": "manual", "expected": None, "observed": None, "evidence": evidence} for rule in result["rules"]]
    return {"id": "mscp", "version": content["source_release"], "source_version": content["source_release"], "profile": candidate["profile"],
            "content_digest": content["sha256"], "outcome": result["outcome"], "coverage": result["coverage"], "checks": checks}
