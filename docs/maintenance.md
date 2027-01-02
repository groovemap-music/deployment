# Maintenance guide

Maintenance in this repository means promoting immutable service images,
updating Compose topology and pinned infrastructure images, rotating runtime
configuration, and preserving recoverability. Service source and Dockerfiles
remain in their owning repositories.

## Routine repository maintenance

Before review, run the credential-free gate:

```bash
mise install
just setup
just check
```

Dependabot proposes dependency and workflow updates. Review lockfile changes,
upstream release notes, license changes, and the complete Compose render before
merging.

## Promote a service release

1. Confirm that the owning source repository released the intended `v*` tag.
2. Resolve the **multi-arch index digest** the release tag points to, never a per-platform manifest
   digest, and confirm the index lists `linux/amd64` and `linux/arm64`:
   `docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | python3 scripts/check-images.py --index-platforms`
   prints the platforms and exits non-zero for a single-platform manifest or an index that lacks one.
   Record the platforms in `RELEASED_IMAGE_PLATFORMS` beside the digest; `just check` refuses a pin
   whose recorded platforms miss either.
3. Change the image's digest in `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py`, with its release tag and
   platforms, and run `just check`. Do not edit the `*_IMAGE` line in `.env` by hand: `just env-init` moves
   every `*_IMAGE` line back to that table, so a hand promotion is undone by the next upgrade, and `just deploy`
   refuses digests that are not the reviewed ones for external stores.
4. Run `just env-init` to write the reviewed digest into the environment's untracked `.env`, then `just config`
   and, for production, `just config-prod`.
5. Review the rendered diff and rollback digest.
6. Obtain approval for the target environment.
7. Apply the reviewed Compose change (`just deploy`) and verify health.

Never replace a digest with `latest` or a tag-only reference. Do not add a
sibling build context to this repository.

The October 2026 console, broker-stats, trigger-source and health-port releases
are coupled and have their own ordering constraints; release and roll them out
with [the October 2026 operations console rollout](rollout-2026-10-operations-console.md).

### Paired release floors

`PAIRED_IMAGE_FLOORS` in `scripts/check-images.py` ties releases that only work together, and
`just check` refuses a reviewed set that breaks a pair. One row is `discogs-sql-loader` `0.5.0`, the first
release that writes `purge_vetoed` (`gm-discogs-sql-loader-gna2`), with `database-schema` `0.8.0`, the first
that has the column. The other is `musicbrainz-sql-loader` `0.6.0` with `database-schema` `0.9.0`: that loader
writes `purge_vetoed` and its hash `ON CONFLICT` target is the only key from `v0.9.0`. Without that schema the loader declines the latch and reports degraded. Filling in
only one of the two is refused; `UNRELEASED` on both leaves a pair inert.

## Wave-2 image promotion (identity and activity)

