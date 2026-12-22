#!/bin/bash
# Read-only profile discovery and policy preparation. Loading this file is inert.

# shellcheck disable=SC2296
pds_security_data_dir() {
    local source_file="${BASH_SOURCE[0]:-${ZSH_VERSION:+${(%):-%x}}}"
    printf '%s/data\n' "$(/usr/bin/dirname -- "$source_file")"
}

pds_security_python() {
    if [[ ! -x /usr/bin/python3 ]]; then
        printf 'PDS security requires the operating system Python 3 runtime.\n' >&2
        return 3
    fi
    /usr/bin/python3 -E -s -B "$@"
}

pds_security_stage_jq() {
    local data_dir
    if [[ $# -lt 1 || $# -gt 3 ]]; then
        printf 'Usage: pds_security_stage_jq <private-directory> [--offline <directory>]\n' >&2
        return 2
    fi
    data_dir="$(pds_security_data_dir)" || return 3
    pds_security_python "${data_dir%/data}/dependencies.py" stage-jq "$@"
}

pds_security_jq() {
    local data_dir tool_dir
    data_dir="$(pds_security_data_dir)" || return 3
    tool_dir="${PDS_SECURITY_TOOL_DIRECTORY:-}"
    if [[ -z "$tool_dir" ]]; then
        printf 'PDS security requires the explicitly provisioned JSON tool directory.\n' >&2
        return 3
    fi
    pds_security_python "${data_dir%/data}/dependencies.py" run-jq "$tool_dir" -- "$@"
}

pds_security_host_identity() {
    local role host_id family distribution='' release='' architecture system key value data_dir
    if [[ $# -ne 2 ]]; then
        printf 'Usage: pds_security_host_identity <role> <host-id>\n' >&2
        return 2
    fi
    role="$1"
    host_id="$2"
    system="$(/usr/bin/uname -s)" || return 3
    architecture="$(/usr/bin/uname -m)" || return 3
    case "$system" in
        Linux)
            family=linux
            while IFS='=' read -r key value; do
                value="${value#\"}"
                value="${value%\"}"
                case "$key" in
                    ID) distribution="$value" ;;
                    VERSION_ID) release="$value" ;;
                esac
            done < /etc/os-release
            case "$distribution" in
                arch) release=rolling ;;
                rocky|ol) release="${release%%.*}" ;;
            esac
            [[ "$architecture" != x86_64 ]] || architecture=amd64
            ;;
        Darwin)
            family=macos
            release="$(/usr/bin/sw_vers -productVersion)" || return 3
            release="${release%%.*}"
            [[ "$architecture" != x86_64 ]] || architecture=x64
            ;;
        *) printf 'Unsupported operating system: %s\n' "$system" >&2; return 2 ;;
    esac
    [[ "$architecture" != aarch64 ]] || architecture=arm64
    data_dir="$(pds_security_data_dir)" || return 3
    pds_security_python "${data_dir%/data}/profile_discovery.py" identity "$role" "$host_id" "$family" "$distribution" "$release" "$architecture"
}

pds_security_scope() {
    local target="${1:-}" privilege=unprivileged uid canonical record native_id system hash
    if [[ $# -gt 1 ]]; then
        printf 'Usage: pds_security_scope [target-user]\n' >&2
        return 2
    fi
    if [[ "$(/usr/bin/id -u)" == 0 ]]; then privilege=elevated; fi
    if [[ -z "$target" ]]; then
        printf '{"kind":"machine","principal":null,"privilege":"%s"}\n' "$privilege"
        return
    fi
    if [[ ! "$target" =~ ^[[:alnum:]_][[:alnum:]_.@-]*$ ]]; then
        printf 'Invalid target principal.\n' >&2
        return 2
    fi
    uid="$(/usr/bin/id -u "$target" 2>/dev/null)" || return 2
    canonical="$(/usr/bin/id -un "$target" 2>/dev/null)" || return 2
    if [[ "$privilege" != elevated && "$uid" != "$(/usr/bin/id -u)" ]]; then
        printf 'The target principal is not accessible without elevation.\n' >&2
        return 2
    fi
    system="$(/usr/bin/uname -s)" || return 3
    case "$system" in
        Linux)
            record="$(/usr/bin/getent passwd "$canonical")" || return 2
            [[ "$record" != *$'\n'* && "${record%%:*}" == "$canonical" ]] || return 2
            native_id="$(printf '%s\n' "$record" | /usr/bin/cut -d: -f3)"
            [[ "$native_id" == "$uid" ]] || return 2
            hash="$(printf '%s' "$record" | /usr/bin/sha256sum)" || return 3
            ;;
        Darwin)
            record="$(/usr/bin/dscl /Local/Default -read "/Users/$canonical" GeneratedUID UniqueID 2>/dev/null)" || return 2
            native_id="$(printf '%s\n' "$record" | /usr/bin/awk '$1 == "UniqueID:" {print $2}')"
            [[ "$native_id" == "$uid" && "$record" == *GeneratedUID:* ]] || return 2
            hash="$(printf '%s' "$record" | /usr/bin/shasum -a 256)" || return 3
            ;;
        *) return 2 ;;
    esac
    hash="${hash%% *}"
    [[ "$uid" =~ ^[0-9]+$ && "$hash" =~ ^[a-f0-9]{64}$ ]] || return 2
    printf '{"kind":"user","principal":{"kind":"uid","id":"%s","record":"%s"},"privilege":"%s"}\n' "$uid" "$hash" "$privilege"
}

pds_security_profiles() {
    local data_dir
    if [[ $# -ne 1 || ! -r "$1" ]]; then
        printf 'Usage: pds_security_profiles <host.json>\n' >&2
        return 2
    fi
    data_dir="$(pds_security_data_dir)" || return 3
    pds_security_python "${data_dir%/data}/profile_discovery.py" profiles "$1"
}

pds_security_resolve_policy() {
    local data_dir policy host exception_file today result payload
    if [[ $# -lt 2 || $# -gt 4 ]]; then
        printf 'Usage: pds_security_resolve_policy <policy.json> <host.json> [exceptions.json] [date]\n' >&2
        return 2
    fi
    policy="$1"
    host="$2"
    exception_file="${3:-}"
    today="${4:-$(/usr/bin/date -u +%F)}"
    if [[ ! -r "$policy" || ! -r "$host" ]]; then
        printf 'The policy and host documents must be readable.\n' >&2
        return 2
    fi
    data_dir="$(pds_security_data_dir)" || return 3
    exception_file="${exception_file:-$data_dir/empty-exceptions.json}"
    if [[ ! -r "$exception_file" ]]; then
        printf 'The exception document must be readable.\n' >&2
        return 2
    fi
    payload="$(pds_security_python "${data_dir%/data}/profile_discovery.py" policy-input "$policy" "$host" "$exception_file" "$today")" || return 2
    result=0
    printf '%s\n' "$payload" | pds_security_jq -e -L "$data_dir" -f "$data_dir/resolve-policy.jq" || result=$?
    case "$result" in
        0|3) return "$result" ;;
        *) return 2 ;;
    esac
}

# Public read-only security operations use the same structured result contract.
pds_security() {
    local data_dir
    data_dir="$(pds_security_data_dir)" || return 3
    pds_security_python "${data_dir%/data}/operations.py" "$@"
}
