"""Collect a pinned local Lynis audit and preserve its advisory evidence."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from artifacts import TrustedDirectory
from dependencies import load_release_manifest
from lynis_bundle import read_bundle, qualify_version, verify_bundle


CORE_TEST_COUNT = 462
MAX_REPORT_BYTES = 64 * 1024 * 1024


def core_inventory(bundle, expected_count=CORE_TEST_COUNT):
    """Enumerate literal registered core tests from the verified release tree."""
    tests = {}
    for parts, (content, _) in bundle["files"].items():
        if parts != ("lynis",) and parts[0] != "include":
            continue
        for number, line in enumerate(content.decode("utf-8", errors="replace").splitlines(), 1):
            if not re.match(r"^\s*Register\s", line):
                continue
            native = re.search(r"--test-no\s+[\"']?([A-Z0-9]+-[0-9]+)[\"']?(?=\s|$)", line)
            if native is None or native.group(1) in tests:
                raise ValueError("Ambiguous or nonliteral Lynis core test registration")
            tests[native.group(1)] = {"source": "/".join(parts), "line": number}
    if len(tests) != expected_count:
        raise ValueError("Lynis core test inventory differs from the qualified release")
    return tests


def parse_report(raw, inventory, version, exit_code):
    """Correlate executed/skipped tests and advisory findings without inferring passes."""
    fields, errors = {}, []
    findings = {"warning[]": Counter(), "suggestion[]": Counter()}
    singleton = {"lynis_version", "tests_executed", "tests_skipped", "lynis_tests_done", "hardening_index"}
    for line in raw.decode("utf-8", errors="replace").splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        if key in singleton:
            if key in fields:
                errors.append("duplicate_report_field")
            fields[key] = value
        elif key in findings:
            native_id = value.partition("|")[0]
            findings[key][native_id] += 1
    if fields.get("lynis_version") != version or not {"tests_executed", "tests_skipped", "lynis_tests_done"} <= fields.keys():
        errors.append("missing_or_mismatched_report_identity")
    executed = [item for item in fields.get("tests_executed", "").split("|") if item]
    skipped = [item for item in fields.get("tests_skipped", "").split("|") if item]
    if len(executed) != len(set(executed)) or len(skipped) != len(set(skipped)) or set(executed).intersection(skipped):
        errors.append("ambiguous_test_execution")
    if (set(executed) | set(skipped)) - inventory.keys():
        errors.append("unexpected_core_test")
    if fields.get("lynis_tests_done") != str(len(executed)):
        errors.append("inconsistent_executed_test_count")
    if exit_code not in (0, 78):
        errors.append("engine_failure")
    if not executed:
        errors.append("missing_executed_tests")
    index = fields.get("hardening_index", "")
    hardening_index = int(index) if re.fullmatch(r"(?:[0-9]|[1-9][0-9]|100)", index) else None
    executed_ids, skipped_ids = set(executed), set(skipped)
    rules = []
    for native_id, source in sorted(inventory.items()):
        warnings = findings["warning[]"][native_id]
        suggestions = findings["suggestion[]"][native_id]
        execution = "executed" if native_id in executed_ids else "skipped" if native_id in skipped_ids else "not_observed"
        rules.append({"id": native_id, "source": source, "native_execution": execution,
                      "warnings": warnings, "suggestions": suggestions,
                      "assessment": "manual" if warnings or suggestions else "not_checked"})
    return {"version": version, "results_sha256": hashlib.sha256(raw).hexdigest(), "exit_code": exit_code,
            "coverage": "partial" if executed and not errors else "unavailable", "outcome": "incomplete",
            "hardening_index": hardening_index, "executed_count": len(executed), "skipped_count": len(skipped),
            "unmapped_advisory_count": sum(count for values in findings.values() for native, count in values.items() if native not in inventory),
            "rules": rules, "errors": sorted(set(errors))}


def audit(directory, destination, role):
    # Lynis 3.1.7 uses /var/run/lynis.pid when elevated, with no isolated PID
    # option. Refuse this mode until its run destinations have been qualified.
    if os.geteuid() == 0:
        raise ValueError("The pinned elevated Lynis mode cannot isolate its PID file")
    if role not in ("workstation", "server"):
        raise ValueError("Unsupported Lynis assessment role")
    pin = load_release_manifest().require_asset("lynis")
    bundle = read_bundle(pin, directory)
    inventory = core_inventory(bundle)
    tree = Path(directory).absolute() / "lynis"
    qualify_version(directory)
    with TrustedDirectory(tree, private=True) as trusted, TrustedDirectory(destination, private=True) as parent:
        with parent.create_run("native") as native:
            if not all(re.fullmatch(r"/[A-Za-z0-9._/-]+", str(path)) for path in (trusted.path, native.path)):
                raise ValueError("Unsupported Lynis artifact path")
            profile = (f"machine-role={role}\nrefresh-repositories=no\nskip-upgrade-test=yes\n"
                       "skip-plugins=yes\nupload=no\n").encode()
            native.write_new("pds.prf", profile)
            verify_bundle(bundle, trusted.path)
            arguments = ["/bin/sh", "./lynis", "audit", "system", "--usecwd", "--cronjob", "--no-colors", "--no-plugins",
                         "--log-file", str(native.path / "lynis.log"), "--report-file", str(native.path / "lynis-report.dat"),
                         "--profile", str(native.path / "pds.prf")]
            environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "HOME": str(native.path), "TMPDIR": str(native.path)}
            try:
                result = subprocess.run(arguments, cwd=trusted.path, env=environment, capture_output=True,
                                        timeout=360, check=False, umask=0o077)
                code, stdout, stderr = result.returncode, result.stdout, result.stderr
            except subprocess.TimeoutExpired as error:
                code, stdout, stderr = 124, error.stdout or b"", error.stderr or b""
            native.write_new("stdout.txt", stdout)
            native.write_new("stderr.txt", stderr)
            try:
                raw = native.read("lynis-report.dat", max_bytes=MAX_REPORT_BYTES)
            except FileNotFoundError:
                raw = b""
            report = parse_report(raw, inventory, pin.release, code)
            try:
                log = native.read("lynis.log", max_bytes=MAX_REPORT_BYTES)
                report["log_sha256"] = hashlib.sha256(log).hexdigest()
            except FileNotFoundError:
                report["log_sha256"] = None
                report["errors"].append("missing_native_log")
                report["coverage"] = "unavailable"
            native.write_new("normalized.json", json.dumps(report, indent=2).encode())
            verify_bundle(bundle, trusted.path)
            native.verify()
            return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("destination")
    parser.add_argument("role", choices=("workstation", "server"))
    options = parser.parse_args()
    try:
        report = audit(options.directory, options.destination, options.role)
        summary = {key: value for key, value in report.items() if key != "rules"}
        summary["source_rule_count"] = len(report["rules"])
        print(json.dumps(summary, indent=2))
        return 3 if report["errors"] else 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PDS security Lynis: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
