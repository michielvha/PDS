"""Prove kernel-control persistence across a deliberate, isolated CI guest reboot."""

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bash/common/security"))

from artifacts import TrustedDirectory
from host_identity import current_host_binding
from host_store import provision_host_store
from sysctl_actions import SysctlAction
from transactions import TransactionStore, canonical, now


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def require_disposable_guest():
    if (os.geteuid() != 0 or os.environ.get("PDS_SECURITY_DISPOSABLE_GUEST") != "1"
            or not Path("/run/pds-security-ci/disposable").is_file()
            or subprocess.check_output(["/usr/bin/systemd-detect-virt", "--vm"], text=True).strip() not in ("kvm", "qemu")):
        raise RuntimeError("The deliberate reboot fixture requires the isolated CI guest")


def exercise(directory):
    paths = provision_host_store()
    adapter = SysctlAction("linux.aslr")
    source_digest = hashlib.sha256((ROOT / "bash/common/security/data/controls.json").read_bytes()).hexdigest()
    context = {"host_binding": current_host_binding(paths["transactions"]),
               "scope": {"kind": "machine", "principal": None, "privilege": "elevated"},
               "policy": {"id": "reboot-fixture", "revision": "1", "digest": source_digest},
               "report_id": "native-reboot-fixture", "report_digest": source_digest,
               "tools": [{"id": "pds", "version": "1", "content_digest": source_digest}]}
    store = TransactionStore(paths["transactions"], paths["lock"], lambda: context, lambda action: adapter)
    record = "reboot-fixture.json"
    try:
        prepared = json.loads(directory.read(record, max_bytes=65536))
    except FileNotFoundError:
        original = adapter.read({})
        if original["metadata"]["file"] is not None:
            raise RuntimeError("The native guest already has PDS-owned ASLR configuration")
        try:
            adapter.backend.write_runtime(adapter.control, 1)
            fixture = adapter.plan_action(None)
            plan = {**context, "schema_version": 1, "plan_id": "native-reboot-fixture", "created_at": now(), "actions": [fixture]}
            digest = store.register_plan(plan)
            transaction = store.apply(plan["plan_id"], digest)
            if transaction["state"] != "verified" or adapter.read(fixture)["value"] != adapter.desired:
                raise RuntimeError("The initial approved kernel setting was not independently verified")
            directory.write_new(record, canonical({"boot_id": boot_id(), "original": original, "fixture": fixture,
                                                  "transaction_id": transaction["transaction_id"], "host_binding": context["host_binding"]}))
        except BaseException:
            # This is an owned, network-isolated guest that will be discarded.
            # Preserve the journal and restore the initial runtime if appropriate.
            if adapter.read({})["metadata"] == original["metadata"]:
                adapter.backend.write_runtime(adapter.control, original["value"])
            raise
        print("PDS_NATIVE_CI: applied and independently verified before reboot", flush=True)
        return "reboot"

    if prepared["boot_id"] == boot_id() or prepared["host_binding"] != context["host_binding"]:
        raise RuntimeError("Distinct native boot and same private host binding were not established")
    fixture = prepared["fixture"]
    if not adapter.satisfied(fixture, adapter.read(fixture)):
        raise RuntimeError("The exact approved persistent setting did not survive reboot")
    if store.rollback(prepared["transaction_id"])["state"] != "rolled_back" or adapter.read(fixture) != fixture["before"]:
        raise RuntimeError("The recorded native action did not restore its exact prior state")
    adapter.backend.write_runtime(adapter.control, prepared["original"]["value"])
    if adapter.read({}) != prepared["original"]:
        raise RuntimeError("The disposable guest's original runtime and persistent state were not restored")
    print("PDS_NATIVE_CI: observed a distinct boot, persistent readback, rollback and original-state restoration", flush=True)
    return "complete"


def main():
    require_disposable_guest()
    path = Path("/var/lib/pds-security-ci")
    path.mkdir(mode=0o700, exist_ok=True)
    with TrustedDirectory(path, owner_uid=0, private=True) as directory:
        result = exercise(directory)
        try:
            root_mode = directory.read("root-mode", max_bytes=16)
        except FileNotFoundError:
            root_mode = None
        try:
            machine_id_mode = directory.read("machine-id-mode", max_bytes=16)
        except FileNotFoundError:
            machine_id_mode = None
    if result == "reboot":
        # The guest is provisioned once. Stop the disposable guest so the
        # hosted runner can independently boot the same disk again without
        # running cloud-init a second time on its intentionally disconnected NIC.
        Path("/etc/cloud/cloud-init.disabled").touch(mode=0o600, exist_ok=True)
        print("PDS_NATIVE_CI: prepared for independently restarted guest", flush=True)
    else:
        if machine_id_mode is not None:
            machine_id = Path("/etc/machine-id")
            info = os.lstat(machine_id)
            if machine_id_mode != b"664\n" or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o644) or not stat.S_ISREG(info.st_mode):
                raise RuntimeError("The disposable machine identity metadata differs from the recorded fixture")
            os.chmod(machine_id, 0o664)
            if stat.S_IMODE(os.lstat(machine_id).st_mode) != 0o664:
                raise RuntimeError("The original disposable machine identity mode could not be restored")
            print("PDS_NATIVE_CI: restored the disposable machine-id metadata to exact mode 0664", flush=True)
        if root_mode is not None:
            root = Path("/").stat()
            if root_mode != b"775\n" or (root.st_uid, root.st_gid, stat.S_IMODE(root.st_mode)) != (0, 0, 0o755):
                raise RuntimeError("The disposable Fedora root trust anchor does not match the recorded fixture")
            os.chmod("/", 0o775)
            if stat.S_IMODE(Path("/").stat().st_mode) != 0o775:
                raise RuntimeError("The original disposable root path mode could not be restored")
            print("PDS_NATIVE_CI: restored the disposable Fedora root trust anchor to exact mode 0775", flush=True)
        print("PDS_NATIVE_CI: complete", flush=True)
    subprocess.run(["/usr/bin/systemctl", "--no-block", "poweroff"], check=True)


if __name__ == "__main__":
    main()
