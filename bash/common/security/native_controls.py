"""Read independent PDS-owned Linux and Apple effective settings locally."""

import json
import os
import platform
import re
import subprocess
from pathlib import Path

from artifacts import TrustedDirectory


LINUX_SYSCTLS = {
    "linux.aslr": "kernel/randomize_va_space",
    "linux.protected-hardlinks": "fs/protected_hardlinks",
    "linux.protected-symlinks": "fs/protected_symlinks",
}
FIREWALL_TOOL = "/usr/libexec/ApplicationFirewall/socketfilterfw"
TIME_TOOL = "/usr/sbin/systemsetup"


def catalogue():
    with TrustedDirectory(Path(__file__).absolute().parent / "data") as directory:
        value = json.loads(directory.read("controls.json"))
    if value["schema_version"] != 1:
        raise ValueError("Unsupported PDS control catalogue")
    return {entry["id"]: entry for entry in value["controls"]}


def native_command(executable, argument):
    result = subprocess.run([executable, argument], env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                            capture_output=True, text=True, timeout=30, check=False)
    if result.returncode:
        if os.geteuid() != 0 and executable == TIME_TOOL:
            raise PermissionError("Native time setting cannot be read with current permissions")
        raise ValueError("Native setting query failed")
    return result.stdout.strip()


def observe(control, reader):
    """Keep individual read errors distinct from known failed values."""
    expected = control["expected"]
    try:
        observed = reader()
        if type(observed) is not type(expected):
            raise ValueError("Native setting returned an unexpected value type")
        assessment = "pass" if observed == expected else "fail"
        native = {"value": observed}
    except (PermissionError, FileNotFoundError) as error:
        observed, assessment = None, "not_checked"
        native = {"error": type(error).__name__}
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        observed, assessment = None, "error"
        native = {"error": type(error).__name__}
    check = {"id": control["id"], "assessment": assessment, "remediation": "manual",
             "expected": expected, "observed": observed, "evidence": None}
    return check, native


def read_linux_sysctl(relative):
    if relative not in LINUX_SYSCTLS.values():
        raise ValueError("Unrecognized typed Linux control")
    value = (Path("/proc/sys") / relative).read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError("Invalid native sysctl scalar")
    return int(value)


def linux_evidence(controls):
    checks, native = [], {}
    for control_id, path in LINUX_SYSCTLS.items():
        check, state = observe(controls[control_id], lambda: read_linux_sysctl(path))
        checks.append(check)
        native[control_id] = state
    return {"checks": checks, "native": native}


def firewall_enabled():
    text = native_command(FIREWALL_TOOL, "--getglobalstate")
    if text == "Firewall is disabled. (State = 0)":
        return False
    if re.fullmatch(r"Firewall is enabled\. \(State = [12]\)", text):
        return True
    raise ValueError("Unrecognized native firewall state")


def firewall_stealth():
    text = native_command(FIREWALL_TOOL, "--getstealthmode")
    if text in ("Firewall stealth mode is on", "Stealth mode enabled", "Stealth Mode is enabled"):
        return True
    if text in ("Firewall stealth mode is off", "Stealth mode disabled", "Stealth Mode is disabled"):
        return False
    raise ValueError("Unrecognized native firewall stealth state")


def network_time():
    text = native_command(TIME_TOOL, "-getusingnetworktime")
    if text == "Network Time: On":
        return True
    if text == "Network Time: Off":
        return False
    raise ValueError("Unrecognized native network-time state")


def macos_evidence(controls):
    checks, native = [], {}
    for control_id, reader in (("macos.firewall-enabled", firewall_enabled), ("macos.firewall-stealth", firewall_stealth),
                               ("macos.network-time", network_time)):
        check, state = observe(controls[control_id], reader)
        checks.append(check)
        native[control_id] = state
    firewall, stealth, _ = checks
    if firewall["observed"] is False and stealth["observed"] is not None:
        stealth["assessment"] = "not_applicable"
        stealth["remediation"] = "not_applicable"
    elif firewall["observed"] is None and stealth["observed"] is not None:
        stealth["assessment"] = "not_checked"
    return {"checks": checks, "native": native}


def collect():
    controls = catalogue()
    system = platform.system()
    if system == "Linux":
        return linux_evidence(controls)
    if system == "Darwin":
        return macos_evidence(controls)
    raise ValueError("Unsupported native Unix control target")
