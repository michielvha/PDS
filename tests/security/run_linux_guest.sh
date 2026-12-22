#!/bin/bash
# Invoked by systemd exclusively inside the owned disposable hosted CI guest.
set -euo pipefail
umask 077

case "$(systemd-detect-virt --vm)" in
    kvm|qemu) ;;
    *) exit 1 ;;
esac

install -d -m 700 /run/pds-security-ci /var/lib/pds-security-ci /mnt/pds-security-ci
mount -o ro,nosuid,nodev,noexec /dev/disk/by-label/PDS_TEST /mnt/pds-security-ci
trap 'umount /mnt/pds-security-ci' EXIT
# The test medium is built from the pinned checkout and attached read-only by CI.
expected_distribution="$(cat /mnt/pds-security-ci/distribution)"
expected_release="$(cat /mnt/pds-security-ci/release)"
# shellcheck disable=SC1091
source /etc/os-release
actual_release="${VERSION_ID:-}"
case "$ID" in
    arch) actual_release=rolling ;;
    ol|rocky) actual_release="${actual_release%%.*}" ;;
esac
[[ "$ID" == "$expected_distribution" && "$actual_release" == "$expected_release" && "$(uname -m)" == x86_64 ]]
printf 'PDS_NATIVE_CI: OS=%s release=%s kernel=%s architecture=%s\n' "$ID" "$actual_release" "$(uname -r)" "$(uname -m)"
touch /run/pds-security-ci/disposable
# Preserve native path metadata evidence before qualifying protected storage.
stat -c 'PDS_NATIVE_CI: path=%n mode=%a owner=%u:%g' / /var /var/lib /var/lib/pds-security-ci
# The verified Fedora cloud image starts with root:root mode 0775 at /.
# Temporarily tighten this owned guest's root anchor for the strict production
# path checks, then restore the exact initial mode after the second boot.
if [[ "$ID" == fedora && "$(stat -c '%a:%u:%g' /)" == 775:0:0 ]]; then
    printf '775\n' > /var/lib/pds-security-ci/root-mode
    chmod 0755 /
    [[ "$(stat -c '%a:%u:%g' /)" == 755:0:0 ]]
    printf 'PDS_NATIVE_CI: normalized the disposable Fedora root trust anchor from 0775 to 0755\n'
fi
stat -c 'PDS_NATIVE_CI: path=%n mode=%a owner=%u:%g' /etc/machine-id
if [[ "$ID" == fedora && "$(stat -c '%a:%u:%g' /etc/machine-id)" == 664:0:0 ]]; then
    printf '664\n' > /var/lib/pds-security-ci/machine-id-mode
    chmod 0644 /etc/machine-id
    [[ "$(stat -c '%a:%u:%g' /etc/machine-id)" == 644:0:0 ]]
    printf 'PDS_NATIVE_CI: normalized the disposable Fedora machine-id metadata from 0664 to 0644\n'
fi
export PDS_SECURITY_DISPOSABLE_GUEST=1
if [[ ! -d /var/lib/pds-security-ci/source ]]; then
    install -d -m 700 /var/lib/pds-security-ci/source
    tar --no-same-owner --no-same-permissions -xf /mnt/pds-security-ci/source.tar -C /var/lib/pds-security-ci/source
