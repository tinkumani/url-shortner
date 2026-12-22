# Production architecture blueprint

This is a proposed migration, not functionality deployed or validated in this
repository. Preserve existing API contracts, 302 redirects, destination
validation, human approvals and protected-test gates throughout the migration.

## Target architecture

```text
Clients -> ingress -> URL service -> Redis read-through cache
                           |             |
                           +----------> PostgreSQL 16
                           |
                           +-> asynchronous analytics handoff
                                  -> Kafka url.clicks.v1
                                  -> analytics consumer -> PostgreSQL
                                             |
                                             +-> durable DLQ -> replay

Operators -> OIDC identity -> signed approval service -> Temporal workflows
                              |                          |
                              +-> immutable audit store <-+
Temporal, service and consumers -> OpenTelemetry collector -> monitoring
Artifacts -> versioned object storage / Git; database -> backups + PITR
```

## 1. Persistent mappings: PostgreSQL 16 and Flyway

1. Define versioned Flyway migrations for mappings, unique short-code index,
   timestamps, expiry, click aggregates and event-deduplication records. Review
   constraints, indexes and transaction isolation against both service
   implementations; use expand/contract migrations for compatible deployments.
2. Provision highly available PostgreSQL 16, encrypted connections and storage,
   least-privilege service credentials, tested backups and point-in-time
   recovery. Keep migration credentials separate from application credentials.
3. Inventory and export H2/SQLite data, including aliases, expiry and committed
   click counts. Validate row counts, uniqueness and representative API
   responses in a staging import; reconcile before and after cutover.
4. Quiesce writes for the final delta or use a separately designed change-data
   capture strategy. Cut over behind a feature flag; retain a recoverable
   pre-cutover backup. Once PostgreSQL accepts new writes, rollback requires
   reverse synchronization or an approved recovery window, not simply
   switching the connection string back.

## 2. Shared cache and rate limits: Redis 7

Use Redis 7 as a read-through cache of mapping and expiry data; PostgreSQL
remains authoritative. Cache misses load from PostgreSQL, with bounded TTLs
no longer than the mapping's remaining lifetime. Invalidate or version entries
on writes and deletion; prevent stale cache fills from resurrecting an invalid
mapping. Do not cache a DNS validation result as authorization to redirect:
continue checking destinations at redirect time.

Replace local token buckets with an atomic Redis Lua script or equivalent
server-side operation using a shared clock, per-key/per-IP identities, expiry
and bounded state. Preserve the existing enterprise and standard tier
configuration and public redirect/health behavior. Rate-limit keys must not
contain raw credentials; derive opaque identifiers through an approved keyed
mechanism. Define Redis failover, eviction and partition behavior explicitly:
fail closed for protected endpoints when enforcement is unavailable, with
alerts and an operational recovery procedure. Validate quota accuracy under
concurrency and failover; asynchronous Redis replication alone does not ensure
strict global quotas during partitions.

## 3. Durable click analytics: Kafka and DLQ

Publish versioned events to `url.clicks.v1`, with a stable unique event ID,
code, event time and schema version; minimize personal data. Partition by code
where per-code ordering matters. Use a replicated Kafka cluster, TLS, ACLs,
producer idempotence, `acks=all` and appropriate minimum in-sync replicas.
Monitor replication, acknowledgement failures, lag and retention.

Consumers process batches at least once. In one PostgreSQL transaction, insert
event IDs into a deduplication table and update aggregates only for newly
inserted IDs; commit Kafka offsets only after that transaction commits.
Failures retry with bounded backoff. After the retry ceiling, publish the
original event and failure metadata to a durable DLQ, confirm its broker
acknowledgement before advancing the source offset, alert operators, and
provide an idempotent repair/replay consumer. Size retention and recovery
capacity for the outage objective. A DLQ preserves failed events for replay;
it does not mean they have already been counted.

**Zero-loss boundary:** the prototype's non-blocking in-memory queue can drop
events. An asynchronous handoff to Kafka still has a crash/loss window before
durable acknowledgement; Kafka and a DLQ alone cannot close it. A guarantee
that every completed redirect has a durable click requires a durable ingress
journal or broker acknowledgement *before* returning 302, plus backpressure or
failed requests when that durable store is unavailable. That changes redirect
latency and availability and conflicts with the current non-blocking redirect
governance. It requires explicit approval and an SLA change before adoption.
Until then, state the analytics loss window, measure drops and lag, and do not
claim zero-loss delivery.

## 4. Durable orchestration, approval and observability

- Model the existing DAG, synchronization barrier, bounded retries, drift
  invalidation and safe-stop as Temporal workflows. Put non-deterministic
  provider calls, test execution and file operations in idempotent activities;
  persist workflow history and configure timeouts, retry ceilings, worker
  permissions and disaster recovery.
- Authenticate reviewers with OIDC. Verify issuer, audience, signature,
  expiry and nonce; authorize the approver for the specific gate. Bind each
  decision to the run, stage, artifact digest, decision and expiry. Store a
  cryptographically signed approval record using a managed signing key, with
  key rotation and verification. Reapproval is required when the approved
  artifact changes; an OIDC login alone does not sign a decision.
- Store artifacts and audit evidence in access-controlled, versioned,
  retention-protected object storage, and anchor audit hashes externally.
  Keep the existing historical JSONL records unchanged. Temporal history is
  not a substitute for artifact versions, workspace recovery, database backups
  or tested rollback procedures.
- Export OpenTelemetry traces, metrics and structured logs through a collector.
  Correlate run, stage, request and event IDs; monitor gate failures, retries,
  approval latency, queue lag, DLQ age, redirect latency and error rates.
  Apply sampling, access controls and retention; exclude credentials, full
  URLs, provider prompts and unnecessary personal data.

## Migration and release gates

1. Establish baseline endpoint, latency, throughput, analytics-loss and
   recovery objectives. Provision isolated infrastructure and secret
   management; test backups and restores before migration.
2. Migrate and reconcile data, then introduce PostgreSQL and Redis behind
   independently reversible flags. Verify existing API, security and expiry
   contracts under concurrency and failover.
3. Shadow Kafka analytics without double-counting, compare against the
   existing committed counts, and exercise duplicate delivery, consumer
   crashes, DLQ replay, broker outage and retention exhaustion. Choose and
   document the loss/latency policy before enabling the new path.
4. Migrate orchestration with parallel, non-mutating workflow verification.
   Exercise approvals, stale-hash rejection, retries, workflow replay, artifact
   recovery and operator revocation before controlled cutover.
5. Canary each change, compare agreed SLOs and reconciliation totals, and
   roll back on failed gates. Record schema compatibility and data recovery
   steps for every release; do not overwrite historical run evidence.
