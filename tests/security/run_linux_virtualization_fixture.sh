#!/bin/bash
# Exercise a real nested guest on an isolated virtual bridge in Fedora CI.
set -euo pipefail

case "$(systemd-detect-virt --vm)" in
    kvm|qemu) ;;
    *) exit 1 ;;
esac
[[ "${PDS_SECURITY_DISPOSABLE_GUEST:-}" == 1 && -f /run/pds-security-ci/disposable ]]
# shellcheck disable=SC1091
source /etc/os-release
[[ "$ID" == fedora && "$VERSION_ID" == 43 ]]
for interface in /sys/class/net/*; do
    [[ "${interface##*/}" == lo ]] || exit 1
done
bridge='pdsvirtbr'
tap='pdsvirttap'
for interface in "$bridge" "$tap"; do
    if /usr/sbin/ip link show dev "$interface" >/dev/null 2>&1; then exit 1; fi
done

fixture="$(mktemp -d /var/lib/pds-security-ci/virtualization.XXXXXX)"
bridge_owned=0
vm_pid=''
cleanup() {
    local status=0
    if [[ -n "$vm_pid" ]]; then
        if kill -0 "$vm_pid" 2>/dev/null; then kill "$vm_pid" || status=1; fi
        wait "$vm_pid" 2>/dev/null || true
    fi
    # QEMU owns a non-persistent TAP; closing the process's descriptor must remove it.
    if /usr/sbin/ip link show dev "$tap" >/dev/null 2>&1; then status=1; fi
    if [[ "$bridge_owned" == 1 ]]; then /usr/sbin/ip link delete "$bridge" || status=1; fi
    rm -rf -- "$fixture" || status=1
    return "$status"
}
trap cleanup EXIT

# The exact already qualified Debian 12 source and seed were attached read-only.
install -m 0600 /mnt/pds-security-ci/virtualization/base.qcow2 "$fixture/base.qcow2"
install -m 0600 /mnt/pds-security-ci/virtualization/seed.img "$fixture/seed.img"
printf '%s  %s\n' 'f06282cbd7cff52406d93e1bf205ec41c0d841bbac9664fc32044b148bb96033fff736655b5dff045f887927c41973ba7a697198af8ed6a6bca4ff38872f9ef9' "$fixture/base.qcow2" | sha512sum --check --status
/usr/bin/qemu-img create -f qcow2 -F qcow2 -b "$fixture/base.qcow2" "$fixture/workload.qcow2"
/usr/sbin/ip link add "$bridge" type bridge
bridge_owned=1
/usr/sbin/ip addr add 192.0.2.1/30 dev "$bridge"
/usr/sbin/ip link set "$bridge" up

# Software acceleration is intentional; the hosted native Fedora guest need
# not have nested hardware virtualization. There is no external guest route.
/usr/bin/qemu-system-x86_64 -accel tcg -cpu max -m 768 -smp 1 \
    -drive "file=$fixture/workload.qcow2,if=virtio,format=qcow2" \
    -drive "file=$fixture/seed.img,if=virtio,format=raw,readonly=on" \
    -netdev "tap,id=pdsnet,ifname=$tap,script=no,downscript=no" \
    -device virtio-net-pci,netdev=pdsnet,mac=52:54:00:ab:cd:02 \
    -display none -serial "file:$fixture/serial.log" -monitor none -no-reboot &
vm_pid=$!
# QEMU opens and owns the TAP; attach that temporary interface to our bridge.
for _ in {1..30}; do
    if /usr/sbin/ip link show dev "$tap" >/dev/null 2>&1; then break; fi
    kill -0 "$vm_pid"
    sleep 1
done
/usr/sbin/ip link set "$tap" master "$bridge"
/usr/sbin/ip link set "$tap" up
probe() {
    local response
    response="$(/usr/bin/curl --noproxy '*' --fail --silent --connect-timeout 1 --max-time 2 http://192.0.2.2:8080/health)" || return 1
    [[ "$response" == pds-fixture ]] && kill -0 "$vm_pid"
}
for _ in {1..120}; do
    if probe; then break; fi
    if ! kill -0 "$vm_pid" 2>/dev/null; then break; fi
    sleep 1
done
if ! probe; then
    if [[ -f "$fixture/serial.log" ]]; then
        grep -aE 'cloud-init|pds-virtualization-fixture|networking.service' "$fixture/serial.log" | tail -n 40 || true
    fi
    exit 1
fi
printf 'PDS_NATIVE_CI: observed connectivity to the disposable nested VM on its isolated bridge before assessment\n'
PDS_SECURITY_NATIVE_WORKLOAD_PROFILE=1 PDS_SECURITY_NATIVE_WORKLOAD_ROLE=virtualization /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v
probe
printf 'PDS_NATIVE_CI: verified the same nested VM bridge service after role-policy assessment\n'
trap - EXIT
cleanup
for interface in /sys/class/net/*; do
    [[ "${interface##*/}" == lo ]] || exit 1
done
