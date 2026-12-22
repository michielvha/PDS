#!/bin/bash
# Exercise a real temporary Kubernetes service on the disposable hosted runner.
set -euo pipefail

[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted && "${RUNNER_OS:-}" == Linux ]]
[[ "$(uname -m)" == x86_64 && "$(id -u)" != 0 ]]
# shellcheck disable=SC1091
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]]
native_dir="${1:?missing native PDS fixture directory}"
[[ "$native_dir" == /tmp/pds-lynis-native.* && "$(sudo realpath "$native_dir")" == "$native_dir" ]]
[[ "$(sudo stat -c '%u:%a' "$native_dir")" == 0:700 ]]
# Select the existing local hosted Docker service explicitly.
unset DOCKER_CONTEXT
export DOCKER_HOST=unix:///var/run/docker.sock KIND_EXPERIMENTAL_PROVIDER=docker

fixture="$(mktemp -d "$RUNNER_TEMP/pds-kubernetes.XXXXXX")"
kind="$fixture/kind"
cluster="pds-security-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
node="$cluster-control-plane"
node_image='docker.io/kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5'
app_image='docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a'
app_tag="pds-security-fixture/busybox:$cluster"
cluster_owned=0
tag_owned=0
cleanup() {
    local status=0
    if [[ "$cluster_owned" == 1 ]]; then "$kind" delete cluster --name "$cluster" --kubeconfig "$fixture/kubeconfig" || status=1; fi
    if [[ "$tag_owned" == 1 ]]; then docker image rm "$app_tag" >/dev/null || status=1; fi
    rm -rf -- "$fixture" || status=1
    return "$status"
}
trap cleanup EXIT
curl --fail --silent --show-error --location --proto '=https' --max-time 120 \
    'https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-amd64' --output "$kind"
printf '%s  %s\n' 'aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d' "$kind" | sha256sum --check --status
chmod 0700 "$kind"
"$kind" version
if "$kind" get clusters | grep -Fx "$cluster" >/dev/null; then exit 1; fi
if docker container inspect "$node" >/dev/null 2>&1 || docker image inspect "$app_tag" >/dev/null 2>&1; then exit 1; fi

docker pull --platform linux/amd64 "$node_image"
node_identity="$(docker image inspect --format '{{.Id}}' "$node_image")"
docker pull --platform linux/amd64 "$app_image"
app_identity="$(docker image inspect --format '{{.Id}}' "$app_image")"
docker tag "$app_image" "$app_tag"
tag_owned=1
cluster_owned=1
"$kind" create cluster --name "$cluster" --image "$node_image" --kubeconfig "$fixture/kubeconfig" --wait 120s
[[ "$(docker container inspect --format '{{.Image}}' "$node")" == "$node_identity" ]]
"$kind" load docker-image "$app_tag" --name "$cluster"
[[ "$(docker image inspect --format '{{.Id}}' "$app_tag")" == "$app_identity" ]]

kubectl() {
    docker exec -i "$node" kubectl --kubeconfig=/etc/kubernetes/admin.conf "$@"
}
kubectl wait --for=condition=Ready node --all --timeout=120s
kubectl apply -f - <<MANIFEST
apiVersion: v1
kind: Pod
metadata:
  name: pds-server
  labels:
    app: pds-security-fixture
spec:
  containers:
    - name: server
      image: $app_tag
      imagePullPolicy: Never
      command: ["sh", "-ec", "mkdir -p /www; printf %s pds-fixture > /www/health; exec httpd -f -p 8080 -h /www"]
---
apiVersion: v1
kind: Pod
metadata:
  name: pds-client
spec:
  containers:
    - name: client
      image: $app_tag
      imagePullPolicy: Never
      command: ["sleep", "3600"]
---
apiVersion: v1
kind: Service
metadata:
  name: pds-service
spec:
  selector:
    app: pds-security-fixture
  ports:
    - port: 8080
      targetPort: 8080
MANIFEST
kubectl wait --for=condition=Ready pod/pds-server pod/pds-client --timeout=120s
probe() {
    local response
    response="$(kubectl exec pds-client -- wget -qO- http://pds-service:8080/health)"
    [[ "$response" == pds-fixture ]]
}
for _ in {1..20}; do
    if probe; then break; fi
    sleep 1
done
probe
printf 'PDS_NATIVE_CI: observed connectivity through the disposable Kubernetes ClusterIP service before assessment\n'
sudo env PDS_SECURITY_NATIVE_WORKLOAD_PROFILE=1 PDS_SECURITY_NATIVE_WORKLOAD_ROLE=kubernetes \
    PDS_SECURITY_NATIVE_COMMAND_OFFLINE="$native_dir/offline" PDS_SECURITY_TOOL_DIRECTORY="$native_dir/jq" \
    /usr/bin/python3 -E -s -B -m unittest discover -s "$native_dir/tests/security" -p test_unix_operations.py -v
probe
printf 'PDS_NATIVE_CI: verified the same Kubernetes ClusterIP service after role-policy assessment\n'
trap - EXIT
cleanup
if docker container inspect "$node" >/dev/null 2>&1 || docker image inspect "$app_tag" >/dev/null 2>&1; then exit 1; fi
