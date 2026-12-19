"""Validate the versioned contracts shared by the PDS security entry points."""

import copy
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource


DATA = Path(__file__).resolve().parents[2] / "bash/common/security/data"
DIGEST = "a" * 64
NOW = "2026-12-19T10:00:00Z"
HOST = {"id": "test-host", "family": "linux", "release": "24.04", "architecture": "amd64", "role": "workstation", "distribution": "ubuntu"}
SCOPE = {"kind": "machine", "principal": None, "privilege": "elevated"}
POLICY = {"id": "workstation", "revision": "1", "digest": DIGEST}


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
