#!/usr/bin/env bash
# Gate an image on its explicitly selected local PDS policy and required coverage.
set -euo pipefail

if [[ $# -lt 4 || $# -gt 5 || ( "$1" != --profile && "$1" != --policy ) ]]; then
    printf '%s\n' 'Usage: assess-image.sh --profile <id> | --policy <file> <private-report-directory> <host-id> [offline-directory]' >&2
    exit 2
fi

selection=("$1" "$2")
report_directory="$3"
host_id="$4"
setup_arguments=("${selection[@]}")
audit_arguments=("${selection[@]}" --output "$report_directory" --host-id "$host_id")
if [[ $# -eq 5 ]]; then setup_arguments+=(--offline "$5"); fi
if [[ -n "${PDS_SECURITY_TARGET_USER:-}" ]]; then audit_arguments+=(--target-user "$PDS_SECURITY_TARGET_USER"); fi

# Use the checkout's sourceable interface on Linux or Darwin.
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
# shellcheck source=../../bash/common/security/profiles.sh
source "$repo_root/bash/common/security/profiles.sh"
setup_status=0
setup_result="$(pds_security setup "${setup_arguments[@]}" --json)" || setup_status=$?
if [[ "$setup_status" -ne 0 ]]; then
    printf '%s\n' "$setup_result" >&2
    exit "$setup_status"
fi

status=0
audit_result="$(pds_security audit "${audit_arguments[@]}" --json)" || status=$?
printf '%s\n' "$audit_result"
if [[ "$status" -ne 0 ]]; then exit "$status"; fi

# Verify coverage of every selected required rule. A provider may have partial
# coverage for unselected or advisory rules without blocking the image.
printf '%s\n' "$audit_result" | /usr/bin/python3 -E -s -B -c '
import json, pathlib, sys
result = json.load(sys.stdin)
base = pathlib.Path(sys.argv[1]).resolve()
report_path = (base / result["artifact"]).resolve()
if base not in report_path.parents or report_path.name != "assessment.json":
    raise SystemExit(3)
report = json.loads(report_path.read_text(encoding="utf-8"))
required = [rule for rule in report["checks"] if rule["required"] and rule["selected"]]
covered = {provider["id"] for provider in report["providers"] if provider["coverage"] != "unavailable"}
qualified = all(rule["provider"] in covered and (rule["assessment"] in {"pass", "not_applicable"}
                or (rule["assessment"] == "fail" and rule["waiver"] is not None)) for rule in required)
if result["exit_code"] != 0 or report["policy_outcome"] != "satisfied" or not required or not qualified:
    print("Image compliance gate requires a satisfied policy and coverage of each required rule.", file=sys.stderr)
    raise SystemExit(1)
' "$report_directory"
