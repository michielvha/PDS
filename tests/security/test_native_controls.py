"""Exercise the independent native setting readers and their coverage boundaries."""

import os
import platform
import subprocess
import sys
import tempfile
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

    def test_ssh_settings_keep_individual_context_results_and_unknowns(self):
        scope = self.adapter.SshConnectionScope("root", "127.0.0.1", "localhost", "127.0.0.1", 22)
        raw = "passwordauthentication yes\nkbdinteractiveauthentication no\npubkeyauthentication yes\npermitrootlogin no\n"
        with patch.object(self.adapter, "read_ssh_effective", return_value=(raw, "a" * 64)):
            evidence = self.adapter.ssh_evidence(self.catalogue, scope)
        self.assertEqual(["fail", "pass", "pass", "pass"], [rule["assessment"] for rule in evidence["checks"]])
        self.assertTrue(all(not state["activation_verified"] for state in evidence["native"].values()))
        canonical = "PasswordAuthentication yes\nKbdInteractiveAuthentication no\nPubkeyAuthentication yes\nPermitRootLogin no\n"
        with patch.object(self.adapter, "read_ssh_effective", return_value=(canonical, "a" * 64)):
            evidence = self.adapter.ssh_evidence(self.catalogue, scope)
        self.assertEqual(["fail", "pass", "pass", "pass"], [rule["assessment"] for rule in evidence["checks"]])
        with patch.object(self.adapter, "read_ssh_effective", return_value=(raw + "PubkeyAuthentication no\n", "a" * 64)):
            evidence = self.adapter.ssh_evidence(self.catalogue, scope)
        self.assertEqual(["fail", "pass", "error", "pass"], [rule["assessment"] for rule in evidence["checks"]])
        with patch.object(self.adapter, "read_ssh_effective") as query:
            evidence = self.adapter.ssh_evidence(self.catalogue)
            query.assert_not_called()
        self.assertTrue(all(rule["assessment"] == "not_checked" for rule in evidence["checks"]))
        invalid = self.adapter.SshConnectionScope("-bad", "127.0.0.1", "localhost", "127.0.0.1", 22)
        with self.assertRaises(ValueError):
            invalid.argument()

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_READBACK") == "1" and platform.system() == "Linux", "disposable native Linux only")
    def test_real_linux_kernel_readback_matches_native_sysctl(self):
        evidence = self.adapter.collect()
        for rule in evidence["checks"]:
            if rule["id"] not in self.adapter.LINUX_SYSCTLS:
                self.assertEqual("not_checked", rule["assessment"])
                continue
            native_key = self.adapter.LINUX_SYSCTLS[rule["id"]].replace("/", ".")
            native = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", native_key], text=True).strip())
            self.assertEqual(native, rule["observed"])
            self.assertEqual("pass" if native == rule["expected"] else "fail", rule["assessment"])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_READBACK") == "1" and platform.system() == "Linux" and os.geteuid() == 0,
                         "disposable elevated native Linux only")
    def test_real_sshd_evaluates_selected_match_context_without_starting_daemon(self):
        enforce = Path("/sys/fs/selinux/enforce")
        enforced_guest = os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") == "1" and enforce.is_file() and enforce.read_text().strip() == "1"
        with tempfile.TemporaryDirectory(prefix="pds-sshd-config-", dir="/etc/ssh" if enforced_guest else None) as name:
            directory = Path(name)
            if enforced_guest:
                # The guest's own cloud-init created a policy-labelled host key.
                # Let native sshd read it without creating or relabelling a key in /tmp.
                key = Path("/etc/ssh/ssh_host_ed25519_key")
                self.assertTrue(key.is_file() and not key.is_symlink())
            else:
                key = directory / "host-key"
                subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            config = directory / "sshd_config"
            settings = (f"HostKey {key}\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nPubkeyAuthentication yes\n"
                        "PermitRootLogin no\nMatch Address 127.0.0.2\n    PasswordAuthentication yes\n")
            config.write_text(settings)
            primary = self.adapter.SshConnectionScope("root", "127.0.0.1", "localhost", "127.0.0.1", 22)
            alternate = self.adapter.SshConnectionScope("root", "127.0.0.2", "localhost", "127.0.0.1", 22)
            if enforced_guest:
                subprocess.run(["/usr/sbin/restorecon", "-R", str(directory)], check=True)
            if os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") == "1":
                independent = subprocess.run(["/usr/sbin/sshd", "-T", "-f", str(config), "-C", primary.argument()], capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(0, independent.returncode, independent.stderr[-400:])
                observed = {key.lower(): value for key, _, value in (line.partition(" ") for line in independent.stdout.splitlines())
                            if key.lower() in self.adapter.SSH_SETTINGS.values()}
                self.assertEqual({"passwordauthentication": "no", "kbdinteractiveauthentication": "no",
                                  "pubkeyauthentication": "yes", "permitrootlogin": "no"}, observed)
            normal = self.adapter.ssh_evidence(self.catalogue, primary, config_path=config)
            changed = self.adapter.ssh_evidence(self.catalogue, alternate, config_path=config)
            self.assertEqual(["pass"] * 4, [rule["assessment"] for rule in normal["checks"]])
            self.assertEqual(["fail", "pass", "pass", "pass"], [rule["assessment"] for rule in changed["checks"]])
            self.assertNotEqual(normal["native"]["linux.ssh-password-auth"]["connection_scope_sha256"],
                                changed["native"]["linux.ssh-password-auth"]["connection_scope_sha256"])
            self.assertEqual(settings, config.read_text())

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
