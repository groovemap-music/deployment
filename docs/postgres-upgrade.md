# PostgreSQL 18 to 19 upgrade (dedicated stack)

This runbook moves an existing dedicated-stack install from `groovemap-music/postgres` v18.6.1
(PostgreSQL 18.6) to v19.0.3 (PostgreSQL 19.0). A PostgreSQL 19 server cannot start on a PostgreSQL 18
data directory, so the data directory has to be upgraded once, in a maintenance window.

It applies when PostgreSQL is the stack's own container (`GROOVEMAP_POSTGRES` unset or `local`). An
external PostgreSQL (`GROOVEMAP_POSTGRES=external`) is upgraded by its own administrator, and the
recipe refuses to run against one. lux's shared server is moved separately.

**Method (operator decision 2026-11-29).** `pg_upgrade --copy` reads the PostgreSQL 18 volume and
writes a new, empty volume. The user data in the 18 cluster is not modified. The 18 volume is still
mounted read-write, because the old server has to run: the recipe starts and stops it once under v18.6.1
for its snapshot, and `pg_upgrade --copy` starts and stops it again. Each start and stop writes the
server's own bookkeeping files (`postmaster.pid`, `pg_control`, WAL, a shutdown checkpoint, log
files). Every step that only reads the volume mounts it read-only. The cluster stays startable under
v18.6.1: rolling back means pinning v18.6.1 again and attaching it. The rehearsal proves it on every run:
v18.6.1 restarts on the 18 volume after the upgrade with the same catalog, row counts and probe.
`pg_dumpall` with the PostgreSQL 19
client, restored into a new volume, is the fallback. Only the two reviewed images run, by digest
(`ghcr.io/groovemap-music/postgres@sha256:7887f036…ae10` for v18.6.1, `@sha256:58daa945…b5d4` for
v19.0.3). The old binaries reach the v19.0.3 container through a scratch volume, filled with
`cp -a /usr/local` from v18.6.1. No image is built, published or added as a build context. The same
layout carried a PostgreSQL 18 data directory across in groovemap-music/postgres PR #7
(`collation-proof.sh`): text order, index order, amcheck, pgvector rows and HNSW results were identical.

## The check `just deploy` makes

