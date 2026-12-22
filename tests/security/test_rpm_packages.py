"""Exact RPM source identity and native signature parser tests."""

import sys
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bash/common/security"))

from artifacts import TrustedDirectory
import scap_runtime
import unix_setup
from profile_discovery import linux_release
from rpm_packages import checked_bytes, load_pins, primary_fingerprints, verified_signature, verify_installed_keyring, prepare_installation_keyring


class RpmPackageTests(unittest.TestCase):
    def test_el9_python39_read_only_release_fallback(self):
        with patch("profile_discovery.platform", object()), patch("profile_discovery.Path.exists", return_value=True), patch("profile_discovery.Path.read_text", return_value='NAME="Oracle Linux"\nID="ol"\nVERSION_ID="9.8"\n'):
            self.assertEqual({"ID": "ol", "VERSION_ID": "9.8"}, linux_release())

    def test_exact_package_sets_and_unqualified_architecture(self):
        for distribution, release, architecture in (("fedora", "43", "x86_64"), ("ol", "9", "x86_64"), ("ol", "9", "aarch64"), ("rocky", "9", "x86_64")):
            source, pins = load_pins(distribution, release, architecture)
            self.assertEqual({"openscap", "openscap-scanner"}, {pin.name for pin in pins})
            self.assertTrue(all(pin.architecture == architecture and pin.url.startswith("https://") for pin in pins))
            self.assertEqual(64, len(source["key_sha256"]))
        with self.assertRaises(ValueError):
            load_pins("fedora", "43", "aarch64")

    def test_rocky_reference_is_a_separate_data_only_package(self):
        source, packages = load_pins("rocky", "9", "x86_64", include_reference=True)
        reference = next(pin for pin in packages if pin.name == "scap-security-guide")
        self.assertEqual("noarch", reference.architecture)
        self.assertEqual(0, reference.epoch)
        self.assertEqual("", reference.executable_sha256)
        self.assertIn("/Packages/s/", reference.url)
        self.assertEqual("rocky", source["distribution"])

    def test_public_scanner_selection_uses_native_architecture(self):
        host = {"distribution": "ol", "release": "9", "architecture": "arm64"}
        source, pins = scap_runtime.distribution_packages(host)
        self.assertEqual("ol", source["distribution"])
        self.assertTrue(all(pin.architecture == "aarch64" for pin in pins))
        with patch("scap_runtime.native_command", side_effect=[f"{pin.name}\t{pin.epoch}\t{pin.version}\t{pin.architecture}" for pin in pins]):
            self.assertEqual("openscap-scanner", scap_runtime.installed_scanner_pin(pins).name)
        with patch("scap_runtime.native_command", return_value="divergent"):
            with self.assertRaisesRegex(ValueError, "Installed package differs"):
                scap_runtime.installed_scanner_pin(pins)
        with patch("unix_setup.scap_runtime.installed_scanner_pin", side_effect=ValueError("divergent")), patch("unix_setup.os.geteuid", return_value=0), patch("unix_setup.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="divergent", stderr="")), patch("unix_setup.rpm_packages.qualify") as qualification:
            with self.assertRaisesRegex(ValueError, "installed RPM package differs"):
                unix_setup.prepare_rpm_packages(source, pins, None, None)
            qualification.assert_not_called()

    def test_invalid_key_or_package_digest_refused(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            checked_bytes(b"incorrect", "a" * 64, 100)
        with self.assertRaisesRegex(ValueError, "size"):
            checked_bytes(b"oversized", "a" * 64, 1)

    def test_rpm4_and_rpm6_signature_formats(self):
        key = "c6e7f081cf80e13146676e88829b606631645531"
        modern = f"Header OpenPGP V4 RSA/SHA256 signature, key fingerprint: {key}: OK\nHeader SHA256 digest: OK\nPayload SHA256 digest: OK"
        legacy = "Header V4 RSA/SHA256 Signature, key ID 31645531: OK\nHeader SHA256 digest: OK\nPayload SHA256 digest: OK"
        self.assertEqual((key, key), verified_signature(modern, [key]))
        self.assertEqual((key, key[-8:]), verified_signature(legacy, [key]))
        with self.assertRaises(ValueError):
            verified_signature(legacy, ["f" * 32 + key[-8:], key])
        with self.assertRaises(ValueError):
            verified_signature(modern.replace(": OK", ": NOKEY", 1), [key])
        with self.assertRaises(ValueError):
            verified_signature(modern + "\nPayload digest: BAD", [key])

    def test_installed_short_key_id_requires_independent_unambiguous_key_inventory(self):
        signer = "3e6d826d3fbab389c2f38e34bc4d06a08d8b756f"
        native = "Header V4 RSA/SHA256 Signature, key ID 8d8b756f: OK"
        exact = f"pub:::::::::\nfpr:::::::::{signer}:"
        duplicate = exact + "\npub:::::::::\nfpr:::::::::" + "a" * 32 + signer[-8:] + ":"
        source = {"fingerprints": [signer]}
        with tempfile.TemporaryDirectory() as name, TrustedDirectory(name, private=True) as directory:
            with directory.create_run("gpg") as gpg:
                with patch("rpm_packages.native_command", side_effect=[native, "public key bytes", exact, native]):
                    self.assertEqual(signer, verify_installed_keyring("fixture.rpm", source, directory, gpg))
                with patch("rpm_packages.native_command", side_effect=[native, "ambiguous public key bytes", duplicate]):
                    with self.assertRaisesRegex(ValueError, "uniquely bind"):
                        verify_installed_keyring("other.rpm", source, directory, gpg)

    def test_setup_imports_only_the_verified_distribution_key_when_needed(self):
        raw = b"fixture public key"
        source = {"key_filename": "publisher.key", "key_sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as name, TrustedDirectory(name, private=True) as directory:
            directory.write_new(source["key_filename"], raw)
            with patch("rpm_packages.verify_installation_keyring", side_effect=[ValueError("Key missing"), ["a" * 40]]), patch("rpm_packages.native_command") as native:
                prepare_installation_keyring(source, [], directory)
                native.assert_called_once_with(["/usr/bin/rpmkeys", "--import", str(directory.path / source["key_filename"])])
            recorded = json.loads(directory.read("installation-keyring.json"))
            self.assertTrue(recorded["imported_verified_distribution_key"])
            self.assertEqual(source["key_sha256"], recorded["key_sha256"])
        with tempfile.TemporaryDirectory() as name, TrustedDirectory(name, private=True) as directory:
            with patch("rpm_packages.verify_installation_keyring", return_value=["a" * 40]), patch("rpm_packages.native_command") as native:
                prepare_installation_keyring(source, [], directory)
                native.assert_not_called()
            self.assertFalse(json.loads(directory.read("installation-keyring.json"))["imported_verified_distribution_key"])

    def test_primary_key_inventory_excludes_subkey_fingerprints(self):
        output = "pub:::::::::\nfpr:::::::::AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA:\nsub:::::::::\nfpr:::::::::BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB:"
        self.assertEqual({"a" * 40}, primary_fingerprints(output))


if __name__ == "__main__":
    unittest.main()
