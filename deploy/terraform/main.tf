data "google_project" "this" {
  project_id = var.project_id
}

locals {
  # Workload Identity Federation for GKE: grant IAM roles straight to a
  # Kubernetes service account, with no Google service account in between.
  wi_pool = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${var.project_id}.svc.id.goog/subject"
  api     = "${local.wi_pool}/ns/${var.platform_namespace}/sa/agent-api"
  worker  = "${local.wi_pool}/ns/${var.platform_namespace}/sa/agent-worker"

  pubsub_agent = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-pubsub.iam.gserviceaccount.com"

  # Values are added out of band (gcloud secrets versions add), so they never
  # land in Terraform state.
  secrets = {
    "github-app-private-key"    = [local.worker]
    "github-webhook-secret"     = [local.api]
    "jira-webhook-secret"       = [local.api]
    "jira-api-token"            = [local.api, local.worker]
    "litellm-master-key"        = [local.worker]
    "mcp-gateway-client-secret" = [local.worker]
    "sandboxd-token"            = [local.worker]
  }
  secret_grants = merge([
    for name, members in local.secrets : {
      for member in members : "${name}|${member}" => { secret = name, member = member }
    }
  ]...)
}

# ---------------------------------------------------------------- sandbox nodes

# Node identity with only what nodes need: write logs and metrics, pull images.
resource "google_service_account" "sandbox_nodes" {
  account_id   = "agent-sandbox-nodes"
  display_name = "Coding agent sandbox nodes"
}

resource "google_project_iam_member" "sandbox_nodes" {
  for_each = toset([
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/artifactregistry.reader",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.sandbox_nodes.email}"
}

# Dedicated gVisor node pool. Scales to zero when no sandboxes exist. GKE adds
# the sandbox.gke.io/runtime=gvisor taint, so only gVisor pods land here.
resource "google_container_node_pool" "agent_sandbox" {
  name     = "agent-sandbox"
  cluster  = var.cluster_name
  location = var.cluster_location

  autoscaling {
    min_node_count  = 0
    max_node_count  = var.sandbox_max_nodes
    location_policy = "ANY" # best for Spot capacity
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  upgrade_settings {
    strategy        = "SURGE"
    max_surge       = 1
    max_unavailable = 0
  }

  node_config {
    machine_type    = var.sandbox_machine_type
    image_type      = "COS_CONTAINERD" # required for GKE Sandbox
    spot            = var.sandbox_use_spot
    service_account = google_service_account.sandbox_nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = { workload = "agent-sandbox" }

    sandbox_config {
      sandbox_type = "gvisor"
    }

    workload_metadata_config {
      mode = "GKE_METADATA" # pods never see the node's credentials
    }

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }
  }
}

# ---------------------------------------------------------------------- Pub/Sub

resource "google_pubsub_topic" "tasks" {
  name = "agent-tasks"
}

resource "google_pubsub_topic" "dead_letter" {
  name = "agent-tasks-dead-letter"
}

resource "google_pubsub_subscription" "worker" {
  name  = "agent-tasks-worker"
  topic = google_pubsub_topic.tasks.id

  ack_deadline_seconds         = 600 # the client extends leases while a run is going
  enable_exactly_once_delivery = true
  message_retention_duration   = "86400s"

  retry_policy {
    minimum_backoff = "30s"
    maximum_backoff = "600s"
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dead_letter.id
    max_delivery_attempts = 5
  }

  expiration_policy {
    ttl = "" # never expire
  }
}

# Keep dead letters around for inspection and replay.
resource "google_pubsub_subscription" "dead_letter" {
  name                       = "agent-tasks-dead-letter"
  topic                      = google_pubsub_topic.dead_letter.id
  message_retention_duration = "604800s"
}

# The Pub/Sub service agent forwards undeliverable messages to the dead-letter topic.
resource "google_pubsub_topic_iam_member" "dead_letter_publisher" {
  topic  = google_pubsub_topic.dead_letter.id
  role   = "roles/pubsub.publisher"
  member = local.pubsub_agent
}

resource "google_pubsub_subscription_iam_member" "dead_letter_subscriber" {
  subscription = google_pubsub_subscription.worker.id
  role         = "roles/pubsub.subscriber"
  member       = local.pubsub_agent
}

resource "google_pubsub_topic_iam_member" "api_publishes" {
  topic  = google_pubsub_topic.tasks.id
  role   = "roles/pubsub.publisher"
  member = local.api
}

resource "google_pubsub_subscription_iam_member" "worker_subscribes" {
  subscription = google_pubsub_subscription.worker.id
  role         = "roles/pubsub.subscriber"
  member       = local.worker
}

# --------------------------------------------------------- sessions and transcripts

resource "google_storage_bucket" "transcripts" {
  name                        = "${var.project_id}-agent-transcripts"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  lifecycle_rule {
    condition {
      age = var.transcript_retention_days
    }
    action {
      type = "Delete"
    }
  }
}

resource "google_storage_bucket_iam_member" "worker_transcripts" {
  bucket = google_storage_bucket.transcripts.name
  role   = "roles/storage.objectUser"
  member = local.worker
}

resource "google_firestore_database" "sessions" {
  name        = "agent-platform"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"
}

resource "google_project_iam_member" "worker_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = local.worker

  condition {
    title      = "agent-platform database only"
    expression = "resource.name.startsWith(\"projects/${var.project_id}/databases/${google_firestore_database.sessions.name}\")"
  }
}

# ---------------------------------------------------------------------- secrets

resource "google_secret_manager_secret" "platform" {
  for_each  = local.secrets
  secret_id = each.key

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_iam_member" "access" {
  for_each  = local.secret_grants
  secret_id = google_secret_manager_secret.platform[each.value.secret].id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value.member
}

# Note what is *not* granted: the sandbox namespace has no cloud identity at
# all. Sandboxes reach models through LiteLLM and tools through the MCP
# gateway, with short-lived credentials the worker mints per run.
