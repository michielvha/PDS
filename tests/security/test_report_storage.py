"""Exercise immutable assessment evidence and integrity-bound comparison."""

import copy
import json
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"
DIGEST = "a" * 64


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import artifacts
        import reports
        cls.artifacts = artifacts
        cls.reports = reports

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.tools = os.environ["PDS_SECURITY_TOOL_DIRECTORY"]

    def report(self, run_id, observed):
        assessment = "pass" if observed == 2 else "fail"
        outcome = "satisfied" if observed == 2 else "unsatisfied"
        return {
            "schema_version": 1, "run_id": run_id, "started_at": "2026-12-19T10:00:00Z", "finished_at": "2026-12-19T10:01:00Z",
            "pds_revision": "fixture", "host": {"id": "fixture", "family": "linux", "distribution": "ubuntu", "release": "24.04",
                                                 "architecture": "amd64", "role": "workstation"},
            "scope": {"kind": "machine", "principal": None, "privilege": "elevated"},
            "policy": {"id": "fixture-policy", "revision": "1", "digest": DIGEST},
            "providers": [{"id": "pds", "version": "1", "profile": "workstation", "content_digest": DIGEST, "outcome": outcome, "coverage": "complete"}],
            "checks": [{"provider": "pds", "id": "linux.aslr", "assessment": assessment, "remediation": "manual", "expected": 2,
                        "observed": observed, "selected": True, "required": True, "excluded": False, "waiver": None, "evidence": "native/pds.json"}],
            "policy_outcome": outcome,
        }

    def create_run(self, run_id, observed=0):
        with self.artifacts.TrustedDirectory(self.root, private=True) as parent:
            with parent.create_run(run_id) as run, run.create_run("native") as native:
                native.write_new("pds.json", json.dumps({"observed": observed}).encode())
                native.write_new("diagnostics.log", b"private fixture diagnostic")
        return self.root / run_id

    def seal(self, run, observed=0):
        with self.artifacts.TrustedDirectory(run, private=True) as directory:
            return self.reports.seal(directory, self.report(run.name, observed), self.tools)

    def test_seal_verify_and_compare_complete_evidence(self):
        before = self.seal(self.create_run("before"))
        after = self.seal(self.create_run("after", 2), 2)
        loaded = self.reports.load(before, self.tools)
        self.assertEqual(["native/diagnostics.log", "native/pds.json"], [item["path"] for item in loaded["artifacts"]])
        self.assertNotIn("private fixture diagnostic", before.read_text())
        result = self.reports.compare(before, after, self.tools)
        self.assertEqual("comparable", result["comparison"])
        self.assertEqual("resolved_finding", result["changes"][0]["change"])
        with self.assertRaises(FileExistsError):
            self.seal(before.parent)
        self.assertEqual(loaded, self.reports.load(before, self.tools))

    def test_checkout_security_command_verifies_reports_and_emits_operation_outcomes(self):
        if os.geteuid() == 0:
            self.skipTest("checkout CLI fixture uses the ordinary runner principal")
        repository = SECURITY.parents[2]
        if platform.system() == "Darwin":
            command = [str(repository / "darwin/security.sh")]
        else:
            command = [str(repository / "packaging/bin/pds"), "security"]
        environment = {**os.environ, "PDS_LIB_DIR": str(repository / "bash"), "PDS_SECURITY_TOOL_DIRECTORY": self.tools}

        def invoke(*arguments):
            process = subprocess.run([*command, *map(str, arguments)], env=environment,
                                     capture_output=True, text=True, timeout=30, check=False)
            result = json.loads(process.stdout)
            self.assertEqual(1, result["schema_version"])
            self.assertEqual(process.returncode, result["exit_code"])
            return result

        discovery = invoke("profiles", "--json")
        self.assertIn(discovery["status"], ("success", "unsupported"))
        if discovery["status"] == "success":
            self.assertTrue(discovery["data"]["profiles"])
            self.assertTrue(all(item["qualification"] == "required" for item in discovery["data"]["profiles"]))
        before = self.seal(self.create_run("before"))
        after = self.seal(self.create_run("after", 2), 2)
        changed = invoke("diff", "--before", before, "--after", after, "--json")
        self.assertEqual("success", changed["status"])
        self.assertEqual("resolved_finding", changed["data"]["changes"][0]["change"])
        invalid = invoke("diff", "--before", before, "--json")
        self.assertEqual(("invalid", 2), (invalid["status"], invalid["exit_code"]))
        (before.parent / "native/pds.json").write_bytes(b"changed")
        rejected = invoke("--json", "diff", "--before", before, "--after", after)
        self.assertEqual(("integrity_error", 3), (rejected["status"], rejected["exit_code"]))

    def test_changed_evidence_and_unrecorded_artifacts_refuse_comparison(self):
        before = self.seal(self.create_run("before"))
        after = self.seal(self.create_run("after", 2), 2)
        evidence = before.parent / "native/pds.json"
        original = evidence.read_bytes()
        evidence.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.reports.compare(before, after, self.tools)
        evidence.write_bytes(original)
        unknown = before.parent / "native/unknown.json"
        unknown.write_text("{}")
        with self.assertRaises(ValueError):
            self.reports.load(before, self.tools)
        unknown.unlink()
        self.reports.load(before, self.tools)

    def test_unsealed_report_and_substituted_report_bytes_are_refused(self):
        run = self.create_run("before")
        report = self.seal(run)
        original = report.read_bytes()
        manifest = run / "integrity.json"
        raw_manifest = manifest.read_bytes()
        manifest.unlink()
        with self.assertRaises(FileNotFoundError):
            self.reports.load(report, self.tools)
        manifest.write_bytes(raw_manifest)
        manifest.chmod(0o600)
        updated = json.loads(original)
        updated["policy_outcome"] = "satisfied"
        report.write_text(json.dumps(updated))
        with self.assertRaises(ValueError):
            self.reports.load(report, self.tools)

    def test_provisioned_runtime_sources_remain_outside_the_native_evidence_inventory(self):
        run = self.create_run("before")
        execution = run / "execution"
        execution.mkdir(mode=0o700)
        (execution / "source+alias").write_bytes(b"verified-provider-source-fixture")
        report = self.seal(run)
        loaded = self.reports.load(report, self.tools)
        self.assertEqual(["native/diagnostics.log", "native/pds.json"], [item["path"] for item in loaded["artifacts"]])

    def test_native_engine_subdirectory_is_protected_by_the_private_run(self):
        run = self.create_run("before")
        nested = run / "native/native-engine"
        nested.mkdir(mode=0o755)
        nested.chmod(0o755)
        (nested / "detail.txt").write_text("private native fixture")
        report = self.seal(run)
        self.assertIn("native/native-engine/detail.txt", [item["path"] for item in self.reports.load(report, self.tools)["artifacts"]])
        nested.chmod(0o777)
        with self.assertRaises(ValueError):
            self.reports.load(report, self.tools)

    def test_unregistered_evidence_and_linked_artifacts_are_refused(self):
        run = self.create_run("before")
        malformed = copy.deepcopy(self.report("before", 0))
        malformed["checks"][0]["evidence"] = "native/unrecorded.json"
        with self.artifacts.TrustedDirectory(run, private=True) as directory:
            with self.assertRaises(ValueError):
                self.reports.seal(directory, malformed, self.tools)
        self.assertFalse((run / "assessment.json").exists())
        external = self.root / "unrelated"
        external.write_bytes(b"preserved")
        (run / "native/linked").symlink_to(external)
        with self.assertRaises((OSError, ValueError)):
            self.seal(run)
        self.assertEqual(b"preserved", external.read_bytes())
        self.assertFalse((run / "integrity.json").exists())


if __name__ == "__main__":
    unittest.main()
