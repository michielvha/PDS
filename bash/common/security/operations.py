"""Versioned PDS security operation results for the local Unix entry points."""

import argparse
import json
import os
import platform
import re
import subprocess
import sys

import mscp_provider
from pathlib import Path

from artifacts import OperationBusy
from host_identity import application_host_id
from host_store import host_store_paths
from profile_discovery import DATA, UnsupportedHost, UnsupportedProvider, discover_profiles, local_host, read_json, runtime_revision, validate_host
from reports import REPORT_NAME, InvalidPolicy, compare, load
from profile_materialization import materialized_path, select_profile
from unix_assessment import audit as assess
from unix_setup import setup as prepare, tool_directory
from unix_remediation import plan as make_plan, apply as apply_plan, rollback as restore_plan
from transactions import Conflict, RecoveryRequired, TransactionFailed, UnknownTransaction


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
    profile = None
    try:
        if options.profile:
            host, profile = select_profile(options.profile, "setup")
        else:
            host = selected_host(options.policy, "setup")
    except (UnsupportedHost, UnsupportedProvider):
        return result("setup", "unsupported", "The selected built-in profile is not qualified for this host.")
    except (OSError, KeyError, TypeError, ValueError):
        return result("setup", "invalid", "The custom security policy or native target is invalid.")
    try:
        data = prepare(options.policy, host, options.offline, profile=profile)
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


def execute_audit(options):
    if options.target_user and platform.system() != "Darwin":
        return result("audit", "unsupported", "The selected target-principal scope requires its qualified native adapter.")
    profile = None
    try:
        host_id = options.host_id or ("pds-" + application_host_id())
        if options.profile:
            host, profile = select_profile(options.profile, host_id)
        else:
            host = selected_host(options.policy, host_id)
        if options.exceptions:
            read_json(options.exceptions)
        if options.target_user:
            mscp_provider.principal_scope(options.target_user)
    except (UnsupportedHost, UnsupportedProvider):
        return result("audit", "unsupported", "The selected built-in profile is not qualified for this host.")
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return result("audit", "invalid", "The policy or local host identity is invalid or incompatible.")
    try:
        tools = tool_directory()
        paths = host_store_paths()
        policy_path = materialized_path(host, profile, tools) if profile is not None else options.policy
        report_path = assess(policy_path, options.exceptions or DATA / "empty-exceptions.json", host["role"], host_id,
                             options.output, paths["lock"], tools, revision=runtime_revision(), lynis_directory=tools,
                             openscap_directory=tools / "scap-content", binding_directory=paths["transactions"] if os.geteuid() == 0 else None,
                             require_native_selection=profile is not None, target_user=options.target_user)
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


def execute_remediation(options):
    operation = options.operation
    if operation == "plan" and (Path(options.report).name != REPORT_NAME or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", Path(options.output).name)):
        return result(operation, "invalid", "A completed report and safe new plan filename are required.")
    if operation == "apply" and not re.fullmatch(r"[a-f0-9]{64}", options.approve):
        return result(operation, "invalid", "An exact SHA-256 plan approval digest is required.")
    if operation == "rollback" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}", options.transaction):
        return result(operation, "invalid", "A valid local transaction identity is required.")
    try:
        if operation == "plan":
            data = make_plan(options.report, options.output)
            return result(operation, "success", "The exact local plan was registered for review.", data, artifact=Path(options.output).name)
        transaction = apply_plan(options.plan, options.approve) if operation == "apply" else restore_plan(options.transaction)
        return result(operation, "success", "The local transaction outcome was independently verified.",
                      {"transaction_id": transaction["transaction_id"], "state": transaction["state"]})
    except OperationBusy:
        return result(operation, "busy", "Another security operation holds the host lock.")
    except RecoveryRequired as error:
        transaction_id = options.transaction if operation == "rollback" else error.transaction_id
        data = {"transaction_id": transaction_id} if transaction_id else None
        return result(operation, "recovery_required", "The retained transaction requires administrative recovery.", data)
    except Conflict:
        return result(operation, "conflict", "The approved local host, plan, policy or native resource state changed.")
    except KeyboardInterrupt as error:
        transaction_id = options.transaction if operation == "rollback" else getattr(error, "transaction_id", None)
        data = {"transaction_id": transaction_id} if transaction_id else None
        return result(operation, "interrupted", "The local security operation was interrupted.", data)
    except TransactionFailed as error:
        data = {"transaction_id": error.transaction_id, "state": "rolled_back"} if error.transaction_id else None
        return result(operation, "engine_error", "The local transaction failed and its recorded changes were restored.", data)
    except UnknownTransaction:
        return result(operation, "invalid", "The requested local transaction does not exist.")
    except (PermissionError, InvalidPolicy):
        return result(operation, "invalid", "The operation requires verified elevated scope and an applicable current policy.")
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return result(operation, "engine_error", "The local security operation could not be completed.")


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
    plan_parser = operations.add_parser("plan", help="Prepare a locally bound typed remediation plan")
    plan_parser.add_argument("--report", required=True)
    plan_parser.add_argument("--output", required=True)
    apply_parser = operations.add_parser("apply", help="Apply the exact approved local plan")
    apply_parser.add_argument("--plan", required=True)
    apply_parser.add_argument("--approve", required=True)
    rollback_parser = operations.add_parser("rollback", help="Restore transaction-owned native settings")
    rollback_parser.add_argument("--transaction", required=True)
    for operation in (plan_parser, apply_parser, rollback_parser):
        operation.add_argument("--json", action="store_true")
    try:
        options = parser.parse_args(arguments)
        if options.operation == "profiles":
            operation_result = profiles()
        elif options.operation == "setup":
            operation_result = execute_setup(options)
        elif options.operation == "audit":
            operation_result = execute_audit(options)
        elif options.operation == "diff":
            operation_result = diff(options.before, options.after)
        else:
            operation_result = execute_remediation(options)
    except ValueError:
        operation = next((argument for argument in arguments if argument != "--json"), None)
        if operation not in ("profiles", "setup", "audit", "plan", "apply", "rollback", "diff"):
            parser.print_usage(sys.stderr)
            return 2
        operation_result = result(operation, "invalid", "Invalid arguments for the requested security operation.")
    print(json.dumps(operation_result, ensure_ascii=True))
    return operation_result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
