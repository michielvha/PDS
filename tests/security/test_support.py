"""Exercise security policy selection against explicit host fixtures."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "bash/common/security/profiles.sh"
DIGEST = "a" * 64


def ubuntu_host(role="workstation"):
    return {"id": "fixture", "family": "linux", "distribution": "ubuntu", "release": "24.04", "architecture": "amd64", "role": role}


def ubuntu_policy(role="workstation"):
    return {
        "schema_version": 1,
        "id": "fixture-policy",
        "revision": "1",
        "target": {"family": "linux", "distribution": "ubuntu", "release": "24.04", "architecture": "amd64", "role": role},
        "providers": [{"id": "pds", "profile": "workstation", "version": "1", "digest": DIGEST}],
        "rules": [{"provider": "pds", "id": "linux.aslr", "required": True, "selected": True, "expected": 2}],
    }


class SupportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def write_json(self, name, value):
        path = self.directory / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return str(path)

    def run_function(self, function, *args):
        return subprocess.run(
            ["bash", "-c", 'source "$1" || exit; shift; "$@"', "pds-security-test", str(LIBRARY), function, *args],
            capture_output=True, text=True, check=False,
        )

    def test_supported_hosts_discover_matching_roles_without_claiming_qualification(self):
        cases = [
            (ubuntu_host(), {"workstation", "server", "container", "kubernetes"}),
            ({"id": "apple", "family": "macos", "release": "27", "architecture": "arm64", "role": "workstation"}, {"workstation"}),
            ({"id": "client", "family": "windows", "release": "25H2", "edition": "Pro", "architecture": "x64", "role": "workstation"}, {"workstation"}),
            ({"id": "oracle", "family": "linux", "distribution": "ol", "release": "9", "architecture": "arm64", "role": "server"}, {"server"}),
        ]
        for host, roles in cases:
            with self.subTest(host=host):
                result = self.run_function("pds_security_profiles", self.write_json("host.json", host))
                self.assertEqual(0, result.returncode, result.stderr)
                profiles = json.loads(result.stdout)
                self.assertEqual(roles, {profile["role"] for profile in profiles})
                self.assertTrue(all(profile["qualification"] == "required" for profile in profiles))

    def test_unsupported_host_and_role_are_not_treated_as_compatible(self):
        host = ubuntu_host()
        host["release"] = "99.99"
        result = self.run_function("pds_security_profiles", self.write_json("host.json", host))
        self.assertEqual(2, result.returncode)
        host = ubuntu_host("container")
        result = self.resolve(ubuntu_policy(), host)
        self.assertEqual(2, result.returncode)

    def resolve(self, policy, host=None, exceptions=None):
        args = [self.write_json("policy.json", policy), self.write_json("host.json", host or ubuntu_host())]
        if exceptions is not None:
            args.append(self.write_json("exceptions.json", {"schema_version": 1, "exceptions": exceptions}))
        else:
            args.append("")
        args.append("2026-12-19")
        return self.run_function("pds_security_resolve_policy", *args)

    def test_versioned_policy_selection_validates_target_and_catalogue(self):
        result = self.resolve(ubuntu_policy())
        self.assertEqual(0, result.returncode, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual("fixture-policy", value["policy"]["id"])
        self.assertEqual([], value["exceptions"])
        policy = ubuntu_policy()
        policy["rules"][0]["expected"] = 0
        self.assertEqual(2, self.resolve(policy).returncode)
        policy = ubuntu_policy()
        policy["rules"].append(dict(policy["rules"][0]))
        self.assertEqual(2, self.resolve(policy).returncode)
        policy = ubuntu_policy()
        policy["rules"][0]["command"] = "invalid extra property"
        self.assertEqual(2, self.resolve(policy).returncode)
        policy = ubuntu_policy()
        policy["providers"][0]["id"] = "unavailable-provider"
        policy["rules"][0]["provider"] = "unavailable-provider"
        self.assertEqual(2, self.resolve(policy).returncode)

    def test_native_scope_identifies_machine_and_selected_user(self):
        machine = self.run_function("pds_security_scope")
        self.assertEqual(0, machine.returncode, machine.stderr)
        self.assertIsNone(json.loads(machine.stdout)["principal"])
        username = subprocess.check_output(["id", "-un"], text=True).strip()
        selected = self.run_function("pds_security_scope", username)
        self.assertEqual(0, selected.returncode, selected.stderr)
        self.assertEqual(str(os.getuid()), json.loads(selected.stdout)["principal"]["id"])
        self.assertEqual(2, self.run_function("pds_security_scope", "--bad-principal").returncode)

    def test_native_host_identity_uses_explicit_portable_identifier(self):
        result = self.run_function("pds_security_host_identity", "workstation", "fixture-host-id")
        self.assertEqual(0, result.returncode, result.stderr)
        identity = json.loads(result.stdout)
        self.assertEqual("fixture-host-id", identity["id"])
        self.assertIn(identity["family"], {"linux", "macos"})
        self.assertEqual("workstation", identity["role"])

    def test_exceptions_are_separate_and_expired_or_unknown_rules_are_rejected(self):
        exception = {"provider": "pds", "rule_id": "linux.aslr", "profile": "fixture-policy", "reason": "approved compatibility exception", "owner": "operator", "review_by": "2027-01-19"}
        result = self.resolve(ubuntu_policy(), exceptions=[exception])
        self.assertEqual(0, result.returncode, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual([exception], value["exceptions"])
        self.assertEqual(2, value["policy"]["rules"][0]["expected"])
        self.assertEqual(2, self.resolve(ubuntu_policy(), exceptions=[{**exception, "review_by": "2026-12-18"}]).returncode)
        self.assertEqual(2, self.resolve(ubuntu_policy(), exceptions=[{**exception, "rule_id": "unknown.rule"}]).returncode)
        self.assertEqual(2, self.resolve(ubuntu_policy(), exceptions=[exception, exception]).returncode)


if __name__ == "__main__":
    unittest.main()
