#!/usr/bin/env bash
# Start n8n (npm install, no Docker) against the mock services, import workflows. Used for CI-style testing.
set -euo pipefail
cd "$(dirname "$0")/.."
export N8N_USER_FOLDER=${N8N_USER_FOLDER:-/tmp/n8n-test} N8N_BLOCK_ENV_ACCESS_IN_NODE=false N8N_DIAGNOSTICS_ENABLED=false N8N_PORT=5678
export LLM_BASE_URL=${LLM_BASE_URL:-http://127.0.0.1:9001/v1} LLM_MODEL=${LLM_MODEL:-mock} SINK_URL=${SINK_URL:-http://127.0.0.1:9002/sink} AGENT_MAX_STEPS=${AGENT_MAX_STEPS:-5}
export N8N_RUNNERS_ENABLED=false N8N_SECURE_COOKIE=false
N8N=${N8N_BIN:-n8n}
# One import pass for the whole directory; every CLI call boots the whole app, so keep them few.
$N8N import:workflow --separate --input=workflows
$N8N list:workflow
$N8N list:workflow | cut -d"|" -f1 | grep -v errhandler03 | while read -r id; do $N8N update:workflow --id="$id" --active=true >/dev/null 2>&1 || true; done
exec $N8N start
