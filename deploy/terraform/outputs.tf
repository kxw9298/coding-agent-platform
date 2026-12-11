output "pubsub_topic" {
  value = google_pubsub_topic.tasks.id
}

output "pubsub_subscription" {
  value = google_pubsub_subscription.worker.id
}

output "transcripts_bucket" {
  value = google_storage_bucket.transcripts.name
}

output "firestore_database" {
  value = google_firestore_database.sessions.name
}

output "secret_ids" {
  description = "Add a version to each, e.g. gcloud secrets versions add github-app-private-key --data-file=key.pem"
  value       = [for s in google_secret_manager_secret.platform : s.secret_id]
}
