"""Versioned PDS security operation results for the local Unix entry points."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from artifacts import OperationBusy, TrustedDirectory
from host_identity import application_host_id
from host_store import host_store_paths
from profile_discovery import DATA, UnsupportedHost, UnsupportedProvider, discover_profiles, local_host, read_json, validate_host
from reports import REPORT_NAME, InvalidPolicy, compare, load
from unix_assessment import audit as assess
from unix_setup import setup as prepare, tool_directory


OUTCOMES = {"success": 0, "unsatisfied": 1, "invalid": 2, "unsupported": 2,
            "engine_error": 3, "integrity_error": 3, "busy": 4, "interrupted": 4,
            "recovery_required": 4, "conflict": 4}


def result(operation, status, message, data=None, artifact=None):
    value = {"schema_version": 1, "operation": operation, "status": status,
             "exit_code": OUTCOMES[status], "artifact": artifact, "message": message}
    if data is not None:
        value["data"] = data
    return value


def profiles():
    try:
        host = validate_host(local_host("workstation", "local"))
    except (OSError, KeyError, ValueError):
        return result("profiles", "unsupported", "The local release or architecture could not be established.")
    try:
        candidates = discover_profiles(host)
    except UnsupportedHost:
        return result("profiles", "unsupported", "The local release or architecture has no matching policy candidates.")
    except (OSError, KeyError, TypeError, ValueError):
        return result("profiles", "integrity_error", "The trusted security support and source data could not be validated.")
    return result("profiles", "success", "Local profile candidates and their qualification requirements.", {"profiles": candidates})


def diff(before, after):
    if Path(before).name != REPORT_NAME or Path(after).name != REPORT_NAME:
        return result("diff", "invalid", "Both inputs must identify completed assessment.json reports.")
    try:
        tools = tool_directory()
        if not tools.is_dir():
            return result("diff", "engine_error", "The verified JSON tool directory must be provisioned before comparison.")
        comparison = compare(before, after, tools)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return result("diff", "integrity_error", "The saved evidence or verified comparison tool could not be validated.")
    return result("diff", "success", "Saved assessments verified and compared.", comparison)


def selected_host(policy_path, host_id):
    policy = read_json(policy_path)
    if not isinstance(policy, dict) or not isinstance(policy.get("target"), dict):
        raise ValueError("The policy must declare a target role")
    target = policy["target"]
    host = validate_host(local_host(target.get("role"), host_id))
    if target != {key: value for key, value in host.items() if key != "id"}:
        raise ValueError("The policy target differs from the native host")
    return host


def execute_setup(options):
    if not options.policy:
        return result("setup", "unsupported", "The selected built-in profile requires its qualified native policy inventory.")
    try:
        host = selected_host(options.policy, "setup")
    except (OSError, KeyError, TypeError, ValueError):
        return result("setup", "invalid", "The custom security policy or native target is invalid.")
    try:
        data = prepare(options.policy, host, options.offline)
        return result("setup", "success", "The selected custom policy dependencies were verified.", data)
    except InvalidPolicy:
        return result("setup", "invalid", "The custom security policy is invalid or incompatible.")
    except (UnsupportedHost, UnsupportedProvider):
        return result("setup", "unsupported", "The selected native provider is unsupported or incompatible.")
    except OperationBusy:
        return result("setup", "busy", "Another security operation holds the host lock.")
    except KeyboardInterrupt:
        return result("setup", "interrupted", "Dependency setup was interrupted.")
    except (KeyError, TypeError):
        return result("setup", "invalid", "The custom security policy is invalid.")
    except (OSError, ValueError, subprocess.SubprocessError):
        return result("setup", "engine_error", "The verified dependency setup could not be completed.")


def runtime_revision():
    digest = hashlib.sha256()
    for directory_path in (DATA.parent, DATA):
        with TrustedDirectory(directory_path) as directory:
            for name in sorted(os.listdir(directory.fd)):
                if directory_path == DATA or name.endswith((".py", ".sh")):
                    raw = directory.read(name, max_bytes=8 * 1024 * 1024)
                    digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(raw).digest())
    return "sha256-" + digest.hexdigest()


def execute_audit(options):
    if not options.policy or options.target_user:
        return result("audit", "unsupported", "The selected built-in policy or target-principal scope requires its qualified native adapter.")
    try:
        host_id = options.host_id or ("pds-" + application_host_id())
        host = selected_host(options.policy, host_id)
        if options.exceptions:
            read_json(options.exceptions)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return result("audit", "invalid", "The policy or local host identity is invalid or incompatible.")
    try:
        tools = tool_directory()
        paths = host_store_paths()
        report_path = assess(options.policy, options.exceptions or DATA / "empty-exceptions.json", host["role"], host_id,
                             options.output, paths["lock"], tools, revision=runtime_revision(), lynis_directory=tools,
                             openscap_directory=tools / "scap-content", binding_directory=paths["transactions"] if os.geteuid() == 0 else None)
        report = load(report_path, tools)
        status = {"satisfied": "success", "unsatisfied": "unsatisfied", "incomplete": "engine_error"}[report["policy_outcome"]]
        artifact = f"{report_path.parent.name}/{report_path.name}"
        return result("audit", status, "The local assessment evidence was sealed and verified.",
                      {"policy_outcome": report["policy_outcome"], "run_id": report["run_id"]}, artifact=artifact)
    except InvalidPolicy:
        return result("audit", "invalid", "The policy or exceptions are invalid or incompatible.")
    except (UnsupportedHost, UnsupportedProvider):
        return result("audit", "unsupported", "The requested native assessment provider is unavailable.")
    except OperationBusy:
        return result("audit", "busy", "Another security operation holds the host lock.")
    except KeyboardInterrupt:
        return result("audit", "interrupted", "The assessment was interrupted.")
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return result("audit", "engine_error", "The local assessment or evidence verification could not be completed.")


class OperationParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = OperationParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit a versioned JSON result")
    operations = parser.add_subparsers(dest="operation", required=True)
    discover = operations.add_parser("profiles", help="Discover local policy candidates")
    discover.add_argument("--json", action="store_true")
    compare_parser = operations.add_parser("diff", help="Verify and compare saved assessment evidence")
    compare_parser.add_argument("--json", action="store_true")
    compare_parser.add_argument("--before", required=True)
    compare_parser.add_argument("--after", required=True)
    setup_parser = operations.add_parser("setup", help="Explicitly verify local policy dependencies")
    audit_parser = operations.add_parser("audit", help="Collect local policy assessment evidence")
    for operation in (setup_parser, audit_parser):
        operation.add_argument("--json", action="store_true")
        selection = operation.add_mutually_exclusive_group(required=True)
        selection.add_argument("--profile")
        selection.add_argument("--policy")
    setup_parser.add_argument("--offline")
    audit_parser.add_argument("--output", required=True)
    audit_parser.add_argument("--exceptions")
    audit_parser.add_argument("--host-id")
    audit_parser.add_argument("--target-user")
    try:
        options = parser.parse_args(arguments)
        if options.operation == "profiles":
            operation_result = profiles()
        elif options.operation == "setup":
            operation_result = execute_setup(options)
        elif options.operation == "audit":
            operation_result = execute_audit(options)
        else:
            operation_result = diff(options.before, options.after)
    except ValueError:
        operation = next((argument for argument in arguments if argument != "--json"), None)
        if operation not in ("profiles", "setup", "audit", "diff"):
            parser.print_usage(sys.stderr)
            return 2
        operation_result = result(operation, "invalid", "Invalid arguments for the requested security operation.")
    print(json.dumps(operation_result, ensure_ascii=True))
    return operation_result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
