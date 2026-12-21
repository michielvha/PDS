"""Exercise the security artifact boundary without touching host configuration."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


MODULE = Path(__file__).resolve().parents[2] / "bash/common/security/artifacts.py"


class ArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("pds_security_artifacts", MODULE)
        cls.artifacts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.artifacts)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # macOS's standard temporary-directory path may contain a system symlink.
        # Use the canonical directory for authorized test writes; the unsafe-link
        # scenarios below construct their own independent fixtures.
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)

    def test_new_artifacts_do_not_overwrite_existing_files(self):
        with self.artifacts.TrustedDirectory(self.root, private=True) as directory:
            directory.write_new("assessment.json", b"original evidence")
            self.assertEqual(b"original evidence", directory.read("assessment.json"))
            self.assertEqual(0o600, os.stat(self.root / "assessment.json").st_mode & 0o777)
            with self.assertRaises((FileExistsError, self.artifacts.UnsafePath)):
                directory.write_new("assessment.json", b"replacement")
            self.assertEqual(b"original evidence", (self.root / "assessment.json").read_bytes())
            self.assertEqual(["assessment.json"], sorted(item.name for item in self.root.iterdir()))

    def test_isolated_run_is_private_and_never_reused(self):
        with self.artifacts.TrustedDirectory(self.root, private=True) as directory:
            with directory.create_run("run-1") as run:
                run.write_new("evidence.json", b"verified")
            self.assertEqual(0o700, (self.root / "run-1").stat().st_mode & 0o777)
            with self.assertRaises((FileExistsError, self.artifacts.UnsafePath)):
                directory.create_run("run-1")
            self.assertEqual(b"verified", (self.root / "run-1" / "evidence.json").read_bytes())

    def test_unsafe_input_paths_preserve_unrelated_files(self):
        sentinel = self.root / "sentinel"
        sentinel.write_bytes(b"outside")
        sentinel.chmod(0o600)
        (self.root / "linked").symlink_to(sentinel)
        os.link(sentinel, self.root / "hardlinked")
        with self.artifacts.TrustedDirectory(self.root, private=True) as directory:
            for name in ("../sentinel", "linked", "hardlinked"):
                with self.subTest(name=name):
                    with self.assertRaises((OSError, self.artifacts.UnsafePath)):
                        directory.read(name)
                    with self.assertRaises((OSError, self.artifacts.UnsafePath)):
                        directory.write_new(name, b"wrong")
        self.assertEqual(b"outside", sentinel.read_bytes())

    def test_untrusted_or_changed_directory_is_refused(self):
        insecure = self.root / "insecure"
        insecure.mkdir(mode=0o777)
        insecure.chmod(0o777)
        with self.assertRaises(self.artifacts.UnsafePath):
            self.artifacts.TrustedDirectory(insecure, private=True)
        target = self.root / "target"
        target.mkdir(mode=0o700)
        with self.artifacts.TrustedDirectory(target, private=True) as directory:
            target.rename(self.root / "old-target")
            target.mkdir(mode=0o700)
            (target / "sentinel").write_bytes(b"unchanged")
            with self.assertRaises(self.artifacts.UnsafePath):
                directory.write_new("assessment.json", b"evidence")
        self.assertFalse((target / "assessment.json").exists())
        self.assertFalse((self.root / "old-target" / "assessment.json").exists())
        self.assertEqual(b"unchanged", (target / "sentinel").read_bytes())

    def test_locked_state_updates_refuse_stale_replacement(self):
        with self.artifacts.TrustedDirectory(self.root, private=True) as directory:
            directory.write_new("journal.json", b"prepared")
            directory.replace("journal.json", b"prepared", b"applying")
            with self.assertRaises(self.artifacts.UnsafePath):
                directory.replace("journal.json", b"prepared", b"rolled_back")
            self.assertEqual(b"applying", directory.read("journal.json"))

    def test_verified_source_tree_allows_only_the_declared_generated_subdirectory(self):
        bundle = {"directories": {(), ("build",), ("src",)},
                  "files": {("build", ".gitignore"): (b"original", False), ("src", "rule.yaml"): (b"verified", False)}}
        with self.artifacts.stage_verified_tree(bundle, self.root, "source", max_file_bytes=1024) as tree:
            with self.artifacts.TrustedDirectory(tree.path / "build", private=True) as build:
                with build.create_run("baseline") as generated:
                    generated.write_new("result.sh", b"generated output")
                self.artifacts.verify_source_tree(bundle, tree.path, max_file_bytes=1024, generated_paths=(("build", "baseline"),))
                with build.create_run("unexpected"):
                    pass
                with self.assertRaisesRegex(ValueError, "inventory at build"):
                    self.artifacts.verify_source_tree(bundle, tree.path, max_file_bytes=1024, generated_paths=(("build", "baseline"),))
                self.assertEqual(b"original", build.read(".gitignore"))

    def test_lock_contention_returns_busy_and_releases(self):
        lock_path = self.root / "operation.lock"
        lock_path.write_bytes(b"")
        lock_path.chmod(0o644)
        command = [sys.executable, "-B", "-c", "import importlib.util,os,sys; s=importlib.util.spec_from_file_location('a',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m);\ntry:\n with m.OperationLock(sys.argv[2], owner_uid=os.geteuid()): pass\nexcept m.OperationBusy:\n sys.exit(4)", str(MODULE), str(lock_path)]
        if os.geteuid() != 0:
            with self.assertRaises(self.artifacts.UnsafePath):
                with self.artifacts.OperationLock(lock_path):
                    self.fail("Unprivileged fixture lock accepted as administrator-owned")
        with self.artifacts.OperationLock(lock_path, owner_uid=os.geteuid()):
            result = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(4, result.returncode, result.stderr.decode())
        result = subprocess.run(command, capture_output=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr.decode())


if __name__ == "__main__":
    unittest.main()