The native-identity and first-party-events program
([ADR 0009](https://github.com/groovemap-music/design/blob/main/docs/adr/0009-native-identity-and-provider-aliases.md),
[ADR 0010](https://github.com/groovemap-music/design/blob/main/docs/adr/0010-first-party-events-consent-and-deletion.md))
changed both `catalog-api` and `database-schema`. Both releases are now cut:
`database-schema` `v0.3.0` and `catalog-api` `v0.2.0` first carried the identity and
activity work. `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py` now records
`database-schema` `v0.6.0` and `catalog-api` `v0.6.0`, and those manifest digests are
recorded as reviewed there and in
[Recorded release digests](#recorded-release-digests) below.

Recording a digest as reviewed is not an instruction to deploy it. Applying
either image to a live environment is a separate operator step: follow
[Promote a service release](#promote-a-service-release) above to update the
target environment's `.env` and obtain approval for that environment.

## Per-source extractor cutover

`extractor-discogs` and `extractor-musicbrainz` consume separate, source-owned
images. `DISCOGS_INGESTION_IMAGE` promotes `discogs-ingestion` and
`MUSICBRAINZ_INGESTION_IMAGE` promotes `musicbrainz-ingestion`. The retired
combined `catalog-ingestion` image and its single `CATALOG_INGESTION_IMAGE`
variable no longer exist. The per-source entrypoints take no `--source`
argument, and the MusicBrainz container no longer polls Discogs health: the two
sources ingest concurrently with no cross-container ordering, lock, or mutual
exclusion. Compose service names, container names, hostnames, the `8000` health
port, data volumes, exchanges, queues, and durable state markers are unchanged
by the split, which is what makes a source-local rollback possible.

The environment `.env` is untracked and is the only place real image values
live. Every value in it must be an immutable `@sha256:<manifest-digest>`
reference; a tag, `latest`, or a floating reference is not a deployment input
and is not a rollback target.

Cut over **one source at a time**, and never run an old and a new producer for
the same source against production exchanges at once — duplicated data and
completion events make parity evidence ambiguous and burn retry budgets.

1. Rehearse the new image against an isolated broker with source-matching
   consumers; compare fixtures, exchange and queue declarations, completion
   ordering, marker restart, health, trigger, and shutdown behavior.
2. Stop that source's extractor and confirm it is no longer publishing.
3. Record the currently deployed digest for that source as the rollback target.
4. Set only that source's variable in `.env` to the new manifest digest.
5. Run `just config` and `just config-prod`, and review the rendered diff.
6. Obtain approval, start the service, and verify health and its consumers.
7. Only then begin the other source's cutover.

Rollback is source-local. Quiesce the new producer for the affected source,
retain its data volume and durable state marker, then restore the recorded
known-good digest for that source alone. A Discogs rollback does not stop
MusicBrainz, or vice versa, unless an independent incident calls for both.

### Recorded release digests

The tables in this section are the per-source cutover records and keep the versions they were written for.
The current reviewed index digests are in `scripts/check-images.py`, and the latest promotion record is
[the 2027-01-01 release set](#promotion-of-the-2027-01-01-release-set-2027-01-01).

Reviewed per-source producer images (Discogs `v0.4.0`, MusicBrainz `v0.3.0`):

| Variable | Image | Manifest digest |
| --- | --- | --- |
| `DISCOGS_INGESTION_IMAGE` | `ghcr.io/groovemap-music/discogs-ingestion` | `sha256:881d8f96842e17fa9dc3f2d43fab1a18abcee664e5bc2ec0374b45f09cceaa8d` |
| `MUSICBRAINZ_INGESTION_IMAGE` | `ghcr.io/groovemap-music/musicbrainz-ingestion` | `sha256:7599975c51429dc5bbfa30a9e55a28bed6fd1afef8f3a9a5dfd7c0286d4da89a` |

Matching consumer and schema images (Discogs SQL loader `v0.4.5` and graph enricher `v0.6.1`;
MusicBrainz graph enricher `v0.4.0` and SQL loader `v0.5.0`; `database-schema` `v0.7.0`; see
[the reset release set promotion](#promotion-of-the-reset-release-set-2026-11-05)):

| Variable | Image | Manifest digest |
| --- | --- | --- |
| `DATABASE_SCHEMA_IMAGE` | `ghcr.io/groovemap-music/database-schema` | `sha256:da6e53bb865f3172161e07fcca34d8fecef587facdf566ae6efff378e9ebc771` |
| `DISCOGS_SQL_LOADER_IMAGE` | `ghcr.io/groovemap-music/discogs-sql-loader` | `sha256:dc74e541b444a943f0e155fc07dd779047ab74f892e9074478eee954e0fe434f` |
| `DISCOGS_GRAPH_ENRICHER_IMAGE` | `ghcr.io/groovemap-music/discogs-graph-enricher` | `sha256:0e24f5dc94a6f5d58da35cfe351b877f137e6d928f0b485c4eb64ca22513c1ee` |
| `MUSICBRAINZ_SQL_LOADER_IMAGE` | `ghcr.io/groovemap-music/musicbrainz-sql-loader` | `sha256:2de906859c354f5a69ffa3eca20febe51fa4eb043857c3b6b83287b67c63b809` |
| `MUSICBRAINZ_GRAPH_ENRICHER_IMAGE` | `ghcr.io/groovemap-music/musicbrainz-graph-enricher` | `sha256:e9fb87302678e4d8b3f681f9db4a509f2ed0eba0fb2378a8da18f846fd979057` |

Reviewed catalog API image (`v0.7.0`):

| Variable | Image | Manifest digest |
| --- | --- | --- |
| `CATALOG_API_IMAGE` | `ghcr.io/groovemap-music/catalog-api` | `sha256:143d5dd329adfe42a2ba9fe8785df45430603e07aac807af0cc8471263ec927a` |

Reviewed console (`v0.3.0`), explorer (`v0.3.2`) and analytics (`v0.6.0`) images:

| Variable | Image | Manifest digest |
| --- | --- | --- |
| `OPERATIONS_CONSOLE_IMAGE` | `ghcr.io/groovemap-music/operations-console` | `sha256:1d9e480b0404434a48e394d7e062d3f54eff25ac48a6a8d45ba015833b11d691` |
| `GRAPH_EXPLORER_IMAGE` | `ghcr.io/groovemap-music/graph-explorer` | `sha256:da5b49f70a2d8fdd0c6254e6cf9de2b7c20da79ce90d8922a8349aff068a9fb8` |
| `ANALYTICS_ENGINE_IMAGE` | `ghcr.io/groovemap-music/analytics-engine` | `sha256:000a053102c52f377a9f6ff2edd492c205fbb1973d55fcad168ecc7abb81d031` |

`scripts/check-images.py`'s `RELEASED_IMAGE_DIGESTS` is the authority for every entry above.

The 2026-10-31 release review resolved its changed entries from their released
tags for `linux/amd64` (the platform published by these workflows). At that
time, the recorded rollback targets were the previous index digests:
`DISCOGS_SQL_LOADER_IMAGE`
`sha256:dfa00f9ee24d9fab6212b02a272486f70490b741e9556edf0b2fd2c793f3393c`,
`DISCOGS_GRAPH_ENRICHER_IMAGE`
`sha256:933df432732e8f1b863f1b3e3945ff0619a141e1708889a05f9f4dcf2003335b`,
and `CATALOG_API_IMAGE`
`sha256:b236b3ac805e4e92f7d9cc889d0e15d966a293d764af860d02c46b15efc9c5cb`.
Later image promotions below record their current rollback pins.

These are records of what was published, not an instruction to deploy. Verify a
digest against the registry before promoting it, and re-resolve it for any
platform other than the one the release workflow published.

### Promotion of the 2027-01-01 release set (2027-01-01)

Five images move on top of [the 2026-12-27 promotions](#promotion-of-musicbrainz-graph-enricher-v080-2026-12-27), which stay
otherwise as recorded. Each digest is the multi-arch index, re-read from GHCR on 2027-01-01 as the sha256 of the raw index
(`docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | shasum -a 256`), without pulling an image.
Every index lists `linux/amd64` and `linux/arm64`, and on both `org.opencontainers.image.version` equals the tag and
`org.opencontainers.image.revision` equals the source revision below. Nothing was pulled, and nothing was deployed: this
changes what the repository recommends.

| Image | Reviewed digest | Source revision | Previous pin and rollback |
| --- | --- | --- | --- |
| `discogs-sql-loader:v0.8.2` | `sha256:49a8f5dd8e43f3748db3364908d37fccdd69e19d516e704f5124472582b593ec` | `318c8aa0d7dc787c2a1b67a460a3c0a252eaa735` | `v0.8.1` — `sha256:6e3c70874b3035b126ba38c5c1ce88bedeab9d680f7f2161fb172c4140aa76c4` |
| `discogs-graph-enricher:v0.11.3` | `sha256:0f249b74aeed2163c510a14e501d2f84c6bccda4b0137fc27e96dbfb9c49164d` | `f06c93805b24c59354817f398c817157516d68ea` | `v0.11.2` — `sha256:c04b27ff948d8a6c79fb740dc011286d054eb2c26c9a2c9a2ac279e5723e0e96` |
| `musicbrainz-graph-enricher:v0.8.1` | `sha256:dbf4524e3ce17fc51e1e35f1341bac41e10c3e28f0563bb6f9018b72ad1c4008` | `23fb8afb005d19f5c50629ce284abe7e5f38f01b` | `v0.8.0` — `sha256:1604e1a6d51debfb7b8b12745aa87dccb6c1ef246e6f0a9b5e4a9e868ab9c8d7` |
| `musicbrainz-sql-loader:v0.11.0` | `sha256:39172be319e96f0d563357cf1d9e7352b6d68e51cf22b5144991d0d368f0dd9a` | `f0e22c5bddab249486a17295cb31988e924dd337` | `v0.10.0` — `sha256:4db26861897d7361d5e3d1476fe47198429069dcb0cceeea0a28ea725ee2e0fd` |
| `postgres:v19.0.5` | `sha256:80378c04e3f7426f8e51217b4607abcdd0303ef3056e544108c6a3fc43276748` | `69d1aa15832714be4b3081cd09ce7d056d130b7c` | `v19.0.3` — `sha256:58daa94571f78c5a787a5bf5be7f1e54f50b64637265ddfa5ee887d2236ab5d4`, **only from a backup** (see [pgvector](#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded)) |

The four services carry the fix for a long outage and `urllib3` 2.8.1. Until now, about 17 hours of a store being down with one
delivery in flight (about 10 minutes with 100 in flight) overflowed the retry delay at the 1025th failure in a row, left the
message unsettled and dropped the batch the engine had taken. Now the delay stays at its 60 s cap. The fix needs only a redeploy of each service; every previous pin above keeps the bug.

**Every release in between was read** (`discogs-sql-loader` `v0.8.2`, `discogs-graph-enricher` `v0.11.3`,
`musicbrainz-graph-enricher` `v0.8.1`, `musicbrainz-sql-loader` `v0.11.0`, `postgres` `v19.0.4` and `v19.0.5`; `v19.0.4` was never published).
The breaking changes and how this deployment handles each:

| Release | Breaking change | Handled |
| --- | --- | --- |
| `musicbrainz-sql-loader` `v0.11.0` | **A database without the loader's tables stops it at start-up** (exit 1, naming what is missing), and holds consumption at run time. `v0.10.0` dead-lettered records instead. | **Paired floor** (new): needs `database-schema` `0.19.0`, which the reviewed set already has. |
| `musicbrainz-sql-loader` `v0.11.0` | **A record without `sha256` is dead-lettered** (`ValidationError`), and a record without `dump_version` never replaces a row that has one, so an older producer's updates are acknowledged and skipped without an error. | **Paired floor** (new): needs `musicbrainz-ingestion` `0.4.0`. The reviewed `v0.6.1` is newer. |
| `musicbrainz-sql-loader` `v0.11.0` | **`POSTGRES_PORT`, or the port in `POSTGRES_HOST`, must be a whole number from 1 to 65535, or blank (5432).** `abc` used to become 5432 silently. `discogs-sql-loader` `v0.8.2` checks the same. | **Not applicable to the stack:** Compose sets `POSTGRES_HOST: postgres` and no port. Check an override or a shared `.env` that sets `POSTGRES_PORT`. |
| `musicbrainz-sql-loader` `v0.11.0` | **The first load rewrites every entity row once** (each row's `data` gains `_children_sha256`), so the four entity tables can take up to about their current size again on disk, and the rewrite goes through the WAL. | **Docs.** See [the first two loads](#the-first-two-loads-of-the-2027-01-01-set). |
| `discogs-graph-enricher` `v0.11.3` | **The first import re-projects every artist, label, master and release once** (`PROJECTION_VERSION` is 2), with all their prunes: the write cost of a full load. | **Docs.** See [the first two loads](#the-first-two-loads-of-the-2027-01-01-set). |
| `discogs-graph-enricher` `v0.11.3`, `musicbrainz-graph-enricher` `v0.8.1` | **`NEO4J_TLS_ENABLED` and `NEO4J_TLS_VERIFY` are parsed strictly.** `true`, `1`, `yes`, `on`, `false`, `0`, `no`, `off` in any case; unset or blank keeps the default. `on` used to be ignored and left Bolt in plaintext, so it now turns TLS on; any other value stops the service at start-up. | **Not applicable to the stack:** Compose passes neither. Check an override or environment that sets either before the upgrade. |
| `discogs-graph-enricher` `v0.11.3` | `MEMBER_OF` and `SUBLABEL_OF` edges carry which end lists them, and a Discogs prune deletes one only when no flag is left. Existing edges get their flags during the first import. | **Docs only.** Readers match the edges by type. The MusicBrainz enricher `v0.8.1` re-pins its statements to this release; `v0.8.0` keeps working beside it. |
| `discogs-graph-enricher` `v0.11.3` | Needs `discogs-ingestion` `v0.6.1` or newer for `DISCOGS_RELOAD_VERSION` (a re-import); `v0.6.0` is enough for the records. | **Paired floor unchanged** (`0.6.0`). The reviewed `v0.6.1` meets both. |
| `discogs-sql-loader` `v0.8.2`, `musicbrainz-graph-enricher` `v0.8.1` | None beyond the outage fix and `urllib3`. | Nothing. |
| `postgres` `v19.0.5` | **pgvector goes from `0.8.7` to `1.0.0`, and `ALTER EXTENSION vector UPDATE` has no downgrade script.** HNSW iterative scans are on by default and the IVFFlat default `probes` is `sqrt(lists)`. | **Docs:** [the pgvector update](#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded). PostgreSQL stays 19.0, so there is no `pg_upgrade`. |

**Paired floors.** Two rows are added to `PAIRED_IMAGE_FLOORS`, none relaxed: `musicbrainz-sql-loader` `0.11.0` needs
`database-schema` `0.19.0` and `musicbrainz-ingestion` `0.4.0`. Before `v0.11.0` the schema was a probe that logged a disabled guard;
now it is a hard start-up check. `just check` refuses a reviewed set that breaks either.

#### The first two loads of the 2027-01-01 set

`discogs-graph-enricher` `v0.11.3` and `musicbrainz-sql-loader` `v0.11.0` each rewrite everything once, in different stores
(Neo4j for the Discogs graph, PostgreSQL for the MusicBrainz entities). **Do not let the two first loads overlap:** start the second
when the first has drained its queues and the disk has settled, so the write load and the disk need of one do not add to the other.

- **`musicbrainz-sql-loader` `v0.11.0` needs `database-schema` `v0.19.0` and `musicbrainz-ingestion` `v0.4.0` or newer** (the reviewed
  `v0.6.1` is newer). Apply the schema with the loaders stopped; the loader exits 1 naming what is missing otherwise.
- **Disk for `musicbrainz-sql-loader`.** The first load rewrites every row of `musicbrainz.artists`, `labels`, `releases` and
  `release_groups`. An update writes a new row version and leaves the old one until vacuum, so those four tables can take up to
  about **their current size again** on the PostgreSQL volume, plus that rewrite in the WAL, until autovacuum reclaims it. Vacuum
  makes the space reusable but does not return it to the operating system. Before the first load, measure those four tables
  (`SELECT pg_size_pretty(sum(pg_total_relation_size(c.oid))) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'musicbrainz' AND c.relname IN ('artists', 'labels', 'releases', 'release_groups');`) and compare with free disk.
  The release notes give no absolute number, and nothing here measured one. The disk floor stays as it is.
- **`discogs-graph-enricher` `v0.11.3`.** The first import after the release logs "Re-projecting unchanged records an older
  projection wrote" and writes every artist, label, master and release again, as a full load would; later imports skip unchanged
  records. Existing `MEMBER_OF` and `SUBLABEL_OF` edges get their flags in the same import. The release notes give no disk figure.
- **Order against the MusicBrainz enricher.** Coming from before `musicbrainz-graph-enricher` `v0.7.0`, start it and let its startup
  split finish **before** `discogs-graph-enricher` `v0.11.3` runs that re-projection. From `v0.8.0` the two run beside each other in either order.
- **`discogs-sql-loader` `v0.8.2` and `musicbrainz-graph-enricher` `v0.8.1` rewrite nothing extra.**

#### `postgres` `v19.0.5`: pgvector 0.8.7 to 1.0.0 cannot be downgraded

This is the one step in this promotion that cannot be undone in place. `v19.0.5` is the first published release with pgvector
`1.0.0` (`v19.0.4` was never published: its `linux/arm64` build failed), and `v19.0.3` ships `0.8.7`. The image swap is harmless on its own:
the existing vectors and HNSW indexes keep working until the extension is updated. **The extension update has no downgrade script.**
Going back means restoring the backup under `v19.0.3`. In this order, on an existing database (a new one needs nothing):

1. **Back up first**: `pg_dumpall`, or a copy of the stopped data directory. Check that you can read it back.
2. **Swap the image**: pin the `v19.0.5` index digest, never the tag. `just env-init` writes it into `.env`, then `just deploy`.
   PostgreSQL stays 19.0, so there is no `pg_upgrade` and no data migration.
3. **Update the extension in every database that has it.** List them with `SELECT datname FROM pg_database WHERE datallowconn;`,
   connect to each and run `ALTER EXTENSION vector UPDATE;`. `template1` counts when it has the extension; otherwise new databases
   are created with the old version.
4. **Check the version** in each: `SELECT extversion FROM pg_extension WHERE extname = 'vector';` must read `1.0.0`.
5. **No `REINDEX` is needed.** The update script only adds `vector_dims(sparsevec)`, and pgvector's notes name no index format change.
   The image's collation proof confirms it on an index built under the previous image: the same ten nearest neighbours after the
   update, the index valid, and a new row taking. That proof ran in the source repository; nothing here reran it.

What behaves differently, only for queries that order by distance: HNSW iterative index scans are on by default, which can slow a
query with a distance filter (rewrite it with a materialized CTE and the filter outside, or run
`ALTER DATABASE <name> SET hnsw.iterative_scan = off;`), and the IVFFlat default `probes` is now `sqrt(lists)`
(`ALTER DATABASE <name> SET ivfflat.probes = 1;` restores the old value).

**The PostgreSQL 18 to 19 upgrade still runs `v19.0.3`.** `just pg-upgrade` pins `v19.0.3`, the image whose pgvector matches the
`0.8.7` an 18 cluster holds, and its extension check and rehearsal were proven with that pair. After its cutover, follow the steps
above (`just env-init` then moves `POSTGRES_IMAGE` to `v19.0.5`). See [the upgrade runbook](postgres-upgrade.md).

### Promotion of musicbrainz-graph-enricher v0.8.0 (2026-12-27)

`musicbrainz-graph-enricher` moves from `v0.7.0` to `v0.8.0` (`brainzgraphinator`) on top of
[the 2026-12-26 release set](#promotion-of-the-2026-12-26-release-set). It fixes a data-loss bug in `v0.7.0`: see
[Known issue fixed](#known-issue-fixed-by-v080-the-withdrawal-sweep-removed-data-the-dump-still-had). The digest is the
multi-arch index, re-read from GHCR on 2026-12-27 as the sha256 of the raw index (`docker buildx imagetools inspect --raw
ghcr.io/groovemap-music/musicbrainz-graph-enricher:v0.8.0 | shasum -a 256`), without pulling the image. The index lists
`linux/amd64` and `linux/arm64`, and on both `org.opencontainers.image.version` is `v0.8.0` and
`org.opencontainers.image.revision` is the source revision below, which is the commit the tag points to. The image runs as `1000:1000`.

| Image | Reviewed digest | Source revision | Previous pin and rollback |
| --- | --- | --- | --- |
| `musicbrainz-graph-enricher:v0.8.0` | `sha256:1604e1a6d51debfb7b8b12745aa87dccb6c1ef246e6f0a9b5e4a9e868ab9c8d7` | `2b648a5c26e02ace08d956be0733ac6acf945391` | `v0.7.0` — `sha256:d1aee0854b99d6824ff96031e78767014d9eee0f6d0806c3cc8ce582513648ff` |

**Every release in between was read** (`v0.8.0`; its notes cover the upgrade from `v0.7.0`). The breaking changes and how this
deployment handles each:

| Release | Breaking change | Handled |
| --- | --- | --- |
| `v0.8.0` | **The withdrawal sweep runs only for a dump the service applied in full.** Every dead letter is persisted per stream and refuses that stream's sweep until a clean newer dump; the signal's `record_counts` must match what was applied (a shortfall requeues up to 3 times, then refuses; none at all is refused); a sweep that would withdraw more than `MB_WITHDRAWAL_MAX_SHARE` of a stream's nodes or relationships, and more than `MB_WITHDRAWAL_SHARE_FLOOR` of them, is refused. A refusal withdraws nothing and reports `unhealthy` with the stream under `withdrawal_blocked`. | **Compose, docs and a paired floor.** The three settings are passed through (below). What `unhealthy` means and what to do is in [Reading `withdrawal_blocked`](#reading-withdrawal_blocked). |
| `v0.8.0` | **Records without a usable `dump_version` are dead-lettered** (`ContractViolation`, absent, null or not `YYYYMMDD` or `YYYYMMDD-HHMMSS`) and block the stream's sweep. | **Paired floor** (new): needs `musicbrainz-ingestion` `0.4.0`, the first that stamps it on every builder. The reviewed `v0.6.1` does. |
| `v0.8.0` | **No MusicBrainz relationship touches an ambiguous artist** (one Discogs id given to two MusicBrainz entities); new health counter `relationships_skipped_ambiguous`. | **Docs only** (reader-side). The edges return once a newer dump links the node. |
| `v0.8.0` | **The startup split marks what it cannot attribute:** the plain `MEMBER_OF` edge it leaves carries `mb_created: true` until the Discogs enricher next writes either artist. | **Docs.** A graph `v0.7.0` already split has no marks. Lux never ran `v0.7.0`: it goes from `v0.6.1` to `v0.8.0`, so its split runs under `v0.8.0` and marks. See [Order against `discogs-graph-enricher`](#order-against-discogs-graph-enricher) and [the lux plan](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set). |
| `v0.8.0` | **Neo4j schema rights and more store:** four uniqueness constraints created at startup (`CREATE CONSTRAINT ... IF NOT EXISTS`, database `neo4j`) and one ledger node per applied record; about 2.5 GB for a 10 million record dump, and the batched path writes about 9 % fewer records per second. | **Not applicable for rights:** the stack runs `neo4j:2026.11.0-community`, whose one user can create constraints (Enterprise needs the `architect` role; not tested on Enterprise). **Docs for the disk** ([below](#disk-and-speed)). |
| `v0.8.0` | **New settings `MB_WITHDRAWAL`, `MB_WITHDRAWAL_MAX_SHARE`, `MB_WITHDRAWAL_SHARE_FLOOR`;** an invalid value of any stops startup with exit status 2. | **Compose.** `docker-compose.yml` passes `${MB_WITHDRAWAL:-true}`, `${MB_WITHDRAWAL_MAX_SHARE:-0.05}` and `${MB_WITHDRAWAL_SHARE_FLOOR:-100}`, the image's own defaults, so an unset **or empty** `.env` value gives the default and never reaches the image blank. `scripts/check-compose.sh` renders each unset, empty and set, on the development and production stacks. [Configuration](configuration.md#brainzgraphinator) documents them. |

**Paired floor.** One row is added to `PAIRED_IMAGE_FLOORS`, none relaxed: `musicbrainz-graph-enricher` `0.8.0` needs
`musicbrainz-ingestion` `0.4.0`. From `v0.4.0` every record builder stamps `dump_version` and `extraction_complete` carries
`record_counts` for all four streams, also when a run resumed; `v0.3.0` and older stamp none, so every record would be
dead-lettered and no sweep would ever run. No row for `database-schema` or Neo4j: the constraints are created by the service itself.

#### Before the upgrade

Do these in order; the release notes checked each step against the code of `v0.8.0`, `v0.7.0` and `musicbrainz-ingestion`.

1. **Producer.** `musicbrainz-ingestion` `0.4.0` or newer (the reviewed `v0.6.1` is). Older: upgrade it and let one full dump run first.
2. **Between dumps, with the queues drained.** Wait until `v0.7.0` has handled the `extraction_complete` of the dump in flight, so
   one release applies each dump from start to end, then stop `brainzgraphinator` and start `v0.8.0`. A dump that `v0.7.0`
   partly applied is counted short by `v0.8.0` and its sweep is refused (`record_count_shortfall`): see below.
3. **Check the dead-letter queues first** (`groovemap-musicbrainz-brainzgraphinator-<stream>` and its `.dlq`; RabbitMQ management
   UI, Get messages with "Nack message requeue true", and look for `dump_version` in the payloads):
   - **Never replay a dead letter that has no `dump_version`.** It fails again as a `ContractViolation` and blocks the next sweep.
     Only a producer older than `0.4.0` sends them, so none are left once a dump from `0.4.0` or newer has been applied and the queues are empty.
   - **Dead letters that carry a `dump_version` are safe to replay:** a record older than its node's stamp is skipped and counted in `records_skipped_older`.
   - Discarding a dead-letter queue loses those records' updates from that dump. If that is the dump in flight, its sweep is refused
     (`record_count_shortfall`) and the next dump, which resends every record, repairs it.
4. **Disk and speed.** Check free space for 3 GB or more on the Neo4j volume. The 2.5 GB for the ledger is an extrapolation: it was measured
   at 2 million markers (about 183 to 250 bytes each) and scaled to 10 million, and the 9 % slowdown was measured once on one machine
   (200,000 artist records, a 6-CPU Mac, Neo4j Community in Docker). Treat both as estimates, not measurements of this host.
5. **The first complete dump: consider `MB_WITHDRAWAL=log-only`.** This sweep checks things `v0.7.0` never did and no one has seen them run
   against this graph. `log-only` runs every check and logs, at error level, the refusal the sweep would make with its counts or, at
   warning level, what it would withdraw. Read that log, then set `MB_WITHDRAWAL=true` (or remove the line) and restart before the next dump
   completes. A log-only dump is **not swept**: it changes neither the graph nor the state nodes, so stale MusicBrainz data stays one dump
   longer, and the next dump sweeps what both would have. Dead letters and ledger markers are recorded in every mode. `false` skips the sweep
   altogether. This is the operator's decision: compose's default stays `true`, the image's. **Upgrading from `v0.6.1`** (lux): the
   first sweep withdraws nothing in any mode, because `v0.6.1` wrote no stamps and unstamped data is swept only once a node carries an
   older stamp (`withdrawal_proven`). The second dump is the first that withdraws, so the lux plan keeps `log-only` through it
   ([the lux plan](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set)).

#### Disk and speed

See step 4 above; the figures come from the release notes and "Ledger cost" under
[when the sweep is refused](https://github.com/groovemap-music/musicbrainz-graph-enricher/blob/v0.8.0/docs/graph-enrichment.md#when-the-sweep-is-refused)
in the source repository. Nothing here measured them.

#### Reading `withdrawal_blocked`

`brainzgraphinator`'s `/health` answers `503` with `unhealthy` and the stream under `withdrawal_blocked` when a sweep was refused. That is
the service saying it **withdrew nothing** for that stream; it keeps consuming and writing. It is **no reason to roll back**, and
**restarting does not clear it:** the refusal is persisted on the stream's `(:MusicBrainzEnricherState)` node and a redelivered signal
repeats the decision. What ends it, by the `reason` in the error log line "Refusing the withdrawal sweep" (it also carries `data_type`, `version` and the counts):

| Reason | Ends when |
| --- | --- |
| `dead_lettered`, `no_record_count`, `record_count_shortfall` | the next dump of that stream that is applied in full sweeps (withdrawing what the refused dump would have, too) and lifts the block. Replay only dead letters that carry a `dump_version`. |
| `withdrawal_share` | **not by itself** when the removal is genuine: raise `MB_WITHDRAWAL_MAX_SHARE` above the logged share in `.env` and restart before the next dump completes. |

The first dump after the upgrade can be refused once (`record_count_shortfall`) if `v0.7.0` applied any of its records (step 2 avoids it). The container healthcheck follows `/health`, which answers `503` for `unhealthy`, so Docker marks the container `unhealthy` after three failed probes (about 90 seconds).

**What in this repository reacts to `unhealthy`** (checked, not assumed):

- **Nothing restarts it.** Docker never restarts a container for failing its healthcheck, and `brainzgraphinator` has `restart: on-failure`
  (`always` in the production overlay), which acts on an exit only. There is no autoheal service. The service does not exit on a refusal.
  (A bad setting does exit it, with status 2, and a restart policy then loops: that is why the settings above never pass an empty value.)
- **`just status` reports it and does not fail:** the row reads `installed, unhealthy`, a finding, and the exit status is 0.
- **`just deploy` and a bare `docker compose up -d --wait` fail while it lasts.** `just deploy` now names the unhealthy container when that happens and prints the
  `--no-deps` command below for everything else. Both run `docker compose up -d --wait`, which exits 1 with
  `container groovemap-brainzgraphinator is unhealthy` for an unchanged unhealthy container (reproduced with a disposable container that
  always fails its healthcheck, `Running` then `unhealthy`, exit status 1). Nothing else in the stack is affected; bring the other services up
  with `docker compose up -d --wait --no-deps <services>` if a deploy cannot wait for the next dump.

#### Order against `discogs-graph-enricher`

- **Upgrading from `v0.7.0`**: the order does not matter for the split. `v0.7.0` already split the graph, so there is nothing left
  to split and no marks appear. Its existing plain edges stay unmarked and nothing tells them from Discogs' own; a Discogs re-projection after
  the upgrade still deletes the ones Discogs does not list.
- **Upgrading that skips `v0.7.0`** (from `v0.6.1`, which is lux): start this service first, so it splits and marks before `discogs-graph-enricher`
  (from a release before `v0.11.0`) runs the one load that re-projects every artist. That load comes only with a Discogs dump that
  `graphinator` consumes, never at its startup, so one deploy of both is safe while no Discogs load runs. The lux plan holds
  `extractor-discogs` when Discogs has a newer dump at the window ([the lux plan](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set)).

#### Dead letters, and ending the extractor hold

The `extractor-musicbrainz` hold ends only after the dead-letter check in step 3. Compose starts a stopped, unchanged
`extractor-musicbrainz` on the next deploy but leaves its restart policy at `no`, so run
`docker update --restart=always groovemap-extractor-musicbrainz` afterwards (`docker update` is lost on recreate; the production overlay sets `always`).

#### Going back to `v0.7.0`

The rollback target is the previous pin above. The graph stays valid and `v0.7.0` reads it: it leaves behind the four
`MusicBrainzEnricher...Record` marker labels and their constraints, `mb_created` on plain `MEMBER_OF` edges, and extra properties on the
`(:MusicBrainzEnricherState)` nodes (`blocked_reason`, `gate: skip_refused`). Nothing needs deleting. Two things change: `v0.7.0` sweeps on
trust again (no record count, no share limit), which is the bug below, and a clean `extraction_complete` sweeps and clears a block, including
a `withdrawal_share` refusal. A signal re-published for the dump `v0.8.0` refused makes `v0.7.0` fail on `gate: skip_refused`: do not re-publish
it. Stop `v0.8.0` before starting `v0.7.0`. Rolling back is not the answer to `withdrawal_blocked`. Lux goes back to `v0.6.1`
(`b592ee8`), not `v0.7.0`: its membership `MERGE` relabels the Discogs half of a split pair, so the lux rollback holds
`extractor-musicbrainz` ([the lux plan](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set)).

#### Known issue fixed by v0.8.0: the withdrawal sweep removed data the dump still had

In `v0.7.0` (and only there), at `extraction_complete` the sweep removed MusicBrainz data whose `mb_dump_version` was older than the completed
dump. Only a record dead-lettered for a missing match key blocked it; a record dead-lettered for any other reason kept its old stamp and
**lost its MusicBrainz properties and relationships** while health stayed healthy. The first dump after the `v0.6.1` upgrade withdraws nothing
(`v0.6.1` wrote no stamps), but from the second dump on unstamped data is swept too, so a record dead-lettered in the first dump and not
replayed is at risk. **Fixed in `v0.8.0`**: the sweep runs only for a dump the service applied in full, and every dead letter refuses it.
On an install that runs `v0.7.0`, hold `extractor-musicbrainz` once the first extraction has settled, until `v0.8.0` runs. Lux never ran `v0.7.0`, so it has no hold to end. Data a `v0.7.0` sweep already withdrew is not brought back by
this release; a record applied again by a later dump is written again.

### Promotion of catalog-api v0.22.0, discogs-graph-enricher v0.11.2 and discogs-sql-loader v0.8.1 (2026-12-27)

Three images move on top of [the 2026-12-26 release set](#promotion-of-the-2026-12-26-release-set), which stays
otherwise as recorded. Each digest is the multi-arch index, read from GHCR without pulling an image; every index lists
`linux/amd64` and `linux/arm64`, and on `linux/arm64` `org.opencontainers.image.version` equals the tag and
`org.opencontainers.image.revision` equals the source revision below.

| Image | Reviewed digest | Source revision | Previous pin and rollback |
| --- | --- | --- | --- |
| `catalog-api:v0.22.0` | `sha256:3340506f8d9cba50a311a942b6dfef3d34184a9515a01ce50e0ca0a7b699f8b7` | `37595021f4e3856de8e12783370dc7de2e8f3b22` | `v0.20.0` — `sha256:0e0d361f68dbb83bd8760278c6862a021e2e4e068138446d1da83a390ce177b5` |
| `discogs-graph-enricher:v0.11.2` | `sha256:c04b27ff948d8a6c79fb740dc011286d054eb2c26c9a2c9a2ac279e5723e0e96` | `0cb30ca9daefa43e85d810d72a442105610e233e` | `v0.11.0` — `sha256:070ef0637486d2d7a66dda5d85384236821bf24d46050a7cb0bdb5f15ddf43b7` |
| `discogs-sql-loader:v0.8.1` | `sha256:6e3c70874b3035b126ba38c5c1ce88bedeab9d680f7f2161fb172c4140aa76c4` | `565c60c8a37a6320b19b72377fb3c494bf831df2` | `v0.8.0` — `sha256:ce873d2da212a7541b9c3a8227da2dfb01d94a41571812fa81727627610d5fa6` |

**Every release in between was read** (`catalog-api` `v0.21.0` and `v0.22.0`, `discogs-graph-enricher` `v0.11.1` and
`v0.11.2`, `discogs-sql-loader` `v0.8.1`). The breaking changes and how this deployment handles each:

| Release | Breaking change | Handled |
| --- | --- | --- |
| `catalog-api` `v0.22.0` | `JWT_SECRET_KEY` must be at least 32 bytes and not the documentation placeholder, or the service refuses to start. | **Compose**, in `gm-deployment-ms55` (reviewed, lands with this promotion): the base stack gets a signing secret that meets it. Do not deploy this pin without it. |
| `catalog-api` `v0.22.0` | `ENCRYPTION_MASTER_KEY` must be URL-safe base64 of exactly 32 bytes: a malformed one stops the start, and an unset one leaves Discogs linking answering `503`. At the first start with a key, values stored in clear (users' Discogs tokens and secrets, the app's consumer key and secret) are encrypted in place. | **Compose**, in `gm-deployment-ms55`. Keep the key with `.env` or `secrets/`: what it encrypted cannot be read without it. See [Rolling back after the first start](#rolling-back-catalog-api-after-it-encrypted-discogs-credentials) for what `v0.21.0` and `v0.20.0` do with them. |
| `catalog-api` `v0.22.0` | Erasing an account now scrubs its address from the admin audit log. Rows of accounts erased on an earlier version keep theirs. | **Docs, one-off.** After the upgrade run `catalog-admin-setup --scrub-erased-audit` once (run it the way you already run `catalog-admin-setup`, in the `api` container), and only if accounts were erased on an earlier version. It rewrites those rows and nothing else; a stack that never erased an account has nothing to scrub. |
| `catalog-api` `v0.21.0` | Leaves records marked `removed_from_discogs` out of graph reads. | **Paired floor** (new): `catalog-api` `0.21.0` needs `discogs-graph-enricher` `0.11.1`, because `v0.11.0` marks a record whose new copy failed to load as removed. Replay the enricher's dead letters after each load; never purge them. |
| `catalog-api` `v0.21.0` | Sign-in lockout counts per account and address, so it needs real client addresses. | **Docs and compose already.** `FORWARDED_ALLOW_IPS` stays on its default for the API; the proxies are named in `EXPLORE_FORWARDED_ALLOW_IPS` and `DASHBOARD_FORWARDED_ALLOW_IPS`. |
| `catalog-api` `v0.21.0` | Rolling back to `v0.20.0` fails requests for accounts with a `password_changed:*` marker in Valkey until the markers are deleted or expire (at least one hour). | **Docs only** (this record). Clear `groovemap:password_changed:*` before a rollback to `v0.20.0`. |
| `discogs-graph-enricher` `v0.11.2` | A changed record without `dump_version` is held back and counted as `unversioned_changes_skipped` in `/health`. | **Paired floor** (new): needs `discogs-ingestion` `0.6.0`, the first that stamps it. The reviewed `v0.6.1` does. |
| `discogs-sql-loader` `v0.8.1` | A record with no `dump_version` is dead-lettered as `unversioned` and vetoes that type's purge until discarded. A malformed `dump_version` is dead-lettered as `invalid_dump_version`. | **Paired floor** (new): needs `discogs-ingestion` `0.6.0`. The schema's `dump_version` columns (`database-schema` `0.18.0` and later) are already required by the earlier rows; without them the guard logs that it is off. |

#### Before the upgrade: will the secrets start `catalog-api` `v0.22.0`?

It refuses to start with a `JWT_SECRET_KEY` under 32 bytes or one of the published values, and with an
`ENCRYPTION_MASTER_KEY` that is not URL-safe base64 of exactly 32 bytes. Check both before `just deploy`, without
printing either:

- Development stack: `just app-secrets-check` asks Compose what the `api` will get, so `.env`, the shell and an override
  all count, and `.env` itself is never opened.
- Production overlay: `just app-secrets-check-files` judges `secrets/jwt_secret_key.txt` and
  `secrets/encryption_master_key.txt` (a trailing newline is ignored).

Each exits 3 and names the setting and the reason, never a value, length or fingerprint. Secrets made by
`just deploy`, `just app-secrets` and `scripts/create-secrets.sh` pass (64 hexadecimal characters; 44 base64 characters
for 32 bytes). A stack that predates them can fail: the old base-file signing secret, a documentation placeholder, or a
key a person typed. Fix the value, never the check; a new signing secret signs every user out.

#### Where `catalog-api` `v0.22.0` starts, and whether it accepts what it is given

Judged through the scripts and checks, with the merged result of this branch and `gm-deployment-ms55`. No `.env` file was
opened.

| Place | Starts the `api`? | Signing secret and key | Result |
| --- | --- | --- | --- |
| `just check`, CI (`ci.yml`) and `config/validation.env` | No: syntax and Compose rendering only, with placeholder image digests | None set; the bare keys render as absent | **Nothing to accept.** |
| Production overlay (`docker-compose.prod.yml`) | Yes | `secrets/jwt_secret_key.txt` and `secrets/encryption_master_key.txt`, made by `scripts/create-secrets.sh` as 64 hexadecimal characters and 44 base64 characters; the overlay resets the `.env` keys | **Accepted** for generated files. `just app-secrets-check-files` judges any other. |
| Homelab smoke (`smoke-homelab.sh`, `smoke-homelab.yml`) | Yes, in CI: `just deploy` in a disposable copy with no `.env` or `secrets/` | Generated by deploy as above | **Accepted.** |
| Development stack (`just deploy --dev`, `just app-secrets`) | Yes | Generated into `.env` by `just app-secrets` (`ms55`); the old published base value is gone | **Accepted** with `ms55`; without it the `api` has no signing secret and refuses to start. |
| Released smoke (`smoke-released-stack.sh`), `smoke-erasure.sh`, `smoke-media.sh` | Yes, from the operator's reviewed env file | Whatever that file holds | **Failed silently before:** a file copied from `.env.example` leaves both unset and the `api` exits after a long wait. Fixed: each script now runs `check_app_secrets.py rendered` on the render before anything starts, and stops naming the setting. |
| Released-fixture smoke, pg-upgrade smoke, `smoke-infra.sh`, cache-isolation overlay | No: extractors and consumers, stores only, or an overlay of a stack that is already running | Not read | **Nothing to accept.** |

The rollback target for all three is the previous pin above, and for `catalog-api` the next section applies. The enricher and loader changes do not touch the schema,
and neither rolls data back: a graph row the enricher already wrote stays.

#### Rolling back `catalog-api` after it encrypted Discogs credentials

Read in the source at `v0.20.0` and `v0.22.0` (`api/auth.py`, `api/syncer.py`, `api/setup.py`): the encryption format did
not change. Both encrypt with Fernet under a key derived from `ENCRYPTION_MASTER_KEY` by HKDF-SHA256 with the info
`oauth-tokens`, so `v0.20.0` reads what `v0.22.0` wrote. What differs is the key's absence:

| `v0.20.0` after `v0.22.0` encrypted the values | Behaviour |
| --- | --- |
| **Same key set** | Decrypts the users' Discogs tokens and the app's consumer key and secret. Nothing is lost. |
| **No key** | `decrypt_oauth_token` returns the stored text as it is, so a Discogs sync sends ciphertext as the token and fails. Nothing is read or written wrongly, and nothing is lost: set the key again and it works. |
| **A different key** | `decrypt_oauth_token` raises `Failed to decrypt OAuth token`, so every Discogs-linked call fails until the original key returns. |

So a rollback to `v0.20.0` keeps the same `ENCRYPTION_MASTER_KEY` in `.env` or `secrets/`; `v0.20.0` runs with the key set
and, unlike `v0.22.0`, also with it unset. `v0.20.0` never needs a key to start.
The `password_changed:*` Valkey markers need clearing first (`v0.21.0`'s breaking change above).
The same holds for `v0.18.0`, lux's rollback (`b592ee8`), read at that tag: the same Fernet key derivation, the consumer key
and secret decrypted in `api.py`, `syncer.py`, `setup.py` and `routers/insights_compute.py`, and the same `int()` read of the
marker. `v0.18.0` also cannot verify the `pbkdf2_sha256$…` hashes that `v0.20.0` and later write at every successful
sign-in, not only at a password change. The lux plan saves the old hashes before the window and puts them back after a
rollback ([the lux plan](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set)).

### Promotion of the 2026-12-26 release set

Twelve releases, tagged 2026-12-25 and 2026-12-26, so every pin moves. Each digest is the index digest of
the released tag on GHCR, re-verified on 2026-12-26 as the sha256 of the raw index (`docker buildx imagetools inspect
--raw ghcr.io/groovemap-music/<image>:<tag> | shasum -a 256`). Every index lists `linux/amd64` and `linux/arm64`
(`scripts/check-images.py --index-platforms`), and on both platforms `org.opencontainers.image.version` equals the tag
and `org.opencontainers.image.revision` equals the source revision below, which is the commit the tag points to in
each source repository. Every image runs as `1000:1000` except `postgres`, which sets no image user (the official entrypoint
switches to `postgres`), as `v19.0.2` did. **Not deployed yet**: the lux plan is
[Lux upgrade: from 1865c88 to the final release set](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set), one window to the final set. Recording a digest
is not an instruction to deploy it. **Four rows were superseded before the window** by patch releases, the
`discogs-ingestion`, `musicbrainz-ingestion`, `operations-console` and `graph-explorer` ones: the pins in
`scripts/check-images.py` are [the final lux set](#the-final-lux-set-four-patch-releases), and the rows below keep what this
first review recorded.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.19.0` | `sha256:0bb516c1f9f59982cde50588a33c51171f1c9044d70e8381b8582eb29d796b09` | `149f5d42e3bc554655f68c2ffc81f22742331d71` | `v0.17.0` — `sha256:9d045eb387ad4e1cd93b161e50516196d05cb6192c0096ff207b00d237010d4a` |
| `catalog-api:v0.20.0` | `sha256:0e0d361f68dbb83bd8760278c6862a021e2e4e068138446d1da83a390ce177b5` | `d6b67e30613fa42ed1460c9670b27924e9f9b536` | `v0.18.0` — `sha256:5b743a0dfa1cec57176969d59bb8127b8649891b6d7c095a7ade45f13c58b13d` |
| `discogs-ingestion:v0.6.0` | `sha256:3347dd33a6df67ebdaa62b99290196601edaf3be5c7864399bc6bfebbb2d58bb` | `0cb6cf261a2a8d999edc75d4b23cbf6a079aeae7` | `v0.5.1` — `sha256:e3cbf5e017c33b66d78af1177a0d88235295f790875e0e0a4408f2c433baf8ba` |
| `musicbrainz-ingestion:v0.6.0` | `sha256:be2a1b5dd769a4b33d05edf919ad17c960f60b15c5d75009f5d82551ff5ac020` | `a6478194bf33420e49513b32ec6e610ff976f372` | `v0.5.1` — `sha256:0ca9d5d5bae4bd7310c42098457c6f7200236794163e898cbe1fbfcd4315d87f` |
| `discogs-graph-enricher:v0.11.0` | `sha256:070ef0637486d2d7a66dda5d85384236821bf24d46050a7cb0bdb5f15ddf43b7` | `8eb16f4be349318007f1449ffb607a4146383afc` | `v0.10.1` — `sha256:93a875288c626d3dc5a528d324a17890b6fdd031c4014e8128a6d05ec78d8717` |
| `musicbrainz-graph-enricher:v0.7.0` | `sha256:d1aee0854b99d6824ff96031e78767014d9eee0f6d0806c3cc8ce582513648ff` | `6389a75b9fc14c64116fc51b55f0ca4aa7b7bc40` | `v0.6.1` — `sha256:2536e3c6e6f6dee6089935e0e243900b30c04de476626eb77777d0266a538c48` |
| `discogs-sql-loader:v0.8.0` | `sha256:ce873d2da212a7541b9c3a8227da2dfb01d94a41571812fa81727627610d5fa6` | `c3b4a39e10d02240e9af3d60a05c6cc2ba46eaae` | `v0.7.1` — `sha256:9c43261e0741af2746187c8bf0c8da2f063d908f7ae56ac7ed3e357187bd9e35` |
| `musicbrainz-sql-loader:v0.10.0` | `sha256:4db26861897d7361d5e3d1476fe47198429069dcb0cceeea0a28ea725ee2e0fd` | `b64d7e34950fd7a65a0599a238fdc40d9300ca54` | `v0.9.1` — `sha256:1cea6aa2d7745c7606bf97f638af52bc6e169b5a101300fa0132b6bdc4e49912` |
| `operations-console:v0.6.0` | `sha256:ab0f03bf7ddee59fe7a3cd99a992e045f4c84c2efc403b9d3f67c84f6b397955` | `86fe3038708b517ff6e8433934af5cab124da9b6` | `v0.5.1` — `sha256:05815a2a8b3aae2c27cb2080654c2e2a14472ce0546b387481d848ce082170d8` |
| `graph-explorer:v0.10.0` | `sha256:b8be90004f3d4297ab16c72a0d52fd28694b98ee633fe508d980fecdea623800` | `f984ac6e3d8eb305f0b17bd8f8fcadfaf4e66526` | `v0.9.2` — `sha256:8b2b7af7a0adbd2128750c9f99f9c8aecafffb4c449e1b3b134ba8dceb1ad55e` |
| `analytics-engine:v0.12.0` | `sha256:2aef7552ed1f3cdf51016d4e03c3031f9e022cb7ff3ae0ea9ca53f3180b78ecf` | `d0f3bfcdfe5809016d63fd344a0ed869f1cd72e0` | `v0.11.1` — `sha256:6fcc2fba77b20d9aaf55e318de6b14ec4940a380ec1bbd3638a6e42467b057fe` |
| `postgres:v19.0.3` | `sha256:58daa94571f78c5a787a5bf5be7f1e54f50b64637265ddfa5ee887d2236ab5d4` | `e193b8f5be071f06c1788238f258567cbb28ba30` | `v19.0.2` — `sha256:254193c0b0eff66cce5c0327b8afd7427d7a20034c23238d581ba3009756bf72` |

**Supersedes** every previous pin; the rollback targets above are the pins from
[the 2026-12-07 release set](#promotion-of-the-2026-12-07-release-set),
[the 2026-12-08 follow-up releases](#promotion-of-the-2026-12-08-follow-up-releases) and the earlier records they
name. `mcp-server` `v0.4.0` (`sha256:d67c6e4a6002898cd03294df5b46e814d4659288de44d3e7e6a784ae02b93e02`, source
`548ec61d7e7291eba6f40ba6f8c0750b08d9be7f`, verified the same way) is not pinned: this repository does not run it.

**Every release in between was read.** Its CHANGELOG entry and release notes from the pinned version to the new
one: `database-schema` `v0.18.0` and `v0.19.0`, `catalog-api` `v0.19.0` and `v0.20.0`, and the single new release of
every other image. The breaking changes and how this deployment handles each:

| Release | Breaking change | Handled |
| --- | --- | --- |
| `database-schema` `v0.18.0` | The initializer exits 2 without `POSTGRES_HOST` and `NEO4J_HOST`, and with the built-in `groovemap` passwords unless `GROOVEMAP_ALLOW_DEFAULT_PASSWORDS=1`. | **Compose.** The development `schema-init` sets the flag (its stores use the built-in passwords); the production overlay resets it, so production reads `secrets/` and never accepts a default. Both hosts are set. Refusal (exit 2) and success were reproduced with the released image. |
| `database-schema` `v0.18.0` | Exit 0 now also means no declared column drifted; a column changed by hand is logged as `Schema drift` and the init exits 1, which holds every dependent service back. A clean apply records `public.database_schema_version`. | **Docs** ([configuration](configuration.md#schema-init), the lux plan's checks). Nothing in this repository alters columns. |
| `database-schema` `v0.18.0` | A retired table (`queue_metrics`, `service_health_metrics`) that still holds rows is no longer dropped; the init exits 1 until `POSTGRES_ALLOW_RETIRED_DROP=true`. | **Not applicable.** `v0.16.1` and `v0.17.0` already dropped both tables, so an install on the previous pin has none. |
| `database-schema` `v0.18.0`, `v0.19.0` | Nullable `dump_version` columns on the four Discogs and four MusicBrainz entity tables (a brief `ACCESS EXCLUSIVE` lock each, no rewrite) and four MusicBrainz `loader_seen` lists. Apply before the loaders that use them, with the loaders stopped. | **Compose and docs.** Every loader already waits for `schema-init` to complete; the lux plan stops the loaders first. |
| `catalog-api` `v0.19.0` | `NLQ_MODEL` must be a model the Anthropic API serves, or the API refuses to start (with NLQ on). The old default model was retired. | **Compose.** `NLQ_MODEL` is now a bare key: unset keeps catalog-api's default, `claude-sonnet-5-5`. It used to default to the retired id. |
| `catalog-api` `v0.19.0` | Self-service registration answers `403` unless `REGISTRATION_ENABLED=true`. | **Compose and docs.** Passed through as a bare key, so unset stays closed; an operator decision in the lux plan. Reproduced: `POST /api/auth/register` through Graph Explorer answered `403`. |
| `catalog-api` `v0.19.0` | Anonymous uncached NLQ queries answer `401`; passwords need 12 characters; login throttling (Valkey); admin login and 2FA need the TOTP code, each accepted once; `POST /api/sync` needs a linked Discogs account; request size limits (`413`/`414`/`422`); per-user and global NLQ budgets; `503` on dependency outages. | **Docs only** (users and callers). The limits keep catalog-api's defaults; this repository sets none of `MAX_REQUEST_BODY_BYTES`, `MAX_REQUEST_TARGET_BYTES` or the NLQ budgets. The container health check treats `503` as unhealthy, which is correct. |
| `catalog-api` `v0.20.0` | Sends the extractors' trigger tokens; deploy it with or before the ingestion `v0.6.0` releases. | **Compose** (gm-deployment-6gg0, already on `main`) and the new paired floors below. |
| `discogs-ingestion` `v0.6.0`, `musicbrainz-ingestion` `v0.6.0` | `POST /trigger` needs `Authorization: Bearer <TRIGGER_TOKEN>`. | **Compose** (6gg0: `TRIGGER_TOKEN_FILE` from `secrets/*_trigger_token.txt`); `just secrets-bootstrap` creates the two files on an existing install. |
| `discogs-ingestion` `v0.6.0` | Dumps older than the newest `DISCOGS_KEEP_VERSIONS` (default `2`) complete versions are deleted. | **Compose** (6gg0) and docs: copy any dump to keep before upgrading. |
| `musicbrainz-ingestion` `v0.6.0` | Every version directory but the newest `MUSICBRAINZ_KEEP_VERSIONS` (default `1`) is deleted once a version is processed; v0.6.0 read a value below 1 or not a whole number as `1` without a warning, and `v0.6.1` stops startup instead (see [the final lux set](#the-final-lux-set-four-patch-releases)). The volume needs room for `KEEP_VERSIONS + 1` dumps. | **Compose** (6gg0) and docs. |
| both ingestion `v0.6.0` | One malformed record (Discogs) or unparsable line (MusicBrainz) now fails its file; MusicBrainz also refuses an empty entity type or a drop of more than 10 % until `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` names that version. | **Compose and docs.** `DISCOGS_MAX_MALFORMED_RECORDS`, `MUSICBRAINZ_MAX_SKIPPED_LINES`, `MUSICBRAINZ_MAX_RECORD_DROP_PERCENT` and `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` are passed through as bare keys, so the safe image defaults apply until an operator decides otherwise. |
| both ingestion `v0.6.0` | The control server binds `HEALTH_BIND` (loopback by default) and CORS is gone. | **Not applicable.** Each image sets `HEALTH_BIND=0.0.0.0`, the health checks run inside the container, and this repository publishes neither port. |
| `discogs-ingestion` `v0.6.0` | A published `CHECKSUM` is required; truncated or short dumps fail the run; the library crate is renamed. | **Not applicable** (nothing to configure; no code here links the crate). |
| `musicbrainz-ingestion` `v0.6.0` | `GET /health` answers `503` after a failed run, so the container reads unhealthy until the next attempt. `MAX_WORKERS` is removed. | **Docs.** No service depends on the extractor's health; the lux plan says to alert, not restart. Compose never set `MAX_WORKERS`. |
| `discogs-graph-enricher` `v0.11.0` | Exits at startup without the ten Neo4j key constraints. | **Compose and paired floor.** `graphinator` waits for `schema-init`, and `database-schema` `v0.4.0` and later create all ten. |
| `discogs-graph-enricher` `v0.11.0` | `NEO4J_BATCH_MODE` takes only boolean tokens; a malformed or out-of-range numeric setting stops startup. | **Not applicable.** Compose sets `NEO4J_BATCH_MODE: "true"` and whole numbers above each minimum. |
| `discogs-graph-enricher` `v0.11.0` | Removed Discogs records are marked `removed_from_discogs`, never deleted; readers must filter them. Artist and label edges a re-import no longer lists are deleted. | **Not applicable** here (no query in this repository reads the graph). The first start runs one full stats sweep with the new label-longevity rank (about 420 MB of transaction memory, within the overlay's `8G`). |
| `musicbrainz-graph-enricher` `v0.7.0` | `/health` answers `503` until startup completes. On its first start it also splits every membership both catalogs hold, once, before it reports ready. | **Docs.** Nothing depends on `brainzgraphinator`'s health; the lux plan waits for its ready line. |
| `musicbrainz-graph-enricher` `v0.7.0` | Default `service.name` becomes `musicbrainz-graph-enricher`. | **Not applicable.** Compose sets `OTEL_SERVICE_NAME: brainzgraphinator`, so dashboards keep matching. |
| `musicbrainz-graph-enricher` `v0.7.0` | Zero refused for some numeric settings; unknown arguments exit 2; withdrawal removes MusicBrainz data a newer dump no longer asserts; ambiguous Discogs ids link neither entity; a shared membership is two edges; wheels no longer attached. | **Not applicable** (compose passes no arguments and no zero values) or reader-side. |
| `musicbrainz-sql-loader` `v0.10.0` | Entity purges and the out-of-order guard need `database-schema` `v0.19.0`; without it the loader starts and runs as before. | **Not a paired floor** (it degrades instead of failing); the reviewed set pins `v0.19.0` anyway. |
| `musicbrainz-sql-loader` `v0.10.0` | With `RELOAD_MODE=seen`, run one full reload in `shadow` first and check each `Seen-list shadow for musicbrainz.<kind>` line. | **Docs** ([Loader seen-list modes](configuration.md#loader-seen-list-modes)) and the lux plan, which runs `seen`. Compose's default is already `shadow`. |
| `musicbrainz-sql-loader` `v0.10.0` | Unwritable messages and non-outage errors are dead-lettered at once; `/health` gains `retrying_messages`; unknown arguments exit 2. | **Not applicable** (compose passes no arguments) or monitoring-side. |
| `discogs-sql-loader` `v0.8.0` | Hashless or wrongly typed records are dead-lettered; `/health` reports retry loops; shutdown is bounded by `SHUTDOWN_GRACE_S` (default 8 s). | **Not applicable.** Compose keeps Docker's 10 s stop grace, which the loader says is enough at the default. |
| `operations-console` `v0.6.0` | The live feed refuses a WebSocket whose `Origin` differs from `Host`, so a proxy must forward `Host` unchanged; strict CSP and `X-Frame-Options: DENY`. | **Docs** ([configuration](configuration.md#console-session-cookie-and-https), the skill's proxy recipes, which now use nginx's `$http_host`). |
| `operations-console` `v0.6.0` | `/api/services` and `/api/queues` change shape; unmeasured values are `null`; the service name becomes `operations-console`. | **Not applicable.** Nothing here reads those routes, and compose sets `OTEL_SERVICE_NAME: dashboard`. |
| `graph-explorer` `v0.10.0` | Trusted proxies (`FORWARDED_ALLOW_IPS`) and `PUBLIC_URL`; `/docs`, `/redoc`, `/openapi.json` removed; the `/api` proxy forwards only contract routes; bodies over 1 MiB get `413`; CSP and frame headers. | **Compose** (gm-deployment-auyn) and docs. The visitor address was proven with the released images (below); `/docs` `404` and the `413` were reproduced. |
| `analytics-engine` `v0.12.0` | Loopback bind outside the image; refuses to start without the insights schema; restarts no longer re-run every computation, so a rarity deployment sets `INSIGHTS_SCHEDULE_START`. | **Compose** (gm-deployment-97gt) and docs ([catalog reset](catalog-reset.md), corrected against the v0.12.0 scheduler). The image binds `0.0.0.0`, and `insights` waits for `schema-init`. |
| `postgres` `v19.0.3` | None: the same PostgreSQL 19.0 on a new base build, so no `pg_upgrade`. | `just pg-upgrade` now targets `v19.0.3`. |
| `mcp-server` `v0.4.0` | Streamable HTTP off loopback needs `MCP_HTTP_TOKEN`. | **Docs** ([architecture](architecture.md)); this repository does not run it. |

**Paired floors.** Three rows are added to `PAIRED_IMAGE_FLOORS`, none relaxed:

- `discogs-ingestion` `0.6.0` and `musicbrainz-ingestion` `0.6.0` each need `catalog-api` `0.20.0`: the extractors refuse
  `POST /trigger` without the bearer token, and `v0.20.0` is the first catalog-api that sends it.
- `discogs-graph-enricher` `0.11.0` needs `database-schema` `0.4.0`: the first initializer that creates all ten key
  constraints the enricher checks at startup (`v0.2.0` and `v0.3.0` create nine).

No row for `discogs-sql-loader` `v0.8.0` (`dump_version`, `database-schema` `v0.18.0`) or `musicbrainz-sql-loader`
`v0.10.0` (`v0.19.0`): each probes at startup and runs as before without the schema, as the 2026-11-09 loaders did. No
row for `analytics-engine` `v0.12.0`'s schema check either: the insights tables arrived in `database-schema` `v0.5.0`,
which the existing `0.9.0`/`0.15.1` row already exceeds. Every existing row and the external-store and console-targets
floors still hold. The paired-floor tests follow the new versions and gain tests for the new rows; the three tests
that plant a broken row now plant `0.20.0`, still above the reviewed schema.

**Compose changes in this promotion.** `schema-init`'s `GROOVEMAP_ALLOW_DEFAULT_PASSWORDS` (development only),
`NLQ_MODEL` and `REGISTRATION_ENABLED` as bare keys on `api`, and the four extractor strictness settings above as bare
keys. `scripts/check-compose.sh` renders each unset and set, and checks the production render drops the
password flag.

**Visitor address proven with the released images.** In a throwaway Compose project on its own network (no published
ports, removed afterwards), `graph-explorer` `v0.10.0` in front of `catalog-api` `v0.20.0`, with Explore trusting
only a "proxy" container's address and catalog-api trusting only Explore's:

- the proxy sent `X-Forwarded-For: 198.51.100.66, 203.0.113.7` (a forged first entry, then the address it saw):
  catalog-api logged `203.0.113.7`, and so did Explore;
- a container Explore does not trust sent `X-Forwarded-For: 198.51.100.66` straight to Explore: both logged that
  container's own address, so the forged header was ignored;
- with Explore back on the compose default (`127.0.0.1`), the same proxy request was logged by Explore with the
  proxy's own address, and catalog-api saw the proxy too. So `docker compose logs explore` shows the peer address
  until the proxy is listed, then the visitor's ([configuration](configuration.md#explore-behind-a-reverse-proxy)).

**Rollout.** One whole-stack window on lux, straight to the final set:
[Lux upgrade: from 1865c88 to the final release set](rollout-log.md#lux-upgrade-from-1865c88-to-the-final-release-set). Its rollback moves
all twelve images back, to `b592ee8`, the `main` commit just before this promotion, which pins them with the same
third-party images. It never goes back to a commit that pins `neo4j` `2026.10.2`: Neo4j does not support
downgrades ([Upgrade and Migration Guide](https://neo4j.com/docs/upgrade-migration-guide/current/), *Downgrades*).
The third-party images, the dumps the extractors delete, the schema's added columns and lists, the graph enrichers'
one-time rewrites, and the hashes of passwords changed or accounts created since do not roll back. Hashes only upgraded
at sign-in come back from the copy the plan saves before the window.

#### The final lux set: four patch releases

Four of the twelve images moved again before anything was deployed, so the pins in `scripts/check-images.py` are these
four and the table above keeps what the first review recorded. Each digest is the sha256 of the raw index
(`docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | shasum -a 256`), re-read from GHCR on
2026-12-27. Every index lists `linux/amd64` and `linux/arm64` (`scripts/check-images.py
--index-platforms`), and on both platforms `org.opencontainers.image.version` equals the tag,
`org.opencontainers.image.revision` equals the source revision below (the commit the tag points to), and the image runs
as `1000:1000`.

| Image | Reviewed digest | Source revision | Previous pin on `main` | Lux rollback (`b592ee8`) |
| --- | --- | --- | --- | --- |
| `musicbrainz-ingestion:v0.6.1` | `sha256:c8c4c3cdd09812174a4267f84315aa25a63dca7f209e1a4e8e5d54c76383a967` | `5e2fcc0400ecd24bd76399037f5d940abb2fba76` | `v0.6.0` — `sha256:be2a1b5dd769a4b33d05edf919ad17c960f60b15c5d75009f5d82551ff5ac020` | `v0.5.1` — `sha256:0ca9d5d5bae4bd7310c42098457c6f7200236794163e898cbe1fbfcd4315d87f` |
| `operations-console:v0.7.0` | `sha256:6267a23635da40fc6758108c13a573419f3c528aba4a9e82f135a3d67b10494b` | `f22cf0f35133310f8b2e647c38a2ba914dfeaa05` | `v0.6.0` — `sha256:ab0f03bf7ddee59fe7a3cd99a992e045f4c84c2efc403b9d3f67c84f6b397955` | `v0.5.1` — `sha256:05815a2a8b3aae2c27cb2080654c2e2a14472ce0546b387481d848ce082170d8` |
| `graph-explorer:v0.10.1` | `sha256:01a6bb93ffc98cbc48694f9d4f1c072080427254b0b55b8577eab92ff4a0d580` | `d9614c8df4735570de88b1ff2619e5663dc5c02f` | `v0.10.0` — `sha256:b8be90004f3d4297ab16c72a0d52fd28694b98ee633fe508d980fecdea623800` | `v0.9.2` — `sha256:8b2b7af7a0adbd2128750c9f99f9c8aecafffb4c449e1b3b134ba8dceb1ad55e` |
| `discogs-ingestion:v0.6.1` | `sha256:da7ff3d80e43064af20441bf597d7af88fd26aff46b9ec701fdf7c6a2412a19a` | `a12ac2d0b27d33a64e44546554e92d902ce63250` | `v0.6.0` — `sha256:3347dd33a6df67ebdaa62b99290196601edaf3be5c7864399bc6bfebbb2d58bb` | `v0.5.1` — `sha256:e3cbf5e017c33b66d78af1177a0d88235295f790875e0e0a4408f2c433baf8ba` |

Nothing is rolled back to the previous pin on `main`: it was never deployed, and `discogs-ingestion` `v0.6.0` is the
release with the old-dump hazard below. Lux rolls back to `b592ee8`, which pins the right-hand column.

**Every release in between was read.** Their CHANGELOG entries and code, at the tags:

| Release | Change | Handled |
| --- | --- | --- |
| `musicbrainz-ingestion` `v0.6.1` | `MUSICBRAINZ_KEEP_VERSIONS` is parsed by `parse_keep_versions` in `src/config.rs`: unset or blank (after trimming) is `1`; anything else must parse as a whole number of 1 or more (spaces around it and a leading `+` are accepted); `0`, a negative number, `1.5`, `2 3` or `three` stop startup with `MUSICBRAINZ_KEEP_VERSIONS must be a whole number of 1 or more, got "<value>"` and exit status 1, before any dump is downloaded or deleted. `v0.6.0` read all of those as `1`, so a typo such as `3x` deleted every dump but the newest. | **Compose and docs.** Compose's `${MUSICBRAINZ_KEEP_VERSIONS:-1}` still gives `1` for an unset or blank value, so nothing changes by default; every place that said a bad value silently means `1` now says it stops startup (`docker-compose.yml`, [configuration](configuration.md), [homelab](homelab.md), this record, the lux plan and the changelog). The lux plan checks the value before the window. |
| `operations-console` `v0.7.0` | Asks for the six-digit two-factor code once catalog-api answers the admin login with `401` and `requires_2fa`, then resends the credentials with `totp_code`. A wrong or used code and a lockout each show a message; recovery codes are not accepted at the admin login. No other change. | **Paired floor** (below) and the lux plan's admin sign-in check. `catalog-api` `v0.19.0` and later refuse an admin with two-factor login on until the request carries the code, and `v0.6.0` never sends it (no `totp` or `requires_2fa` anywhere in its non-test sources). An admin without two-factor login is unaffected. |
| `graph-explorer` `v0.10.1` | The `/api` proxy lets a name with a slash through (`AC/DC`, `Funk / Soul`, `WARP/123`); `v0.10.0` answered `404` for every such name and reported a miss. A `.` or `..` segment is still refused in any encoding. Credits and collaborator lookups still refuse a slash (gm-catalog-api-ovqn). Table-column and Credits-leaderboard fixes. No setting changes. | **Docs.** The slash reaches the service as `%2F`, and Traefik `v3.6.4` to `v3.6.6` answer `400` to an encoded slash by default (`entryPoints.<name>.http.encodedCharacters.allowEncodedSlash`); `v3.6.7` and later allow it (Traefik's v3 migration notes). The lux plan opens `AC/DC` through Traefik, not Explore's own port. `v0.9.2` lacks the `v0.10.0` proxy path-traversal fix, so Explore stays on `v0.10.0` or later. |
| `discogs-ingestion` `v0.6.1` | Never publishes an older dump: a failed, unreadable or empty year page fails the check (it is retried) instead of being skipped, `DISCOGS_ROOT/.discogs_high_water.json` records the newest version a check ever started, and a check, restart or trigger offered an older version fails and publishes nothing. A version already done publishes nothing on a restart or check; only its `CHECKSUM` is fetched, and a data file whose published checksum changed (a Discogs re-upload) is processed again. New optional `DISCOGS_RELOAD_VERSION` (`YYYYMMDD`) processes an older version on purpose. | **Compose: nothing to pass.** See [what depends on a restart announcing a version](#what-discogs-ingestion-v061-changes-for-this-repository) below, and the lux plan's `Using version` check. |

**What `discogs-ingestion` `v0.6.1` is for.** `v0.6.0` could pick an old dump when one Discogs year page failed to load:
retention had already deleted that version's marker, so it was published again and announced complete. A loader that
does not compare `dump_version` then overwrites newer rows with the older dump, and the purge removes the rows only the
newer dump has. On lux the loaders' ordering guard does not help at first: `discogs-sql-loader` `v0.7.1` and
`discogs-graph-enricher` `v0.10.1` store no dump version, and `record_version.py` in `discogs-sql-loader` `v0.8.0` lets
any record replace a row that has none, so until one full load with the new loaders has finished an older dump could
overwrite lux's rows, and the purge in `v0.7.1` and `v0.8.0` (rows the finished load did not update, unless 90 % or
more of a table would go) could remove rows only the newer dump has. `v0.5.1`, which lux runs today, rechecks on
`PERIODIC_CHECK_DAYS` and at every restart and has the same hazard. **No full Discogs load on lux before
`v0.6.1`**; the lux plan starts `extractor-discogs` only with the `v0.6.1` image in place.

**Paired floor.** One row is added to `PAIRED_IMAGE_FLOORS`, none relaxed: `catalog-api` `0.19.0` needs
`operations-console` `0.7.0`. `catalog-api` `v0.19.0` is the first that answers `POST /api/admin/auth/login` with `401`
and `requires_2fa` to an admin with two-factor login on until `totp_code` is sent; both repositories carry that contract at these tags
(`api/contracts/operations-console/v1/routes.json` and `contracts/catalog-api/operations-console/v1/routes.json`). Only `operations-console`
`0.6.0` and earlier are refused with it: a newer console works against an older API, because it asks for the code only
when the API requires it. The reviewed set (`catalog-api` `0.20.0`) meets the floor; the rollback to `b592ee8` moves
both back (`catalog-api` `0.18.0`, `operations-console` `0.5.1`), so it never breaks the pair. Rolling back only the
console would, and `check-images.py` refuses that set.

**Known issues in `catalog-api` `v0.20.0`** (fixes follow in a later release; none is a reason to hold the promotion):

- `catalog-admin-setup --email` on an ordinary user makes that user an operator and does not end their sessions or app
  tokens (`api/admin_setup.py` upserts `is_admin = TRUE` and touches nothing else). Use it only for operator accounts.
  `v0.18.0`, which lux runs, has the same `ON CONFLICT ... is_admin = TRUE` upsert (confirmed at that tag).
- Since `v0.19.0`, wrong passwords for one email lock that account's sign-in for everyone, its owner and the console
  included (`api/login_throttle.py`): the first 3 wrong passwords cost nothing, each later one locks the email for 30
  seconds, doubling to a cap of 900 seconds (15 minutes), and a correct password clears the lock; an idle counter expires
  after an hour. The answer is `429` with `Retry-After`. The throttle fails open when Valkey is unreachable. Lux is
  reachable from the LAN and Tailscale only. Separately, five wrong two-factor codes lock two-factor login for 15 minutes.
- Credits and collaborator pages still fail for names with a slash (gm-catalog-api-ovqn).

##### What `discogs-ingestion` `v0.6.1` changes for this repository

Everything in the repository that touches the Discogs extractor was read against the `v0.6.1` code. Nothing relied on a
restart announcing a finished version again or on loading an older one, so no script or compose setting changed:

- **The deploy and its phase gate** (`scripts/deploy.sh`, `scripts/discogs_import_status.py`, `scripts/status.py`) read the
  loaders' durable latches and the graph markers. None restarts the extractor or waits for it to announce anything. The
  phase gate is unaffected.
- **The catalog reset** (`docs/catalog-reset.md`, `scripts/catalog_reset.py`, `scripts/rehearse_catalog_reset.py`) never
  relies on a restart: it wipes the stores, starts the extractor, which logs `already processed, skipping` and (now
  truthfully) publishes nothing, and then **forces** the run with `POST /trigger` (`force_reprocess`). A forced run of the
  same version passes the high-water check, because the check refuses only a version older than the mark. The reset
  captures and restores `.extraction_status_<version>.json` and `.discogs_metadata.json` and leaves
  `.discogs_high_water.json` alone, which is right: it never goes down. The rollback case where a newer dump appeared
  during the run is worded for `v0.6.1` in the runbook. The rehearsal's `already processed, skipping` check holds, but its
  `REPORT.json` is tied to a commit and the images, so it must be re-run on the merged commit before a reset.
- **The smokes** run the packaged fixture once per type from the same version, so no run is offered an older version,
  and each later run reopens the marker for its own new file. A local manifest has no published `CHECKSUM` to compare, so
  the completed-version path never reads one. The finished-files, `extraction_complete` and exchange log lines are
  unchanged between `v0.6.0` and `v0.6.1`. The Homelab smoke runs in CI after the push; it was not run here.
- **The recovery and rollback docs** already say not to restart the extractor to recreate a latch; `v0.6.1` makes that
  literal, since a restart of a finished version publishes nothing. The late-recovery pass is a forced trigger and is
  unaffected. The observation in [the `11ca842` record](#lux-upgrade-to-deployment-11ca842-2026-12-06), that `v0.5.0` re-sent
  `extraction_complete` for all four types when it resumed a finished version, is history: that is the behaviour
  `v0.6.1` removes.
- **After a rollback to `v0.5.1`** the extractor has the old behaviour again (it re-announces a finished version and can
  pick an old dump). The lux plan keeps `extractor-discogs` from starting after a rollback (a zero-replica override).
- **`DISCOGS_RELOAD_VERSION` is not passed through by compose, and no documented procedure needs it.** Reprocessing the
  same version is a forced trigger, which the guard allows. Going back to an *older* version on purpose (for example,
  Discogs withdraws the newest dump) is not a step in any runbook here; if it happens, set it for that run in the host's
  override and remove it afterwards, as the `v0.6.1` release notes say. **Never use it to reload a dump that already
  completed on a graph that holds it** (and never a forced trigger there either): `discogs-graph-enricher` `v0.11.0`
  skips post-import maintenance for a version already stamped as maintained, so its statistics, stub cleanup and
  removed-record marking would not run again. The catalog reset's forced run is safe because it wipes Neo4j first, so
  the stamp is gone.

### Promotion of the 2026-12-08 follow-up releases

Two releases, both tagged 2026-12-08. Each digest is the index digest of the released tag on GHCR, re-verified as the
sha256 of the raw index (`docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | shasum -a
256`). Every index lists `linux/amd64` and `linux/arm64` (`scripts/check-images.py --index-platforms`), and on both
platforms the image user is `1000:1000` and `org.opencontainers.image.version` equals the tag. Each release has a SLSA
provenance v1 attestation on GitHub. **Deployed to lux on 2026-12-09**; the rollout is recorded in
[Lux upgrade: the 2026-12-08 follow-up releases](rollout-log.md#lux-upgrade-the-2026-12-08-follow-up-releases). Recording a
digest is not an instruction to deploy it. Superseded by
[the 2026-12-26 release set](#promotion-of-the-2026-12-26-release-set).

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.18.0` | `sha256:5b743a0dfa1cec57176969d59bb8127b8649891b6d7c095a7ade45f13c58b13d` | `0283e551dd4269413512cd749c1a6247cb963f33` | `v0.17.1` — `sha256:6cbfa9d453efad2d69de2ddc2073fc9bb73688388625653be8ee3db2dcd74b9e` |
| `graph-explorer:v0.9.2` | `sha256:8b2b7af7a0adbd2128750c9f99f9c8aecafffb4c449e1b3b134ba8dceb1ad55e` | `0ad5f727637ac2f01c8c89754b28a09eac670668` | `v0.9.1` — `sha256:12bdbc1a851307811241d42262ce4723e105ed63093dd9945cbe9b6283f7288e` |

**Supersedes** `catalog-api:v0.17.1` and `graph-explorer:v0.9.1`; their digests (the pins from
[the 2026-12-07 release set](#promotion-of-the-2026-12-07-release-set)) are the rollback targets above. Every other
pin stays.

**What it changes** (from each release's CHANGELOG).

- `catalog-api` `v0.18.0` (`api`): **BREAKING CHANGE for operators.** `catalog-setup` no longer accepts
  `--consumer-key` and `--consumer-secret`, so the Discogs consumer secret no longer travels on a command line. They
  are replaced by `docker exec -it <api> catalog-setup --set`, which reads `DISCOGS_CONSUMER_KEY` /
  `DISCOGS_CONSUMER_SECRET` (or their `_FILE` variants) and otherwise uses hidden `getpass` prompts. `--show` is
  unchanged. Any script or runbook that passed the old flags must move to `--set`
  ([configuration](configuration.md#api)). Nothing in this repository runs `catalog-setup` automatically.
- `graph-explorer` `v0.9.2` (`explore`): patch release, no schema or configuration change.

**Paired floor.** None is added and no `PAIRED_IMAGE_FLOORS` row moves. Neither release changes the schema contract,
and `catalog-api` `0.18.0` still meets its rows (`0.11.0`/`0.11.0`, `0.11.2`/`0.12.0`, and the reverse row
`database-schema` `0.16.0` needs `catalog-api` `0.15.2`) against the unchanged `database-schema` `v0.17.0`. The
external-store floor (`catalog-api` `0.6.0`) also holds. `check-images.py` records the two new
`RELEASED_IMAGE_VERSIONS`; the paired-floor test follows the new `catalog-api` version, with no assertion relaxed.

**Rollout.** Through the homelab playbook, never during a running extraction or reload; the steps and checks are in
[Lux upgrade: the 2026-12-08 follow-up releases](rollout-log.md#lux-upgrade-the-2026-12-08-follow-up-releases). The same
window rolls out the Neo4j `NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS` setting (gm-deployment-i7bs). Rollback is the pins in
the table plus `groovemap_ref` back to `bdd0ba0`.

### Promotion of the 2026-12-07 release set

Nine patch releases, all tagged 2026-12-07. Each digest is the index digest of the released tag on GHCR, re-verified as
the sha256 of the raw index (`docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | shasum -a
256`) on 2026-12-07. Every index lists `linux/amd64` and `linux/arm64` (`scripts/check-images.py --index-platforms`), and
on both platforms the image user is `1000:1000`, `org.opencontainers.image.version` equals the tag and
`org.opencontainers.image.revision` equals the source revision below. Each release has a SLSA provenance attestation on
GitHub. **Deployed to lux on 2026-12-09**; the rollout is recorded in
[Lux upgrade: the 2026-12-07 release set](rollout-log.md#lux-upgrade-the-2026-12-07-release-set). Recording a digest is not
an instruction to deploy it.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.17.1` | `sha256:6cbfa9d453efad2d69de2ddc2073fc9bb73688388625653be8ee3db2dcd74b9e` | `5a73f549d7f69489f16f58fe7614f9595a5aaf94` | `v0.17.0` — `sha256:71f0f3ec674033c6faee3dd2d3e504607e7e0b172e1fffd061e908468504b613` |
| `discogs-ingestion:v0.5.1` | `sha256:e3cbf5e017c33b66d78af1177a0d88235295f790875e0e0a4408f2c433baf8ba` | `7246b7ebac688aeb0fddf115150098bef1a6c1ec` | `v0.5.0` — `sha256:73bb0c86c85ecb95c03c1531810ef2c5162be0d24f738009094d1b87de4c56bd` |
| `musicbrainz-ingestion:v0.5.1` | `sha256:0ca9d5d5bae4bd7310c42098457c6f7200236794163e898cbe1fbfcd4315d87f` | `466950c8ca64aedf8b640cb5e1d5e1da159d5783` | `v0.5.0` — `sha256:d8600dafda02fe9e48f8b8e83507d353e1a53dcaef4a48f277b9ef72db40c602` |
| `discogs-graph-enricher:v0.10.1` | `sha256:93a875288c626d3dc5a528d324a17890b6fdd031c4014e8128a6d05ec78d8717` | `66573a806eba66bf0dc433fc2f8c64f6ab8d8414` | `v0.10.0` — `sha256:e6e97883144e538d1b9d9557f07c50a1bd89a15e48971daef178059f48814ea3` |
| `musicbrainz-graph-enricher:v0.6.1` | `sha256:2536e3c6e6f6dee6089935e0e243900b30c04de476626eb77777d0266a538c48` | `da465a26948a97feea967fc62d9549d638ac1e54` | `v0.6.0` — `sha256:9db0a51847cdaf4fd0d94d3366dcd185a2ab0d7ff058e3c9bd88789d1f1c5e4f` |
| `musicbrainz-sql-loader:v0.9.1` | `sha256:1cea6aa2d7745c7606bf97f638af52bc6e169b5a101300fa0132b6bdc4e49912` | `e33bb567792058b99e78aa28a403efa99af536bf` | `v0.9.0` — `sha256:728bf964bccdf7005aedd80f7701012a84a5f25c5f4ee5bb7df17aeaf1758e3d` |
| `operations-console:v0.5.1` | `sha256:05815a2a8b3aae2c27cb2080654c2e2a14472ce0546b387481d848ce082170d8` | `a780474a8a65e4bd7fdb682937ba10ed0dadfa61` | `v0.5.0` — `sha256:461c8516b6fd34eccb3151611ca65a4e70c26a5eec3c6ce883a049429aa97fc2` |
| `graph-explorer:v0.9.1` | `sha256:12bdbc1a851307811241d42262ce4723e105ed63093dd9945cbe9b6283f7288e` | `6376802bb1bd2885e2ccc89a015b28fc5863c0e1` | `v0.9.0` — `sha256:1befdb317687bb4d25e9e00973fda628bfe8d29f2ec0c0f92837277a88da5d21` |
| `analytics-engine:v0.11.1` | `sha256:6fcc2fba77b20d9aaf55e318de6b14ec4940a380ec1bbd3638a6e42467b057fe` | `48fb7632a6b2dd01b3bc225666ca700a8d852814` | `v0.11.0` — `sha256:47b45a39c3f655e62fc1bfd0cbee39ee3673de11b8aa580b06210f01457801ce` |

**Supersedes** `catalog-api:v0.17.0`, `discogs-ingestion:v0.5.0`, `musicbrainz-ingestion:v0.5.0`,
`discogs-graph-enricher:v0.10.0`, `musicbrainz-graph-enricher:v0.6.0`, `musicbrainz-sql-loader:v0.9.0`,
`operations-console:v0.5.0`, `graph-explorer:v0.9.0` and `analytics-engine:v0.11.0`; their digests (the pins from
[the multi-arch index set](#promotion-of-the-multi-arch-index-set-2026-12-02) and
[the seen-list keeper loaders](#promotion-of-the-seen-list-keeper-loaders-2026-12-06-discogs-sql-loader-v071-and-musicbrainz-sql-loader-v090))
are the rollback targets above. `database-schema` `v0.17.0`, `discogs-sql-loader` `v0.7.1` and `postgres` `v19.0.2`
stay pinned.

**What it changes** (from each release's CHANGELOG).

- `catalog-api` `v0.17.1` (`api`): runtime dependency updates only (`anthropic` 2.14.0, `httpx` 0.29.0, `pyotp`
  2.12.2). Service code, configuration and API are unchanged.
- `discogs-ingestion` `v0.5.1` (`extractor-discogs`): dependency-only. `serde_json` 1.0.157 fixes RUSTSEC-2026-0649 and
  RUSTSEC-2026-0650, `sha2` moves to 0.11.3, and the Rust build base image is re-pinned. No behaviour change. The
  image still ships the `extractor-smoke/v1` fixture that `just smoke-released-fixture` runs.
- `musicbrainz-ingestion` `v0.5.1` (`extractor-musicbrainz`): security patch, the same `serde_json` and `sha2` updates
  and base image re-pin. No behaviour change.
- `discogs-graph-enricher` `v0.10.1` (`graphinator`) and `musicbrainz-graph-enricher` `v0.6.1` (`brainzgraphinator`):
  the SIGTERM/SIGINT handler only records the request, so a signal during a stdout write no longer fails with
  `reentrant call inside <stdout>`; the "Received signal" line is logged from the main loop. No schema or
  configuration change.
- `musicbrainz-sql-loader` `v0.9.1` (`brainztableinator`): a refresh now closes every older open extraction latch of
  this loader that a newer refresh supersedes (older by both version and creation time), so a latch the refresh never
  claimed no longer reads as an extraction stuck open. The newest in-progress extraction is never closed. At startup
  the same close runs once the cursor's extraction is refreshed, so latches an earlier release left open close on
  deploy. No schema change.
- `operations-console` `v0.5.1` (`dashboard`): serves its chart libraries and fonts from the image instead of
  third-party CDNs. No configuration change.
- `graph-explorer` `v0.9.1` (`explore`): maintenance release, frontend and Python dependency updates; no visitor-facing
  behaviour change.
- `analytics-engine` `v0.11.1` (`insights`, `embeddings`, `similar-artists`): the similar-artists job and its sizing
  harness name exactly which of `EMBEDDING_PIPELINE_POSTGRES_USERNAME`, `EMBEDDING_PIPELINE_POSTGRES_PASSWORD` and
  `POSTGRES_DATABASE` is unset (a `<VAR>_FILE` counts as set), and say so when none reached the container, pointing at
  Cronduit's `[jobs.env]` pass-through (1.3.2 or later). Exit codes unchanged; names only, never values. The Cronduit
  job's `image` must move to this digest too ([Scheduling the nightly run](#scheduling-the-nightly-run)).

**Paired floor.** None is added and no `PAIRED_IMAGE_FLOORS` row moves. No release changes the schema contract (per
the release notes), and each row is a first-release threshold that the new versions still meet against the unchanged
`database-schema` `v0.17.0`: `musicbrainz-sql-loader` `0.9.1` (rows `0.6.0`/`0.9.0` and `0.8.0`/`0.14.0`),
`catalog-api` `0.17.1` (`0.11.0`/`0.11.0`, `0.11.2`/`0.12.0`, and the reverse row `database-schema` `0.16.0` needs
`catalog-api` `0.15.2`), and `analytics-engine` `0.11.1` (`0.9.0`/`0.15.1`). The external-store floors
(`catalog-api` `0.6.0`, `analytics-engine` `0.5.0`) and `CONSOLE_TARGETS_FLOOR` (`operations-console` `0.3.0`) also
still hold. `check-images.py` records the nine new `RELEASED_IMAGE_VERSIONS` and both platforms in
`RELEASED_IMAGE_PLATFORMS`; the paired-floor tests and the released-fixture smoke's discogs-ingestion pin follow the new
versions, with no assertion relaxed.

**Rollout.** Through the homelab playbook, never during a running extraction or reload; the steps and checks are in
[Lux upgrade: the 2026-12-07 release set](rollout-log.md#lux-upgrade-the-2026-12-07-release-set). The same window also
recreates `rabbitmq` and `neo4j`, because `main` already carries their Dependabot PR #67 digests (gm-deployment-476q).
Rollback is the pins in the table plus `groovemap_ref` back to `f6746a5`.

### Lux upgrade to deployment `f6746a5` (2026-12-06)

**Deployed on lux 2026-12-06**, from deployment `11ca842` to `f6746a5`, for the seen-list keeper loaders promoted
in [the promotion record below](#promotion-of-the-seen-list-keeper-loaders-2026-12-06-discogs-sql-loader-v071-and-musicbrainz-sql-loader-v090).
It was a full homelab deploy from the operator Mac (`homelab-deploy`, ref `main`, run 2026-12-06 20:56:59Z-21:37:02Z;
logs in homelab `.deploy-logs/2026-12-06T12-56-59`). Homelab PR #352 set `groovemap_ref` to `f6746a5` and merged at
20:36Z.

**What ran.**

1. The GrooveMap play checked lux out to `f6746a5` at 21:16:57Z. `env-init` refreshed only `DISCOGS_SQL_LOADER_IMAGE`
   and `MUSICBRAINZ_SQL_LOADER_IMAGE` (`.env` backed up as `.env.20261206T211658006884Z.bak`).
2. The one-shot inits re-ran: `schema-init` (database-schema v0.17.0), `data-volume-init`,
   `rabbitmq-dlq-policy-init` and `store-check-postgres`.
3. Only `tableinator` (discogs-sql-loader v0.7.1) and `brainztableinator` (musicbrainz-sql-loader v0.9.0) were
   recreated, at 21:17:41Z. Every other GrooveMap service kept its 2026-12-06 03:55Z start.

The rollout record said to recreate only the two loaders by hand, with `up -d --no-deps`, and not to run the playbook.
The playbook ran instead. It was harmless here because only the two loader pins differed; see
[the rollout log](rollout-log.md#lux-upgrade-the-seen-list-keeper-loaders-2026-12-06) for the rule this leaves.

**Before:** deployment `11ca842`. **After:** deployment `f6746a5`, checked out clean.

**What changed on the running stack.** Only the two loaders, with the pins in the promotion record:

| Service | Before | After |
| --- | --- | --- |
| `tableinator` (discogs-sql-loader) | v0.7.0 | v0.7.1 |
| `brainztableinator` (musicbrainz-sql-loader) | v0.8.1 | v0.9.0 |

No schema change. The rollback for each is the digest in the promotion record, set back with `up -d --no-deps` for
that service only.

**Verification on lux** (read-only checks, about 22:20Z).

- Both loaders are healthy, their consumers are attached, and neither has logged an error since the recreate.
- No reload was interrupted. The MusicBrainz extraction `20261205-001001` completed at 13:47:53Z (14,094,568 records).
  Discogs had nothing in flight. All work queues are empty.
- `loader_seen.lists`: Discogs artists, labels and masters were opened 2026-12-02 11:00:19Z, and releases
  11:21:58Z. MusicBrainz external links and relationships were opened 2026-12-06 13:53:14Z, after that reload. Every
  list had its registry row, so the keeper had nothing to re-open.
- The graph-enricher queues show 0 consumers by design. They cancel after a 300 s idle grace and reconnect hourly.

**Recovery.** A fresh recovery bundle at `f6746a5` is in homelab PR #354, now merged (`52faf18a`) (manifest `deployment_commit` `f6746a5`, 19 files,
20 runtime images).

### Lux upgrade to deployment `11ca842` (2026-12-06)

**Deployed on lux 2026-12-06 ~03:50-04:00Z**, from deployment `f599218` to `11ca842`. The dispatcher ran the
window with operator approval. Homelab PR #347 set `groovemap_ref` to `11ca842` (previous `f599218`). A fresh
recovery bundle was captured at `f599218` before the change and is committed with that PR.

**Order of steps.**

1. Capture a recovery bundle at `f599218`, committed in homelab PR #347.
2. Merge homelab PR #347 (`groovemap_ref` `11ca842`).
3. Stop `tableinator` and `brainztableinator`.
4. Run `just deploy-groovemap --headless` (`lux-groovemap` ok=36 changed=8; `lux-cronduit` ok=11 changed=2).

**Before:** deployment `f599218`. **After:** deployment `11ca842`, checked out clean.

**Release set after the change** (versions as running on lux):

| Service | Release |
| --- | --- |
| `api` (catalog-api) | v0.17.0 |
| `explore` (graph-explorer) | v0.9.0 |
| `dashboard` (operations-console) | v0.5.0 |
| `insights` (analytics-engine) | v0.11.0 |
| `tableinator` (discogs-sql-loader, shadow) | v0.7.0 |
| `brainztableinator` (musicbrainz-sql-loader) | v0.8.1 |
| `graphinator` (discogs-graph-enricher) | v0.10.0 |
| `brainzgraphinator` (musicbrainz-graph-enricher) | v0.6.0 |
| `extractor-discogs` (discogs-ingestion) | v0.5.0 |
| `extractor-musicbrainz` (musicbrainz-ingestion) | v0.5.0 |
| `schema-init` (database-schema) | v0.17.0 |

Data-tier and infrastructure pins: neo4j `2026.10.2`, valkey `9.2.1`, rabbitmq `4-management@1c70aa90`,
otel-collector `0.166.0`, valkey-exporter `v1.99.0`.

**Verification on lux.**

- Every service is healthy on the release set above.
- `schema-init` (database-schema v0.17.0) exited 0: PostgreSQL 494/494 and Neo4j 45/45 checks. The 8 unread
  indexes that database-schema 0.16.1 drops are gone.
- All 16 work queues have consumers and 0 messages, and the `catalog-dlq-cap` policy is present.
- `discogs-import-status --prod` exited 0.
- API `/health` returned 200 in 36 ms. Search for `love` returned 200 in 0.69 s cold and 3 ms warm. `explore` and
  `dashboard` returned 200.
- `brainztableinator` reports `Reload mode seen`.

**Observations.**

- **Discogs completion replay.** The Discogs extractor (v0.5.0) resumed with all 4 files of dump `20261201` complete,
  and it re-sent `extraction_complete` for the four types. `tableinator` found no stale rows for any type. The shadow
  comparison is still not intact (gm-discogs-sql-loader-36tn).
- **MusicBrainz regular reload.** The MusicBrainz extractor found the new dump `20261205-001001` and began its regular
  reload on the new versions.

**Open.** The post-upgrade recovery capture failed. The collector image is present, and the capture likely needs the
operator's secrets session. It is pending with the operator.

### Promotion of the multi-arch index set (2026-12-02)

Every internal image now publishes an index with `linux/amd64` and `linux/arm64`, so an arm64 homelab runs the
whole stack natively. `RELEASED_IMAGE_DIGESTS` pins each release's **index digest** (never a per-platform
manifest digest), and `RELEASED_IMAGE_PLATFORMS` records the platforms each index lists. `just check` refuses a
pin whose recorded platforms lack `linux/amd64` or `linux/arm64`, and `scripts/check-images.py --index-platforms`
checks a raw index the same way at promotion time. The index digests below were resolved from the release tags;
each index and both of its platform images passed `gh attestation verify` (`--owner groovemap-music
--signer-repo groovemap-music/automation`), and a native arm64 run of each was checked, by the dispatcher on
2026-12-02. Recording a digest is not an instruction to deploy it.

| Variable | Reviewed index digest | Rollback tag and digest (single-platform index, amd64) |
| --- | --- | --- |
| `DATABASE_SCHEMA_IMAGE` `v0.17.0` | `sha256:9d045eb387ad4e1cd93b161e50516196d05cb6192c0096ff207b00d237010d4a` | `v0.16.1` — `sha256:57a31631cc672bc38c2879c2992bf7aace22b070e0659c2c2a4f68417c75f092` |
| `CATALOG_API_IMAGE` `v0.17.0` | `sha256:71f0f3ec674033c6faee3dd2d3e504607e7e0b172e1fffd061e908468504b613` | `v0.16.1` — `sha256:17a085b04de1a00859158058f5f905ef109ba5caa6c3e80667e010adf6988ac0` |
| `DISCOGS_INGESTION_IMAGE` `v0.5.0` | `sha256:73bb0c86c85ecb95c03c1531810ef2c5162be0d24f738009094d1b87de4c56bd` | `v0.4.2` — `sha256:e10bac0a762f2d4068ddc1838dc1986cb6c442e2669c9688ce3e85796365ad68` |
| `MUSICBRAINZ_INGESTION_IMAGE` `v0.5.0` | `sha256:d8600dafda02fe9e48f8b8e83507d353e1a53dcaef4a48f277b9ef72db40c602` | `v0.4.1` — `sha256:b3f03785faa03b0d445b74a3ab31f82d842bc0e739500b2021ac515fcf6a712c` |
| `DISCOGS_GRAPH_ENRICHER_IMAGE` `v0.10.0` | `sha256:e6e97883144e538d1b9d9557f07c50a1bd89a15e48971daef178059f48814ea3` | `v0.9.0` — `sha256:911f549dc4b39c8ca55388be8efcd4f813122fb7c7fcdada026339e0dbd35f3d` |
| `MUSICBRAINZ_GRAPH_ENRICHER_IMAGE` `v0.6.0` | `sha256:9db0a51847cdaf4fd0d94d3366dcd185a2ab0d7ff058e3c9bd88789d1f1c5e4f` | `v0.5.0` — `sha256:f382c6d1497fb598948876acb310ec355f98d99fbffe5820582e30df6d0c5329` |
| `DISCOGS_SQL_LOADER_IMAGE` `v0.7.1` | `sha256:9c43261e0741af2746187c8bf0c8da2f063d908f7ae56ac7ed3e357187bd9e35` | `v0.7.0` — `sha256:5ba8f9041b886ce75027a94c9e1a70556ecd1da920eebf9149b11ecd3006ea7a` |
| `MUSICBRAINZ_SQL_LOADER_IMAGE` `v0.9.0` | `sha256:728bf964bccdf7005aedd80f7701012a84a5f25c5f4ee5bb7df17aeaf1758e3d` | `v0.8.1` — `sha256:177bb633af8dafe4d16c710332fba3a15d34f2fba10046220c7357eb9311b691` |
| `OPERATIONS_CONSOLE_IMAGE` `v0.5.0` | `sha256:461c8516b6fd34eccb3151611ca65a4e70c26a5eec3c6ce883a049429aa97fc2` | `v0.4.0` — `sha256:9d1601c44decb380434b21dbd2f1bb9dbb3b715396158754f669c4877b66f234` |
| `GRAPH_EXPLORER_IMAGE` `v0.9.0` | `sha256:1befdb317687bb4d25e9e00973fda628bfe8d29f2ec0c0f92837277a88da5d21` | `v0.8.1` — `sha256:f73ad3fa6493dd8dc9244195a6ab59f3498189dd948e1c4dcedccf52876217b4` |
| `ANALYTICS_ENGINE_IMAGE` `v0.11.0` | `sha256:47b45a39c3f655e62fc1bfd0cbee39ee3673de11b8aa580b06210f01457801ce` | `v0.10.0` — `sha256:11e2d7810f74bd4dbab33ba126b7f77f930064600c9aad14dc62349a3d6d9fa9` |
| `POSTGRES_IMAGE` `v19.0.2` | `sha256:254193c0b0eff66cce5c0327b8afd7427d7a20034c23238d581ba3009756bf72` | `v19.0.0` — `sha256:50ccd5ec793f379be274e447de3aa2adaa0a958249f00182d3bafddc74c40c0f` |

A rollback pin is amd64 only: rolling back on an arm64 host runs it under emulation (or fails on a containerd
image store), so prefer rolling forward there. `scripts/pg_upgrade.py` and the `just smoke-pg-upgrade` rehearsal
still name `linux/amd64`, because they upgrade from `postgres` `v18.6.1`, which is published for that platform only;
`PG19` there now pins `v19.0.2`.

#### Native arm64 smoke evidence (2026-12-02)

Host: Apple-silicon Mac, Docker engine 29.5.2 on an `aarch64` Ubuntu 24.04.4 VM (`docker info` reports
`Architecture: aarch64`), no emulation, `DOCKER_DEFAULT_PLATFORM` unset (`env -u DOCKER_DEFAULT_PLATFORM`), Compose
files unmodified (no `platform` anywhere), the reviewed `.env` from `just env-init`, and unique project names
(`gm-pp91-*`, all removed afterwards; label-filtered `docker ps -a`, `docker volume ls` and `docker network ls` were empty).
`docker image inspect` reported `Architecture: arm64`, `Os: linux` for all twelve pinned internal images, from the
digests above.

| Command | Result |
| --- | --- |
| `just smoke-released` (`GM_RELEASED_STACK_PROJECT=gm-pp91-released`) | exit 0: every service healthy, clean stop |
| `just smoke-media` (`SMOKE_MEDIA_PROJECT=gm-pp91-media`) | 15/15 PASS |
| `just smoke-erasure` (`SMOKE_ERASURE_PROJECT=gm-pp91-erasure`) | 32/32 PASS |
| `just smoke-released-fixture` (`SMOKE_RELEASED_FIXTURE_PROJECT=gm-pp91-fixture`) | 7/7 PASS |

All four were rerun after the fix below and passed. The first fixture run failed: `smoke_media.py` ran the extractor with
`compose run --no-deps`, which skips `data-volume-init` (the one-shot production orders before the extractors), so the
`nocopy` `/discogs-data` volume stayed root-owned and the extractor, running as uid 1000, got `EACCES`
(`Failed to download Discogs data`). The smoke now runs `data-volume-init` first and requires it to report the hand-over, and it
fails when the extractor logs an error or nothing (`gm-deployment-q7ow`); a test fails on the old ordering. This was not an
image regression and not an architecture problem. The `linux/amd64` host run (acceptance 4) was not made from this Mac; it is
the `Homelab smoke` workflow's run (`.github/workflows/smoke-homelab.yml`) on the commit that carries these pins.

### Promotion of the lagging service images (2026-10-31)

Completes the [October 2026 operations console rollout](rollout-2026-10-operations-console.md)
in the reviewed set. Every digest was resolved from its released tag on GHCR and verified with
`gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` (exit 0 for all eight images in this section). Each tag is the latest published version of
its repository.

| Image | Reviewed digest | Rollback tag and digest |
| --- | --- | --- |
| `musicbrainz-graph-enricher:v0.4.0` | `sha256:e9fb87302678e4d8b3f681f9db4a509f2ed0eba0fb2378a8da18f846fd979057` | `v0.2.0` — `sha256:541cc5ef9823a970a44af2952e641a6c925011e1d653274e419fbfc72df62b6e` |
| `musicbrainz-sql-loader:v0.5.0` | `sha256:2de906859c354f5a69ffa3eca20febe51fa4eb043857c3b6b83287b67c63b809` | `v0.2.0` — `sha256:cab35264260d6df0e3a86e2022ed3a6b02506b8404aa845921ff7ec18605b027` |
| `operations-console:v0.2.0` | `sha256:61656dfdae0d82d9b413e19404ab29c9ca83cc320e52529b0d69ad1c47736fd0` | `v0.1.1` — `sha256:fa771bc34f5ed69a028587ae62095268301a774426ef90ee18c0b18f2e5f59b1` |
| `discogs-ingestion:v0.4.0` | `sha256:881d8f96842e17fa9dc3f2d43fab1a18abcee664e5bc2ec0374b45f09cceaa8d` | `v0.3.1` — `sha256:db418bfc97d2d364ac0e64045b492ad8492b500c84f8ce105a04cadd400ee17c` |
| `musicbrainz-ingestion:v0.3.0` | `sha256:7599975c51429dc5bbfa30a9e55a28bed6fd1afef8f3a9a5dfd7c0286d4da89a` | `v0.2.1` — `sha256:2b348519450cc9811fe8d194d0ef4b4dd3ead901b2f8e5883dec83a839bd9b37` |
| `graph-explorer:v0.2.2` | `sha256:edbbd476a2d324443453dd4045606350bb6ce3bf7a5bc77c357e8801cc3a0afa` | `v0.1.1` — `sha256:546e3823b811eb9d912c175a28a56153a72c95107089714393b3c21551f6e33b` |

At this 2026-10-31 snapshot, `discogs-graph-enricher` and `discogs-sql-loader` were still at
`v0.3.0` (then the latest tags). Their later `v0.4.0` promotions and gate evidence are recorded
below.
At that snapshot, commits `4d70985` and `204bc85` (graph enricher) and `6b8fa03` and `5faa9b5`
(SQL loader), the rollout's `HEALTH_PORT` override and exit-1 changes, were not in a release tag.
The subsequent v0.4.0 promotions below include the consumer changes. Rollout constraint O5 meant
those earlier releases were not coupled to anything.

Rolling the MusicBrainz consumers or the console back is not independent: they are coupled to the
Compose health ports and to the console's credentials (rollout constraints T1 and T2). Use the
[rollout's coupled-set rollback](rollout-2026-10-operations-console.md#roll-back-the-coupled-set-approval),
not a lone digest swap.

Disposable smokes ran on unmodified Compose files with an arm64 host's emulation only (internal
images as `linux/amd64`, `DOCKER_DEFAULT_PLATFORM` unset), the reviewed `.env` from
`just env-init`, and unique project names:

- `just smoke-released` (`gm-lqar-released`): exit 0, every service healthy, clean stop, and no
  `ACCESS_REFUSED` in any log. With the promoted images the brainz healthchecks on `8001` and
  `8002` pass, and the console starts without AMQP credentials.
- `just smoke-media` (`gm-lqar-media`): 15/15 PASS.
- `just smoke-erasure` (`gm-lqar-erasure`): 32/32 PASS.
- `just smoke-released-fixture` (`gm-lqar-fixture`, `discogs-ingestion` `v0.4.0` still ships the
  v1 extractor-smoke contract): 7/7 PASS.
- Teardown: label-filtered `docker ps -a`, `docker volume ls` and `docker network ls` returned no
  resources for any `gm-lqar-*` project.

### Promotion of catalog-api v0.6.0, analytics-engine v0.5.0 and database-schema v0.6.0 (2026-10-31)

Each digest was resolved from its released tag on GHCR (the index digest, with a `linux/amd64`
image manifest) and verified with `gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest>
--owner groovemap-music --signer-repo groovemap-music/automation` (exit 0 for all three). The
unattested `database-schema` build `sha256:c5e65477…` was not used.

| Image | Reviewed digest | Rollback tag and digest |
| --- | --- | --- |
| `catalog-api:v0.6.0` | `sha256:b41e01f57c7c3ac0f52fc26474145508b1755bb6275a08f0a2e41931a9c437d5` | `v0.4.0` — `sha256:4889f1ce04568a335bdfe698e11a3c8133238e0b0b61c91447ea4448a3e3ae43` |
| `analytics-engine:v0.5.0` | `sha256:bf1a3944a9f0b2d2a85f9470423ce0422e4433acb585ff3fd1b4e0763f116bfa` | `v0.1.1` — `sha256:a50a9eb79f58f463f287de379d6a87b68c39c3df84b8aa6a7c80f93294210c69` |
| `database-schema:v0.6.0` | `sha256:a16e4a2c5139e065a6e2a71390279732b349e58347aab8bdef33aa6e0f9b1465` | `v0.5.0` — `sha256:06fcc517d7f41075eff4d7ab202dd928b9069abc0bc39fabead4740672197fda` |

The rollback digests are the previous pins, re-resolved against GHCR. `catalog-api` `v0.6.0`
namespaces every Valkey key under `VALKEY_KEY_PREFIX` (default `groovemap:`) and bounds the upgrade
from unprefixed keys with `VALKEY_LEGACY_KEYS` (default `read`, a 24-hour window), so rolling back
to `v0.4.0` strands the prefixed keys it wrote (cache entries and revocations expire on their own).

Compatibility with the pinned loaders and enrichers: `database-schema` `v0.5.0` to `v0.6.0`
changes no DDL. Its diff touches `src/groovemap_schema/{initializer,postgres}.py` only to add the
`POSTGRES_PREPROVISIONED` mode (the dedicated path is unchanged) and bumps `msgpack`;
`contracts/persistence/v1/compatibility.json` changes only `application_runtime.tested_commit`. The
discogs and musicbrainz SQL loaders and graph enrichers therefore see the schema they were
reviewed against.

The promotion also sets `IDENTITY_AUTO_REATTACH_ENABLED: "true"` on the `api` service and flips
`EXTERNAL_STORE_FLOORS` to database-schema 0.6.0 (PostgreSQL) and catalog-api 0.6.0 with
analytics-engine 0.5.0 (Valkey), so the external-stores mode is supported.

Disposable smokes ran on an arm64 host with the internal images emulated as `linux/amd64`
(`DOCKER_DEFAULT_PLATFORM` unset), the reviewed `.env` from `just env-init`, and a unique project
name each (`gm-ew9k-released5`, `gm-ew9k-media`, `gm-ew9k-erasure2`):

- `just smoke-released`: exit 0 for the whole stack, including `schema-init` twice (idempotent DDL),
  every application service healthy, and a clean `stop`. It needed three local-only adjustments
  that this repository does not carry, because the pinned MusicBrainz and console images predate
  the Compose file: the `brainzgraphinator` and `brainztableinator` healthchecks probe `8011` and
  `8010` (the Compose file probes `8001` and `8002`), the console needs `RABBITMQ_HOST`,
  `RABBITMQ_USERNAME` and `RABBITMQ_PASSWORD` (it otherwise logs `ACCESS_REFUSED` as
  `discogsography`), and a longer `start_period` for emulation. None involves a promoted image;
  promoting those lagging images (`gm-deployment-lqar`) removes the need.
- `just smoke-media`: 15/15 PASS, including the barcode lookup through `catalog-api` `v0.6.0`.
- `just smoke-erasure`: 32/32 PASS. The first run failed `valkey recommendation keys present`
  (9/10) because `catalog-api` `v0.6.0` writes `groovemap:recommend:…`, so the smoke's unprefixed
  `recommend:*<user>*` pattern and seeded `snapshot:usercount:` key matched nothing the erasure
  sweeps. `scripts/smoke_erasure.py` now carries the `groovemap:` prefix.
- Teardown: each exit trap removed its stack; label-filtered `docker ps -a`, `docker volume ls` and
  `docker network ls` returned no resources for any `gm-ew9k-*` project. No other Compose project
  was touched.

### Promotion of graph-explorer v0.3.0 and operations-console v0.3.0 (2026-10-31)

Each digest was resolved from its released tag on GHCR and verified with `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` (exit 0 for both; signer `reusable-release.yml`, built from each
repository's `refs/tags/v0.3.0`).

| Image | Reviewed digest | Rollback tag and digest |
| --- | --- | --- |
| `graph-explorer:v0.3.0` | `sha256:ad1c3b6a7e21beb9393fca5057050ff883475a72972ee11e8c7eed5863b5d31e` | `v0.2.2` — `sha256:edbbd476a2d324443453dd4045606350bb6ce3bf7a5bc77c357e8801cc3a0afa` |
| `operations-console:v0.3.0` | `sha256:1d9e480b0404434a48e394d7e062d3f54eff25ac48a6a8d45ba015833b11d691` | `v0.2.0` — `sha256:61656dfdae0d82d9b413e19404ab29c9ca83cc320e52529b0d69ad1c47736fd0` |

Evidence:

- The published-image theme test for the canonical Explore theme passed against these images.
- The combined-pin Linux run and unmodified released, media, erasure, and released-fixture smoke
  evidence are recorded once under [the Discogs graph-enricher v0.4.0 promotion](#promotion-of-discogs-graph-enricher-v040-2026-11-01).
  That run used the reviewed console and Explore v0.3.0 pins in this section and inspected the
  enabled runtime services as healthy.
- The console's own test pins its default `*_MODE` and `*_URL` targets to this deployment's, so a
  before/after platform-health comparison against v0.2.0 was not run.

`CONSOLE_TARGETS_FLOOR` keeps the reviewed console minimum at v0.3.0. When an external-monitoring
overlay omits local exporters, an older console ignores the configured external targets and
`just deploy` reports a warning; it does not stop the stack.

Rolling back is a pin change to the rollback digest above for the affected image alone.

### Promotion of discogs-sql-loader v0.4.0 (2026-10-31)

The digest was resolved from the released tag on GHCR and verified with `gh attestation verify
oci://ghcr.io/groovemap-music/discogs-sql-loader@sha256:be15077013672f69384bd75fd591801bdabd80400eaa2fd4a686e2d82f6bbb0b
--owner groovemap-music --signer-repo groovemap-music/automation` (exit 0).

| Image | Reviewed digest | Rollback tag and digest |
| --- | --- | --- |
| `discogs-sql-loader:v0.4.0` | `sha256:be15077013672f69384bd75fd591801bdabd80400eaa2fd4a686e2d82f6bbb0b` | `v0.3.0` — `sha256:09f55827f972ec289baad7128acca061739fd9d4d350f23f3d6d22afeafee7e6` |

Why: `v0.3.0` never writes `public.loader_extraction_latch`, so the Discogs gate cannot complete.
`v0.4.0` writes it.

Compatibility: every relation `v0.4.0` requires is declared by `database-schema` `v0.5.0` and
`v0.6.0`, so the pinned `v0.6.0` schema needs no change (evidence: the discogs-sql-loader release
bead `gm-discogs-sql-loader-a8z0`).

Evidence:

- Diagnostic Linux run [41338188034](https://github.com/groovemap-music/deployment/actions/runs/41338188034)
  used this SQL v0.4.0 digest with graph-enricher v0.3.0. It proved the SQL latch was 4/4 durable
  with `refreshed_at`, but the overall gate remained closed because the graph marker was only 2/4.
  This is diagnostic evidence, not a green run of both promoted consumers.

Rolling back is a pin change to the rollback digest above for this image alone.

### Promotion of discogs-graph-enricher v0.4.0 (2026-11-01)

The published tag was built from the approved source commit
`1cf8c3cbd2401cc4b434dc80f17d5d29ab17c6f5` in release run
[41343109766](https://github.com/groovemap-music/discogs-graph-enricher/actions/runs/41343109766).
Its manifest digest was verified with `gh attestation verify
oci://ghcr.io/groovemap-music/discogs-graph-enricher@sha256:6f5dd84d18aa69cc40705bbabde269cefc7d7642e0818f1db2fba2588bde9c39
--owner groovemap-music --signer-repo groovemap-music/automation` (exit 0).

| Image | Reviewed digest | Rollback tag and digest |
| --- | --- | --- |
| `discogs-graph-enricher:v0.4.0` | `sha256:6f5dd84d18aa69cc40705bbabde269cefc7d7642e0818f1db2fba2588bde9c39` | `v0.3.0` — `sha256:e95fabb7633859c94e0913f9122ccbaed18a04a017c486886c38840c230ff80d` |

The published artifact was pulled and inspected for `linux/amd64`: OCI version `v0.4.0`, revision
`1cf8c3cbd2401cc4b434dc80f17d5d29ab17c6f5`, source
`https://github.com/groovemap-music/discogs-graph-enricher`, and image user `1000:1000` all match
the release. Source CI run
[41342658276](https://github.com/groovemap-music/discogs-graph-enricher/actions/runs/41342658276)
passed 567 unit tests and 14 real-Neo4j integration tests; 9 race regressions fail against the
old implementation.

The earlier Linux run [41338188034](https://github.com/groovemap-music/deployment/actions/runs/41338188034)
proved the SQL v0.4.0 latch was 4/4 durable and refreshed, but exposed the independent graph v0.3.0
race: only 2/4 graph completion markers persisted even though the relevant queues drained.

The real combined-pin Linux smoke [41343620122](https://github.com/groovemap-music/deployment/actions/runs/41343620122)
passed on deployment commit `fd649d58e9dbcf954842c1e03ffede1134be00ff` in 725 seconds. Its report
had 29 passing assertions and 77 stack checks. Both v0.4.0 consumers received all four genuine
fixture completion messages for version `20000101` at `2026-11-01T19:57:56Z`; the SQL latch row
durably contained all four signals (`artists`, `labels`, `masters`, `releases`; generation 1) with
`refreshed_at=2026-11-01T19:58:03.492945+00:00`, all four Neo4j graph markers were durable, and
all eight queues drained. The gate moved from exit 3 to `COMPLETE` exit 0 at
`2026-11-01T19:58:16Z`. The three MusicBrainz services were then enabled and each inspected as
running and healthy using the documented producer stand-in; this verifies phase-2 enablement, not
a full MusicBrainz import. No completion rows were inserted manually, the fixture was not
serialized, and the gate logic was unchanged.

The combined run also passed its negative cases: external-store off-network, wrong-CA, plaintext,
and override-rewiring refusals; UID 59000 refusal to read a mode-0600 secret; invalid collector
configuration unhealthy; failed DLQ policy initialization blocking seven dependents; and RabbitMQ
readiness failing with the app stopped despite a live ping, then recovering when the app started.
The legacy UID 1001 named-log failure was also reproduced.

Additional unmodified candidate smokes with the same reviewed graph v0.4.0 and SQL v0.4.0 pins:

- `just smoke-media`: 15/15 passed, exit 0; teardown removed all project containers, volumes and
  networks.
- `just smoke-released-fixture`: 7/7 passed, exit 0; no fake `SOURCE_DUMP_ID` or
  `SOURCE_DUMP_DATE`; teardown removed all project resources.
- `just smoke-released` (`gm-resume-released-20261101`): schema initialization succeeded twice,
  all ten application services became healthy, shutdown completed and teardown removed all project
  containers, volumes and networks.
- `just smoke-erasure`: 32/32 passed with unchanged API and store images; this scenario does not
  run the graph enricher, so the evidence remains applicable.

The final runtime comparison covered 41 candidate runtime, configuration and smoke files against
the rebased Linux-smoke branch. The only difference was `docker-compose.external-postgres.yml`'s
`PGSSLCERTMODE` setting, which these dedicated-store smokes do not use; all tested Compose inputs,
smoke scripts and complete reviewed image digest/version tables were byte-identical. This is why
the unmodified supporting smoke results apply to the reviewed pins above.

These fresh-run results do not reconstruct completion signals already acknowledged by v0.3.0. A
pin-only upgrade leaves a gate fail-closed if those terminal events are gone; do not restart the
extractor or write latch/marker rows. Recovery requires an operator-approved full new Discogs pass
after a read-only baseline, encrypted recovery bundle, headroom checks, an idle producer and
healthy v0.4.0 consumers. Plan and approve that recovery separately; it is not part of this
pin-only promotion.

### Promotion of musicbrainz-sql-loader v0.6.1 (2026-11-07)

One image: `musicbrainz-sql-loader:v0.6.1`, the fix for `gm-musicbrainz-sql-loader-ud7m`. Two MusicBrainz
releases can name one Discogs release, and their two messages wrote the same `graph.issued_on` range from two
transactions. The second insert hit `issued_on_pkey` and the message was dead-lettered to
`groovemap-musicbrainz-brainztableinator-releases.dlq`. v0.6.1 takes a transaction-scoped advisory lock on the
range, so the later message waits and then replaces the earlier one's edges; a real duplicate inside one
record still fails. Nothing here has been run on lux by this repository.

`gh attestation verify oci://ghcr.io/groovemap-music/musicbrainz-sql-loader@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, `org.opencontainers.image.revision`
equals the commit `v0.6.1` points to, `org.opencontainers.image.version` is `v0.6.1`, and the image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `musicbrainz-sql-loader:v0.6.1` | `sha256:c5654945af2f05835139764888893f179242adf3e04868a3c8917b95f037f56c` | `ac1036da6eedfd8f786de864c6ca38789458d113` | `v0.6.0` — `sha256:022fa4d665ac46203cb31b5bf94dd6dc825a3cf69e70a497a1c3a9d0efa2d8d9` |

**Superseded:** the `v0.6.0` pin in the 2026-11-07 release set below; it remains the rollback target.

**Paired floor unchanged.** `musicbrainz-sql-loader` `0.6.0` with `database-schema` `0.9.0` still applies and
`v0.6.1` meets it. No setting, volume or schema change.

**Parked messages.** After the loader is running v0.6.1, the messages in the `releases.dlq` can be moved back
to the releases queue by an operator. Processing is idempotent (the loader's edges for one release are deleted
and re-inserted, and the Discogs loader's rows are never in range), and two replays that collide now serialize
instead of failing. This record does not move them.

### Promotion of analytics-engine v0.6.2 and catalog-api v0.9.0 (2026-11-07)

Two images, and the order matters: **deploy `analytics-engine` v0.6.2 first, then `catalog-api` v0.9.0.**
`catalog-api` v0.9.0 returns `completeness_pct: null` for artists and labels, where v0.8.0 returned `0.0`
(images are no longer scored). `analytics-engine` v0.6.1 declares that field a non-optional float, so it fails
the daily job on the first null. v0.6.2 accepts null and stores it in the nullable `insights.data_completeness`
column (database-schema v0.8.0 or later, which this record's schema `v0.9.0` already is). `graph-explorer`
`v0.3.3` must also be live first, so the null renders as n/a (see the 2026-11-07 record below).

Both digests are the index digests of the released tags on GHCR. `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for both. On `linux/amd64`, `org.opencontainers.image.revision` equals the
commit the release tag points to (`analytics-engine` `v0.6.2` = `b872bb2d49389f5a14090fa1045d9ea75aac9208`,
`catalog-api` `v0.9.0` = `fe4e68c0ff4786718e5bd4bd5d5117720c7780ed`), `org.opencontainers.image.version` equals the
tag, and both image users are `1000:1000`. Both commits contain the null fix: `aabcbd2` in `v0.6.2` and `6affd99`
in `v0.9.0`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `analytics-engine:v0.6.2` | `sha256:a619f5cd4aa67492c35766836db79468a098ba9d2d6f0a074f443131a26d6849` | `b872bb2d49389f5a14090fa1045d9ea75aac9208` | `v0.6.1` — `sha256:a88d82a0486840d9e89ac75cd91e263b642d6b1cb6a33357d7fe2f73e156caf1` |
| `catalog-api:v0.9.0` | `sha256:c5304e52c184f4b3dc25aa0175e5bcc05db650270608f0152d73bd8eecccdeba` | `fe4e68c0ff4786718e5bd4bd5d5117720c7780ed` | `v0.8.0` — `sha256:4b41ea68cafe2817d25f3d17946747d2f1729c6e1039fc4e6943f8e33f809653` |

**Superseded:** the `analytics-engine` `v0.6.1` and `catalog-api` `v0.8.0` pins in the 2026-11-07 release set below.
They remain the rollback targets.

**Rollback order is the reverse:** `catalog-api` back to `v0.8.0` first (it works with either analytics-engine),
then `analytics-engine` back to `v0.6.1`. Rolling `analytics-engine` back while `catalog-api` v0.9.0 is live
brings the daily job back to the null failure. No schema change here: the schema is the `database-schema` v0.9.0
record below, and it is not rolled back.

### Promotion of database-schema v0.10.0, analytics-engine v0.7.0 and catalog-api v0.10.0 (2026-11-07)

Three images, and the order matters: **deploy `database-schema` v0.10.0 first** (it adds
`label_longevity.is_placeholder`), **then `analytics-engine` v0.7.0, then `catalog-api` v0.10.0.**
Nothing is deployed by this record.

This promotion supersedes the unmerged catalog-api v0.9.1 promotion gm-deployment-p03a. That bead
should be closed. Its digest was never pinned, so there is nothing to roll back to from it.

Each digest is the index digest of the released tag on GHCR. `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for all three. On `linux/amd64`, `org.opencontainers.image.revision`
equals the commit the release tag points to, `org.opencontainers.image.version` equals the tag, and every
image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.10.0` | `sha256:0624cda98c4460eff0c25ea905d220bad509099100dbc55cc91f2688e9a76749` | `4252e933e71199be62184752af410542e5894ab8` | `v0.9.0` — `sha256:1076fef32c5b922b9228ab5b257e75143d5ee58d964b75a7c6f37dc9a539461b` |
| `analytics-engine:v0.7.0` | `sha256:eb6eecf916c876ea22bbfb0c669a780e702941b24c55dfacdea4a1f48968bd4f` | `2ea83b9ea25a49a1e1ebe932dde21e471a994216` | `v0.6.2` — `sha256:a619f5cd4aa67492c35766836db79468a098ba9d2d6f0a074f443131a26d6849` |
| `catalog-api:v0.10.0` | `sha256:427f4b71540bc28c598309a92322d11f814aa82b33058d6c328285a4b1d973c6` | `583769f1307e82292a3801974c85a4318152eec6` | `v0.9.0` — `sha256:c5304e52c184f4b3dc25aa0175e5bcc05db650270608f0152d73bd8eecccdeba` |

**Superseded:** the `database-schema` `v0.9.0`, `analytics-engine` `v0.6.2` and `catalog-api` `v0.9.0`
pins in the records above. They are the rollback targets in the table.

**Rollback order is the reverse of deploy order:** `catalog-api` back to `v0.9.0` first, then
`analytics-engine` back to `v0.6.2`. The schema is not rolled back (`v0.10.0` stays applied). This record does
not verify that `catalog-api` `v0.9.0` or `analytics-engine` `v0.6.2` run against the `v0.10.0` schema, so check
that before a rollback.

`check-images.py` passes with these pins, and `RELEASED_IMAGE_VERSIONS` records the new versions.

### Promotion of database-schema v0.11.0 (2026-11-07)

`database-schema:v0.11.0` resolved from its released tag on GHCR (the index digest). Nothing is deployed by
this record: the operator runs the lux schema window below, after `database-schema` `v0.11.0` is pinned.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.11.0` | `sha256:4733f4b710bc1fc05752cb7418340f5657fb28ff156fbd20cfb7c0196031dfef` | `8e1117f8fbf2d3ad419e30851494d6ee9978edf7` | `v0.10.0` — `sha256:0624cda98c4460eff0c25ea905d220bad509099100dbc55cc91f2688e9a76749` |

`gh attestation verify oci://ghcr.io/groovemap-music/database-schema@sha256:4733f4b7…dfef --owner
groovemap-music` exited 0 (1 SLSA provenance v1 attestation verified). On `linux/amd64`,
`org.opencontainers.image.revision` equals `8e1117f8fbf2d3ad419e30851494d6ee9978edf7`, the commit tag `v0.11.0`
points to, `org.opencontainers.image.version` is `v0.11.0`, and the image user is `1000:1000`.

**Supersedes** `database-schema:v0.10.0` in the record above. The `v0.10.0` digest is the rollback target.

**What it adds.** The `release_search` side table and its triggers, the per-day identity ledger rollup, and
`pg_stat_statements` when the server preloads it.

**Operator steps (lux).** Stop the SQL writers (`tableinator`, `brainztableinator`), then run `schema-init` as
the schema owner in a quiet window. Then run `CALL public.release_search_backfill();` and check
`SELECT * FROM public.release_search_drift();`, which must return `(0,0,0)`.
Never run an older `schema-init`. Once `v0.11.0` has run, the schema is not rolled back: the rollback digest
above is for the image pin only.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["DATABASE_SCHEMA_IMAGE"]` as `0.11.0`.
The two too-new schema floor tests now use `0.12.0`, since `0.11.0` is the pinned release.

### Promotion of catalog-api v0.11.0 (2026-11-08)

One image: `catalog-api:v0.11.0`, which ranks unfiltered release search from `public.release_search` (gm-catalog-api-ysh9),
with the label-longevity contract parameters and the label-dna and ledger performance work. Nothing is deployed by
this record. It needs `database-schema` `v0.11.0`, which is already the reviewed pin and applied on lux with
`release_search` backfilled and drift `(0,0,0)`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.11.0` | `sha256:25375d52a1484888b09b0f6daa31f1590672bc18d9d064ece503e9ef689e4830` | `e91f1f3dcfd657578d3e2660f78778e95bb189c9` | `v0.10.0` — `sha256:427f4b71540bc28c598309a92322d11f814aa82b33058d6c328285a4b1d973c6` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@sha256:25375d52…4830 --owner
groovemap-music` exited 0 (1 SLSA provenance attestation verified). On `linux/amd64`,
`org.opencontainers.image.revision` equals `e91f1f3dcfd657578d3e2660f78778e95bb189c9`, the commit the annotated
tag `v0.11.0` peels to, `org.opencontainers.image.version` is `v0.11.0`, and the image user is `1000:1000`.

**Supersedes** `catalog-api:v0.10.0` in the record above. The `v0.10.0` digest is the rollback target.

**Operator step (lux).** After confirming `SELECT * FROM public.release_search_drift();` returns `(0,0,0)`, recreate
only the API: `up -d --no-deps api`. No `schema-init` is needed; the schema is already at `v0.11.0`.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["CATALOG_API_IMAGE"]` as `0.11.0`.
`PAIRED_IMAGE_FLOORS` refuses `catalog-api` `0.11.0` on any `database-schema` older than `0.11.0`, since an older
schema lacks `release_search`.

### Promotion of catalog-api v0.11.1 (2026-11-09)

One image: `catalog-api:v0.11.1`, the windowed ledger works read. It uses the per-work summary when the window holds
every event, and otherwise full days from the per-day rollup (gm-catalog-api-tn5r). Nothing is deployed by this
record. It runs on `database-schema` `0.11.0` and later, so it adds no new paired floor. `database-schema` `v0.12.0`
is applied on lux with the rollup filled, and that does not change this image.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.11.1` | `sha256:426182b6e2023cb4f73e397c31956f53cb963b8c03df37d65f4990f23c15ee84` | `c04b540b8c005612505be99f3b614e0f90e04d3a` | `v0.11.0` — `sha256:25375d52a1484888b09b0f6daa31f1590672bc18d9d064ece503e9ef689e4830` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@sha256:426182b6…5ee84 --owner
groovemap-music` exited 0. On `linux/amd64`, `org.opencontainers.image.revision` equals
`c04b540b8c005612505be99f3b614e0f90e04d3a`, the commit the annotated tag `v0.11.1` peels to,
`org.opencontainers.image.version` is `v0.11.1`, and the image user is `1000:1000`.

**Supersedes** `catalog-api:v0.11.0` in the record above. The `v0.11.0` digest is the rollback target.

**Operator step (lux).** Recreate only the API after the release set is reviewed: `up -d --no-deps api`. No
`schema-init` is needed.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["CATALOG_API_IMAGE"]` as `0.11.1`. The
existing `PAIRED_IMAGE_FLOORS` entry for `catalog-api` is unchanged.

### Promotion of catalog-api v0.11.3 (2026-11-09)

One image: `catalog-api:v0.11.3`, the search release from the tag on `56db8b5537a3d514a98992340dea37be73751519`. It is
`v0.11.2` plus only `gm-catalog-api-zi2r`, on the release branch `release/v0.11.x-search`. It carries none of `main`'s
unreleased prototype or Missing/copy source. Searches that exclude releases (for example `types=master`) skip the
release facets, which removes the ~0.6 s floor on master search. Nothing is deployed by this record.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.11.3` | `sha256:4e5a8d7f94d9d985a90d48c31306c903e61a8d7cc87a8412a843dcee3cbf8d57` | `56db8b5537a3d514a98992340dea37be73751519` | `v0.11.2` — `sha256:b0b74d531701e456ef30f8af3e0695cf458aa085a3b2269637679420c4cb6f37` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@sha256:4e5a8d7f…8d57 --owner groovemap-music`
exited 0. On `linux/amd64`, `org.opencontainers.image.revision` equals `56db8b5537a3d514a98992340dea37be73751519`, the
commit the `v0.11.3` tag is on, `org.opencontainers.image.version` is `v0.11.3`, and the image user is `1000:1000`.

**Pair.** The image has the same schema requirement as `v0.11.2`: it reads `release_search`'s facet columns and
`master_search`, which `database-schema` `v0.12.0` creates. The existing `PAIRED_IMAGE_FLOORS` row for `CATALOG_API_IMAGE`
`0.11.2` already covers `0.11.3`, so it is unchanged. The reviewed `database-schema` `v0.13.0` meets it.

**Supersedes** `catalog-api:v0.11.2` in the record above. The `v0.11.2` digest is the rollback target.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["CATALOG_API_IMAGE"]` as `0.11.3`.

### Promotion of catalog-api v0.11.4 (2026-11-09)

One image: `catalog-api:v0.11.4`, the search release from the tag on `9f6980346e563eec8eb20eacd9a153e316b15504`. It is
`v0.11.3` plus only `gm-catalog-api-2hrn`, on the release branch `release/v0.11.x-search`. Genre and style trends read
the per-year series that `discogs-graph-enricher` `v0.7.0` stores (live on lux, `stats_version` 2), and fall back to the
live traversal when that series is absent, so the image stays safe on an older enricher. Nothing is deployed by this
record.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.11.4` | `sha256:6593499eeb761c45e0229e91ebfd1bf370587cdbc35f4b06ac3231479db1bb2a` | `9f6980346e563eec8eb20eacd9a153e316b15504` | `v0.11.3` — `sha256:4e5a8d7f94d9d985a90d48c31306c903e61a8d7cc87a8412a843dcee3cbf8d57` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@sha256:6593499e…1bb2a --owner groovemap-music`
exited 0. On `linux/amd64`, `org.opencontainers.image.revision` equals `9f6980346e563eec8eb20eacd9a153e316b15504`, the
commit the `v0.11.4` tag is on, `org.opencontainers.image.version` is `v0.11.4`, and the image user is `1000:1000`.

**Pair.** No new paired floor. The image keeps the `v0.11.3` schema requirement, which the existing
`PAIRED_IMAGE_FLOORS` row for `CATALOG_API_IMAGE` `0.11.2` already covers. The reviewed `database-schema` `v0.13.0`
meets it.

**Supersedes** `catalog-api:v0.11.3` in the record above. The `v0.11.3` digest is the rollback target.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["CATALOG_API_IMAGE"]` as `0.11.4`.

### Promotion of catalog-api v0.11.2 (2026-11-09)

One image: `catalog-api:v0.11.2`, the search release. It is `v0.11.1` plus only the search commits from
`gm-catalog-api-2jka` and `gm-catalog-api-4asm`, on the release branch `release/v0.11.x-search`. It carries none of
`main`'s unreleased prototype or Missing/copy source. Facets and filtered release branches read `public.release_search`,
master search reads `public.master_search`, and release facets count every match. Nothing is deployed by this record.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.11.2` | `sha256:b0b74d531701e456ef30f8af3e0695cf458aa085a3b2269637679420c4cb6f37` | `35781fe47667d93afa0da554791d37bfc7a3e150` | `v0.11.1` — `sha256:426182b6e2023cb4f73e397c31956f53cb963b8c03df37d65f4990f23c15ee84` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@sha256:b0b74d53…cb6f37 --owner groovemap-music`
exited 0. On `linux/amd64`, `org.opencontainers.image.revision` equals `35781fe47667d93afa0da554791d37bfc7a3e150`, the
commit the `v0.11.2` tag is on, `org.opencontainers.image.version` is `v0.11.2`, and the image user is `1000:1000`.

**Pair.** The image reads `release_search`'s facet columns and `master_search`, which `database-schema` `v0.12.0`
creates. `PAIRED_IMAGE_FLOORS` gains `CATALOG_API_IMAGE` `0.11.2` needs `DATABASE_SCHEMA_IMAGE` `0.12.0`. Older schemas
lack those, so search would fail. The `0.11.0` pair stays in place.

**Supersedes** `catalog-api:v0.11.1` in the record above. The `v0.11.1` digest is the rollback target.

**Operator step (lux).** Recreate only the API after the release set is reviewed: `up -d --no-deps api`. No
`schema-init` is needed. The `v0.11.1` record above has `database-schema` `v0.12.0` applied on lux, which meets the
paired floor; confirm that before recreating the API.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["CATALOG_API_IMAGE"]` as `0.11.2`.

### Promotion of database-schema v0.12.0 (2026-11-09)

`database-schema:v0.12.0` resolved from its released tag on GHCR (the index digest). Nothing is deployed by
this record: the operator runs the lux schema window below, after `database-schema` `v0.12.0` is pinned.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.12.0` | `sha256:2c39b94efd6ad2436e60114435275fd9887ecf49e5a777b6a573763aa9b9f522` | `df17cecead1ec8cfd83f103bb63e7ddb8d5db9b5` | `v0.11.0` — `sha256:4733f4b710bc1fc05752cb7418340f5657fb28ff156fbd20cfb7c0196031dfef` |

`gh attestation verify oci://ghcr.io/groovemap-music/database-schema@sha256:2c39b94f…b522 --owner
groovemap-music` exited 0. On `linux/amd64` (manifest `sha256:d7841999…bfef`), `org.opencontainers.image.revision`
equals `df17cecead1ec8cfd83f103bb63e7ddb8d5db9b5`, the commit the annotated tag `v0.12.0` peels to,
`org.opencontainers.image.version` is `v0.12.0`, and the image user is `1000:1000`.

**Supersedes** `database-schema:v0.11.0` in the record above. The `v0.11.0` digest is the rollback target.

**What it adds.** Search facet and filter columns on `public.release_search` (`genres`, `year`, `country`,
`media_families`, `media_mediums`) and a new `public.master_search` with capture triggers on `public.masters`.
It pins `n_distinct` on `graph.credited_on.release_id` and `graph.track_credited_on.release_id`, and on a populated
identity ledger whose `work_summary_day` is empty or missing it requests one ledger rebuild. All changes are additive.

**Operator steps (lux).** After `schema-init` as the schema owner, outside a transaction:

1. `ANALYZE graph.credited_on;` and `ANALYZE graph.track_credited_on;`
2. `SELECT identity_ledger_refresh();` (a full rebuild, about 6 minutes)
3. `CALL public.master_search_backfill();` (about 1 minute), then `SELECT * FROM public.master_search_drift();`, which must return `(0,0,0)`
4. `CALL public.release_search_backfill();` (about 10 minutes; it rewrites every `release_search` row), then `VACUUM public.release_search;`
5. `SELECT * FROM public.release_search_drift();`, which must return `(0,0,0)`

If a drift check hits `/dev/shm` limits, run `SET max_parallel_workers_per_gather = 0;` first. catalog-api reads the
new columns and `master_search` only after both drift checks pass. Never run an older `schema-init`. Once `v0.12.0`
has run, the schema is not rolled back: the rollback digest above is for the image pin only.

`check-images.py` pins the new digest and records `RELEASED_IMAGE_VERSIONS["DATABASE_SCHEMA_IMAGE"]` as `0.12.0`.
The too-new schema floor tests now use `0.13.0`, since `0.12.0` is the pinned release.

### Promotion of discogs-graph-enricher v0.8.0 (2026-11-09)

The index digest of the released tag on GHCR. Nothing is deployed by this record: on lux it is a `graphinator`-only
recreate (render compare, then `docker compose up -d --no-deps graphinator`), which runs one full stats sweep because
`STATS_VERSION` moves to 3.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `discogs-graph-enricher:v0.8.0` | `sha256:f74eeda853eb0e54c74fa86a20ffb5a0469baee1bd6bc7b06e4e52b917362cf3` | `7ce7e36eed9fdbca791c5c97f650acce19976f39` | `v0.7.0` — `sha256:69634f1473574fec51623d0ba289137be7b0dce65684251357e333a57798d929` |

`gh attestation verify oci://ghcr.io/groovemap-music/discogs-graph-enricher@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, `org.opencontainers.image.revision` equals the
commit `v0.8.0` peels to, `org.opencontainers.image.version` is `v0.8.0`, and the image user is `1000:1000`.

**What changes.** Label nodes gain stored longevity fields (`first_year`, `last_year`, `years_active`,
`total_releases`, `peak_decade`) computed in the existing `label_stats` walk (gm-discogs-graph-enricher-70nx).
catalog-api reads them once the newest ExtractionCompletion has `stats_version >= 3` and falls back to a live traversal
otherwise, so the order against catalog-api does not matter for correctness. The `label_stats` step reads about 4-5%
more (an estimated 15-25 s on its 165 s); confirm the real figure from graphinator's step durations after deploy.

**Supersedes** `discogs-graph-enricher:v0.7.0` from the 2026-11-09 set.

### Promotion of the seen-list keeper loaders (2026-12-06): discogs-sql-loader v0.7.1 and musicbrainz-sql-loader v0.9.0

Each digest is the index digest of the released tag on GHCR, re-verified as the sha256 of the raw index
(`docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | shasum -a 256`). Both indexes list
`linux/amd64` and `linux/arm64` (`scripts/check-images.py --index-platforms`), and on both platforms the image user is
`1000:1000` and `org.opencontainers.image.version` equals the tag. **Deployed on lux 2026-12-06** at deployment
`f6746a5`, with both pins above; see [Lux upgrade to deployment `f6746a5`](#lux-upgrade-to-deployment-f6746a5-2026-12-06)
for what ran and how it was verified.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `discogs-sql-loader:v0.7.1` | `sha256:9c43261e0741af2746187c8bf0c8da2f063d908f7ae56ac7ed3e357187bd9e35` | `a6b4e17a89470ea90d270b6fdca63c6e5fe331f7` | `v0.7.0` — `sha256:5ba8f9041b886ce75027a94c9e1a70556ecd1da920eebf9149b11ecd3006ea7a` |
| `musicbrainz-sql-loader:v0.9.0` | `sha256:728bf964bccdf7005aedd80f7701012a84a5f25c5f4ee5bb7df17aeaf1758e3d` | `68552b7a7d976795e70cf65cacaa38ed678cf56b` | `v0.8.1` — `sha256:177bb633af8dafe4d16c710332fba3a15d34f2fba10046220c7357eb9311b691` |

**Supersedes** `discogs-sql-loader:v0.7.0` and `musicbrainz-sql-loader:v0.8.1`; their digests are the rollback targets above.

**What it changes.**

- Both loaders now keep their seen list: each re-opens a seen list whose registry row is gone, at startup and again every
  `SEEN_LIST_CHECK_INTERVAL` seconds (default `300`). The value must be positive, or startup fails.
- `musicbrainz-sql-loader` `v0.9.0` also gets the shutdown signal-handler fix.
- Neither release changes the schema contract (no schema change, per the release notes).

**Paired floor.** None is added and no `PAIRED_IMAGE_FLOORS` row moves. Every row is a first-release threshold ("this
release needs that schema or newer"), and the existing loader rows (`0.5.0`/`0.8.0`, `0.6.0`/`0.9.0`, `0.8.0`/`0.14.0`)
already hold for the new versions, because neither release asks for more schema. `check-images.py` records
`RELEASED_IMAGE_VERSIONS` as `0.7.1` and `0.9.0` and `RELEASED_IMAGE_PLATFORMS` as both platforms; no other pin changes.

**Rollout.** Recreate only the two loaders, and never while a reload is running (a recreate interrupts the extraction
they are consuming): `docker compose up -d --no-deps tableinator brainztableinator`. This had to land before the January
Discogs reload (`gm-deployment-frff`), which waits on a reload proven intact. It landed on 2026-12-06 as part of the
full deploy recorded in [Lux upgrade to deployment `f6746a5`](#lux-upgrade-to-deployment-f6746a5-2026-12-06). Rollback
is the pin in the table plus the same `up -d --no-deps` for that service.

### Promotion of the 2026-11-09 set: database-schema v0.13.0, discogs-sql-loader v0.6.0, musicbrainz-sql-loader v0.7.0 and discogs-graph-enricher v0.7.0

Each digest is the index digest of the released tag on GHCR. Nothing is deployed by this record: the operator
runs the lux window in the [rollout log](rollout-log.md#lux-upgrade-the-2026-11-09-set) afterwards.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.13.0` | `sha256:f04f4e08f5fa7df3c5613333ce57f92f7ee306b127e26d6387c496b5a82d01af` | `a225c3db6556adf3141ce115b5afb96068d2c44e` | `v0.12.0` — `sha256:2c39b94efd6ad2436e60114435275fd9887ecf49e5a777b6a573763aa9b9f522` (image pin only; never roll the schema back) |
| `discogs-sql-loader:v0.6.0` | `sha256:64e18ea3554d5e3c944a59fd73397c6f5d0d2bb6ad821e939e0a3f5965b9f491` | `2232dd32fa136523fe6b45a0fb2268aa7ea9c4d0` | `v0.5.0` — `sha256:5a77fbdeb44759e3547b52bad7b9193a3d7f36dbb41668b553fedb2a1bff5f17` |
| `musicbrainz-sql-loader:v0.7.0` | `sha256:16345121813c9b85d70d97f3ce28a2364299ff64e46c7accc4b6443424715212` | `a720a86d1c778b19c2a569850e1f40836dd1ecf2` | `v0.6.1` — `sha256:c5654945af2f05835139764888893f179242adf3e04868a3c8917b95f037f56c` |
| `discogs-graph-enricher:v0.7.0` | `sha256:69634f1473574fec51623d0ba289137be7b0dce65684251357e333a57798d929` | `85bea6f2fd4af3042068f9193e3eacee28530337` | `v0.6.2` — `sha256:d13b496070b4deba6756d5f572f9b7c10bff9982257ef2739f99a6038e91b487` |

`gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for all four. On `linux/amd64`, `org.opencontainers.image.revision` equals the
commit each release tag peels to, `org.opencontainers.image.version` equals the tag, and every image user is
`1000:1000`.

**Supersedes** `database-schema:v0.12.0`, `discogs-sql-loader:v0.5.0`, `musicbrainz-sql-loader:v0.6.1` and
`discogs-graph-enricher:v0.6.2`; their digests are the rollback targets above.

**What it adds.**

- `database-schema` `v0.13.0`: `loader_seen` seen lists and a reordered `graph.issued_on` key. On lux the new index
  `issued_on_pkey_new` was already built `CONCURRENTLY` and is valid (2026-11-09, 1009 MB), so `schema-init`'s key swap is
  catalog-only.
- `discogs-sql-loader` `v0.6.0` and `musicbrainz-sql-loader` `v0.7.0`: seen lists in shadow mode by default (a startup
  probe; touch mode on an older schema). MusicBrainz also gets lock-free no-op upserts.
- `discogs-graph-enricher` `v0.7.0`: per-year Genre and Style series and `STATS_VERSION` 2, so the first start runs
  one full stats sweep.

**Paired floor.** None is added. The loaders fall back to touch mode against a schema without `loader_seen`, so
`PAIRED_IMAGE_FLOORS` is unchanged (a comment beside it says so). `check-images.py` records
`RELEASED_IMAGE_VERSIONS` as `0.13.0`, `0.6.0`, `0.7.0` and `0.7.0` for the four images; no other pin changes. The
too-new schema floor tests now use `0.14.0`, since `0.13.0` is the pinned release.

### Promotion of postgres v19.0.0 (2026-11-30)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `postgres:v19.0.0` | `sha256:50ccd5ec793f379be274e447de3aa2adaa0a958249f00182d3bafddc74c40c0f` | `bf1976bb3c05bb8bfc34979245c93e7ea3259bc3` | `v18.6.1` — `sha256:7887f0365c4c36f007bd9238e69051483ed1617fc93f1e2b672b2cccdb10ae10` |

`gh attestation verify oci://ghcr.io/groovemap-music/postgres@sha256:50ccd5ec793f379be274e447de3aa2adaa0a958249f00182d3bafddc74c40c0f
--owner groovemap-music --signer-repo groovemap-music/automation --source-ref refs/tags/v19.0.0` exited 0 (1 SLSA
provenance attestation from `groovemap-music/postgres`, signed by automation's `reusable-release.yml@833cb464`). The
digest is the index the `v19.0.0` tag resolves to, published for `linux/amd64` only.
`org.opencontainers.image.revision` equals `bf1976bb…`, the commit the annotated tag `v19.0.0` peels to, and
`org.opencontainers.image.version` is `v19.0.0`. The image's `org.opencontainers.image.description` label still says
`postgres:18-alpine`; its release Dockerfile is `FROM postgres:19-alpine@sha256:cac45fb483caee3668946088a1c0532db89d5285c28dbfeac889b4068296e06f`
and the image reports `PG_VERSION=19.0`.

**What changes.** PostgreSQL 18.6 to 19.0. Both releases are Alpine 3.24.4 with pgvector v0.8.7; `pg_stat_statements`
moves from 1.12 to 1.13. This is a major version: a PostgreSQL 18 data directory cannot start on it.

**Supersedes** `postgres:v18.6.1`, which stays the source and the rollback of `just pg-upgrade`.

**Operator steps (dedicated stack).** Do not just redeploy. `just env-init` writes this image into `.env`, and an
install on PostgreSQL 18 data then gets exit 3 from `just deploy` until it has been through
[the PostgreSQL 18 to 19 upgrade](postgres-upgrade.md) in an approved window, or until `just pg-upgrade rollback`
puts v18.6.1 back ([the check](postgres-upgrade.md#the-check-just-deploy-makes)). A fresh install starts on 19.
An external PostgreSQL, lux's included, is its administrator's to upgrade; GrooveMap still accepts 18 or newer.
Nothing was deployed or upgraded by this record.

**Verification.** On the new digest: `just check`; `just smoke-infra` (healthy on this digest); and the data check
against throwaway volumes made by each release's `initdb` (18 with 19 and 19 with 18 refused, both matching majors
and a missing volume accepted, the volumes' files unchanged). On an Apple-silicon host, the homelab smoke's stand-in
server also started on this digest with TLS and took [homelab.md](homelab.md#what-groovemap-needs-from-each-server)'s
provisioning SQL (`pg_trgm` 1.6, `vector` 0.8.7, `pg_stat_statements` 1.13). The full homelab smoke needs a Linux
amd64 host, so its result is the `Homelab smoke` workflow's run on the commit that carries this pin.

**PostgreSQL 19 default changes reviewed** against `docker-compose.yml` (development) and `docker-compose.prod.yml`,
from the [release notes](https://www.postgresql.org/docs/19/release-19.html) and a comparison of every `pg_settings`
boot value of the two images. None of the settings either Compose file passes to `postgres` was removed, and `jit` is
the only one whose default changed.

| Change in 19 | This stack | Action |
| --- | --- | --- |
| `jit` defaults to `off` (was `on`) | Production sets `jit=on`, so it behaves as before. The development stack sets nothing and now runs without JIT. | None. Production keeps its explicit setting; the development stack takes the upstream default. catalog-api already runs search statements with `jit=off`. |
| `max_locks_per_transaction` 64 to 128 | Not set. 19 sizes the lock table differently, and the release notes say a setting must be doubled to keep its capacity, so the new default keeps the old capacity. | None. A server that sets it explicitly (an override, an external server) should double its value. |
| `default_toast_compression` `pglz` to `lz4` | Not set. Only newly stored values use it. `pg_upgrade` carries `pglz` values unchanged, and both stay readable. A dump and restore stores them as `lz4`. | None |
| `io_workers` removed (`io_min_workers`, `io_max_workers` and two timing settings replace it) | Set nowhere. An override or `postgresql.auto.conf` that sets `io_workers` must drop it. | None |
| `pg_stat_statements`: `FETCH` sizes are grouped as one constant; generic and custom plan counts added | Preload, `max`, `track=all` and `track_utility=off` are unchanged. Compare a 19 `FETCH` entry with its 18 entries as a group. | None |
| `log_lock_waits` on by default | Lock waits longer than `deadlock_timeout` are now logged. | None |
| `log_autoanalyze_min_duration` added (default 10 min); `log_autovacuum_min_duration` now covers only vacuum | Neither is set. | None |
| Autovacuum scoring and parallel autovacuum (`autovacuum_max_parallel_workers`, default 0) | Production's autovacuum settings are unchanged; parallel autovacuum stays off. | None |
| Parallel vacuum shares one cost delay budget | Autovacuum is not parallel here. A manual parallel `VACUUM` with a cost delay set can run slower. | None |
| Socket directory `/var/run/postgresql` to `/run/postgresql` | The same directory in the image (`/var/run` links to `/run`). The extractor smoke's tmpfs at the old path was checked on 19. | None |
| MD5 warnings, password expiry warnings, RADIUS removed, `standard_conforming_strings` forced on, `btree_gist` `inet`/`cidr` indexes refused | The stack authenticates with SCRAM and uses none of the others. `pg_upgrade --check` refuses such indexes before it copies anything. | None |

Neo4j is unchanged, and nothing here uses PostgreSQL 19's property graph queries (ADR 0012).

### Promotion of catalog-api v0.16.1 (2026-11-16)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.16.1` | `sha256:17a085b04de1a00859158058f5f905ef109ba5caa6c3e80667e010adf6988ac0` | `911645dfa99789c922863e524e54e5794b13c510` | `v0.16.0` — `sha256:deaef3c8bf6d4ca44bb6843b4e3b0cc66de0914e7bdc27376886325a00b0b140` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.16.1` peels to, the
version label equals the tag, and the image runs as user `1000:1000`.

**What changes.**

- A search genre filter returns only releases tagged with one of the chosen genres (gm-catalog-api-9vdz, operator
  decision 2026-11-16). Before, releases with no genres passed every genre filter and were counted in the total.
  Artist, label and master hits are unchanged.
- The persistence contract copy matches database-schema v0.16.1. catalog-api reads none of the changed fields.

**Paired floor.** None added. The floor self-check tests now name catalog-api `0.16.1` as the reviewed version.

**On lux.** Pull and recreate `api`. No schema change, no loader stop.

**Supersedes** `catalog-api:v0.16.0`.

### Promotion of database-schema v0.16.1 (2026-11-15)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.16.1` | `sha256:57a31631cc672bc38c2879c2992bf7aace22b070e0659c2c2a4f68417c75f092` | `c093c092524b9ac206c40ed73986b009d933888e` | `v0.16.0` — `sha256:3e3bf08be4e8344130c070a452d5edd951ecaa53497a94357cfb38878ae89100` (image pin only; the dropped indexes come back only with a rebuild, see below) |

`gh attestation verify oci://ghcr.io/groovemap-music/database-schema@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.16.1` peels to and the
version label equals the tag.

**What changes.** Schema-init drops eight more indexes that nothing reads, 2.35 GB (2.19 GiB) on lux
(gm-database-schema-ntr5):

- The free-text key lookups `graph.credited_to_company_id_hash`, `graph.person_name_trgm`, `graph.person_name_hash`
  and `graph.company_company_id_hash` (2.12 GB). They were built for a PostgreSQL read of person and company that
  went away with catalog-api's PostgreSQL graph backend in October 2026. `graph.same_as_person_name_hash` stays: the
  embedding pipeline joins on it (30.9M scans).
- The search filter indexes `idx_releases_year`, `idx_masters_year`, `idx_releases_genres` and
  `idx_releases_media_families` (232 MB). catalog-api's search filters run on `public.release_search` and
  `public.master_search` after the title match, so no query reaches them (gm-catalog-api-q6fy).

Lux showed 0 lifetime scans for seven of the eight and 2 for `idx_releases_year` (statistics never reset). The free-text
key migration now restores `NOT NULL` on `graph.person.name`, `graph.company.company_id` and
`graph.credited_to.company_id` without building a lookup; on lux all three already have it. The persistence contract's
`graph_schema.free_text_keys` records `lookup: null` for those relations and a new `not_null_restored` field, which no
consumer reads. Rollback of a drop is the original `CREATE INDEX` (in database-schema
`tests/integration/test_unread_index_drops.py`), `CONCURRENTLY` on a live database.

**Paired floor.** None added: no image reads the dropped indexes. The day-rollup floor test now names the reviewed
schema version instead of a fixed `0.16.0`.

**On lux.** Stop the two loaders, run `schema-init`, then start them again, the same sequence as earlier schema
promotions. There's no manual SQL.

**Supersedes** `database-schema:v0.16.0`.

### Promotion of catalog-api v0.16.0 (2026-11-15)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.16.0` | `sha256:deaef3c8bf6d4ca44bb6843b4e3b0cc66de0914e7bdc27376886325a00b0b140` | `cdeb88bec4753fc1bb17081edc958fbd4d921a6f` | `v0.15.3` — `sha256:1f92cc7c49691326b7d2cfbd086b58b07f5a0c9ce0f775e879335f3b150d6b1b` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.16.0` peels to, the
version label equals the tag, and the image runs as user `1000:1000`.

**What changes.** The expensive graph routes are rate-limited, and path and live-trends work is bounded
(gm-catalog-api-8fou, the last open item of the 2026-11-04 Cypher audit).
- Every route gets a default limit of 300/minute. `/api/explore`, `/api/expand`, `/api/trends` and `/api/path` get
  30, 60, 10 and 6 per minute, keyed by the signed-in user when there is one, otherwise by client IP.
- `/api/path` stops at 10 s (it allowed 120 s) and depth 8, and refuses a search between two endpoints that both
  have more than 500,000 edges.
- `/api/trends` reads the stored per-year series. Its live fallback has an 8 s budget and runs one traversal at a
  time.
- All of these are environment-configurable (catalog-api `docs/configuration.md`), and the defaults need no `.env`
  change.
- The persistence contract copy matches database-schema v0.16.0, and OpenTelemetry moves to 1.45.2.

**Paired floor.** None is added. The database-schema `0.16.0` → catalog-api `0.15.2` floor is met.
`check-images.py` records `RELEASED_IMAGE_VERSIONS` as `0.16.0`.

**On lux** recreate `api` after the database-schema v0.16.0 `schema-init`.

**Deployed on lux 2026-11-16 01:17Z** at deployment `f599218`, together with database-schema v0.16.0. `env-init`
refreshed `DATABASE_SCHEMA_IMAGE` and `CATALOG_API_IMAGE` (backup `.env.20261116T011715798486Z.bak`). The two loaders
were stopped (both idle, every extraction latch refreshed), `schema-init` exited 0, and the loaders were started again
(healthy; `brainztableinator` still reports `Reload mode seen`). Then `api` was recreated, and it is healthy. All 16
retired indexes and `identity_ledger_work_summary_day` are gone, and the database shrank from 277 GB to 261 GB
(297,272,907,455 to 280,212,330,175 bytes). `/api/trends` for Rock answers in 0.10 s from the stored series (17.5 s in
the audit), and `/api/explore` and `/api/trends` return `X-RateLimit-Limit` 30 and 10.

**Supersedes** `catalog-api:v0.15.3`.

### Promotion of database-schema v0.16.0 (2026-11-15)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.16.0` | `sha256:3e3bf08be4e8344130c070a452d5edd951ecaa53497a94357cfb38878ae89100` | `83296964752abbfd2cfe6230863ccf0bf356f1af` | `v0.15.1` — `sha256:9a6f38e485ef1120524e90c936da15d166188762e059473b79b39bc006ca788a` (image pin only; a rollback re-creates the dropped table empty, see below) |

`gh attestation verify oci://ghcr.io/groovemap-music/database-schema@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.16.0` peels to, the
version label equals the tag, and the image runs as user `1000:1000`.

**What changes.**

- Schema-init drops 16 indexes nothing reads, freeing 14.6 GiB on lux (gm-database-schema-zd7u). Each had zero
  scans on lux and no reader in any consumer repository, rarely-run paths included. The evidence, and the 68
  never-scanned indexes kept with a reason for each, are in database-schema
  `docs/audits/2026-11-14-unread-index-drops.md`. Each drop is `DROP INDEX IF EXISTS` under schema-init's
  `lock_timeout`.
- Schema-init drops `public.identity_ledger_work_summary_day` (796 MB on lux), and a full ledger rebuild gets about
  50 s shorter (gm-database-schema-ahg8). catalog-api stopped reading it in v0.15.2; lux runs v0.15.3.
- OpenTelemetry moves to 1.45.2 / 0.66b2 (`traceparent` parsing denial of service).

**Paired floor.** Added: `DATABASE_SCHEMA_IMAGE` `0.16.0` needs `CATALOG_API_IMAGE` `0.15.2`. A catalog-api older
than that reads the dropped table for a works-list window of full days. The too-new schema used in the floor
self-check tests moves to `0.17.0`.

**On lux.** Stop the two loaders, run `schema-init`, then start them again, the same sequence as earlier schema
promotions. There's no manual SQL.

**Supersedes** `database-schema:v0.15.1`.

### Promotion of analytics-engine v0.10.0 (2026-11-12)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `analytics-engine:v0.10.0` | `sha256:11e2d7810f74bd4dbab33ba126b7f77f930064600c9aad14dc62349a3d6d9fa9` | `00e3c06e702d5847310f356ebf64aa7492bc41a4` | `v0.9.0` — `sha256:43e98416b62c93fb9d26f778d5f9b000ae8a61ec679e1c8e3ee0a5b57dc08cf0` |

`gh attestation verify oci://ghcr.io/groovemap-music/analytics-engine@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0. On `linux/amd64` the revision label is the commit `v0.10.0` peels to, the version
label equals the tag, the image runs as user `1000:1000`, and the entrypoint is still `/app/.venv/bin/analytics-engine`.
Running the published image with `similar-artists --help` prints the job's usage, and with an unknown subcommand it
exits 2.

**What changes.** The image's `analytics-engine` entrypoint is now a subcommand dispatcher (gm-analytics-engine-ej6s):
`similar-artists [args]` runs the nightly job, `embeddings` runs the monthly load, and no arguments still starts
`insights`, so the `insights` service is unchanged. Schedulers that can only set arguments now reach the jobs. Cronduit is
one of them: its `cmd` replaces only the image CMD and it has no entrypoint setting, so on `v0.9.0` the documented job
would have started the insights server and run until its timeout. The Cronduit example under "Scheduling the nightly run"
now uses the subcommand. The Compose `similar-artists` service keeps its `entrypoint` override, which works on both
versions, so an image rollback does not break `just similar-artists-run`.

**Paired floor.** None is added. The existing `ANALYTICS_ENGINE_IMAGE` `0.9.0` → `DATABASE_SCHEMA_IMAGE` `0.15.1` floor
covers `0.10.0`. `check-images.py` records `RELEASED_IMAGE_VERSIONS` as `0.10.0`.

**On lux** recreate `insights` (`docker compose up -d --no-deps insights`). No schema step. The Cronduit job on lux
(homelab-dfmy) takes this digest through homelab's `groovemap_ref` re-pin.

**Supersedes** `analytics-engine:v0.9.0`.

### Promotion of analytics-engine v0.9.0 and database-schema v0.15.1 (2026-11-11)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `analytics-engine:v0.9.0` | `sha256:43e98416b62c93fb9d26f778d5f9b000ae8a61ec679e1c8e3ee0a5b57dc08cf0` | `54c482b4cf1c8c46f6d1ee85efd00b6d6f9125bb` | `v0.8.0` — `sha256:68a51785cdaa973e754470b1be0d08219b8b4494fd8687f64c080c106aa80d0c` |
| `database-schema:v0.15.1` | `sha256:9a6f38e485ef1120524e90c936da15d166188762e059473b79b39bc006ca788a` | `c3a76c9971e7c781d028ba4b488e0073793e755d` | `v0.15.0` — `sha256:25725f652ec8da32bc952a6f2d8d36a48fe21423f4cc350f1d73c969aaee8e5e` (image pin only; never roll the schema back) |

`gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for both images. On `linux/amd64`, each revision label is the commit its tag peels
to, each version label equals the tag, and both images run as user `1000:1000`.

**What changes.**

- `analytics-engine` `v0.9.0` adds `analytics-engine-similar-artists` (gm-analytics-engine-dhit, -d6vm). It runs the
  exact similar-artist job for an existing embeddings `model_version`, bounded by a deadline, and resumes from
  checkpoints. It exits 0 when done or skipped, 75 when paused, and 1 or 2 when it fails. It skips the night while a
  Discogs or MusicBrainz extraction latch is open or the embeddings run holds its advisory lock. The embeddings pipeline
  now holds that lock (key `7419286113405217`) for its whole run, and its pool grows from 1 to 2 connections, within
  `embedding_pipeline_login`'s limit of 5 on lux. The `insights` API is unchanged.
- `database-schema` `v0.15.1` grants `embedding_pipeline` `SELECT` on `public.loader_extraction_latch`, and nothing
  more (gm-database-schema-37cl). It is applied by `schema-init` and needs no manual step.

**Paired floor.** Added: `ANALYTICS_ENGINE_IMAGE` `0.9.0` needs `DATABASE_SCHEMA_IMAGE` `0.15.1`. The nightly job's
load check reads the latch as `embedding_pipeline`. On `v0.15.0` that read is refused, so every night would end failed.
`check-images.py` records `RELEASED_IMAGE_VERSIONS` as `0.9.0` and `0.15.1`.

**Nothing schedules the new job yet.** That is gm-deployment-h0d4 and homelab-dfmy, using Cronduit. The job is not
enabled until gm-analytics-engine-js2v has passed against `v0.15.1`. That test runs the job's full path as the
restricted `embedding_pipeline` login on PostgreSQL with pgvector.

**On lux** run `schema-init` first, then recreate `insights`. After `schema-init`,
`has_table_privilege('embedding_pipeline', 'public.loader_extraction_latch', 'SELECT')` is true.

**Supersedes** `analytics-engine:v0.8.0` and `database-schema:v0.15.0`.

### Lux: MusicBrainz SQL loader switched to seen mode (2026-11-11)

`brainztableinator` on lux now runs with `RELOAD_MODE=seen` (gm-deployment-ayza). That follows the rule in
[Loader seen-list modes](configuration.md#loader-seen-list-modes): a matching shadow reload of this loader, and the
operator's approval for it (2026-11-10: switch each loader only after its own shadow comparison matches). The Discogs
loader (`tableinator`, `SEEN_LIST_MODE`) stays in shadow mode until its own shadow reload has matched.

**Evidence.** It comes from the reload of MusicBrainz dump `20261107-001001` (13,928,765 records, all MusicBrainz
queues drained, 0 DLQ messages). The loader logged the shadow comparison at 2026-11-11 03:52 UTC, with boundary
2026-11-10T18:56:30Z:

| Seen list | `matches` | `intact` | touch purge = seen purge | `refreshed_not_seen` | `seen_not_refreshed` | List opened |
| --- | --- | --- | --- | --- | --- | --- |
| `loader_seen.musicbrainz_relationships` | true | true | 2,585 | 0 | 0 | 2026-11-09T21:06:11Z |
| `loader_seen.musicbrainz_external_links` | true | true | 950 | 0 | 0 | 2026-11-09T21:06:12Z |

Both lists were opened before the reload began, so neither comparison comes from a reload the loader joined part-way.
These two lists are the loader's whole seen-list scope: there is one per child table, and the touch and seen purges
never cover entity tables. Delete-reconciliation then removed exactly 2,585 + 950 = 3,535 rows.

**Change.** The change was made at deployment `ae584ec`, with the musicbrainz-sql-loader image
`sha256:aadae1176b8137ad638cb9e5fc97a99919b46df5c6bfe5c9112fe7904bf08bd1` and no MusicBrainz reload running. In
`<install-dir>/.env`, `RELOAD_MODE` was unset beforehand, so the loader ran in its default, shadow. Two lines were
appended:

```text
# gm-deployment-ayza 2026-11-11: MusicBrainz loader seen mode after a matching shadow reload (20261107-001001)
RELOAD_MODE=seen
```

Both loaders were then recreated, with `docker compose up -d --no-deps brainztableinator tableinator`. This was
also the first lux recreate since gm-deployment-mp8j, which passes the seen-list variables through compose, so
`tableinator`'s rendered environment changed as well. Both containers started at 2026-11-11T04:29:03Z and became healthy.
`brainztableinator`'s environment carries `RELOAD_MODE=seen`, and its startup log reports `🧭 Reload mode seen`
(`reload_mode: seen`). `tableinator` carries `SEEN_LIST_MODE=shadow` and `SEEN_MIN_FRACTION=0.95`, and its startup log
reports `mode: shadow`. Homelab carries the same value in `groovemap_host_env` (homelab
`5224c884`), so the next Ansible apply keeps it.

**Rollback.** Set `RELOAD_MODE=touch`, or delete the two lines above to fall back to the default, shadow. Change
homelab's `groovemap_host_env` the same way, or the next apply puts `seen` back. Then recreate only
`brainztableinator`, with `docker compose up -d --no-deps brainztableinator`. The musicbrainz-sql-loader configuration guide says which reload must come before the first purge after
switching back.

**Verified on the next MusicBrainz reload (2026-11-14).** Dump `20261111-001001` was the first reload in seen mode.
Its extraction latch was refreshed at 2026-11-14 12:15:31Z, and `🧹 MusicBrainz delete-reconciliation complete` logged
`reload_mode: seen` with boundary 2026-11-14T04:47:24Z. Both seen lists were opened at 2026-11-11T03:41:42Z, before
the reload began, and both reported `intact: true`. The purge ran from the seen lists, and its accounting closes:

| Table | Rows | Seen keys | Purged (not seen) | Seen keys + purged |
| --- | --- | --- | --- | --- |
| `musicbrainz.relationships` | 30,158,452 | 30,152,366 | 6,086 | 30,158,452 |
| `musicbrainz.external_links` | 15,427,554 | 15,426,309 | 1,245 | 15,427,554 |

Cumulative `n_tup_del` agrees: `external_links` shows 2,195 deletes, which is this purge's 1,245 plus the shadow
reload's 950.

Unchanged rows are no longer rewritten. The shadow reload touched every row and ended with autovacuum on both tables
(2026-11-11 03:37Z). The seen reload processed all 30.2M relationship and 15.4M external-link records, but neither
table has been autovacuumed since. Read 2026-11-14 23:5xZ, before any autovacuum, the dead tuples left by the whole
seen reload are:
- `relationships`: 10,272 (0.03% of 30.4M live), including its 6,086 purged rows;
- `external_links`: 30,323 (0.2% of 15.4M live).

No per-reload snapshot exists for the shadow reload. Touch mode rewrites every row it sees, so it leaves about
one dead tuple per row. Cumulative `n_tup_upd` on `relationships` is 37.3M, consistent with one full 30M-row touch
pass plus ordinary updates, and that reload ended in autovacuum. WAL volume for this reload alone can't be
isolated after the fact. `pg_stat_wal` is cumulative for the whole shared server (since 2026-04-27, 24.2 TB at this
reading), and VictoriaMetrics has no per-table or WAL series from postgres-exporter. The dead-tuple counts are the
direct measure. gm-deployment-ayza's acceptance is complete.

### Promotion of graph-explorer v0.8.1 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `graph-explorer:v0.8.1` | `sha256:f73ad3fa6493dd8dc9244195a6ab59f3498189dd948e1c4dcedccf52876217b4` | `b1d91ea59df123b67d1df76225c8e65880711dd6` | `v0.8.0` — `sha256:a260a020daff484d817700b8cf3b87ab47768ef1b8427b3b6452872cc12ac63e` |

`gh attestation verify oci://ghcr.io/groovemap-music/graph-explorer@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. The revision label is the commit `v0.8.1` peels to, the version
label is `v0.8.1`, and the image user is `1000:1000`.

**What changes.** The accent colours come from design's promoted brand tokens (design 46763e4, gm-graph-explorer-stsq)
instead of hand-copied hex values. The brass and oxblood 700 shades are unchanged; the 900 tints differ slightly but
nothing renders them, so there is no visible change. On lux: an `explore`-only recreate.

**Supersedes** `graph-explorer:v0.8.0`.

### Promotion of catalog-api v0.15.3 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.15.3` | `sha256:1f92cc7c49691326b7d2cfbd086b58b07f5a0c9ce0f775e879335f3b150d6b1b` | `b01c5e670b60cad396a2a829905b47f05e54baa4` | `v0.15.2` — `sha256:890d69cf7e417622be335aafaa181e621260eee17e96d59598773b917ed4ece7` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.15.3` peels to,
the version label is `v0.15.3`, and the image user is `1000:1000`.

**What changes.** The database-latency histograms get seconds-scale buckets (0.1 ms to 60 s): catalog-api's own
`db.client.operation.duration` for Valkey and Neo4j (gm-catalog-api-b13y), and, through the python-libraries pin move
f0964cc -> c440b6f (gm-catalog-api-0feh, gm-python-libraries-ggkm), the runtime's PostgreSQL
`db.client.operation.duration`, `db.client.connection.wait_time` and `messaging.client.operation.duration`. The bucket fix
is the only runtime change. Quantiles on `consumers.json` and `neo4j.json` change scale at the deploy. On lux: an
`api`-only recreate, after database-schema v0.15.0 and its ledger refresh.

**Supersedes** `catalog-api:v0.15.2`.

### Promotion of database-schema v0.15.0 and catalog-api v0.15.2 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.15.0` | `sha256:25725f652ec8da32bc952a6f2d8d36a48fe21423f4cc350f1d73c969aaee8e5e` | `974c0b718c85e52aae72af099ba9a507c63ed168` | `v0.14.0` — `sha256:5fecc4c16d5556f4cd614504128a13e412b314721b30766464402b334b32c5ce` |
| `catalog-api:v0.15.2` | `sha256:890d69cf7e417622be335aafaa181e621260eee17e96d59598773b917ed4ece7` | `c027ced524d6fb1ca153f10a75db8ee37eb16ee4` | `v0.15.1` — `sha256:36099ce23c11f151edbe4a3493f0ad21a4cab8e92895d1507b459ac56a8bfd2c` |

`gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0 for both. On `linux/amd64`, each revision label is the commit its tag
peels to, each version label is the tag, and each image user is `1000:1000`.

**What changes.** database-schema adds `identity_ledger_work_events` (gm-database-schema-xq8r), a work-level event
table with each work's previous and next event instant, so catalog-api's windowed Identity Ledger works list counts and
pages a `[since, until)` window from one index (gm-catalog-api-l7ek.3). On lux the one-month window took 4.6 s (raw) to
8.1 s (per-day rollup) against the 2 s budget once a window does not hold every event. catalog-api v0.15.2 reads the new
table once it holds rows and falls back to the raw aggregation until then, so it is safe on v0.14.0.

**On lux, outside a load window:** stop the loaders and run schema-init (it creates the table empty and requests one
ledger rebuild). Then, as the schema owner and outside a transaction, `SELECT identity_ledger_refresh();` (a full rebuild,
about 6 minutes plus an estimated 30 to 55 s for the new table) and `SELECT * FROM identity_ledger_verify();`, which
must return `0, 0, 0` for every relation. The table takes about 1.1 GB. Restart the loaders, then an `api`-only recreate.
Measure the 2026-11 window with catalog-api's `scripts/ledger_scale.py` and record it on gm-catalog-api-l7ek.3.

**Supersedes** `database-schema:v0.14.0` and `catalog-api:v0.15.1`.

### Promotion of catalog-api v0.15.1 and analytics-engine v0.8.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.15.1` | `sha256:36099ce23c11f151edbe4a3493f0ad21a4cab8e92895d1507b459ac56a8bfd2c` | `ab3b189dfac957304afabf8c180acf75bf29727c` | `v0.15.0` — `sha256:94df897773275125fb006372a7a111bbe3bc391f55846277925c39cb030858c2` |
| `analytics-engine:v0.8.0` | `sha256:68a51785cdaa973e754470b1be0d08219b8b4494fd8687f64c080c106aa80d0c` | `54dc115c576a2d99ee59150ea656da4d19b032e2` | `v0.7.0` — `sha256:eb6eecf916c876ea22bbfb0c669a780e702941b24c55dfacdea4a1f48968bd4f` |

`gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0 for both. On `linux/amd64`, each revision label is the commit its tag
peels to, each version label is the tag, and each image user is `1000:1000`.

**What changes.** catalog-api: the first search after a restart or a quiet spell no longer waits for new pool
connections or behind the startup prewarm (gm-catalog-api-0n70). The pool opens 6 connections before `/health` is
healthy, search statements run with `jit=off`, and the prewarm yields to user searches. Expect about 4 more idle
`groovemap` connections on the shared PostgreSQL (71 of 300 in use before). analytics-engine: the embeddings job's
memory estimate models the whole run, pinned to the 15.8 GiB lux measurement, and the edge stream no longer fragments
the heap (gm-analytics-engine-y01w). It also ships `python -m insights.similar_artists_sizing`, a read-only sizing pass
(gm-analytics-engine-3am). `ENABLE_SIMILAR_ARTISTS` stays off. On lux: an `api`-only recreate, and an `insights`-only
recreate outside a MusicBrainz load window. `embeddings` is a one-shot and picks the image up on its next run.

**Supersedes** `catalog-api:v0.15.0` and `analytics-engine:v0.7.0`.

### Lux recreate of the Dependabot #55 data-tier pins (2026-11-10)

Dependabot #55 moved the third-party data-tier pins on main. They reach lux only when those services are recreated, which
was done on its own at deployment `ebe60cd`, with every extractor waiting for its next check, every RabbitMQ queue at 0
messages and no Neo4j transaction running.

| Service | Before | After |
| --- | --- | --- |
| `neo4j` | `2026.10.0-community` | `2026.10.1-community` |
| `rabbitmq` | `4-management@sha256:c200fd49…` | `4-management@sha256:af6f50d3…` |
| `valkey` | `9.1.2-alpine` | `9.1.3-alpine` |
| `valkey-exporter` | `v1.95.0` | `v1.97.0` |
| `otel-collector` | `0.163.2` | `0.164.0` (multi-arch index, not the `-386` tag) |

Each was pulled, then `docker compose up -d --no-deps <service>`. Neo4j was healthy about 20 s after the recreate. After
it: all 16 work queues had their consumers back (the 16 without consumers are the `.dlq` queues), the `catalog-dlq-cap`
policy was intact, and the api answered healthy. The #55 pins for Grafana, VictoriaMetrics, VictoriaTraces, cAdvisor and
node-exporter do not apply on lux: its `docker-compose.override.yml` scales GrooveMap's copies to `replicas: 0`, and
GrooveMap uses the homelab stack's instances (`homelab-victoria-metrics`, `homelab-victoria-traces`, `homelab-grafana`,
`homelab-cadvisor`, `homelab-node-exporter`), whose versions homelab owns. After the recreate, GrooveMap's
`otel-collector` was still writing to `homelab-victoria-metrics` (RabbitMQ series from the last 2 minutes present).

The first search after the Valkey recreate took 2,679 ms (all-types `love`); the same search with a fresh cache key a
minute later took 546 ms, and uncached master searches took 12-51 ms. That first-request cost is gm-catalog-api-0n70.

### Promotion of graph-explorer v0.8.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `graph-explorer:v0.8.0` | `sha256:a260a020daff484d817700b8cf3b87ab47768ef1b8427b3b6452872cc12ac63e` | `3fd8df6dd43dc7c18c2f59c91f08e08cf9f5ce2d` | `v0.7.0` — `sha256:a118adab9bd139259d99726d8542c4c7cba12f89ff232e6ce29be03f3a84a54b` |

`gh attestation verify oci://ghcr.io/groovemap-music/graph-explorer@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.8.0` peels to,
the version label is `v0.8.0`, and the image user is `1000:1000`.

**What changes.** Path finding sends `from_id` and `to_id` for label ends, which catalog-api v0.14.2 and later serve
(gm-graph-explorer-zl42). Leaving a path field cancels its pending suggestion request, so a stale list can no longer
cover Connect on tablet layouts. On lux: an `explore`-only recreate.

**Supersedes** `graph-explorer:v0.7.0`.

### Promotion of catalog-api v0.15.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.15.0` | `sha256:94df897773275125fb006372a7a111bbe3bc391f55846277925c39cb030858c2` | `e276256bf9b693ebbb8c4209e6a1ac40c4b693fd` | `v0.14.2` — `sha256:fc5d468235504769827809e6c5a42d01d102f20be8685ff6e15d9ee8debc81eb` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.15.0` peels to,
the version label is `v0.15.0`, and the image user is `1000:1000`.

**What changes.** The NLQ `find_path` tool takes `from_label_id` and `to_label_id` (gm-catalog-api-p4hv). The
python-libraries runtime and agent-tools pin moves from 5f35c03 to f0964cc, which is runtime-identical to 89811f4, the
runtime discogs-sql-loader v0.6.0 runs on lux. catalog-api now gets the PostgreSQL pool checkout-probe TTL (30 s), idle
close (300 s), max lifetime (1800 s), TCP keepalives, Neo4j busy-pool probe handling and the pool metrics. On lux: an
`api`-only recreate, deployed on its own. Watch the `groovemap` connection count, which was 14 idle before the deploy.

**Supersedes** `catalog-api:v0.14.2`.

### Promotion of graph-explorer v0.7.0 and catalog-api v0.14.2 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `graph-explorer:v0.7.0` | `sha256:a118adab9bd139259d99726d8542c4c7cba12f89ff232e6ce29be03f3a84a54b` | `0f449b41aee93a4d555694719a52b2a224dcb5d1` | `v0.6.0` — `sha256:dc984b2f3ba637429dd3e0b94979f960c35978183672cc21ab3da150e24fdad0` |
| `catalog-api:v0.14.2` | `sha256:fc5d468235504769827809e6c5a42d01d102f20be8685ff6e15d9ee8debc81eb` | `feb10735f1299fd04c7ab7f5cb26953d3c9f41fc` | `v0.14.1` — `sha256:b6d9c4a5bc3d28bfab34db2ce91a53628fabb9a40ae849bef601b6974c6e7808` |

For both images, `gh attestation verify oci://ghcr.io/groovemap-music/<repository>@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, each image's revision label is the commit its tag peels to, its version label
is its tag, and its image user is `1000:1000`.

**What changes.** Label explore, expand, the label counts and path match labels by id, so labels that share a name no
longer merge. `/api/explore` and `/api/expand` take `id=` for type=label, and `/api/path` takes `from_id` and `to_id`.
An ambiguous bare name returns 409 plus candidates. Explore cache keys are namespaced by id vs name, so the explore
cache starts cold once (gm-catalog-api-ntnw, gm-catalog-api-jjuh). graph-explorer sends the label id with the name on
explore, expand and path, and lets the user pick when a name is ambiguous (gm-graph-explorer-vag6). On lux: recreate
`explore` first, then `api`.

**Supersedes** `graph-explorer:v0.6.0` and `catalog-api:v0.14.1`.

### Promotion of graph-explorer v0.6.0 and catalog-api v0.14.1 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `graph-explorer:v0.6.0` | `sha256:dc984b2f3ba637429dd3e0b94979f960c35978183672cc21ab3da150e24fdad0` | `10b6588459711c45ed0bbaa14d4f9059c424ed9e` | `v0.5.0` — `sha256:e2166123f8e13092e0da8a0bc640845ff7364a4faee42055d37676f74359644d` |
| `catalog-api:v0.14.1` | `sha256:b6d9c4a5bc3d28bfab34db2ce91a53628fabb9a40ae849bef601b6974c6e7808` | `a822da6f576b80961df59c20ef83ad3625016b3a` | `v0.14.0` — `sha256:5268511037c8a7a618a54c41b77e23b96feb597d984afaf149174efddff74cf9` |

For both images, `gh attestation verify oci://ghcr.io/groovemap-music/<repository>@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, each image's revision label is the commit its tag peels to, its version label
is its tag, and its image user is `1000:1000`.

**What changes.** Label trends match the label by id, so labels that share a name no longer merge (gm-catalog-api-1whr).
An ambiguous bare name returns 409 plus candidates, and trends cache keys are namespaced by id vs name, so the trends
cache starts cold once. graph-explorer sends the label's id with its name and lists the candidates on a 409
(gm-graph-explorer-toyc). On lux: recreate `explore` first, then `api`, so no window shows a blank trends chart for the
4 labels (2 names) that share a name.

**Supersedes** `graph-explorer:v0.5.0` and `catalog-api:v0.14.0`.

### Promotion of graph-explorer v0.5.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `graph-explorer:v0.5.0` | `sha256:e2166123f8e13092e0da8a0bc640845ff7364a4faee42055d37676f74359644d` | `182330ee9ea9864312c5347a2705333c58f53bcb` | `v0.4.0` — `sha256:1cfa53419e888e871e365a0f8f0d827c1a2963a6375cd63d57a92734e4e52ac6` |

`gh attestation verify oci://ghcr.io/groovemap-music/graph-explorer@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.5.0` peels to,
the version label is `v0.5.0`, and the image user is `1000:1000`.

**What changes.** A label's detail panel shows its full-catalog longevity rank as "#N of M", from catalog-api v0.14.0's
`longevity_rank` and `longevity_rank_of` (gm-graph-explorer-ugpg, the last part of gm-graph-explorer-i51p). Placeholder
labels show no rank. When the API returns no rank, the panel falls back to the top-50 lookup, so no paired floor is
needed. On lux: an `explore`-only recreate.

**Supersedes** `graph-explorer:v0.4.0`.

### Promotion of catalog-api v0.14.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.14.0` | `sha256:5268511037c8a7a618a54c41b77e23b96feb597d984afaf149174efddff74cf9` | `a378a885969bb8df6a96bd919be57bb767af70a7` | `v0.13.0` — `sha256:53d3b686b4bf89dab16e74f797d5cc6daf71dd8e29369844c5514d58c14afe36` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.14.0` peels to,
the version label is `v0.14.0`, and the image user is `1000:1000`.

**What changes.** Label details return `longevity_rank` and `longevity_rank_of`, read from discogs-graph-enricher
v0.9.0's stored rank in the existing stored-stats query (gm-catalog-api-gkcu, part of gm-graph-explorer-i51p). They
are null until the newest ExtractionCompletion is maintained with `stats_version >= 4`. No live fallback. On lux: an
`api`-only recreate. Lux's enricher stamped stats_version 4 on 2026-11-10: 929,239 labels ranked, and ranks 1-50 equal
both catalog-api's live label-longevity statement and the stored insights snapshot.

**Supersedes** `catalog-api:v0.13.0`.

### Promotion of discogs-graph-enricher v0.9.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `discogs-graph-enricher:v0.9.0` | `sha256:911f549dc4b39c8ca55388be8efcd4f813122fb7c7fcdada026339e0dbd35f3d` | `538bde9c30f2dadebb6d838ecff853e3555447ff` | `v0.8.0` — `sha256:f74eeda853eb0e54c74fa86a20ffb5a0469baee1bd6bc7b06e4e52b917362cf3` |

`gh attestation verify oci://ghcr.io/groovemap-music/discogs-graph-enricher@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, the revision label is the commit `v0.9.0` peels to,
the version label is `v0.9.0`, and the image user is `1000:1000`.

**What changes.** After the label_stats pages, a rank phase stores each real label's place in catalog-api's
label-longevity order as `l.longevity_rank`. It stores the ranked count M once, on the dump's ExtractionCompletion
node, as `label_longevity_rank_of` (gm-discogs-graph-enricher-wo8n, part of gm-graph-explorer-i51p). STATS_VERSION goes
to 4, so the first start runs one full stats sweep plus the rank phase. The rank read holds about 420 MB of Neo4j
transaction memory (lux's cap is 3g in total) and must finish inside the 600 s transaction timeout. catalog-api serves
the rank once gm-catalog-api-gkcu ships. On lux: a `graphinator`-only recreate. No schema dependency.

**Supersedes** `discogs-graph-enricher:v0.8.0`.

### Promotion of database-schema v0.14.0 and musicbrainz-sql-loader v0.8.0 (2026-11-10)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.14.0` | `sha256:5fecc4c16d5556f4cd614504128a13e412b314721b30766464402b334b32c5ce` | `66e8891b1a05b93502fda3063e1356f532ebb2b6` | `v0.13.0` — `sha256:f04f4e08f5fa7df3c5613333ce57f92f7ee306b127e26d6387c496b5a82d01af` |
| `musicbrainz-sql-loader:v0.8.0` | `sha256:aadae1176b8137ad638cb9e5fc97a99919b46df5c6bfe5c9112fe7904bf08bd1` | `57a9f7e304f8ff1fec55e282f2e2392171909a45` | `v0.7.0` — `sha256:16345121813c9b85d70d97f3ce28a2364299ff64e46c7accc4b6443424715212` |

For both images, `gh attestation verify oci://ghcr.io/groovemap-music/<repository>@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, each image's revision label is the commit its tag peels to, its version label
is its tag, and its image user is `1000:1000`.

**What changes.** The schema adds a transaction-scoped advisory lock to `graph.refresh_artist_member_of()` and
`graph.refresh_vertex_degree()`, so a second refresh owner queues instead of interleaving `TRUNCATE`s
(gm-database-schema-gqs2). Where `embedding_pipeline` exists, it grants that role `USAGE` on `public`. It also revokes
PUBLIC's `EXECUTE` on the SECURITY DEFINER routines the schema owner owns (gm-database-schema-lag5). On a database
where the revoke was already applied by hand, as on lux on 2026-11-10, the sweep is a no-op. When a MusicBrainz
extraction completes, the loader now refreshes `artist_member_of` and `vertex_degree` (gm-musicbrainz-sql-loader-dikx).
It writes only the media edges that changed, and dead-letters a duplicate-medium record instead of requeuing it
(gm-musicbrainz-sql-loader-o0hb). The loader needs schema 0.14.0, and `PAIRED_IMAGE_FLOORS` enforces that. Seen mode
stays shadow. On lux: stop the loaders, run schema-init, then recreate `brainztableinator` and restart the other loaders.

**Supersedes** `database-schema:v0.13.0` and `musicbrainz-sql-loader:v0.7.0`.

### Promotion of operations-console v0.4.0 (2026-11-09)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `operations-console:v0.4.0` | `sha256:9d1601c44decb380434b21dbd2f1bb9dbb3b715396158754f669c4877b66f234` | `ebdf76a35ca41d7e888466230ad6fdfda54509fb` | `v0.3.1` — `sha256:07825a1c1c4ca622a3199364085b5821f2ebb69e004547dc4734de8216156816` |

`gh attestation verify oci://ghcr.io/groovemap-music/operations-console@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0; on `linux/amd64` the revision label is the commit `v0.4.0` peels to, the version
label is `v0.4.0`, and the image user is `1000:1000`.

**What changes.** A dead-letter Replay action beside Purge with exact partial-failure counts (gm-operations-console-7g18,
-se5t) and Identity Ledger alias evidence (gm-operations-console-bg46, operator-authorized for release 2026-11-09). Needs
catalog-api v0.13.0 (live). On lux: a `dashboard`-only recreate.

**Supersedes** `operations-console:v0.3.1`.

### Promotion of graph-explorer v0.4.0 (2026-11-09)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `graph-explorer:v0.4.0` | `sha256:1cfa53419e888e871e365a0f8f0d827c1a2963a6375cd63d57a92734e4e52ac6` | `c0d05dbf9f6696333ed49b5874d43ef7fea3e8a9` | `v0.3.3` — `sha256:885991da887c8f139b9ad5216c2e9b4a8cc95da9171e39b5e8d49ce56c8df2ce` |

`gh attestation verify oci://ghcr.io/groovemap-music/graph-explorer@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 (after the release run finished); on `linux/amd64` the revision label is the commit
`v0.4.0` peels to, the version label is `v0.4.0`, and the image user is `1000:1000`.

**What changes.** Label longevity on a label's detail panel and a longest-running-labels Trends timeline
(gm-graph-explorer-uhnz, -oehx, -yulr), and the Missing preview and physical-copy selection UI (gm-graph-explorer-qgzv,
operator-authorized for release 2026-11-09). Needs catalog-api v0.13.0 (live on lux). On lux: an `explore`-only recreate.

**Supersedes** `graph-explorer:v0.3.3`.

### Promotion of catalog-api v0.13.0 (2026-11-09)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `catalog-api:v0.13.0` | `sha256:53d3b686b4bf89dab16e74f797d5cc6daf71dd8e29369844c5514d58c14afe36` | `5584eb3e7e9b9b445f2afde5ffe64891ed825837` | `v0.11.4` — `sha256:6593499eeb761c45e0229e91ebfd1bf370587cdbc35f4b06ac3231479db1bb2a` |

`gh attestation verify oci://ghcr.io/groovemap-music/catalog-api@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0; on `linux/amd64` the revision label is the commit `v0.13.0` peels to, the version
label is `v0.13.0`, and the image user is `1000:1000`.

**What changes.** The first catalog-api release cut from main since v0.11.1 (main CI green on 5584eb3, including the
integration tier). It carries everything in v0.12.0, which is NOT promoted because it has the fresh-install label/trends
gate bug that v0.13.0 fixes (gm-catalog-api-adq2): the dead-letter replay route with structured failure counts
(gm-catalog-api-axbs, -3uvj) and label longevity on label details (gm-catalog-api-vflb). It adds the Missing preview and
copy listing routes (gm-catalog-api-t3e9/8t16) and the prototype cores (gm-catalog-api-ifqv), which the operator
authorized for release on 2026-11-09. graph-explorer v0.4.0 and operations-console v0.4.0 need it. No schema change: the
existing catalog-api 0.11.2 -> database-schema 0.12.0 floor still covers it. On lux: an `api`-only recreate.

**Supersedes** `catalog-api:v0.11.4`. `release/v0.11.x-search` is retired; releases come from main again.

### Promotion of postgres v18.6.1 (2026-11-09)

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `postgres:v18.6.1` | `sha256:7887f0365c4c36f007bd9238e69051483ed1617fc93f1e2b672b2cccdb10ae10` | `85de3a89fede6a4f9568f87607bde37b87783e37` | `v18.6.0` — `sha256:43fee8e4ebe980dfec290ec46aecfbc78368a2c95d1ba5d7b591e60025ac04e1` |

`gh attestation verify oci://ghcr.io/groovemap-music/postgres@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0; `org.opencontainers.image.revision` equals the commit `v18.6.1` peels to and
`org.opencontainers.image.version` is `v18.6.1`.

**What changes.** Only the base: postgres:18-alpine@sha256:123b17998ccaf47e53b502e8c6a1e79afd8f579c6f3eec83c563da026f957395
(Alpine 3.24.4, still PostgreSQL 18.6) instead of 77f58511 (Alpine 3.24.2); pgvector v0.8.7 is unchanged. The collation
proof on groovemap-music/postgres PR #1 built indexes under the previous base and read them under the new image: identical
ordering, amcheck clean, so an existing data directory needs no REINDEX. In this repository the pin feeds the dedicated
stack and store-check; lux's shared PostgreSQL is pinned in homelab.

**Supersedes** `postgres:v18.6.0`.

### Promotion of postgres v18.6.0 (2026-11-09)

One new image, `ghcr.io/groovemap-music/postgres:v18.6.0` (gm-deployment-p9ql): the official
`postgres:18-alpine` (PostgreSQL 18.6, Alpine 3.24,
`sha256:77f585114c32fbca283dc835b0596f4e52b51b4c6662d7810b2f4084f60a1873`, the digest this stack pinned
before) plus pgvector v0.8.7 (`f37c13f68b57d2c3472b2214fbcff699d6d34876`). It is published from
[groovemap-music/postgres](https://github.com/groovemap-music/postgres). The image name has to match its
repository's name, and this repository publishes nothing. The same image is meant for the shared server
on lux. Nothing is deployed by this record.

| Image | Reviewed digest | Source revision | Rollback |
| --- | --- | --- | --- |
| `postgres:v18.6.0` | `sha256:43fee8e4ebe980dfec290ec46aecfbc78368a2c95d1ba5d7b591e60025ac04e1` | `27b1c26bc608d1cefe9ae0907465cb45d306651a` | `postgres:18-alpine@sha256:77f585114c32fbca283dc835b0596f4e52b51b4c6662d7810b2f4084f60a1873` |

`gh attestation verify oci://ghcr.io/groovemap-music/postgres@sha256:43fee8e4…04e1 --repo
groovemap-music/postgres --signer-repo groovemap-music/automation --source-ref refs/tags/v18.6.0` exited 0 (1 SLSA
provenance attestation, signed by automation's `reusable-release.yml@833cb464`). The digest is the index the tag
resolves to; on `linux/amd64` (manifest `sha256:eabda681…b7f4`), `org.opencontainers.image.revision` equals
`27b1c26bc608d1cefe9ae0907465cb45d306651a`, the commit the annotated tag `v18.6.0` peels to, and
`org.opencontainers.image.version` is `v18.6.0`. Like the base, it sets no image user: `docker-entrypoint.sh`
drops to `postgres` (UID 70). It is published for `linux/amd64` only, where the base was multi-platform.

**Collation is unchanged.** The image keeps the base's musl. In the repository's `just collation-proof`,
a cluster initialised under the old image (libc provider, `en_US.UTF-8`, as this stack and lux are) gets
50,000 mixed-script strings and btree indexes on `t` and `lower(t)`. The same data directory, opened
with the new image, gives identical sort, `lower()` and index-scan order hashes. `amcheck`'s
`bt_index_parent_check(heapallindexed, rootdescend)` is clean on every index. Debian's glibc
`postgres:18`, loaded with the same rows, orders them differently, which shows the probe can detect a
collation change. So switching an existing `postgres:18-alpine` data directory to this image needs no
`REINDEX`, and the rollback is the image change in reverse.

**What it adds.** `vector` 0.8.7 is available, so schema-init creates `public.artist_embeddings` and the
`embedding_pipeline` role (ADR 0013), and database-schema's pgvector integration scenarios run instead
of skipping. `pg_stat_statements` ships with PostgreSQL. `docker-compose.prod.yml` also sets
`pg_stat_statements.track_utility=off`, so `ALTER ROLE ... PASSWORD` is never stored in plaintext.

**Operator steps (dedicated stack).**
1. Run `just env-init`. It adds `POSTGRES_IMAGE` to `.env`, and Compose refuses to start without it.
2. Recreate only PostgreSQL in a quiet window: `up -d --no-deps postgres`. The new image and
   `track_utility=off` both take effect on restart.
3. Run `schema-init` as usual. It creates `vector` and the vector schema, and `pg_stat_statements`,
   because the stack connects as its superuser.
4. `pg_stat_statements` keeps its statistics across a clean restart, so statements stored while
   utility tracking was on survive it. Check with
   `SELECT count(*) FROM pg_stat_statements WHERE query ~* '\m(password|encrypted)\M';`.
   If the count is not zero, remove only those entries, which is a separate approval:
   `SELECT pg_stat_statements_reset(userid, dbid, queryid) FROM pg_stat_statements WHERE query ~* '\m(password|encrypted)\M';`.
   Then rotate the passwords they contained.

**The shared server (lux)** is homelab-xp95. Nothing in this repository changes lux. lux already has
`pg_stat_statements` 1.12 in `groovemap` with `track_utility` off (homelab-v3cq). The administrator pins
the same digest and restarts onto it, then a superuser creates `vector` in `groovemap`
([homelab.md](homelab.md#what-groovemap-needs-from-each-server)). GrooveMap's role gets no
`pg_read_all_stats`: it sees its own statements, and the grant would expose other tenants' query text.

`check-images.py` moves `postgres` from `THIRD_PARTY_REPOSITORIES` to the reviewed GrooveMap images
(`POSTGRES_IMAGE`) and records `RELEASED_IMAGE_VERSIONS["POSTGRES_IMAGE"]` as `18.6.0`. MAJOR.MINOR is
the PostgreSQL release; the last number is that repository's own revision. `store-check-postgres`, the
homelab smoke's stand-in server and `just smoke-infra` run the same reviewed image.

### Promotion of musicbrainz-ingestion v0.4.1 (2026-11-07)

One image: `musicbrainz-ingestion:v0.4.1`, the fix for the first-load download phase. v0.4.0
re-encoded each entity from the dump tarball with a single-threaded xz preset 6, about 3.5 MB/s, roughly
20 hours for `release` before the first record was parsed. v0.4.1 uses a multi-threaded xz encoder at
preset 1 (about 105 MB/s on the repository's measurement; the output is about 30% larger). The output
is still a standard `.jsonl.xz`, and files written by v0.4.0 are still accepted and skipped. Nothing here
has been run on lux by this repository.

`gh attestation verify oci://ghcr.io/groovemap-music/musicbrainz-ingestion@<digest> --owner groovemap-music
--signer-repo groovemap-music/automation` exited 0. On `linux/amd64`, `org.opencontainers.image.revision`
equals the commit `v0.4.1` points to, `org.opencontainers.image.version` is `v0.4.1`, and the image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `musicbrainz-ingestion:v0.4.1` | `sha256:b3f03785faa03b0d445b74a3ab31f82d842bc0e739500b2021ac515fcf6a712c` | `6b8734a923a1f63f1febd527d85b1784f67d5a39` | `v0.4.0` — `sha256:7809c365595421c742703095e6260f54d4b06309bd0b5f8cd9dcae66634ec9a0` |

**Superseded:** the `v0.4.0` pin in the 2026-11-07 release set below; it remains the rollback target.

**Tuning.** `MUSICBRAINZ_XZ_THREADS` sets the encoder thread count (default `min(cores, 6)`; zero or an
invalid value falls back to the default). Compose does not set it, so add it to the `extractor-musicbrainz`
environment only to change it. No other setting, volume or pair floor changes.

### Promotion of database-schema v0.9.0 (2026-11-07)

`database-schema:v0.9.0` resolved from its released tag on GHCR (the index digest). `gh attestation verify
oci://ghcr.io/groovemap-music/database-schema@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0. On `linux/amd64`, `org.opencontainers.image.revision` equals the commit
of tag `v0.9.0`, `org.opencontainers.image.version` equals the tag, and the image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.9.0` | `sha256:1076fef32c5b922b9228ab5b257e75143d5ee58d964b75a7c6f37dc9a539461b` | `37ae56b2be8eb398b674662f6a8938e6257af1c2` | `v0.8.0` — `sha256:43a7bb3299544a076786741b26d7491989c0977bf7d0f5c68522f506b77a6ef5` (image only; see below) |

**Supersedes** `database-schema:v0.8.0` in the 2026-11-07 record below; every other digest there stands.

**Breaking.** `v0.9.0` drops `musicbrainz.relationships_natural_key`, so the hash `relationships_key` is the only
conflict target. Only `musicbrainz-sql-loader` `v0.6.0` or later can write there: an older writer's upsert
fails with "there is no unique or exclusion constraint matching the ON CONFLICT specification". The drop is
guarded and instant on an empty table, so apply it before MusicBrainz is enabled. There is no schema rollback:
the rollback digest above is for the image pin only, and never runs `schema-init` again.

**Paired floors.** `PAIRED_IMAGE_FLOORS` now has two rows: `discogs-sql-loader` `0.5.0` with `database-schema`
`0.8.0` (unchanged), and `musicbrainz-sql-loader` `0.6.0` with `database-schema` `0.9.0`. The second closes the gap
the 2026-11-07 record names: `check-images` now refuses the MusicBrainz loader on an older schema.

### Promotion of the 2026-11-07 release set

Eleven images. Each digest is the index digest of the released tag on GHCR. `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for all eleven. On `linux/amd64`, `org.opencontainers.image.revision` equals the
commit the release tag points to in its repository, `org.opencontainers.image.version` equals the tag,
and every image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.8.0` | `sha256:43a7bb3299544a076786741b26d7491989c0977bf7d0f5c68522f506b77a6ef5` | `b24a01d8537ba7e26e0e812032a1e9f413d2caea` | `v0.7.0` — `sha256:da6e53bb865f3172161e07fcca34d8fecef587facdf566ae6efff378e9ebc771` |
| `catalog-api:v0.8.0` | `sha256:4b41ea68cafe2817d25f3d17946747d2f1729c6e1039fc4e6943f8e33f809653` | `18514b594a0460b5d1cef3813bc2c68af1b58fe2` | `v0.7.0` — `sha256:143d5dd329adfe42a2ba9fe8785df45430603e07aac807af0cc8471263ec927a` |
| `discogs-sql-loader:v0.5.0` | `sha256:5a77fbdeb44759e3547b52bad7b9193a3d7f36dbb41668b553fedb2a1bff5f17` | `f5d2cbfa5f699c76fe9262086f23ad24843f06f4` | `v0.4.5` — `sha256:dc74e541b444a943f0e155fc07dd779047ab74f892e9074478eee954e0fe434f` |
| `discogs-graph-enricher:v0.6.2` | `sha256:d13b496070b4deba6756d5f572f9b7c10bff9982257ef2739f99a6038e91b487` | `5390fbcec50e4eb1b9f2a6a2c817a1e9d288727c` | `v0.6.1` — `sha256:0e24f5dc94a6f5d58da35cfe351b877f137e6d928f0b485c4eb64ca22513c1ee` |
| `analytics-engine:v0.6.1` | `sha256:a88d82a0486840d9e89ac75cd91e263b642d6b1cb6a33357d7fe2f73e156caf1` | `c96e4e05bdf0d184a51ca5aa7ab45281805db975` | `v0.6.0` — `sha256:000a053102c52f377a9f6ff2edd492c205fbb1973d55fcad168ecc7abb81d031` |
| `graph-explorer:v0.3.3` | `sha256:885991da887c8f139b9ad5216c2e9b4a8cc95da9171e39b5e8d49ce56c8df2ce` | `007cb3d0cc22d128d0c8b86f8d7d4a49b20aa775` | `v0.3.2` — `sha256:da5b49f70a2d8fdd0c6254e6cf9de2b7c20da79ce90d8922a8349aff068a9fb8` |
| `operations-console:v0.3.1` | `sha256:07825a1c1c4ca622a3199364085b5821f2ebb69e004547dc4734de8216156816` | `c3cb805d9817bec714ff000a97bb9a907f125909` | `v0.3.0` — `sha256:1d9e480b0404434a48e394d7e062d3f54eff25ac48a6a8d45ba015833b11d691` |
| `discogs-ingestion:v0.4.1` | `sha256:aff3558504b8166ec8fb11a96b48eaee2754a57209b4b57a5f39603000dc74d9` | `941ae4ef6acf53a94a6c362742cf31711864c95b` | `v0.4.0` — `sha256:881d8f96842e17fa9dc3f2d43fab1a18abcee664e5bc2ec0374b45f09cceaa8d` |
| `musicbrainz-ingestion:v0.4.0` | `sha256:7809c365595421c742703095e6260f54d4b06309bd0b5f8cd9dcae66634ec9a0` | `0e03d994bc9bfce0ad58871099ee7f28dc9cc372` | `v0.3.0` — `sha256:7599975c51429dc5bbfa30a9e55a28bed6fd1afef8f3a9a5dfd7c0286d4da89a` |
| `musicbrainz-sql-loader:v0.6.0` | `sha256:022fa4d665ac46203cb31b5bf94dd6dc825a3cf69e70a497a1c3a9d0efa2d8d9` | `3a656c23a0b3d2f010cb64596a2608ca7026946c` | `v0.5.0` — `sha256:2de906859c354f5a69ffa3eca20febe51fa4eb043857c3b6b83287b67c63b809` |
| `musicbrainz-graph-enricher:v0.5.0` | `sha256:f382c6d1497fb598948876acb310ec355f98d99fbffe5820582e30df6d0c5329` | `410fa4e5d0617f656fa9ea353713720b8be6f7e4` | `v0.4.0` — `sha256:e9fb87302678e4d8b3f681f9db4a509f2ed0eba0fb2378a8da18f846fd979057` |

**Superseded:** every previous digest in this file for these eleven images. They remain as rollback
targets, except that the schema never rolls back (see the Lux section in the [rollout log](rollout-log.md#lux-upgrade-the-2026-11-07-release-set)).

**Paired floor.** `PAIRED_IMAGE_FLOORS` is now `discogs-sql-loader` `0.5.0` with `database-schema` `0.8.0`
(`gm-discogs-sql-loader-gna2`), so `check-images` refuses the loader against any older schema. The
paired row covers only the Discogs loader: `musicbrainz-sql-loader` `v0.6.0` also writes `purge_vetoed` and
needs the same schema, which the deploy order below honors, but `check-images` does not enforce it.
The other floors are unchanged and met (`EXTERNAL_STORE_FLOORS`, `CONSOLE_TARGETS_FLOOR`).

**Compatibility.**

- `analytics-engine` `v0.6.1` vendors internal-insights contract `1.7.0`; `catalog-api` `v0.8.0` serves
  `1.10.0`. The changes are additive (1.8.0 and 1.9.0 publish 300 s budgets for genre-trends and
  label-longevity, 1.10.0 adds `include_placeholders`) and every path is unchanged, so `1.7.0` keeps working. The
  engine's 900 s default read timeout is above those budgets. One behavior change reaches it: label-longevity now
  leaves placeholder labels such as Not On Label out by default, and the engine does not pass `include_placeholders`.
- `purge_vetoed` is a column on `loader_extraction_latch`, first in `database-schema` `v0.8.0`, written by
  `discogs-sql-loader` `v0.5.0` and `musicbrainz-sql-loader` `v0.6.0` (the schema's compatibility file lists both
  as writers). Both loaders need the schema first; against `v0.7.0` the Discogs loader declines the latch and
  reports degraded.
- `graph-explorer` `v0.3.3` renders a null `completeness_pct` as n/a. `database-schema` `v0.8.0` makes that column
  nullable, so `graph-explorer` goes live before the schema.

### Promotion of the reset release set (2026-11-05)

This promotes six images for the Lux reset (a fresh database, then the load): `database-schema`
`v0.7.0`, `catalog-api` `v0.7.0`, `discogs-sql-loader` `v0.4.5`, `discogs-graph-enricher` `v0.6.1`,
`analytics-engine` `v0.6.0` and `graph-explorer` `v0.3.2`. `operations-console` stays at `v0.3.0`.
Nothing here has been run on lux by this repository.

Each digest is the index digest of the released tag on GHCR. `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for all six. The `linux/amd64` image labels were read back:
`org.opencontainers.image.version`, `.revision` and `.source` match the release, each tag's commit
on GitHub equals the label revision, and each image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.7.0` | `sha256:da6e53bb865f3172161e07fcca34d8fecef587facdf566ae6efff378e9ebc771` | `7937373f328e21efd745fe51357600d564a2ae75` | `v0.6.3` — `sha256:4b4bd73446996751f703a65b8599b9cc2d5d3e76579bf2afd5cdd5524785b7a1` |
| `catalog-api:v0.7.0` | `sha256:143d5dd329adfe42a2ba9fe8785df45430603e07aac807af0cc8471263ec927a` | `9b5e60921db40320375586418c683cc5e9f80a85` | `v0.6.0` — `sha256:b41e01f57c7c3ac0f52fc26474145508b1755bb6275a08f0a2e41931a9c437d5` |
| `discogs-sql-loader:v0.4.5` | `sha256:dc74e541b444a943f0e155fc07dd779047ab74f892e9074478eee954e0fe434f` | `673ac13f29c3d005f60bcac2320ba7433c434e91` | `v0.4.4` — `sha256:ff45d7eaff9c5f506fcd30ce89bd1f1fffcc5b069651b559464b5dd3d6706278` |
| `discogs-graph-enricher:v0.6.1` | `sha256:0e24f5dc94a6f5d58da35cfe351b877f137e6d928f0b485c4eb64ca22513c1ee` | `1c3fd896f6b43ef39e035c47aeacc02d93e65109` | `v0.6.0` — `sha256:705a607de44ccfd8dc039059a05e18ca1b4cc77dc9c6e0caf44d2594caa5b0ab` |
| `analytics-engine:v0.6.0` | `sha256:000a053102c52f377a9f6ff2edd492c205fbb1973d55fcad168ecc7abb81d031` | `20bf802522ddbf086ecf7e3827c0ffd698856fd7` | `v0.5.0` — `sha256:bf1a3944a9f0b2d2a85f9470423ce0422e4433acb585ff3fd1b4e0763f116bfa` |
| `graph-explorer:v0.3.2` | `sha256:da5b49f70a2d8fdd0c6254e6cf9de2b7c20da79ce90d8922a8349aff068a9fb8` | `ca58621a54b8294140051c5289d9ab4765423861` | `v0.3.1` — `sha256:dc3c23e2adaeb8659fa97e92654775d65844a86076ee0a0b635246d5ca7b2c8a` |

**Superseded:** `database-schema` `v0.6.3`, `catalog-api` `v0.6.0`, `discogs-sql-loader` `v0.4.4`,
`discogs-graph-enricher` `v0.6.0`, `analytics-engine` `v0.5.0` and `graph-explorer` `v0.3.1`. Their
records below stay for history; the digests above are the only ones to use for a new deploy. The
older ones remain as rollback targets, with the caveat below for the schema.

**Capability floors.** Checked against every service in the set:

- `catalog-api` `v0.7.0` reads the Identity Ledger by relation name, so it runs on the `v0.6.x`
  materialized views and on the `v0.7.0` tables. Older `catalog-api` answers 503 on the ledger routes once
  the `v0.7.0` schema is applied, so it goes first or together with the schema (together on the fresh
  database).
- `analytics-engine` `v0.6.0` writes `label_ids` and `artist_ids` and needs `catalog-api` `v0.7.0`
  (contract `1.7.0`) and schema `v0.7.0`; before the schema is live every rarity run fails with
  `UndefinedColumn`. It goes last.
- `discogs-sql-loader` `v0.4.5` and `discogs-graph-enricher` `v0.6.1` strip padding from a credit name
  before it keys a Person. Release them together: stripping in one store splits the Person keys.
- `graph-explorer` `v0.3.2` pages every credit and needs `catalog-api` `v0.7.0`: an older API would
  show only the first 100 credits with no error.
- `operations-console` `v0.3.0` (`CONSOLE_TARGETS_FLOOR`, met) and `mcp-server` `v0.2.2` (not a
  pinned image here) each carry a copy of their `catalog-api` route contract. The SHA-256 of each copy
  equals the producer's file at `catalog-api` `v0.7.0` (`api/contracts/operations-console/v1/routes.json`
  `5bb3cad3…`, `mcp-server/v1/routes.json` `cbbfa996…`; `graph-explorer/v1/routes.json` `7a637945…`
  matches `graph-explorer` `v0.3.2` as well), so neither needs a new release.
- `EXTERNAL_STORE_FLOORS` (`database-schema` `0.6.0`; `catalog-api` `0.6.0` and `analytics-engine`
  `0.5.0`) are all met by this set.
- **`PAIRED_IMAGE_FLOORS` stays `UNRELEASED`** for `gm-discogs-sql-loader-gna2` and its schema column
  (`purge_vetoed`): neither `discogs-sql-loader` `v0.4.5` nor `database-schema` `v0.7.0` contains it
  (`gm-deployment-16kv`'s floors are not filled in by this change).

**Rollback.** Set the pin back to the digest in the table (or to the pin in the `.env.<timestamp>.bak`
that `env-init` left, which holds what lux actually ran) and recreate only that service with
`up -d --no-deps`. Never run an older `schema-init`: `v0.7.0` keeps the Identity Ledger as
plain tables (they were materialized views through `v0.6.3`), and an older `catalog-api` answers 503 on them (above), so roll `catalog-api`
back only together with the schema it matches.

Evidence still owed (not produced by this change): the combined Linux `smoke-homelab` run on these
digests reaching gate 0. It is a CI job (`.github/workflows/smoke-homelab.yml`, linux/amd64) that
needs a push, which this change does not do; the dispatcher pushes the branch, and the run URL is
recorded here before merge to main. Run URL: [42125594718](https://github.com/groovemap-music/deployment/actions/runs/42125594718) (passed on `219edf3`). See the
[Lux reset window](rollout-log.md#lux-reset-the-release-set-on-a-fresh-database) for the order.

### Promotion of discogs-sql-loader v0.4.4 and discogs-graph-enricher v0.6.0 (2026-11-05)

> **Superseded** by the [reset release set promotion](#promotion-of-the-reset-release-set-2026-11-05): `discogs-sql-loader` `v0.4.4` and `discogs-graph-enricher` `v0.6.0` are now rollback targets only.

This replaces the `discogs-sql-loader` `v0.4.3` and `discogs-graph-enricher` `v0.5.0` pins of the
[v0.6.3 record](#promotion-of-database-schema-v063-and-discogs-sql-loader-v043-2026-11-04), which stays as the record of what was reviewed first. `database-schema`
stays at `v0.6.3` (`sha256:4b4bd73446996751f703a65b8599b9cc2d5d3e76579bf2afd5cdd5524785b7a1`).
`v0.4.4` carries the leak fix and `v0.6.0` the stats refresh. **Do not use `v0.4.3` or `v0.5.0`
for a new deploy**; they remain only as rollback targets (below).

Each digest is the index digest of the released tag on GHCR. `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for both. The `linux/amd64` image labels were read back:
`org.opencontainers.image.version`, `.revision` and `.source` match the release, each tag's commit
on GitHub equals the label revision, and each image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `discogs-sql-loader:v0.4.4` | `sha256:ff45d7eaff9c5f506fcd30ce89bd1f1fffcc5b069651b559464b5dd3d6706278` | `01524449a40cba615bb89748ed7d11ab938929db` | `v0.4.3` — `sha256:9bb930d1f5aa6687d774c1e981dfdbae50086a1d88e1d04110a58326114e32c3` |
| `discogs-graph-enricher:v0.6.0` | `sha256:705a607de44ccfd8dc039059a05e18ca1b4cc77dc9c6e0caf44d2594caa5b0ab` | `ac67d919e3f86114a44914824f946bed5b5017b3` | `v0.5.0` — `sha256:0baf478b8203c19d095dda1ccf1cb7fbf7957ad763234da9c6534a660f18f79b` |

**Superseded:** `discogs-sql-loader` `v0.4.3` and `discogs-graph-enricher` `v0.5.0`. Their records
below stay for history. `v0.4.2`, `v0.4.1` and `v0.6.1`/`v0.6.2` remain unusable as before.

Rollback is a pin change back to the digests in the table (or to the pins in the
`.env.<timestamp>.bak` that `env-init` leaves, which hold what lux actually ran), recreating only
the affected service with `up -d --no-deps`. `v0.6.0` writes Neo4j properties (`stats_version`,
`Artist.release_count`, `HAS_STYLE` edges) that `v0.5.0` ignores; rolling back does not remove them.
Never run an older `schema-init`.

Evidence still owed (not produced by this change): the combined Linux `smoke-homelab` run on these
digests reaching gate 0. It is a CI job (`.github/workflows/smoke-homelab.yml`, linux/amd64) that
needs a push, which this change does not do; the dispatcher pushes the branch, and the run URL is
recorded here before merge to main. Run URL: [42077610387](https://github.com/groovemap-music/deployment/actions/runs/42077610387) (passed on `fb902f5`). See the
[Lux upgrade](rollout-log.md#lux-upgrade-sql-loader-v044-and-graph-enricher-v060-staged-after-schema-v063) for the window.

### Promotion of database-schema v0.6.3 and discogs-sql-loader v0.4.3 (2026-11-04)

> **Partly superseded** by the [v0.4.4 and v0.6.0 promotion](#promotion-of-discogs-sql-loader-v044-and-discogs-graph-enricher-v060-2026-11-05): the `discogs-sql-loader` `v0.4.3` and `discogs-graph-enricher` `v0.5.0` pins below are now rollback targets only. The `database-schema` `v0.6.3` pin is current.

This replaces the pins of the promotion below, which stays as the record of what was reviewed
first. **Do not use `discogs-sql-loader` `v0.4.1`** (`sha256:9a1bc0108afadfc945606098bde4950bc42b53148bf3e9ca07c50f71feea669f`): it has a regression
that closes healthy consumers, and it failed the homelab smoke (run 41895091506). **Do not use
`database-schema` `v0.6.1` or `v0.6.2`**: `v0.6.3` supersedes both. Nothing was deployed on any
of them.

Each digest is the index digest of the released tag on GHCR. `gh attestation verify
oci://ghcr.io/groovemap-music/<repo>@<digest> --owner groovemap-music --signer-repo
groovemap-music/automation` exited 0 for both. The `linux/amd64` image labels were read back:
`org.opencontainers.image.version`, `.revision` and `.source` match the release, and each image
user is `1000:1000`. `discogs-sql-loader` `v0.4.3` was verified the same way (attestation exit 0, revision `c74843c`).

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.6.3` | `sha256:4b4bd73446996751f703a65b8599b9cc2d5d3e76579bf2afd5cdd5524785b7a1` | `6489067d684775821f4802f72dccd55f6583546d` | none: see below |
| `discogs-sql-loader:v0.4.3` | `sha256:9bb930d1f5aa6687d774c1e981dfdbae50086a1d88e1d04110a58326114e32c3` | `c74843c05b45ea047911c324966ee59884745c49` | `v0.4.0` — `sha256:be15077013672f69384bd75fd591801bdabd80400eaa2fd4a686e2d82f6bbb0b` (never `v0.4.1`) |

Unchanged: `discogs-graph-enricher` `v0.5.0` (`sha256:0baf478b8203c19d095dda1ccf1cb7fbf7957ad763234da9c6534a660f18f79b`,
revision `aebfe0bf`) and `graph-explorer` `v0.3.1` (`sha256:dc3c23e2adaeb8659fa97e92654775d65844a86076ee0a0b635246d5ca7b2c8a`,
revision `dc9dbeeb`).

Why: `database-schema` `v0.6.3` carries the role-category speedup and the one-hash credit key, and
`discogs-sql-loader` `v0.4.3` is the first loader after `v0.4.0` without the `v0.4.1` regression, and adds set-based sorted writes.

History: `v0.4.2` (`sha256:5c4f064be5c2a26320f3274ee741275248e1cc60c5f758d8a7666ce605979f13`, revision `2b4340cd6f9ef5d10607a6b054a1b2fb5070c58c`) was the pin first reviewed here, and homelab smoke run [41922703117](https://github.com/groovemap-music/deployment/actions/runs/41922703117) passed on it (gate 0, 37 passes, branch commit `1ee9cb2`). `v0.4.3` superseded it before anything was deployed, so that run is not evidence for the `v0.4.3` digest; `v0.4.2` is not a rollback target either.

`database-schema` `v0.6.3` cannot be rolled back. Once it has run, no older `schema-init` may run
against that database. The previous pin (`v0.6.0`, `sha256:a16e4a2c5139e065a6e2a71390279732b349e58347aab8bdef33aa6e0f9b1465`)
is recorded for history only, and `v0.6.1` and `v0.6.2` are not rollback targets. The SQL loader
rolls back by a pin change to its digest above, on the untested assumption that `v0.4.0` still
runs against the `v0.6.3` schema.

Evidence still owed (not produced by this change): the combined Linux `smoke-homelab` run on these
digests (schema `v0.6.3`, loader `v0.4.3`) reaching gate 0. It is a CI job (`.github/workflows/smoke-homelab.yml`, linux/amd64) that
needs a push, which this change does not do; the dispatcher pushes the branch, and the run URL is
recorded here before merge to main. Run URL: [41928210952](https://github.com/groovemap-music/deployment/actions/runs/41928210952) (passed on `16fb1d1`: gate 0, 37 passes, 0 false alarms, 4 `extraction_complete`). See the
[Lux upgrade](rollout-log.md#lux-upgrade-schema-init-v063-sql-loader-v044-graph-enricher-v060) for the window.

### Promotion of database-schema v0.6.1, discogs-sql-loader v0.4.1, discogs-graph-enricher v0.5.0 and graph-explorer v0.3.1 (2026-11-04)

> **Superseded** by the [v0.6.3 and v0.4.3 promotion](#promotion-of-database-schema-v063-and-discogs-sql-loader-v043-2026-11-04). Its `discogs-sql-loader` `v0.4.1` and `database-schema` `v0.6.1` pins must not be used.

Each digest was resolved from its released tag on GHCR (the index digest, with a `linux/amd64`
image manifest) and verified with `gh attestation verify oci://ghcr.io/groovemap-music/<repo>@<digest>
--owner groovemap-music --signer-repo groovemap-music/automation` (exit 0 for all three). The
`linux/amd64` image labels were read back: `org.opencontainers.image.version`, `.revision` and
`.source` match the release, and each image user is `1000:1000`.

| Image | Reviewed digest | Source revision | Rollback tag and digest |
| --- | --- | --- | --- |
| `database-schema:v0.6.1` | `sha256:591996b6fb1f07af8e795fe5ebd0cc08592a7702427a7b69c733d80911db1319` | `707b24121c51d1f6458df13e4576bb2ea3cb2792` | none: see below |
| `discogs-sql-loader:v0.4.1` | `sha256:9a1bc0108afadfc945606098bde4950bc42b53148bf3e9ca07c50f71feea669f` | `aa0dfb83129a04551c6223151674b00f14e308d8` | `v0.4.0` — `sha256:be15077013672f69384bd75fd591801bdabd80400eaa2fd4a686e2d82f6bbb0b` |
| `discogs-graph-enricher:v0.5.0` | `sha256:0baf478b8203c19d095dda1ccf1cb7fbf7957ad763234da9c6534a660f18f79b` | `aebfe0bfb8a2a2537afd32e721874934553f2290` | `v0.4.0` — `sha256:6f5dd84d18aa69cc40705bbabde269cefc7d7642e0818f1db2fba2588bde9c39` |
| `graph-explorer:v0.3.1` | `sha256:dc3c23e2adaeb8659fa97e92654775d65844a86076ee0a0b635246d5ca7b2c8a` | `dc9dbeeb71cad7594e2003c3e71833b830c1c679` | `v0.3.0` — `sha256:ad1c3b6a7e21beb9393fca5057050ff883475a72972ee11e8c7eed5863b5d31e` |

Why: the first Discogs load on lux is stalled and Explore hangs on a large artist; these releases
carry the fixes (see each repository's release notes). `graph-explorer` `v0.3.1` was published
after the other three and is verified the same way (attestation exit 0, linux/amd64 labels).

`database-schema` `v0.6.1` cannot be rolled back. Once it has run, no older `schema-init` may run
against that database, so the previous digest (`v0.6.0`, `sha256:a16e4a2c5139e065a6e2a71390279732b349e58347aab8bdef33aa6e0f9b1465`)
is recorded for history only. The two consumers roll back by a pin change to their digest above,
on the untested assumption that SQL loader `v0.4.0` and graph enricher `v0.4.0` still run against the `v0.6.1` schema.

Where the old digests remain on purpose: the earlier promotion records in this file and the
2026-11-01 observed-evidence table in the testing guide describe the images those runs used, and
`KNOWN_SQL_LATCH_IMAGE` in `scripts/smoke-homelab.sh` keeps SQL loader `v0.4.0` as an explicit
smoke candidate. Everything that states the *current* pin was updated, and
`test_released_versions_match_the_comments_beside_the_digests` keeps each digest and version in step.

Evidence produced here: on an arm64 Mac with the images emulated as `linux/amd64`, in a disposable
Docker network with the stack's pinned PostgreSQL 18 and Neo4j, `schema-init` `v0.6.0` built a fresh
database and exited 0; rows were inserted (two `public.artists`, one `loader_extraction_latch`);
`v0.6.1` then ran over that data, exited 0 and left every row intact; a second `v0.6.1` run also
exited 0. Everything was removed afterwards. This does not stand in for the combined smoke.

Evidence still owed (not produced by this change): the combined Linux `smoke-homelab` run on these
digests is a CI job (`.github/workflows/smoke-homelab.yml`, linux/amd64) and needs a push, which
this change does not do. See the [Lux upgrade](rollout-log.md#lux-upgrade-schema-init-v063-sql-loader-v044-graph-enricher-v060)
for the window.

Rolling back a consumer is a pin change to its rollback digest above for that image alone.

### Identifier lookup verification (2026-09-21)

The GHCR tag manifests for `linux/amd64` were checked before the disposable
smoke. The changed image index digests were:

| Released tag | Reviewed digest | Rollback tag and digest |
| --- | --- | --- |
| `discogs-sql-loader:v0.3.0` | `sha256:09f55827f972ec289baad7128acca061739fd9d4d350f23f3d6d22afeafee7e6` | `v0.2.0` — `sha256:dfa00f9ee24d9fab6212b02a272486f70490b741e9556edf0b2fd2c793f3393c` |
| `discogs-graph-enricher:v0.3.0` | `sha256:e95fabb7633859c94e0913f9122ccbaed18a04a017c486886c38840c230ff80d` | `v0.2.0` — `sha256:933df432732e8f1b863f1b3e3945ff0619a141e1708889a05f9f4dcf2003335b` |
| `catalog-api:v0.4.0` | `sha256:4889f1ce04568a335bdfe698e11a3c8133238e0b0b61c91447ea4448a3e3ae43` | `v0.2.0` — `sha256:b236b3ac805e4e92f7d9cc889d0e15d966a293d764af860d02c46b15efc9c5cb` |

`database-schema:v0.5.0` was pinned at
`sha256:06fcc517d7f41075eff4d7ab202dd928b9069abc0bc39fabead4740672197fda`
until the 2026-10-31 promotion below.
Each tag resolved to its recorded index digest; each index contained a
`linux/amd64` image manifest. The rollback tags were also re-resolved against
GHCR, not just copied from an older document.

Run command, from the issue worktree with an ignored, digest-pinned `.env`:

```sh
env -u DOCKER_DEFAULT_PLATFORM \
  SMOKE_MEDIA_PROJECT=groovemap-id-87i1-smoke4 \
  SMOKE_MEDIA_PROJECT_DIRECTORY=/path/to/shared/checkout \
  SMOKE_MEDIA_ENV_FILE="$PWD/.env" just smoke-media
```

The shared project directory was used only to resolve two read-only Compose
binds (`config/rabbitmq-enabled-plugins` and `config/otel-collector.yaml`),
whose SHA-256 values matched the issue worktree byte-for-byte. The Compose
files and `.env` came from the issue worktree. The smoke reported **15/15 PASS**,
including `GET /api/lookup/barcode/5%20012394%20144777` (printed value
`5 012394 144777`), normalized `5012394144777`, resolved to Discogs release
`999000001` and `gm_id` `01a0c525-38a2-70bf-845f-f6e193f6516c`.
`bh work check gm-deployment-87i.1` passed with 535 tests.

An earlier attempt with global `DOCKER_DEFAULT_PLATFORM=linux/amd64` exited
before probes because the pinned Neo4j image has no amd64 variant. The
successful run instead used the overlay's existing per-service amd64 settings
for internal images while infrastructure stayed native. The smoke's exit trap
removed each attempt's containers, volumes, and network. Label-filtered
`docker ps -a`, `docker volume ls`, and `docker network ls` returned no resources
for projects `groovemap-id-87i1-smoke2`, `groovemap-id-87i1-smoke3`, or
`groovemap-id-87i1-smoke4` after teardown. No live Compose project was changed.

## Post-import identity maintenance

`musicbrainz-sql-loader` attaches a MusicBrainz release, release group, artist, or label to
its Discogs counterpart's native id only when the Discogs alias already resolves; otherwise it
mints a separate native id, and no later reload heals the split. **The Discogs import must
finish — not merely start — before the MusicBrainz import starts**, on the first load and on
every cycle. A read-only measurement on the predecessor system's database (2026-09-25)
found 3,661,734 MusicBrainz entities naming a Discogs counterpart (releases 1,877,974, artists
1,272,211, release groups 347,129, labels 164,420): loading MusicBrainz first could split most
of them across two native ids, while loading Discogs first leaves about 23,409 whose Discogs
target is not yet in the dump, plus new drift every cycle, which the re-attachment job below
heals.

**First load.** Both extractors start extracting immediately when their container starts, and
[Per-source extractor cutover](#per-source-extractor-cutover) is explicit that the two ingest
concurrently with no cross-container ordering, lock, or mutual exclusion — bringing up the full
Compose stack in one `docker compose up` starts `extractor-musicbrainz` alongside
`extractor-discogs`. The MusicBrainz ingestion path (`extractor-musicbrainz` and its two
consumers, `brainzgraphinator` for graph enrichment and `brainztableinator` for PostgreSQL)
therefore sits behind the `musicbrainz` Compose profile, so a plain `up` leaves it out. None
of the three is a dependency of any other Compose service, so nothing else fails to start
without them. Leave `COMPOSE_PROFILES` unset in `.env` for the first load.

`just deploy` automates this whole sequence: it starts the stack without the profile, waits
on the gate described below, then sets `COMPOSE_PROFILES=musicbrainz` and starts MusicBrainz
(see the [homelab guide](homelab.md#the-first-load-discogs-before-musicbrainz)). The manual
steps that follow are what it runs.

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait
```

For a local (non-production) stack, drop the two `-f` flags; [Quick
start](quick-start.md#4-start-only-with-operator-approval) shows the production invocation
these follow.

"Extraction finished" is not "import finished": the extractor publishes to RabbitMQ
asynchronously, so the Discogs consumers (`graphinator`, `tableinator`) have to drain too. The
admin panel's extraction history only records admin-*triggered* runs, so it does not cover this
automatic first run. Ask the stack instead (read-only; it only runs queries through
`docker compose exec`, so the host needs no database clients):

```bash
just discogs-import-status --prod                # one report; exit 0 complete, 3 in progress, 2 cannot determine
just discogs-import-status --prod --wait         # poll every 30s (--interval N) until complete
```

Drop `--prod` for a local stack; `-f FILE` (repeatable), `--env-file`, and `-p/--project-name`
pass through to Compose, `--timeout N` bounds `--wait`, and `--json` prints the final report
for a script. Interrupting `--wait` changes nothing, so it is safe to re-run. It reports
complete only when all of these hold for the newest Discogs dump version:

- PostgreSQL `loader_extraction_latch` (`loader = 'discogs'`) has all four `signals`
  (`artists`, `labels`, `masters`, `releases`) **and** `refreshed_at` set. `discogs-sql-loader`
  stamps `refreshed_at` in the transaction that commits its derived-relation pass, so four
  signals without it means that pass is still running or retrying (the report shows the
  `loader_derived_refresh_job` state and last error when there is one).
- Neo4j's `(:ExtractionCompletion {version})` for that same version has all four signals, and
  the graph has not started a newer version than PostgreSQL has.
- The eight `groovemap-discogs-graphinator-*` and `groovemap-discogs-tableinator-*` queues are
  at zero ready and zero unacknowledged messages. Attached consumers are *not* required: both
  consumers cancel their consumers `CONSUMER_CANCEL_DELAY` (300s) after finishing and re-check
  hourly, so a finished import normally shows none. A backlog with no consumer attached is
  called out. Messages in the `.dlq` queues are printed as warnings; they do not gate.

A previous dump's complete rows never count for the current one. A stopped service, a missing
relation or queue, or output the script cannot read is exit 2, never 0. The RabbitMQ
management UI at <http://localhost:15672> (see [Queue monitoring](monitoring.md#queue-monitoring))
and the admin panel's Queue Trends tab show the same queues by hand. Once it reports complete,
deploy the MusicBrainz ingestion path:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile musicbrainz up -d --wait
```

To keep the path enabled on later `up` runs, set `COMPOSE_PROFILES=musicbrainz` in `.env`.

The graph enricher's post-import maintenance (stub cleanup and aggregate stats) runs detached
after its fourth signal and records no durable completion marker, so the gate cannot see it;
look for `Post-import maintenance complete` in the `graphinator` logs if that matters for the
step you are about to take.

**Later cycles.** `extractor-discogs` and `extractor-musicbrainz` each then run on their own
periodic schedule (`PERIODIC_CHECK_DAYS`: 5 days and 3 days) with the same no-ordering
behavior, so nothing in the stack today keeps a later Discogs cycle ahead of the MusicBrainz
one it should precede — that is a known gap, not something this procedure enforces. The
re-attachment job below heals the resulting drift after the fact, and it runs by itself: this
stack sets `IDENTITY_AUTO_REATTACH_ENABLED=true` on the `api` service, so `catalog-api` re-attaches
and projects once per completed Discogs extraction. Do nothing by hand for a routine cycle. Run
the manual steps only for a dry run, a forced re-run, a failed or interrupted automatic run, or
a stack that sets the switch to `false`, and then once the Discogs import has completed and its
consumer queues have drained, using the same `just discogs-import-status` check as above (or,
for an admin-triggered re-run, the extraction history row reaching `completed`).

The re-attachment job itself is owned by `catalog-api`
([ADR 0014 section 8](https://github.com/groovemap-music/design/blob/main/docs/adr/0014-cross-catalog-edition-candidates.md#8-split-linked-items-catalog-re-attachment-outside-the-matcher),
amended
[2026-09-25](https://github.com/groovemap-music/design/blob/main/docs/adr/0014-cross-catalog-edition-candidates.md#2026-09-25-dependents-guard-replaced-by-the-native-id-merge)).
Then run the `gm_id` projection
([ADR 0009](https://github.com/groovemap-music/design/blob/main/docs/adr/0009-native-identity-and-provider-aliases.md),
amended
[2026-09-25](https://github.com/groovemap-music/design/blob/main/docs/adr/0009-native-identity-and-provider-aliases.md#2026-09-25-superseded-catalog-items-and-native-id-merge)).
See
[`catalog-api`'s README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md#re-attaching-load-order-split-catalog-items)
for the job's full rule, guards, and lock order.

1. Dry run the census first:

   ```bash
   docker exec groovemap-api catalog-identity-reattach
   ```

   Read the printed per-kind census before applying: `split` and `stale_gm_item_id` items,
   `eligible` (candidates minus guarded), `guarded` by reason, `dependents` by table, and
   `identifier_aliases` (held by candidates, and how many are `contested` — also held by the
   Discogs record).
2. Apply the repair, naming an existing active admin (see
   [Creating an Admin Account](admin-guide.md#creating-an-admin-account)):

   ```bash
   docker exec groovemap-api catalog-identity-reattach --apply --admin-id <admin-uuid>
   ```

   Alternative: `POST /api/admin/identity/reattach` (dry run by default; add `?apply=true` to
   write). Both return `202` with a job id and log the census and, for an applying run, the
   per-kind outcomes. Either path writes one `admin_audit_log` row under that job id first,
   before any identity write, as `identity.reattach.started`; a run whose row cannot be
   written does not start. The row becomes `identity.reattach.apply` when the run finishes, or
   `identity.reattach.failed` when it fails.
3. Then project `gm_id` onto Neo4j so the graph follows the alias table:

   ```bash
   docker exec groovemap-api catalog-identity-projection
   ```

   Alternative: `POST /api/admin/identity/project`.

The automatic watcher below runs this sequence after the first full load and after every
Discogs import, so run it by hand only in the cases listed under **Later cycles** above.
MusicBrainz publishes twice weekly and Discogs monthly, so new MusicBrainz-to-Discogs links
keep arriving ahead of their Discogs targets between Discogs cycles.

**Automatic by default.** `docker-compose.yml` sets `IDENTITY_AUTO_REATTACH_ENABLED: "true"` on
the `api` service (`groovemap-api`), inherited by the production and smoke overlays and
overridable in `docker-compose.prod.yml`'s, so `catalog-api` runs the re-attachment (apply) and then the
`gm_id` projection by itself, once per completed Discogs extraction, detected the same way as
above from `loader_extraction_latch`. `IDENTITY_AUTO_REATTACH_INTERVAL` (seconds, default 300)
sets how often it polls; the watcher idles until the relation exists.
Every replica polls, but a PostgreSQL advisory lock and a handled marker in `admin_audit_log`
keep a run to exactly once per extraction: the watcher writes its row first, before any
identity write, as `identity.reattach.auto.started` (a run whose row cannot be written does
not start), then to `identity.reattach.auto` when it finishes — that row is the durable
handled marker — or to `identity.reattach.auto.failed` when it fails. Neither started nor
failed is the marker, so a failed or interrupted run is retried under a new job id. The
first-load staged deploy and the MusicBrainz-after-Discogs cycle order above still apply — the
switch only replaces the manual `catalog-identity-reattach` / `catalog-identity-projection`
runs above, not the ordering they depend on. See
[`catalog-api`'s README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md#running-both-automatically-after-each-discogs-import)
for the full design.

The Identity Ledger's views refresh on their own: inline after every applying re-attachment run,
and after loads by the `IDENTITY_LEDGER_REFRESH_ENABLED` poll, which this stack turns on (see
[Identity ledger refresh](configuration.md#identity-ledger-refresh)). Neither path needs a manual step.

Operator notes:

- Safe to re-run: a second run reports the already-repaired and already-guarded items as
  `unchanged`.
- A row left at `identity.reattach.started` or `identity.reattach.auto.started` means the run
  was interrupted or its finalize update failed — check the API logs. Re-run the manual steps
  above yourself; the watcher retries an automatic run on its own, under a new job id. Either
  way the earlier row is untouched, and every supersession that named it as `decision_ref`
  still resolves.
- The exit code reflects only run-level failure. Read the per-item `reattached`, `guarded`,
  `unchanged`, and `failed` counts from the printed report, not the exit code.
- A guarded item — a split native id holding a `discogs` alias, another row's alias, or an
  alias whose source is not `catalog` (guard reasons `shared_native_id` and
  `non_catalog_alias`) — is a real item, not a load-order orphan, and is not a failure to
  retry. Dependents no longer guard: since catalog-api main `e061f7d`, `artifacts` and
  `owned_copies` rows are re-pointed to the survivor and ledgered in `catalog_item_moves`
  (reversible); `user_collections` and `user_wantlists` hold an alias-derived `gm_item_id`
  cache that is recomputed, not moved or ledgered; `observations` are untouched, since they
  reference copies and artifacts. The census reports a dependent item under `will_move`, not
  `guarded`.

## Monthly embedding refresh

[ADR 0013](https://github.com/groovemap-music/design/blob/main/docs/adr/0013-pgvector-catalog-embeddings.md)
adopts pgvector and FastRP graph embeddings for similar-artist retrieval. `analytics-engine`
ships the pipeline that computes them, `analytics-engine-embeddings`
(`insights/embedding_pipeline.py`), as a one-shot entry point rather than a scheduled loop:
"the deployment layer" invokes it once a month, after that month's dump has loaded — this
section is that trigger. No cron or `CronJob` convention exists in this repository; an operator
(or a CI step standing in for one) runs it by hand, the same shape as
[Post-import identity maintenance](#post-import-identity-maintenance) above. Production
scheduling is the homelab's concern, not this repository's.

### Prerequisite: pgvector

The pipeline reads and writes through `public.artist_embeddings` and authenticates as a member
of database-schema's `embedding_pipeline` role — both exist only once `database-schema`'s
initializer runs against a PostgreSQL instance with the `vector` extension installed. This
stack's `postgres` service runs `ghcr.io/groovemap-music/postgres` (`POSTGRES_IMAGE`): the official
`postgres:19-alpine` plus pgvector, published from
[groovemap-music/postgres](https://github.com/groovemap-music/postgres) (gm-deployment-p9ql).
schema-init connects as this stack's superuser, so it creates `vector`, `artist_embeddings` and
`embedding_pipeline` on its next run. A shared server needs the same image, or an equivalent with
pgvector, and an administrator who creates `vector`
([homelab.md](homelab.md#what-groovemap-needs-from-each-server)); until then the wiring below
cannot complete a real run there — `just embeddings-run` fails at authentication or "relation
does not exist", never silently succeeds.

### Provisioning the pipeline's login (once per stack)

ADR 0013's 2026-09-24 amendment: `database-schema` defines `embedding_pipeline` as a `NOLOGIN`
group role — `SELECT` on every relation in the `graph` schema, `SELECT, INSERT, UPDATE, DELETE`
on `public.artist_embeddings` alone, nothing else — and the LOGIN role that is a *member* of it
is "provisioned where credentials live": `deployment` (this repository) for development and CI,
the homelab for the shared production instance.

1. `just secrets-bootstrap` (production) or copying `.env.example` to `.env` (development)
   creates the `EMBEDDING_PIPELINE_POSTGRES_USERNAME`/`_PASSWORD` credential material, the same
   `_FILE` secret convention as every other login in this stack.
2. `just embeddings-provision-login` creates that LOGIN role, if it does not already exist, and
   grants it membership in `embedding_pipeline`. It is idempotent — safe to re-run after every
   dump load — and it is deliberately a no-op (exit 0, with a logged reason) until
   `embedding_pipeline` itself exists, so it never fails `just check`/CI over the pgvector
   dependency above.

### Running the job

Once the prerequisites above are met, after a month's dump has loaded and its consumer queues
have drained (the same RabbitMQ/Queue Trends signal
[Post-import identity maintenance](#post-import-identity-maintenance) uses):

```bash
SOURCE_DUMP_ID=discogs-2026-09 SOURCE_DUMP_DATE=2026-09-01 just embeddings-run
```

`SOURCE_DUMP_ID`/`SOURCE_DUMP_DATE` have no default — the invoker supplies them, since it is the
one that knows which dump just landed, and they become `artist_embeddings.source_dump_id`/
`source_dump_date` on every row the run writes. The job is idempotent per stored
`model_version` (which composes the algorithm version, an edge-set version, and the dump id):
re-running for a dump already recorded under this algorithm is a no-op.

`docker-compose.yml`'s `embeddings` service runs `analytics-engine-embeddings` against the same
released image the always-on `insights` service uses (`ANALYTICS_ENGINE_IMAGE`), with its
entrypoint overridden and no dependency on `api`/`valkey`/`neo4j` — the pipeline talks to
PostgreSQL only. It sits behind Compose's `jobs` profile so `docker compose up` never starts it.
`just embeddings-run` (`scripts/run-embeddings.sh`) runs it as `docker compose --env-file .env
[-f ...] --profile jobs run --rm --no-deps --name groovemap-embeddings-run embeddings`, so the
one-shot gets the same Compose files as the stack it targets:

- With `COMPOSE_FILE` set (in `.env` or the shell), no `-f` is passed and Compose reads the list.
  `just deploy` writes that list for the production stack and with any overlay, so on a
  production host the job runs with the production overlay, and on an external-store host
  (lux) it runs with the production overlay, the external PostgreSQL overlay and the
  override, and gets the `embedding_pipeline` `_FILE` secrets and the `postgres_ca` secret.
- Otherwise it is a dedicated production stack: `docker-compose.yml` +
  `docker-compose.prod.yml`, plus `docker-compose.override.yml` when the host has one, the same
  pair `just deploy` runs.
- `RUN_EMBEDDINGS_STACK=dev` (used only when `COMPOSE_FILE` is unset) runs the development
  stack instead: the base file alone, plus the override when present.

A bare `docker compose` run of the base file is never the production job: it drops the prod
overlay's `_FILE` secrets. The script is covered by `tests/deploy/test_run_embeddings.py`, which
renders the embeddings service rather than running it.

### The post-load operator index step

`embedding_pipeline` holds no DDL privilege and no ownership of `public.artist_embeddings` — it
never builds or rebuilds an index itself. Instead it logs the exact statement an operator (a
human, or an automation step on a different, more privileged credential) runs after the load's
transaction commits:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS <index_name>
ON public.artist_embeddings USING hnsw (embedding halfvec_cosine_ops)
WITH (m = 16, ef_construction = 64)
WHERE model_version = '<model_version>';
```

`<index_name>` and `<model_version>` come from the job's own log line (`_index_name` /
`stored_model_version` in `insights/embedding_pipeline.py`) — copy them verbatim rather than
re-deriving them; `database-schema`'s own `build_artist_embeddings_version_index` computes the
identical statement byte-for-byte and is the function an operator with programmatic access
should prefer over raw SQL. Run it as the stack superuser, never the `embedding_pipeline` login:

Run it detached, not in the foreground. A `CREATE INDEX CONCURRENTLY` build on a ~9M-row model
version runs for over an hour, and an interrupted one (dropped SSH session, killed client) leaves
an `INVALID` index behind that must be dropped before the build can be retried. `nohup` keeps the
psql client alive after the terminal closes, and the log records the outcome:

Set `INDEX_MEM` to the memory this host can give the build; the command refuses to start until you do. There is no number to
paste: the build is serial, so it is the hierarchical graph that has to fit in `maintenance_work_mem`, and a value that is too
small spills to disk and slows to a crawl (see "Memory and `/dev/shm`" below). The lux run, 9M rows on a 125 GiB host, used
`10GB`. As a rule of thumb (the lux figure scaled: about 1 GB per million rows) give it that, and never more than the host has free after Neo4j and
PostgreSQL's `shared_buffers` (a serial build does not need `/dev/shm`, so that limit does not apply).

```bash
INDEX_MEM='<memory for this host>'   # PostgreSQL rejects this placeholder, so the build does not start until you replace it
nohup docker exec groovemap-postgres psql -U groovemap -d groovemap -v ON_ERROR_STOP=1 \
  -c "SET maintenance_work_mem = '${INDEX_MEM}'" \
  -c "SET max_parallel_maintenance_workers = 0" \
  -c "CREATE INDEX CONCURRENTLY IF NOT EXISTS <index_name> ON public.artist_embeddings USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64) WHERE model_version = '<model_version>'" \
  > hnsw-<index_name>.log 2>&1 &
```

`SET max_parallel_maintenance_workers = 0` keeps the build serial; the "Memory and `/dev/shm`"
paragraph below says when parallel workers are safe. The session-level
`SET`s end with the connection, so there is no `RESET` to run.

When the job finishes, confirm the index is valid. `indisvalid` must be `t`:

```bash
docker exec groovemap-postgres psql -U groovemap -d groovemap -tAc \
  "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = '<index_name>'"
```

If it returns `f`, or the log shows an error, drop the broken index with
`DROP INDEX CONCURRENTLY IF EXISTS <index_name>` and rerun the build. Do not query
`catalog-api` against the new `model_version` until `indisvalid` is `t`.

Once `catalog-api` has switched its kNN retrieval to the new `model_version`, retire the
superseded one — index before rows, so the bulk `DELETE` has nothing left to maintain row by
row — via `retire_artist_embeddings_version`, or the equivalent:
`DROP INDEX CONCURRENTLY IF EXISTS <old_index_name>` then
`DELETE FROM public.artist_embeddings WHERE model_version = '<old_model_version>'`.

**Memory and `/dev/shm`.** ADR 0013's own documented `maintenance_work_mem` figure (2 GB) is a
code default, not a sizing recommendation — `gm-analytics-engine-ieu.3` measured a full-scale
build (6.87M rows, `halfvec(128)`, `m = 16`, `ef_construction = 64`) falling into a
disk-spilling slow mode at both settings tried below full speed:

| `maintenance_work_mem` | Result |
| --- | --- |
| 2 GB | Slowed to 15,000–18,000 tuples/minute past about 3.4M of 6,869,453 rows (52.3%); killed after ~1h25m. |
| 4.5 GB | Slowed past about 5.3M rows (77%). |
| 8 GB, with `max_parallel_maintenance_workers = 4` on a 6-CPU host | Full speed throughout: 552.8 s (6,869,453 rows) and 596.1 s (6,896,892 rows). |
| 8 GB, serial (`max_parallel_maintenance_workers = 0`), lux production, 9,152,168 rows | Outgrew memory at 8,847,504 tuples. Total `CREATE INDEX CONCURRENTLY` time 1 h 10 m 56 s (4,255,909 ms). Index 4,976 MB, valid. |

Recommended `maintenance_work_mem` for a model version of about 9M rows is **10GB**, and the build
is **serial** (`max_parallel_maintenance_workers = 0`) unless `/dev/shm` is at least that size.
The lux run above is the reason: at 8 GB, serial, the graph no longer fit in memory near the end
of the build. 10GB has not yet been measured on lux; treat it as the next setting to confirm, and
record the wall time and `indisvalid` result when it runs.

A parallel HNSW build keeps the graph in `/dev/shm`, and it needs `/dev/shm` (or Docker's
`--shm-size`) at least as large as the `maintenance_work_mem` it runs with. The stack's `postgres`
service sets `shm_size` from `POSTGRES_SHM_SIZE` (default `2g`, see
[configuration.md](configuration.md#postgresql-configuration)). Lux's postgres has 4 GB of shm, so
a 10GB build there must stay serial. Only enable parallel workers (`max_parallel_maintenance_workers`
above 0) when `POSTGRES_SHM_SIZE` is raised to at least the chosen `maintenance_work_mem`. These
figures describe this row count on a two-CPU-class host (the `gm-analytics-engine-ieu.3` bench)
and lux's production host, not a value to plan other hosts around. Re-measure on each host.

**First production run (lux, 2026-11-10).** The pipeline ran end to end against a real PostgreSQL
+ pgvector instance for the first time: analytics-engine `eb6eecf9`, deploy `c55e2f9`,
`SOURCE_DUMP_ID=discogs-2026-11`.

| Measure | Result |
| --- | --- |
| Rows written | 9,152,168 |
| Wall time | About 37.5 min |
| Peak container memory | 15.8 GiB (limit 60 GiB) |
| Host available memory, lowest | Never below 43 GiB |
| `artist_embeddings` size | 6,739 MB |

The measured container peak (15.8 GiB) is about twice the 7.6–8.5 GB estimate from
`insights/embeddings.py::estimate_peak_bytes`, so the estimate is too low for this catalog size.
The figure is container memory, not process RSS alone. Report any further run's peak RSS and wall
time to `analytics-engine` (`docs/embeddings.md`), per gm-analytics-engine-ieu.3's follow-up note.

## Nightly similar-artists job

The exact similar-artist lists (`public.artist_similar_artists`) are computed by
`analytics-engine-similar-artists`, not by the monthly embeddings job (leave
`ENABLE_SIMILAR_ARTISTS=false`). The full catalog takes about 34 h at 8 threads (55 h upper bound),
far more than one quiet night, so the job runs in bounded windows and resumes from a checkpoint in
the next one until it publishes. The interface is analytics-engine's
`docs/similar_artists.md`, "Nightly runs"; this section is the deployment side of it.

What this repository provides:

- **The `similar-artists` service** (Compose profile `jobs`, so `docker compose up` never starts it).
  It runs the same digest-pinned `ANALYTICS_ENGINE_IMAGE` as `insights` and `embeddings`, with the
  `embedding_pipeline` login, the PostgreSQL TLS wiring and the `groovemap` network of the
  `embeddings` job, `mem_limit` and `memswap_limit` of 16g, and a `cpus` limit equal to `--threads`. Its command is
  `--spool-dir /spool --max-runtime ${SIMILAR_ARTISTS_MAX_RUNTIME:-19800} --threads
  ${SIMILAR_ARTISTS_THREADS:-8} --status-file /spool/status.json`.
- **The spool volume**, `similar_artists_spool`, with the explicit name
  `groovemap_similar_artists_spool` (not project-prefixed), so a scheduler outside the Compose
  project mounts it by that name. `docker compose down` keeps it; only `down -v` or
  `docker volume rm` removes it, and with it a paused run's checkpoint. Plan for about 3.75 GB of
  lists plus two checkpoint files of about 3.78 GB each at K=50 (the job needs about 11.3 GB free), so
  budget 2x, roughly 25 GB. `data-volume-init` hands the volume to `${UID}:${GID}`, the user the
  job runs as.
- **`just similar-artists-run`**, one window by hand. It exits with the job's own code, unchanged.

### The multi-night cycle

Run the window while the stack is quiet and no extraction, embeddings run or catalog reset is
active:

```bash
just similar-artists-run; echo "exit $?"
```

1. **Start.** Run it once the monthly embeddings job has loaded a `model_version` with no published
   release. With no `--model-version` the job picks that one version; several unpublished versions
   is an exit 2 that asks for one.
2. **Resume.** Run it again with the same volume. A spool whose identity (model, artist count,
   dimensions, K, block size) matches continues from its checkpoint, so a run split over many windows
   gives the same lists as one run. A kill loses at most 30 minutes of work: let `--max-runtime`
   end the window instead.
3. **Finish.** The window that completes the last block writes the lists in one transaction,
   publishes them, retires releases older than the previous one, and removes that version's spool
   directory. Running again is a no-op (`done`, `already_published`).

Tell the outcomes apart by the exit code and the last stdout line (also `/spool/status.json`), a
JSON object with `"kind": "similar_artists_status"`:

| Exit | `status` | Meaning | What to do |
| ---: | --- | --- | --- |
| 0 | `done` | Published by this run, already published, or nothing pending (`model_version: null`) | Nothing until the next month's embeddings |
| 0 | `skipped` | An extraction latch is open or the embeddings run holds its lock; `reason` names it. Nothing was computed | Nothing; the next night checks again |
| 75 | `paused` | The window ended first; the checkpoint is valid (`blocks_done` of `blocks_total`) | Run again in the next window. This is success, not a failure |
| 1 | `failed` | A runtime failure (database error, memory budget, spool lock held, failed publish); `error` says which | Fix the cause, then run again; it resumes |
| 2 | `failed` | Refused before any work (bad arguments, non-persistent spool, missing credentials, ambiguous model) | Fix the configuration |

Read the status with:

```bash
docker compose run --rm --no-deps --entrypoint cat similar-artists /spool/status.json
```

A scheduler must count exit 0 **and** 75 as success. A run can overrun its window by about two
minutes (the block in progress finishes), so set the scheduler's timeout well above
`--max-runtime`.

### Inspecting and clearing the spool

```bash
docker compose run --rm --no-deps --entrypoint ls similar-artists -lR /spool
docker volume inspect groovemap_similar_artists_spool
```

The spool holds one directory per `model_version` (a hash of its name) with `positions.i32`,
`scores.f32`, `meta.json` and `checkpoint.npz`, next to `.lock` and `status.json`. A published version's
directory is removed by the job. To abandon a run and start over (a wrong or superseded
`model_version`, or a corrupt checkpoint), stop any running window, then remove that version's directory
or the whole volume, which needs operator approval because it discards days of compute:

```bash
docker volume rm groovemap_similar_artists_spool   # no container may be using it
```

The next `just similar-artists-run` recreates it empty, owned by `${UID}:${GID}`. Clearing the
spool never touches the database: lists written by an unfinished run roll back with its transaction.

### Rollback

- **A bad published release.** Republish the previous `model_version` with database-schema's
  `publish_artist_embedding_release`; its rows are kept (only releases older than the previous one are
  retired), and `catalog-api` switches back.
- **Stop the job.** Disable the schedule (Cronduit: remove or pause the job; systemd: stop the timer).
  The `similar-artists` service is a one-shot and has no restart policy. Leaving the volume in place keeps the checkpoint,
  and removing it costs only the compute done so far.
- **An image rollback.** `similar-artists` shares `ANALYTICS_ENGINE_IMAGE` with `insights` and
  `embeddings`, so rolling the image back through the normal promotion flow rolls all three back. A
  spool resumes whenever its identity (model, artist count, dimensions, K, block size) still matches.

### Scheduling the nightly run

Cronduit ([SimplicityGuy/cronduit](https://github.com/SimplicityGuy/cronduit)) is the recommended
scheduler: it is a small self-hosted scheduler with a web UI and run history, it starts the job as a
Docker container from a TOML file, it counts a configurable set of exit codes as success, and it can
send a webhook when a run fails or times out. Whatever scheduler you use, four things hold:

- **The window.** Give the job `--max-runtime` and a scheduler timeout above it. The default
  19800 s is 5 h 30 min, under a 6 h 30 min timeout.
- **Exit 75 and `skipped` are success.** 75 (`paused`) is the expected end of most windows and `skipped`
  exits 0. If the scheduler alerts on them, you get a false alarm every night until the catalog is done.
- **Concurrency 1.** The spool is single-writer: the job holds an `flock` on `/spool/.lock`, and a
  second run fails with exit 1. Do not let the scheduler overlap runs (a run that overruns the next
  start time must be skipped, not stacked).
- **The same image and volume.** Use the digest from `ANALYTICS_ENGINE_IMAGE`, never a tag, and the
  `groovemap_similar_artists_spool` volume.

#### Cronduit (recommended)

Run Cronduit from its secure compose variant (`examples/docker-compose.secure.yml`): a
`docker-socket-proxy` sidecar holds the only Docker socket mount and Cronduit reaches it through
`DOCKER_HOST`, never mounting `/var/run/docker.sock` itself. Pin the Cronduit image by digest, bind
its UI to loopback or put it behind your authenticating proxy, and set `TZ` to the host's local time.
A Cronduit instance has one `DOCKER_HOST`, so it must be the one for the Docker host that runs
GrooveMap. Cronduit has no `user` option, so the container runs as the image's user, 1000:1000;
leave `UID`/`GID` at 1000 on that host or the job cannot write the spool.

`success_exit_codes`, `memory` and per-job limits need a Cronduit release that supports them
(cronduit-m76, cronduit-yd2); check `cronduit check` accepts the file before relying on it. Secrets come
from Cronduit's own environment through `${ENV}` references, which Cronduit resolves at parse time and
never stores in clear text: do not write the values into the file.

`[jobs.env]` needs Cronduit **1.3.2 or later**. Cronduit 1.3.1 and earlier accept the `[jobs.env]` table
but never pass its values to a docker job's container (fixed in cronduit `d363a0c`, "pass `[jobs.env]`
values to docker job containers"). The job then starts with no environment and exits 2 in under a second
with `UsageError: EMBEDDING_PIPELINE_POSTGRES_USERNAME, EMBEDDING_PIPELINE_POSTGRES_PASSWORD and
POSTGRES_DATABASE are required`, and its log reports `"environment":"development"`. Cronduit shows the
run as `failed` each night. If the run log shows that message although the variables are set in `[jobs.env]`,
check the Cronduit release first.

```toml
[[jobs]]
name = "similar-artists"
schedule = "0 1 * * *"
image = "ghcr.io/groovemap-music/analytics-engine@sha256:<ANALYTICS_ENGINE_IMAGE digest>"
cmd = ["similar-artists", "--spool-dir", "/spool", "--max-runtime", "19800", "--threads", "8", "--status-file", "/spool/status.json"]
network = "groovemap_groovemap"
volumes = ["groovemap_similar_artists_spool:/spool"]
timeout = "6h30m"
success_exit_codes = [0, 75]
memory = "16g"

[jobs.env]
POSTGRES_HOST = "${GROOVEMAP_POSTGRES_HOST}"
POSTGRES_DATABASE = "groovemap"
PGSSLMODE = "${GROOVEMAP_PGSSLMODE}"
PGSSLROOTCERT = "${GROOVEMAP_PGSSLROOTCERT}"
EMBEDDING_PIPELINE_POSTGRES_USERNAME = "${EMBEDDING_PIPELINE_POSTGRES_USERNAME}"
EMBEDDING_PIPELINE_POSTGRES_PASSWORD = "${EMBEDDING_PIPELINE_POSTGRES_PASSWORD}"
```

- `image` is the digest in `scripts/check-images.py` (`ANALYTICS_ENGINE_IMAGE`), so promoting a
  release means updating this one value too.
- `cmd` starts with the `similar-artists` subcommand, not the `analytics-engine-similar-artists` script.
  Cronduit's `cmd` replaces only the image's CMD and Cronduit has no entrypoint setting, so the job goes
  through the image's `analytics-engine` entrypoint, which dispatches subcommands from analytics-engine
  v0.10.0 (gm-analytics-engine-ej6s). On v0.9.0 that entrypoint ignores its arguments and starts the
  insights server, which would run until the timeout. `--threads` and `--status-file` match the Compose
  `similar-artists` service, so `/spool/status.json` holds the last night's status.
- **Size `--threads` and `cpus` together.** The example is sized for an 8-core host (lux). On a host with
  fewer cores set both to a number it can grant: Docker refuses to create a container whose CPU limit
  exceeds the host's cores ("range of CPUs is from 0.01 to 4.00"). Run time scales roughly inversely with
  threads, so 4 threads take about twice the 34 h of the full catalog at 8. In Compose both come from the
  one setting `SIMILAR_ARTISTS_THREADS` (`just deploy` writes it to `.env` as the host's core count, at most 8, when it is unset); with a scheduler, set the `--threads` value
  and the job's `cpus` to the same number.
- `network` is the stack's Compose network, `<compose project>_groovemap`; `docker network ls` shows it.
  `PGSSLROOTCERT` must be a path that exists inside the job container: mount the CA with an extra `volumes`
  entry, or leave the TLS keys out when the database is on the same Compose network without TLS.
- `19800` s of work plus up to two minutes of overrun leaves about an hour of the `6h30m` timeout
  for process start and the 45 s read; the timeout is the safety net, not the plan.
- Cronduit starts one run per schedule tick. A run still going at 01:00 the next day is a
  failure to look at, not something to stack, so keep the job's concurrency at one.
- Add a webhook on `failed` and `timeout` if you have a receiver; without one, a failed night is
  visible only in Cronduit's UI and in `/spool/status.json`.

#### Alternatives

- **systemd timer.** A `OnCalendar=*-*-* 01:00:00` timer starting a `Type=oneshot` service that runs
  `just similar-artists-run` from the stack directory. Set `SuccessExitStatus=75`, `TimeoutStartSec=6h30m`
  and `SIMILAR_ARTISTS_MAX_RUNTIME=19800`. A oneshot unit is never started twice at once, which gives
  concurrency 1. `Persistent=true` runs a night missed while the host was off.
- **Host cron.** `0 1 * * * cd /srv/groovemap && flock -n /run/groovemap-similar-artists.lock just
  similar-artists-run`. `flock -n` is the concurrency guard. cron has no notion of success codes, so
  treat exit 75 as normal in whatever wrapper mails or logs failures (`just similar-artists-run || [ $? -eq 75 ]`).
- **Ofelia and other Docker-label schedulers.** Define a job-run for the image and volume
  (check the scheduler's documentation for the label names and its no-overlap setting). These
  schedulers generally treat any non-zero exit as failure, so a paused window raises an alert. Wrap the command
  (`sh -c '... ; rc=$?; [ $rc -eq 75 ] && exit 0; exit $rc'`) or use one that supports success codes.
- **Kubernetes CronJob.** A `CronJob` with `concurrencyPolicy: Forbid`, `activeDeadlineSeconds` above 19800,
  a PersistentVolumeClaim of at least 25 GiB mounted at `/spool`, the image by digest and
  `restartPolicy: Never`. Kubernetes counts only exit 0 as success: end the container command with a wrapper that
  maps 75 to 0, or the Job's backoff retries the paused window immediately. Set `memory` requests and limits to 16Gi.

## Media-aware loader upgrade

Promoting the media-aware SQL loader and graph enricher images does not populate
the ADR 0007 canonical `media` block for data that is already stored. Both
release upsert paths gate the rewrite on a changed content hash, and a
re-ingested release that has not changed upstream hashes identically, so
pre-existing rows keep `media` NULL and their release nodes gain no `Medium`,
`MediaFamily`, or `ISSUED_ON`. Nothing backfills them on its own.

After promoting the media-aware images, backfill deliberately:

1. Confirm the promoted `discogs-sql-loader` carries the media backfill fix
   (bead `gm-discogs-sql-loader-3ce.1`). Without it the Discogs path still skips
   hash-identical releases and their `media` stays NULL no matter how often the
   extractor republishes them. The MusicBrainz loader's release upsert always
   writes `media = EXCLUDED.media`, so that source needs no loader change.
2. Record the current row counts of `releases` and `musicbrainz.releases` with a
   non-NULL `media`, as the before figure for the backfill.
3. Obtain approval: a full reprocess republishes every record, so it is a live
   state change with real broker, loader, and store load.
4. Trigger a **force_reprocess** extraction on **both** extractors, one source
   at a time, from the admin panel (see [Admin guide](admin-guide.md)). Forcing
   the run is what matters: it reprocesses every file regardless of the existing
   state markers, so the media-aware loaders and enrichers see each pre-existing
   release again and write its media block.
5. Verify the backfill: `releases.media` and `musicbrainz.releases.media` are
   non-NULL for a sample of pre-upgrade releases, the counts from step 2 have
   risen to the expected totals, and Neo4j carries `Medium`, `MediaFamily`,
   `IN_FAMILY`, `ISSUED_ON`, and `Release.media_families` for those releases.

Run one source's force_reprocess to completion before starting the other, so a
failure is attributable and the retry budget is not spent twice at once.

## Identifier lookup smoke prerequisites

`just smoke-media` asserts two records against one published release event. The
[ADR 0007](https://github.com/groovemap-music/design/blob/main/docs/adr/0007-canonical-media-taxonomy.md)
media block reaching both stores is the first, and the catalog-identifiers path
of
[ADR 0011](https://github.com/groovemap-music/design/blob/main/docs/adr/0011-catalog-identifiers-and-manufacturing-credits.md)
is the second: the event's `identifiers` and `companies` blocks and its country
have to become a `provider_aliases` row keyed on the release's native id, a
`CREDITED_TO` edge to a `Company` node, a `Release.country` property, and an
answer from `GET /api/lookup/barcode/{value}`.

The required identifier-capable images are now recorded in
[Recorded release digests](#recorded-release-digests). Run `just smoke-media`
against an untracked digest-pinned environment file in its disposable project
to verify the probes before promoting any image to a live environment.

| Wave | Variable | What the probes need from it |
| --- | --- | --- |
| 2 | `DATABASE_SCHEMA_IMAGE` | The `data->'identifiers'` and `data->'companies'` GIN indexes, and the `Release.country` range index. |
| 2 | `DISCOGS_SQL_LOADER_IMAGE` | Minting the `barcode`, `catalog_number`, and `matrix` aliases against the release's `gm_item_id`. |
| 2 | `DISCOGS_GRAPH_ENRICHER_IMAGE` | The `Company` nodes, the `CREDITED_TO` edges, and `Release.country`. |
| 3 | `CATALOG_API_IMAGE` | `GET /api/lookup/{provider}/{value}` for the `barcode` and `catalog_number` namespaces. |

Two things this run does **not** need. It needs no producer image: it publishes
the producers' promoted contract fixtures itself rather than extracting a dump,
so the identifiers and companies blocks it asserts are the ones the promoted
fixture in `config/media-smoke/` carries, recorded in `config/provenance.json`.
And it needs no MusicBrainz-side change: ADR 0011's MusicBrainz work writes
`mb_country` on releases the Discogs enricher already created, which these
probes do not assert.

The run publishes the catalog API on `127.0.0.1:18005` for the duration, because
the lookup hop is the only thing that shows a minted alias actually resolves.
Override the port with `SMOKE_MEDIA_API_PORT` when 18005 is taken. As with every
smoke recipe here, the stack is disposable, runs under its own Compose project
name, and is destroyed with its volumes on exit; recording a digest as reviewed
is not an instruction to deploy it.

## Activity partitions and retention

`catalog-api` owns partition creation for the two append-only, month-partitioned
tables [ADR 0010](https://github.com/groovemap-music/design/blob/main/docs/adr/0010-first-party-events-consent-and-deletion.md)
adds, `activity.events` and `activity.impressions`. At startup it ensures the
current and next calendar month's partitions exist for both tables
(`api.activity.ensure_startup_partitions`), and on every write it ensures the
partition for that event's or impression's own month
(`api.activity._ensure_partition`); both call the
`activity.ensure_month_partition` function `database-schema` declares, so a
write into a month with no partition creates it rather than failing or landing
in the `_default` partition. No scheduler is involved: deployment has no
periodic-job primitive today, and partition creation needs none.

### Retention is deferred

ADR 0010 explicitly defers retention periods per table and per purpose, and the
partition-drop schedule that would implement them, to a future decision. Until
that decision is filed and a bead cuts it, no partition is dropped on a
schedule, and none should be dropped manually except by operator approval under
the procedure below.

### Manual partition drop procedure

Once a retention period is decided, or a partition needs manual removal for
another operator-approved reason:

1. Identify the month partition by name: `activity.events_y<YYYY>m<MM>` or
   `activity.impressions_y<YYYY>m<MM>` — the format
   `activity.ensure_month_partition` builds, for example
   `activity.events_y2026m01`.
2. Verify the partition carries no retention hold: confirm the month is fully
   outside the approved retention period and that no open erasure, export, or
   legal-hold request references data in it.
3. Obtain operator approval for the exact partition and environment.
4. `DROP TABLE activity.<table>_y<YYYY>m<MM>;`. This is a DDL statement, not a
   row-level `DELETE`, so the `activity_events_reject_mutation` /
   `activity_impressions_reject_mutation` immutability trigger
   (`BEFORE UPDATE OR DELETE ... FOR EACH ROW`, declared in
   `database-schema`'s `postgres.py`) does not fire and does not block it: the
   trigger guards row-level mutation of live rows, and dropping a whole
   partition table is a schema operation it was never declared to intercept.
   Partition-level removal, not row deletion, is the retention mechanism ADR
   0010 describes.
5. For an `activity.events` partition, immediately run
   `SELECT activity.purge_idempotency_keys('<dropped partition upper bound>');`,
   for example `'2026-02-01 00:00:00+00'` after dropping `activity.events_y2026m01`
   (the bound is the exclusive first instant of the next month). The statement
   returns how many keys it removed. It is needed because
   `activity.event_idempotency`, the table that dedupes a retry across partitions,
   is a plain non-partitioned table: `DROP TABLE` fires no row trigger, so the keys
   the dropped month's events held stay behind. The function deletes only keys with
   `occurred_at` before the bound whose event is no longer stored, so it can never
   release a key that still dedupes. Until it runs, a retry under a dropped
   event's key is stored afresh, so the dedup window is the retention window.
   Dropping an `activity.impressions` partition needs no purge: impressions hold
   no idempotency key.
6. Record the dropped partition, its date range, its row count if known, the
   number of keys purged, and the approval in the maintenance record.

This procedure is independent of the per-user erasure path (see
`just smoke-erasure` below): erasure hard-deletes a single subject's rows under
a session-local trigger bypass regardless of retention status, while a
partition drop removes a whole month for every subject once retention allows
it.
Erasure also releases the subject's idempotency keys without any step here:
`database-schema` deletes a key when the event holding it is deleted, and removes
the subject's keys that name no stored event when the pseudonym link goes
(`just smoke-erasure` asserts `activity.event_idempotency` holds no rows for the
erased subject). The key table and the purge function arrive with `database-schema` `v0.5.0`
(the pinned release; earlier releases lack them).

## Update an infrastructure image

Neo4j, RabbitMQ, and Valkey images are declared directly in `docker-compose.yml`
with a readable tag and immutable digest. PostgreSQL is the exception: `postgres` runs
`ghcr.io/groovemap-music/postgres` (`POSTGRES_IMAGE`), the official `postgres:19-alpine`
plus pgvector. Its base digest is bumped in
[groovemap-music/postgres](https://github.com/groovemap-music/postgres), which publishes a
new release; deployment then promotes that release like any service release
([Promote a service release](#promote-a-service-release)). That repository's CI runs its
`just collation-proof` on every change: a data directory built under the pinned base must read
unchanged. Keep it on Alpine (musl), because a glibc image reorders every `en_US.UTF-8` text
index. An update should include:

- upstream release-note and compatibility review;
- backup and restore validation appropriate to the data store;
- updated tag and matching manifest digest;
- `just check` results;
- a documented rollback image digest;
- an approved maintenance window for the live change.

Major database upgrades may require a purpose-built migration plan. A passing
Compose render does not prove on-disk compatibility. PostgreSQL 18 to 19 has one:
[PostgreSQL 18 to 19 upgrade](postgres-upgrade.md) (`just pg-upgrade`, rehearsed by
`just smoke-pg-upgrade`), a `pg_upgrade --copy` into a new volume with a tested rollback.

RabbitMQ 4.3 dropped the Mnesia metadata store: a node whose `rabbitmq_data`
volume was created under an earlier 4.x release must have every feature flag
from 4.0 through 4.2 enabled (`rabbitmqctl enable_feature_flag all`, which
includes `khepri_db`) before its image is moved to a 4.3 digest. A fresh volume
needs nothing. Valkey upgrades should be validated against a copy of `valkey_data`.

## Secrets

`just secrets-bootstrap` creates missing local files but deliberately does not
overwrite existing values. It sets every file in `secrets/` to `0600`, and stops
before writing anything while a file still holds a `secrets.example/` placeholder
(`your-...-here`), which is public.

Never commit `.env`, `secrets/`, Docker authentication, or copied production
configuration.

### Which placeholder files you can delete

If the stack **never ran** with the file (nothing was started), delete it and run
`just secrets-bootstrap`: it writes a random value and nothing depends on it.

If the stack **already ran** with it, the value is in use. Deleting the file is safe only for the first
row below; the other rows need their procedure **before** the file is replaced.

| File | On a stack that already ran |
| --- | --- |
| `jwt_secret_key.txt`, `insights_internal_secret.txt`, `discogs_trigger_token.txt`, `musicbrainz_trigger_token.txt`, `valkey_password.txt` (and the derived `valkey_exporter_passwords.json`) | Safe to delete and regenerate: no store remembers the value. [Files that only services read](#files-that-only-services-read). |
| `postgres_password.txt`, `neo4j_password.txt`, `rabbitmq_password.txt`, `embedding_pipeline_password.txt`, `grafana_admin_password.txt` | **Do not just replace.** The store took the password when its volume was first created and keeps it. Change it inside the store first: [store passwords](#store-passwords). |
| `encryption_master_key.txt` | **Do not delete** while Discogs is linked or anyone uses two-factor sign-in: [the encryption key](#the-encryption-key). |
| `resend_api_key.txt`, `nlq_api_key.txt`, `grafana_viewer_token.txt` | Issued elsewhere: write a real value from the provider, or leave it empty to switch the feature off. |

### Why "replace the file and restart" is not a rotation

PostgreSQL, Neo4j and RabbitMQ read their password file **only when their data volume is
created**. Replacing `secrets/<name>.txt` and restarting makes every other service send a
password the store never learned, and the stack stops authenticating. Compose also does not
notice a changed secret file: a container keeps the contents it started with until it is
recreated (`docker compose up -d --force-recreate`).

So rotate a store password in this order: change it **inside the store** while the old file is
still in place, **prove the new password logs in**, only then write the new file, then recreate
the services. Each block below does that as one command (`bash -euo pipefail`): it stops at the
first failure and leaves `secrets/` as it was, and if the new password does not log in it puts
the old one back inside the store. The PostgreSQL logins connect to the container's own address, not `127.0.0.1`: the image trusts every connection from loopback, so a login there would succeed with any password and prove nothing. Paste a whole block at once. (Every `docker` call that is not fed by its own here-document has `</dev/null`: without it `docker exec` would read the rest of the block from standard input and the block would end early, exit 0, with the file unchanged.) Run it from the checkout with the
stack up (`COMPOSE_FILE` in `.env` selects the production overlay), when no import is running,
because the services that use the credential restart. The new value goes in through standard
input or the environment, never as an argument on the host. Use this generator, because a quote
or `$` in a password breaks the blocks; an empty or short `NEW` stops them:

```bash
umask 077
NEW="$(python3 -c 'import secrets, string; a = string.ascii_letters + string.digits; print("".join(secrets.choice(a) for _ in range(36)))')"
export NEW
```

The old value is kept in the block's own shell, not in a `secrets/*.old` file: the placeholder scan reads
every file in `secrets/`, so a leftover copy of a placeholder would refuse the next `just secrets-bootstrap`.

### Store passwords

**PostgreSQL** (`postgres_password.txt`; the role is named in `postgres_username.txt`):

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
user="$(cat secrets/postgres_username.txt)"
OLD="$(cat secrets/postgres_password.txt)"
setpw() {
  PW="$1" docker compose exec -T -e PW postgres psql -U "$user" -d groovemap -v ON_ERROR_STOP=1 -v "user=$user" <<'SQL'
\getenv pw PW
ALTER ROLE :"user" PASSWORD :'pw';
SQL
}
login() {
  PW="$1" docker compose exec -T -e PW postgres sh -c 'PGPASSWORD="$PW" psql -h "$(hostname)" -U "$(cat /run/secrets/postgres_username)" -d groovemap -tAc "SELECT 1"' </dev/null >/dev/null
}
setpw "$NEW"
if ! login "$NEW"; then
  setpw "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/postgres_password.txt.new
mv secrets/postgres_password.txt.new secrets/postgres_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

**The embedding pipeline login** (`embedding_pipeline_password.txt`, the role named in `embedding_pipeline_username.txt`).
It is changed by the administrator role, and `scripts/provision-embedding-pipeline-login.sh` leaves an existing
login's password alone, so it does not do this:

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
admin="$(cat secrets/postgres_username.txt)"
login_role="$(cat secrets/embedding_pipeline_username.txt)"
OLD="$(cat secrets/embedding_pipeline_password.txt)"
setpw() {
  PW="$1" docker compose exec -T -e PW postgres psql -U "$admin" -d groovemap -v ON_ERROR_STOP=1 -v "user=$login_role" <<'SQL'
\getenv pw PW
ALTER ROLE :"user" PASSWORD :'pw';
SQL
}
login() {
  PW="$1" docker compose exec -T -e PW -e ROLE="$login_role" postgres sh -c 'PGPASSWORD="$PW" psql -h "$(hostname)" -U "$ROLE" -d groovemap -tAc "SELECT 1"' </dev/null >/dev/null
}
setpw "$NEW"
if ! login "$NEW"; then
  setpw "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/embedding_pipeline_password.txt.new
mv secrets/embedding_pipeline_password.txt.new secrets/embedding_pipeline_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

While `pg_stat_statements.track_utility` is on, the `ALTER ROLE` text is stored with the password in it (see the
[shared PostgreSQL checklist](#shared-postgresql-checklist)).

**Neo4j** (`neo4j_password.txt`). `NEO4J_AUTH` only takes effect on an empty `neo4j_data` volume, so change the
password in Neo4j, authenticating with the current one from the file
(`ALTER CURRENT USER SET PASSWORD FROM ... TO ...` is the documented form for the logged-in user). The Neo4j
operations manual (2026.11.0) uses `cypher-shell -d system` for administration commands, so the block does too:

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
OLD="$(cat secrets/neo4j_password.txt)"
alter() {
  CUR="$1" docker compose exec -T -e CUR neo4j sh -c 'NEO4J_PASSWORD="$CUR" cypher-shell -u neo4j -d system' <<CYPHER
ALTER CURRENT USER SET PASSWORD FROM '$1' TO '$2';
CYPHER
}
alter "$OLD" "$NEW"
if ! NEO4J_PASSWORD="$NEW" docker compose exec -T -e NEO4J_PASSWORD neo4j cypher-shell -u neo4j 'RETURN 1' </dev/null >/dev/null; then
  alter "$NEW" "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/neo4j_password.txt.new
mv secrets/neo4j_password.txt.new secrets/neo4j_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

**RabbitMQ** (`rabbitmq_password.txt`). `RABBITMQ_DEFAULT_PASS` only creates the user on an empty volume.
`rabbitmqctl change_password` and `authenticate_user` read the password from standard input when it is left off
(checked on RabbitMQ 4.4.0), so it is never an argument. The block uses `docker exec -i` on the container, because
`docker compose exec -T` does not pass a pipe through to `rabbitmqctl` (it answers with its usage text):

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
user="$(cat secrets/rabbitmq_username.txt)"
OLD="$(cat secrets/rabbitmq_password.txt)"
rmq="$(docker compose ps -q rabbitmq)"
[ -n "$rmq" ] || { echo "the rabbitmq container is not running"; exit 1; }
setpw() { printf '%s\n' "$1" | docker exec -i "$rmq" rabbitmqctl change_password "$user"; }
login() { printf '%s\n' "$1" | docker exec -i "$rmq" rabbitmqctl authenticate_user "$user" >/dev/null; }
setpw "$NEW"
if ! login "$NEW"; then
  setpw "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/rabbitmq_password.txt.new
mv secrets/rabbitmq_password.txt.new secrets/rabbitmq_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

**Grafana** (`grafana_admin_password.txt`): Grafana keeps the admin password in its own database after the
first start. `grafana cli admin reset-admin-password` takes the password as an argument, so use the page: sign in,
open Profile > Change password, then write the same value into the file.

The Neo4j and Grafana steps have not been run yet; `gm-deployment-oxn8` will run the Neo4j block.

Afterwards run `docker compose ps` and check every service is healthy, then `unset NEW`.

### Files that only services read

Delete the file, run `just secrets-bootstrap` (it writes a random value and rebuilds
`valkey_exporter_passwords.json` from `valkey_password.txt`), then
`docker compose up -d --force-recreate --wait`. Valkey's wrapper reads its password file at every start.
`insights_internal_secret.txt` and the two trigger tokens are one file mounted into both the service that checks it
and the one that presents it, so one recreate of the stack changes both sides. A new `jwt_secret_key.txt` signs
every user out.

### The encryption key

`encryption_master_key.txt` derives the keys that protect stored Discogs tokens and two-factor secrets. A new
value cannot read what the old one wrote, so **replacing or deleting the file makes every linked Discogs account
and every two-factor setup unreadable**. Back it up with `.env`, and replace it only with the script below.

What is stored under the key (read from `catalog-api`, `api/auth.py` and `api/credential_encryption.py`; not run here):

| Stored in | What | Derived key |
| --- | --- | --- |
| `oauth_tokens.access_token`, `access_secret` | each user's Discogs link | HKDF of the master key, info `oauth-tokens` |
| `app_config` `discogs_consumer_key`, `discogs_consumer_secret` | the application's Discogs credentials | same |
| `users.totp_secret` | two-factor secrets (also ones not yet confirmed) | HKDF, info `totp-secrets` |

### Replacing the key

`scripts/migrate-encryption-key.sh` re-encrypts all of that under a new master key **in one transaction**: every value
is read with the old key and written with the new one, then read back, and only then does it commit. If any value
cannot be read with the old key, nothing changes. It writes the new key to `<file>.new` before the database changes
and moves it into place only after the script has seen the program confirm the commit (the previous file stays as
`<file>.previous`). Keys are read from files and sent to the API container on standard input, so none appears in a
process list. Any outcome the script cannot confirm (exit `3`) keeps `<file>.new`: it may be the only copy of the live key.

**Where the API reads the key depends on the layout.** Production (`docker-compose.prod.yml`) reads
`secrets/encryption_master_key.txt`. The homelab layout (`docker-compose.yml`) reads `ENCRYPTION_MASTER_KEY` from `.env`.
Re-encrypting the database and then recreating the API with the old key locks everything, so finish the layout's step
before the recreate.

**Production layout** (`secrets/encryption_master_key.txt`):

```bash
bash -euo pipefail <<'SH'
old="$(umask 077; mktemp)"; cp secrets/encryption_master_key.txt "$old"   # the old key, in a file only you can read
./scripts/migrate-encryption-key.sh --old-master-key "$old" \
    --new-key-file secrets/encryption_master_key.txt --dry-run "$(docker compose ps -q api)"
./scripts/migrate-encryption-key.sh --old-master-key "$old" \
    --new-key-file secrets/encryption_master_key.txt "$(docker compose ps -q api)"
docker compose up -d --force-recreate --wait </dev/null
echo "old key: $old (keep it until you have checked the stack)"
SH
```

**Homelab layout** (`ENCRYPTION_MASTER_KEY` in `.env`). Nothing below prints the key:

```bash
bash -euo pipefail <<'SH'
umask 077
dir="$(mktemp -d)"; old="$dir/old.txt"; new="$dir/new.txt"
# The old key, out of .env into a file (quotes and a trailing carriage return removed).
python3 - "$old" <<'PY'
import re, sys
text = open(".env").read()
match = re.search(r"(?m)^ENCRYPTION_MASTER_KEY=(.*)$", text)
if not match:
    sys.exit("ENCRYPTION_MASTER_KEY is not in .env")
open(sys.argv[1], "w").write(match.group(1).strip().strip("\"'"))
PY
cp -p .env .env.before-rotation      # the old .env; it holds the old key, see "keep the old key" below
./scripts/migrate-encryption-key.sh --old-master-key "$old" --new-key-file "$new" --dry-run "$(docker compose ps -q api)"
./scripts/migrate-encryption-key.sh --old-master-key "$old" --new-key-file "$new" "$(docker compose ps -q api)"
# The new key into .env, before the recreate (written beside it, then moved over it).
python3 - "$new" <<'PY'
import os, re, sys
key = open(sys.argv[1]).read().strip()
text = open(".env").read()
text, count = re.subn(r"(?m)^ENCRYPTION_MASTER_KEY=.*$", lambda m: "ENCRYPTION_MASTER_KEY=" + key, text)
if count != 1:
    sys.exit("expected one ENCRYPTION_MASTER_KEY line in .env; the new key is still in " + sys.argv[1])
fd = os.open(".env.tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, text.encode())
os.close(fd)
os.replace(".env.tmp", ".env")
PY
docker compose up -d --force-recreate --wait </dev/null
echo "old key: $old   new key: $new   (keep both until you have checked the stack)"
SH
```

If the script stops after committing (exit `3`, or the `.env` step fails), the database is already under the new key:
the new key is in `<new-key-file>` or its `.new`; put it into the layout's place by hand and recreate. Do not start
the API again with the old key. After exit `3` the script prints the dry run that tells you which side you are on:
run it with `<file>.new` as `--old-master-key`; if it reads everything the change was committed and `.new` is the live
key, if it says the key cannot read the values the change was not committed and you delete `.new` and start over. Both blocks stop at the first failure and never reach the recreate after one, and
every message says where the new key is.

**The window.** Writers to the three tables wait while the script runs, but from its commit until the recreate the
running API still has the **old** key and still **writes** under it. A Discogs link or a two-factor setup made in
those moments is stored under the old key and is unreadable afterwards: keep the window short (run the recreate
straight after), and afterwards ask anyone who linked Discogs or enabled two-factor in that time to do it again (or
reset them with `--reset-two-factor`, below). Every read in the window (sign-in with two-factor, Discogs calls) fails.

**Keep the old key.** A database backup made before the rotation holds values under the old key, and a restore needs
it. Keep the old key (and `.env.before-rotation` or `<file>.previous`) somewhere safe for as long as you keep such a
backup, and delete the copies beside the stack only when you accept losing those backups' Discogs and two-factor
data. If the old key leaked, delete the copies once every backup that needs them is gone or re-taken.

`--old-key <file>` is for the legacy layout instead: one Fernet key `OAUTH_ENCRYPTION_KEY` that protected OAuth
tokens only. Do not give a master key to it (or the reverse): the tokens cannot be read, and the script stops with
nothing changed. The exit status is `0` done, `1` a problem before the database was touched, `2` the database was
left unchanged, `3` the outcome is unknown: read `<file>.new` before anything else.

**An old key that is not a proper key.** catalog-api v0.21.0 and earlier derived its keys from whatever
`urlsafe_b64decode(ENCRYPTION_MASTER_KEY)` returned, with no length check, so a value such as the placeholder
`your-master-key-here` (15 bytes) encrypted real data. The script reads an **old** key that way too (it warns that it
is not 32 bytes) and the values stay readable; the new key is always 32 random bytes. So a stack that ran on the
placeholder rotates with `--old-master-key` given a file holding that placeholder, like any other.

**If the old key cannot read some values** (it was replaced without this script, or the file is the wrong one): the
script names the tables and ids and changes nothing. First check you have the right old key. Only when some values
are lost for good, use `--discard-unreadable`: it deletes the unreadable Discogs tokens (those users link again),
deletes unreadable app keys (an administrator re-runs `catalog-setup`) and switches two-factor sign-in off for those
users; everything else is re-encrypted. Run it with `--dry-run` first: it lists what would go. It refuses to run when
the old key reads none of the encrypted values (that is the wrong key, and it would delete every link), and with
`--old-key` while two-factor secrets exist (that key never protected them).

### After a key change that was not done with the script

`catalog-api` (read from `api/auth.py`, `api/totp_lockout.py`, `api/routers/auth.py`, `api/api.py`):

- **Discogs links.** A token or the app's consumer key that cannot be decrypted raises an error. Linking answers 503
  ("Discogs app credentials could not be decrypted ... re-run catalog-setup"), so an administrator must re-run
  `catalog-setup` on the API container first. A user can unlink with `DELETE /api/oauth/revoke/discogs`, which deletes
  the stored token without decrypting it, then link again.
- **Two-factor sign-in.** The login check, `/api/auth/2fa/disable` and `/api/auth/2fa/confirm` decrypt the secret
  without handling the error, and `/2fa/setup` refuses while it is on. A recovery code still signs a user in, but
  **a user with two-factor sign-in on is otherwise stuck**, and an administrator with it on cannot sign in to the
  console. Use the supported reset:

  ```bash
  ./scripts/migrate-encryption-key.sh --reset-two-factor person@example.org "$(docker compose ps -q api)"
  ```

  It runs the statement `/api/auth/2fa/disable` runs after it has verified a code (clears the secret, the recovery
  codes and the lockout, leaves two-factor off) for that one address, without a code, and touches nothing else. It
  needs the database password, which the API container has, so it is an operator action; the user then signs in
  with the password and sets two-factor up again.

If the stack has **never** linked Discogs or enabled two-factor sign-in, the key protects nothing yet: delete
`encryption_master_key.txt`, run `just secrets-bootstrap`, and recreate the stack.

### Everything else

Credentials issued elsewhere (an API key, a Grafana viewer token): create the new one at the provider, write it into
the file, recreate the service that mounts it, then revoke the old one.

## Grafana Viewer token for the console

The operations console shows firing Grafana alerts in its attention bar only when it
holds a read token. It is optional: with no token the console shows the problems it
derives from its live feed and says nothing about Grafana; its deep links into Grafana
and its Grafana health row need no token. The console reads the token server-side from
a file, so it never reaches the browser.

Create the token on the Grafana that evaluates GrooveMap's alert rules: this stack's own
Grafana, or the shared one when `GROOVEMAP_MONITORING=shared` (below).

1. In that Grafana, open Administration > Users and access > Service accounts and add a
   service account (for example `operations-console`) with the **Viewer** role.
2. Add a token to it. Choose an expiry you will remember to rotate; Grafana shows the
   token once.
3. Write it to `secrets/grafana_viewer_token.txt` without a trailing newline or shell
   history (`pbpaste > secrets/grafana_viewer_token.txt` on macOS, `xclip -selection clipboard -o > secrets/grafana_viewer_token.txt` on Linux, or an editor), mode 600.
   `just secrets-bootstrap` creates this file empty when it is missing and never
   overwrites it.
4. Set `GRAFANA_URL` in the production environment to the Grafana address operators'
   browsers can reach (the console builds its deep links on it). `TRACES_URL` defaults to
   it. The console fetches alerts from the server-side `GRAFANA_API_URL`: the in-network
   `http://grafana:3000` for this stack's own Grafana, which compose already sets, or
   `SHARED_GRAFANA_URL` for a shared one.
5. Restart the `dashboard` service and open the console: `GET /api/alerts` reports
   `configured: true, available: true`.

An empty (or missing) token file reports `configured: false` and the bar says nothing
about Grafana; that is the expected state until step 3. A token file that exists but
cannot be read or decoded, or a token Grafana rejects or cannot be reached with, reports
`configured: true, available: false` with a note. To rotate,
create a new token, replace the file, restart `dashboard`, then delete the old token in
Grafana. The development stack mounts no token, so alerts stay off there.

### On this stack's own Grafana

Sign in to it with the `admin` user and the password in `secrets/grafana_admin_password.txt`
to create the service account.

### On a shared Grafana

With shared monitoring this stack runs no Grafana and has no Grafana login of its own, so
nothing here holds a password for it. Ask whoever administers the shared Grafana to create the
**Viewer** service account and its token (steps 1 and 2), in the organization that holds
GrooveMap's imported alert rules, and hand you the token through your secret store; then
continue at step 3. The file is the same `secrets/grafana_viewer_token.txt`, and the console
reaches the shared Grafana at `SHARED_GRAFANA_URL` (or `GRAFANA_URL` when that is unset).

A Viewer sees every firing alert of its organization, and the console lists all of them. Import
GrooveMap into an organization of its own on the shared Grafana
([Shared Grafana](observability.md#shared-grafana)) so the attention bar shows only GrooveMap's
alerts; a Viewer of an organization other stacks share would show theirs too.

## Console sign-in over HTTPS

The console's session cookie is Secure by default. The dev stack opts out
(`SESSION_COOKIE_SECURE=false` on `dashboard` in `docker-compose.yml`); the production overlay
must not, so the production console has to be reached over HTTPS. Over plain http the cookie is
dropped and sign-in silently returns to the login form. Check how operators reach the console
before any console image bump, and see
[Console session cookie and HTTPS](configuration.md#console-session-cookie-and-https) for what the
TLS endpoint must forward. After upgrading from a console that kept its bearer in
`localStorage`, every operator signs in once; rolling back to that image also needs a new
sign-in.

## Backups and restore drills

Backups are environment-specific and must be tested, not merely scheduled.
Record:

| Item | Evidence |
| --- | --- |
| PostgreSQL backup | Tool/version, timestamp, size, checksum, retention location |
| Neo4j backup | Tool/version, timestamp, size, checksum, retention location |
| Restore drill | Isolated target, duration, integrity checks, operator |
| Recovery objectives | Measured RPO and RTO against the agreed targets |

Do not store backup archives in this repository. See
[Database resilience](database-resilience.md) for failure-mode planning.

### Shared PostgreSQL checklist

Reusing an existing PostgreSQL does not add GrooveMap's database to its backup allowlist. Check,
read-only, and record the answers next to the backup evidence above:

1. Is GrooveMap's database (`EXTERNAL_POSTGRES_DATABASE`, default `groovemap`) in the backup's
   protected-database list?
2. Which schemas does the backup exclude? Keep the operator's policy. An excluded
   `musicbrainz` schema is reconstructible, but a restore then has no MusicBrainz data until the
   import runs again: plan for a long re-import (about 10 hours and 43 GB of PostgreSQL on the measured host, plus the
   39.6 GB dump; see `docs/homelab.md`, Hardware and sizing).
3. Does restore verification include the GrooveMap database, and when was it last restored to a
   scratch target?
4. Dedicated stores (Neo4j, RabbitMQ, Valkey, and PostgreSQL when not external): is each volume
   backed up? Neo4j, RabbitMQ and Valkey contents are rebuilt by re-import. **User accounts,
   collections, the identity ledger and the admin audit log are not reconstructible from dumps**,
   so the PostgreSQL backup is the only copy.

### Recovery bundle

The bootstrap-generated secrets (JWT key, encryption master key, PostgreSQL, Neo4j, RabbitMQ and
Valkey passwords) cannot be re-created: a new value leaves the restored data unreadable.
`just recovery-manifest` lists what to capture without printing any value: `.env`,
`docker-compose.override.yml`, each `secrets/` file by name, mode, owner and SHA-256 fingerprint,
the deployment commit and its dirty state, the promoted image digests, and the external stores
that need their own backups. It needs python3 3.10 or newer (uv is optional) and writes nothing.
Put those files in one bundle and encrypt it (SOPS with age) before it leaves the host; keep it
separate from the database backups and out of this repository.

Rules: never reset an existing secret (`just secrets-bootstrap` skips existing files, and
`just deploy` stops with exit 3 if one changed); never expose a value; never purge persistent keys
or volumes (`docker compose down -v`, `docker volume rm`, deleting `secrets/`) after a failed
staging. To recover, restore `secrets/` (directory 0700, files 0600), `.env` and the override from
the decrypted bundle before any container starts and before `just secrets-bootstrap`, check out the
pinned commit, restore the data, then run `just deploy --no-wait`.

With an external PostgreSQL or Valkey (`GROOVEMAP_POSTGRES=external`, `GROOVEMAP_VALKEY=external`),
that server's backups, upgrades, restarts and monitoring belong to its operator, and the
PostgreSQL row above is their evidence to record. This stack neither backs it up nor measures
its disk. See [Existing PostgreSQL and Valkey](homelab.md#existing-postgresql-and-valkey).

## Catalog reset

A full reset of imported data with one fresh ingest is a separate, operator-approved procedure:
see [Catalog reset and fresh ingest](catalog-reset.md).

## One-time data migrations

The retained scripts default to read-only counts and require `--apply` to
mutate data:

```bash
scripts/cleanup-implausible-years.sh
scripts/compute-label-stats.sh
scripts/migrate-master-year-to-int.sh
```

Before approval, review the script, target, backup, affected-record count,
expected duration, validation query, and rollback. CI never invokes mutation.

## Promoted extraction rules

`discogs-ingestion` owns the editable extraction rules. ADR 0005 assigned this
ownership to it, retiring the combined `catalog-ingestion` repository. Deployment
carries the runtime copy and `config/provenance.json`, which records the producer
commit and source/promoted hashes. Update them together from a reviewed producer
commit; `scripts/check-images.py` rejects a mismatched promoted hash.

## Environment changes

The following operations require explicit approval because they change live
state:

- `just smoke`, `just smoke-infra`, `just smoke-media`, `just smoke-erasure`, `just smoke-released`, `just smoke-released-fixture`, `just smoke-pg-upgrade`, or `just down`;
- `just pg-upgrade run`, `cutover` or `rollback` ([PostgreSQL 18 to 19 upgrade](postgres-upgrade.md));
- `docker compose up`, `restart`, `stop`, `down`, or `scale`;
- database restore, vacuum policy changes, queue deletion, or cache flush;
- data migration with `--apply`;
- a `force_reprocess` extraction trigger, including the media backfill above;
- secret rotation;
- performance testing.

Capture a pre-change snapshot, exact commands, image digests, validation
results, and rollback outcome in the maintenance record.

`just smoke-erasure` starts its own disposable Compose stack (own project
name, own subnet), registers a throwaway account, exports and erases it, and
asserts the ADR 0010 export and deletion claims hold across PostgreSQL,
Neo4j, and Valkey before tearing the stack and its volumes down. It needs an
operator-approved `.env` with every `*_IMAGE` variable pinned to an approved
digest, the same requirement `just smoke-media` has. See
[The erasure and export assertion](testing-guide.md#the-erasure-and-export-assertion)
for what it seeds, asserts, and its optional `SMOKE_ERASURE_*` knobs.
`just check` and CI never run it.

## Review checklist

- [ ] Repository gate passes.
- [ ] Every internal image uses its owning repository name and a manifest digest.
- [ ] Infrastructure images remain digest-pinned.
- [ ] Base and production Compose renders were reviewed.
- [ ] No secret, `.env`, auth, volume, backup, or performance artifact is staged.
- [ ] Backup and rollback evidence exists for stateful changes.
- [ ] The operator approved the exact target and action.
- [ ] Post-change health and application behavior were verified.
