"""Normalize isolated native mSCP audit evidence without exporting raw values."""

import csv
import io
import plistlib
import re
from xml.parsers.expat import ExpatError
from collections import defaultdict


MAX_NATIVE_BYTES = 64 * 1024 * 1024
TAHOE_PREFIX = re.compile(
    r"^[A-Za-z]{3} [A-Za-z]{3}\s+\d{1,2} \d{2}:\d{2}:\d{2} [A-Za-z0-9+:-]+ \d{4} "
    r"([A-Za-z0-9_.-]+) (passed|failed|does not apply to this architecture)(?= |$)", re.MULTILINE
)
TAHOE_VALUE = re.compile(r"^ \(Result: (.*?), Expected: ", re.DOTALL)


def tahoe_records(raw):
    text = raw.decode("utf-8", errors="strict")
    matches = list(TAHOE_PREFIX.finditer(text))
    for index, match in enumerate(matches):
        rule, status = match.groups()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end():end]
        if status == "does not apply to this architecture":
            yield rule, "N/A", False, False
        else:
            value = TAHOE_VALUE.match(body)
            yield rule, status, bool(value and value[1].strip()), " - Exemption Allowed (Reason:" in body


def golden_gate_records(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", errors="strict"), newline=""), strict=True)
    if reader.fieldnames != ["Rule", "Status", "Result", "Expected", "Exemption"]:
        raise ValueError("Unexpected native mSCP report header")
    for row in reader:
        if None in row or any(value is None for value in row.values()):
            raise ValueError("Malformed native mSCP report record")
        yield row["Rule"], row["Status"], bool(row["Result"].strip()), bool(row["Exemption"].strip())


def parse(source_id, inventory, generated, plist, report, exit_code, *, principal_qualified=False):
    """Reconcile source inventory, native result labels and independent plist bits.

    Native exemption presence does not change the reported rule result. Missing
    checks and ambiguous results stay visible, and raw values remain in the
    private native artifacts.
    """
    if len(inventory) != len(set(inventory)) or len(generated) != len(set(generated)) or set(generated) - set(inventory):
        raise ValueError("Inconsistent mSCP source and generated check inventory")
    if source_id not in ("mscp-26", "mscp-27") or len(plist) > MAX_NATIVE_BYTES or len(report) > MAX_NATIVE_BYTES:
        raise ValueError("Unsupported mSCP release or evidence size")
    errors = set()
    records = defaultdict(list)
    values = {}
    if exit_code != 0:
        errors.add("engine_failure")
    if not principal_qualified:
        errors.add("principal_or_managed_scope_unqualified")
    try:
        values = plistlib.loads(plist)
        if not isinstance(values, dict) or not values.get("lastComplianceCheck"):
            raise ValueError("Missing native audit timestamp")
    except (ValueError, TypeError, plistlib.InvalidFileException, OverflowError, ExpatError):
        values = {}
        errors.add("invalid_native_plist")
    try:
        rows = tahoe_records(report) if source_id == "mscp-26" else golden_gate_records(report)
        for rule, status, has_value, exempt in rows:
            if rule not in generated:
                errors.add("unexpected_native_rule")
            else:
                records[rule].append((status, has_value, exempt))
    except (UnicodeError, csv.Error, ValueError):
        errors.add("invalid_native_report")
    unexpected_plist = set(values) - {"lastComplianceCheck", "computerName"} - set(generated)
    if unexpected_plist:
        errors.add("unexpected_native_plist_rule")
    checks = []
    for rule in inventory:
        status, exempt, assessment = None, False, "not_checked"
        if rule in generated:
            matches = records[rule]
            entry = values.get(rule)
            finding = entry.get("finding") if isinstance(entry, dict) else None
            if len(matches) == 1:
                native_status, has_value, exempt = matches[0]
                status = native_status if native_status in ("passed", "failed", "N/A") else None
            if len(matches) != 1 or type(finding) is not bool:
                errors.add("missing_native_result" if len(matches) <= 1 else "duplicate_native_result")
                assessment = "error" if len(matches) > 1 else "not_checked"
            else:
                if status is None or finding != (status == "failed"):
                    errors.add("inconsistent_native_result")
                    assessment = "error"
                elif status == "N/A":
                    assessment = "not_applicable"
                elif has_value:
                    assessment = "pass" if status == "passed" else "fail"
        checks.append({"id": rule, "native_result": status, "native_exemption": exempt,
                       "assessment": assessment, "remediation": "manual"})
    known = [rule for rule in checks if rule["assessment"] in ("pass", "fail", "not_applicable")]
    complete = bool(known) and len(known) == len(checks) and not errors
    coverage = "complete" if complete else "partial" if known else "unavailable"
    outcome = "incomplete" if not complete else "unsatisfied" if any(rule["assessment"] == "fail" for rule in known) else "satisfied"
    return {"coverage": coverage, "outcome": outcome, "rules": checks, "errors": sorted(errors), "generated_check_count": len(generated)}
