# Copy into a dedicated staging IaC repository after review.
# Configure an isolated state backend separately before init.
# No DNS record, connector token output, Access change or existing tunnel import.
terraform {
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.8"
    }
  }
}
variable "account_id" {
  type = string
}
resource "cloudflare_zero_trust_tunnel_cloudflared" "staging" {
  account_id = var.account_id
  name       = "factory-staging-example"
  config_src = "cloudflare"
}
resource "cloudflare_zero_trust_tunnel_cloudflared_config" "staging" {
  account_id = var.account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.staging.id
  config = {
    ingress = [{ service = "http_status:404" }]
  }
}
