"""Exercise approved typed Unix transactions against disposable fixture resources."""

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path


SECURITY = Path(__file__).resolve().parents[2] / "bash/common/security"
ASLR = "linux:sysctl:kernel.randomize_va_space"
HARDLINKS = "linux:sysctl:fs.protected_hardlinks"
DIGEST = "a" * 64


class FixtureAdapter:
    def __init__(self):
        self.state = {ASLR: {"present": True, "value": 0}, HARDLINKS: {"present": False, "value": None}}
        self.writes = []
        self.on_apply = None
        self.fail_restore = False

    def validate(self, action):
        if action["resource"] not in self.state or type(action["desired"]) is not int or action["desired"] not in (1, 2):
            raise ValueError("Unsupported typed fixture resource")

    def read(self, action):
        return copy.deepcopy(self.state[action["resource"]])

    def satisfied(self, action, snapshot):
        return snapshot["present"] and snapshot["value"] == action["desired"]

    def written(self, action, transaction_id):
        return {"present": True, "value": action["desired"], "metadata": {"transaction": transaction_id}}

    def apply(self, action, transaction_id):
        self.writes.append(("apply", action["resource"]))
        self.state[action["resource"]] = self.written(action, transaction_id)
        if self.on_apply:
            self.on_apply(action)

    def recognize_interrupted(self, action, transaction_id, observed):
        return observed == self.written(action, transaction_id)

    def restore(self, action, transaction_id, before, expected):
        if self.fail_restore:
            raise OSError("deliberately interrupted fixture restoration")
        self.writes.append(("restore", action["resource"]))
        if self.read(action) != expected:
            raise ValueError("Fixture resource changed")
        self.state[action["resource"]] = copy.deepcopy(before)


class TransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SECURITY))
        cls.addClassCleanup(sys.path.remove, str(SECURITY))
        import transactions
        cls.transactions = transactions

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state_directory = self.root / "state"
        self.state_directory.mkdir(mode=0o700)
        self.lock_path = self.root / "host.lock"
        self.lock_path.write_bytes(b"")
        self.lock_path.chmod(0o600)
        self.adapter = FixtureAdapter()
        self.context = {"host_binding": DIGEST, "scope": {"kind": "machine", "principal": None, "privilege": "elevated"},
                        "policy": {"id": "fixture", "revision": "1", "digest": DIGEST}, "report_id": "audit-1", "report_digest": DIGEST,
                        "tools": [{"id": "pds", "version": "1", "content_digest": DIGEST}]}
        self.store = self.transactions.TransactionStore(self.state_directory, self.lock_path, lambda: copy.deepcopy(self.context),
                                                        lambda action: self.adapter, owner_uid=os.geteuid())

    def action(self, resource, desired, owner=None):
        return {"id": "action-aslr" if resource == ASLR else "action-hardlinks", "controls": ["linux.aslr" if resource == ASLR else "linux.protected-hardlinks"],
                "resource": resource, "before": copy.deepcopy(self.adapter.state[resource]), "desired": desired, "previous_owner": owner,
                "privilege": "elevated", "side_effects": [], "recovery": "exact fixture snapshot", "verification": "independent fixture read"}

    def plan(self, plan_id, actions=None):
        return {**copy.deepcopy(self.context), "schema_version": 1, "plan_id": plan_id, "created_at": "2026-12-19T10:00:00Z",
                "actions": actions if actions is not None else [self.action(ASLR, 2), self.action(HARDLINKS, 1)]}

    def ledger(self):
        with self.store.locked() as (_, ledger):
            return copy.deepcopy(ledger.data)

    def test_digest_preconditions_idempotence_and_exact_rollback(self):
        before = copy.deepcopy(self.adapter.state)
        plan = self.plan("plan-1")
        digest = self.store.register_plan(plan)
        self.assertEqual([], self.adapter.writes)
        with self.assertRaises(self.transactions.Conflict):
            self.store.apply("plan-1", "b" * 64)
        self.assertEqual([], self.adapter.writes)
        transaction = self.store.apply("plan-1", digest)
        self.assertEqual("verified", transaction["state"])
        self.assertEqual({ASLR: transaction["transaction_id"], HARDLINKS: transaction["transaction_id"]}, self.ledger()["owners"])
        self.assertEqual(transaction, self.store.apply("plan-1", digest))
        self.assertEqual([("apply", ASLR), ("apply", HARDLINKS)], self.adapter.writes)
        rolled_back = self.store.rollback(transaction["transaction_id"])
        self.assertEqual("rolled_back", rolled_back["state"])
        self.assertEqual(before, self.adapter.state)
        self.assertEqual([("apply", ASLR), ("apply", HARDLINKS), ("restore", HARDLINKS), ("restore", ASLR)], self.adapter.writes)
        self.assertEqual(rolled_back, self.store.rollback(transaction["transaction_id"]))
        self.assertEqual({}, self.ledger()["owners"])

    def test_stale_plan_and_context_changes_are_refused_before_any_mutation(self):
        plan = self.plan("plan-1")
        digest = self.store.register_plan(plan)
        self.adapter.state[ASLR] = {"present": True, "value": 1}
        with self.assertRaises(self.transactions.Conflict):
            self.store.apply("plan-1", digest)
        self.assertEqual([], self.adapter.writes)
        self.adapter.state[ASLR] = copy.deepcopy(plan["actions"][0]["before"])
        self.context["policy"]["revision"] = "2"
        with self.assertRaises(self.transactions.Conflict):
            self.store.apply("plan-1", digest)
        self.assertEqual([], self.adapter.writes)

    def test_later_owner_prevents_older_rollback_even_with_identical_values(self):
        first_digest = self.store.register_plan(self.plan("first", [self.action(ASLR, 2)]))
        first = self.store.apply("first", first_digest)
        second_digest = self.store.register_plan(self.plan("second", [self.action(ASLR, 2, first["transaction_id"])]))
        second = self.store.apply("second", second_digest)
        self.assertEqual([("apply", ASLR)], self.adapter.writes)
        self.assertEqual(second["transaction_id"], self.ledger()["owners"][ASLR])
        with self.assertRaises(self.transactions.Conflict):
            self.store.rollback(first["transaction_id"])
        self.assertEqual("verified", self.ledger()["transactions"][first["transaction_id"]]["state"])
        self.store.rollback(second["transaction_id"])
        self.assertEqual(first["transaction_id"], self.ledger()["owners"][ASLR])
        self.store.rollback(first["transaction_id"])
        self.assertEqual({"present": True, "value": 0}, self.adapter.state[ASLR])

    def test_partial_action_failure_restores_owned_changes_in_reverse_order(self):
        original = copy.deepcopy(self.adapter.state)
        digest = self.store.register_plan(self.plan("plan-1"))
        def partial_failure(action):
            if action["resource"] == HARDLINKS:
                raise OSError("deliberate failure after writing the second fixture resource")
        self.adapter.on_apply = partial_failure
        with self.assertRaises(self.transactions.TransactionFailed):
            self.store.apply("plan-1", digest)
        self.assertEqual(original, self.adapter.state)
        self.assertEqual([("apply", ASLR), ("apply", HARDLINKS), ("restore", HARDLINKS), ("restore", ASLR)], self.adapter.writes)
        self.assertEqual({}, self.ledger()["owners"])

    def test_interrupted_transaction_reconciles_verified_owned_state_before_retry(self):
        original = copy.deepcopy(self.adapter.state)
        digest = self.store.register_plan(self.plan("plan-1"))
        def interrupt(_):
            raise KeyboardInterrupt()
        self.adapter.on_apply = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.store.apply("plan-1", digest)
        transaction = next(iter(self.ledger()["transactions"].values()))
        self.assertEqual("applying", transaction["journal"][0]["state"])
        self.adapter.on_apply = None
        with self.assertRaises(self.transactions.TransactionFailed):
            self.store.apply("plan-1", digest)
        self.assertEqual(original, self.adapter.state)
        self.assertEqual({}, self.ledger()["owners"])

    def test_failed_apply_restores_with_native_binding_when_policy_context_changed(self):
        original = copy.deepcopy(self.adapter.state)
        self.store.recovery_context = lambda: {key: copy.deepcopy(self.context[key]) for key in ("host_binding", "scope")}
        digest = self.store.register_plan(self.plan("plan-1"))
        self.adapter.on_apply = lambda _: self.context["policy"].__setitem__("revision", "changed")
        with self.assertRaises(self.transactions.TransactionFailed):
            self.store.apply("plan-1", digest)
        self.assertEqual(original, self.adapter.state)
        self.assertEqual({}, self.ledger()["owners"])

    def test_external_change_between_actions_is_preserved(self):
        digest = self.store.register_plan(self.plan("plan-1"))
        external = {"present": True, "value": 0, "metadata": {"external": True}}
        self.adapter.on_apply = lambda action: self.adapter.state.__setitem__(HARDLINKS, external)
        with self.assertRaises(self.transactions.TransactionFailed):
            self.store.apply("plan-1", digest)
        self.assertEqual({"present": True, "value": 0}, self.adapter.state[ASLR])
        self.assertEqual(external, self.adapter.state[HARDLINKS])
        self.assertEqual([("apply", ASLR), ("restore", ASLR)], self.adapter.writes)

    def test_rollback_failure_remains_recoverable_without_overwriting_external_edits(self):
        digest = self.store.register_plan(self.plan("plan-1", [self.action(ASLR, 2)]))
        transaction = self.store.apply("plan-1", digest)
        transaction_id = transaction["transaction_id"]
        self.adapter.fail_restore = True
        with self.assertRaises(self.transactions.RecoveryRequired):
            self.store.rollback(transaction_id)
        self.assertEqual("recovery_required", self.ledger()["transactions"][transaction_id]["state"])
        self.adapter.fail_restore = False
        self.adapter.state[ASLR] = {"present": True, "value": 1}
        with self.assertRaises(self.transactions.RecoveryRequired):
            self.store.rollback(transaction_id)
        self.assertEqual({"present": True, "value": 1}, self.adapter.state[ASLR])
        self.adapter.state[ASLR] = copy.deepcopy(transaction["journal"][0]["after"])
        self.assertEqual("rolled_back", self.store.rollback(transaction_id)["state"])
        self.assertEqual({"present": True, "value": 0}, self.adapter.state[ASLR])

    def test_invalid_ledger_refuses_mutation(self):
        digest = self.store.register_plan(self.plan("plan-1", [self.action(ASLR, 2)]))
        transaction = self.store.apply("plan-1", digest)
        transaction_id = transaction["transaction_id"]
        with self.store.locked() as (_, ledger):
            ledger.transactions[transaction_id]["journal"][0]["state"] = "invalid"
            ledger.save()
        writes = copy.deepcopy(self.adapter.writes)
        with self.assertRaises(ValueError):
            self.store.rollback(transaction_id)
        self.assertEqual(writes, self.adapter.writes)


if __name__ == "__main__":
    unittest.main()
