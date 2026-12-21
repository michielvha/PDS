"""Verify exact scoped Lynis runtime path changes and elevated native evidence."""

import hashlib
import os
import platform
import stat
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class LynisIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import lynis_audit
        cls.audit = lynis_audit

    def test_exact_pinned_source_boundaries_are_replaced_without_changing_checks(self):
        original = self.audit.PID_START + b" original shared PID /var/run/lynis.pid\n"
        launcher = b"#!/bin/sh\n" + original + self.audit.PID_END + b"\ncheck_logic_unchanged\n"
        functions = b"function check() {\n" + self.audit.TEMP_EXPRESSION + b"\n}\n"
        bundle = {"files": {("lynis",): (launcher, True), ("include", "functions"): (functions, False)}}
        destination = Path("/private/tmp/pds-fixture")
        with patch.object(self.audit, "PID_SOURCE_SHA256", hashlib.sha256(launcher).hexdigest()), patch.object(self.audit, "PID_BLOCK_SHA256", hashlib.sha256(original).hexdigest()), patch.object(self.audit, "TEMP_SOURCE_SHA256", hashlib.sha256(functions).hexdigest()):
            isolated = self.audit.isolate_bundle(bundle, destination)
            self.assertIn(b'PIDFILE="/private/tmp/pds-fixture/lynis.pid"', isolated["files"][("lynis",)][0])
            self.assertNotIn(b"/var/run/lynis.pid", isolated["files"][("lynis",)][0])
            self.assertIn(b"check_logic_unchanged", isolated["files"][("lynis",)][0])
            self.assertIn(b'mktemp "/private/tmp/pds-fixture/lynis.XXXXXXXXXX"', isolated["files"][("include", "functions")][0])
            self.assertEqual(launcher, bundle["files"][("lynis",)][0])
            bundle["files"][("lynis",)] = (launcher + b"substituted", True)
            with self.assertRaises(ValueError):
                self.audit.isolate_bundle(bundle, destination)

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_LYNIS_ELEVATED") == "1", "requires a disposable elevated Unix runner")
    def test_elevated_native_lynis_preserves_shared_scanner_and_control_state(self):
        import native_controls
        self.assertEqual(0, os.geteuid())
        fixture = Path(os.environ["PDS_LYNIS_ELEVATED_FIXTURE"])
        global_pid = Path("/var/run/lynis.pid")

        def snapshot():
            try:
                info = global_pid.lstat()
            except FileNotFoundError:
                return None
            digest = hashlib.sha256(global_pid.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else None
            return info.st_ino, info.st_size, info.st_mode, digest

        previous_pid = snapshot()
        previous_controls = native_controls.collect()["native"]
        role = "server" if platform.system() == "Linux" else "workstation"
        report = self.audit.audit(fixture / "tools", fixture / "output", role)
        self.assertEqual(previous_pid, snapshot())
        self.assertEqual(previous_controls, native_controls.collect()["native"])
        self.assertTrue(report["isolation"]["elevated"])
        self.assertEqual(462, len(report["rules"]))
        self.assertGreater(report["executed_count"], 0)
        self.assertEqual("partial", report["coverage"])
        self.assertEqual("incomplete", report["outcome"])
        self.assertTrue(all(rule["assessment"] != "pass" for rule in report["rules"]))
        print(f"Elevated Lynis source rules: {len(report['rules'])}; executed: {report['executed_count']}; skipped: {report['skipped_count']}; coverage: {report['coverage']}")


if __name__ == "__main__":
    unittest.main()
