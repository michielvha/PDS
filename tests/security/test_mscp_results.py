"""Check isolated mSCP evidence against source inventory and native status."""

import hashlib
import os
import plistlib
import stat
import subprocess
import sys
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class MscpResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import mscp_results
        cls.results = mscp_results

    def test_tahoe_native_results_distinguish_architecture_and_exemptions(self):
        plist = plistlib.dumps({"lastComplianceCheck": "2026-12-19", "one": {"finding": False}, "two": {"finding": True}, "three": {"finding": False}})
        date = "Sun Dec 21 23:00:00 UTC 2026 "
        log = (date + "one passed (Result: first line\nsecond line, Expected: multiline)\n" + date + "two failed (Result: 0, Expected: 1) - Exemption Allowed (Reason: private reason)\n"
               + date + "three does not apply to this architecture\n").encode()
        report = self.results.parse("mscp-26", ["one", "two", "three", "four"], ["one", "two", "three"], plist, log, 0)
        self.assertEqual(["pass", "fail", "not_applicable", "not_checked"], [rule["assessment"] for rule in report["rules"]])
        self.assertTrue(report["rules"][1]["native_exemption"])
        self.assertEqual(("partial", "incomplete"), (report["coverage"], report["outcome"]))
        self.assertNotIn("private reason", str(report))

    def test_golden_gate_csv_reconciles_exact_native_plist_and_incomplete_rows(self):
        plist = plistlib.dumps({"lastComplianceCheck": "2026-12-19", "one": {"finding": False}, "two": {"finding": True}, "three": {"finding": False}, "four": {"finding": False}})
        csv = (b'Rule,Status,Result,Expected,Exemption\n"one","passed","value, quoted","value, quoted",""\n'
               b'"two","failed","","1",""\n"three","N/A","","",""\n"four","failed","0","1",""\n')
        report = self.results.parse("mscp-27", ["one", "two", "three", "four"], ["one", "two", "three", "four"], plist, csv, 0)
        self.assertEqual(["pass", "not_checked", "not_applicable", "error"], [rule["assessment"] for rule in report["rules"]])
        self.assertEqual("failed", report["rules"][1]["native_result"])
        self.assertIn("inconsistent_native_result", report["errors"])
        self.assertNotIn("value, quoted", str(report))

    def test_duplicate_missing_and_malformed_native_evidence_are_incomplete(self):
        plist = plistlib.dumps({"lastComplianceCheck": "2026-12-19", "one": {"finding": False}})
        csv = b'Rule,Status,Result,Expected,Exemption\none,passed,1,1,\none,passed,1,1,\nunknown,passed,1,1,\n'
        report = self.results.parse("mscp-27", ["one", "two"], ["one", "two"], plist, csv, 2)
        self.assertEqual(["error", "not_checked"], [rule["assessment"] for rule in report["rules"]])
        self.assertIn("duplicate_native_result", report["errors"])
        self.assertIn("missing_native_result", report["errors"])
        self.assertIn("unexpected_native_rule", report["errors"])
        self.assertIn("engine_failure", report["errors"])
        broken = self.results.parse("mscp-27", ["one"], ["one"], b'<plist><dict>', b'bad header', 1)
        self.assertEqual("unavailable", broken["coverage"])
        self.assertIn("invalid_native_plist", broken["errors"])
        self.assertIn("invalid_native_report", broken["errors"])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_MSCP_NATIVE") == "1", "requires an elevated disposable native Mac")
    def test_disposable_native_mscp_checks_preserve_unrelated_state(self):
        import mscp_runtime
        import native_controls
        source_id = os.environ["PDS_MSCP_NATIVE_SOURCE"]
        fixture = Path(os.environ["PDS_MSCP_NATIVE_FIXTURE"])
        username = os.environ["PDS_MSCP_NATIVE_PRINCIPAL"]
        baseline, _, inventory, generated, _ = mscp_runtime.generated_inputs(fixture / "input", source_id)
        paths = [Path("/Library/Preferences") / f"org.{baseline}.audit.plist"]
        if source_id == "mscp-27":
            hostname = subprocess.run(["/usr/sbin/scutil", "--get", "HostName"], capture_output=True, text=True, check=False).stdout.strip()
            paths.extend(Path("/Library/Logs") / f"{hostname}_{baseline}_baseline.{extension}" for extension in ("log", "csv"))
        else:
            paths.append(Path("/Library/Logs") / f"{baseline}_baseline.log")

        def snapshot():
            values = {}
            for path in paths:
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    values[str(path)] = None
                    continue
                if stat.S_ISREG(info.st_mode):
                    values[str(path)] = (info.st_ino, info.st_size, hashlib.sha256(path.read_bytes()).hexdigest())
                else:
                    values[str(path)] = (info.st_ino, info.st_mode)
            return values

        previous = snapshot()
        native_before = native_controls.collect()["native"]
        result = mscp_runtime.audit(source_id, fixture / "input", fixture / "output", username)
        self.assertEqual(previous, snapshot())
        self.assertEqual(native_before, native_controls.collect()["native"])
        self.assertEqual(inventory, [rule["id"] for rule in result["rules"]])
        self.assertEqual(len(generated), result["generated_check_count"])
        self.assertEqual(0, result["exit_code"])
        observed = sum(rule["native_result"] is not None for rule in result["rules"])
        self.assertGreater(observed, 0)
        self.assertEqual("partial", result["coverage"])
        self.assertEqual("incomplete", result["outcome"])
        # Only safe counts and enumerated error categories enter the CI log.
        print(f"mSCP source rules: {len(inventory)}; generated checks: {len(generated)}; native observed: {observed}; coverage: {result['coverage']}; errors: {','.join(result['errors'])}")


if __name__ == "__main__":
    unittest.main()
