"""Read independent PDS-owned Linux and Apple effective settings locally."""

import json
import hashlib
import ipaddress
import os
import platform
import pwd
import re
import subprocess
from pathlib import Path
from dataclasses import dataclass

from artifacts import TrustedDirectory


LINUX_SYSCTLS = {
    "linux.aslr": "kernel/randomize_va_space",
    "linux.protected-hardlinks": "fs/protected_hardlinks",
    "linux.protected-symlinks": "fs/protected_symlinks",
}
SSH_SETTINGS = {
    "linux.ssh-password-auth": "passwordauthentication",
    "linux.ssh-interactive-auth": "kbdinteractiveauthentication",
    "linux.ssh-public-key-auth": "pubkeyauthentication",
    "linux.ssh-root-login": "permitrootlogin",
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


@dataclass(frozen=True)
class SshConnectionScope:
    """An explicit local configuration-evaluation context, with no network I/O."""

    username: str
    client_address: str
    client_hostname: str
    local_address: str
    local_port: int

    def argument(self):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", self.username):
            raise ValueError("Invalid SSH target principal")
        if pwd.getpwnam(self.username).pw_name != self.username:
            raise ValueError("Ambiguous SSH target principal")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", self.client_hostname) or type(self.local_port) is not int or not 1 <= self.local_port <= 65535:
            raise ValueError("Invalid SSH connection context")
        client = str(ipaddress.ip_address(self.client_address))
        local = str(ipaddress.ip_address(self.local_address))
        return f"user={self.username},host={self.client_hostname},addr={client},laddr={local},lport={self.local_port}"


def read_ssh_effective(scope, config_path=Path("/etc/ssh/sshd_config")):
    """Evaluate the selected configuration and Match context with native sshd."""
    context = scope.argument()
    if os.geteuid() != 0:
        raise PermissionError("Reading effective SSH configuration requires elevation")
    result = subprocess.run(["/usr/sbin/sshd", "-T", "-f", str(config_path), "-C", context],
                            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
                            capture_output=True, text=True, timeout=30, check=False)
    if result.returncode:
        raise ValueError("The native SSH effective configuration query failed")
    return result.stdout, hashlib.sha256(context.encode()).hexdigest()


def ssh_evidence(controls, scope=None, *, config_path=Path("/etc/ssh/sshd_config")):
    values, context_digest, error = {}, None, None
    if scope is not None:
        try:
            raw, context_digest = read_ssh_effective(scope, config_path)
            for line in raw.splitlines():
                key, _, value = line.partition(" ")
                key = key.lower()
                if key in SSH_SETTINGS.values():
                    values.setdefault(key, []).append(value.strip())
        except (PermissionError, FileNotFoundError):
            error = "not_checked"
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            error = "error"
    checks, native = [], {}
    for control_id, key in SSH_SETTINGS.items():
        matches = values.get(key, [])
        expected = controls[control_id]["expected"]
        observed = matches[0] if len(matches) == 1 and re.fullmatch(r"[a-z][a-z-]*", matches[0]) else None
        if scope is None or error == "not_checked":
            assessment = "not_checked"
        elif error == "error" or observed is None:
            assessment = "error"
        else:
            # A configured value is evidence about the evaluated connection
            # context. Activation and recovery must be proved separately.
            assessment = "pass" if observed == expected else "fail"
        checks.append({"id": control_id, "assessment": assessment, "remediation": "manual",
                       "expected": expected, "observed": observed, "evidence": None})
        native[control_id] = {"configured_value": observed, "connection_scope_sha256": context_digest,
                              "activation_verified": False}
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


def collect(ssh_scope=None, *, controls=None):
    if controls is None:
        controls = catalogue()
    system = platform.system()
    if system == "Linux":
        evidence = linux_evidence(controls)
        ssh = ssh_evidence(controls, ssh_scope)
        evidence["checks"].extend(ssh["checks"])
        evidence["native"].update(ssh["native"])
        return evidence
    if system == "Darwin":
        return macos_evidence(controls)
    raise ValueError("Unsupported native Unix control target")
