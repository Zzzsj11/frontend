#!/usr/bin/env bash
# Persistent policy for the dedicated export-cluster hosts, including Docker DNAT.
set -euo pipefail
node_ip=${1:?private node address}
peers=(172.30.226.129 172.30.224.163 172.30.141.160 172.30.224.164)
[[ " ${peers[*]} " == *" $node_ip "* ]]
chain=MV_JOB_PEERS
iptables -w -S "$chain" >/dev/null 2>&1 || iptables -w -N "$chain"
for peer in "${peers[@]}" 127.0.0.1; do
  iptables -w -C "$chain" -s "$peer" -j RETURN 2>/dev/null || iptables -w -A "$chain" -s "$peer" -j RETURN
done
iptables -w -C "$chain" -j DROP 2>/dev/null || iptables -w -A "$chain" -j DROP
rule=(-d "$node_ip" -p tcp -m multiport --dports 2379,2380,9445 -j "$chain")
iptables -w -C INPUT "${rule[@]}" 2>/dev/null || iptables -w -I INPUT 1 "${rule[@]}"
iptables -w -S DOCKER-USER >/dev/null 2>&1 || iptables -w -N DOCKER-USER
rule=(-p tcp -m conntrack --ctdir ORIGINAL --ctorigdst "$node_ip" --ctorigdstport 9445 -j "$chain")
iptables -w -C DOCKER-USER "${rule[@]}" 2>/dev/null || iptables -w -I DOCKER-USER 1 "${rule[@]}"
