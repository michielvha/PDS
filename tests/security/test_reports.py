"""Validate the versioned contracts shared by the PDS security entry points."""

import copy
import json
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource


DATA = Path(__file__).resolve().parents[2] / "bash/common/security/data"
DIGEST = "a" * 64
NOW = "2026-12-19T10:00:00Z"
HOST = {"id": "test-host", "family": "linux", "release": "24.04", "architecture": "amd64", "role": "workstation", "distribution": "ubuntu"}
SCOPE = {"kind": "machine", "principal": None, "privilege": "elevated"}
POLICY = {"id": "workstation", "revision": "1", "digest": DIGEST}


class ScapResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(DATA.parent))
        cls.addClassCleanup(sys.path.remove, str(DATA.parent))

    def native_results(self, rules, *, profile="profile", benchmark="benchmark", finished=True):
        from scap_content import XCCDF
        root = ET.Element(XCCDF + "Benchmark", {"id": benchmark})
        timestamps = {"start-time": NOW, "end-time": NOW} if finished else {"start-time": NOW}
        result = ET.SubElement(root, XCCDF + "TestResult", timestamps)
        ET.SubElement(result, XCCDF + "profile", {"idref": profile})
        for rule_id, status in rules:
            record = ET.SubElement(result, XCCDF + "rule-result", {"idref": rule_id})
            ET.SubElement(record, XCCDF + "result").text = status
        return ET.tostring(root, encoding="utf-8")

    def inventory(self, rule_ids):
        return {"sha256": DIGEST, "benchmark_id": "benchmark", "profile_id": "profile", "rules": rule_ids}

    def test_all_selected_not_applicable_retains_raw_results_but_no_qualified_coverage(self):
        from scap_results import parse_results
        raw = self.native_results([("one", "notapplicable"), ("two", "notapplicable"), ("three", "notselected")])
        report = parse_results(raw, self.inventory(["one", "two", "three"]), 0, elevated=True)
        self.assertEqual("unavailable", report["coverage"])
        self.assertEqual("incomplete", report["outcome"])
        self.assertEqual(["native_applicability_unqualified"], report["errors"])
        self.assertEqual(["notapplicable", "notapplicable", "notselected"], [rule["native_result"] for rule in report["rules"]])

    def test_scap_results_preserve_every_native_outcome_and_unselected_rule(self):
        from scap_results import parse_results
        results = [("one", "pass"), ("two", "fail"), ("three", "notapplicable"), ("four", "notselected"),
                   ("five", "notchecked"), ("six", "informational"), ("seven", "error"), ("eight", "unknown")]
        raw = self.native_results(results)
        report = parse_results(raw, self.inventory([item[0] for item in results]), 2, elevated=True)
        self.assertEqual("partial", report["coverage"])
        self.assertEqual("incomplete", report["outcome"])
        self.assertEqual(["pass", "fail", "not_applicable", "not_checked", "not_checked", "not_checked", "error", "error"],
                         [rule["assessment"] for rule in report["rules"]])
        self.assertEqual([True, True, True, False, True, True, True, True], [rule["selected"] for rule in report["rules"]])
        self.assertEqual([item[1] for item in results], [rule["native_result"] for rule in report["rules"]])

    def test_scap_complete_profile_verdict_respects_native_exit_and_privilege(self):
        from scap_results import parse_results
        inventory = self.inventory(["one", "two", "three"])
        failed = self.native_results([("one", "pass"), ("two", "fail"), ("three", "notselected")])
        passed = self.native_results([("one", "pass"), ("two", "notapplicable"), ("three", "notselected")])
        for raw, code, expected in ((failed, 2, "unsatisfied"), (passed, 0, "satisfied")):
            with self.subTest(expected=expected):
                result = parse_results(raw, inventory, code, elevated=True)
                self.assertEqual(("complete", expected), (result["coverage"], result["outcome"]))
                restricted = parse_results(raw, inventory, code, elevated=False)
                self.assertEqual(("partial", "incomplete"), (restricted["coverage"], restricted["outcome"]))
                self.assertIn("insufficient_privilege", restricted["errors"])
        self.assertIn("inconsistent_engine_status", parse_results(failed, inventory, 0, elevated=True)["errors"])
        self.assertIn("engine_failure", parse_results(passed, inventory, 1, elevated=True)["errors"])

    def test_scap_missing_duplicate_unknown_and_interrupted_results_are_incomplete(self):
        from scap_results import parse_results
        inventory = self.inventory(["one", "two", "three", "four"])
        raw = self.native_results([("one", "pass"), ("two", "pass"), ("two", "fail"), ("four", "fixed"), ("unrecognized", "pass")], finished=False)
        result = parse_results(raw, inventory, 2, elevated=True)
        self.assertEqual("incomplete", result["outcome"])
        self.assertEqual(["pass", "error", "not_checked", "error"], [rule["assessment"] for rule in result["rules"]])
        self.assertEqual({"duplicate_rule_result", "missing_rule_result", "invalid_rule_result", "unexpected_rule_result", "unfinished_test_result"}, set(result["errors"]))
        for raw, error in ((b"", "missing_or_oversized_results"), (b"<broken", "malformed_results"),
                           (self.native_results([], profile="wrong"), "unexpected_profile"),
                           (self.native_results([], benchmark="wrong"), "unexpected_benchmark")):
            with self.subTest(error=error):
                result = parse_results(raw, inventory, 1, elevated=True)
                self.assertEqual("unavailable", result["coverage"])
                self.assertEqual([error], result["errors"])
                self.assertTrue(all(rule["assessment"] == "not_checked" for rule in result["rules"]))


class LynisResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(DATA.parent))
        cls.addClassCleanup(sys.path.remove, str(DATA.parent))

    def test_lynis_inventory_retains_every_literal_core_registration(self):
        from lynis_audit import core_inventory
        bundle = {"files": {("include", "tests_fixture"): (b'Register --test-no TEST-1234 --weight L\n Register --test-no "TEST-5678" --weight L\n', False),
                            ("plugins", "custom_plugin.template"): (b'Register --test-no CUST-1000\n', False)}}
        self.assertEqual({"TEST-1234", "TEST-5678"}, set(core_inventory(bundle, expected_count=2)))
        with self.assertRaisesRegex(ValueError, "qualified release"):
            core_inventory(bundle, expected_count=3)
        bundle["files"][("include", "tests_other")] = (b"Register --test-no TEST-1234\n", False)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            core_inventory(bundle, expected_count=3)

    def test_lynis_advisories_and_core_coverage_never_imply_a_passing_test(self):
        from lynis_audit import parse_report
        inventory = {rule: {"source": "include/tests_fixture", "line": 1} for rule in ("TEST-1", "TEST-2", "TEST-3", "TEST-4")}
        raw = (b"lynis_version=3.1.7\ntests_executed=TEST-1|TEST-2|\ntests_skipped=TEST-3|\nlynis_tests_done=2\n"
               b"hardening_index=77\nwarning[]=TEST-1|warning|private detail|solution|\n"
               b"suggestion[]=TEST-1|suggestion|private detail|solution|\n")
        report = parse_report(raw, inventory, "3.1.7", 0)
        self.assertEqual([], report["errors"])
        self.assertEqual(("partial", "incomplete", 77), (report["coverage"], report["outcome"], report["hardening_index"]))
        self.assertEqual(["manual", "not_checked", "not_checked", "not_checked"], [rule["assessment"] for rule in report["rules"]])
        self.assertEqual(["executed", "executed", "skipped", "not_observed"], [rule["native_execution"] for rule in report["rules"]])
        self.assertNotIn("private detail", json.dumps(report))
        incomplete = parse_report(raw.replace(b"TEST-1|TEST-2|", b"TEST-1|TEST-1|OTHER-1|"), inventory, "3.1.7", 1)
        self.assertEqual("unavailable", incomplete["coverage"])
        self.assertEqual({"ambiguous_test_execution", "engine_failure", "inconsistent_executed_test_count", "unexpected_core_test"}, set(incomplete["errors"]))


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = {}
        registry = Registry()
        for name in ("common", "policy", "exceptions", "assessment", "plan", "transaction", "operation"):
            path = DATA / f"{name}.schema.json"
            schema = json.loads(path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
            cls.schemas[name] = schema
            registry = registry.with_resource(schema["$id"], Resource.from_contents(schema))
        cls.registry = registry

    def valid(self, schema, value):
        issues = self.errors(schema, value)
        self.assertEqual([], issues, "\n".join(issues))

    def invalid(self, schema, value):
        self.assertTrue(self.errors(schema, value), "Invalid document matched the schema")

    def errors(self, name, value):
        validator = Draft202012Validator(self.schemas[name], registry=self.registry, format_checker=FormatChecker())
        return [error.message for error in validator.iter_errors(value)]

    def test_policy_and_exceptions(self):
        policy = {
            "schema_version": 1,
            "id": "workstation",
            "revision": "1",
            "target": {"family": "linux", "distribution": "ubuntu", "release": "24.04", "architecture": "amd64", "role": "workstation"},
            "providers": [{"id": "pds", "profile": "workstation", "version": "1", "digest": DIGEST}],
            "rules": [{"provider": "pds", "id": "linux.aslr", "required": True, "selected": True, "expected": 2}],
        }
        self.valid("policy", policy)
        invalid = copy.deepcopy(policy)
        invalid["rules"][0]["command"] = "arbitrary text"
        self.invalid("policy", invalid)
        invalid = copy.deepcopy(policy)
        invalid["target"]["role"] = "unknown"
        self.invalid("policy", invalid)
        invalid = copy.deepcopy(policy)
        invalid["target"] = {"family": "windows", "release": "25H2", "architecture": "x64", "role": "workstation"}
        self.invalid("policy", invalid)
        exception = {"provider": "pds", "rule_id": "linux.aslr", "profile": "workstation", "reason": "Compatibility requirement", "owner": "operator", "review_by": "2027-01-19"}
        self.valid("exceptions", {"schema_version": 1, "exceptions": [exception]})
        self.invalid("exceptions", {"schema_version": 1, "exceptions": [{**exception, "reason": ""}]})
        self.invalid("exceptions", {"schema_version": 1, "exceptions": [{**exception, "review_by": "invalid"}]})

    def assessment(self):
        return {
            "schema_version": 1, "run_id": "audit-1", "started_at": NOW, "finished_at": NOW,
            "pds_revision": "dev", "host": HOST, "scope": SCOPE, "policy": POLICY,
            "providers": [{"id": "pds", "version": "1", "profile": "workstation", "content_digest": DIGEST, "outcome": "unsatisfied", "coverage": "complete"}],
            "artifacts": [{"path": "native/pds.json", "sha256": DIGEST}],
            "checks": [{"provider": "pds", "id": "linux.aslr", "assessment": "fail", "remediation": "manual", "selected": True, "required": True, "excluded": False, "waiver": None, "expected": 2, "observed": 1, "evidence": "native/pds.json"}],
            "policy_outcome": "unsatisfied",
        }

    def test_assessment_retains_failure_and_manual_remediation(self):
        report = self.assessment()
        self.valid("assessment", report)
        invalid = copy.deepcopy(report)
        invalid["checks"][0]["assessment"] = "waived"
        self.invalid("assessment", invalid)
        invalid = copy.deepcopy(report)
        invalid["checks"][0]["evidence"] = "../outside.json"
        self.invalid("assessment", invalid)
        invalid = copy.deepcopy(report)
        invalid["scope"] = {"kind": "user", "principal": None, "privilege": "elevated"}
        self.invalid("assessment", invalid)
        report["scope"] = {"kind": "user", "principal": {"kind": "uid", "id": "1000", "record": "local-account"}, "privilege": "elevated"}
        self.valid("assessment", report)

    def test_incomplete_report_is_representable(self):
        report = self.assessment()
        report["providers"][0].update(outcome="incomplete", coverage="partial")
        report["checks"][0].update(assessment="not_checked", observed=None, evidence=None)
        report["policy_outcome"] = "incomplete"
        self.valid("assessment", report)
        report["schema_version"] = 2
        self.invalid("assessment", report)

    def plan(self):
        return {
            "schema_version": 1, "plan_id": "plan-1", "created_at": NOW, "host_binding": DIGEST,
            "scope": SCOPE, "policy": POLICY, "report_id": "audit-1", "report_digest": DIGEST,
            "tools": [{"id": "pds", "version": "1", "content_digest": DIGEST}],
            "actions": [{"id": "action-1", "controls": ["linux.aslr"], "resource": "linux:sysctl:kernel.randomize_va_space", "before": {"present": True, "value": 1}, "desired": 2, "previous_owner": None, "privilege": "elevated", "side_effects": [], "recovery": "restore verified recorded state", "verification": "independent native readback"}],
        }

    def test_only_typed_plan_actions_are_valid(self):
        plan = self.plan()
        self.valid("plan", plan)
        plan["actions"][0]["controls"] = ["custom.command"]
        self.invalid("plan", plan)
        plan = self.plan()
        plan["actions"][0]["script"] = "arbitrary text"
        self.invalid("plan", plan)
        plan = self.plan()
        plan["actions"][0]["before"] = {"present": False, "value": 1}
        self.invalid("plan", plan)
        plan = self.plan()
        plan["actions"][0].update(
            controls=["linux.ssh-password-auth", "linux.ssh-root-login"],
            resource="linux:sshd:restricted-policy",
            desired={"linux.ssh-password-auth": "no", "linux.ssh-root-login": "no"},
        )
        self.valid("plan", plan)

    def test_transaction_represents_interrupted_and_absent_state(self):
        transaction = {
            "schema_version": 1, "transaction_id": "tx-1", "plan_id": "plan-1", "plan_digest": DIGEST,
            "host_binding": DIGEST, "scope": SCOPE, "state": "recovery_required", "started_at": NOW, "updated_at": NOW,
            "journal": [{"action_id": "action-1", "resource": "linux:sysctl:kernel.randomize_va_space", "state": "prepared", "before": {"present": False, "value": None}, "after": None, "previous_owner": None, "verification": "not yet verified"}],
        }
        self.valid("transaction", transaction)
        transaction["state"] = "success"
        self.invalid("transaction", transaction)

    def test_operation_outcome_code_is_consistent(self):
        result = {"schema_version": 1, "operation": "audit", "status": "unsatisfied", "exit_code": 1, "artifact": "assessment.json", "message": "Policy unsatisfied"}
        self.valid("operation", result)
        result["exit_code"] = 0
        self.invalid("operation", result)

    def test_catalogue_matches_typed_action_ids(self):
        catalogue = json.loads((DATA / "controls.json").read_text(encoding="utf-8"))
        control_ids = self.schemas["common"]["$defs"]["control_id"]["enum"]
        self.assertEqual(set(control_ids), {control["id"] for control in catalogue["controls"]})
        self.assertEqual(len(control_ids), len(catalogue["controls"]))
        self.assertEqual({"linux", "windows", "macos"}, {control["platform"] for control in catalogue["controls"]})
        self.assertEqual(2, next(control["expected"] for control in catalogue["controls"] if control["id"] == "linux.aslr"))


if __name__ == "__main__":
    unittest.main()
