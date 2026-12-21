# SDLC Governance Rules

## Architecture Approval

- Do not create or modify application code until an `ARCHITECTURE.md` or
  `IMPACT_ANALYSIS.md` has been reviewed and explicitly approved by the human
  operator.
- If approval is missing or unclear, stop before implementation and request
  approval. An architecture artifact is a plan, not approval by itself.
- After approval, limit changes to the files listed in the approved task
  decomposition. Do not remove or weaken existing tests to make a change pass.

## Workspace Paths

- Keep work inside the repository workspace and use relative paths.
- Use `./orchestrator` for orchestrator project files and `./target_service`
  for the service being analyzed or changed.
- Do not use filesystem-root paths such as `/orchestrator` or `/target_service`.

## Security and Reliability

- Use `302 Found` for URL-shortener redirects; do not use `301` because
  permanent redirects can bypass analytics tracking through browser caching.
- Validate external URLs before fetching or redirecting: allow only intended
  schemes (HTTPS by default), reject `javascript:` and `file:` URLs, and block
  loopback, private, link-local, and other non-public IP destinations. Account
  for DNS resolution and re-check resolved addresses to mitigate SSRF and
  rebinding risks.
- Keep analytics writes off the redirect hot path. Dispatch them
  asynchronously or through a non-blocking queue so analytics failures or
  latency do not delay the redirect response.
- Never hardcode credentials, API keys, or secrets. Read required credentials
  from approved environment or secret-management configuration.

## Traceability and Validation

- Preserve existing behavior unless an approved requirement explicitly changes
  it. Link implementation and tests to the relevant requirements.
- Run the narrowest relevant tests after changes and report failures and
  limitations accurately.
