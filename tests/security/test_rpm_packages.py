"""Exact RPM source identity and native signature parser tests."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bash/common/security"))

from profile_discovery import linux_release
from rpm_packages import checked_bytes, load_pins, primary_fingerprints, verified_signature


class RpmPackageTests(unittest.TestCase):
    def test_el9_python39_read_only_release_fallback(self):
        with patch("profile_discovery.platform", object()), patch("profile_discovery.Path.exists", return_value=True), patch("profile_discovery.Path.read_text", return_value='NAME="Oracle Linux"\nID="ol"\nVERSION_ID="9.8"\n'):
            self.assertEqual({"ID": "ol", "VERSION_ID": "9.8"}, linux_release())

    def test_exact_package_sets_and_unqualified_architecture(self):
        for distribution, release, architecture in (("fedora", "43", "x86_64"), ("ol", "9", "x86_64"), ("ol", "9", "aarch64")):
            source, pins = load_pins(distribution, release, architecture)
            self.assertEqual({"openscap", "openscap-scanner"}, {pin.name for pin in pins})
            self.assertTrue(all(pin.architecture == architecture and pin.url.startswith("https://") for pin in pins))
            self.assertEqual(64, len(source["key_sha256"]))
        with self.assertRaises(ValueError):
            load_pins("fedora", "43", "aarch64")

    def test_invalid_key_or_package_digest_refused(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            checked_bytes(b"incorrect", "a" * 64, 100)
        with self.assertRaisesRegex(ValueError, "size"):
            checked_bytes(b"oversized", "a" * 64, 1)

    def test_rpm4_and_rpm6_signature_formats(self):
        key = "c6e7f081cf80e13146676e88829b606631645531"
        modern = f"Header OpenPGP V4 RSA/SHA256 signature, key fingerprint: {key}: OK\nHeader SHA256 digest: OK\nPayload SHA256 digest: OK"
        legacy = "Header V4 RSA/SHA256 Signature, key ID 31645531: OK\nHeader SHA256 digest: OK\nPayload SHA256 digest: OK"
        self.assertEqual(key, verified_signature(modern, [key]))
        self.assertEqual(key, verified_signature(legacy, [key]))
        with self.assertRaises(ValueError):
            verified_signature(legacy, ["f" * 32 + key[-8:], key])
        with self.assertRaises(ValueError):
            verified_signature(modern.replace(": OK", ": NOKEY", 1), [key])
        with self.assertRaises(ValueError):
            verified_signature(modern + "\nPayload digest: BAD", [key])

    def test_primary_key_inventory_excludes_subkey_fingerprints(self):
        output = "pub:::::::::\nfpr:::::::::AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA:\nsub:::::::::\nfpr:::::::::BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB:"
        self.assertEqual({"a" * 40}, primary_fingerprints(output))


if __name__ == "__main__":
    unittest.main()
