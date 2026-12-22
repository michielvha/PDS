"""Normalize local OpenSCAP XCCDF results without changing native verdicts."""

import hashlib
import xml.etree.ElementTree as ET
from collections import defaultdict

from scap_content import XCCDF


MAX_XCCDF_RESULT_BYTES = 256 * 1024 * 1024


NATIVE_OUTCOMES = {
    "pass": "pass",
    "fail": "fail",
    "notapplicable": "not_applicable",
    "notchecked": "not_checked",
    "notselected": "not_checked",
    "informational": "not_checked",
    "error": "error",
    "unknown": "error",
}


def parse_results(raw, inventory, exit_code, *, elevated):
    """Return every verified source rule, including those outside the native profile.

    Missing and ambiguous results retain their source identity but cannot be
    interpreted as a known selection, successful check or passing benchmark.
    The calling adapter keeps the original XCCDF result in private storage.
    """
    rule_ids = inventory["rules"]
    if not rule_ids or len(rule_ids) != len(set(rule_ids)):
        raise ValueError("Expected a complete unique source rule inventory")
    rules = {rule_id: {"id": rule_id, "native_result": None, "selected": None, "assessment": "not_checked"}
             for rule_id in rule_ids}
    report = {"content_sha256": inventory["sha256"], "profile": inventory["profile_id"],
              "results_sha256": hashlib.sha256(raw).hexdigest(), "exit_code": exit_code,
              "coverage": "unavailable", "outcome": "incomplete", "rules": list(rules.values()), "errors": []}
    errors = report["errors"]
    if not raw or len(raw) > MAX_XCCDF_RESULT_BYTES:
        errors.append("missing_or_oversized_results")
        return report
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        errors.append("malformed_results")
        return report
    if root.tag != XCCDF + "Benchmark" or root.get("id") != inventory["benchmark_id"]:
        errors.append("unexpected_benchmark")
        return report
    results = root.findall(XCCDF + "TestResult")
    if len(results) != 1:
        errors.append("ambiguous_test_result")
        return report
    result = results[0]
    profiles = result.findall(XCCDF + "profile")
    if len(profiles) != 1 or profiles[0].get("idref") != inventory["profile_id"]:
        errors.append("unexpected_profile")
        return report
    if not result.get("start-time") or not result.get("end-time"):
        errors.append("unfinished_test_result")
    native_rules = defaultdict(list)
    for record in result.findall(XCCDF + "rule-result"):
        rule_id = record.get("idref")
        if rule_id not in rules:
            errors.append("unexpected_rule_result")
            continue
        native_rules[rule_id].append(record)
    for rule_id, rule in rules.items():
        records = native_rules[rule_id]
        if len(records) != 1:
            errors.append("missing_rule_result" if not records else "duplicate_rule_result")
            if records:
                rule["assessment"] = "error"
            continue
        outcomes = records[0].findall(XCCDF + "result")
        native = outcomes[0].text if len(outcomes) == 1 else None
        if native not in NATIVE_OUTCOMES:
            errors.append("invalid_rule_result")
            rule["assessment"] = "error"
            continue
        rule.update(native_result=native, selected=native != "notselected", assessment=NATIVE_OUTCOMES[native])
    if exit_code not in (0, 2):
        errors.append("engine_failure")
    selected = [rule for rule in rules.values() if rule["selected"] is True]
    failed = any(rule["assessment"] == "fail" for rule in selected)
    if exit_code == 0 and failed:
        errors.append("inconsistent_engine_status")
    if exit_code == 2 and not errors and selected and not failed and all(rule["assessment"] in ("pass", "not_applicable") for rule in selected):
        errors.append("inconsistent_engine_status")
    if not elevated:
        errors.append("insufficient_privilege")
    all_not_applicable = bool(selected) and all(rule["assessment"] == "not_applicable" for rule in selected)
    if all_not_applicable:
        errors.append("native_applicability_unqualified")
    report["coverage"] = "partial" if selected and not all_not_applicable else "unavailable"
    complete = selected and not errors and all(rule["assessment"] in ("pass", "fail", "not_applicable") for rule in selected)
    if complete:
        report["coverage"] = "complete"
        report["outcome"] = "unsatisfied" if failed else "satisfied"
    report["errors"] = sorted(set(errors))
    return report
