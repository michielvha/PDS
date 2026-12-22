"""Private Unix transaction journal and approved typed-action coordination.

Adapters are supplied by PDS implementation code. Plan fields never supply
commands or executable callbacks. The journal and ownership index are replaced
atomically together while the host operation lock is held.
"""

import copy
import hashlib
import hmac
import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from artifacts import OperationLock, TrustedDirectory


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}")
DIGEST = re.compile(r"[a-f0-9]{64}")
CONTEXT_FIELDS = ("host_binding", "scope", "policy", "report_id", "report_digest", "tools")
UNRESOLVED = {"prepared", "applying", "recovery_required"}
OWNING_STATES = {"applying", "verified", "recovery_required"}
TRANSACTION_STATES = UNRESOLVED | {"verified", "rolled_back"}
JOURNAL_STATES = OWNING_STATES | {"prepared", "rolled_back"}
MAX_LEDGER_BYTES = 64 * 1024 * 1024


class Conflict(ValueError):
    """The approved plan or recorded resource state no longer matches."""


class RecoveryRequired(RuntimeError):
    """The recorded transaction must be reconciled before further changes."""

    def __init__(self, message, transaction_id=None):
        super().__init__(message)
        self.transaction_id = transaction_id


class TransactionFailed(RuntimeError):
    """An action failed and recorded changes were restored."""

    def __init__(self, message, transaction_id=None):
        super().__init__(message)
        self.transaction_id = transaction_id


