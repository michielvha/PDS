#!/bin/bash
# Read-only profile discovery and policy preparation. Loading this file is inert.

# shellcheck disable=SC2296
pds_security_data_dir() {
    local source_file="${BASH_SOURCE[0]:-${ZSH_VERSION:+${(%):-%x}}}"
    printf '%s/data\n' "$(dirname -- "$source_file")"
}

pds_security_host_identity() {
    local role host_id family distribution='' release='' architecture system key value data_dir
    if [[ $# -ne 2 ]]; then
        printf 'Usage: pds_security_host_identity <role> <host-id>\n' >&2
        return 2
    fi
    role="$1"
    host_id="$2"
    command -v jq >/dev/null || return 3
    system="$(uname -s)" || return 3
    architecture="$(uname -m)" || return 3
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
    jq -ne -L "$data_dir" --arg host_id "$host_id" --arg family "$family" \
        --arg distribution "$distribution" --arg release "$release" --arg architecture "$architecture" --arg role "$role" \
        'include "support"; {id:$host_id,family:$family,release:$release,architecture:$architecture,role:$role} + (if $family=="linux" then {distribution:$distribution} else {} end) | if valid_host then . else error("Unrecognized host identity") end' || return 2
}

pds_security_scope() {
    local target="${1:-}" privilege=unprivileged uid canonical record native_id system hash
    if [[ $# -gt 1 ]]; then
        printf 'Usage: pds_security_scope [target-user]\n' >&2
        return 2
    fi
    command -v jq >/dev/null || return 3
    if [[ "$(id -u)" == 0 ]]; then privilege=elevated; fi
    if [[ -z "$target" ]]; then
        jq -n --arg privilege "$privilege" '{kind:"machine",principal:null,privilege:$privilege}'
        return
    fi
    if [[ ! "$target" =~ ^[[:alnum:]_][[:alnum:]_.@-]*$ ]]; then
        printf 'Invalid target principal.\n' >&2
        return 2
    fi
    uid="$(id -u "$target" 2>/dev/null)" || return 2
    canonical="$(id -un "$target" 2>/dev/null)" || return 2
    if [[ "$privilege" != elevated && "$uid" != "$(id -u)" ]]; then
        printf 'The target principal is not accessible without elevation.\n' >&2
        return 2
    fi
    system="$(uname -s)" || return 3
    case "$system" in
        Linux)
            record="$(getent passwd "$canonical")" || return 2
            [[ "$record" != *$'\n'* && "${record%%:*}" == "$canonical" ]] || return 2
            native_id="$(printf '%s\n' "$record" | cut -d: -f3)"
            [[ "$native_id" == "$uid" ]] || return 2
            hash="$(printf '%s' "$record" | sha256sum)" || return 3
            ;;
        Darwin)
            record="$(/usr/bin/dscl /Local/Default -read "/Users/$canonical" GeneratedUID UniqueID 2>/dev/null)" || return 2
            native_id="$(printf '%s\n' "$record" | awk '$1 == "UniqueID:" {print $2}')"
            [[ "$native_id" == "$uid" && "$record" == *GeneratedUID:* ]] || return 2
            hash="$(printf '%s' "$record" | /usr/bin/shasum -a 256)" || return 3
            ;;
        *) return 2 ;;
    esac
    hash="${hash%% *}"
    jq -n --arg privilege "$privilege" --arg uid "$uid" --arg identity "$hash" \
        '{kind:"user",principal:{kind:"uid",id:$uid,record:$identity},privilege:$privilege}'
}

pds_security_profiles() {
    local data_dir
    if [[ $# -ne 1 || ! -r "$1" ]]; then
        printf 'Usage: pds_security_profiles <host.json>\n' >&2
        return 2
    fi
    command -v jq >/dev/null || { printf 'Security profile discovery requires jq.\n' >&2; return 3; }
    data_dir="$(pds_security_data_dir)" || return 3
    jq -ne -L "$data_dir" --slurpfile host "$1" --slurpfile matrix "$data_dir/support-matrix.json" \
        --slurpfile lock "$data_dir/source-lock.json" \
        'include "support"; describe_profiles(one_document($matrix); one_document($host); one_document($lock))' || return 2
}

pds_security_resolve_policy() {
    local data_dir policy host exception_file today
    if [[ $# -lt 2 || $# -gt 4 ]]; then
        printf 'Usage: pds_security_resolve_policy <policy.json> <host.json> [exceptions.json] [date]\n' >&2
        return 2
    fi
    policy="$1"
    host="$2"
    exception_file="${3:-}"
    today="${4:-$(date -u +%F)}"
    if [[ ! -r "$policy" || ! -r "$host" ]]; then
        printf 'The policy and host documents must be readable.\n' >&2
        return 2
    fi
    command -v jq >/dev/null || { printf 'Security policy resolution requires jq.\n' >&2; return 3; }
    data_dir="$(pds_security_data_dir)" || return 3
    exception_file="${exception_file:-$data_dir/empty-exceptions.json}"
    if [[ ! -r "$exception_file" ]]; then
        printf 'The exception document must be readable.\n' >&2
        return 2
    fi
    jq -ne -L "$data_dir" --slurpfile matrix "$data_dir/support-matrix.json" \
        --slurpfile catalogue "$data_dir/controls.json" --slurpfile host "$host" \
        --slurpfile policy "$policy" --slurpfile exceptions "$exception_file" --arg today "$today" \
        -f "$data_dir/resolve-policy.jq" || return 2
}
