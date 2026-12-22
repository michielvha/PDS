"""Typed Unix actions with actual disposable native control evidence."""

import platform

import macos_time_actions
import sysctl_actions


def available_actions(host):
    if (host["family"] == "linux" and (host["distribution"], host["release"]) in (("ubuntu", "22.04"), ("ubuntu", "24.04"), ("debian", "12"), ("debian", "13"), ("fedora", "43"), ("arch", "rolling"))
            and host["architecture"] == "amd64" and host["role"] in ("workstation", "server")):
        return set(sysctl_actions.DESIRED)
    if (host["family"] == "linux" and host["distribution"] in ("rocky", "ol") and host["release"] == "9"
            and host["architecture"] == "amd64" and host["role"] == "server"):
        return set(sysctl_actions.DESIRED)
    if (host["family"] == "macos" and host["role"] == "workstation"
            and (host["release"], host["architecture"]) in (("26", "arm64"), ("26", "x64"), ("27", "arm64"))):
        return {macos_time_actions.CONTROL}
    return set()


def adapter_for(action):
    control = action["id"]
    if platform.system() == "Linux" and control in sysctl_actions.DESIRED:
        return sysctl_actions.SysctlAction(control)
    if platform.system() == "Darwin" and control == macos_time_actions.CONTROL:
        return macos_time_actions.MacosNetworkTimeAction()
    raise ValueError("The registered typed native action is unavailable on this host")


def resource_for(control):
    if control in sysctl_actions.DESIRED:
        return sysctl_actions.resource_id(control)
    if control == macos_time_actions.CONTROL:
        return macos_time_actions.RESOURCE
    raise ValueError("The native control has no typed resource")