class UnknownTransaction(ValueError):
    """The requested transaction does not exist in the private local ledger."""


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def equal(first, second):
    return canonical(first) == canonical(second)


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def require_id(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("Invalid PDS security record identity")
    return value


def require_snapshot(snapshot):
    if (not isinstance(snapshot, dict) or set(snapshot) - {"present", "value", "metadata"}
            or type(snapshot.get("present")) is not bool or "value" not in snapshot
            or (not snapshot["present"] and snapshot["value"] is not None)
            or ("metadata" in snapshot and not isinstance(snapshot["metadata"], dict))):
        raise ValueError("Invalid native action snapshot")
    canonical(snapshot)
    return snapshot


class Ledger:
    """One atomic document contains the latest resource owner and every journal."""

    filename = "transaction-ledger.json"

    def __init__(self, directory):
        self.directory = directory
        try:
            self.raw = directory.read(self.filename, max_bytes=MAX_LEDGER_BYTES)
        except FileNotFoundError:
            self.raw = None
            self.data = {"schema_version": 1, "owners": {}, "transactions": {}}
        else:
            self.data = json.loads(self.raw)
        if (set(self.data) != {"schema_version", "owners", "transactions"} or self.data["schema_version"] != 1
                or not isinstance(self.data["owners"], dict) or not isinstance(self.data["transactions"], dict)):
            raise ValueError("Invalid administrative transaction ledger")
        self.owners = self.data["owners"]
        self.transactions = self.data["transactions"]
        for transaction_id, transaction in self.transactions.items():
            if (not isinstance(transaction, dict) or transaction.get("transaction_id") != transaction_id
                    or transaction.get("state") not in TRANSACTION_STATES or not isinstance(transaction.get("journal"), list)
                    or any(not isinstance(entry, dict) or entry.get("state") not in JOURNAL_STATES for entry in transaction["journal"])):
                raise ValueError("Invalid administrative transaction record")
        for resource, transaction_id in self.owners.items():
            owner = self.transactions.get(transaction_id)
            if owner is None or owner["state"] == "rolled_back" or not any(
                entry["resource"] == resource and entry["state"] in OWNING_STATES for entry in owner["journal"]
            ):
                raise ValueError("Invalid administrative resource ownership record")

    def save(self):
        content = canonical(self.data)
        if len(content) > MAX_LEDGER_BYTES:
            raise RecoveryRequired("Administrative transaction ledger size limit reached")
        if self.raw is None:
            self.directory.write_new(self.filename, content)
        else:
            self.directory.replace(self.filename, self.raw, content)
        self.raw = content

    def update(self, transaction, state=None):
        if state is not None:
            transaction["state"] = state
        transaction["updated_at"] = now()
        self.save()

    def release_owner(self, transaction, entry):
        if self.owners.get(entry["resource"]) != transaction["transaction_id"]:
            raise Conflict("The recorded transaction no longer owns this resource")
        if entry["previous_owner"] is None:
            del self.owners[entry["resource"]]
        else:
            self.owners[entry["resource"]] = entry["previous_owner"]


class TransactionStore:
    """Register and execute plans through a fixed native adapter registry.

    ``context`` obtains current locally verified host, policy, scope and tool
    bindings. ``adapter_for`` resolves an action against PDS-owned typed actions.
    Both are internal implementation dependencies, never values read from plans.
    """

    def __init__(self, state_directory, lock_path, context, adapter_for, *, owner_uid=0, recovery_context=None):
        self.state_directory = state_directory
        self.lock_path = lock_path
        self.context = context
        self.recovery_context = recovery_context if recovery_context is not None else context
        self.adapter_for = adapter_for
        self.owner_uid = owner_uid

    @contextmanager
    def locked(self):
        with OperationLock(self.lock_path, owner_uid=self.owner_uid), TrustedDirectory(
            self.state_directory, private=True, owner_uid=self.owner_uid
        ) as directory:
            yield directory, Ledger(directory)

    def validate_plan(self, plan):
        expected = {*CONTEXT_FIELDS, "schema_version", "plan_id", "created_at", "actions"}
        if not isinstance(plan, dict) or set(plan) != expected or plan["schema_version"] != 1:
            raise ValueError("Invalid approved plan format")
        require_id(plan["plan_id"])
        if any(not isinstance(plan[field], str) or not DIGEST.fullmatch(plan[field]) for field in ("host_binding", "report_digest")):
            raise ValueError("Invalid approved plan identity")
        if not isinstance(plan["scope"], dict) or plan["scope"].get("privilege") != "elevated":
            raise ValueError("Approved mutation requires an elevated recorded scope")
        if not isinstance(plan["actions"], list):
            raise ValueError("Invalid approved action list")
        seen_ids, seen_resources = set(), set()
        for action in plan["actions"]:
            fields = {"id", "controls", "resource", "before", "desired", "previous_owner", "privilege", "side_effects", "recovery", "verification"}
            if not isinstance(action, dict) or set(action) != fields or action["privilege"] != "elevated":
                raise ValueError("Invalid typed approved action")
            require_id(action["id"])
            if not isinstance(action["resource"], str) or not action["resource"] or action["id"] in seen_ids or action["resource"] in seen_resources:
                raise ValueError("Duplicate or invalid approved action resource")
            seen_ids.add(action["id"])
            seen_resources.add(action["resource"])
            require_snapshot(action["before"])
            if action["previous_owner"] is not None:
                require_id(action["previous_owner"])
            if (not isinstance(action["controls"], list) or not action["controls"]
                    or not all(isinstance(control, str) and IDENTIFIER.fullmatch(control) for control in action["controls"])
                    or len(set(action["controls"])) != len(action["controls"])):
                raise ValueError("Invalid typed control identity list")
            self.adapter_for(action).validate(action)

    def check_context(self, plan, *, restore=False):
        current = self.recovery_context() if restore else self.context()
        fields = ("host_binding", "scope") if restore else CONTEXT_FIELDS
        if any(field not in current or not equal(current[field], plan[field]) for field in fields):
            raise Conflict("The host, principal or approved plan binding changed")

    def check_preconditions(self, plan, ledger):
        self.check_context(plan)
        for action in plan["actions"]:
            self.check_action(action, ledger)

    def check_action(self, action, ledger):
        if ledger.owners.get(action["resource"]) != action["previous_owner"]:
            raise Conflict("The approved resource owner changed")
        adapter = self.adapter_for(action)
        if not equal(require_snapshot(adapter.read(action)), action["before"]):
            raise Conflict("The approved native action precondition changed")

    def register_plan_locked(self, directory, ledger, plan):
        """Record a prepared plan while the caller already holds the host lock."""
        self.validate_plan(plan)
        unresolved = next((record for record in ledger.transactions.values() if record["state"] in UNRESOLVED), None)
        if unresolved is not None:
            raise RecoveryRequired("An earlier transaction remains unresolved", unresolved["transaction_id"])
        self.check_preconditions(plan, ledger)
        raw = canonical(plan)
        if len(raw) > MAX_LEDGER_BYTES:
            raise ValueError("Approved plan exceeds the administrative record limit")
        name = f"plan-{plan['plan_id']}.json"
        try:
            existing = directory.read(name, max_bytes=MAX_LEDGER_BYTES)
        except FileNotFoundError:
            directory.write_new(name, raw)
        else:
            if existing != raw:
                raise Conflict("A different plan already has this identity")
        return hashlib.sha256(raw).hexdigest()

    def register_plan(self, plan):
        """Persist the PDS-generated plan after verifying its current bindings."""
        with self.locked() as (directory, ledger):
            return self.register_plan_locked(directory, ledger, plan)

    def read_plan(self, directory, plan_id, approved_digest):
        require_id(plan_id)
        if not isinstance(approved_digest, str) or not DIGEST.fullmatch(approved_digest):
            raise ValueError("An exact approved plan digest is required")
        raw = directory.read(f"plan-{plan_id}.json", max_bytes=MAX_LEDGER_BYTES)
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), approved_digest):
            raise Conflict("The approved digest does not match the registered plan")
        plan = json.loads(raw)
        self.validate_plan(plan)
        if plan["plan_id"] != plan_id:
            raise Conflict("The registered plan identity changed")
        return plan

    def apply(self, plan_id, approved_digest):
        with self.locked() as (directory, ledger):
            plan = self.read_plan(directory, plan_id, approved_digest)
            self.check_context(plan)
            prior = next((record for record in ledger.transactions.values() if record["plan_id"] == plan_id), None)
            if prior is not None:
                self.validate_transaction(prior, plan, approved_digest)
                if prior["state"] == "verified":
                    for action, entry in zip(plan["actions"], prior["journal"]):
                        if ledger.owners.get(entry["resource"]) != prior["transaction_id"] or not equal(self.adapter_for(action).read(action), entry["after"]):
                            raise Conflict("The verified transaction state changed")
                    return copy.deepcopy(prior)
                if prior["state"] in UNRESOLVED:
                    try:
                        self.restore_transaction(ledger, prior, plan)
                    except RecoveryRequired as recovery:
                        recovery.transaction_id = prior["transaction_id"]
                        raise
                    raise TransactionFailed("The interrupted transaction was restored; a fresh plan is required", prior["transaction_id"])
                raise Conflict("This plan already has a finished unsuccessful transaction")
            unresolved = next((record for record in ledger.transactions.values() if record["state"] in UNRESOLVED), None)
            if unresolved is not None:
                raise RecoveryRequired("An earlier transaction remains unresolved", unresolved["transaction_id"])
            self.check_preconditions(plan, ledger)
            transaction_id = "tx-" + uuid.uuid4().hex
            transaction = {"schema_version": 1, "transaction_id": transaction_id, "plan_id": plan_id, "plan_digest": approved_digest,
                           "host_binding": plan["host_binding"], "scope": plan["scope"], "state": "prepared", "started_at": now(), "updated_at": now(),
                           "journal": [{"action_id": action["id"], "resource": action["resource"], "state": "prepared", "before": action["before"],
                                        "after": None, "previous_owner": action["previous_owner"], "verification": "Prepared before mutation"}
                                       for action in plan["actions"]]}
            ledger.transactions[transaction_id] = transaction
            ledger.update(transaction)
            try:
                for action, entry in zip(plan["actions"], transaction["journal"]):
                    self.check_context(plan)
                    self.check_action(action, ledger)
                    adapter = self.adapter_for(action)
                    entry["state"] = "applying"
                    ledger.owners[action["resource"]] = transaction_id
                    ledger.update(transaction, "applying")
                    if not adapter.satisfied(action, action["before"]):
                        adapter.apply(action, transaction_id)
                    after = require_snapshot(adapter.read(action))
                    if not adapter.satisfied(action, after):
                        raise Conflict("Independent native verification failed")
                    entry.update(state="verified", after=after, verification="Independent native state verified")
                    ledger.update(transaction)
            except KeyboardInterrupt as interruption:
                interruption.transaction_id = transaction_id
                raise
            except Exception as failure:
                try:
                    self.restore_transaction(ledger, transaction, plan)
                except RecoveryRequired as recovery:
                    recovery.transaction_id = transaction_id
                    raise
                raise TransactionFailed(f"Transaction {transaction_id} was restored after an action failure", transaction_id) from failure
            ledger.update(transaction, "verified")
            return copy.deepcopy(transaction)

    def validate_transaction(self, transaction, plan, digest):
        if (transaction["schema_version"] != 1 or transaction["plan_id"] != plan["plan_id"] or transaction["plan_digest"] != digest
                or transaction["host_binding"] != plan["host_binding"] or not equal(transaction["scope"], plan["scope"])
                or len(transaction["journal"]) != len(plan["actions"])):
            raise RecoveryRequired("The transaction journal does not match the registered plan")
        for action, entry in zip(plan["actions"], transaction["journal"]):
            if (entry["action_id"] != action["id"] or entry["resource"] != action["resource"]
                    or entry["previous_owner"] != action["previous_owner"] or not equal(entry["before"], action["before"])):
                raise RecoveryRequired("The transaction action does not match the registered plan")
            if entry["state"] not in JOURNAL_STATES or (entry["state"] == "verified" and entry["after"] is None):
                raise RecoveryRequired("Invalid transaction action state")
            if entry["after"] is not None:
                require_snapshot(entry["after"])
        if transaction["state"] == "verified" and any(entry["state"] != "verified" for entry in transaction["journal"]):
            raise RecoveryRequired("A verified transaction contains an unfinished action")
        if transaction["state"] == "rolled_back" and any(entry["state"] in OWNING_STATES for entry in transaction["journal"]):
            raise RecoveryRequired("A rolled-back transaction contains an owned action")

    def restore_transaction(self, ledger, transaction, plan):
        self.check_context(plan, restore=True)
        transaction_id = transaction["transaction_id"]
        pending = [(action, entry) for action, entry in zip(plan["actions"], transaction["journal"]) if entry["state"] in OWNING_STATES]
        # A later owner makes the older rollback invalid even when the effective
        # value is identical. Check every resource before any restoration.
        if any(ledger.owners.get(entry["resource"]) != transaction_id for _, entry in pending):
            raise Conflict("A later transaction owns an affected resource")
        restore_from = {}
        for action, entry in pending:
            adapter = self.adapter_for(action)
            observed = require_snapshot(adapter.read(action))
            interrupted = entry["state"] in {"applying", "recovery_required"}
            if equal(observed, entry["before"]) and interrupted:
                restore_from[entry["action_id"]] = observed
            elif entry["after"] is not None and equal(observed, entry["after"]):
                restore_from[entry["action_id"]] = observed
            elif interrupted and adapter.recognize_interrupted(action, transaction_id, observed):
                restore_from[entry["action_id"]] = observed
            else:
                entry.update(state="recovery_required", verification="The current native state could not be attributed to this transaction")
                ledger.update(transaction, "recovery_required")
                raise RecoveryRequired("Current resource state is ambiguous; external changes were preserved")
        ledger.update(transaction, "recovery_required")
        for action, entry in reversed(pending):
            adapter = self.adapter_for(action)
            expected = restore_from[entry["action_id"]]
            self.check_context(plan, restore=True)
            entry.update(after=expected, state="recovery_required", verification="Restoration prepared")
            ledger.update(transaction)
            if ledger.owners.get(entry["resource"]) != transaction_id or not equal(adapter.read(action), expected):
                raise RecoveryRequired("Resource changed before restoration")
            if not equal(expected, entry["before"]):
                try:
                    adapter.restore(action, transaction_id, entry["before"], expected)
                except Exception as error:
                    raise RecoveryRequired("Native restoration failed; the journal remains recoverable") from error
            if not equal(require_snapshot(adapter.read(action)), entry["before"]):
                raise RecoveryRequired("Independent restoration verification failed")
            entry.update(state="rolled_back", verification="Original native state restored and verified")
            ledger.release_owner(transaction, entry)
            ledger.update(transaction)
        ledger.update(transaction, "rolled_back")

    def rollback(self, transaction_id):
        require_id(transaction_id)
        with self.locked() as (directory, ledger):
            transaction = ledger.transactions.get(transaction_id)
            if transaction is None:
                raise UnknownTransaction("Unknown transaction identity")
            plan = self.read_plan(directory, transaction["plan_id"], transaction["plan_digest"])
            self.validate_transaction(transaction, plan, transaction["plan_digest"])
            self.check_context(plan, restore=True)
            if transaction["state"] != "rolled_back":
                self.restore_transaction(ledger, transaction, plan)
            return copy.deepcopy(transaction)
