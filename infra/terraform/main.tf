# ==============================================================================
# Steam Backlog Concierge — Google Cloud Infrastructure as Code (Terraform)
# Provisions least-privilege IAM, Secret Manager, Artifact Registry, Cloud Trace,
# Cloud DLP permissions, Artifact Storage, and Cloud Run v2 for the ADK agent.
# ==============================================================================

locals {
  required_apis = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "logging.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
  ])

  runtime_roles = toset([
    "roles/aiplatform.user",
    "roles/cloudtrace.agent",
    "roles/dlp.user",
    "roles/logging.logWriter",
    "roles/storage.objectUser",
  ])
}

resource "google_project_service" "enabled_apis" {
  for_each = local.required_apis

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# Dedicated least-privilege runtime service account
resource "google_service_account" "concierge_runtime" {
  account_id   = "${var.service_name}-sa"
  display_name = "Steam Backlog Concierge Runtime SA"
  description  = "Least-privilege identity for the Steam Backlog Concierge ADK agent."

  depends_on = [google_project_service.enabled_apis]
}

resource "google_project_iam_member" "runtime_permissions" {
  for_each = local.runtime_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.concierge_runtime.email}"
}

# Artifact Registry repository for agent container images
resource "google_artifact_registry_repository" "agent_images" {
  location      = var.region
  repository_id = var.service_name
  description   = "Container images for the Steam Backlog Concierge ADK service."
  format        = "DOCKER"

  depends_on = [google_project_service.enabled_apis]
}

# Secret Manager containers (secret versions populated out-of-band; never in Terraform state!)
resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "steam-concierge-gemini-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "steam_api_key" {
  secret_id = "steam-concierge-steam-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret_iam_member" "gemini_key_accessor" {
  secret_id = google_secret_manager_secret.gemini_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.concierge_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "steam_key_accessor" {
  secret_id = google_secret_manager_secret.steam_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.concierge_runtime.email}"
}

# Private GCS bucket for agent evaluation reports and session artifacts
resource "google_storage_bucket" "agent_artifacts" {
  name                        = "${var.project_id}-${var.service_name}-artifacts"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  depends_on = [google_project_service.enabled_apis]
}

# Cloud Run v2 deployment hosting the ADK FastAPI / Web runtime
resource "google_cloud_run_v2_service" "concierge_service" {
  name                = var.service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.concierge_runtime.email

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "1Gi"
        }
      }

      env {
        name  = "APP_ENV"
        value = var.environment
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = var.use_vertex_ai ? "TRUE" : "FALSE"
      }
      env {
        name  = "USE_GCP_SECRET_MANAGER"
        value = "true"
      }
      env {
        name  = "STEAM_DATA_MODE"
        value = var.steam_data_mode
      }
      env {
        name  = "OTEL_EXPORTER"
        value = "gcp"
      }
      env {
        name  = "ENABLE_GCP_DLP"
        value = tostring(var.enable_gcp_dlp)
      }
      env {
        name  = "ENABLE_MODEL_ARMOR"
        value = tostring(var.enable_model_armor)
      }
      env {
        name  = "MODEL_ARMOR_TEMPLATE_ID"
        value = var.model_armor_template_id
      }
      env {
        name  = "GEMINI_API_KEY_SECRET_NAME"
        value = google_secret_manager_secret.gemini_api_key.secret_id
      }
      env {
        name  = "STEAM_API_KEY_SECRET_NAME"
        value = google_secret_manager_secret.steam_api_key.secret_id
      }

      # Inject API keys securely via Secret Manager references (never plaintext)
      dynamic "env" {
        for_each = var.use_vertex_ai ? [] : [1]
        content {
          name = "GOOGLE_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_api_key.secret_id
              version = "latest"
            }
          }
        }
      }

      dynamic "env" {
        for_each = var.steam_data_mode == "live" ? [1] : []
        content {
          name = "STEAM_WEB_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.steam_api_key.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [
    google_project_iam_member.runtime_permissions,
    google_secret_manager_secret_iam_member.gemini_key_accessor,
    google_secret_manager_secret_iam_member.steam_key_accessor,
  ]
}