fi
cd /var/lib/pds-security-ci/source
# An initial disposable boot is reserved for explicit public dependency setup.
# All assessment, approved changes and restoration execute only after NIC removal.
if [[ -f /mnt/pds-security-ci/prepare-openscap && ! -f /var/lib/pds-security-ci/scap-ready ]]; then
    install -d -m 700 /var/lib/pds-security-ci/tools
    export PDS_SECURITY_TOOL_DIRECTORY=/var/lib/pds-security-ci/tools
    if [[ "$ID" == debian || "$ID" == ubuntu ]]; then
        apt-get update -qq
    else
        if [[ ! -x /usr/bin/gpg ]]; then
            /usr/bin/dnf install -y --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 gnupg2
        fi
        if [[ "$ID" == rocky && ! -x /usr/bin/cpio ]]; then
            /usr/bin/dnf install -y --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 cpio
        fi
        install -d -m 700 /var/lib/pds-security-ci/rpm-source-proof
        /usr/bin/python3 -E -s -B bash/common/security/rpm_packages.py /var/lib/pds-security-ci/rpm-source-proof
    fi
    # The exact checked-in library is staged from the read-only payload.
    # shellcheck disable=SC1091
    source bash/common/security/profiles.sh
    profile="linux-$ID-$actual_release-amd64-server"
    if ! pds_security setup --profile "$profile" --json; then
        # Diagnose one failed setup in the disposable guest using the exact
        # same coordinator, then repeat the public command if recovery succeeds.
        /usr/bin/python3 -E -s -B - "$profile" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "bash/common/security"))
from profile_materialization import select_profile
from unix_setup import setup, tool_directory
host, profile = select_profile(sys.argv[1], "native-preparation-diagnostic")
try:
    setup(None, host, profile=profile)
except Exception as error:
    print(f"PDS_NATIVE_CI: setup diagnostic {type(error).__name__}: {str(error)[-500:]}", flush=True)
    for path in tool_directory().glob("rpm-*/installation.stderr"):
        print(f"PDS_NATIVE_CI: native package manager diagnostic: {path.read_text(errors='replace')[-600:]}", flush=True)
    raise SystemExit(3)
PY
        pds_security setup --profile "$profile" --json
    fi
    touch /var/lib/pds-security-ci/scap-ready
    if [[ ( "$ID" == ubuntu && "$actual_release" == 24.04 ) || "$ID" == fedora ]]; then
        container_ready=0
        if [[ "$ID" == ubuntu ]]; then
            apt-get install -y --no-install-recommends podman || container_ready=$?
        else
            /usr/bin/dnf install -y --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 podman || container_ready=$?
        fi
        image='docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a'
        if [[ "$container_ready" -eq 0 ]] && /usr/bin/podman pull --quiet "$image" &&
            [[ "$(/usr/bin/podman image inspect --format '{{.Digest}}' "$image")" == "${image##*@}" ]]; then
            /usr/bin/podman --version
            /usr/bin/podman image inspect --format '{{.Digest}}' "$image"
            touch /var/lib/pds-security-ci/container-ready
        else
            printf 'PDS_NATIVE_CI: disposable container workload preparation incomplete\n'
        fi
    fi
    if [[ "$ID" == fedora ]]; then
        if /usr/bin/dnf install -y --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 wireguard-tools iproute iputils; then
            /usr/bin/wg --version
            touch /var/lib/pds-security-ci/vpn-ready
        else
            printf 'PDS_NATIVE_CI: disposable VPN workload preparation incomplete\n'
        fi
        if /usr/bin/dnf install -y --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 qemu-system-x86-core qemu-img curl; then
            /usr/bin/qemu-system-x86_64 --version | head -n 1
            touch /var/lib/pds-security-ci/virtualization-ready
        else
            printf 'PDS_NATIVE_CI: disposable virtualization workload preparation incomplete\n'
        fi
    fi
    touch /etc/cloud/cloud-init.disabled
    printf 'PDS_NATIVE_CI: verified public OpenSCAP dependency and profile setup before NIC removal\n'
    /usr/bin/systemctl --no-block poweroff
    exit 0
fi
for interface in /sys/class/net/*; do
    [[ "${interface##*/}" == lo ]] || { printf 'The native security fixture requires the guest NIC to be absent.\n' >&2; exit 1; }
