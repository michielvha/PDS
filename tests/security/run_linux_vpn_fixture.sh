#!/bin/bash
# Exercise a real local WireGuard peer only inside the owned disconnected guest.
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

namespace='pds-native-vpn-fixture'
underlay_host='pdsvpn-host'
underlay_peer='pdsvpn-peer'
tunnel_host='pdsvpn-wg'
tunnel_peer='pdsvpn-peerwg'
# Refuse to adopt existing network objects even inside the disposable guest.
if /usr/sbin/ip netns list | awk '{print $1}' | grep -Fx "$namespace" >/dev/null; then exit 1; fi
for interface in "$underlay_host" "$underlay_peer" "$tunnel_host" "$tunnel_peer"; do
    if /usr/sbin/ip link show dev "$interface" >/dev/null 2>&1; then exit 1; fi
done

keys="$(mktemp -d /run/pds-vpn-fixture.XXXXXX)"
namespace_owned=0
underlay_owned=0
tunnel_owned=0
cleanup() {
    local status=0
    if [[ "$tunnel_owned" == 1 ]]; then /usr/sbin/ip link delete "$tunnel_host" || status=1; fi
    if [[ "$underlay_owned" == 1 ]]; then /usr/sbin/ip link delete "$underlay_host" || status=1; fi
    if [[ "$namespace_owned" == 1 ]]; then /usr/sbin/ip netns delete "$namespace" || status=1; fi
    rm -rf -- "$keys" || status=1
    return "$status"
}
trap cleanup EXIT
umask 077
/usr/bin/wg genkey > "$keys/host.key"
/usr/bin/wg genkey > "$keys/peer.key"
host_public="$(/usr/bin/wg pubkey < "$keys/host.key")"
peer_public="$(/usr/bin/wg pubkey < "$keys/peer.key")"

/usr/sbin/ip netns add "$namespace"
namespace_owned=1
/usr/sbin/ip link add "$underlay_host" type veth peer name "$underlay_peer" netns "$namespace"
underlay_owned=1
/usr/sbin/ip addr add 192.0.2.1/30 dev "$underlay_host"
/usr/sbin/ip link set "$underlay_host" up
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/sbin/ip addr add 192.0.2.2/30 dev "$underlay_peer"
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/sbin/ip link set "$underlay_peer" up
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/sbin/ip link set lo up

/usr/sbin/ip link add "$tunnel_host" type wireguard
tunnel_owned=1
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/sbin/ip link add "$tunnel_peer" type wireguard
/usr/bin/wg set "$tunnel_host" private-key "$keys/host.key" listen-port 51820 peer "$peer_public" allowed-ips 198.18.0.2/32
# Enter only the owned network namespace; do not remount sysfs under SELinux.
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/bin/wg set "$tunnel_peer" private-key "$keys/peer.key" peer "$host_public" allowed-ips 198.18.0.1/32 endpoint 192.0.2.1:51820
/usr/sbin/ip addr add 198.18.0.1/30 dev "$tunnel_host"
/usr/sbin/ip link set "$tunnel_host" up
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/sbin/ip addr add 198.18.0.2/30 dev "$tunnel_peer"
/usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/sbin/ip link set "$tunnel_peer" up

probe() {
    /usr/bin/nsenter --net="/run/netns/$namespace" -- /usr/bin/ping -n -c 1 -W 2 198.18.0.1 >/dev/null || return 1
    /usr/bin/wg show "$tunnel_host" latest-handshakes | awk -v peer="$peer_public" '$1 == peer && $2 > 0 {ok=1} END {exit !ok}'
}
for _ in {1..10}; do
    if probe; then break; fi
    sleep 1
done
probe
printf 'PDS_NATIVE_CI: observed an authenticated local WireGuard peer and tunnel reachability before assessment\n'
PDS_SECURITY_NATIVE_WORKLOAD_PROFILE=1 PDS_SECURITY_NATIVE_WORKLOAD_ROLE=vpn /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v
probe
printf 'PDS_NATIVE_CI: verified the same local WireGuard tunnel after role-policy assessment\n'
trap - EXIT
cleanup
if /usr/sbin/ip netns list | awk '{print $1}' | grep -Fx "$namespace" >/dev/null; then exit 1; fi
for interface in /sys/class/net/*; do
    [[ "${interface##*/}" == lo ]] || exit 1
done
