"""Verify host coordination and retained recovery state on disposable paths."""

import os
import platform
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"


class HostStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import artifacts
        import host_store
        cls.artifacts = artifacts
        cls.store = host_store

    def setUp(self):
        location = ("/private/tmp" if platform.system() == "Darwin" else "/tmp") if os.geteuid() == 0 else None
        temporary = tempfile.TemporaryDirectory(dir=location)
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        self.uid = os.geteuid()

    def provision(self):
        return self.store.provision_host_store(self.parent, owner_uid=self.uid)

    def test_explicit_provision_preserves_existing_transaction_and_tool_state(self):
        paths = self.provision()
        self.assertEqual(0o755, stat.S_IMODE(paths["root"].stat().st_mode))
        self.assertEqual(0o644, stat.S_IMODE(paths["lock"].stat().st_mode))
        for name in ("tools", "transactions"):
            self.assertEqual(0o700, stat.S_IMODE(paths[name].stat().st_mode))
        inode = paths["lock"].stat().st_ino
        with self.artifacts.TrustedDirectory(paths["transactions"], private=True, owner_uid=self.uid) as transactions:
            transactions.write_new("journal.json", b"recovery evidence")
        self.assertEqual(paths, self.provision())
        self.assertEqual(inode, paths["lock"].stat().st_ino)
        self.assertEqual(b"recovery evidence", (paths["transactions"] / "journal.json").read_bytes())

    def test_existing_lock_contends_with_store_setup(self):
        paths = self.provision()
        with self.artifacts.OperationLock(paths["lock"], owner_uid=self.uid):
            with self.assertRaises(self.artifacts.OperationBusy):
                self.provision()
        self.assertEqual(paths, self.provision())

    def test_existing_unexpected_permissions_are_refused_and_preserved(self):
        paths = self.provision()
        paths["lock"].chmod(0o600)
        with self.assertRaises(self.artifacts.UnsafePath):
            self.provision()
        self.assertEqual(0o600, stat.S_IMODE(paths["lock"].stat().st_mode))
        paths["lock"].chmod(0o644)
        paths["transactions"].chmod(0o755)
        with self.assertRaises(self.artifacts.UnsafePath):
            self.provision()
        self.assertEqual(0o755, stat.S_IMODE(paths["transactions"].stat().st_mode))

    def test_symlink_store_refused_without_writing_target(self):
        target = self.parent / "unrelated"
        target.mkdir(mode=0o700)
        paths = self.store.host_store_paths(self.parent)
        paths["root"].symlink_to(target, target_is_directory=True)
        with self.assertRaises((OSError, self.artifacts.UnsafePath)):
            self.provision()
        self.assertEqual([], list(target.iterdir()))

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_STORE_USER") and os.geteuid() == 0, "requires a disposable elevated Unix runner")
    def test_native_unprivileged_audit_lock_and_private_admin_store(self):
        account = pwd.getpwnam(os.environ["PDS_SECURITY_NATIVE_STORE_USER"])
        self.assertNotEqual(0, account.pw_uid)
        self.parent.chmod(0o755)
        source = self.parent / "artifacts.py"
        shutil.copyfile(SECURITY / "artifacts.py", source)
        source.chmod(0o644)
        paths = self.provision()
        fixture = """
import os, sys
sys.path.insert(0, sys.argv[1])
from artifacts import OperationBusy, OperationLock
assert not os.access(sys.argv[3], os.R_OK)
try:
    with OperationLock(sys.argv[2], owner_uid=0):
        pass
except OperationBusy:
    sys.exit(4)
"""

        def attempt():
            return subprocess.run([sys.executable, "-I", "-B", "-c", fixture, str(self.parent), str(paths["lock"]), str(paths["transactions"])],
                                  user=account.pw_uid, group=account.pw_gid, extra_groups=[], cwd=self.parent,
                                  capture_output=True, timeout=30, check=False)

        accessible = attempt()
        self.assertEqual(0, accessible.returncode, accessible.stderr)
        with self.artifacts.OperationLock(paths["lock"], owner_uid=0):
            contended = attempt()
            self.assertEqual(4, contended.returncode, contended.stderr)

    def test_provision_supports_restrictive_umask(self):
        initial = os.umask(0o077)
        try:
            paths = self.provision()
            self.assertEqual(0o755, stat.S_IMODE(paths["root"].stat().st_mode))
            self.assertEqual(0o644, stat.S_IMODE(paths["lock"].stat().st_mode))
        finally:
            os.umask(initial)


if __name__ == "__main__":
    unittest.main()
