"""Exercise security policy selection against explicit host fixtures."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "bash/common/security/profiles.sh"
DIGEST = "a" * 64
SECURITY_ROOT = LIBRARY.parent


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


class ReleasePinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY_ROOT))
        cls.addClassCleanup(sys.path.remove, str(SECURITY_ROOT))
        import dependencies
        cls.dependencies = dependencies

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.offline = self.root / "offline"
        self.offline.mkdir(mode=0o700)
        self.destination = self.root / "destination"
        self.destination.mkdir(mode=0o700)
        self.content = b"verified fixture bytes"
        self.pin = self.dependencies.ReleaseAsset(
            id="fixture", repository="example/release", release="v1.2.3",
            sha256=hashlib.sha256(self.content).hexdigest(),
            filename="asset-{version}.tar.gz", source="github-release",
        )

    def test_upstream_pins_are_explicit_and_unqualified_sources_are_separate(self):
        sources = self.dependencies.load_release_manifest(SECURITY_ROOT / "data")
        self.assertEqual("jq-1.8.2", sources.assets["jq-linux-amd64"].release)
        self.assertEqual("scap-security-guide-0.1.83.tar.gz", sources.assets["complianceascode"].asset_name)
        self.assertEqual("lynis-3.1.7.tar.gz", sources.assets["lynis"].asset_name)
        self.assertEqual("tahoe_rev3", sources.repositories["mscp-26"]["release"])
        self.assertEqual("release_27.1", sources.repositories["mscp-27"]["release"])
        self.assertIn("microsoft-sct-25h2", sources.unqualified)
        with self.assertRaises(ValueError):
            sources.require_asset("microsoft-sct-25h2")
        with self.assertRaises(ValueError):
            sources.require_asset("../arbitrary-command")

    def test_offline_acquisition_verifies_consumed_bytes_and_refuses_substitution(self):
        source = self.offline / self.pin.asset_name
        source.write_bytes(b"not the pinned artifact")
        with patch.object(self.dependencies, "urlopen", side_effect=AssertionError("offline must not fetch")):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.dependencies.stage_release_asset(self.pin, self.destination, offline=self.offline)
            self.assertEqual([], list(self.destination.iterdir()))
            source.write_bytes(self.content)
            with patch.object(self.dependencies, "MAX_ASSET_BYTES", 1):
                with self.assertRaisesRegex(ValueError, "size limit"):
                    self.dependencies.stage_release_asset(self.pin, self.destination, offline=self.offline)
            self.assertEqual([], list(self.destination.iterdir()))
            name = self.dependencies.stage_release_asset(self.pin, self.destination, offline=self.offline)
            self.assertEqual(self.pin.asset_name, name)
            self.assertEqual(self.content, (self.destination / name).read_bytes())
            self.assertEqual(0o600, (self.destination / name).stat().st_mode & 0o777)
            with self.assertRaises(FileExistsError):
                self.dependencies.stage_release_asset(self.pin, self.destination, offline=self.offline)
            source.unlink()
            source.symlink_to(self.destination / name)
            with self.assertRaises(OSError):
                self.dependencies.stage_release_asset(self.pin, self.destination, offline=self.offline)

    def test_online_acquisition_uses_only_https_pinned_release_and_verifies_before_write(self):
        with patch.object(self.dependencies, "urlopen", return_value=io.BytesIO(b"invalid")) as fetch:
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.dependencies.stage_release_asset(self.pin, self.destination)
            self.assertEqual([], list(self.destination.iterdir()))
            self.assertEqual(self.pin.url, fetch.call_args.args[0].full_url)
        with patch.object(self.dependencies, "urlopen", return_value=io.BytesIO(self.content)):
            self.assertEqual(self.pin.asset_name, self.dependencies.stage_release_asset(self.pin, self.destination))
        self.assertEqual(self.content, (self.destination / self.pin.asset_name).read_bytes())

    def test_manifest_updater_discovers_every_release_identity(self):
        import re
        manifest = (SECURITY_ROOT / "data/source-lock.json").read_text()
        configuration = json.loads((ROOT / "renovate.json5").read_text())
        discovered = []
        for manager in configuration["customManagers"]:
            if any("source-lock" in pattern for pattern in manager["managerFilePatterns"]):
                for pattern in manager["matchStrings"]:
                    regex = re.sub(r"\(\?<([a-zA-Z]+)>", r"(?P<\1>", pattern)
                    discovered.extend(match.groupdict() for match in re.finditer(regex, manifest))
        sources = self.dependencies.load_release_manifest(SECURITY_ROOT / "data")
        expected = {(asset.repository, asset.release) for asset in sources.assets.values()}
        expected.update((source["repository"], source["release"]) for source in sources.repositories.values())
        self.assertEqual(expected, {(entry["depName"], entry["currentValue"]) for entry in discovered})
        discovered_hashes = {entry.get("currentDigest") for entry in discovered}
        self.assertTrue(all(asset.sha256 in discovered_hashes for asset in sources.assets.values() if asset.source == "github-release"))


if __name__ == "__main__":
    unittest.main()
