# Deployment documentation

These guides are for operators and contributors of the GrooveMap whole-stack
deployment: the Compose topology, production hardening, secrets, image
promotion, and stack-level validation. Service behavior is documented in each
service's own source repository. New here? Read the quick start first, then the
architecture overview.

## Start here

- [Run GrooveMap in your homelab](homelab.md): prerequisites, sizing, the one-command install, the staged first load, ports, reverse proxy, upgrades.
- [Quick start](quick-start.md)
- [Architecture](architecture.md)
- [Configuration](configuration.md)
- [Administration](admin-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Keeping catalog caches out of the auth Valkey](valkey-cache-isolation.md)

## Operations and assurance

- [Maintenance](maintenance.md): the current recommended set, secrets, backups and restore, upgrades
- [Release records](release-records.md): the dated promotion records, kept as written
- [Rollout log: the maintainers' reference host](rollout-log.md): every upgrade window on lux, the homelab server the sizing was measured on, with its plan and rollout record. Not needed to install or upgrade your own host.
- [Catalog reset and fresh ingest](catalog-reset.md): the one-off reset of imported data on lux, what is kept, rollback and proof.
- [PostgreSQL 18 to 19 upgrade](postgres-upgrade.md): `pg_upgrade --copy` of the dedicated stack's data into a new volume, verification, cutover, rollback and the dump/restore fallback, with rehearsed timings.
- [October 2026 operations console rollout](rollout-2026-10-operations-console.md): releasing and deploying the console redesign, the broker-stats retirement, source-routed triggers and role-based health ports.
- [Monitoring](monitoring.md)
- [Observability](observability.md)
- [Database resilience](database-resilience.md)
- [Graph backend continuity and rollback](graph-backend-continuity.md)
- [Docker security](docker-security.md)
- [Dockerfile standards](dockerfile-standards.md)
- [Transactional email live verification](transactional-email-verification.md)
- [Testing](testing-guide.md)
- [Performance](performance-guide.md)
- [Query performance baseline](query-performance-baseline.md) and the [2026-11-04 audit](query-performance-audit-2026-11-04.md)
- [Platform targeting](platform-targeting.md)
- [Usage examples](usage-examples.md)
- [Source-history provenance](extraction.md)
- [Extractor delivery](extractor-delivery.md): two-service compatibility, image provenance, adaptation and rollback.
- [Explore and Insights delivery](health-service-delivery.md): replacing only those two services with source-owner images, with guarded preparation and rollback.
