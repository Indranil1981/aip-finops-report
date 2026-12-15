#!/usr/bin/env bash
# Writes api/requirements.txt from uv.lock: the Function App's runtime packages only (no dev or test
# groups), pinned, with hashes. Azure Functions installs only from a requirements.txt, so this file is
# generated, never edited by hand.
#   bash devops/pipelines/scripts/export-requirements.sh          writes the file
#   bash devops/pipelines/scripts/export-requirements.sh --check  fails if the file differs from uv.lock
# The pipeline runs --check; both modes use exactly the same command.
set -euo pipefail
cd "$(dirname "$0")/../../.."
target="api/requirements.txt"
export_runtime() {
  uv export --format requirements.txt --locked --no-dev --no-header --system-certs
}
if [ "${1:-}" = "--check" ]; then
  if ! diff -u "$target" <(export_runtime); then
    echo "##[error]$target differs from uv.lock. Regenerate it with:"
    echo "  bash devops/pipelines/scripts/export-requirements.sh"
    echo "and commit the result."
    exit 1
  fi
  echo "$target matches uv.lock."
else
  export_runtime > "$target"
  echo "Wrote $target from uv.lock."
fi
