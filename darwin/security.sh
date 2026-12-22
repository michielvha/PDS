#!/bin/bash
# The macOS checkout entry point uses the common Unix operation contract.
set -euo pipefail

checkout="$(cd "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec /usr/bin/python3 -E -s -B "$checkout/bash/common/security/operations.py" "$@"
