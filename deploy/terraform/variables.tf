variable "project_id" {
  description = "Project that hosts the platform's cloud resources (and usually the GKE cluster)."
  type        = string
}

variable "region" {
  description = "Region for the bucket and other regional resources."
  type        = string
  default     = "us-east1"
}

variable "cluster_name" {
  description = "Existing GKE cluster. It needs Workload Identity, Dataplane V2 (network policy enforcement), the Secret Manager add-on, and the agent-sandbox controller with its extension CRDs."
  type        = string
}

variable "cluster_location" {
  description = "Region or zone of the GKE cluster."
  type        = string
}

variable "platform_namespace" {
  description = "Namespace of the API and worker."
  type        = string
  default     = "agent-platform"
}

variable "sandbox_machine_type" {
  description = "Machine type of the gVisor sandbox nodes. With the template's requests (1 vCPU, 2 GiB), an n2-standard-16 fits about 12 sandboxes."
  type        = string
  default     = "n2-standard-16"
}

variable "sandbox_max_nodes" {
  description = "Upper bound for the sandbox node pool, per zone."
  type        = number
  default     = 10
}

variable "sandbox_use_spot" {
  description = "Run sandboxes on Spot VMs. A preempted run fails and can be triggered again, so this is usually worth it."
  type        = bool
  default     = true
}

variable "transcript_retention_days" {
  description = "How long agent session transcripts are kept. They contain code and prompts: align with your retention policy."
  type        = number
  default     = 30
}
