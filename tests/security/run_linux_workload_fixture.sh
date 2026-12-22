#!/bin/bash
# Exercise one local container network only inside the owned disposable guest.
set -euo pipefail

case "$(systemd-detect-virt --vm)" in
    kvm|qemu) ;;
    *) exit 1 ;;
esac
[[ "${PDS_SECURITY_DISPOSABLE_GUEST:-}" == 1 && -f /run/pds-security-ci/disposable ]]
for interface in /sys/class/net/*; do
    [[ "${interface##*/}" == lo ]] || exit 1
done

image='docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a'
network='pds-native-security-fixture'
server='pds-native-security-fixture-server'
# Refuse to adopt an existing workload or network.
if /usr/bin/podman network exists "$network" || /usr/bin/podman container exists "$server"; then exit 1; fi
/usr/bin/podman network create "$network" >/dev/null
cleanup() {
    /usr/bin/podman rm -f "$server" >/dev/null 2>&1 || true
    /usr/bin/podman network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT
/usr/bin/podman run -d --pull=never --network "$network" --name "$server" "$image" \
    sh -ec 'mkdir -p /www; printf "%s" pds-fixture > /www/health; exec httpd -f -p 8080 -h /www' >/dev/null
address="$(/usr/bin/podman inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$server")"
# This address is obtained from the fixture-owned server on the private bridge.
/usr/bin/python3 -E -s -B -c 'import ipaddress,sys; address=ipaddress.IPv4Address(sys.argv[1]); assert address.is_private' "$address"
probe() {
    local result
    result="$(/usr/bin/podman run --rm --pull=never --network "$network" "$image" wget -qO- "http://$address:8080/health")"
    [[ "$result" == pds-fixture ]]
}
for attempt in {1..20}; do
    if probe; then break; fi
    sleep 1
done
probe
printf 'PDS_NATIVE_CI: observed connectivity on the disposable local container bridge before assessment\n'
PDS_SECURITY_NATIVE_WORKLOAD_PROFILE=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v
probe
printf 'PDS_NATIVE_CI: verified the same local container service after role-policy assessment\n'
cleanup
trap - EXIT
if /usr/bin/podman network exists "$network" || /usr/bin/podman container exists "$server"; then exit 1; fi
