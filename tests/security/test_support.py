"""Exercise security policy selection against explicit host fixtures."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "bash/common/security/profiles.sh"
SECURITY_ROOT = LIBRARY.parent
DIGEST = hashlib.sha256((SECURITY_ROOT / "data/controls.json").read_bytes()).hexdigest()


def ubuntu_host(role="workstation"):
    return {"id": "fixture", "family": "linux", "distribution": "ubuntu", "release": "24.04", "architecture": "amd64", "role": role}


def ubuntu_policy(role="workstation"):
    return {
        "schema_version": 1,
        "id": "fixture-policy",
        "revision": "1",
        "target": {"family": "linux", "distribution": "ubuntu", "release": "24.04", "architecture": "amd64", "role": role},
        "providers": [{"id": "pds", "profile": role, "version": "1", "digest": DIGEST}],
        "rules": [{"provider": "pds", "id": "linux.aslr", "required": True, "selected": True, "expected": 2}],
    }


class SupportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()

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

    def test_workload_role_advisories_preserve_explicit_forwarding_findings(self):
        sys.path.insert(0, str(SECURITY_ROOT))
        try:
            from profile_discovery import discover_profiles
            profiles = discover_profiles(ubuntu_host("container"))
        finally:
            sys.path.remove(str(SECURITY_ROOT))
        server = next(profile for profile in profiles if profile["role"] == "server")
        workload = next(profile for profile in profiles if profile["role"] == "container")
        self.assertEqual([], server["role_advisories"])
        advisory = workload["role_advisories"][0]
        self.assertEqual("openscap", advisory["provider"])
        self.assertIn("xccdf_org.ssgproject.content_rule_sysctl_net_ipv4_ip_forward", advisory["rules"])
        self.assertTrue(advisory["reason"])

    def test_candidate_profiles_expose_exact_benchmark_content_and_role(self):
        def provider(host, role, provider_id):
            result = self.run_function("pds_security_profiles", self.write_json("host.json", host))
            self.assertEqual(0, result.returncode, result.stderr)
            profile = next(profile for profile in json.loads(result.stdout) if profile["role"] == role)
            self.assertEqual("required", profile["qualification"])
            return next(item for item in profile["providers"] if item["id"] == provider_id)

        ubuntu = provider(ubuntu_host(), "workstation", "openscap")
        self.assertEqual("xccdf_org.ssgproject.content_profile_cis_level1_workstation", ubuntu["native_content"]["native_profile"]["id"])
        self.assertEqual("a194696d464e7a8c3249e1e16c27245a2a5b91a8922e1190c787aed59cfff346", ubuntu["native_content"]["sha256"])
        self.assertEqual(648, ubuntu["native_content"]["inventory_count"])
        self.assertEqual("v0.1.83", ubuntu["source_identity"]["release"])
        server = provider(ubuntu_host("container"), "container", "openscap")
        self.assertEqual("xccdf_org.ssgproject.content_profile_cis_level1_server", server["native_content"]["native_profile"]["id"])
        fedora = {**ubuntu_host("server"), "distribution": "fedora", "release": "43"}
        self.assertEqual("draft", provider(fedora, "server", "openscap")["native_content"]["native_profile"]["classification"])
        rocky = {**ubuntu_host("server"), "distribution": "rocky", "release": "9"}
        rocky_source = provider(rocky, "server", "openscap")["native_content"]
        self.assertEqual("candidate", rocky_source["availability"])
        self.assertEqual("rocky-scap-reference", rocky_source["source_id"])
        self.assertEqual("cpe:/o:rocky:rocky:9", rocky_source["required_platform"])
        self.assertEqual("publisher-adapted-rhel9-cis-level1", rocky_source["native_profile"]["classification"])
        apple = {"id": "apple", "family": "macos", "release": "27", "architecture": "arm64", "role": "workstation"}
        mscp = provider(apple, "workstation", "mscp")
        self.assertEqual("src/mscp/data/baselines/macos/cis_lvl1_macos_27.0.yaml", mscp["native_content"]["path"])
        self.assertEqual(97, mscp["native_content"]["inventory_count"])
        self.assertEqual("release_27.1", mscp["source_identity"]["release"])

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

    def test_policy_references_match_exact_source_and_role_identity(self):
        policy = ubuntu_policy()
        for field, value in (("digest", "b" * 64), ("version", "unqualified"), ("profile", "server")):
            candidate = {**policy, "providers": [{**policy["providers"][0], field: value}]}
            self.assertEqual(2, self.resolve(candidate).returncode)
        content = next(provider for provider in json.loads(self.run_function("pds_security_profiles", self.write_json("host.json", ubuntu_host())).stdout)[0]["providers"] if provider["id"] == "openscap")
        reference = {"id": "openscap", "profile": content["native_content"]["native_profile"]["id"],
                     "version": content["source_identity"]["release"], "digest": content["native_content"]["sha256"]}
        policy["providers"] = [reference]
        policy["rules"] = [{"provider": "openscap", "id": "xccdf_org.ssgproject.content_rule_sysctl_kernel_randomize_va_space", "required": True, "selected": True, "expected": None}]
        self.assertEqual(0, self.resolve(policy).returncode)
        for field, value in (("digest", "b" * 64), ("version", "v9.9.9"), ("profile", "wrong-native-profile")):
            candidate = {**policy, "providers": [{**reference, field: value}]}
            self.assertEqual(2, self.resolve(candidate).returncode)
        data_dir = SECURITY_ROOT / "data"
        payload = {"matrix": json.loads((data_dir / "support-matrix.json").read_bytes()),
                   "catalogue": json.loads((data_dir / "controls.json").read_bytes()), "catalogue_digest": DIGEST,
                   "sources": json.loads((data_dir / "source-lock.json").read_bytes()), "host": ubuntu_host(),
                   "policy": policy, "exceptions": {"schema_version": 1, "exceptions": []}, "today": "2026-12-19"}
        source = next(asset for asset in payload["sources"]["assets"] if asset["id"] == "complianceascode")
        source["release"] = "v9.9.9"
        payload["policy"]["providers"][0]["version"] = source["release"]
        result = subprocess.run(["bash", "-c", 'source "$1"; pds_security_jq -e -L "$2" -f "$2/resolve-policy.jq"',
                                 "pds-security-test", str(LIBRARY), str(data_dir)], input=json.dumps(payload),
                                capture_output=True, text=True, check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("does not match the trusted target", result.stderr)
        windows = {"id": "fixture", "family": "windows", "release": "25H2", "edition": "Pro", "architecture": "x64", "role": "workstation"}
        unavailable = {**policy, "target": {key: value for key, value in windows.items() if key != "id"},
                       "providers": [{"id": "microsoft-sct", "profile": "windows-11-25h2", "version": "unqualified", "digest": "b" * 64}],
                       "rules": [{"provider": "microsoft-sct", "id": "fixture-control", "required": True, "selected": True, "expected": None}]}
        self.assertEqual(2, self.resolve(unavailable, host=windows).returncode)
        for host, provider_id in ((ubuntu_host(), "lynis"), (windows, "hardeningkitty"), (windows, "microsoft-sct"),
                                  ({"id": "fixture", "family": "macos", "release": "27", "architecture": "arm64", "role": "workstation"}, "mscp")):
            with self.subTest(provider=provider_id):
                available = json.loads(self.run_function("pds_security_profiles", self.write_json("host.json", host)).stdout)
                candidate = next(provider for provider in available[0]["providers"] if provider["id"] == provider_id)
                digest = candidate.get("native_content", {}).get("sha256") or candidate["source_identity"]["sha256"]
                if provider_id == "hardeningkitty":
                    aggregate = hashlib.sha256(b"".join(bytes.fromhex(item["sha256"]) for item in candidate["native_content"]["lists"])).hexdigest()
                    self.assertEqual(aggregate, digest)
                provider = {"id": provider_id, "profile": candidate["profile"], "version": candidate["source_identity"]["release"], "digest": digest}
                policy = {**unavailable, "target": {key: value for key, value in host.items() if key != "id"},
                          "providers": [provider], "rules": [{"provider": provider_id, "id": "fixture-control", "required": True, "selected": True, "expected": None}]}
                self.assertEqual(0, self.resolve(policy, host=host).returncode)
                self.assertEqual(2, self.resolve({**policy, "providers": [{**provider, "digest": "b" * 64}]}, host=host).returncode)

    def test_profile_discovery_does_not_execute_path_supplied_json_tools(self):
        fake = self.directory / "jq"
        sentinel = self.directory / "executed"
        fake.write_text(f"#!/bin/sh\ntouch '{sentinel}'\nexit 99\n")
        fake.chmod(0o700)
        environment = os.environ.copy()
        environment["PATH"] = str(self.directory) + os.pathsep + environment["PATH"]
        environment["PDS_SECURITY_TOOL_DIRECTORY"] = str(self.directory)
        host_path = self.write_json("host.json", ubuntu_host())
        result = subprocess.run(["bash", "-c", 'source "$1"; pds_security_profiles "$2"', "pds-security-test", str(LIBRARY), host_path],
                                env=environment, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(4, len(json.loads(result.stdout)))
        self.assertFalse(sentinel.exists())
        policy_path = self.write_json("policy.json", ubuntu_policy())
        result = subprocess.run(["bash", "-c", 'source "$1"; pds_security_resolve_policy "$2" "$3"', "pds-security-test", str(LIBRARY), policy_path, host_path],
                                env=environment, capture_output=True, text=True, check=False)
        self.assertEqual(3, result.returncode, result.stderr)
        self.assertFalse(sentinel.exists())
        link = self.directory / "linked-policy.json"
        link.symlink_to(policy_path)
        result = subprocess.run(["bash", "-c", 'source "$1"; pds_security_resolve_policy "$2" "$3"', "pds-security-test", str(LIBRARY), str(link), host_path],
                                env=environment, capture_output=True, text=True, check=False)
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertFalse(sentinel.exists())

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

    def test_assessment_reconciliation_preserves_native_results_and_enforces_exact_policy_inventory(self):
        exception = {"provider": "pds", "rule_id": "linux.aslr", "profile": "fixture-policy", "reason": "approved compatibility exception", "owner": "operator", "review_by": "2027-01-19"}
        resolved = self.resolve(ubuntu_policy(), exceptions=[exception])
        self.assertEqual(0, resolved.returncode, resolved.stderr)
        check = {"id": "linux.aslr", "assessment": "fail", "remediation": "manual", "expected": 2, "observed": 1, "evidence": "native/pds.json"}
        provider = {"id": "pds", "version": "1", "source_version": "1", "profile": "workstation", "content_digest": DIGEST,
                    "outcome": "unsatisfied", "coverage": "complete", "checks": [check, {**check, "id": "linux.protected-hardlinks", "expected": 1, "assessment": "pass"}]}
        payload = {"resolved": json.loads(resolved.stdout), "providers": [provider]}

        def reconcile(document):
            data_dir = SECURITY_ROOT / "data"
            return subprocess.run(["bash", "-c", 'source "$1"; pds_security_jq -e -L "$2" -f "$2/assessment-policy.jq"',
                                   "pds-security-test", str(LIBRARY), str(data_dir)], input=json.dumps(document), capture_output=True, text=True, check=False)

        result = reconcile(payload)
        self.assertEqual(0, result.returncode, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual("satisfied", report["policy_outcome"])
        self.assertEqual("unsatisfied", report["providers"][0]["outcome"])
        self.assertEqual("fail", report["checks"][0]["assessment"])
        self.assertEqual(exception, report["checks"][0]["waiver"])
        self.assertTrue(report["checks"][1]["excluded"])
        payload["resolved"]["exceptions"] = []
        self.assertEqual("unsatisfied", json.loads(reconcile(payload).stdout)["policy_outcome"])
        payload["resolved"]["exceptions"] = [exception]
        check["assessment"] = "manual"
        self.assertEqual("unsatisfied", json.loads(reconcile(payload).stdout)["policy_outcome"])
        check["assessment"] = "error"
        self.assertEqual("incomplete", json.loads(reconcile(payload).stdout)["policy_outcome"])
        check["assessment"] = "fail"
        for invalid in ({**provider, "content_digest": "b" * 64}, {**provider, "checks": provider["checks"][1:]},
                        {**provider, "checks": [check, check]}, {**provider, "checks": [{**check, "expected": 1}]},
                        {**provider, "checks": [{**check, "evidence": "../other.json"}]}):
            with self.subTest(invalid=invalid):
                self.assertNotEqual(0, reconcile({**payload, "providers": [invalid]}).returncode)

    def test_assessment_drift_distinguishes_real_changes_and_comparison_boundaries(self):
        import copy
        def check(rule, assessment, *, selected=True):
            return {"provider": "pds", "id": rule, "assessment": assessment, "remediation": "manual", "expected": 1,
                    "observed": 0 if assessment == "fail" else 1, "selected": selected, "required": selected,
                    "excluded": not selected, "waiver": None, "evidence": "native/pds.json"}

        before = {"schema_version": 1, "run_id": "before", "started_at": "2026-12-19T10:00:00Z", "finished_at": "2026-12-19T10:01:00Z",
                  "pds_revision": "fixture", "host": ubuntu_host(), "scope": {"kind": "machine", "principal": None, "privilege": "elevated"},
                  "policy": {"id": "fixture-policy", "revision": "1", "digest": DIGEST},
                  "providers": [{"id": "pds", "version": "1", "profile": "workstation", "content_digest": DIGEST,
                                 "outcome": "incomplete", "coverage": "partial"}],
                  "artifacts": [{"path": "native/pds.json", "sha256": DIGEST}], "policy_outcome": "unsatisfied",
                  "checks": [check("linux.aslr", "fail"), check("linux.protected-hardlinks", "pass"),
                             check("linux.protected-symlinks", "pass"), check("linux.ssh-root-login", "not_checked", selected=False)]}
        after = copy.deepcopy(before)
        after["run_id"] = "after"
        after["policy_outcome"] = "incomplete"
        after["checks"][0].update(assessment="pass", observed=1)
        after["checks"][1].update(assessment="fail", observed=0)
        after["checks"][2].update(assessment="error", observed=None)
        after["checks"][1]["waiver"] = {"provider": "pds", "rule_id": "linux.protected-hardlinks", "profile": "fixture-policy", "reason": "approved exception", "owner": "operator", "review_by": "2027-01-19"}

        def compare(before_report, after_report):
            data_dir = SECURITY_ROOT / "data"
            return subprocess.run(["bash", "-c", 'source "$1"; pds_security_jq -e -L "$2" -f "$2/compare-assessments.jq"',
                                   "pds-security-test", str(LIBRARY), str(data_dir)], input=json.dumps({"before": before_report, "after": after_report}),
                                  capture_output=True, text=True, check=False)

        result = compare(before, after)
        self.assertEqual(0, result.returncode, result.stderr)
        diff = json.loads(result.stdout)
        self.assertEqual("comparable", diff["comparison"])
        self.assertEqual({"linux.aslr": "resolved_finding", "linux.protected-hardlinks": "new_failure",
                          "linux.protected-symlinks": "new_unknown", "linux.ssh-root-login": "unchanged"},
                         {rule["id"]: rule["change"] for rule in diff["changes"]})
        self.assertEqual([{"provider": "pds", "id": "linux.protected-hardlinks", "before": False, "after": True}], diff["exception_changes"])
        boundary = copy.deepcopy(after)
        boundary["scope"]["privilege"] = "unprivileged"
        boundary["providers"][0].update(coverage="unavailable", outcome="incomplete")
        boundary["checks"].pop()
        boundary["policy"]["revision"] = "2"
        result = compare(before, boundary)
        self.assertEqual(0, result.returncode, result.stderr)
        diff = json.loads(result.stdout)
        self.assertEqual("boundary", diff["comparison"])
        self.assertEqual([], diff["changes"])
        self.assertEqual({"assessment_scope", "provider_identity_or_coverage", "rule_inventory", "policy_identity"}, set(diff["boundary_reasons"]))
        self.assertEqual([{"provider": "pds", "id": "linux.ssh-root-login"}], diff["removed_rules"])
        invalid = copy.deepcopy(after)
        invalid["checks"][0]["evidence"] = "unrecorded.json"
        self.assertNotEqual(0, compare(before, invalid).returncode)
        invalid = copy.deepcopy(after)
        invalid["checks"].append(invalid["checks"][0])
        self.assertNotEqual(0, compare(before, invalid).returncode)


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
        self.assertEqual("25H2", sources.references["microsoft-sct-25h2"]["release"])
        self.assertIn("policy-analyzer", sources.unqualified)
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

    def test_pinned_git_files_are_bound_to_the_tag_commit_and_blob_identity(self):
        sources = self.dependencies.load_release_manifest(SECURITY_ROOT / "data")
        name = "lists/finding_list_msft_security_baseline_windows_11_25h2_machine.csv"
        pin = sources.require_repository_file("hardeningkitty", name)
        self.assertEqual("da0976073caad006c48b2478588c2f7fa572ab46", pin.commit)
        self.assertEqual("c2125e45a5d99806971e97309de4150b6656c495", pin.blob)
        self.assertEqual("baa410992d0dee824ee7c3df399fe6c76403775d7d998c104b2e666eeef15e25", pin.sha256)
        module = sources.require_repository_file("hardeningkitty", "HardeningKitty.psm1")
        self.assertEqual("d0f6f502e11340663aeee38d9ca6f5286857b550767574036b5082517b7ad919", module.authenticode_sha256)
        self.assertEqual(f"https://raw.githubusercontent.com/scipag/HardeningKitty/{pin.commit}/{name}", pin.url)
        with self.assertRaises(ValueError):
            sources.require_repository_file("hardeningkitty", "../unverified.ps1")
        fixture_blob = hashlib.sha1(f"blob {len(self.content)}\0".encode() + self.content).hexdigest()
        fixture = self.dependencies.ReleaseAsset(
            id="fixture-file", repository="example/release", release="v1.2.3", source="github-raw",
            sha256=self.pin.sha256, filename="test.csv", commit="b" * 40, source_path="lists/test.csv", blob=fixture_blob,
        )
        (self.offline / fixture.asset_name).write_bytes(self.content)
        self.assertEqual(fixture.asset_name, self.dependencies.stage_release_asset(fixture, self.destination, offline=self.offline))
        self.assertEqual(self.content, (self.destination / fixture.asset_name).read_bytes())
        from dataclasses import replace
        with self.assertRaisesRegex(ValueError, "Git blob"):
            replace(fixture, blob="a" * 40).verify(self.content)

    def test_scap_profile_selection_resolves_inheritance_groups_and_clusters(self):
        import xml.etree.ElementTree as ET
        import scap_content
        benchmark = ET.fromstring("""<Benchmark xmlns="http://checklists.nist.gov/xccdf/1.2" id="benchmark">
          <Profile id="base"><select idref="cluster" selected="true"/><select idref="disabled-group" selected="false"/></Profile>
          <Profile id="child" extends="base"><select idref="excluded" selected="false"/><select idref="hidden-rule" selected="true"/></Profile>
          <Group id="enabled-group"><Rule id="included" selected="false" cluster-id="cluster"/><Rule id="excluded" cluster-id="cluster"/></Group>
          <Group id="disabled-group"><Rule id="hidden-rule"/></Group><Rule id="abstract-rule" abstract="true"/>
        </Benchmark>""")
        profile = benchmark.findall(scap_content.XCCDF + "Profile")[1]
        self.assertEqual(["included"], scap_content.selected_rule_ids(benchmark, profile))
        profile.set("extends", "child")
        with self.assertRaises(ValueError):
            scap_content.selected_rule_ids(benchmark, profile)

    def test_scap_member_acquisition_validates_stream_digest_and_complete_inventory(self):
        from dataclasses import replace
        from io import BytesIO
        import scap_content
        data = b"""<ds:data-stream-collection xmlns:ds="http://scap.nist.gov/schema/scap/source/1.2" xmlns:x="http://checklists.nist.gov/xccdf/1.2">
          <ds:component><x:Benchmark id="fixture-benchmark"><x:Profile id="fixture-profile"><x:select idref="rule-a" selected="true"/></x:Profile>
            <x:Group id="group-a"><x:Rule id="rule-a"/><x:Rule id="rule-b"/></x:Group>
          </x:Benchmark></ds:component></ds:data-stream-collection>"""
        native_content = {
            "source_id": "fixture", "archive_member": "release/fixture-ds.xml", "sha256": hashlib.sha256(data).hexdigest(),
            "benchmark_id": "fixture-benchmark", "inventory_count": 2, "native_profile": {"id": "fixture-profile"},
        }

        def archive_with_entries(entries):
            memory = BytesIO()
            with tarfile.open(fileobj=memory, mode="w:gz") as archive:
                for name, value in entries:
                    info = tarfile.TarInfo(name)
                    info.size = len(value)
                    archive.addfile(info, BytesIO(value))
            value = memory.getvalue()
            (self.offline / self.pin.asset_name).write_bytes(value)
            return replace(self.pin, sha256=hashlib.sha256(value).hexdigest())

        pinned = archive_with_entries([(native_content["archive_member"], data), ("../../unrelated", b"ignored")])
        result = scap_content.stage_datastream(pinned, native_content, self.offline, self.destination)
        self.assertEqual("fixture-ds.xml", result["artifact"])
        self.assertEqual(["rule-a", "rule-b"], result["rules"])
        self.assertEqual([{"id": "rule-a", "selected": True}], result["selections"])
        self.assertEqual(["rule-a", "rule-b"], result["selected_rules"])
        self.assertEqual(data, (self.destination / result["artifact"]).read_bytes())
        self.assertFalse((self.root / "unrelated").exists())
        with self.assertRaises(FileExistsError):
            scap_content.stage_datastream(pinned, native_content, self.offline, self.destination)
        (self.destination / result["artifact"]).unlink()
        for malformed in ({**native_content, "sha256": "0" * 64}, {**native_content, "inventory_count": 3}, {**native_content, "archive_member": "../fixture-ds.xml"}, {**native_content, "native_profile": {"id": "unknown"}}):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                scap_content.stage_datastream(pinned, malformed, self.offline, self.destination)
            self.assertEqual([], list(self.destination.iterdir()))
        pinned = archive_with_entries([(native_content["archive_member"], data), (native_content["archive_member"], data)])
        with self.assertRaisesRegex(ValueError, "exactly one"):
            scap_content.stage_datastream(pinned, native_content, self.offline, self.destination)

    def test_lynis_bundle_validates_all_files_before_creating_a_private_tree(self):
        from dataclasses import replace
        import lynis_bundle

        def archive_pin(entries):
            memory = io.BytesIO()
            with tarfile.open(fileobj=memory, mode="w:gz") as archive:
                for name, value, kind in entries:
                    info = tarfile.TarInfo(name)
                    if kind == "link":
                        info.type = tarfile.SYMTYPE
                        info.linkname = value
                        archive.addfile(info)
                    else:
                        info.mode = 0o755 if name == "lynis/lynis" else 0o644
                        info.size = len(value)
                        archive.addfile(info, io.BytesIO(value))
            value = memory.getvalue()
            (self.offline / self.pin.asset_name).write_bytes(value)
            return replace(self.pin, id="lynis", sha256=hashlib.sha256(value).hexdigest())

        entries = [("lynis/lynis", b"verified entry", "file"), ("lynis/include/consts", b"verified include", "file"),
                   ("lynis/db/languages/en", b"verified translation", "file"), ("lynis/db/languages/en-US", "en", "link")]
        pin = archive_pin(entries)
        bundle = lynis_bundle.read_bundle(pin, self.offline)
        with lynis_bundle.stage_bundle(bundle, self.destination) as directory:
            self.assertEqual("lynis", directory.path.name)
        lynis_bundle.verify_bundle(bundle, self.destination / "lynis")
        self.dependencies.stage_release_asset(pin, self.destination, offline=self.offline)
        from types import SimpleNamespace
        manifest = SimpleNamespace(require_asset=lambda _: pin)
        with patch.object(lynis_bundle, "load_release_manifest", return_value=manifest), patch.object(lynis_bundle.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=pin.release + "\n", stderr="")) as execute:
            self.assertEqual(pin.release, lynis_bundle.qualify_version(self.destination))
            self.assertEqual(["/bin/sh", "./lynis", "--usecwd", "--version"], execute.call_args.args[0])
            self.assertEqual(self.destination / "lynis", execute.call_args.kwargs["cwd"])
        alias = self.destination / "lynis/db/languages/en-US"
        self.assertFalse(alias.is_symlink())
        self.assertEqual(b"verified translation", alias.read_bytes())
        with self.assertRaises(FileExistsError):
            lynis_bundle.stage_bundle(bundle, self.destination)
        (self.destination / "lynis/include/consts").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "identity"):
            lynis_bundle.verify_bundle(bundle, self.destination / "lynis")
        (self.destination / "lynis/include/consts").write_bytes(b"verified include")
        (self.destination / "lynis/include/extra").write_bytes(b"unverified")
        with self.assertRaisesRegex(ValueError, "inventory"):
            lynis_bundle.verify_bundle(bundle, self.destination / "lynis")
        for extra in [("lynis/../outside", b"bad", "file"), ("lynis/include/post", "../lynis", "link"),
                      ("lynis/db/languages/en-GB", "../../outside", "link"), entries[0]]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                lynis_bundle.read_bundle(archive_pin(entries + [extra]), self.offline)
        self.assertFalse((self.root / "outside").exists())

    def test_verified_jq_dispatch_rejects_replaced_executable_before_execution(self):
        pin = self.dependencies.platform_jq_pin()
        candidate = self.destination / pin.asset_name
        candidate.write_bytes(b"not a verified executable")
        candidate.chmod(0o500)
        result = subprocess.run([sys.executable, "-B", str(SECURITY_ROOT / "dependencies.py"), "run-jq", str(self.destination), "--version"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(3, result.returncode, result.stderr)
        self.assertIn("pinned SHA-256", result.stderr)
        with patch.object(self.dependencies, "urlopen", side_effect=AssertionError("setup must not replace an invalid existing binary")):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.dependencies.stage_platform_jq(self.destination)
        self.assertEqual(b"not a verified executable", candidate.read_bytes())

    def test_apt_package_identity_requires_exact_signed_metadata_and_offline_digest(self):
        import apt_packages
        pin = apt_packages.AptPackagePin(distribution="ubuntu", release="24.04", name="openscap-scanner",
                                         version="1.3.9+dfsg-1.1ubuntu2", architecture="amd64",
                                         registry="https://archive.ubuntu.com/ubuntu?suite=noble&components=universe&binaryArch=amd64",
                                         sha256=hashlib.sha256(self.content).hexdigest())
        metadata = (f"Package: {pin.name}\nVersion: {pin.version}\nArchitecture: {pin.architecture}\n"
                    f"Filename: pool/universe/o/openscap/{pin.filename}\nSize: {len(self.content)}\nSHA256: {pin.sha256}\n")
        identity = apt_packages.resolve_metadata(pin, metadata)
        self.assertEqual(pin.filename, identity["filename"])
        self.assertEqual(pin.sha256, identity["sha256"])
        self.assertEqual(self.content, apt_packages.verify_bytes(pin, self.content, identity))
        for malformed in (metadata.replace(pin.version, "9.9.9"), metadata.replace(pin.architecture, "arm64"),
                          metadata.replace("pool/universe/o/openscap/", "../../"), metadata.replace(pin.sha256, "0" * 64), metadata + "\n" + metadata):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                apt_packages.resolve_metadata(pin, malformed)
        with self.assertRaises(ValueError):
            apt_packages.verify_bytes(pin, b"substituted", identity)
        from dataclasses import replace
        with self.assertRaisesRegex(ValueError, "offline"):
            apt_packages.verify_bytes(replace(pin, sha256=""), self.content)
        self.assertEqual(self.content, apt_packages.verify_bytes(pin, self.content))
        targets = apt_packages.load_pins(SECURITY_ROOT / "data")
        self.assertEqual({("ubuntu", "22.04"), ("ubuntu", "24.04"), ("debian", "12"), ("debian", "13")},
                         {(item.distribution, item.release) for item in targets})
        import re
        lock = (SECURITY_ROOT / "data/apt-packages.json").read_text()
        keyring_pins = apt_packages.load_lock(SECURITY_ROOT / "data")["keyrings"]
        managers = json.loads((ROOT / "renovate.json5").read_text())["customManagers"]
        manager = next(manager for manager in managers if any("apt-packages" in pattern for pattern in manager["managerFilePatterns"]))
        pattern = re.sub(r"\(\?<([a-zA-Z]+)>", r"(?P<\1>", manager["matchStrings"][0])
        expected = {(item.registry, item.name, item.version) for item in targets}
        expected.update((item["registry"], item["name"], item["version"]) for item in keyring_pins)
        self.assertEqual(expected,
                         {(match["registryUrl"], match["depName"], match["currentValue"]) for match in re.finditer(pattern, lock)})

    def test_pinned_apt_keyring_is_verified_before_reading_package(self):
        import apt_packages
        from artifacts import TrustedDirectory
        pin = next(pin for pin in apt_packages.load_pins() if pin.distribution == "ubuntu")
        archive_name = "ubuntu-archive-keyring.gpg"
        member = tarfile.TarInfo(f"./usr/share/keyrings/{archive_name}")
        member.size = len(self.content)
        package = io.BytesIO()
        with tarfile.open(fileobj=package, mode="w") as archive:
            archive.addfile(member, io.BytesIO(self.content))
        self.assertEqual(self.content, apt_packages.keyring_bytes(package.getvalue(), archive_name))
        with self.assertRaisesRegex(ValueError, "regular archive keyring"):
            apt_packages.keyring_bytes(package.getvalue(), "different.gpg")
        trixie_name = apt_packages.SOURCES[("debian", "13")][3]
        trixie_package = io.BytesIO()
        with tarfile.open(fileobj=trixie_package, mode="w") as archive:
            key = tarfile.TarInfo(f"./usr/share/keyrings/{trixie_name}")
            key.size = len(self.content)
            archive.addfile(key, io.BytesIO(self.content))
            alias = tarfile.TarInfo("./usr/share/keyrings/debian-archive-keyring.gpg")
            alias.type, alias.linkname = tarfile.SYMTYPE, trixie_name
            archive.addfile(alias)
        self.assertEqual(self.content, apt_packages.keyring_bytes(trixie_package.getvalue(), trixie_name))
        with self.assertRaisesRegex(ValueError, "regular archive keyring"):
            apt_packages.keyring_bytes(trixie_package.getvalue(), "debian-archive-keyring.gpg")
        with TrustedDirectory(self.destination, private=True) as directory:
            with patch.object(apt_packages, "urlopen") as download, patch.object(apt_packages, "native_command") as unpack:
                download.return_value.__enter__.return_value.read.return_value = b"substituted package"
                with self.assertRaisesRegex(ValueError, "pinned SHA-256"):
                    apt_packages.stage_keyring(directory, pin)
                unpack.assert_not_called()
        self.assertEqual([], list(self.destination.iterdir()))

    def test_scap_runtime_rejects_mismatched_installed_package_identity(self):
        import apt_packages
        import scap_runtime
        from dataclasses import replace
        pins = [pin for pin in apt_packages.load_pins() if (pin.distribution, pin.release) == ("ubuntu", "24.04")]
        identities = [f"install ok installed\t{pin.version}\t{pin.architecture}" for pin in pins]
        with patch.object(scap_runtime, "native_command", side_effect=identities):
            self.assertEqual("openscap-scanner", scap_runtime.installed_scanner_pin(pins).name)
        identities[-1] = "install ok installed\t9.9.9\tamd64"
        with patch.object(scap_runtime, "native_command", side_effect=identities):
            with self.assertRaisesRegex(ValueError, "exact pin"):
                scap_runtime.installed_scanner_pin(pins)
        unqualified = [replace(pin, executable_sha256="") for pin in pins]
        with patch.object(scap_runtime, "native_command") as query:
            with self.assertRaisesRegex(ValueError, "executable checksum"):
                scap_runtime.installed_scanner_pin(unqualified)
            query.assert_not_called()

    def test_pinned_mscp_source_tree_materializes_only_verified_directory_aliases(self):
        import mscp_bundle
        from artifacts import stage_verified_tree, verify_source_tree
        from dependencies import ReleaseManifest
        commit = "c" * 40
        root = "macos_security-" + commit
        blob = hashlib.sha1(f"blob {len(self.content)}\0".encode() + self.content, usedforsecurity=False).hexdigest()

        def fixture(target):
            memory = io.BytesIO()
            with tarfile.open(fileobj=memory, mode="w:gz") as archive:
                for path in (root, root + "/src", root + "/src/rules"):
                    member = tarfile.TarInfo(path)
                    member.type = tarfile.DIRTYPE
                    archive.addfile(member)
                member = tarfile.TarInfo(root + "/src/rules/fixture.yaml")
                member.size = len(self.content)
                archive.addfile(member, io.BytesIO(self.content))
                alias = tarfile.TarInfo(root + "/rules")
                alias.type, alias.linkname = tarfile.SYMTYPE, target
                archive.addfile(alias)
            content = memory.getvalue()
            source = {"id": "mscp-27", "source": "github-tag", "repository": "usnistgov/macos_security", "release": "v1",
                      "commit": commit, "files": [{"path": "src/rules/fixture.yaml", "blob": blob, "sha256": hashlib.sha256(self.content).hexdigest()}],
                      "archive": {"sha256": hashlib.sha256(content).hexdigest(), "files": 2, "directories": 3, "aliases": {"rules": "src/rules"}}}
            manifest = ReleaseManifest({}, {"mscp-27": source}, {})
            pin = manifest.require_repository_archive("mscp-27")
            (self.offline / pin.asset_name).write_bytes(content)
            return manifest

        manifest = fixture("src/rules")
        bundle = mscp_bundle.read_bundle(manifest, "mscp-27", self.offline)
        with stage_verified_tree(bundle, self.destination, "mscp-27", max_file_bytes=mscp_bundle.MAX_TREE_BYTES) as tree:
            target = tree.path / "rules/fixture.yaml"
            self.assertFalse(target.parent.is_symlink())
            self.assertEqual(self.content, target.read_bytes())
            verify_source_tree(bundle, tree.path, max_file_bytes=mscp_bundle.MAX_TREE_BYTES)
        with self.assertRaisesRegex(ValueError, "verified Git tree"):
            mscp_bundle.read_bundle(fixture("../../outside"), "mscp-27", self.offline)

    def test_private_mscp_python_archive_links_are_materialized_only_to_regular_local_targets(self):
        import mscp_interpreter

        def build_archive(link_target, *, duplicate=False):
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                for name in ("python", "python/bin"):
                    directory = tarfile.TarInfo(name)
                    directory.type = tarfile.DIRTYPE
                    archive.addfile(directory)
                content = b"private fixture interpreter"
                executable = tarfile.TarInfo("python/bin/python3.14")
                executable.mode = 0o755
                executable.size = len(content)
                archive.addfile(executable, io.BytesIO(content))
                alias = tarfile.TarInfo("python/bin/python3")
                alias.type = tarfile.SYMTYPE
                alias.linkname = link_target
                archive.addfile(alias)
                if duplicate:
                    executable.name = "python/bin/Python3.14"
                    archive.addfile(executable, io.BytesIO(content))
            return output.getvalue()

        for target, duplicate in (("python3.14", False), ("../outside", False), ("missing", False), ("python3.14", True)):
            with self.subTest(target=target, duplicate=duplicate):
                raw = build_archive(target, duplicate=duplicate)
                pin = self.dependencies.ReleaseAsset(id="mscp-python-macos-arm64", repository="astral-sh/python-build-standalone",
                                                     release="20261215", sha256=hashlib.sha256(raw).hexdigest(),
                                                     filename="cpython-3.14.11+{version}-aarch64-apple-darwin-install_only.tar.gz", source="github-release")
                self.assertIn("%2B", pin.url)
                (self.offline / pin.asset_name).write_bytes(raw)
                if target == "python3.14" and not duplicate:
                    bundle = mscp_interpreter.read_bundle(pin, self.offline)
                    self.assertEqual(bundle["files"][("bin", "python3.14")], bundle["files"][("bin", "python3")])
                    self.assertTrue(bundle["files"][("bin", "python3")][1])
                else:
                    with self.assertRaises(ValueError):
                        mscp_interpreter.read_bundle(pin, self.offline)

    def test_mscp_machine_and_ordinary_scope_retain_inventory_without_claiming_user_checks(self):
        import mscp_provider
        from artifacts import TrustedDirectory

        host = {"id": "fixture", "family": "macos", "release": "26", "architecture": "arm64", "role": "workstation"}
        content = {"source_id": "mscp-26", "source_release": "tahoe_rev3", "sha256": "a" * 64}
        candidate = {"profile": "cis-level1", "native_content": content}
        fixture = {"content": content, "inputs": self.offline, "inventory": ["machine-rule", "user-rule"],
                   "generated": ["machine-rule", "user-rule"], "upstream_sha256": "b" * 64}
        for target in (None, "fixture-user"):
            with self.subTest(target=target), TrustedDirectory(self.destination, private=True) as parent:
                with (parent.create_run("machine" if target is None else "ordinary") as directory,
                      patch.object(mscp_provider, "prepared", return_value=fixture),
                      patch.object(mscp_provider.os, "geteuid", return_value=0 if target is None else 501),
                      patch.object(mscp_provider, "audit", side_effect=AssertionError("unqualified scope cannot execute the native scanner"))):
                    provider = mscp_provider.collect(host, candidate, directory, self.offline, target)
                    self.assertEqual("unavailable", provider["coverage"])
                    self.assertEqual(["machine-rule", "user-rule"], [rule["id"] for rule in provider["checks"]])
                    self.assertTrue(all(rule["assessment"] == "not_checked" and rule["remediation"] == "manual" for rule in provider["checks"]))

    def test_mscp_wheel_lock_verifies_exact_version_and_bytes_before_offline_staging(self):
        import mscp_python
        from artifacts import TrustedDirectory
        digest = hashlib.sha256(self.content).hexdigest()
        lock = f"fixture==1.0 --hash=sha256:{digest}\n".encode()
        pins = mscp_python.parse_wheel_lock(lock)
        wheel = self.offline / "fixture-1.0-py3-none-any.whl"
        wheel.write_bytes(self.content)
        with TrustedDirectory(self.offline) as source, TrustedDirectory(self.destination, private=True) as destination:
            mscp_python.verify_wheels(source, pins, destination=destination)
            self.assertEqual(self.content, destination.read(wheel.name))
        wheel.write_bytes(b"substituted wheel")
        with TrustedDirectory(self.offline) as source:
            with self.assertRaisesRegex(ValueError, "pinned SHA-256"):
                mscp_python.verify_wheels(source, pins)
        wheel.rename(self.offline / "fixture-9.9-py3-none-any.whl")
        with TrustedDirectory(self.offline) as source:
            with self.assertRaisesRegex(ValueError, "wheel version"):
                mscp_python.verify_wheels(source, pins)
        for invalid in (b"fixture==1.0\n", lock + lock):
            with self.assertRaises(ValueError):
                mscp_python.parse_wheel_lock(invalid)
        for release, count in ((26, 2), (27, 29)):
            data = (SECURITY_ROOT / f"data/mscp-{release}-requirements.txt").read_bytes()
            locked = mscp_python.parse_wheel_lock(data)
            self.assertEqual(count, len(locked))
            import re
            managers = json.loads((ROOT / "renovate.json5").read_text())["customManagers"]
            manager = next(manager for manager in managers if any("mscp-(26|27)-requirements" in pattern for pattern in manager["managerFilePatterns"]))
            pattern = re.sub(r"\(\?<([a-zA-Z]+)>", r"(?P<\1>", manager["matchStrings"][0])
            discovered = {mscp_python.canonical_package(match["depName"]): match["currentValue"] for match in re.finditer(pattern, data.decode())}
            self.assertEqual({name: pin["version"] for name, pin in locked.items()}, discovered)

    def test_mscp_generator_changes_only_pinned_audit_destinations_and_explicit_scope(self):
        from mscp_generator import isolate_script
        for release in (26, 27):
            with self.subTest(release=release):
                path = Path("/private/tmp/pds-fixture")
                original_plist = "/Library/Preferences/org.cis_lvl1.audit.plist"
                original_log = "/Library/Logs/" + ("" if release == 26 else "${CURR_HOSTNAME}_") + "cis_lvl1_baseline.log"
                user_line = "CURRENT_USER=$(/usr/bin/defaults read /Library/Preferences/com.apple.loginwindow lastUserName)" if release == 26 else "CURRENT_USER=$( /usr/bin/defaults read /Library/Preferences/com.apple.loginwindow lastUserName )"
                lines = ["#!/bin/zsh", "###################  DEBUG MODE - hold shift when running the script  ###################",
                         "shiftKeyDown=fixture", "set -o xtrace -o verbose",
                         "###################  COMMANDS START BELOW THIS LINE  ###################", user_line, "CURR_USER_UID=$(/usr/bin/id -u $CURRENT_USER)",
                         'find /Library/Preferences -name "org.*.audit.plist"',
                         'run_scan(){', '#####----- Rule: fixture_rule -----#####', '/usr/bin/mcxrefresh -u $CURR_USER_UID',
                         'result=$(/usr/bin/defaults read /Library/Preferences/com.apple.example nativeCheck)']
                lines.extend(['/usr/bin/logger "mSCP: fixture_rule passed"'] * (3 if release == 26 else 1))
                lines.extend(['}', 'run_fix(){', '/usr/bin/mcxrefresh -u $CURR_USER_UID', '}'])
                lines.extend([f'echo "{original_plist}"'] * (4 if release == 26 else 3))
                lines.extend([f'echo "{original_log}"'] * (2 if release == 26 else 1))
                if release == 27:
                    lines.append('echo "/Library/Logs/${CURR_HOSTNAME}_cis_lvl1_baseline.csv"')
                source = ("\n".join(lines) + "\n").encode()
                isolated = isolate_script(source, f"mscp-{release}", "cis_lvl1", path, "fixture", 501).decode()
                self.assertIn('"$1" == "--check"', isolated)
                self.assertIn('CURRENT_USER="fixture"', isolated)
                self.assertIn('CURR_USER_UID="501"', isolated)
                self.assertIn('result=$(/usr/bin/defaults read /Library/Preferences/com.apple.example nativeCheck)', isolated)
                self.assertNotIn(original_plist, isolated)
                self.assertNotIn(original_log, isolated)
                self.assertNotIn('/usr/bin/mcxrefresh -u', isolated)
                self.assertNotIn('/usr/bin/logger', isolated)
                self.assertNotIn('run_fix(){', isolated)
                self.assertNotIn('set -o xtrace', isolated)
                self.assertTrue(isolated.endswith('check=1\nrun_scan\n'))
                with self.assertRaisesRegex(ValueError, "isolation pattern"):
                    isolate_script(source + original_plist.encode(), f"mscp-{release}", "cis_lvl1", path, "fixture", 501)

    def test_tahoe_generator_preserves_script_generation_without_implicit_gem_install(self):
        from mscp_generator import tahoe_generator_driver
        original = (b"def main():\n    generate_script()\n    default_audit_plist()\n"
                    b"    asciidoctor_path = is_asciidoctor_installed()\n    subprocess.run([\"/usr/bin/bundle\", \"install\"])\n"
                    b"    # finally revert back to the prior directory\n    os.chdir(original_working_directory)\n")
        driver = tahoe_generator_driver(original)
        self.assertIn(b"    generate_script()\n    default_audit_plist()", driver)
        self.assertNotIn(b"/usr/bin/bundle", driver)
        self.assertIn(b"os.chdir(original_working_directory)", driver)
        with self.assertRaisesRegex(ValueError, "documentation boundary"):
            tahoe_generator_driver(original.replace(b"asciidoctor_path =", b"different_path ="))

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

    def test_windows_tool_package_metadata_is_discoverable(self):
        import re
        lock_text = (SECURITY_ROOT / "data/windows-tool-lock.json").read_text()
        lock = json.loads(lock_text)["lgpo"]
        config = json.loads((ROOT / "renovate.json5").read_text())
        manager = next(item for item in config["customManagers"] if any("windows-tool-lock" in pattern for pattern in item["managerFilePatterns"]))
        regex = re.sub(r"\(\?<([a-zA-Z]+)>", r"(?P<\1>", manager["matchStrings"][0])
        match = re.search(regex, lock_text)
        self.assertEqual({"registryUrl": lock["registry"], "depName": lock["package"], "currentValue": lock["version"]}, match.groupdict())
        self.assertEqual("nuget", manager["datasourceTemplate"])
        self.assertEqual(lock["version"], lock["qualified_package_version"])


if __name__ == "__main__":
    unittest.main()
