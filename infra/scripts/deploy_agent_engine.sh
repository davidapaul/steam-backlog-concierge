#!/usr/bin/env bash
# Deploy Steam Backlog Concierge to Vertex AI Agent Engine using the official ADK CLI.
set -euo pipefail

: "${GOOGLE_CLOUD_PROJECT:?Set GOOGLE_CLOUD_PROJECT before deploying}"
GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
DISPLAY_NAME="${DISPLAY_NAME:-Steam Backlog Concierge}"

ARGS=(
  --project="${GOOGLE_CLOUD_PROJECT}"
  --region="${GOOGLE_CLOUD_LOCATION}"
  --display_name="${DISPLAY_NAME}"
  --description="Multi-agent Steam game recommender Concierge Agent built with Google ADK and Gemini."
  --otel_to_cloud
  --update_if_exists
)

if [[ -n "${RUNTIME_SERVICE_ACCOUNT:-}" ]]; then
  ARGS+=(--service_account="${RUNTIME_SERVICE_ACCOUNT}")
fi

echo "Deploying Steam Backlog Concierge to Vertex AI Agent Engine (${GOOGLE_CLOUD_PROJECT}/${GOOGLE_CLOUD_LOCATION})..."
adk deploy agent_engine "${ARGS[@]}" ./steam_concierge