The reviewed `POSTGRES_IMAGE` is v19.0.5, and `just env-init` writes it into an existing `.env`.
The upgrade itself still runs v19.0.3, the image whose pgvector (0.8.7) matches what the 18 cluster holds, and its
extension check and rehearsal were proven with that pair. v19.0.5 ships pgvector 1.0.0, so after the cutover
follow [the pgvector update](release-records.md#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded): back up, let
`just env-init` and `just deploy` move the image, then run `ALTER EXTENSION vector UPDATE` in each database that has the extension, and
check it reads 1.0.0. The update has no downgrade script.
Before it starts anything, `just deploy` renders the stack (`POSTGRES_DATA_VOLUME` and the override
applied) and compares the major of the `postgres` image in that render (the image's `PG_MAJOR`) with
the `PG_VERSION` of the data directory it mounts. It reads the volume, or the directory a relocated
install binds, in a throwaway container with a read-only mount and no network.

| Data directory | Image | `just deploy` |
| --- | --- | --- |
| PostgreSQL 18 | PostgreSQL 19 | stops with exit 3 and points here |
| PostgreSQL 19 | PostgreSQL 18 | stops with exit 3 and points here |
| none (no volume, or an empty one) | either | goes on; PostgreSQL initialises it |
| same major | | goes on |

It also stops when it cannot tell: the stack does not render, Docker does not answer, the image does
not pull, or the directory cannot be read. An external PostgreSQL is not checked.

Only `just deploy` makes this check. A bare `docker compose up` replaces the `postgres` container
with the image `.env` names; PostgreSQL then refuses to start on the other major's data, and stays
down until the image or the volume is put back. So between `just env-init` and the cutover, use
`docker compose stop` and `start`, as the steps below do, never `up`. To keep the stack on
PostgreSQL 18 for longer, run `just pg-upgrade rollback` (add `--dev` on the development stack): it
sets `POSTGRES_DATA_VOLUME=postgres_data` and the v18.6.1 `POSTGRES_IMAGE`. `just env-init` moves
the image to v19.0.5 again each time you run it (it rewrites every `*_IMAGE` line, whatever `cutover` or `rollback` set),
so after a rollback run `just deploy` without it, or the PostgreSQL 19 image meets the 18 volume and `just deploy` stops with exit 3. `just pg-upgrade run` does not depend on the image
`.env` names: it runs the two reviewed digests itself.

The check judges only the volume the stack selects. It does not notice that you selected an empty
one while the other holds your data, so leave `POSTGRES_DATA_VOLUME` to `cutover` and `rollback`.

## The two volumes

| Compose volume | Docker volume | Holds | After cutover |
| --- | --- | --- | --- |
| `postgres_data` | `<project>_postgres_data` | the PostgreSQL 18 data directory, as every install so far has it | kept for the rollback, until you delete it: its user data is not modified (only the old server's start and stop write its own bookkeeping files) |
| `postgres19_data` | `<project>_postgres19_data` | the PostgreSQL 19 copy `just pg-upgrade run` writes | the live data directory |

`POSTGRES_DATA_VOLUME` in `.env` selects the volume that `postgres` mounts. Unset, it is
`postgres_data`. Compose renders only these two values and creates only the volume `postgres` mounts.
`just pg-upgrade cutover` sets `POSTGRES_DATA_VOLUME=postgres19_data` and the v19.0.3 `POSTGRES_IMAGE`.
`just pg-upgrade rollback` puts both back. The external-PostgreSQL overlay mounts neither volume, and
`just deploy` refuses to switch a project to an external server while either volume exists.

**A relocated install** (`docker-compose.override.yml` binding `postgres_data` to a host directory,
the groovemap-homelab skill's `override-storage.yml`) needs its own empty directory for
`postgres19_data` before the upgrade. Uncomment the `postgres19_data` block in that example and point
it at a new directory. The recipe creates the volume with the driver and options the override
declares. Never point both volumes at one directory.

## Downtime and disk

Measured with `just smoke-pg-upgrade` (below) on 2026-11-30, at two fixture sizes: `--rows 2000`
(a 0.07 GiB data directory, practically the bare schema) and `--rows 300000` (2.54 GiB: 107 tables, 488
B-tree indexes, 2,099 catalog entries; extensions after the upgrade: vector 0.8.7, pg_stat_statements
1.13, pg_trgm 1.6). Both runs passed every check. The host was an Apple-silicon Mac, with colima (an
aarch64 VM, 6 CPUs, 16 GiB) running the amd64-only images under emulation. CPU-bound steps are
therefore slower than on an amd64 host, and the 2.54 GiB fixture fit in the VM's page cache, so its
disk steps ran faster than a 252 GB data directory can.

| Step | 0.07 GiB | 2.54 GiB | Per GiB (fit) | About 252 GB (method below) |
| --- | --- | --- | --- | --- |
| Backup: `pg_dumpall`, PostgreSQL 19 client (in the window) | 5.1 s | 29.0 s | 9.7 s | 38 min |
| `just pg-upgrade run` preflight (state, `du`, disk) | 0.3 s | 0.3 s | ~0 | 1 min |
| Snapshot of the 18 cluster (catalog, exact row counts) | 2.9 s | 3.9 s | 0.4 s (cached) | 9 min (read-bound) |
| initdb on the new volume, 18 binaries copied | 5.5 s | 5.7 s | ~0 | 6 s |
| `pg_upgrade --check` | 8.0 s | 6.3 s | ~0 | 8 s |
| `pg_upgrade --copy` | 20.0 s | 20.3 s | 0.1 s (cached) | 17 min (read and write-bound) |
| Verification: start, `update_extensions.sql`, `vacuumdb --missing-stats-only` | 4.2 s | 4.1 s | ~0 | 1 min |
| Verification: catalog and exact row counts on 19 | 1.3 s | 2.0 s | 0.3 s (cached) | 9 min (read-bound) |
| Verification: amcheck `bt_index_parent_check(heapallindexed)` | 1.0 s | 16.6 s | 6.35 s | 25 min |
| schema-init on the new volume | 35.1 s | 34.8 s | ~0 | 35 s |
| **`just pg-upgrade run`, total** | **78.5 s** | **94.2 s** | | **about 63 min** |
| Cutover: `cutover`, postgres up on 19 | 6.2 s | 6.2 s | ~0 | seconds, plus `just deploy` |
| Rollback: stop, `rollback`, postgres up on 18 | 6.6 s | 6.6 s | ~0 | seconds, plus `just deploy` |
| Fallback: restore of the dump into a new 19 volume | 5.3 s | 227.5 s | 90 s | about 5.9 h |

**Downtime.** About 1 h 40 min for a 252 GB install: the backup (38 min), `just pg-upgrade run` (about
63 min), then `just deploy`. The upgrade itself is the `--copy` (17 min). Most of the rest is
verification: two exact row counts and amcheck, which reads every B-tree index and the heap it
indexes. On an NVMe disk sustaining 1.5 GB/s, the copy and the counts take about a third as long,
and the run drops to about 40 min (amcheck's 25 min is CPU-bound). The dump/restore fallback takes
about 6.5 h (dump plus restore), because the restore loads every row and rebuilds every index, the
HNSW index included.

**Extrapolation to about 252 GB (234.7 GiB).** For each step, the two measured points give a fixed part
`a` (the schema has the same 2,099 objects at both sizes) and a per-GiB part `b`, from
`t(S) = a + b × S`. The 252 GB column is `a + b × 234.7`, with one correction. Steps that read or write
the whole data directory (the copy, both row counts, amcheck's reads) ran from the page cache at
2.54 GiB, so their measured `b` is far too low. For those, `b` is at least the bytes moved divided by
a sustained disk rate, assumed to be 500 MB/s: the copy reads and writes 252 GB (17 min), and each
count reads up to 252 GB (8.4 min, rounded to 9). amcheck uses its measured, CPU-bound 6.35 s/GiB,
which is larger than its read floor. The dump and the restore use their measured slopes (CPU-bound
under emulation, so upper bounds). Re-measure before the window: time a large sequential read on the
disk that holds the volumes and put your rate in place of 500 MB/s, then run
`just pg-upgrade run --check-only`, which times the preflight and `pg_upgrade --check` on the real data.

**Disk.** The copy needs the 18 data directory's size again, plus 10% (at least 2 GiB) for WAL and
statistics written during verification: about 278 GB free for a 252 GB install, on the filesystem
that holds `postgres19_data` (Docker's data root unless the override moves it). The recipe measures
both before it starts and refuses if there is not enough. Both volumes exist until you delete the 18
one, so plan for 2 × 252 GB in that period.

## Before the window

1. **Read this runbook and the recipe's refusals** (`just pg-upgrade run --help`).
2. **Disk.** Free space as above. On a relocated install, create the `postgres19_data` directory and
   add it to the override (see The two volumes).
3. **The image pins.** `just status` shows the running `postgres` image. It must be v18.6.1. An
   older 18 image is upgraded to v18.6.1 first: set its digest, from the
   [release log](release-records.md#promotion-of-postgres-v1861-2026-11-09), as `POSTGRES_IMAGE` after
   `just env-init`, which writes v19.0.5, and then deploy.
4. **Optional dry run.** In a short stop, `just pg-upgrade run --check-only --backup-record <file>`
   runs every refusal and `pg_upgrade --check`, copies nothing, and removes the empty volume it made.

## Steps

Every step below changes the environment. Run them only with the operator's approval for that
environment and window (`docs/maintenance.md`, Environment changes). The commands assume the
production overlay. Use the same Compose files as `just deploy`: once it has run in production,
`.env` already sets `COMPOSE_FILE`; otherwise pass `-f docker-compose.yml -f
docker-compose.prod.yml`, plus `-f docker-compose.override.yml` when you have one. On the development
stack, add `--dev` to every `just pg-upgrade` command.

1. **Announce the window** and record the current state: `just status`, `just recovery-manifest`.
2. **Stop everything that writes, keep PostgreSQL up for the backup:**

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml stop
   docker compose -f docker-compose.yml -f docker-compose.prod.yml start postgres
   ```

   Pause anything outside Compose that writes to it (Cronduit's similar-artists job, the monthly
   embeddings run).
3. **Back up and record it** (`docs/maintenance.md`, Backups and restore drills). The dump below also
   serves the fallback. It uses the PostgreSQL 19 client, run from the v19.0.3 image on the stack's
   network, with the password read from the secret file inside the container:

   ```bash
   docker run --rm --network <project>_groovemap \
     -v "$PWD/secrets/postgres_password.txt:/run/secrets/pw:ro" --entrypoint sh \
     ghcr.io/groovemap-music/postgres@sha256:58daa94571f78c5a787a5bf5be7f1e54f50b64637265ddfa5ee887d2236ab5d4 \
     -c 'PGPASSWORD="$(cat /run/secrets/pw)" exec pg_dumpall -h postgres -U "$0"' "$(cat secrets/postgres_username.txt)" \
     | gzip > /backups/groovemap-pg18-$(date -u +%Y%m%dT%H%MZ).sql.gz
   sha256sum /backups/groovemap-pg18-*.sql.gz
   ```

   Then write the record, outside this checkout, one `key: value` per line. The recipe refuses a
   record that lacks a field, or one whose timestamp is earlier than the last stop of any service
   that writes to PostgreSQL:

   ```text
   tool: pg_dumpall (PostgreSQL 19.0 client, postgres v19.0.3 image)
   timestamp: 2026-12-01T02:30:00Z
   size: 41 GB
   checksum: sha256:<the sha256sum above>
   location: /backups/groovemap-pg18-20261201T0230Z.sql.gz
   ```

4. **Stop PostgreSQL:** `docker compose -f docker-compose.yml -f docker-compose.prod.yml stop postgres`.
5. **Upgrade:** `just pg-upgrade run --backup-record /backups/groovemap-pg18-20261201T0230Z.record`.
   It prints each stage and stops at the first problem.
   - Refusals (exit 2) change nothing: something that uses PostgreSQL is still running, or a running
     container mounts the 18 volume; the backup record is missing, incomplete or older than the last
     stop of a service that writes; `PG_VERSION` is not 18, or the 18 cluster was not shut down
     cleanly; `postgres19_data` exists and is not empty; or there is not enough disk.
   - It then starts v18.6.1 on the 18 volume with no network and snapshots it: the schema catalog,
     an exact row count of every table, the extensions. It runs `initdb` on the new volume with
     the 18 cluster's encoding, locale provider, locales, checksum setting and install user. Then
     `pg_upgrade --check`, and only if that passes, `pg_upgrade --copy`. `pg_hba.conf`,
     `pg_ident.conf` and `postgresql.auto.conf` are carried over.
   - It starts v19.0.3 on the new volume with no network and verifies: the server is 19.0;
     `update_extensions.sql` (when pg_upgrade writes one) has run and every extension, `vector` and
     `pg_stat_statements` included, is at the version the image ships; `vacuumdb --all
     --analyze-in-stages --missing-stats-only` has rebuilt the planner statistics pg_upgrade did not
     carry (PostgreSQL 18 and later carry most of them); the catalog and every table's row count equal
     the snapshot (the Discogs tables and the `musicbrainz` schema among them); and amcheck's
     `bt_index_parent_check(index, heapallindexed => true)` is clean on every B-tree index. The run
     prints how long amcheck took.
   - Last, it runs `schema-init` through Compose on the new volume and the v19.0.3 image (this
     starts neo4j and the collector if they are stopped), then stops `postgres` again.
   - A failure after the copy (exit 1) leaves the user data in the 18 volume unmodified and `.env` pointing at it. The
     message names the new volume to inspect and remove before a retry. Never run the
     `delete_old_cluster.sh` that pg_upgrade leaves in the new volume.
6. **Cut over:** `just pg-upgrade cutover`, then `just deploy`. Check with `just status` (postgres on
   v19.0.3, or v19.0.5 if you ran `just env-init` between the cutover and the deploy, which is safe: the
   data directory is the same major, so the deploy check passes and the 19 cluster starts on either image; healthy) and `docker compose ... exec postgres psql -U <user> -d groovemap -c 'SHOW server_version'`.
   Resume the jobs you paused in step 2. The cluster still holds pgvector 0.8.7: once it runs on v19.0.5, follow
   [the pgvector update](release-records.md#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded), which needs that
   server running and has no downgrade script, so take the backup first.
7. **Afterwards.** Keep the 18 volume (see below). Take a fresh backup of the 19 cluster once the
   stack is back. The rehearsal records that one written row is lost on rollback; every write after
   cutover is in the same position.

`just deploy` and `docker compose` read `POSTGRES_DATA_VOLUME` and `POSTGRES_IMAGE` from `.env`.
A shell variable of either name overrides `.env`, so `cutover` and `rollback` refuse while one is set.

## Rollback

Roll back when PostgreSQL 19 misbehaves after cutover and the fix is not quick. Rolling back loses
every write made on PostgreSQL 19 since cutover: accounts, collections and identity ledger changes,
admin audit entries, imported data. The 18 volume holds the state at step 4 and nothing later. Export
anything that has to survive first (the `pg_dumpall` above, run against the 19 server, can be restored
selectively).

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml stop
just pg-upgrade rollback       # POSTGRES_DATA_VOLUME=postgres_data, POSTGRES_IMAGE=v18.6.1
just deploy
```

`rollback` refuses unless the 18 volume still holds PostgreSQL 18 data. The 19 volume is kept, so a
later `cutover` would start from the old copy, not from the state at the rollback. Remove it (`docker
volume rm <project>_postgres19_data`) before a fresh `just pg-upgrade run`. The rehearsal checks the
rollback every time: v18.6.1 starts on the 18 volume with the same catalog, row counts and probe as
before the upgrade, and the row written on 19 is gone.

### When the PostgreSQL 18 volume may be deleted

Delete `postgres_data` only when all of these hold. After it is gone the only way back is a restore.

- The stack has run on PostgreSQL 19 for at least one full cycle of its scheduled work: a nightly
  similar-artists window, a Discogs import, and the monthly embedding refresh if you run it.
- A backup of the 19 cluster exists and a restore drill passed (`docs/maintenance.md`, Backups and
  restore drills).
- You have decided not to roll back: from this point a rollback would discard more writes than the
  restore would.

Then delete it: `docker volume rm <project>_postgres_data`, or empty its directory on a relocated install.
`POSTGRES_DATA_VOLUME=postgres19_data` stays in `.env` from then on.

## Fallback: dump and restore

Use this instead of `pg_upgrade` when:

- `pg_upgrade --check` fails for a reason that cannot be fixed in the 18 cluster (an incompatible
  data type or extension, a locale the new image cannot provide);
- the verification after the copy fails again on a retry and the cause is not in the procedure; or
- the copy cannot get its disk (the 252 GB copy plus margin) but the dump can be written elsewhere.

It is slower: a restore loads every row and rebuilds every index, the HNSW index included, where
`pg_upgrade --copy` copies relation files. The rehearsal measures both (table above). Neither path
modifies the user data in the 18 volume (the dump only reads it through the running server), so the
same rollback applies.

1. Steps 1 to 4 above. The step 3 dump is the input (made with the PostgreSQL 19 client).
2. Start an empty PostgreSQL 19 on the new volume. The image's entrypoint runs `initdb` with the
   stack's settings:

   ```bash
   POSTGRES_DATA_VOLUME=postgres19_data POSTGRES_IMAGE=ghcr.io/groovemap-music/postgres@sha256:58daa94571f78c5a787a5bf5be7f1e54f50b64637265ddfa5ee887d2236ab5d4 \
     docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps --wait postgres
   ```

   `--wait` returns on the compose healthcheck, which probes over TCP (`-h localhost`), so it passes only once the
   final server runs. Do not replace it with a probe over the local socket: on an empty volume the entrypoint first
   starts a temporary server that listens on the socket only, runs its init and stops it, and a restore started
   then is cut off when it stops.

3. Restore into the `postgres` database: `gunzip -c <dump> | docker compose ... exec -T postgres psql -X -U <user> -d postgres`.
   The dump creates the install user and the `groovemap` database, which the entrypoint has already
   made. Those two `already exists` errors are expected; any other error is not.
4. Check the restore: compare `SELECT count(*)` of the Discogs tables and the `musicbrainz` tables
   with the 18 cluster. The rehearsal compares every table.
5. `docker compose ... stop postgres`, then `just pg-upgrade cutover` and `just deploy`, as in step 6.

## The rehearsal: `just smoke-pg-upgrade`

`scripts/rehearse_pg_upgrade.py` runs the whole procedure on a disposable stack. It uses its own
Compose project (`groovemap-pg-upgrade-smoke`), `config/validation.env` with v18.6.1 and the reviewed
database-schema image, no published ports, no secrets. `docker-compose.pg-upgrade-smoke.yml` preloads
`pg_stat_statements` as the production overlay does, and gives every service it starts a Compose-generated
container name, so it cannot collide with a stack on the same host. Everything it creates carries its project label
and is removed by label on every exit:

1. v18.6.1 on a fresh `postgres_data`, `schema-init` (the real schema), then the fixture
   (`scripts/pg-upgrade-rehearsal-seed.sql`, scaled by `--rows`): Discogs artists, labels, masters and
   releases through the real tables (their triggers fill the full-text side tables), MusicBrainz
   artists and releases, halfvec(128) embeddings with the ADR 0013 HNSW index, and a text table under
   btree, `lower()` and trigram indexes with mixed scripts.
2. The backup as in step 3: `pg_dumpall` with the PostgreSQL 19 client, and its record.
3. The stack stopped, then `scripts/pg_upgrade.py run`, the recipe itself, unchanged.
4. Cutover. PostgreSQL 19.0 runs, the probe (`scripts/pg-upgrade-rehearsal-probe.sql`: text order by
   sort, `lower()` and index, trigram and full-text hits, vector rows and HNSW nearest neighbours) is
   unchanged, and one row is written.
5. Rollback. v18.6.1 runs on the 18 volume with the same catalog, row counts and probe, and the row
   written on 19 is gone.
6. The fallback: the dump restored into a fresh PostgreSQL 19 volume, then the same row counts and probe.

It prints the timing table used above (`--out` writes it as JSON). It is **not wired into CI**. The
upgrade happens once per install, with two fixed, reviewed inputs, and the recipe's decisions
(refusals, order, verification, cutover and rollback) are unit-tested in `just check`
(`tests/deploy/test_pg_upgrade.py`). The rehearsal pulls two amd64 PostgreSQL images, Neo4j and
database-schema, and runs a full upgrade, which adds CI minutes on every change for an operation that
does not change between them. Run it by hand before an upgrade window and whenever
`scripts/pg_upgrade.py`, the two pins or the database-schema pin change. If PostgreSQL major upgrades
become routine, give it a path-filtered workflow like `smoke-homelab.yml`.
