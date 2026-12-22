"""Exercise the complete private Unix report flow with local provider evidence."""

import json
import os
import platform
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class UnixAssessmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import unix_assessment
        import reports
        cls.audit = unix_assessment
        cls.reports = reports

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.output = self.root / "output"
        self.output.mkdir(mode=0o700)
        self.lock = self.root / "host.lock"
        self.lock.touch(mode=0o600)
        self.policy = self.root / "policy.json"
        self.exceptions = self.root / "exceptions.json"
        self.exceptions.write_text('{"schema_version":1,"exceptions":[]}')
        self.tools = os.environ["PDS_SECURITY_TOOL_DIRECTORY"]

    def prepare_policy(self, host, *, lynis=None, openscap=None):
        from dependencies import load_release_manifest
        from lynis_audit import core_inventory
        from lynis_bundle import read_bundle
        from profile_discovery import discover_profiles
        from scap_content import inspect_datastream
        from artifacts import TrustedDirectory
        raw = (SECURITY / "data/controls.json").read_bytes()
        controls = [entry for entry in json.loads(raw)["controls"] if entry["platform"] == host["family"]]
        providers = [{"id": "pds", "profile": host["role"], "version": "1", "digest": self.reports.checked_digest(raw)}]
        rules = [{"provider": "pds", "id": control["id"], "required": True, "selected": True,
                  "expected": control["expected"]} for control in controls]
        if lynis:
            pin = load_release_manifest().require_asset("lynis")
            providers.append({"id": "lynis", "profile": "system", "version": pin.release, "digest": pin.sha256})
            rules.extend({"provider": "lynis", "id": rule, "required": False, "selected": True, "expected": None}
                         for rule in core_inventory(read_bundle(pin, lynis)))
        if openscap:
            candidates = next(profile["providers"] for profile in discover_profiles(host) if profile["role"] == host["role"])
            content = next(item["native_content"] for item in candidates if item["id"] == "openscap")
            with TrustedDirectory(openscap, private=True) as files:
                inventory = inspect_datastream(files.read(content["archive_member"].rsplit("/", 1)[-1]), content)
            providers.append({"id": "openscap", "profile": inventory["profile_id"], "version": content["source_release"], "digest": inventory["sha256"]})
            rules.extend({"provider": "openscap", "id": rule, "required": False, "selected": True, "expected": None} for rule in inventory["rules"])
        policy = {"schema_version": 1, "id": "local-fixture", "revision": "1", "target": {key: value for key, value in host.items() if key != "id"},
                  "providers": providers, "rules": rules}
        self.policy.write_text(json.dumps(policy))
        return policy

    def run_audit(self, host, **kwargs):
        return self.audit.audit(self.policy, self.exceptions, host["role"], host["id"], self.output, self.lock, self.tools,
                                revision="fixture", lock_owner=os.geteuid(), **kwargs)

    def test_policy_reconciliation_seals_native_observations(self):
        host = {"id": "fixture", "family": "linux", "distribution": "ubuntu", "release": "24.04", "architecture": "amd64", "role": "workstation"}
        policy = self.prepare_policy(host)
        checks = [{"id": entry["id"], "assessment": "fail", "remediation": "manual", "expected": entry["expected"],
                   "observed": 0 if type(entry["expected"]) is int else ("yes" if entry["expected"] == "no" else "no"),
                   "evidence": None} for entry in policy["rules"]]
        with patch.object(self.audit, "local_host", return_value=host), patch.object(self.audit.native_controls, "collect", return_value={"native": {}, "checks": checks}):
            path = self.run_audit(host)
        result = self.reports.load(path, self.tools)
        self.assertEqual("unsatisfied", result["policy_outcome"])
        self.assertEqual(len(checks), len(result["checks"]))
        self.assertTrue(all(check["required"] for check in result["checks"]))
        self.assertIn("native/pds/observations.json", [artifact["path"] for artifact in result["artifacts"]])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_AUDIT") == "1", "requires a disposable native host")
    def test_native_unix_pipeline_preserves_exact_source_inventories(self):
        host = self.audit.local_host("server" if platform.system() == "Linux" else "workstation", "native-fixture")
        lynis = os.environ["PDS_LYNIS_TOOL_DIRECTORY"]
        openscap = os.environ.get("PDS_SCAP_CONTENT_DIRECTORY")
        policy = self.prepare_policy(host, lynis=lynis, openscap=openscap)
        binding_directory = None
        if os.geteuid() == 0:
            from host_store import provision_host_store
            from host_identity import current_host_binding
            binding_directory = provision_host_store(self.root)["transactions"]
        report_path = self.run_audit(host, lynis_directory=lynis, openscap_directory=openscap, binding_directory=binding_directory)
        result = self.reports.load(report_path, self.tools)
        if binding_directory is not None:
            binding = current_host_binding(binding_directory)
            self.assertEqual(result, self.reports.load_bound_report(report_path, self.tools, binding))
            self.assertNotIn(binding, report_path.read_text())
            with self.assertRaises(ValueError):
                self.reports.load_bound_report(report_path, self.tools, "0" * 64)
        else:
            with self.assertRaises(ValueError):
                self.reports.load_bound_report(report_path, self.tools, "0" * 64)
        self.assertEqual({(rule["provider"], rule["id"]) for rule in policy["rules"]}, {(check["provider"], check["id"]) for check in result["checks"]})
        self.assertEqual({"pds", "lynis"} | ({"openscap"} if openscap else set()), {provider["id"] for provider in result["providers"]})
        self.assertEqual("elevated" if os.geteuid() == 0 else "unprivileged", result["scope"]["privilege"])
        self.assertTrue(all(check["assessment"] != "pass" for check in result["checks"] if check["provider"] == "lynis"))
        self.assertNotEqual("satisfied", next(provider for provider in result["providers"] if provider["id"] == "lynis")["outcome"])
        self.assertIn("native/lynis/native/lynis-report.dat", [artifact["path"] for artifact in result["artifacts"]])
        self.assertFalse(any("lynis-runtime" in artifact["path"] for artifact in result["artifacts"]))
        if openscap:
            self.assertIn("native/openscap/native/result.xml", [artifact["path"] for artifact in result["artifacts"]])
            selection = json.loads((report_path.parent / "native/openscap/native/normalized.json").read_bytes())
            self.assertTrue(selection["selection_qualified"], f"Native selection mismatch: {selection['selection_mismatch_count']} {str(selection['selection_mismatches'])[:500]}")
            self.assertGreater(selection["selected_rule_count"], 0)


if __name__ == "__main__":
    unittest.main()
