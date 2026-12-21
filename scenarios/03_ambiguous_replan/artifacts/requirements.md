# Requirements HITL Gate [AMBIGUOUS]

Initial request: Make the link service safer and better for enterprise users.
The words "safer" and "enterprise users" do not identify a security model,
controls, configuration, migration, or compatibility requirements.

## Structured clarifying questions

1. Safety: retain public-address and scheme restrictions and add a domain
   blocklist, add password-protected links, or both? How should blocklist
   domains and subdomains be matched and when should they be checked?
2. Authentication: which endpoints require X-API-Key, what happens with
   missing or invalid keys, and should redirects remain public?
3. Rate limits: which tiers exist, what are their relative budgets, and are
   buckets per key or per client?
4. TTL: is a maximum mandatory, what happens above it, and do omitted TTLs
   remain non-expiring or get an operator-selected default?
5. Audit: what request identifier and non-secret actor information should
   appear in HTTP headers and structured logs?

## Recorded decisions for this static scenario

Use configurable API keys, standard and enterprise tiers, public redirects
and health, an opt-in domain blocklist, a 30-day default maximum TTL, optional
default expiry, and request IDs. Password links are not included. Missing TTL
remains non-expiring unless configured. Invalid supplied keys are rejected on
protected routes. Preserve the existing batch API and analytics behavior.

These are pre-recorded decisions, not live inference from answers. Approve
only when they match the desired implementation. Editing this artifact
demonstrates hash drift; replay does not regenerate downstream content.
