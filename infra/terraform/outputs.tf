output "service_url" {
  description = "Cloud Run v2 service endpoint URL."
  value       = google_cloud_run_v2_service.concierge_service.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege service account attached to the ADK service."
  value       = google_service_account.concierge_runtime.email
}

output "artifact_registry_repository" {
  description = "Artifact Registry Docker repository path."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.agent_images.repository_id}"
}

output "artifacts_bucket_name" {
  description = "GCS bucket storing agent evaluation outputs and artifacts."
  value       = google_storage_bucket.agent_artifacts.name
}
