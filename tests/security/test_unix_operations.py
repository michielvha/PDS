"""Exercise the local setup and audit commands without changing security controls."""

import json
import os
import platform
import pwd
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

    def test_current_source_revision_is_deterministic(self):
        from profile_discovery import runtime_revision
        revision = runtime_revision()
        self.assertRegex(revision, r"^sha256-[a-f0-9]{64}$")
        self.assertEqual(revision, runtime_revision())

    def test_invalid_policy_and_unsupported_principal_change_nothing(self):
        self.policy.write_text('{"target":{}}')
        setup = self.command("setup", "--policy", self.policy, "--json")
        self.assertEqual(("invalid", 2), (setup["status"], setup["exit_code"]))
        audit = self.command("audit", "--policy", self.policy, "--output", self.output, "--host-id", "fixture", "--json")
        self.assertEqual(("invalid", 2), (audit["status"], audit["exit_code"]))
        target = self.command("audit", "--policy", self.policy, "--output", self.output, "--target-user", "fixture", "--json")
        expected = "invalid" if platform.system() == "Darwin" else "unsupported"
        self.assertEqual((expected, 2), (target["status"], target["exit_code"]))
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
        previous_binding = None
        if os.environ.get("PDS_SECURITY_NATIVE_PREPARED") == "1" and os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") == "1":
            previous_binding = current_host_binding(paths["transactions"])
        else:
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
        if previous_binding is not None:
            self.assertEqual(previous_binding, binding)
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
        example = SECURITY.parents[2] / "examples/security-compliance/assess-image.sh"
        self.assertTrue(example.is_file(), "The native public fixture must include the exact image gate example")
        image = subprocess.run(["/bin/bash", str(example), "--policy", str(self.policy), str(self.output), host["id"], str(offline)],
                               capture_output=True, text=True, timeout=600, check=False)
        self.assertTrue(image.stdout, image.stderr)
        image_result = json.loads(image.stdout)
        self.assertEqual(image.returncode, image_result["exit_code"], image.stderr)
        image_report = load_bound_report(self.output / image_result["artifact"], tools, binding)
        self.assertEqual(host, image_report["host"])
        self.assertEqual(image_result["data"]["policy_outcome"], image_report["policy_outcome"])
        self.assertEqual(before, collect()["native"])
        from unix_actions import available_actions
        if control_id in available_actions(host):
            self.verify_approved_action(host, control, catalogue, tools, binding)
            if os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") == "1":
                print("PDS_NATIVE_CI: independently completed approved public plan, apply, verification, drift and rollback", flush=True)
        else:
            self.assertTrue(all(check["remediation"] != "automated" for check in required))
            if os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") == "1":
                print("PDS_NATIVE_CI: unresolved automatic eligibility preserved as manual", flush=True)

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_BUILTIN") == "1" and os.geteuid() == 0, "requires a qualified native scanner and disposable runtime")
    def test_builtin_profile_keeps_exact_native_selection_and_required_outcomes(self):
        from host_identity import current_host_binding
        from host_store import host_store_paths
        from profile_discovery import discover_profiles, local_host
        from reports import load_bound_report

        host = local_host("server", "builtin-fixture")
        profile = next(candidate for candidate in discover_profiles(host) if candidate["role"] == "server")
        tools = Path(os.environ["PDS_SECURITY_TOOL_DIRECTORY"])
        offline = Path(os.environ["PDS_SECURITY_NATIVE_COMMAND_OFFLINE"])
        setup = self.command("setup", "--profile", profile["id"], "--offline", offline, "--json")
        self.assertEqual(("success", 0), (setup["status"], setup["exit_code"]), setup)
        self.assertEqual(profile["id"], setup["data"]["policy"])
        self.assertEqual(["lynis", "openscap", "pds"], setup["data"]["providers"])
        audit = self.command("audit", "--profile", profile["id"], "--output", self.output, "--host-id", host["id"], "--json")
        if audit["artifact"] is None:
            # Diagnose the specific local source/identity boundary without exposing
            # raw machine identity or native report content in public CI logs.
            current_host_binding(host_store_paths()["transactions"])
            import scap_runtime
            content = next(candidate["native_content"] for candidate in profile["providers"] if candidate["id"] == "openscap")
            _, pins = scap_runtime.distribution_packages(host)
            diagnostic = self.root / "scap-diagnostic"
            diagnostic.mkdir(mode=0o700)
            native = scap_runtime.audit_native_profile(pins, tools / "scap-content", content, diagnostic)
            self.fail(f"Public audit did not seal a report: {audit}; native scanner outcome={native['outcome']}, coverage={native['coverage']}, errors={native['errors']}, selection_mismatches={native['selection_mismatch_count']}")
        binding = current_host_binding(host_store_paths()["transactions"])
        path = self.output / audit["artifact"]
        report = load_bound_report(path, tools, binding)
        self.assertEqual(profile["id"], report["policy"]["id"])
        self.assertEqual({"pds", "lynis", "openscap"}, {provider["id"] for provider in report["providers"]})
        normalized = json.loads((path.parent / "native/openscap/native/normalized.json").read_bytes())
        self.assertTrue(normalized["selection_qualified"], normalized["selection_mismatch_count"])
        if os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") == "1":
            self.assertNotEqual("unavailable", normalized["coverage"], normalized["errors"])
        selected = {rule["id"] for rule in normalized["rules"] if rule["selected"] is True}
        required = {rule["id"] for rule in report["checks"] if rule["provider"] == "openscap" and rule["required"]}
        self.assertEqual(selected, required)
        self.assertTrue(required)
        expected = {"satisfied": 0, "unsatisfied": 1, "incomplete": 3}
        self.assertEqual(expected[report["policy_outcome"]], audit["exit_code"])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_WORKLOAD_PROFILE") == "1" and os.geteuid() == 0, "requires a disposable native Linux workload-policy fixture")
    def test_workload_policy_preserves_forwarding_observations_and_required_selection(self):
        from host_identity import current_host_binding
        from host_store import host_store_paths
        from profile_discovery import discover_profiles, local_host
        from reports import load_bound_report
        from unix_actions import available_actions

        def forwarding():
            values = {}
            for key in ("net/ipv4/ip_forward", "net/ipv6/conf/all/forwarding"):
                try:
                    values[key] = (Path("/proc/sys") / key).read_text(encoding="ascii").strip()
                except FileNotFoundError:
                    values[key] = None
            return values

        tools = Path(os.environ["PDS_SECURITY_TOOL_DIRECTORY"])
        offline = Path(os.environ["PDS_SECURITY_NATIVE_COMMAND_OFFLINE"])
        binding = current_host_binding(host_store_paths()["transactions"])
        original = forwarding()
        local = local_host("server", "workload-policy-fixture")
        profiles = [profile for profile in discover_profiles(local) if profile.get("role_advisories")]
        role = os.environ.get("PDS_SECURITY_NATIVE_WORKLOAD_ROLE")
        if role:
            profiles = [profile for profile in profiles if profile["role"] == role]
        self.assertTrue(profiles)
        for profile in profiles:
            with self.subTest(role=profile["role"]):
                setup = self.command("setup", "--profile", profile["id"], "--offline", offline, "--json")
                self.assertEqual(0, setup["exit_code"], setup)
                audit = self.command("audit", "--profile", profile["id"], "--output", self.output, "--host-id", local["id"], "--json")
                self.assertIsNotNone(audit["artifact"], audit)
                report_path = self.output / audit["artifact"]
                report = load_bound_report(report_path, tools, binding)
                self.assertEqual(profile["role"], report["host"]["role"])
                native = json.loads((report_path.parent / "native/openscap/native/normalized.json").read_bytes())
                self.assertTrue(native["selection_qualified"])
                advisory = {rule for item in profile["role_advisories"] for rule in item["rules"]}
                selected = {rule["id"] for rule in native["rules"] if rule["selected"] is True}
                choices = {check["id"]: check for check in report["checks"] if check["provider"] == "openscap"}
                self.assertTrue(set(choices) & advisory)
                for rule in selected & advisory:
                    self.assertTrue(choices[rule]["selected"])
                    self.assertFalse(choices[rule]["required"])
                    self.assertEqual(next(item["assessment"] for item in native["rules"] if item["id"] == rule), choices[rule]["assessment"])
                self.assertEqual(selected - advisory, {check["id"] for check in choices.values() if check["required"]})
                plan = self.command("plan", "--report", report_path, "--output", self.root / (profile["role"] + "-plan.json"), "--json")
                self.assertEqual(0, plan["exit_code"], plan)
                if not available_actions(report["host"]):
                    self.assertEqual(0, plan["data"]["actions"])
                self.assertEqual(original, forwarding())

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_ARCH") == "1" and os.geteuid() == 0, "requires a disposable native Arch runner")
    def test_generic_arch_profile_retains_native_and_advisory_inventories(self):
        from host_identity import current_host_binding
        from host_store import host_store_paths
        from native_controls import collect
        from profile_discovery import discover_profiles, local_host
        from reports import load_bound_report

        tools = Path(os.environ["PDS_SECURITY_TOOL_DIRECTORY"])
        offline = Path(os.environ["PDS_SECURITY_NATIVE_COMMAND_OFFLINE"])
        binding = current_host_binding(host_store_paths()["transactions"])
        before = collect()["native"]
        for role in ("server", "workstation"):
            host = local_host(role, "arch-builtin-fixture")
            profile = next(candidate for candidate in discover_profiles(host) if candidate["role"] == role)
            setup = self.command("setup", "--profile", profile["id"], "--offline", offline, "--json")
            self.assertEqual(("success", 0), (setup["status"], setup["exit_code"]), setup)
            self.assertEqual(["lynis", "pds"], setup["data"]["providers"])
            audit = self.command("audit", "--profile", profile["id"], "--output", self.output, "--host-id", host["id"], "--json")
            self.assertIsNotNone(audit["artifact"], audit)
            report = load_bound_report(self.output / audit["artifact"], tools, binding)
            self.assertEqual(host, report["host"])
            self.assertEqual({"pds", "lynis"}, {provider["id"] for provider in report["providers"]})
            self.assertEqual(462, len([check for check in report["checks"] if check["provider"] == "lynis"]))
            self.assertEqual({"linux.aslr", "linux.protected-hardlinks", "linux.protected-symlinks"},
                             {check["id"] for check in report["checks"] if check["required"]})
            self.assertEqual({"satisfied": 0, "unsatisfied": 1, "incomplete": 3}[report["policy_outcome"]], audit["exit_code"])
        self.assertEqual(before, collect()["native"])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_MSCP_PUBLIC") == "1" and os.geteuid() == 0, "requires a disposable native Apple runner and prepared offline mSCP content")
    def test_native_mscp_builtin_requires_explicit_principal_and_retains_all_rules(self):
        from host_identity import current_host_binding
        from host_store import host_store_paths
        from native_controls import collect
        from profile_discovery import discover_profiles, local_host
        from reports import load_bound_report

        host = local_host("workstation", "mscp-public-fixture")
        self.assertEqual("macos", host["family"])
        profile = discover_profiles(host)[0]
        content = next(candidate["native_content"] for candidate in profile["providers"] if candidate["id"] == "mscp")
        tools = Path(os.environ["PDS_SECURITY_TOOL_DIRECTORY"])
        offline = Path(os.environ["PDS_SECURITY_NATIVE_COMMAND_OFFLINE"])
        principal = os.environ["PDS_SECURITY_NATIVE_STORE_USER"]
        before = collect()["native"]
        setup = self.command("setup", "--profile", profile["id"], "--offline", offline, "--json")
        self.assertEqual(("success", 0), (setup["status"], setup["exit_code"]), setup)
        self.assertEqual(["lynis", "mscp", "pds"], setup["data"]["providers"])
        repeat = self.command("setup", "--profile", profile["id"], "--offline", offline, "--json")
        self.assertEqual("success", repeat["status"], repeat)
        binding = current_host_binding(host_store_paths()["transactions"])
        machine = self.command("audit", "--profile", profile["id"], "--output", self.output, "--host-id", host["id"], "--json")
        self.assertEqual(("engine_error", 3), (machine["status"], machine["exit_code"]), machine)
        machine_report = load_bound_report(self.output / machine["artifact"], tools, binding)
        machine_checks = [rule for rule in machine_report["checks"] if rule["provider"] == "mscp"]
        self.assertEqual(content["inventory_count"], len(machine_checks))
        self.assertTrue(all(rule["required"] and rule["assessment"] == "not_checked" for rule in machine_checks))
        self.assertEqual("machine", machine_report["scope"]["kind"])
        explicit = self.command("audit", "--profile", profile["id"], "--output", self.output, "--host-id", host["id"], "--target-user", principal, "--json")
        self.assertIn(explicit["status"], ("unsatisfied", "engine_error"), explicit)
        user_path = self.output / explicit["artifact"]
        user_report = load_bound_report(user_path, tools, binding)
        self.assertEqual("user", user_report["scope"]["kind"])
        self.assertEqual("elevated", user_report["scope"]["privilege"])
        self.assertEqual(str(pwd.getpwnam(principal).pw_uid), user_report["scope"]["principal"]["id"])
        user_checks = [rule for rule in user_report["checks"] if rule["provider"] == "mscp"]
        self.assertEqual({rule["id"] for rule in machine_checks}, {rule["id"] for rule in user_checks})
        normalized = json.loads((user_path.parent / "native/mscp/native/normalized.json").read_bytes())
        self.assertEqual(0, normalized["exit_code"])
        self.assertEqual(97 if host["release"] == "26" else 96, normalized["generated_check_count"])
        self.assertEqual(normalized["generated_check_count"], sum(rule["native_result"] is not None for rule in normalized["rules"]))
        self.assertIn("principal_or_managed_scope_unqualified", normalized["errors"])
        self.assertTrue(all(rule["remediation"] != "automated" for rule in user_checks))
        refusal = self.command("plan", "--report", user_path, "--output", self.root / "unqualified-plan.json", "--json")
        self.assertNotEqual(0, refusal["exit_code"])
        self.assertEqual(before, collect()["native"])

    def verify_approved_action(self, host, control, catalogue, tools, binding):
        from reports import checked_digest, load_bound_report
        from unix_actions import adapter_for

        adapter = adapter_for({"id": control["id"]})
        initial = adapter.read({})
        # The approved native control is exercised only on the hosted disposable VM.
        fixture_value = 1 if host["family"] == "linux" else False
        self.assertNotEqual(control["expected"], fixture_value)
        policy_path = self.root / "remediation-policy.json"
        policy = {"schema_version": 1, "id": "remediation-fixture", "revision": "1", "target": {key: value for key, value in host.items() if key != "id"},
                  "providers": [{"id": "pds", "profile": host["role"], "version": "1", "digest": checked_digest(catalogue)}],
                  "rules": [{"provider": "pds", "id": control["id"], "required": True, "selected": True, "expected": control["expected"]}]}
        policy_path.write_text(json.dumps(policy))
        plan_path = self.root / "approved-plan.json"
        transaction = None

        def set_value(value):
            if host["family"] == "linux":
                adapter.backend.write_runtime(control["id"], value)
            else:
                adapter.backend.set_enabled(value)

        def audit():
            return self.command("audit", "--policy", policy_path, "--output", self.output, "--host-id", host["id"], "--json")

        try:
            if initial["value"] != fixture_value:
                set_value(fixture_value)
            fixture = adapter.read({})
            before = audit()
            self.assertEqual(("unsatisfied", 1), (before["status"], before["exit_code"]), before)
            before_path = self.output / before["artifact"]
            report = load_bound_report(before_path, tools, binding)
            check = next(item for item in report["checks"] if item["id"] == control["id"])
            self.assertEqual("automated", check["remediation"])
            reviewed = self.command("plan", "--report", before_path, "--output", plan_path, "--json")
            self.assertEqual(("success", 0), (reviewed["status"], reviewed["exit_code"]), reviewed)
            self.assertEqual(1, reviewed["data"]["actions"])
            digest = reviewed["data"]["digest"]
            self.assertEqual(digest, checked_digest(plan_path.read_bytes()))
            self.assertEqual(fixture, adapter.read({}))
            rejected = self.command("apply", "--plan", plan_path, "--approve", "0" * 64, "--json")
            self.assertEqual(("conflict", 4), (rejected["status"], rejected["exit_code"]))
            self.assertEqual(fixture, adapter.read({}))
            applied = self.command("apply", "--plan", plan_path, "--approve", digest, "--json")
            self.assertEqual(("success", 0), (applied["status"], applied["exit_code"]), applied)
            transaction = applied["data"]["transaction_id"]
            self.assertEqual("verified", applied["data"]["state"])
            self.assertEqual(control["expected"], adapter.read({})["value"])
            after_apply = adapter.read({})
            retry = self.command("apply", "--plan", plan_path, "--approve", digest, "--json")
            self.assertEqual(transaction, retry["data"]["transaction_id"])
            self.assertEqual(after_apply, adapter.read({}))
            after = audit()
            self.assertEqual(("success", 0), (after["status"], after["exit_code"]), after)
            comparison = self.command("diff", "--before", before_path, "--after", self.output / after["artifact"], "--json")
            self.assertEqual("success", comparison["status"])
            change = next(item for item in comparison["data"]["changes"] if item["id"] == control["id"])
            self.assertEqual("resolved_finding", change["change"])
            restored = self.command("rollback", "--transaction", transaction, "--json")
            self.assertEqual(("success", "rolled_back"), (restored["status"], restored["data"]["state"]))
            repeat = self.command("rollback", "--transaction", transaction, "--json")
            self.assertEqual("rolled_back", repeat["data"]["state"])
            self.assertEqual(fixture, adapter.read({}))
        finally:
            if transaction is not None:
                restored = self.command("rollback", "--transaction", transaction, "--json")
                self.assertEqual("success", restored["status"], restored)
                self.assertEqual("rolled_back", restored["data"]["state"])
            current = adapter.read({})
            if current["metadata"] == initial["metadata"] and current["value"] != initial["value"]:
                set_value(initial["value"])
            self.assertEqual(initial, adapter.read({}))


if __name__ == "__main__":
    unittest.main()
