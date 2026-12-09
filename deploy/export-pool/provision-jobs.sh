#!/usr/bin/env bash
# Run with cluster admin access. Install the generated caller directory on its MV host only.
set -euo pipefail
: "${K3S_BINARY:?}" "${KUBECONFIG:?}" "${TIER:?test or production}" "${RECEIVER_IP:?}" "${API_IPS:?comma separated}" "${IMAGE:?}" "${SLOTS:?}" "${DEST:?new protected caller directory}" "${BUCKET_HOST:?}" "${OSS_PREFIX:?}"
[[ $TIER == test || $TIER == production ]]
[[ $OSS_PREFIX =~ ^mv/${TIER}/media(/users/u-[a-f0-9]{32})?$ && $IMAGE =~ ^[a-z0-9./_-]+:git-[a-f0-9]{40}$ ]]
[[ $SLOTS =~ ^[1-4]$ && ! -e $DEST ]]
ns=mv-export-$TIER
umask 077
work=$(mktemp -d /dev/shm/mv-job-identity.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
mkdir "$work/caller" "$work/pod"
k=("$K3S_BINARY" kubectl)
openssl req -x509 -newkey rsa:2048 -nodes -days 730 -subj "/CN=$ns-transfer-ca" -keyout "$work/ca.key" -out "$work/ca.crt" 2>/dev/null
for identity in caller pod; do
  if [[ $identity == caller ]]; then
    cn=mv-job-receiver
    printf 'subjectAltName=DNS:mv-job-receiver\nextendedKeyUsage=serverAuth\n' >"$work/usage"
  else
    cn=$ns-worker
    echo extendedKeyUsage=clientAuth >"$work/usage"
  fi
  dir=$work/$identity
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$cn" -keyout "$dir/tls.key" -out "$work/req" 2>/dev/null
  openssl x509 -req -in "$work/req" -CA "$work/ca.crt" -CAkey "$work/ca.key" -CAcreateserial -days 365 -extfile "$work/usage" -out "$dir/tls.crt" 2>/dev/null
  cp "$work/ca.crt" "$dir/"
done
python3 - "$work" <<'PY'
import ipaddress,json,os,pathlib,sys
w=pathlib.Path(sys.argv[1])
addr=lambda ip: str(ipaddress.IPv4Address(ip))
apis=[addr(ip) for ip in os.environ['API_IPS'].split(',')]
receiver=addr(os.environ['RECEIVER_IP'])
assert all(ipaddress.ip_address(ip).is_private for ip in apis+[receiver])
(w/'caller/jobs.json').write_text(json.dumps(dict(APIs=['https://'+ip+':6443' for ip in apis],Receiver=receiver+':9445',Slots=int(os.environ['SLOTS']),Image=os.environ['IMAGE'])))
(w/'pod/access.json').write_text(json.dumps(dict(BucketHost=os.environ['BUCKET_HOST'],Prefix=os.environ['OSS_PREFIX'])))
PY
"${k[@]}" create namespace "$ns" --dry-run=client -o yaml | "${k[@]}" apply -f -
# Raw Job creation can otherwise grant access to host files on the shared machines.
sed -e "s|TIER|$TIER|g" -e "s|'IMAGE'|'$IMAGE'|g" -e "s|'RECEIVER'|'$RECEIVER_IP:9445'|g" "$(dirname "$0")/job-policy.yaml" | "${k[@]}" apply -f -
"${k[@]}" -n "$ns" create role submit --verb=create,get,delete --resource=jobs.batch --dry-run=client -o yaml | "${k[@]}" apply -f -
"${k[@]}" -n "$ns" create rolebinding submit --role=submit --user="$ns-submitter" --dry-run=client -o yaml | "${k[@]}" apply -f -
csr="$ns-$(date +%s)-$RANDOM"
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$ns-submitter" -keyout "$work/caller/api.key" -out "$work/api.csr" 2>/dev/null
cat <<YAML | "${k[@]}" create -f -
apiVersion: certificates.k8s.io/v1
kind: CertificateSigningRequest
metadata:
  name: $csr
spec:
  request: $(base64 -w0 "$work/api.csr")
  signerName: kubernetes.io/kube-apiserver-client
  expirationSeconds: 31536000
  usages: ["client auth"]
YAML
"${k[@]}" certificate approve "$csr"
"${k[@]}" wait --for='jsonpath={.status.certificate}' "csr/$csr" --timeout=30s
"${k[@]}" get csr "$csr" -o jsonpath='{.status.certificate}' | base64 -d >"$work/caller/api.crt"
"${k[@]}" config view --raw --flatten --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d >"$work/caller/api-ca.crt"
openssl x509 -in "$work/caller/api.crt" -noout
"${k[@]}" delete csr "$csr"
# Fail rather than rotate an existing live identity during bootstrap.
"${k[@]}" -n "$ns" create secret generic mv-job-identity --from-file="$work/pod"
install -d -m700 -o10001 -g10001 "$DEST"
install -m600 -o10001 -g10001 "$work"/caller/* "$DEST/"
