"""Verify native macOS time-control transaction boundaries using disposable resources."""

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"
DIGEST = "a" * 64


class MacosTimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import macos_time_actions
        import transactions
        cls.actions = macos_time_actions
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

        class FixtureBackend:
            def __init__(self):
                self.state = {"present": True, "value": False, "metadata": {"server": "Network Time Server: fixture.invalid", "enrollment": "not_registered", "forced": False}}
                self.writes = []

            def read(self):
                return copy.deepcopy(self.state)

            def set_enabled(self, value):
                self.writes.append(value)
                self.state["value"] = value

        self.backend = FixtureBackend()

    def store(self, adapter):
        return self.transactions.TransactionStore(self.state, self.lock, lambda: copy.deepcopy(self.context), lambda _: adapter, owner_uid=os.geteuid())

    def register(self, store, adapter, plan_id="time-control"):
        with store.locked() as (_, ledger):
            action = adapter.plan_action(ledger.owners.get(self.actions.RESOURCE))
        return store.register_plan({**copy.deepcopy(self.context), "schema_version": 1, "plan_id": plan_id, "created_at": "2026-12-19T10:00:00Z", "actions": [action]}), action

    def test_exact_time_toggle_and_server_restoration(self):
        adapter = self.actions.MacosNetworkTimeAction(self.backend)
        store = self.store(adapter)
        approved, action = self.register(store, adapter)
        transaction = store.apply("time-control", approved)
        self.assertEqual("verified", transaction["state"])
        self.assertEqual([True], self.backend.writes)
        self.assertTrue(adapter.satisfied(action, self.backend.read()))
        self.assertEqual("rolled_back", store.rollback(transaction["transaction_id"])["state"])
        self.assertEqual(action["before"], self.backend.read())
        self.assertEqual([True, False], self.backend.writes)

    def test_managed_or_unknown_ownership_refuses_remediation(self):
        adapter = self.actions.MacosNetworkTimeAction(self.backend)
        store = self.store(adapter)
        self.backend.state["metadata"]["enrollment"] = "registered"
        with self.assertRaises(self.transactions.Conflict):
            self.register(store, adapter)
        self.backend.state["metadata"]["enrollment"] = "not_registered"
        self.backend.state["metadata"]["forced"] = None
        with self.assertRaises(self.transactions.Conflict):
            self.register(store, adapter)
        self.assertEqual([], self.backend.writes)

    def test_time_server_change_preserves_external_state(self):
        adapter = self.actions.MacosNetworkTimeAction(self.backend)
        store = self.store(adapter)
        approved, action = self.register(store, adapter)
        transaction = store.apply("time-control", approved)
        self.backend.state["metadata"]["server"] = "Network Time Server: external.invalid"
        with self.assertRaises(self.transactions.RecoveryRequired):
            store.rollback(transaction["transaction_id"])
        self.assertEqual("Network Time Server: external.invalid", self.backend.read()["metadata"]["server"])
        self.assertTrue(self.backend.read()["value"])
        self.assertEqual([True], self.backend.writes)

    def test_interrupted_toggle_remains_unresolved_without_verified_readback(self):
        adapter = self.actions.MacosNetworkTimeAction(self.backend)
        store = self.store(adapter)
        approved, action = self.register(store, adapter)
        set_enabled = self.backend.set_enabled

        def interrupted(value):
            set_enabled(value)
            raise KeyboardInterrupt()

        self.backend.set_enabled = interrupted
        with self.assertRaises(KeyboardInterrupt):
            store.apply("time-control", approved)
        self.backend.set_enabled = set_enabled
        with self.assertRaises(self.transactions.RecoveryRequired):
            store.apply("time-control", approved)
        with store.locked() as (_, ledger):
            transaction = next(iter(ledger.transactions.values()))
            self.assertEqual("recovery_required", transaction["state"])
        self.assertTrue(self.backend.read()["value"])
        self.assertEqual(action["before"]["metadata"], self.backend.read()["metadata"])
        self.assertEqual([True], self.backend.writes)

    @unittest.skipUnless(os.environ.get("PDS_SECURITY_NATIVE_MACOS_TIME") == "1", "requires an elevated disposable Mac")
    def test_disposable_native_time_toggle_and_exact_restoration(self):
        backend = self.actions.MacosNetworkTimeBackend()
        adapter = self.actions.MacosNetworkTimeAction(backend)
        store = self.store(adapter)
        original = backend.read()
        if original["metadata"]["enrollment"] != "not_registered" or original["metadata"]["forced"] is not False:
            with self.assertRaises(self.transactions.Conflict):
                self.register(store, adapter)
            self.assertEqual(original, backend.read())
            self.skipTest("Disposable native device policy ownership remains unqualified")
        try:
            # This deliberate mismatch is confined to the hosted disposable VM.
            # Its exact original state is independently restored in finally.
            if original["value"]:
                backend.set_enabled(False)
            approved, action = self.register(store, adapter)
            self.assertFalse(action["before"]["value"])
            transaction = store.apply("time-control", approved)
            try:
                self.assertEqual("verified", transaction["state"])
                self.assertTrue(backend.read()["value"])
                self.assertEqual(original["metadata"], backend.read()["metadata"])
            finally:
                self.assertEqual("rolled_back", store.rollback(transaction["transaction_id"])["state"])
            self.assertEqual(action["before"], backend.read())
        finally:
            current = backend.read()
            if current["metadata"] == original["metadata"] and current["value"] != original["value"]:
                backend.set_enabled(original["value"])
            self.assertEqual(original, backend.read())


if __name__ == "__main__":
    unittest.main()
