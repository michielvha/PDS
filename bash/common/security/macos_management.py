"""Read local Apple management signals without requesting enrollment details."""

import os
import re
import subprocess


MANAGED_SETTINGS = {
    "macos.firewall-enabled": ("com.apple.security.firewall", "EnableFirewall"),
    "macos.firewall-stealth": ("com.apple.security.firewall", "EnableStealthMode"),
    "macos.network-time": ("com.apple.timed", "TMAutomaticTimeOnlyEnabled"),
}


def command(arguments):
    result = subprocess.run(arguments, env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                            capture_output=True, text=True, timeout=30, check=False)
    if result.returncode:
        raise ValueError("Native device-management query failed")
    return result.stdout.strip()


def enrollment_status():
    output = command(["/usr/bin/profiles", "status", "-type", "enrollment"])
    states = re.findall(r"^MDM enrollment: (Yes(?: \(User Approved\))?|No)$", output, re.MULTILINE)
    if len(states) != 1:
        return "unknown"
    return "not_registered" if states[0] == "No" else "registered"


def managed_setting(control):
    suite, key = MANAGED_SETTINGS[control]
    script = f"$.NSUserDefaults.alloc.initWithSuiteName('{suite}').objectIsForcedForKey('{key}')"
    result = command(["/usr/bin/osascript", "-l", "JavaScript", "-e", script])
    if result == "true":
        return True
    if result == "false":
        return False
    return None


def collect():
    try:
        enrollment = enrollment_status()
    except (OSError, ValueError, subprocess.SubprocessError):
        enrollment = "unknown"
    settings = {}
    for control in MANAGED_SETTINGS:
        try:
            forced = managed_setting(control)
        except (OSError, ValueError, subprocess.SubprocessError):
            forced = None
        settings[control] = {"forced": forced, "preference_ownership": "externally_managed" if forced is True else "unknown"}
    return {"enrollment": enrollment, "principal_uid": os.geteuid(), "scope": "executing_principal", "settings": settings}
