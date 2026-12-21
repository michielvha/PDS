"""Exercise the independent native setting readers and their coverage boundaries."""

import os
import platform
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class NativeControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import native_controls
        cls.adapter = native_controls
        cls.catalogue = native_controls.catalogue()

    def test_linux_reads_each_typed_control_independently(self):
        with patch.object(self.adapter, "read_linux_sysctl", side_effect=[2, 0, PermissionError("blocked")]):
            evidence = self.adapter.linux_evidence(self.catalogue)
        self.assertEqual(["pass", "fail", "not_checked"], [rule["assessment"] for rule in evidence["checks"]])
        self.assertEqual([2, 0, None], [rule["observed"] for rule in evidence["checks"]])
        self.assertEqual(["manual"] * 3, [rule["remediation"] for rule in evidence["checks"]])

    def test_macos_effective_state_respects_firewall_dependency_and_read_errors(self):
        with patch.object(self.adapter, "native_command", side_effect=["Firewall is disabled. (State = 0)", "Firewall stealth mode is on", "Network Time: On"]):
            evidence = self.adapter.macos_evidence(self.catalogue)
        self.assertEqual(["fail", "not_applicable", "pass"], [rule["assessment"] for rule in evidence["checks"]])
        self.assertEqual([False, True, True], [rule["observed"] for rule in evidence["checks"]])
        with patch.object(self.adapter, "native_command", side_effect=["unrecognized", "Firewall stealth mode is on", PermissionError()]):
            evidence = self.adapter.macos_evidence(self.catalogue)
        self.assertEqual(["error", "not_checked", "not_checked"], [rule["assessment"] for rule in evidence["checks"]])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_READBACK") == "1" and platform.system() == "Linux", "disposable native Linux only")
    def test_real_linux_kernel_readback_matches_native_sysctl(self):
        evidence = self.adapter.collect()
        for rule in evidence["checks"]:
            native_key = self.adapter.LINUX_SYSCTLS[rule["id"]].replace("/", ".")
            native = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", native_key], text=True).strip())
            self.assertEqual(native, rule["observed"])
            self.assertEqual("pass" if native == rule["expected"] else "fail", rule["assessment"])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_READBACK") == "1" and platform.system() == "Darwin" and os.geteuid() == 0,
                         "disposable elevated native Mac only")
    def test_real_macos_firewall_and_time_state_match_native_commands(self):
        evidence = self.adapter.collect()
        native_firewall = subprocess.check_output([self.adapter.FIREWALL_TOOL, "--getglobalstate"], text=True).strip()
        native_stealth = subprocess.check_output([self.adapter.FIREWALL_TOOL, "--getstealthmode"], text=True).strip()
        native_time = subprocess.check_output([self.adapter.TIME_TOOL, "-getusingnetworktime"], text=True).strip()
        self.assertRegex(native_firewall, r"\(State = [012]\)$")
        self.assertTrue(native_stealth in ("Firewall stealth mode is on", "Firewall stealth mode is off",
                                          "Stealth mode enabled", "Stealth mode disabled", "Stealth Mode is enabled", "Stealth Mode is disabled"))
        self.assertIn(native_time, ["Network Time: On", "Network Time: Off"])
        self.assertEqual("State = 0" not in native_firewall, evidence["checks"][0]["observed"])
        self.assertEqual(native_stealth.lower().endswith(("on", "enabled")), evidence["checks"][1]["observed"])
        self.assertEqual(native_time == "Network Time: On", evidence["checks"][2]["observed"])
        self.assertTrue(all(rule["assessment"] in ("pass", "fail", "not_applicable") for rule in evidence["checks"]))


if __name__ == "__main__":
    unittest.main()
