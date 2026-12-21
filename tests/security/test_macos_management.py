"""Keep local Apple enrollment and managed preference provenance separate."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class MacosManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import macos_management
        cls.management = macos_management

    def test_registration_reads_only_the_enrollment_classification(self):
        with patch.object(self.management, "command", return_value="Enrolled via DEP: Yes\nMDM enrollment: Yes (User Approved)\nMDM server: private-url"):
            self.assertEqual("registered", self.management.enrollment_status())
        with patch.object(self.management, "command", return_value="MDM enrollment: No"):
            self.assertEqual("not_registered", self.management.enrollment_status())
        with patch.object(self.management, "command", return_value="unrecognized native output"):
            self.assertEqual("unknown", self.management.enrollment_status())

    def test_forced_preference_evidence_does_not_infer_machine_ownership(self):
        with patch.object(self.management, "enrollment_status", return_value="registered"), patch.object(self.management, "managed_setting", side_effect=[True, False, None]):
            result = self.management.collect()
        self.assertEqual("executing_principal", result["scope"])
        self.assertEqual({"forced": True, "preference_ownership": "externally_managed"}, result["settings"]["macos.firewall-enabled"])
        self.assertEqual({"forced": False, "preference_ownership": "unknown"}, result["settings"]["macos.firewall-stealth"])
        self.assertEqual({"forced": None, "preference_ownership": "unknown"}, result["settings"]["macos.network-time"])


if __name__ == "__main__":
    unittest.main()
