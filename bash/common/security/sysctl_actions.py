"""Individually approved Linux kernel hardening with owned persistence."""

import fnmatch
import os
import re
import stat
import subprocess
from pathlib import Path

from artifacts import TrustedDirectory
from native_controls import LINUX_SYSCTLS, read_linux_sysctl
from transactions import Conflict, equal, require_id


DESIRED = {"linux.aslr": 2, "linux.protected-hardlinks": 1, "linux.protected-symlinks": 1}
CONFIG_HEADER = re.compile(r"^# (/[^\s]+\.conf)(?: -> .*)?$")
CONFIG_PREFIXES = ("/etc/sysctl.d/", "/run/sysctl.d/", "/usr/local/lib/sysctl.d/", "/usr/lib/sysctl.d/", "/lib/sysctl.d/")
SYSTEMD_SYSCTL = Path("/usr/lib/systemd/systemd-sysctl")


def resource_id(control):
    return "linux:sysctl:" + LINUX_SYSCTLS[control].replace("/", ".")


def filename(control):
    return "99-pds-security-" + control.removeprefix("linux.") + ".conf"


def owned_content(control, transaction_id):
    require_id(transaction_id)
    return f"# PDS security control {control} transaction {transaction_id}\n{LINUX_SYSCTLS[control].replace('/', '.')} = {DESIRED[control]}\n"


def normalized_key(key):
    key = key.strip().removeprefix("-")
    first_dot, first_slash = key.find("."), key.find("/")
    if first_dot >= 0 and (first_slash < 0 or first_dot < first_slash):
        return key.translate(str.maketrans("./", "/."))
    return key.removeprefix("/")


def configuration_records(content, control, *, source="/etc/sysctl.conf"):
    """Keep the exact assignments which could affect this fixed setting."""
    target = LINUX_SYSCTLS[control]
    result = []
    for line in content.splitlines():
        header = CONFIG_HEADER.fullmatch(line)
        if header and header[1].startswith(CONFIG_PREFIXES):
            source = header[1]
        if not line.strip() or line.lstrip().startswith(("#", ";")):
            continue
        key, separator, value = line.partition("=")
        pattern = normalized_key(key)
        if fnmatch.fnmatchcase(target, pattern):
            result.append({"source": source, "key": pattern, "value": value.strip() if separator else None})
    return result


