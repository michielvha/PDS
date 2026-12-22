"""Exercise the local setup and audit commands without changing security controls."""

import json
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class UnixOperationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))

    def setUp(self):
        location = ("/private/tmp" if platform.system() == "Darwin" else "/tmp") if os.geteuid() == 0 else None
        temporary = tempfile.TemporaryDirectory(dir=location)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.policy = self.root / "policy.json"
        self.output = self.root / "output"
        self.output.mkdir(mode=0o700)

    def command(self, *arguments):
        if platform.system() == "Darwin" and (SECURITY.parents[2] / "darwin/security.sh").is_file():
            invocation = [str(SECURITY.parents[2] / "darwin/security.sh")]
        else:
            invocation = ["/bin/bash", "-c", 'source "$1"; shift; pds_security "$@"', "pds-security", str(SECURITY / "profiles.sh")]
        process = subprocess.run([*invocation, *map(str, arguments)], capture_output=True, text=True, timeout=600, check=False)
        self.assertTrue(process.stdout, process.stderr)
        outcome = json.loads(process.stdout)
        self.assertEqual(1, outcome["schema_version"])
        self.assertEqual(process.returncode, outcome["exit_code"])
        return outcome

    def test_invalid_policy_and_unsupported_principal_change_nothing(self):
        self.policy.write_text('{"target":{}}')
        setup = self.command("setup", "--policy", self.policy, "--json")
        self.assertEqual(("invalid", 2), (setup["status"], setup["exit_code"]))
        audit = self.command("audit", "--policy", self.policy, "--output", self.output, "--host-id", "fixture", "--json")
        self.assertEqual(("invalid", 2), (audit["status"], audit["exit_code"]))
        target = self.command("audit", "--policy", self.policy, "--output", self.output, "--target-user", "fixture", "--json")
        self.assertEqual(("unsupported", 2), (target["status"], target["exit_code"]))
        self.assertEqual([], list(self.output.iterdir()))

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_COMMAND") == "1" and os.geteuid() == 0, "requires a disposable elevated Unix runner")
    def test_explicit_offline_setup_and_native_bound_audit_through_checkout(self):
        from dependencies import load_release_manifest
        from host_identity import current_host_binding
        from host_store import host_store_paths
        from lynis_audit import core_inventory
        from lynis_bundle import read_bundle
        from native_controls import collect
        from profile_discovery import local_host
        from reports import checked_digest, load_bound_report

        paths = host_store_paths()
        self.assertFalse(paths["root"].exists(), "Disposable public setup requires an unused native store")
        offline = Path(os.environ["PDS_SECURITY_NATIVE_COMMAND_OFFLINE"])
        tools = Path(os.environ["PDS_SECURITY_TOOL_DIRECTORY"])
        host = local_host("server" if platform.system() == "Linux" else "workstation", "command-fixture")
        control_id = "linux.aslr" if host["family"] == "linux" else "macos.network-time"
        catalogue = (SECURITY / "data/controls.json").read_bytes()
        control = next(item for item in json.loads(catalogue)["controls"] if item["id"] == control_id)
        pin = load_release_manifest().require_asset("lynis")
        providers = [{"id": "pds", "profile": host["role"], "version": "1", "digest": checked_digest(catalogue)},
                     {"id": "lynis", "profile": "system", "version": pin.release, "digest": pin.sha256}]
        rules = [{"provider": "pds", "id": control_id, "required": True, "selected": True, "expected": control["expected"]}]
        rules.extend({"provider": "lynis", "id": rule, "required": False, "selected": True, "expected": None}
                     for rule in core_inventory(read_bundle(pin, offline)))
        self.policy.write_text(json.dumps({"schema_version": 1, "id": "command-fixture", "revision": "1", "target": {key: value for key, value in host.items() if key != "id"},
                                          "providers": providers, "rules": rules}))
        before = collect()["native"]
        setup = self.command("setup", "--policy", self.policy, "--offline", offline, "--json")
        self.assertEqual(("success", 0), (setup["status"], setup["exit_code"]), setup)
        self.assertEqual(["lynis", "pds"], setup["data"]["providers"])
        binding = current_host_binding(paths["transactions"])
        repeat = self.command("setup", "--policy", self.policy, "--offline", offline, "--json")
        self.assertEqual("success", repeat["status"], repeat)
        self.assertEqual(binding, current_host_binding(paths["transactions"]))
        audit = self.command("audit", "--policy", self.policy, "--output", self.output, "--host-id", host["id"], "--json")
        self.assertIn(audit["status"], ("success", "unsatisfied"), audit)
        report = load_bound_report(self.output / audit["artifact"], tools, binding)
        self.assertEqual(host, report["host"])
        self.assertEqual(audit["data"]["policy_outcome"], report["policy_outcome"])
        self.assertEqual({"pds", "lynis"}, {provider["id"] for provider in report["providers"]})
        required = [check for check in report["checks"] if check["required"]]
        self.assertEqual([control_id], [check["id"] for check in required])
        self.assertEqual(before, collect()["native"])
        self.assertRegex(report["pds_revision"], r"^sha256-[a-f0-9]{64}$")
        self.assertIn("native/host-binding.json", {item["path"] for item in report["artifacts"]})


if __name__ == "__main__":
    unittest.main()