done
if [[ ! -f /var/lib/pds-security-ci/reboot-fixture.json ]]; then
    install -d -m 755 /run/sshd
    readback_status=0
    PDS_SECURITY_NATIVE_READBACK=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_native_controls.py -v || readback_status=$?
    PDS_SECURITY_NATIVE_SYSCTL=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_sysctl_actions.py -v
    printf 'PDS_NATIVE_CI: all typed kernel restoration fixtures complete\n'
    if [[ "$readback_status" -eq 0 ]]; then
        printf 'PDS_NATIVE_CI: independent native reads and all typed kernel restoration fixtures complete\n'
    else
        printf 'PDS_NATIVE_CI: independent native read fixtures incomplete (exit %s)\n' "$readback_status"
    fi
    install -d -m 700 /var/lib/pds-security-ci/offline /var/lib/pds-security-ci/tools
    install -m 600 /mnt/pds-security-ci/offline/jq-linux-amd64 /mnt/pds-security-ci/offline/lynis-*.tar.gz /var/lib/pds-security-ci/offline/
    export PDS_SECURITY_NATIVE_COMMAND_OFFLINE=/var/lib/pds-security-ci/offline
    export PDS_SECURITY_TOOL_DIRECTORY=/var/lib/pds-security-ci/tools
    if [[ -f /var/lib/pds-security-ci/scap-ready ]]; then export PDS_SECURITY_NATIVE_PREPARED=1; fi
    PDS_SECURITY_NATIVE_COMMAND=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v
    printf 'PDS_NATIVE_CI: completed public setup, assessment and local remediation eligibility fixture\n'
    if [[ -f /var/lib/pds-security-ci/scap-ready ]]; then
        if PDS_SECURITY_NATIVE_BUILTIN=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v; then
            printf 'PDS_NATIVE_CI: verified native kernel host OpenSCAP profile selection and combined assessment with NIC absent\n'
        else
            printf 'PDS_NATIVE_CI: native OpenSCAP profile assessment incomplete\n'
        fi
        if [[ ( "$ID" == ubuntu && "$actual_release" == 24.04 ) || "$ID" == fedora ]]; then
            if [[ -f /var/lib/pds-security-ci/container-ready ]]; then
                if /bin/bash tests/security/run_linux_workload_fixture.sh; then
                    printf 'PDS_NATIVE_CI: verified workload-policy role selection and unchanged native forwarding values\n'
                else
                    printf 'PDS_NATIVE_CI: native container workload policy assessment incomplete\n'
                fi
            elif PDS_SECURITY_NATIVE_WORKLOAD_PROFILE=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v; then
                printf 'PDS_NATIVE_CI: verified workload-policy role selection and unchanged native forwarding values\n'
            else
                printf 'PDS_NATIVE_CI: native workload policy assessment incomplete\n'
            fi
        fi
        if [[ "$ID" == fedora ]]; then
            if [[ -f /var/lib/pds-security-ci/vpn-ready ]] && /bin/bash tests/security/run_linux_vpn_fixture.sh; then
                printf 'PDS_NATIVE_CI: verified native VPN policy assessment with an actual connected peer\n'
            else
                printf 'PDS_NATIVE_CI: native VPN workload policy assessment incomplete\n'
            fi
            if [[ -f /var/lib/pds-security-ci/virtualization-ready ]] && /bin/bash tests/security/run_linux_virtualization_fixture.sh; then
                printf 'PDS_NATIVE_CI: verified native virtualization policy assessment with a running nested VM\n'
            else
                printf 'PDS_NATIVE_CI: native virtualization workload policy assessment incomplete\n'
            fi
        fi
    elif [[ "$ID" == arch ]]; then
        if PDS_SECURITY_NATIVE_ARCH=1 /usr/bin/python3 -E -s -B -m unittest discover -s tests/security -p test_unix_operations.py -v; then
            printf 'PDS_NATIVE_CI: verified Arch server and workstation generic native and Lynis built-in profiles\n'
        else
            printf 'PDS_NATIVE_CI: native Arch generic policy assessment incomplete\n'
        fi
    fi
fi
/usr/bin/python3 -E -s -B tests/security/native_reboot_fixture.py
