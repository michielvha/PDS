"""Verify fixed Linux controls and transaction-owned persistent restoration."""

import copy
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"
DIGEST = "a" * 64


class SysctlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import sysctl_actions
        import transactions
        cls.actions = sysctl_actions
        cls.transactions = transactions

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.lock = self.root / "host.lock"
        self.lock.touch(mode=0o600)
        self.context = {"host_binding": DIGEST, "scope": {"kind": "machine", "principal": None, "privilege": "elevated"},
                        "policy": {"id": "fixture", "revision": "1", "digest": DIGEST}, "report_id": "audit-fixture", "report_digest": DIGEST,
                        "tools": [{"id": "pds", "version": "1", "content_digest": DIGEST}]}
        actions = self.actions

        class FixtureBackend(actions.SysctlBackend):
            def __init__(self, path):
                self.directory = path
                self.owner_uid, self.owner_gid = os.geteuid(), os.getegid()
                self.values = {control: 0 for control in actions.DESIRED}
                self.others = []
                self.fail_once = False

            def runtime(self, control):
                return self.values[control]

            def write_runtime(self, control, value):
                if self.fail_once:
                    self.fail_once = False
                    raise OSError("deliberate fixture write failure")
                self.values[control] = value

            def configuration(self, control):
                path = self.directory / actions.filename(control)
                active = actions.configuration_records(path.read_text(), control, source=str(path)) if path.exists() else []
                return [*self.others, *active]

        directory = self.root / "config"
        directory.mkdir(mode=0o700)
        self.backend = FixtureBackend(directory)

    def store(self, adapters):
        index = {adapter.resource: adapter for adapter in adapters}
        return self.transactions.TransactionStore(self.state, self.lock, lambda: copy.deepcopy(self.context),
                                                   lambda action: index[action["resource"]], owner_uid=os.geteuid())

    def register(self, store, plan_id, adapters):
        with store.locked() as (_, ledger):
            actions = [adapter.plan_action(ledger.owners.get(adapter.resource)) for adapter in adapters]
        plan = {**copy.deepcopy(self.context), "schema_version": 1, "plan_id": plan_id, "created_at": "2026-12-19T10:00:00Z", "actions": actions}
        return store.register_plan(plan), actions

    def test_exact_persistent_and_runtime_restoration_for_all_typed_controls(self):
        adapters = [self.actions.SysctlAction(control, self.backend) for control in self.actions.DESIRED]
        store = self.store(adapters)
        digest, actions = self.register(store, "all-controls", adapters)
        transaction = store.apply("all-controls", digest)
        self.assertEqual("verified", transaction["state"])
        for adapter, action in zip(adapters, actions):
            self.assertTrue(adapter.satisfied(action, adapter.read(action)))
            path = self.backend.directory / self.actions.filename(adapter.control)
            self.assertEqual(self.actions.owned_content(adapter.control, transaction["transaction_id"]), path.read_text())
        self.assertEqual("rolled_back", store.rollback(transaction["transaction_id"])["state"])
        self.assertEqual({control: 0 for control in self.actions.DESIRED}, self.backend.values)
        self.assertEqual([], list(self.backend.directory.iterdir()))

    def test_external_configuration_and_untracked_files_are_refused(self):
        adapter = self.actions.SysctlAction("linux.aslr", self.backend)
        store = self.store([adapter])
        self.backend.others = [{"source": "external", "key": "kernel/randomize_va_space", "value": "1"}]
        with self.assertRaises(self.transactions.Conflict):
            self.register(store, "conflict", [adapter])
        self.backend.others = []
        path = self.backend.directory / self.actions.filename(adapter.control)
        path.write_text("unrelated fixture content")
        path.chmod(0o600)
        with self.assertRaises(self.transactions.Conflict):
            self.register(store, "unrelated", [adapter])
        self.assertEqual("unrelated fixture content", path.read_text())

    def test_failed_runtime_activation_recovers_the_owned_persistent_file(self):
        adapter = self.actions.SysctlAction("linux.aslr", self.backend)
        store = self.store([adapter])
        digest, _ = self.register(store, "activation-failure", [adapter])
        self.backend.fail_once = True
        with self.assertRaises(self.transactions.TransactionFailed):
            store.apply("activation-failure", digest)
        self.assertEqual(0, self.backend.runtime(adapter.control))
        self.assertFalse((self.backend.directory / self.actions.filename(adapter.control)).exists())
        with store.locked() as (_, ledger):
            self.assertEqual({}, ledger.owners)

    def test_later_transaction_restores_the_exact_prior_owned_file(self):
        adapter = self.actions.SysctlAction("linux.aslr", self.backend)
        store = self.store([adapter])
        digest, _ = self.register(store, "first", [adapter])
        first = store.apply("first", digest)
        path = self.backend.directory / self.actions.filename(adapter.control)
        original = path.read_bytes()
        self.backend.values[adapter.control] = 0
        digest, _ = self.register(store, "second", [adapter])
        second = store.apply("second", digest)
        self.assertNotEqual(original, path.read_bytes())
        self.assertEqual("rolled_back", store.rollback(second["transaction_id"])["state"])
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(0, self.backend.runtime(adapter.control))
        # The older transaction's post-state no longer matches. Preserve the
        # recorded external value and file until the operator reconciles it.
        with self.assertRaises(self.transactions.RecoveryRequired):
            store.rollback(first["transaction_id"])
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(0, self.backend.runtime(adapter.control))

    def test_stale_native_configuration_is_refused_before_any_owned_file(self):
        adapter = self.actions.SysctlAction("linux.aslr", self.backend)
        store = self.store([adapter])
        digest, _ = self.register(store, "stale", [adapter])
        self.backend.others = [{"source": "external", "key": "kernel/randomize_va_space", "value": "2"}]
        with self.assertRaises(self.transactions.Conflict):
            store.apply("stale", digest)
        self.assertEqual(0, self.backend.runtime(adapter.control))
        self.assertFalse((self.backend.directory / self.actions.filename(adapter.control)).exists())

    def test_scoped_persistent_parser_preserves_conflicting_and_glob_assignments(self):
        raw = "# /usr/lib/sysctl.d/50-default.conf\nfs.protected_hardlinks = 1\nfs.protected_symlinks=1\n# /etc/sysctl.d/90-local.conf\nfs/protected_hardlinks=0\nfs.* = 1\n-fs.protected_hardlinks\n"
        records = self.actions.configuration_records(raw, "linux.protected-hardlinks")
        self.assertEqual(["1", "0", "1", None], [record["value"] for record in records])
        self.assertEqual("/etc/sysctl.d/90-local.conf", records[-1]["source"])

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_SYSCTL") == "1", "requires an elevated disposable Linux runner")
    def test_disposable_native_sysctl_persistence_reload_and_exact_restoration(self):
        if os.geteuid() != 0:
            self.fail("The disposable native fixture must be elevated")
        backend = self.actions.SysctlBackend()
        adapters = [self.actions.SysctlAction(control, backend) for control in self.actions.DESIRED]
        store = self.store(adapters)
        for adapter in adapters:
            with self.subTest(control=adapter.control):
                plan_id = "native-" + adapter.control
                digest, actions = self.register(store, plan_id, [adapter])
                before = actions[0]["before"]
                self.assertIsNone(before["metadata"]["file"], "The fixture must not adopt a pre-existing control file")
                transaction = store.apply(plan_id, digest)
                try:
                    self.assertEqual("verified", transaction["state"])
                    key = self.actions.LINUX_SYSCTLS[adapter.control]
                    result = subprocess.run(["/usr/sbin/sysctl", "-n", key.replace("/", ".")], capture_output=True, text=True, check=True)
                    self.assertEqual(str(adapter.desired), result.stdout.strip())
                    # Scope reload to this one typed control through the native boot service executable.
                    subprocess.run([str(self.actions.SYSTEMD_SYSCTL), f"--prefix=/{key}"], capture_output=True, check=True, timeout=30)
                    self.assertTrue(adapter.satisfied(actions[0], adapter.read(actions[0])))
                finally:
                    self.assertEqual("rolled_back", store.rollback(transaction["transaction_id"])["state"])
                self.assertEqual(before, adapter.read(actions[0]))


if __name__ == "__main__":
    unittest.main()
