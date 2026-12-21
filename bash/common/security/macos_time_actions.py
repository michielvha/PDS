"""Approved reversible macOS network-time control with native ownership evidence."""

import os
import platform
import subprocess

import macos_management
from native_controls import TIME_TOOL, native_command, network_time
from transactions import Conflict, equal


CONTROL = "macos.network-time"
RESOURCE = "macos:network-time:enabled"


class MacosNetworkTimeBackend:
    def __init__(self):
        if platform.system() != "Darwin" or os.geteuid() != 0:
            raise PermissionError("Native macOS network-time changes require elevation")

    def read(self):
        server = native_command(TIME_TOOL, "-getnetworktimeserver")
        if not server.startswith("Network Time Server: ") or not server.removeprefix("Network Time Server: ").strip():
            raise Conflict("The current configured network-time server cannot be independently established")
        enrollment, forced = "unknown", None
        try:
            enrollment = macos_management.enrollment_status()
            forced = macos_management.managed_setting(CONTROL)
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        return {"present": True, "value": network_time(), "metadata": {"server": server, "enrollment": enrollment, "forced": forced}}

    def set_enabled(self, value):
        if type(value) is not bool:
            raise ValueError("The network-time control accepts only a native Boolean value")
        result = subprocess.run([TIME_TOOL, "-setusingnetworktime", "on" if value else "off"],
                                env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                                capture_output=True, timeout=30, check=False)
        if result.returncode:
            raise OSError("Native network-time setting could not be changed")


class MacosNetworkTimeAction:
    def __init__(self, backend=None):
        self.backend = backend if backend is not None else MacosNetworkTimeBackend()

    def read(self, action):
        return self.backend.read()

    def validate(self, action):
        before = action["before"]
        metadata = before.get("metadata", {})
        if (action["resource"] != RESOURCE or action["controls"] != [CONTROL] or action["desired"] is not True
                or before.get("present") is not True or type(before["value"]) is not bool
                or set(metadata) != {"server", "enrollment", "forced"} or not isinstance(metadata["server"], str)
                or not metadata["server"].startswith("Network Time Server: ")
                or not metadata["server"].removeprefix("Network Time Server: ").strip()):
            raise ValueError("Invalid approved macOS network-time action")
        if metadata["enrollment"] != "not_registered" or metadata["forced"] is not False:
            raise Conflict("Device-management ownership of network time is not proven local")

    def satisfied(self, action, snapshot):
        # The time server and current device-management evidence must remain
        # unchanged. Activation must alter only the approved Boolean control.
        return snapshot["present"] and snapshot["value"] is True and equal(snapshot["metadata"], action["before"]["metadata"])

    def apply(self, action, transaction_id):
        if not equal(self.read(action), action["before"]):
            raise Conflict("Native network-time setting changed before activation")
        self.backend.set_enabled(True)

    def recognize_interrupted(self, action, transaction_id, observed):
        # The native Boolean setting has no transaction-specific ownership marker.
        # Preserve any change that was interrupted before verified readback.
        return False

    def restore(self, action, transaction_id, before, expected):
        if not equal(self.read(action), expected):
            raise Conflict("Native network-time state changed before restoration")
        self.backend.set_enabled(before["value"])

    def plan_action(self, previous_owner):
        action = {"id": CONTROL, "controls": [CONTROL], "resource": RESOURCE, "desired": True,
                  "previous_owner": previous_owner, "privilege": "elevated",
                  "side_effects": ["Enable the existing configured network time synchronization service"],
                  "recovery": "Restore the recorded network-time toggle and verify the configured time server",
                  "verification": "Independent native network-time and time-server queries"}
        action["before"] = self.read(action)
        self.validate(action)
        return action
