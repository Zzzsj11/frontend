#!/usr/bin/env bash
# ECS public addresses can DNAT to the private interface. Filter only this service's listeners.
set -euo pipefail
node_ip=${1:?private IP}
chain=MV_PACKAGE_PRIVATE
if ! iptables -w -S "$chain" >/dev/null 2>&1; then
  iptables -w -N "$chain"
fi
for subnet in 127.0.0.0/8 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16; do
  iptables -w -C "$chain" -s "$subnet" -j RETURN 2>/dev/null || iptables -w -A "$chain" -s "$subnet" -j RETURN
done
iptables -w -C "$chain" -j DROP 2>/dev/null || iptables -w -A "$chain" -j DROP
rule=(-d "$node_ip" -p tcp -m multiport --dports 6443,9443,10250 -j "$chain")
iptables -w -C INPUT "${rule[@]}" 2>/dev/null || iptables -w -I INPUT 1 "${rule[@]}"
