"""Verify native security-test coverage and least-privilege CI configuration."""

import unittest
from pathlib import Path

import yaml


class SecurityWorkflowTests(unittest.TestCase):
    def test_native_runners_and_restricted_workflow_permissions(self):
        workflow_path = Path(__file__).resolve().parents[2] / ".github/workflows/security-checks.yml"
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        unix = workflow["jobs"]["unix-native"]["strategy"]["matrix"]["include"]
        self.assertEqual({"ubuntu-22.04", "ubuntu-24.04", "macos-26", "macos-26-intel", "xcode-27"}, {case["runner"] for case in unix})
        windows = workflow["jobs"]["windows-native"]["strategy"]["matrix"]["runner"]
        self.assertEqual({"windows-2022", "windows-2025"}, set(windows))
        for job in workflow["jobs"].values():
            self.assertIn("timeout-minutes", job)
            checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
            self.assertFalse(checkout["with"]["persist-credentials"])


if __name__ == "__main__":
    unittest.main()
