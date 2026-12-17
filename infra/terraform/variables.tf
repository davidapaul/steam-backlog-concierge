variable "project_id" {
  description = "Google Cloud project ID where Steam Backlog Concierge infrastructure is provisioned."
  type        = string
}

variable "region" {
  description = "Google Cloud region for Cloud Run, Artifact Registry, and Vertex AI."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment environment label (staging or production)."
  type        = string
  default     = "production"

  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "environment must be either 'staging' or 'production'."
  }
}

variable "service_name" {
  description = "Cloud Run v2 service name."
  type        = string
  default     = "steam-backlog-concierge"
}

variable "container_image" {
  description = "Container image URI in Artifact Registry for the ADK agent service."
  type        = string
}

variable "use_vertex_ai" {
  description = "When true, authenticate Gemini via Vertex AI IAM instead of GOOGLE_API_KEY."
  type        = bool
  default     = false
}

variable "enable_gcp_dlp" {
  description = "Enable Google Cloud DLP active PII redaction in logging and memory pipelines."
  type        = bool
  default     = true
}

variable "enable_model_armor" {
  description = "Enable Google Cloud Model Armor prompt sanitization guardrail."
  type        = bool
  default     = false
}

variable "model_armor_template_id" {
  description = "Optional Model Armor template ID when enable_model_armor is true."
  type        = string
  default     = ""
}

variable "steam_data_mode" {
  description = "Steam catalog data mode: synthetic (default demo) or live."
  type        = string
  default     = "synthetic"

  validation {
    condition     = contains(["synthetic", "live"], var.steam_data_mode)
    error_message = "steam_data_mode must be 'synthetic' or 'live'."
  }
}
