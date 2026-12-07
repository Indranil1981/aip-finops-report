#!/usr/bin/env bash
# Checks the FinOps report's Function App answers its health check after a release.
# Usage: check-deployment.sh <resource group> <function app name> [CA bundle with the Zscaler certificate]
# Runs on the self-hosted pool, which reaches the Function App through the private network.
set -euo pipefail

resource_group="$1"
app_name="$2"
ca_bundle="${3:-}"

host=$(az functionapp show -g "$resource_group" -n "$app_name" --query defaultHostName -o tsv)
curl_ca=()
if [ -n "$ca_bundle" ] && [ -f "$ca_bundle" ]; then curl_ca=(--cacert "$ca_bundle"); fi

for attempt in 1 2 3 4 5 6; do
  if curl -fsS "${curl_ca[@]}" "https://$host/api/health"; then
    echo
    echo "Function App answers (attempt $attempt)"
    exit 0
  fi
  echo "Not ready yet (attempt $attempt of 6), waiting 20 seconds"
  sleep 20
done

echo "##vso[task.logissue type=error]The Function App did not answer its health check. If its address can't be reached at all, check the pool's private route to the Function App."
exit 1
