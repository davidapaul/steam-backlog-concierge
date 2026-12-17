#!/usr/bin/env bash
# Deploy Steam Backlog Concierge to Google Cloud Run using the official ADK CLI.
set -euo pipefail

: "${GOOGLE_CLOUD_PROJECT:?Set GOOGLE_CLOUD_PROJECT before deploying}"
GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
SERVICE_NAME="${SERVICE_NAME:-steam-backlog-concierge}"
SESSION_SERVICE_URI="${SESSION_SERVICE_URI:-sqlite:///./data/adk_sessions.db}"

echo "Deploying Steam Backlog Concierge to Cloud Run (${GOOGLE_CLOUD_PROJECT}/${GOOGLE_CLOUD_LOCATION})..."

adk deploy cloud_run \
  --project="${GOOGLE_CLOUD_PROJECT}" \
  --region="${GOOGLE_CLOUD_LOCATION}" \
  --service_name="${SERVICE_NAME}" \
  --app_name="steam_concierge" \
  --session_service_uri="${SESSION_SERVICE_URI}" \
  --otel_to_cloud \
  --with_ui \
  ./steam_concierge \
  -- --no-allow-unauthenticated