class SysctlBackend:
    """Fixed local OS paths. Only the three catalogue values are writable."""

    def __init__(self):
        self.directory = Path("/etc/sysctl.d")
        self.owner_uid = 0
        self.owner_gid = 0
        if os.geteuid() != 0:
            raise PermissionError("Linux remediation requires elevation")

    def runtime(self, control):
        return read_linux_sysctl(LINUX_SYSCTLS[control])

    def write_runtime(self, control, value):
        if type(value) is not int or value < 0 or value > DESIRED[control]:
            raise ValueError("Invalid typed kernel setting value")
        result = subprocess.run(["/usr/sbin/sysctl", "-w", f"{LINUX_SYSCTLS[control].replace('/', '.')}={value}"],
                                env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                                capture_output=True, timeout=30, check=False)
        if result.returncode:
            raise OSError("Native kernel setting could not be written")

    def configuration(self, control):
        executable = SYSTEMD_SYSCTL.resolve(strict=True)
        with TrustedDirectory(executable.parent, owner_uid=0) as directory:
            descriptor = directory.open_input(executable.name)
            try:
                result = subprocess.run([str(executable), "--cat-config", "--no-pager"],
                                        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "SYSTEMD_COLORS": "0"},
                                        capture_output=True, timeout=30, check=False)
            finally:
                os.close(descriptor)
        if result.returncode:
            raise ValueError("The native persistent kernel configuration cannot be established")
        records = configuration_records(result.stdout.decode("utf-8"), control)
        with TrustedDirectory("/etc", owner_uid=0) as configuration:
            try:
                raw = configuration.read("sysctl.conf", max_bytes=1024 * 1024)
            except FileNotFoundError:
                pass
            else:
                records.extend(configuration_records(raw.decode("utf-8"), control))
        return records

    def read_file(self, control):
        name = filename(control)
        with TrustedDirectory(self.directory, owner_uid=self.owner_uid) as directory:
            try:
                content = directory.read(name, max_bytes=4096).decode("ascii")
            except FileNotFoundError:
                return None
            info = os.stat(name, dir_fd=directory.fd, follow_symlinks=False)
            marker = re.fullmatch(r"# PDS security control ([A-Za-z0-9_.-]+) transaction ([A-Za-z0-9_.:@-]+)\n[^\n]+\n", content)
            if (info.st_uid != self.owner_uid or info.st_gid != self.owner_gid or stat.S_IMODE(info.st_mode) != 0o600
                    or marker is None or marker[1] != control or content != owned_content(control, marker[2])):
                raise Conflict("The persistent control file is not an exact PDS-owned resource")
            return {"content": content, "uid": info.st_uid, "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode)}

    def write_file(self, control, before, content):
        with TrustedDirectory(self.directory, owner_uid=self.owner_uid) as directory:
            if before is None:
                directory.write_new(filename(control), content.encode("ascii"))
            else:
                directory.replace(filename(control), before["content"].encode("ascii"), content.encode("ascii"))

    def restore_file(self, control, before, expected):
        if expected is None:
            raise Conflict("The transaction-owned configuration is missing")
        if before is None:
            with TrustedDirectory(self.directory, owner_uid=self.owner_uid) as directory:
                directory.remove_expected(filename(control), expected["content"].encode("ascii"))
        else:
            self.write_file(control, expected, before["content"])


class SysctlAction:
    def __init__(self, control, backend=None):
        if control not in DESIRED:
            raise ValueError("Unsupported typed Linux kernel control")
        self.control = control
        self.backend = backend if backend is not None else SysctlBackend()
        self.desired = DESIRED[control]
        self.resource = resource_id(control)

    def configuration(self):
        records = self.backend.configuration(self.control)
        path = str(self.backend.directory / filename(self.control))
        owned = [record for record in records if record["source"] == path]
        others = [record for record in records if record["source"] != path]
        visible = owned == [{"source": path, "key": LINUX_SYSCTLS[self.control], "value": str(self.desired)}]
        return others, visible

    def read(self, action):
        runtime = self.backend.runtime(self.control)
        if type(runtime) is not int or not 0 <= runtime <= self.desired:
            raise Conflict("Unexpected native kernel setting cannot be reversibly represented")
        file_state = self.backend.read_file(self.control)
        others, visible = self.configuration()
        return {"present": True, "value": runtime, "metadata": {"file": file_state, "others": others, "visible": visible}}

    def validate(self, action):
        before = action["before"]
        metadata = before.get("metadata", {})
        if (action["resource"] != self.resource or action["controls"] != [self.control]
                or type(action["desired"]) is not int or action["desired"] != self.desired
                or not before.get("present") or type(before["value"]) is not int or not 0 <= before["value"] <= self.desired
                or set(metadata) != {"file", "others", "visible"}):
            raise ValueError("Invalid typed kernel control plan")
        if metadata["file"] is not None and action["previous_owner"] is None:
            raise Conflict("An untracked persistent control file requires administrator review")
        if any(record["value"] != str(self.desired) for record in metadata["others"]):
            raise Conflict("An external persistent policy owns a different kernel setting")

    def satisfied(self, action, snapshot):
        metadata = snapshot["metadata"]
        return (snapshot["value"] == self.desired and metadata["file"] is not None and metadata["visible"]
                and all(record["value"] == str(self.desired) for record in metadata["others"]))

    def apply(self, action, transaction_id):
        before = action["before"]
        if not equal(self.read(action), before):
            raise Conflict("The kernel setting changed just before mutation")
        self.backend.write_file(self.control, before["metadata"]["file"], owned_content(self.control, transaction_id))
        after_file = self.read(action)
        if (not self.recognize_interrupted(action, transaction_id, after_file)
                or after_file["value"] != before["value"] or not after_file["metadata"]["visible"]):
            raise Conflict("Persistent configuration or kernel state changed before activation")
        if before["value"] != self.desired:
            self.backend.write_runtime(self.control, self.desired)

    def recognize_interrupted(self, action, transaction_id, observed):
        metadata = observed["metadata"]
        file_state = metadata["file"]
        return (file_state is not None and file_state["content"] == owned_content(self.control, transaction_id)
                and metadata["others"] == action["before"]["metadata"]["others"]
                and observed["value"] in (action["before"]["value"], self.desired))

    def restore(self, action, transaction_id, before, expected):
        if not equal(self.read(action), expected):
            raise Conflict("The kernel setting changed before restoration")
        if expected["value"] != before["value"]:
            self.backend.write_runtime(self.control, before["value"])
        restored_runtime = self.read(action)
        if (restored_runtime["value"] != before["value"] or restored_runtime["metadata"] != expected["metadata"]):
            raise Conflict("Kernel or persistent configuration changed before file restoration")
        if expected["metadata"]["file"] != before["metadata"]["file"]:
            self.backend.restore_file(self.control, before["metadata"]["file"], expected["metadata"]["file"])

    def plan_action(self, previous_owner):
        action = {"id": self.control, "controls": [self.control], "resource": self.resource, "desired": self.desired,
                  "previous_owner": previous_owner, "privilege": "elevated", "side_effects": ["Change the fixed kernel setting and its PDS-owned persistent configuration"],
                  "recovery": "Restore the recorded runtime value and exact prior persistent file state", "verification": "Independent procfs and native persistent configuration readback"}
        action["before"] = self.read(action)
        self.validate(action)
        return action
