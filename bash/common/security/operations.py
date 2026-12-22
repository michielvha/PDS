"""Versioned PDS security operation results for the local Unix entry points."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from host_store import host_store_paths
from profile_discovery import UnsupportedHost, discover_profiles, local_host, validate_host
from reports import REPORT_NAME, compare


OUTCOMES = {"success": 0, "unsatisfied": 1, "invalid": 2, "unsupported": 2,
            "engine_error": 3, "integrity_error": 3, "busy": 4, "interrupted": 4,
            "recovery_required": 4, "conflict": 4}


def result(operation, status, message, data=None):
    value = {"schema_version": 1, "operation": operation, "status": status,
             "exit_code": OUTCOMES[status], "artifact": None, "message": message}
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
    tool_directory = os.environ.get("PDS_SECURITY_TOOL_DIRECTORY")
    if tool_directory is None and os.geteuid() == 0:
        tool_directory = host_store_paths()["tools"]
    if not tool_directory:
        return result("diff", "engine_error", "The verified JSON tool directory must be provisioned before comparison.")
    try:
        comparison = compare(before, after, tool_directory)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return result("diff", "integrity_error", "The saved evidence or verified comparison tool could not be validated.")
    return result("diff", "success", "Saved assessments verified and compared.", comparison)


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
    try:
        options = parser.parse_args(arguments)
        operation_result = profiles() if options.operation == "profiles" else diff(options.before, options.after)
    except ValueError:
        operation = next((argument for argument in arguments if argument != "--json"), None)
        if operation not in ("profiles", "diff"):
            parser.print_usage(sys.stderr)
            return 2
        operation_result = result(operation, "invalid", "Invalid arguments for the requested security operation.")
    print(json.dumps(operation_result, ensure_ascii=True))
    return operation_result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
