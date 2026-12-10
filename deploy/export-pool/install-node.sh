#!/usr/bin/env bash
# Install the dedicated, private, host-network-only export cluster on an existing Linux host.
set -euo pipefail
: "${NODE_IP:?private node IP}" "${DATA_DIR:?dedicated absolute directory}" "${K3S_BINARY:?verified binary}" "${PAUSE_TAR:?offline pause image}"
role=${1:?server or agent}
[[ $role == server || $role == agent ]]
[[ $EUID == 0 && "$DATA_DIR" == /* && "$K3S_BINARY" == /* && "$DATA_DIR" != *" "* ]]
unit=/etc/systemd/system/mv-package-k3s.service
config=/etc/mv-package-k3s
[[ ! -e $unit && ! -e $config ]] || { echo "dedicated installation already exists"; exit 1; }
test -x "$K3S_BINARY"
test -s "$PAUSE_TAR"
ip -4 -o addr show | awk '{print $4}' | cut -d/ -f1 | grep -Fx "$NODE_IP" >/dev/null
if [[ $role == agent ]]; then
  : "${SERVER_IP:?private server IP}" "${TOKEN_FILE:?dedicated agent token file}"
  test -s "$TOKEN_FILE"
fi
umask 077
install -d -m 700 "$config" "$DATA_DIR/agent/images" "$DATA_DIR/agent/etc/cni/net.d"
install -d -m 700 "$DATA_DIR/agent/etc/containerd/config-v3.toml.d"
cat >"$DATA_DIR/agent/etc/containerd/config-v3.toml.d/mv-cni.toml" <<TOML
[plugins.'io.containerd.cri.v1.runtime'.cni]
conf_dir = "$DATA_DIR/agent/etc/cni/net.d"
bin_dirs = ["/var/lib/rancher/k3s/data/cni"]
TOML
install -m 600 "$PAUSE_TAR" "$DATA_DIR/agent/images/mv-pause.tar"
cat >"$DATA_DIR/agent/etc/cni/net.d/10-mv-package.conflist" <<'JSON'
{"cniVersion":"1.0.0","name":"mv-package","plugins":[{"type":"loopback"}]}
JSON
cat >"$config/config.yaml" <<YAML
data-dir: $DATA_DIR
node-ip: $NODE_IP
node-label:
  - mv-package=enabled
kubelet-arg:
  - address=$NODE_IP
  - eviction-hard=memory.available<100Mi,nodefs.available<5%,imagefs.available<5%
pause-image: registry.cn-hangzhou.aliyuncs.com/google_containers/pause:3.10
YAML
if [[ $role == server ]]; then
  cat >>"$config/config.yaml" <<YAML
bind-address: $NODE_IP
advertise-address: $NODE_IP
write-kubeconfig: $config/admin.yaml
flannel-backend: none
disable-network-policy: true
disable-kube-proxy: true
disable-cloud-controller: true
cluster-cidr: 10.241.0.0/16
service-cidr: 10.242.0.0/16
cluster-dns: 10.242.0.10
disable:
  - coredns
  - servicelb
  - traefik
  - local-storage
  - metrics-server
  - gateway-api-crd
YAML
else
  install -m 600 "$TOKEN_FILE" "$config/agent-token"
  cat >>"$config/config.yaml" <<YAML
server: https://$SERVER_IP:6443
token-file: $config/agent-token
YAML
fi
install -m 700 "$(dirname "$0")/private-ports.sh" "$config/private-ports.sh"
cat >"$unit" <<UNIT
[Unit]
Description=Private Kubernetes runtime for MV package nodes
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
ExecStartPre=$config/private-ports.sh $NODE_IP
ExecStart=$K3S_BINARY $role --config $config/config.yaml
Restart=on-failure
RestartSec=10s
CPUQuota=100%
MemoryMax=1152M
Delegate=yes
TasksMax=2048
[Install]
WantedBy=multi-user.target
UNIT
chmod 644 "$unit"
systemctl daemon-reload
systemctl enable --now mv-package-k3s
