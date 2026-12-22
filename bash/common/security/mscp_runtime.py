"""Exercise a reproduced mSCP check-only script using private native evidence."""

import argparse
import hashlib
import json
import os
import platform
import pwd
import subprocess
import sys
from pathlib import Path

from artifacts import TrustedDirectory
from dependencies import load_release_manifest
from mscp_bundle import MAX_TREE_BYTES
from mscp_generator import check_rule_ids, isolate_script
from mscp_results import MAX_NATIVE_BYTES, parse


def generated_inputs(directory, source_id, *, owner_uid=0):
    manifest = load_release_manifest()
    source = manifest.repositories[source_id]
    baseline = next(record for record in source["files"] if "/baselines/" in "/" + record["path"])
    generator = next(record for record in source["files"] if record["path"] == "scripts/generate_guidance.py")
    with TrustedDirectory(directory, private=True, owner_uid=owner_uid) as inputs:
        identity = json.loads(inputs.read("generator-identity.json"))
        independent = json.loads(inputs.read("independent-identity.json"))
        inventory = json.loads(inputs.read("inventory.json"))
        generated = json.loads(inputs.read("generated-inventory.json"))
        original = inputs.read("upstream-compliance.sh", max_bytes=MAX_TREE_BYTES)
        actual_digest = hashlib.sha256(original).hexdigest()
        for record in (identity, independent):
            if (record["source_id"] != source_id or record["baseline_sha256"] != baseline["sha256"]
                    or record["generator_input_sha256"] != generator["sha256"] or record["upstream_sha256"] != actual_digest):
                raise ValueError("Generated mSCP script differs from independently reproduced verified content")
        if identity["generator_driver_sha256"] != independent["generator_driver_sha256"]:
            raise ValueError("The independently reproduced generator driver differs")
        rule_ids = check_rule_ids(original.decode("utf-8"))
        if (inventory["source_id"] != source_id or inventory["baseline_sha256"] != baseline["sha256"]
                or rule_ids != generated["checks"] or sorted(set(inventory["rules"]) - set(rule_ids)) != generated["not_generated"]
                or set(rule_ids) - set(inventory["rules"]) or len(set(inventory["rules"])) != len(inventory["rules"])
                or identity["baseline_rule_count"] != len(inventory["rules"]) or identity["generated_check_count"] != len(rule_ids)):
            raise ValueError("Generated mSCP inventory differs from the verified baseline")
        return Path(baseline["path"]).stem, original, inventory["rules"], rule_ids, actual_digest


def optional_artifact(directory, name):
    try:
        return directory.read(name, max_bytes=MAX_NATIVE_BYTES)
    except FileNotFoundError:
        return b""


def audit(source_id, directory, output, username):
    """Use a trusted local generation fixture that has been reproduced independently."""
    if platform.system() != "Darwin" or source_id != "mscp-" + platform.mac_ver()[0].split(".")[0] or os.geteuid() != 0:
        raise ValueError("Native mSCP assessment requires the matched elevated Apple host")
    target = pwd.getpwnam(username)
    if target.pw_name != username or target.pw_uid == 0:
        raise ValueError("An explicit non-root mSCP assessment principal is required")
    baseline, original, inventory, generated, upstream_digest = generated_inputs(directory, source_id)
    with TrustedDirectory(output, private=True, owner_uid=0) as parent, parent.create_run("native") as native:
        isolated = isolate_script(original, source_id, baseline, native.path, username, target.pw_uid)
        native.write_new("isolated-check.sh", isolated, executable=True)
        environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "HOME": str(native.path), "TMPDIR": str(native.path)}
        command = ["/bin/zsh", "-f"]
        script = str(native.path / "isolated-check.sh")
        syntax = subprocess.run([*command, "-n", script], cwd=native.path, env=environment, capture_output=True, timeout=30, check=False)
        if syntax.returncode:
            raise ValueError("Native mSCP check-only script failed syntax validation")
        try:
            process = subprocess.run([*command, script, "--check"], cwd=native.path, env=environment, capture_output=True,
                                     stdin=subprocess.DEVNULL, timeout=480, check=False, umask=0o077)
            code, stdout, stderr = process.returncode, process.stdout, process.stderr
        except subprocess.TimeoutExpired as error:
            code, stdout, stderr = 124, error.stdout or b"", error.stderr or b""
        native.write_new("stdout.txt", stdout)
        native.write_new("stderr.txt", stderr)
        plist = optional_artifact(native, f"org.{baseline}.audit.plist")
        log = optional_artifact(native, f"{baseline}_baseline.log")
        report = log if source_id == "mscp-26" else optional_artifact(native, f"{baseline}_baseline.csv")
        result = parse(source_id, inventory, generated, plist, report, code, principal_qualified=False)
        result.update(source_id=source_id, upstream_sha256=upstream_digest, isolated_sha256=hashlib.sha256(isolated).hexdigest(), exit_code=code)
        native.write_new("normalized.json", json.dumps(result, indent=2).encode())
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_id", choices=("mscp-26", "mscp-27"))
    parser.add_argument("directory")
    parser.add_argument("output")
    parser.add_argument("username")
    options = parser.parse_args()
    try:
        result = audit(options.source_id, options.directory, options.output, options.username)
        summary = {key: value for key, value in result.items() if key != "rules"}
        summary["source_rule_count"] = len(result["rules"])
        summary["observed_rule_count"] = sum(rule["native_result"] is not None for rule in result["rules"])
        print(json.dumps(summary, indent=2))
        return 0 if result["coverage"] != "unavailable" and result["exit_code"] == 0 else 3
    except (OSError, ValueError, KeyError) as error:
        print(f"PDS security mSCP assessment: {type(error).__name__}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
