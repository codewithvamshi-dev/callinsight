variable "aws_region" {
  description = <<-EOT
    Region to deploy into. It must support Amazon Transcribe AND the Bedrock
    model you choose. us-east-1 and us-west-2 have the widest model coverage;
    pick us-east-1 unless you have a reason not to.
  EOT
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  type    = string
  default = "callinsight"
}

variable "environment" {
  type    = string
  default = "dev"
}

variable "owner_tag" {
  description = "Goes on every resource. Useful when you want to find what is costing you money."
  type        = string
  default     = "demo"
}

variable "data_bucket_name_override" {
  description = "Leave null to get <project>-<env>-data-<account>-<region>."
  type        = string
  default     = null
}

# ---------------------------------------------------------------- Transcribe

variable "transcribe_mode" {
  description = <<-EOT
    "standard"       - start_transcription_job. ~$0.024 per audio minute.
                       Speech to text + diarisation + PII redaction.
    "call_analytics" - start_call_analytics_job. ~$0.030 per audio minute.
                       Adds turn sentiment, talk time, interruptions, non-talk
                       time. Requires dual-channel audio with the agent on
                       channel 0.
    Start with "standard". Switch to "call_analytics" when you want the
    conversation metrics without paying an LLM to infer them.
  EOT
  type        = string
  default     = "standard"
  validation {
    condition     = contains(["standard", "call_analytics"], var.transcribe_mode)
    error_message = "transcribe_mode must be standard or call_analytics."
  }
}

variable "audio_layout" {
  description = <<-EOT
    "channel" - dual-channel (stereo) telephony recording, agent on channel 0,
                customer on channel 1. Exact speaker separation, no extra cost.
    "speaker" - mono recording; Transcribe infers who is speaking. Use only if
                your recording platform cannot give you dual-channel audio.
  EOT
  type        = string
  default     = "channel"
  validation {
    condition     = contains(["channel", "speaker"], var.audio_layout)
    error_message = "audio_layout must be channel or speaker."
  }
}

variable "language_code" {
  type    = string
  default = "en-US"
}

variable "redaction_output" {
  description = <<-EOT
    "redacted"                - Transcribe stores ONLY the redacted transcript.
                                The unredacted text never lands anywhere. This
                                is what a privacy review wants to hear.
    "redacted_and_unredacted" - both are stored. Only choose this if you have a
                                documented need and a tighter-access location
                                for the raw text.
  EOT
  type    = string
  default = "redacted"
}

variable "custom_vocabulary_name" {
  description = "Optional Transcribe custom vocabulary (Zelle, ACH, APR, product names). Create it first, then set the name here."
  type        = string
  default     = ""
}

# ------------------------------------------------------------------- Bedrock

variable "model_id" {
  description = <<-EOT
    First-pass model. Handles ~90-95% of calls.
    Verify what your account can actually call:
      aws bedrock list-inference-profiles --region <region> \
        --query 'inferenceProfileSummaries[].inferenceProfileId'
    Cross-region inference profiles (the "us." prefix) give you much better
    throughput headroom than a bare model id and cost the same.
  EOT
  type        = string
  default     = "us.anthropic.claude-3-5-haiku-20241022-v1:0"
}

variable "escalation_model_id" {
  description = <<-EOT
    Second-pass model, used only when the first pass returns low confidence or
    raises a compliance flag (~5-10% of calls). Set equal to model_id to turn
    two-tier routing off.
  EOT
  type        = string
  default     = "us.anthropic.claude-sonnet-4-20250514-v1:0"
}

variable "enable_escalation" {
  type    = bool
  default = true
}

variable "confidence_floor" {
  description = "Below this self-reported confidence the call goes to the human review queue."
  type        = number
  default     = 0.6
}

# ------------------------------------------------------------------ Lifecycle

variable "audio_retention_days" {
  description = <<-EOT
    Days before raw call audio is deleted. Audio is the expensive, sensitive,
    least-reused artefact in the system - the transcript and the structured
    record are what anyone actually queries. Set to 0 to keep audio forever.
    Real retention is a legal decision; see docs/ARCHITECTURE.md.
  EOT
  type        = number
  default     = 30
}

variable "transcript_retention_days" {
  type    = number
  default = 180
}

# ----------------------------------------------------------------- Operations

variable "alert_email" {
  description = "Gets pipeline failure alarms. Leave empty to skip the subscription (you can add it in the console later)."
  type        = string
  default     = ""
}

variable "compliance_email" {
  description = "Gets a notification for every call with a regulatory flag. Falls back to alert_email."
  type        = string
  default     = ""
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "lambda_memory_mb" {
  type    = number
  default = 512
}

variable "max_poll_attempts" {
  description = "Transcribe polls at 20s intervals. 60 = give up after ~20 minutes."
  type        = number
  default     = 60
}

variable "cors_origin" {
  description = "Set to your dashboard's origin in production. '*' is fine while the API is protected by the shared key only."
  type        = string
  default     = "*"
}

variable "reserved_concurrency" {
  description = <<-EOT
    Caps concurrent executions of the Bedrock-calling Lambda. This is your
    spend brake and your throttle guard in one: with 200 AWS credits you do not
    want a misconfigured loop invoking Bedrock 1,000 times in parallel.
    -1 disables the cap.
  EOT
  type        = number
  default     = 10
}
