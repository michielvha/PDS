"""Verify native security-test coverage and least-privilege CI configuration."""

import unittest
from pathlib import Path

import yaml


class SecurityWorkflowTests(unittest.TestCase):
    def test_native_runners_and_restricted_workflow_permissions(self):
        workflow_path = Path(__file__).resolve().parents[2] / ".github/workflows/security-checks.yml"
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        self.assertEqual("security-compliance-${{ github.ref }}", workflow["concurrency"]["group"])
        self.assertTrue(workflow["concurrency"]["cancel-in-progress"])
        unix = workflow["jobs"]["unix-native"]["strategy"]["matrix"]["include"]
        self.assertEqual({"ubuntu-22.04", "ubuntu-24.04", "macos-26", "macos-26-intel", "xcode-27"}, {case["runner"] for case in unix})
        native_controls = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Verify the independent native PDS control reads")
        self.assertIn("PDS_SECURITY_NATIVE_READBACK=1", native_controls["run"])
        self.assertIn("/private/tmp/pds-native-control.", native_controls["run"])
        acquisition = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Acquire the verified JSON dependency")
        self.assertIn("dependencies.py stage-jq", acquisition["run"])
        self.assertIn("dependencies.py run-jq", acquisition["run"])
        self.assertIn("PDS_SECURITY_TOOL_DIRECTORY=", acquisition["run"])
        mscp = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Verify the release-matched mSCP source tree")
        self.assertEqual("matrix.system == 'Darwin'", mscp["if"])
        self.assertIn("mscp_bundle.py", mscp["run"])
        self.assertIn("--offline", mscp["run"])
        mscp_runtime = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Verify the architecture-matched private mSCP Python runtime")
        self.assertIn("mscp_interpreter.py", mscp_runtime["run"])
        self.assertIn("--offline", mscp_runtime["run"])
        mscp_python = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Verify the native mSCP Python dependency and baseline inventory")
        self.assertIn("mscp_python.py", mscp_python["run"])
        self.assertIn("--offline", mscp_python["run"])
        self.assertIn("cmp", mscp_python["run"])
        lynis = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Qualify the pinned Lynis release")
        self.assertIn("lynis_bundle.py stage", lynis["run"])
        self.assertIn("lynis_bundle.py version", lynis["run"])
        self.assertIn("--offline", lynis["run"])
        lynis_audit = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Collect local Lynis advisory evidence")
        self.assertIn("PDS_LYNIS_TOOL_DIRECTORY", lynis_audit["run"])
        self.assertIn("lynis_audit.py", lynis_audit["run"])
        packages = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Verify OpenSCAP distribution package identities")
        self.assertEqual("matrix.system == 'Linux'", packages["if"])
        self.assertIn("apt_packages.py", packages["run"])
        self.assertIn("--offline", packages["run"])
        runtime = next(step for step in workflow["jobs"]["unix-native"]["steps"] if step.get("name") == "Qualify installed OpenSCAP and matched content")
        self.assertIn("PDS_SCAP_PACKAGE_DIRECTORY", runtime["run"])
        self.assertIn("scap_runtime.py", runtime["run"])
        self.assertIn("--audit-role server", runtime["run"])
        self.assertEqual("matrix.system == 'Linux'", runtime["if"])
        debian = workflow["jobs"]["debian-package-identities"]
        self.assertEqual({"12", "13"}, {case["release"] for case in debian["strategy"]["matrix"]["include"]})
        self.assertTrue(all("@sha256:" in case["image"] for case in debian["strategy"]["matrix"]["include"]))
        userspace = next(step for step in debian["steps"] if step.get("name") == "Verify Debian userspace package identities")
        self.assertIn("readonly", userspace["run"])
        self.assertIn("apt_packages.py", userspace["run"])
        windows = workflow["jobs"]["windows-native"]["strategy"]["matrix"]["runner"]
        self.assertEqual({"windows-2022", "windows-2025"}, set(windows))
        native_check = next(step for step in workflow["jobs"]["windows-native"]["steps"] if step.get("uses", "").startswith("vhco-pro/pwsh-ci-action@"))
        self.assertEqual("pwsh/tests/SecurityCompliance.Tests.ps1", native_check["with"]["tests"])
        vm_probe = workflow["jobs"]["linux-vm-capability"]
        self.assertEqual({"ubuntu-24.04", "ubuntu-24.04-arm"}, set(vm_probe["strategy"]["matrix"]["runner"]))
        self.assertFalse(any(step.get("uses", "").startswith("actions/checkout@") for step in vm_probe["steps"]))
        guests = workflow["jobs"]["linux-native-guest"]
        cases = guests["strategy"]["matrix"]["include"]
        self.assertEqual({("ubuntu", "22.04"), ("ubuntu", "24.04"), ("debian", "12"), ("debian", "13"), ("fedora", "43"), ("rocky", "9"), ("ol", "9"), ("arch", "rolling")},
                         {(case["distribution"], case["release"]) for case in cases})
        for case in cases:
            self.assertIn(case["algorithm"], {"sha256", "sha512"})
            width = 64 if case["algorithm"] == "sha256" else 128
            self.assertRegex(case["checksum"], rf"^[a-f0-9]{{{width}}}$")
            self.assertTrue(case["image"].startswith("https://"))
        boot = next(step for step in guests["steps"] if step.get("name", "").startswith("Boot the exact isolated guest"))
        self.assertIn("-nic none", boot["run"])
        self.assertIn("readonly=on", boot["run"])
        self.assertIn('boot_guest "$fixture/provision-boot.log" provision', boot["run"])
        self.assertIn('boot_guest "$fixture/first-boot.log"', boot["run"])
        provision = next(step for step in guests["steps"] if step.get("name", "").startswith("Provision isolated guest"))
        self.assertIn("bootcmd:", provision["run"])
        self.assertIn("/mnt/pds-security-ci.service", provision["run"])
        unit = workflow_path.parents[2] / "tests/security/pds-security-ci.service"
        self.assertIn("OnFailure=pds-security-ci-failed.service", unit.read_text(encoding="utf-8"))
        for name, job in workflow["jobs"].items():
            self.assertIn("timeout-minutes", job)
            if name == "linux-vm-capability":
                continue
            checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
            self.assertFalse(checkout["with"]["persist-credentials"])


if __name__ == "__main__":
    unittest.main()
