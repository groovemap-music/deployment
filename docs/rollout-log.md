# Rollout log: the maintainers' reference host

This is not part of installing GrooveMap. For that, read [Run GrooveMap in your homelab](homelab.md).

**lux** is the maintainers' own homelab server and GrooveMap's reference installation: the host
the [sizing figures](homelab.md#hardware-and-sizing) were measured on, and the shape the
[homelab smoke](testing-guide.md#lux-regressions-failure-to-regression-test) rebuilds in CI. It
runs GrooveMap with an existing PostgreSQL (TLS, `verify-full`), a dedicated Valkey and
[shared monitoring](homelab.md#shared-monitoring). The maintainers' separate homelab
repository deploys it with Ansible: that repository, not this one, owns lux's checkout, `.env`,
override, secrets and recovery bundles, and pins the deployment commit it runs as `groovemap_ref`.

Each section below is the plan for one upgrade window on lux, and where one ran, its rollout
record. They are kept because the promotion records in [Maintenance](maintenance.md) link to them,
and because they show the order and checks a careful upgrade of a host like lux needs. Commands
such as `homelab-deploy` and the Ansible presets belong to that homelab repository and do not
exist here. The upgrade steps for any other deployment are in
[Upgrading an existing deployment](homelab.md#upgrading-an-existing-deployment).

Lux's own hostnames, addresses and other environment-specific values stay in that homelab
repository. Where a step needs one, this log shows an example value (`example.net` for the
domain, `192.168.1.0/24` for the LAN), and `tests/deploy/test_publication_privacy.py` keeps the
real ones out of this repository.

## Lux upgrade from 6af13ec/160fe7d

A host that installed GrooveMap at deployment `6af13ec` (or `160fe7d`) with mixed stores (an
external PostgreSQL with TLS, a dedicated Valkey) and shared monitoring carried local
workarounds for eight failures. Every fix has regression coverage, with the mapping and Linux
smoke status tracked in the [failure-to-test table](testing-guide.md#lux-regressions-failure-to-regression-test),
including the SQL loader latch and graph completion-marker races found in CI. This procedure never
removes volumes or regenerates secrets. The optional late-import recovery below triggers a full
Discogs reprocess against the existing stores and requires explicit operator approval.

**Ansible owns the deployment checkout and its `.env` and override.** Make the release and
configuration changes in the Ansible-managed deployment; do not edit those managed files by hand
or run `env-init` in a way that overwrites Ansible-owned values. Keep the existing secrets and
host settings; `EXTERNAL_POSTGRES_SSLMODE` remains `verify-full`.

**Snapshot first; do not interrupt an active import.** Before changing the checkout or running an
update, have Ansible capture a read-only baseline: deployed commit, effective configuration and
image pins, current service/container identities, `just status`, the Discogs gate and queue state,
and `just recovery-manifest`. Keep the existing extractor and consumer image IDs until an operator
chooses a bounded rollout. Do not run a broad Ansible deployment or Compose update while the
import is active. In a bounded, operator-approved window, promote both Discogs consumers together:
`tableinator` (SQL loader) and `graphinator` (graph enricher) to their reviewed v0.4.0 pins. Keep
the extractor and all MusicBrainz image pins unchanged. Keep the old `*_logs` volumes in place; the
updated Compose files mount a per-service tmpfs at `/logs` and never delete those volumes. Apply the
mount change in the same bounded maintenance window after the import has completed, because Compose
recreates services when it applies the new mounts. Do not interrupt the active import to roll out
this change.

Remove the local mitigations from the Ansible role only after the updated checkout passes the
verification below:

- **The store-check network attach.** The example override
  (`skills/groovemap-homelab/assets/override-external-store-network.yml`) now attaches
  `store-check-postgres` and `store-check-valkey` along with the app clients. Take the example's
  service list; a check that cannot resolve the store now names the store, host, service and
  networks.
- **The collector config workaround.** The collector loads the read-only config file mounted at
  `/etc/otelcol-contrib/config.yaml`; its command and healthcheck both validate that same file, and
  endpoint values are substituted from the container environment. Drop any `configs.content` or
  healthcheck override.
- **A `uv` install.** Operator recipes (`deploy`, `env-init`, `discogs-import-status`,
  `status`, `recovery-manifest`, the embeddings steps) run on `python3` 3.10 or newer when `uv` is
  absent; exit codes 0, 3 and 2 pass through unchanged. `uv` is for maintainers.
- **`SOURCE_DUMP_ID` and `SOURCE_DUMP_DATE` values.** Rendering and `up` no longer need them; only
  `just embeddings-run` does.
- **Exporter and secret ownership workarounds.** Every service that reads a 0600 secret runs as the
  owner of `secrets/`, so a `chown`/`chmod` of the derived Valkey exporter password or a `user:`
  override on an exporter is no longer needed.
- **A hand-written Discogs latch or a gate you stopped waiting on.** discogs-sql-loader v0.3.0
  did not write the completion latch. v0.4.0
  and the reviewed v0.4.5 (`sha256:dc74e541b444a943f0e155fc07dd779047ab74f892e9074478eee954e0fe434f`; never v0.4.1, which closes healthy consumers) write it when they
  receives the extraction-complete signals. It cannot recreate a missing latch if v0.3.0 already
  acknowledged those signals; an empty queue is not evidence of completion. Keep the gate
  fail-closed, do not restart the extractor or insert a latch row manually. The
  `discogs-graph-enricher` v0.3.0 image also has a CI-discovered concurrency race that can leave
  its durable completion marker at 2/4 after all queues drain. Promote the reviewed graph-enricher
  v0.6.1 pin (`sha256:0e24f5dc94a6f5d58da35cfe351b877f137e6d928f0b485c4eb64ca22513c1ee`; v0.4.0 carried the fix) together
  with the SQL loader v0.4.5 pin; the combined Linux smoke passed the full gate on the v0.4.0
  pins (the run on v0.4.5 and v0.6.1 is recorded in the [promotion record](release-records.md#promotion-of-the-reset-release-set-2026-11-05)). A pin-only upgrade
  still cannot recreate signals already acknowledged by v0.3.0. See
  [late Discogs recovery](#late-discogs-recovery).
- **A manual wait for the RabbitMQ DLQ initializer.** `up --wait` now succeeds: the queue services
  depend on `rabbitmq-dlq-policy-init` completing successfully.

**New `.env` keys** (all optional; see [Configuration](configuration.md)):

| Key | Purpose |
| --- | --- |
| `GROOVEMAP_MONITORING` | `local` (default) or `shared`; see [Shared monitoring](homelab.md#shared-monitoring) |
| `SHARED_VICTORIA_METRICS_URL`, `SHARED_VICTORIA_TRACES_URL` | Required with `shared`: where the collector writes |
| `SHARED_GRAFANA_URL`, `SHARED_NODE_EXPORTER_ADDRESS`, `SHARED_CADVISOR_ADDRESS` | The console's and collector's view of the shared services |
| `EXTERNAL_POSTGRES_EXPORTER_ADDRESS` | `host:port` of the exporter that watches an external PostgreSQL |

For an unmanaged deployment, `just env-init` appends any missing keys under a comment and keeps
every other line. On lux, add needed values through Ansible's managed configuration; do not run
`env-init` against the Ansible-owned `.env`.

**Verify.**

1. Have Ansible capture the read-only config and identity baseline above, then update the
   deployment checkout. Preserve the existing `.env`, override and secrets; do not regenerate
   secrets or replace host-specific values.
2. Choose and approve a bounded rollout of both Discogs consumers: `tableinator` and `graphinator`
   at the reviewed v0.4.0 pins. Keep the extractor and MusicBrainz pins unchanged, and do not run
   the full deployment while Discogs is active.
3. After the import is complete and the operator chooses the maintenance window, apply the
   remaining deployment changes through Ansible. Preflight reports each effective store and
   monitoring decision and stops before changing anything on a setting it cannot honour.
4. `just status` (read-only; exit 0, or 2 when Docker or a setting cannot be read) lists the
   effective store and monitoring decisions with their sources, the services that are shared or
   external rather than missing, the reviewed image digests and the Discogs gate. Exit 3 from
   `just discogs-import-status` means the import is still in progress, not an error.
5. Check the Lux gate with `just discogs-import-status --prod -f docker-compose.override.yml`.
   Exit 0 means complete, exit 3 means importing, and exit 2 means the result cannot be
   determined. Exit 3 is normal progress; exit 2 is not evidence of completion, so keep
   MusicBrainz gated and report the problem.
6. If v0.3.0 already acknowledged the extraction-complete signals, or the graph marker is partial
   despite drained queues, keep the gate closed. Do not restart the extractor or insert a latch or
   marker row. Follow the operator-controlled [late Discogs recovery](#late-discogs-recovery)
   procedure only after its preconditions are met.
7. `just recovery-manifest`, then keep the listed files in an encrypted bundle, and check the
   [shared PostgreSQL checklist](maintenance.md#shared-postgresql-checklist).

### Late Discogs recovery

This is an operator-controlled **full new Discogs pass**, not a latch repair or a replay of only
the missing terminal messages. Use it only after a read-only baseline is captured, the recovery
bundle is encrypted, storage and database headroom are confirmed, the extractor is idle, the new
loader and graph-enricher consumers are healthy, and the operator explicitly approves the write.
Ansible remains the source of truth for the checkout, `.env`, and override. Keep MusicBrainz
disabled throughout.

Use the authenticated Catalog API admin endpoint `POST /api/admin/extractions/trigger` with the
JSON body `{"source":"discogs"}`. Catalog API v0.6.0 routes this through the supported
`discogs-ingestion` trigger with `force_reprocess=true`, records the extraction and audit entry,
and returns `202` when accepted. The producer returns `409` if an extraction is already running;
stop and re-check state instead of retrying concurrently. Do not use it on a graph that already holds the version: `graphinator` skips post-import maintenance
for a version already stamped as maintained (`_is_extraction_maintained`, "Post-import maintenance already stamped for this
version — skipping"), so its statistics, stub cleanup and removed-record marking would not run again for it. Do not call container restart commands,
write latch or marker rows, replay broker messages manually, or delete volumes to manufacture a
fresh run.

A forced reprocess creates new producer state and may download and process the selected dump
again. It is not a queue-only replay and its duration is not bounded by the missing-latch failure.
After it finishes, verify the single SQL latch row for the selected version contains all four
signals (`artists`, `labels`, `masters`, `releases`) and a non-null `refreshed_at`, all four durable
graph completion markers are present, and queues are drained. Then require
`just discogs-import-status --prod -f docker-compose.override.yml` to exit 0 before enabling
MusicBrainz. Exit 2 or 3 keeps MusicBrainz off and the gate authoritative.

A `grafana_data` volume created earlier needs the one-time re-own in
[Grafana now runs as your user](homelab.md#grafana-now-runs-as-your-user). Existing `*_logs` volumes are
left untouched; the updated Compose files use UID-owned `/logs` tmpfs after the bounded deploy.

## Lux upgrade: schema-init v0.6.3, SQL loader v0.4.4, graph enricher v0.6.0

> **Superseded in part.** The reviewed set is now the one in
> [Lux reset: the release set on a fresh database](#lux-reset-the-release-set-on-a-fresh-database):
> loader `v0.4.5`, enricher `v0.6.1` (`v0.4.4` and `v0.6.0` are rollback targets). After `schema-init`, stage them as in
> [the staged window](#lux-upgrade-sql-loader-v044-and-graph-enricher-v060-staged-after-schema-v063):
> `tableinator` first, `graphinator` only on its own go-ahead, so do not run step 6 as written
> (it recreates `graphinator` and `explore` together).

Applies to the stalled first Discogs load. It extends the bounded `tableinator` plus `graphinator`
window described in [Lux upgrade from 6af13ec/160fe7d](#lux-upgrade-from-6af13ec160fe7d). It needs
explicit operator approval for the window and, separately, for the homelab re-pin. Nothing here
has been run on lux by this repository.

**Read first.**

- **Do not run the homelab GrooveMap playbook for this window.** After it moves the checkout it
  runs `scripts/env-init.py`, which rewrites *every* `*_IMAGE` line to this repository's reviewed
  digests (there is no per-image setting), and then `bash scripts/deploy.sh --no-wait --no-admin`,
  a full production `up`. That would re-run `schema-init` with `tableinator` still writing and
  recreate every service whose rendered configuration differs. The steps below move the checkout
  and `.env` by hand and start nothing until the stopped-writer steps. The playbook's
  `groovemap_ref` (in `playbooks/deploy-groovemap.yml`) must be advanced to the merged commit
  before the playbook runs again; otherwise it checks the old commit out again and `env-init`
  moves the pins back. That re-pin is a separate homelab change and approval.
- `schema-init` `v0.6.3` (lux is on `v0.6.0`) must run with the writers stopped, and **no older
  `schema-init` may run afterwards**. There is no schema rollback: back out a consumer by its pin,
  never by running `schema-init` `v0.5.0`, `v0.6.0`, `v0.6.1` or `v0.6.2` again. **`v0.6.1`,
  `v0.6.2` and SQL loader `v0.4.1` must never be used.** Take the recovery bundle (`just recovery-manifest`)
  before the window.
- **`tableinator` is the only writer to stop** on lux (`musicbrainz-sql-loader` is not running
  there). `api`, `insights` and `dashboard` only read these tables; their `depends_on: schema-init`
  matters only when they start, so leave them running. Readers wait briefly during each
  `ACCESS EXCLUSIVE` key swap. database-schema's
  [Upgrading an existing database](https://github.com/groovemap-music/database-schema/blob/main/docs/architecture.md#upgrading-an-existing-database)
  puts the swap at minutes on a partly loaded database (which is what lux is now: expect
  `schema-init` `v0.6.3` to take minutes, not hours, and treat several quiet minutes with no output
  as normal until step 4's blocked case applies) and tens of minutes on the full 147M-row
  tables; each swap is one guarded transaction per relation that commits or leaves the old key
  whole, and a batch the old key refused is still on the queue.
- **Do not run the window between 08:00 and 10:00 UTC.** The nightly `pg-backup` and
  `groovemap-ops` dumps hold locks that would block the swap and queue readers behind it. Before
  step 3, confirm no dump is running (see step 2).
- **Do not run `just deploy`, a plain `docker compose up`, or the playbook during the window.**
  Compose recreates every service whose rendered configuration differs and starts an exited
  one-shot such as `schema-init` again on every `up`. `up` with a named service and `--no-deps`
  touches only what you name. Recreating a service does not recreate its dependents (checked with
  Compose 5.6.1), so a plain `up` would not cascade from `schema-init`, but it would run it while
  `tableinator` is up.
- **Do not restart the extractor and do not recreate unrelated services.** Record the extractor's
  container ID and start time before, and compare after.
- `explore` (graph-explorer `v0.3.1`) is recreated in the window too. It only reads, and it does not
  touch the load.
- **Neo4j is restarted in this window**, with the budget from homelab's `docs/guides/groovemap.md`
  (step 5a). That is the only change to a service outside this repository's four image pins, and it
  is applied by hand: do not run the homelab playbook.

**Commands.** Run them as the operator account in the install directory (`<install-dir>`). Lux sets `COMPOSE_FILE` in `.env` to
`docker-compose.yml:docker-compose.prod.yml:docker-compose.external-postgres.yml:docker-compose.override.yml`
(no shared-monitoring overlay), so use plain `docker compose` and write no `-f` list.
`just discogs-import-status --prod -f docker-compose.override.yml` resolves to the same four files.

1. **A rendered Compose file contains every secret in clear text** (`JWT_SECRET_KEY` and the
   PostgreSQL, Neo4j and RabbitMQ passwords appear on lux). Never write a render into the checkout
   (mode 755) or paste one into a ticket or a chat. Keep every working file in a private directory
   outside the repository, and delete it in step 8:

   ```bash
   umask 077
   W="$(mktemp -d /tmp/gm-window.XXXXXX)"
   docker compose config --format json > "$W/before.json"
   docker ps --format '{{.Names}} {{.ID}} {{.Image}}' | sort > "$W/before.txt"   # names, IDs, images only
   docker inspect -f '{{.State.StartedAt}}' groovemap-extractor-discogs > "$W/extractor-startedat.txt"
   ```

   Then move the checkout and `.env` without starting anything:
   `git fetch origin && git checkout --detach <merge commit>`, then `python3 scripts/env-init.py`.
   `env-init` rewrites only the `*_IMAGE` lines and starts nothing. It keeps the previous file as
   `.env.<timestamp>.bak` in `<install-dir>`, with the same mode as `.env` (0600 on lux). Treat that
   backup as a secret-bearing file: leave it in place at 0600 until the window is verified (it holds
   the old pins, which are your rollback record), never copy or paste it, and then have the operator
   decide whether to keep or delete it. Confirm with `ls -l .env .env.*.bak`.

   Compare the renders without printing a value (before the Neo4j `.env` edit in step 5a, so the
   comparison shows the image pins only). This prints only the names of changed services and
   which top-level keys changed:

   ```bash
   docker compose config --format json > "$W/after.json"
   python3 - "$W/before.json" "$W/after.json" <<'PY'
   import json, sys
   b, a = (json.load(open(f))["services"] for f in sys.argv[1:3])
   changed = {s: sorted(k for k in set(b.get(s, {})) | set(a.get(s, {})) if b.get(s, {}).get(k) != a.get(s, {}).get(k))
              for s in sorted(set(b) | set(a)) if b.get(s) != a.get(s)}
   for s, keys in changed.items():
       print(s, keys)
   print(len(changed), "service(s) changed")
   PY
   ```

   Delete the two render files now: `rm -f "$W/before.json" "$W/after.json"`.

   Lux's checkout is at `568dc3a`, and all eleven `*_IMAGE` pins in lux's `.env` equal that commit's
   reviewed digests (checked read-only by the operator). Between `568dc3a` and this change no
   Compose file, `.env.example` or `scripts/env-init.py` changed: the differences are the four
   image pins (database-schema, SQL loader, graph enricher, graph-explorer) plus the
   publication-hygiene scan, `pyproject.toml` and docs. So the output must be exactly `explore
   ['image']`, `graphinator ['image']`, `schema-init ['image']`, `tableinator ['image']` and
   `4 service(s) changed`. If any other service differs, stop and ask: the next steps would not
   touch it, but a later `up` would. Also record
   `just discogs-import-status --prod -f docker-compose.override.yml --json` (it prints queue and
   latch state, no credentials; save it to `"$W"` only if you want it).
2. Pick a time outside 08:00-10:00 UTC and check no dump holds a lock:
   `SELECT pid, usename, application_name, state, query_start, left(query, 80) FROM pg_stat_activity WHERE datname = 'groovemap' AND (query ILIKE '%pg_dump%' OR application_name ILIKE '%dump%' OR backend_type = 'client backend' AND state <> 'idle');`
   against the shared PostgreSQL, with the operator's read-only access. Only `groovemap-*` readers
   should appear. A running `pg_dump` (the `pg-backup` or `groovemap-ops` job) means wait.
3. Stop the writer: `docker compose stop tableinator`.
4. Run `schema-init` (`v0.6.3`) once, time it (`time`), record the duration for the promotion record, and require exit 0:
   `time docker compose up --no-deps --exit-code-from schema-init schema-init; echo "schema-init exit=$?"`.
   Do not continue on any other value, and never run an older image to retry.
   **If it blocks** (no output for several minutes, and the database-schema estimate above does
   not explain it): look at `pg_stat_activity` and `pg_locks` for the blocker. Do not terminate a
   dump or its backend. Run `docker stop groovemap-schema-init`, leave `tableinator` stopped (its queues hold the
   messages), and retry step 4 after the dump ends; only then continue to step 5. Each relation's swap commits or leaves the
   old key whole, and `schema-init` is idempotent (a converged database skips the swap), so a
   retry resumes safely.
5. Start the loader on the new pin: `docker compose up -d --no-deps tableinator`.
5a. **Restart Neo4j with the resized budget** (homelab `docs/guides/groovemap.md`: 8g heap, 48g page
   cache, 60G container limit). Set the three `.env` keys, recreate `neo4j` only, and wait for it to
   be healthy before touching `graphinator`:

   ```bash
   sed -i -E 's/^NEO4J_HEAP_SIZE=.*/NEO4J_HEAP_SIZE=8g/; s/^NEO4J_PAGECACHE_SIZE=.*/NEO4J_PAGECACHE_SIZE=48g/; s/^NEO4J_MEMORY_LIMIT=.*/NEO4J_MEMORY_LIMIT=60G/' .env
   grep -E '^NEO4J_(HEAP_SIZE|PAGECACHE_SIZE|MEMORY_LIMIT)=' .env
   docker compose up -d --no-deps neo4j
   until [ "$(docker inspect -f '{{.State.Health.Status}}' groovemap-neo4j)" = healthy ]; do sleep 10; done
   ```

6. Recreate the enricher and Explore, only after Neo4j reports healthy:
   `docker compose up -d --no-deps graphinator explore`.
7. Verify the recreation was limited: `docker ps --format '{{.Names}} {{.ID}} {{.Image}}' | sort | diff "$W/before.txt" -`
   shows changed IDs for `groovemap-schema-init`, `groovemap-tableinator`, `groovemap-neo4j`, `groovemap-graphinator` and `groovemap-explore`
   only. The extractor's ID and `StartedAt` (`"$W/extractor-startedat.txt"`) are unchanged, and `api`, `insights` and `dashboard`
   were not recreated.

8. Delete the working files: `rm -rf "$W"; unset W`. They hold container IDs and names only (the
   renders were deleted in step 1), and nothing else in this procedure writes a secret to disk (`schema-init`, `docker stop`, `up` and the status commands write none).

**Checks that the load has resumed.**

- Queue depths fall: `just discogs-import-status --prod -f docker-compose.override.yml` (exit 3
  while importing) lists the eight `groovemap-discogs-{graphinator,tableinator}-*` queues; ready
  and unacknowledged counts should fall between runs, with both consumers attached.
- Dead-letter queues: the same report prints messages in any `.dlq` queue as warnings. They must
  not grow after the window. A growing DLQ is a failure: stop and report it.
- **Sample PostgreSQL wait events (read-only).** Once the queues are draining, take a few samples
  a minute apart with the operator's read-only access (no `pg_terminate_backend`, no setting
  changes), to see what the loader waits on:
  `SELECT wait_event_type, wait_event, state, count(*) FROM pg_stat_activity WHERE datname = 'groovemap' AND backend_type = 'client backend' GROUP BY 1, 2, 3 ORDER BY 4 DESC;`
  Record the output for the promotion record. Lock waits (`wait_event_type = 'Lock'`) that persist
  across samples point at a blocker: look at `pg_locks`, do not terminate anything, and report.
- Both new images are running: `docker inspect -f '{{.Config.Image}}' groovemap-tableinator groovemap-graphinator groovemap-explore`
  show the new digests; `just status` lists the reviewed pins.
- When the import finishes, `loader_extraction_latch` (`loader = 'discogs'`) has all four
  `signals` and `refreshed_at` set, all four Neo4j markers exist, queues are empty, and
  `just discogs-import-status --prod -f docker-compose.override.yml` exits 0. Exit 2 is not
  completion. Until it exits 0, keep MusicBrainz off.

**Rollback of a consumer.** Set its pin back to the digest in
[the promotion record](release-records.md#promotion-of-database-schema-v063-and-discogs-sql-loader-v043-2026-11-04) (or the `.env.<timestamp>.bak` that `env-init` left, which holds what lux actually ran) and recreate only that service with
`up -d --no-deps`. database-schema states that the new shape serves the old loaders unchanged, so
an older service image keeps working (same section as above, "Rolling back is a code rollback").
That is the schema repository's statement; loader `v0.4.0` and enricher `v0.4.0` on schema
`v0.6.3` have not been run end to end here. Never run an older `schema-init`.

**After the SQL load finishes**, run the stub-name backfill from discogs-graph-enricher's
`docs/stub-name-backfill.md`. It is a separate operator step and is not run in the window.

The first full deploy after the import (the homelab playbook once its `groovemap_ref` is advanced,
or `just deploy`) starts `schema-init` again (the same `v0.6.3`, idempotent) and recreates any
service whose configuration changed; schedule it as the full-stack window the earlier section
describes, not during the load.

## Lux upgrade: SQL loader v0.4.4 and graph enricher v0.6.0, staged after schema v0.6.3

> **Superseded for the reset.** The reset runs the pins and the order in
> [Lux reset: the release set on a fresh database](#lux-reset-the-release-set-on-a-fresh-database).
> The staging rules below (one service at a time, `up -d --no-deps`, the `graphinator` go-ahead) still apply.

Applies after `schema-init` `v0.6.3` has run on lux (the window above), or in place of that
window's steps 5 and 6 when it has not yet reached them. The schema does not change: **do not run
`schema-init` here and do not stop anything but the service you are replacing.** Pins:
`discogs-sql-loader` `v0.4.4` (`sha256:ff45d7eaff9c5f506fcd30ce89bd1f1fffcc5b069651b559464b5dd3d6706278`) and `discogs-graph-enricher` `v0.6.0`
(`sha256:705a607de44ccfd8dc039059a05e18ca1b4cc77dc9c6e0caf44d2594caa5b0ab`). Nothing here has been run on lux by this repository. It needs explicit
operator approval for each stage; the `graphinator` stage needs its own go-ahead.

**Read first.**

- `just deploy` ends in a whole-stack `up`, so do not use it, a plain `docker compose up`, or the
  homelab playbook in this window (see the earlier sections for why). Use `up -d --no-deps
  <service>` only, so Compose recreates the one service named and nothing else.
- Move the checkout and `.env` by hand as in step 1 of the window above (`git checkout --detach
  <merge commit>`, then `python3 scripts/env-init.py`, which rewrites only `*_IMAGE` lines and keeps
  the old pins in `.env.<timestamp>.bak`), with the render comparison before and after. The changed
  services must be exactly `graphinator ['image']` and `tableinator ['image']` (plus any other
  service whose pin changed since lux's checkout; stop and ask for anything unexpected).
- Keep the 30 GiB memory cap on `tableinator`. It lives in configuration: `TABLEINATOR_MEMORY_LIMIT=30g`
  in lux's `.env`, which sets both `mem_limit` and `memswap_limit` in `docker-compose.prod.yml`. Do not
  raise, lower or remove it, and do not set it with `docker update`, which the next recreate drops
  (that happened on 2026-11-05). Until homelab's Ansible carries the value, add it to `.env` by hand
  before recreating `tableinator`, then confirm:
  `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` prints
  `32212254720 32212254720`.
- `graphinator`'s first start on `v0.6.0` is a **live Neo4j write** (the stats refresh; about 12
  minutes and 0.8 GB, both estimates). That is why it is a separate stage.

**Stage 1: `tableinator` (SQL loader v0.4.4).**

1. Record the baseline read-only: `just discogs-import-status --prod -f docker-compose.override.yml --json`
   (queue and latch state, no credentials) and `docker ps --format '{{.Names}} {{.ID}} {{.Image}}' | sort`.
2. Recreate only the loader: `docker compose up -d --no-deps tableinator`.
3. Confirm it is healthy and consuming: `docker inspect -f '{{.State.Health.Status}} {{.Config.Image}}' groovemap-tableinator`
   shows `healthy` and the `v0.4.4` digest, and the `tableinator` queues have a consumer attached
   (lux's queues are empty after the load, so there are no counts to watch fall: confirm the
   consumer is attached, and that ready and unacknowledged counts stay at 0 between two status runs).
4. Dead-letter queues stay empty. If one grows, stop and report; do not purge.

**Stage 2: `graphinator` (graph enricher v0.6.0), only on a separate operator go-ahead.**

1. **Publish nothing to `graphinator`'s queues until `stats_version` reads 1.** Keep the
   `groovemap-discogs-graphinator-*` queues untouched: no extractor restart, no replay.
2. Recreate only the enricher: `docker compose up -d --no-deps graphinator`. Its first start runs
   the stats refresh against Neo4j. Wait for it to finish (about 12 minutes; the estimate is not a
   limit, so watch `docker logs groovemap-graphinator` rather than a timer) and for the container to
   report `healthy`.
3. Only after step 4 below reads `stats_version = 1`, let the extractor publish to the graph
   queues again, as the load requires.
4. Verify in Neo4j, read-only, with the operator's credentials (do not print them):

   - `stats_version` is `1` on dump `20261101`.
   - `HAS_STYLE` count is near `4,993,984`.
   - Every `Artist` has `release_count`: `MATCH (a:Artist) WHERE a.release_count IS NULL RETURN count(a)` returns 0.
   - `maintained_at` is unchanged at `2026-11-04T23:46:15Z`: the refresh must not touch it.
   - Dead-letter queues are empty: `just discogs-import-status --prod -f docker-compose.override.yml` prints no `.dlq` warnings.

**Done** means all four checks in Stage 2 step 4 hold. Anything else is a stop: report it and do
not continue the load.

**Rollback.** Set the pin back to the rollback digest in the
[promotion record](release-records.md#promotion-of-discogs-sql-loader-v044-and-discogs-graph-enricher-v060-2026-11-05) (or the `.env.<timestamp>.bak` pin) and recreate only that
service with `up -d --no-deps`. The newly written Neo4j properties stay; `v0.5.0` ignores them.

## Lux reset: the release set on a fresh database

Applies to the reset: a new, empty PostgreSQL and Neo4j, then the Discogs load. Pins, all from the
[promotion record](release-records.md#promotion-of-the-reset-release-set-2026-11-05): `database-schema`
`v0.7.0` (`sha256:da6e53bb865f3172161e07fcca34d8fecef587facdf566ae6efff378e9ebc771`), `catalog-api`
`v0.7.0` (`sha256:143d5dd329adfe42a2ba9fe8785df45430603e07aac807af0cc8471263ec927a`),
`discogs-sql-loader` `v0.4.5` (`sha256:dc74e541b444a943f0e155fc07dd779047ab74f892e9074478eee954e0fe434f`),
`discogs-graph-enricher` `v0.6.1` (`sha256:0e24f5dc94a6f5d58da35cfe351b877f137e6d928f0b485c4eb64ca22513c1ee`),
`analytics-engine` `v0.6.0` (`sha256:000a053102c52f377a9f6ff2edd492c205fbb1973d55fcad168ecc7abb81d031`) and
`graph-explorer` `v0.3.2` (`sha256:da5b49f70a2d8fdd0c6254e6cf9de2b7c20da79ce90d8922a8349aff068a9fb8`).
Nothing here has been run on lux by this repository, and it needs explicit operator approval for
each stage.

**Read first.**

- Move the checkout and `.env` by hand as in step 1 of the
  [staged window](#lux-upgrade-sql-loader-v044-and-graph-enricher-v060-staged-after-schema-v063)
  (`git checkout --detach <merge commit>`, then `python3 scripts/env-init.py`, which rewrites only
  `*_IMAGE` lines and keeps the old pins in `.env.<timestamp>.bak`), with the render comparison before
  and after. Do not use `just deploy`, a plain `docker compose up` or the homelab playbook: they end in
  a whole-stack `up`.
- **Set `TABLEINATOR_MEMORY_LIMIT=30g` in lux's `.env` before the loader starts**, and keep it for
  every recreate of `tableinator`. It sets both `mem_limit` and `memswap_limit` in
  `docker-compose.prod.yml`; the 30 GiB cap is unchanged by this release set. Do not set it with
  `docker update`, which the next recreate drops (that happened on 2026-11-05), and do not raise, lower
  or remove it. Until homelab's Ansible carries the value, add it by hand, then confirm after the
  loader starts: `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}'
  groovemap-tableinator` prints `32212254720 32212254720`. See
  [configuration](configuration.md) (`TABLEINATOR_MEMORY_LIMIT`).
- Never run an older `schema-init`. `database-schema` `v0.7.0` keeps the Identity Ledger as plain
  tables (they were materialized views through `v0.6.3`), so an older `catalog-api` answers 503 on the
  ledger routes once it is applied.

**Order.**

1. **`catalog-api` and `schema-init` together, on the fresh database.** `catalog-api` `v0.7.0` runs on
   the old views and the new tables, so there is no window where the API is older than the schema.
   `graph-explorer` `v0.3.2` ships with it and not before: an older API shows only the first 100
   credits with no error. Require `schema-init` to exit 0 and `catalog-api` to report `healthy`.
2. **The loaders, one service at a time.** `tableinator` (SQL loader `v0.4.5`) with the cap above, then
   `graphinator` (graph enricher `v0.6.1`) on its own go-ahead. Release the two together: credit-name
   padding is stripped in each, and one alone splits the Person keys. The `graphinator` first-start
   stats refresh in the
   [staged window](#lux-upgrade-sql-loader-v044-and-graph-enricher-v060-staged-after-schema-v063)
   (Stage 2) is a Neo4j write; publish nothing to its queues until `stats_version` reads 1. How long
   it takes on an empty Neo4j has not been measured.
3. **`analytics-engine` last.** `v0.6.0` writes `label_ids` and `artist_ids` and fails with
   `UndefinedColumn` on a schema older than `v0.7.0`. The rarity table, and the rarity routes, stay
   empty until one complete rarity run finishes after both upgrades; run it once and read the route
   afterwards.

**Capability floors** (all met by this set; the check is `just check`'s `scripts/check-images.py`):
`operations-console` `v0.3.0` and `mcp-server` `v0.2.2` carry route contracts that equal the producer's
files at `catalog-api` `v0.7.0`, so neither is redeployed. The `gm-discogs-sql-loader-gna2` pair
stays `UNRELEASED`: neither loader `v0.4.5` nor schema `v0.7.0` has `purge_vetoed`.

**Rollback.** Per service, set its pin back to the rollback digest in the promotion record (or the
`.env.<timestamp>.bak` pin) and recreate only that service with `up -d --no-deps`. Roll `catalog-api`
back only together with the schema it matches.

## Lux upgrade: the 2026-11-07 release set

Pins and revisions are in the [promotion record](release-records.md#promotion-of-the-2026-11-07-release-set).
Nothing here has been run on lux by this repository, and each stage needs explicit operator approval.
Same rules as the earlier windows: do not use `just deploy`, a plain `docker compose up` or the homelab
playbook, which end in a whole-stack `up`; use `up -d --no-deps <service>` only. Keep
`TABLEINATOR_MEMORY_LIMIT=30g` in lux's `.env` (unchanged by this set) and never set it with `docker update`.

**Does it need a window?** A short one, for the loaders only. `catalog-api`, `graph-explorer`,
`analytics-engine`, `operations-console` and the extractor images are plain recreates. The schema change is
additive (a new `loader_extraction_latch.purge_vetoed` column and a nullable `completeness_pct`), but its
duration on lux's database has not been measured, so time it. Both loaders restart onto new pins and
`schema-init` must finish before either starts, so run it with `tableinator` stopped. Do it between extractions:
a restarted loader resumes from its queues, which hold the backlog.

**Order.**

1. Move the checkout and `.env` by hand: `git checkout --detach <merge commit>`, then `python3
   scripts/env-init.py` (rewrites only `*_IMAGE` lines, old pins kept in `.env.<timestamp>.bak`), and compare
   the render before and after. The changed services must be the pins in the record; stop on anything else.
2. `graph-explorer` `v0.3.3`: `docker compose up -d --no-deps explore`. It renders a null `completeness_pct`
   as n/a and must be live before the schema makes it nullable.
3. Stop the loader: `docker compose stop tableinator`. Then `schema-init` `v0.8.0` once, timed, and require exit 0:
   `time docker compose up --no-deps --exit-code-from schema-init schema-init; echo "schema-init exit=$?"`.
   Never run an older `schema-init` afterwards; there is no schema rollback.
4. `analytics-engine` `v0.6.2` (two services): `docker compose up -d --no-deps insights embeddings`; require
   `healthy`. It must be live before `catalog-api` `v0.9.0` (step 7), which returns a null `completeness_pct`
   that `v0.6.1` cannot read. Then `operations-console` `v0.3.1`: `docker compose up -d --no-deps dashboard`.
5. `tableinator` (SQL loader `v0.5.0`): `docker compose up -d --no-deps tableinator`, then confirm
   `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` prints
   `32212254720 32212254720`, health `healthy`, and a consumer attached on its queues.
6. `graphinator` (graph enricher `v0.6.2`), no schema change and no Neo4j stats refresh in this release:
   `docker compose up -d --no-deps graphinator`. Give it its own go-ahead as before.
7. `catalog-api` `v0.9.0`, only after step 4 (`analytics-engine` `v0.6.2`): `docker compose up -d --no-deps api`;
   require `healthy`. The daily job then gets null `completeness_pct` for artists and labels, which `v0.6.2` accepts.
   The API's memory cap is set in lux's `.env` as `API_MEMORY_LIMIT=1g` (sized from the measured peak in
   gm-deployment-1d5o: idle about 351 MiB, sampled peak about 381 MiB under four concurrent rarity reads). It sets
   both `mem_limit` and `memswap_limit` in `docker-compose.prod.yml`. Add it by hand before recreating `api`, then
   confirm `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-api` prints
   `1073741824 1073741824`. Do not use `docker update`, which the next recreate drops. Applying it on lux needs
   operator approval.
8. Extractors: `extractor-discogs` (`discogs-ingestion` `v0.4.1`) and, if the MusicBrainz stack runs on lux,
   `extractor-musicbrainz` (`v0.4.1`, which re-encodes the dump with a multi-threaded xz, `MUSICBRAINZ_XZ_THREADS`, default 6; see the [v0.4.1 record](release-records.md#promotion-of-musicbrainz-ingestion-v041-2026-11-07)), `brainztableinator` (SQL loader `v0.6.1`, which serializes concurrent releases that resolve to one Discogs release; see the [v0.6.1 record](release-records.md#promotion-of-musicbrainz-sql-loader-v061-2026-11-07)) and `brainzgraphinator`
   (graph enricher `v0.5.0`). Recreate between runs, never mid-extraction, and `brainztableinator` only after
   step 3 (stop it before `schema-init` if it is running).

**Schema `v0.9.0` supersedes `v0.8.0` in this order** (see its
[record](release-records.md#promotion-of-database-schema-v090-2026-11-07)). Step 3's `schema-init` now runs
`v0.9.0`, which drops `musicbrainz.relationships_natural_key`: apply it before MusicBrainz is enabled, and
enable MusicBrainz only with `musicbrainz-sql-loader` `v0.6.0` or later (reviewed: `v0.6.1`), because an older writer's upsert fails once the
constraint is gone. The drop is instant on an empty table. If the MusicBrainz stack is already running with an
older loader, stop and ask. The command is step 3 unchanged, with the pin from `env-init`:

```bash
docker compose stop tableinator
time docker compose up --no-deps --exit-code-from schema-init schema-init; echo "schema-init exit=$?"
```

**Schema `v0.10.0`, `analytics-engine` `v0.7.0` and `catalog-api` `v0.10.0`.** Deploy in this order:
schema `v0.10.0` first (`label_longevity.is_placeholder`), then `analytics-engine` `v0.7.0`, then `catalog-api`
`v0.10.0`. The pins, digests and rollback targets are in the
[record](release-records.md#promotion-of-database-schema-v0100-analytics-engine-v070-and-catalog-api-v0100-2026-11-07).

**Rollback.** Set a pin back to the rollback digest in the record and recreate only that service with
`up -d --no-deps`. Never roll the schema back; `v0.8.0` is additive, so `catalog-api` `v0.7.0` and the
`v0.7.0` loaders still run on it, except that `discogs-sql-loader` `v0.4.5` ignores `purge_vetoed`.

## Lux upgrade: the 2026-11-09 set

Pins, revisions and rollback digests are in the
[promotion record](release-records.md#promotion-of-the-2026-11-09-set-database-schema-v0130-discogs-sql-loader-v060-musicbrainz-sql-loader-v070-and-discogs-graph-enricher-v070).
Nothing here has been run on lux by this repository, and each stage needs explicit operator approval. Same
rules as the earlier windows: do not use `just deploy`, a plain `docker compose up` or the homelab playbook, which
end in a whole-stack `up`; use `up -d --no-deps <service>` only. Keep `TABLEINATOR_MEMORY_LIMIT=30g` in lux's `.env`.

**Does it need a window?** A short one, for the two loaders. The new `graph.issued_on` index
`issued_on_pkey_new` is already built and valid on lux, so `schema-init`'s key swap is catalog-only, but time it.
Both loaders restart onto new pins and `schema-init` must finish before either starts. Do it between extractions:
a restarted loader resumes from its queues.

**Order.**

1. Move the checkout and `.env` by hand: `git checkout --detach <merge commit>`, then `python3
   scripts/env-init.py` (rewrites only `*_IMAGE` lines, old pins kept in `.env.<timestamp>.bak`), and compare the
   render before and after. The changed services must be exactly `schema-init`, `tableinator`,
   `brainztableinator` and `graphinator`; stop on anything else.
2. Verify the index is valid before the swap:
   `SELECT indexrelid::regclass, indisvalid FROM pg_index WHERE indexrelid = 'graph.issued_on_pkey_new'::regclass;`
   must return `indisvalid = t`. If it is not valid, stop and ask.
3. Stop both loaders: `docker compose stop tableinator brainztableinator`.
4. `schema-init` `v0.13.0` once, timed, and require exit 0:
   `time docker compose up --no-deps --exit-code-from schema-init schema-init; echo "schema-init exit=$?"`.
   Never run an older `schema-init` afterwards; there is no schema rollback.
5. Restart both loaders: `docker compose up -d --no-deps tableinator brainztableinator`. Require `healthy`, a consumer
   attached on each queue, and `seen_list_mode` equal to `shadow` in each loader's `/health`. (`tableinator` still
   needs `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` to print
   `32212254720 32212254720`.)
6. Recreate `graphinator` (graph enricher `v0.7.0`), with its own go-ahead: `docker compose up -d --no-deps graphinator`.
   Expect one full stats sweep on first start (`STATS_VERSION` 2); watch its step durations in the log and do not
   interrupt it.

**Rollback.** Set a pin back to the rollback digest in the record and recreate only that service with
`up -d --no-deps`. Never roll the schema back: `v0.13.0` is additive, so the `v0.12.0` image pin can be restored for
reference only, and the `v0.5.0` and `v0.6.1` loaders and the `v0.6.2` enricher still run on it.

## Lux upgrade: the seen-list keeper loaders (2026-12-06)

Pins, revisions and rollback digests are in the
[promotion record](release-records.md#promotion-of-the-seen-list-keeper-loaders-2026-12-06-discogs-sql-loader-v071-and-musicbrainz-sql-loader-v090).

**Status: deployed on lux 2026-12-06** at deployment `f6746a5`. It did not go through the loader-only steps below. A full
homelab deploy (`deploy-groovemap.yml`, after homelab PR #352) ran the playbook, which recreated the same two loaders
(`tableinator`, `brainztableinator`) at 21:17:41Z and re-ran the one-shot inits. The playbook was harmless that time only
because the two loader pins were the only ones that differed. The full record, with the checks, is in
[Lux upgrade to deployment `f6746a5`](release-records.md#lux-upgrade-to-deployment-f6746a5-2026-12-06).

**Preferred path for a future loader-only window.** Same rules as the earlier windows: do not use `just deploy`, a
plain `docker compose up` or the homelab playbook, which end in a whole-stack `up` or re-run the one-shot inits and
can recreate anything whose pin differs. Use `up -d --no-deps <service>` only. Before any such window, check that
`env-init` changes exactly the two loader pins; stop on anything else.

**What changes.** `tableinator` (`discogs-sql-loader` `v0.7.1`) and `brainztableinator` (`musicbrainz-sql-loader`
`v0.9.0`) each re-open a seen list whose registry row is gone, at startup and every `SEEN_LIST_CHECK_INTERVAL` seconds
(default `300`; it must be positive, or startup fails). `brainztableinator` also gets the shutdown signal-handler fix.
No schema change, so `schema-init` is not rerun.

**Order.** Never while a reload is running; check that no extraction is consuming first.

1. Move the checkout and `.env` by hand (`python3 scripts/env-init.py`), and compare the render before and after. The
   changed services must be exactly `tableinator` and `brainztableinator`; stop on anything else.
2. Recreate only the two loaders: `docker compose up -d --no-deps tableinator brainztableinator`. Require `healthy` and a
   consumer attached on each queue. (`tableinator` still needs
   `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` to print
   `32212254720 32212254720`.)

**Rollback.** Set the pin back to the rollback digest in the record (`v0.7.0` / `v0.8.1`) and recreate only that service
with `up -d --no-deps`. The schema is untouched, so nothing else moves.

## Lux upgrade: the 2026-12-07 release set

Pins, revisions and rollback digests are in the
[promotion record](release-records.md#promotion-of-the-2026-12-07-release-set). The steps below are the plan; the
[rollout record](#rollout-record-2026-12-09) at the end of this section is what ran.

**What changes.** Nine services move to patch releases: `api` (`catalog-api` `v0.17.1`), `extractor-discogs`
(`discogs-ingestion` `v0.5.1`), `extractor-musicbrainz` (`musicbrainz-ingestion` `v0.5.1`), `graphinator`
(`discogs-graph-enricher` `v0.10.1`), `brainzgraphinator` (`musicbrainz-graph-enricher` `v0.6.1`), `brainztableinator`
(`musicbrainz-sql-loader` `v0.9.1`), `dashboard` (`operations-console` `v0.5.1`), `explore` (`graph-explorer`
`v0.9.1`), and `insights` with the `embeddings` and `similar-artists` jobs (`analytics-engine` `v0.11.1`). No release
changes the schema contract; `schema-init` stays on `database-schema` `v0.17.0`, and `tableinator` stays on
`discogs-sql-loader` `v0.7.1`. On deploy, `brainztableinator` closes extraction latches that a newer refresh
superseded, so old rows that read as stuck-open extractions close by themselves.

**This window also recreates `rabbitmq` and `neo4j`.** `main` already carries their Dependabot PR #67 digests
(`rabbitmq:4-management@d7494945`, `neo4j:2026.10.2-community@b7e43b36`, same tags rebuilt;
gm-deployment-476q, `docker-compose.yml`), and lux still runs `1c70aa90` and the previous neo4j digest. Expect a short
outage: the broker and the graph restart, services that read neo4j may report degraded until it is
healthy again, and every consumer drops and reconnects. Plan it as a whole-stack window, not a per-service one.

**Order.**

1. **Never during a running extraction or reload; check first.** Both extractors and both loaders restart, and a
   recreate interrupts what they are consuming. Go ahead only when no extraction is in flight: the work queues are
   empty (RabbitMQ management, or `docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers`), the
   extractors' logs show no active download or parse, and no `public.loader_extraction_latch` row for the current
   dump is still open. If a Discogs or MusicBrainz reload is running, wait for it to finish.
2. **Capture a recovery bundle before anything changes:**
   `homelab-deploy --headless --preset groovemap-recovery-only`, and confirm its manifest's `deployment_commit` is
   `f6746a5` (the running deployment). Stop if the capture fails.
3. **Homelab PR.** Once this promotion is merged here, a homelab PR moves `groovemap_ref` (in
   `playbooks/deploy-groovemap.yml`) from `f6746a5` to the merged deployment commit. Merge it with the operator's
   approval.
4. **Deploy:** `homelab-deploy --headless --preset groovemap-only`. The play checks lux out at the new commit, and
   `env-init` must refresh exactly the nine `*_IMAGE` lines above (`.env` backed up as `.env.<timestamp>.bak`). The
   one-shot inits re-run (`schema-init` `v0.17.0` is unchanged, so it only re-verifies). Recreated: the nine services
   above plus `rabbitmq` and `neo4j`; stop and ask if anything else is.
5. **Cronduit.** Move the `similar-artists` job's `image` to the new `ANALYTICS_ENGINE_IMAGE` digest
   ([Scheduling the nightly run](maintenance.md#scheduling-the-nightly-run)).

**Post-deploy checks** (read-only).

- Every GrooveMap service is `healthy` in `docker compose ps`, and `tableinator` still has its memory cap
  (`docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` prints
  `32212254720 32212254720`).
- Health endpoints return 200: `dashboard` `http://localhost:8003/health`, `api` `http://localhost:8005/health`,
  `explore` `http://localhost:8007/health`.
- Consumers are attached again on every work queue after the broker restart (`rabbitmqctl list_queues name messages
  consumers`), and the `catalog-dlq-cap` policy is present. The graph-enricher queues may show 0 consumers by design:
  they cancel after a 300 s idle grace and reconnect hourly.
- Each recreated service reports its new version (the `org.opencontainers.image.version` label of its running image,
  or the version in its `/health` or startup log): `v0.17.1`, `v0.5.1`, `v0.5.1`, `v0.10.1`, `v0.6.1`, `v0.9.1`,
  `v0.5.1`, `v0.9.1` and `v0.11.1` as listed above.
- `brainztableinator` reports `Reload mode seen`, and `discogs-import-status --prod` exits 0.
- After the deploy, capture a fresh recovery bundle at the new commit
  (`homelab-deploy --headless --preset groovemap-recovery-only`).

**Rollback.** Put the previous pins back (the rollback digests in the
[promotion record](release-records.md#promotion-of-the-2026-12-07-release-set)) by moving `groovemap_ref` back to
`f6746a5` in a homelab PR and redeploying with `--preset groovemap-only`. The schema is untouched, so there is nothing to
undo there. Rolling back also returns `rabbitmq` and `neo4j` to their previous digests, which is another short broker
and graph restart.

### Rollout record (2026-12-09)

Deployed on 2026-12-09 at about 03:23Z with `homelab-deploy --headless --preset groovemap-only` from homelab `main`
`6925afb6` (PR #360: `groovemap_ref` `bdd0ba0`, previous `f6746a5`).

- **Recovery bundles.** Pre-deploy: homelab `c4dbfe2b`. Post-deploy: homelab PR #361 (`aa167bf2`).
- **Play recap.** `lux-groovemap` ok=35 changed=10 failed=0; `lux-cronduit` ok=11 changed=2.
- **Services.** All nine on the promoted digests, all healthy, and the init one-shots exited 0. Console (8003) and API
  (8005) health returned 200. The insights health endpoint is on **8009**, not 8007 (8007 is the explorer's); the
  checks above name `explore` on 8007 only. No work queue had zero consumers. `tableinator` kept its memory cap
  (`32212254720`), and `brainztableinator` logged `Reload mode seen`.
- **Observability.** The collector (`0.166.0`) starts with no deprecation warnings, and VictoriaMetrics holds 812
  `valkey_*` series and 0 `redis_*` series.
- **Cronduit.** The `similar-artists` job runs on `analytics-engine@sha256:6fcc2fba…`.
- **Neo4j.** The `X-Forward` SECURITY WARNINGs are gone. Discovery still returned `http://` URLs, with `private IP
  address blocked` WARNs, because `groovemap-neo4j` resolves to `192.168.1.20`. gm-deployment-i7bs
  (`NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS`) fixes that and rolls out with
  [the 2026-12-08 follow-up releases](#lux-upgrade-the-2026-12-08-follow-up-releases).

## Lux upgrade: the 2026-12-08 follow-up releases

Pins, revisions and rollback digests are in the
[promotion record](release-records.md#promotion-of-the-2026-12-08-follow-up-releases). The steps below are the plan; the
[rollout record](#rollout-record-2026-12-09-the-follow-up-releases) at the end of this section is what ran.

**What changes.** `api` moves to `catalog-api` `v0.18.0` and `explore` to `graph-explorer` `v0.9.2`. Lux also gets the
Neo4j forwarded-host fix (gm-deployment-i7bs), so `neo4j` is recreated. No release changes the schema contract.
`catalog-api` `v0.18.0` is **breaking for operators** (see *The `catalog-setup` change* below).

**Order.**

1. **Not during a running extraction or reload.** The `api` and `neo4j` recreate is short, but `neo4j` readers report
   degraded meanwhile; confirm the work queues are idle first.
2. **Capture a recovery bundle before anything changes:**
   `homelab-deploy --headless --preset groovemap-recovery-only`, and confirm its manifest's `deployment_commit` is
   `bdd0ba0` (the running deployment). Stop if the capture fails.
3. **Homelab PR.** Once this promotion is merged here, a homelab PR moves `groovemap_ref` (in
   `playbooks/deploy-groovemap.yml`) from `bdd0ba0` to the merged deployment commit, **and** sets
   `NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS=true` in lux's `groovemap_host_env` (beside `NEO4J_X_FORWARD_ALLOW_HOSTS`,
   see [Lux: Neo4j Browser over https](#lux-neo4j-browser-over-https)). Merge it with the operator's approval.
4. **Deploy:** `homelab-deploy --headless --preset groovemap-only`. `env-init` must refresh exactly
   `CATALOG_API_IMAGE` and `GRAPH_EXPLORER_IMAGE`. Recreated: `api`, `explore` and `neo4j`; stop and ask if anything
   else is.
5. **Capture a fresh recovery bundle** at the new commit (`--preset groovemap-recovery-only`).

**Post-deploy checks** (read-only).

- Every GrooveMap service is `healthy` in `docker compose ps`; `api` (`http://localhost:8005/health`) and `explore`
  (`http://localhost:8007/health`) return 200.
- Versions: `api` reports `v0.18.0` and `explore` `v0.9.2` (the `org.opencontainers.image.version` label of the
  running image, or its `/health` or startup log).
- `curl -s -H 'Accept: application/json' https://groovemap-neo4j.example.net/` returns `https://` URLs.
- Neo4j's `debug.log` has no new `Rejected X-Forwarded-Host` WARN.
- The Discogs loaders (`tableinator`, `graphinator`) show 0 consumers on their work queues while idle, by design: they
  close the connection with `No messages in any queue, connection remains closed` and re-check hourly. Do not read a
  0-consumer reading on these queues as a fault. The MusicBrainz loaders stay attached.
- A deliberately failing Discogs connect (for example wrong credentials) shows the server's reason, not a generic
  error.

**The `catalog-setup` change.** `catalog-setup` no longer accepts `--consumer-key` or `--consumer-secret`. Use
`docker exec -it <api> catalog-setup --set`, which reads `DISCOGS_CONSUMER_KEY` / `DISCOGS_CONSUMER_SECRET` (or their
`_FILE` variants) or asks with hidden prompts; `--show` is unchanged. Update any runbook or script that used the old
flags before the deploy; see [configuration](configuration.md#api).

**Rollback.** Put the previous pins back (the rollback digests in the
[promotion record](release-records.md#promotion-of-the-2026-12-08-follow-up-releases)) by moving `groovemap_ref` back to
`bdd0ba0` in a homelab PR and redeploying with `--preset groovemap-only`. The schema is untouched. Remove
`NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS` from `groovemap_host_env` only if you also want the old Neo4j behaviour back.

### Rollout record (2026-12-09): the follow-up releases

Deployed on 2026-12-09 at about 21:43Z with `homelab-deploy --headless --preset groovemap-only` from homelab `main`
`3faacc27` (PR #362, bead `homelab-1did`). `groovemap_ref` moved from `bdd0ba0` to `1865c88`; the previous ref was
`bdd0ba0`.

- **Recovery bundles.** The pre-deploy capture reported no change, because the script only rewrites the bundle when the
  live state differs. Homelab PR #361 (`aa167bf2`, captured after the `bdd0ba0` rollout) therefore served as the
  pre-deploy bundle. Post-deploy: homelab PR #363 (`3e187abb`).
- **Play recap.** `lux-groovemap` ok=36 changed=9 failed=0; `lux-cronduit` ok=13 changed=0. Only `api`, `explore` and
  `neo4j` were recreated.
- **Versions.** `api` runs `catalog-api` `v0.18.0` (`@sha256:5b743a0d…`), and `explore` runs `graph-explorer` `v0.9.2`
  (`@sha256:8b2b7af7…`).
- **Health.** All containers are healthy. Console (8003) and API (8005) health returned 200.
- **Neo4j.** `neo4j.conf` has `server.http.x_forward.private_ips_enabled=true`. Discovery on
  `https://groovemap-neo4j.example.net/` returns `https://groovemap-neo4j.example.net/...` URLs, and `debug.log` has no
  `Rejected X-Forwarded-Host` entry after the restart.
- **Work queues.** The Discogs loaders show 0 consumers while idle, as described in the post-deploy checks above. The
  MusicBrainz loaders stay attached.
- **Operator follow-ups.** `.env.example` still lacks `NEO4J_X_FORWARD_ALLOW_HOSTS` and
  `NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS`; these are operator-owned. `catalog-setup` now needs `--set`, as described in
  *The `catalog-setup` change* above.

## Lux upgrade: from 1865c88 to the final release set

One window takes lux from deployment `1865c88` straight to the final release set: `main` at `7b1d4ef`, or the
later commit that carries this plan, as long as it pins the same images. There is no stop at `c23c614` or any other
commit in between, and the rollback is `b592ee8`. Nothing below has run yet. Every step that changes lux needs the
operator's approval. What each release changes is in the promotion records:
[the 2026-12-26 release set](release-records.md#promotion-of-the-2026-12-26-release-set) with
[its four patch releases](release-records.md#the-final-lux-set-four-patch-releases),
[catalog-api v0.22.0, discogs-graph-enricher v0.11.2 and discogs-sql-loader v0.8.1](release-records.md#promotion-of-catalog-api-v0220-discogs-graph-enricher-v0112-and-discogs-sql-loader-v081-2026-12-27)
and [musicbrainz-graph-enricher v0.8.0](release-records.md#promotion-of-musicbrainz-graph-enricher-v080-2026-12-27).
"Read in the code" below means read at the release tag in the service's own repository. "Not tested" means nobody
has run it on lux or anywhere else.

| Service | On lux (`1865c88`) | Final set |
| --- | --- | --- |
| `schema-init` (`database-schema`) | `v0.17.0` | `v0.19.0` |
| `api` (`catalog-api`) | `v0.18.0` | `v0.22.0` |
| `extractor-discogs`, `extractor-musicbrainz` | `v0.5.1` each | `v0.6.1` each |
| `graphinator` (`discogs-graph-enricher`) | `v0.10.1` | `v0.11.2` |
| `brainzgraphinator` (`musicbrainz-graph-enricher`) | `v0.6.1` | `v0.8.0` (skips `v0.7.0`) |
| `tableinator` (`discogs-sql-loader`) | `v0.7.1` | `v0.8.1` |
| `brainztableinator` (`musicbrainz-sql-loader`) | `v0.9.1` | `v0.10.0` |
| `dashboard` (`operations-console`), `explore` (`graph-explorer`) | `v0.5.1`, `v0.9.2` | `v0.7.0`, `v0.10.1` |
| `insights` and its jobs (`analytics-engine`), `store-check-postgres` | `v0.11.1`, `v19.0.2` | `v0.12.0`, `v19.0.3` |

Lux's PostgreSQL 19 is external and is not touched. The same deploy brings `main`'s other changes since `1865c88`:
`neo4j` `2026.11.0`, `rabbitmq` `4.4.2` and `valkey` `9.2.2` (the third-party pins are the same at `b592ee8` and
`7b1d4ef`), PostgreSQL, Neo4j and RabbitMQ published on loopback only (`4dff7b0`: anything that reaches them from
another machine, Traefik included if it uses a published port, needs `DATA_BIND_ADDRESS`), secrets that must be `0600`
and may not be `secrets.example` placeholders (`cd164ed`), and `COMPOSE_FILE` written by deploy (`e3ba96d`). Neo4j does
not support downgrades ([Upgrade and Migration Guide](https://neo4j.com/docs/upgrade-migration-guide/current/),
*Downgrades*), so `neo4j` `2026.10.2` must never start on lux's graph again, and `1865c88` is never a rollback target.
The RabbitMQ and Valkey downgrade rules were not checked. Treat them the same way.

### Answers this plan relies on

- **Start-up order (`brainzgraphinator` before `graphinator`'s re-projection).** The deploy starts both enrichers
  together, and that is safe as long as no Discogs dump is loaded in the window. `brainzgraphinator` `v0.8.0` splits
  shared memberships at startup, before it opens a consumer. The re-projection of every artist that the `v0.8.0` notes
  warn about happens only when `graphinator` consumes artist records of a Discogs load: `v0.11.2`'s projection gate
  re-projects a node with no `projection_version` when the node is delivered. Nothing at `graphinator`'s startup does
  it. At startup `graphinator` resumes unfinished maintenance or a stats refresh, and neither touches `MEMBER_OF`. So
  the order holds when the Discogs work queues are empty (step 13) and `extractor-discogs` `v0.6.1` finds nothing newer
  than what lux finished: a finished version publishes nothing. If Discogs has published a newer dump by the window,
  `v0.6.1` would start loading it within minutes, racing the split. In that case the upgrade PR keeps
  `extractor-discogs` at zero replicas, and a second PR releases it after `brainzgraphinator` logs that it is ready
  (steps 12 and 22). The wrong order loses no data: the Discogs MERGE matches the unsplit edge, and the split then
  marks the Discogs half `mb_created: true`, and the mark stays until Discogs next writes that artist. No reader reads
  that mark yet (none in `catalog-api` `v0.22.0`, `analytics-engine` `v0.12.0` or `graph-explorer` `v0.10.1`).
- **What the earlier plan had that this one drops.** The `extractor-musicbrainz` hold, which protected against the
  `v0.7.0` withdrawal bug: lux never runs `v0.7.0`. The `graphinator` `v0.11.0` workaround (count the four dead-letter
  queues after each load and replay to clear wrong removed marks): `v0.11.2` marks nothing for a type while its `.dlq`
  holds messages, and lux never ran `v0.11.0`, so it has no wrong marks. The `v0.7.0` workarounds, too. What stays:
  `extractor-discogs` never starts on `v0.5.1`, the dump copies, the recovery bundle, `RELOAD_MODE` `shadow` then
  `seen`, the trigger tokens and the version checks.
- **`MB_WITHDRAWAL` on a graph `v0.6.1` wrote.** `v0.6.1` stamped no `mb_dump_version`. In the `v0.8.0` code
  (`withdrawal_proven` and `withdrawal_plan` in `_projections.py`), a sweep includes unstamped data only once some
  node of the stream carries a stamp older than the dump. The first complete dump on `v0.8.0` (D1) stamps every node it
  asserts, unchanged ones included. Its sweep therefore withdraws nothing in any mode: no node has an older stamp. The
  second dump (D2) is the first sweep that withdraws anything. It removes what D2 lacks, plus everything `v0.6.1` wrote
  that neither D1 nor D2 asserted. It is also the sweep most likely to cross `MB_WITHDRAWAL_MAX_SHARE`. So
  `log-only` on D1 alone checks only the record count and the dead letters. **This plan keeps
  `MB_WITHDRAWAL=log-only` through D2** and switches to `true` after D2's four lines are read, before D3 completes
  (step 27). D1 counts short only if a record of D1 was applied before `v0.8.0` ran: `v0.6.1` keeps no ledger, so
  anything it applied is missing from the count. With the MusicBrainz queues empty at the window (step 13) and D1
  starting after the deploy, D1 counts in full. In `log-only` a shortfall is only logged.
- **Expected duration.** The window itself takes one to two hours of work. That was not measured: nobody knows how long
  `brainzgraphinator`'s one-time split takes on lux. `graphinator` runs no stats refresh at its first start, because
  `v0.10.1` already writes `STATS_VERSION` 4, the same as `v0.11.2`. The full-length loads come later, by themselves:
  - The first Discogs dump loaded on the new images is a full rewrite. `graphinator` re-projects every node `v0.10.1`
    wrote (they have no `projection_version`), and `tableinator` writes a `dump_version` into every row once. Plan for a
    full load: on lux about 20 hours of load, 2 hours 9 minutes of derived refresh and about 25 minutes of graph
    maintenance ([hardware and sizing](homelab.md#hardware-and-sizing), 2026-11-06).
  - The first MusicBrainz dump runs in `shadow`, which rewrites unchanged rows. `brainzgraphinator` stamps every node
    and writes one ledger marker per record. Plan for at least a full MusicBrainz load: about 10 hours 20 minutes on
    lux, download included. The release notes estimate the batched path at 9 % slower, a single measurement on a
    different machine. Not measured with these releases.

### How long each hold leaves lux without fresh data

Through every phase below, lux keeps serving what it holds. Discogs publishes a dump once a month. MusicBrainz
publishes twice a week, and `extractor-musicbrainz` checks every 3 days (`PERIODIC_CHECK_DAYS`). The durations are
estimates from those cadences and the lux timings above. None was measured.

| Phase | What waits | For how long |
| --- | --- | --- |
| `extractor-discogs` stopped (step 2 until step 17, or step 22) | Any new Discogs dump | From lux's return until the window. At most one monthly dump is late |
| The window (steps 15 to 18) | Every load. `api`, `explore` and `dashboard` are briefly down while the deploy recreates them | The one to two hours of the window |
| `extractor-discogs` held in the window (step 12) | The newer Discogs dump | The split plus one PR and deploy, a few hours. The dump then takes its full-load time, about 22 hours |
| `RELOAD_MODE=shadow` until D1 (step 25) | Nothing is stale in the data; MusicBrainz entities deleted upstream stay in PostgreSQL until the first `seen` purge | One more MusicBrainz dump, 3 to 4 days |
| `MB_WITHDRAWAL=log-only` through D2 (step 27) | Nothing new is held back, because every record is still written. MusicBrainz data upstream deleted stays in the graph until D3 sweeps | About one to two weeks after the window |
| A `withdrawal_blocked` stream | That stream's sweep only. Writes go on | Until the next clean dump of that stream, 3 to 4 days, or longer for `withdrawal_share` until the share is raised |
| Rollback holds (both extractors) | Every new Discogs and MusicBrainz dump | Until the PR that moves lux forward again |

### Settings for the upgrade PR

All of these go in `groovemap_host_env` in the homelab repository, never by hand on the host. "Unset" means no entry
at all: a blank `NAME=` reaches the container as an empty string
([Unset, never blank](configuration.md#effective-compose-inputs)).

| Setting | Value for lux | Why |
| --- | --- | --- |
| `RELOAD_MODE` | `shadow`, until D1's shadow lines match (step 25), then `seen` | `musicbrainz-sql-loader` `v0.10.0` purges whole entities in `seen`, and its four new seen lists start empty |
| `MB_WITHDRAWAL` | `log-only`, until D2 has been read (step 27), then unset (the default is `true`) | See the answers above. `MB_WITHDRAWAL_MAX_SHARE` and `MB_WITHDRAWAL_SHARE_FLOOR` stay unset |
| `EXPLORE_FORWARDED_ALLOW_IPS` | Traefik's one address as Explore sees it (step 8). Never a network, never `*` | catalog-api's lockout and rate limits need the visitor's address |
| `DASHBOARD_FORWARDED_ALLOW_IPS` | Traefik's one address as the console sees it (step 8). Never a network, never `*` | The same for admin sign-ins through the console ([Console behind a reverse proxy](configuration.md#console-behind-a-reverse-proxy)) |
| catalog-api `FORWARDED_ALLOW_IPS` | Unchanged: `172.28.0.0/16`, lux's `groovemap` subnet, which lux's override already sets (step 8) | The API trusts Explore and the console, never Traefik ([configuration](configuration.md#explore-behind-a-reverse-proxy)) |
| `EXPLORE_PUBLIC_URL` | lux's public Explore origin, `https://` with no path (example: `https://groovemap.example.net`) | Link previews otherwise point at groovemap.music |
| `INSIGHTS_SCHEDULE_START` | A UTC `HH:MM` outside every reload window, with three hours free after it | `analytics-engine` `v0.12.0` runs its full cycle only then ([catalog reset](catalog-reset.md)) |
| `REGISTRATION_ENABLED`, `NLQ_MODEL` | Unset. Remove any `NLQ_MODEL` that names `claude-sonnet-4-20250514` | catalog-api `v0.19.0` closes sign-up by default, and refuses a retired or blank model with NLQ on |
| `DISCOGS_KEEP_VERSIONS`, `MUSICBRAINZ_KEEP_VERSIONS` | Unset (`2` and `1`), or whole numbers of 1 or more (step 9) | Anything else stops the extractor at startup |
| `DISCOGS_MAX_MALFORMED_RECORDS` and the three `MUSICBRAINZ_*` strictness settings | Unset | The image defaults are the safe ones |

### Before the window

`<project>` is lux's Compose project name. Run everything in lux's deployment checkout unless a step says otherwise.

1. **First, before anything else: see what the Discogs importer did while lux was out of reach.** `v0.5.1` ran
   unattended, and it can publish an older dump when one Discogs year page fails to load.

   ```bash
   docker compose ps -a extractor-discogs
   docker compose logs extractor-discogs | grep -E 'Detected Discogs data version|Using version|already processed|Starting processing phase|Resuming processing phase|All processing complete'
   just discogs-import-status --prod -f docker-compose.override.yml
   docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers | grep groovemap-discogs
   ```

   Each `Detected` or `Using version` line names the version the importer picked. Compare it with the newest
   `.extraction_status_<version>.json` from the last window (step 4 lists the volume). Act on what you find:
   - Only `already processed, skipping` for the version lux already had: nothing was loaded. Go to step 2.
   - A newer version, then `All processing complete`, the import status says finished, and every Discogs work queue
     shows 0: a newer dump was loaded on the old images. Go to step 2. It was loaded without dump versions, so the first
     load after the window still rewrites everything.
   - Processing lines without `All processing complete`, or a work queue above 0: a load is running. Let it finish.
     Never stop it in the middle. Run the import status again until it reports finished and the queues are empty.
   - A version older than one lux had already finished, or anything else you did not expect: stop now with
     `docker compose stop extractor-discogs tableinator graphinator`, keep the log, and ask. The upgrade waits.

2. **Stop `extractor-discogs` and keep it from starting after a reboot.**
   `docker compose stop extractor-discogs`, then `docker update --restart=no groovemap-extractor-discogs`. Docker
   restarts a stopped container whose policy is `always` when the daemon restarts, and the production overlay sets
   `always`. The deploy recreates the container with `always` again. Expect `docker compose ps -a extractor-discogs` to
   show it exited. Never start it on `v0.5.1` again: no `start`, no `up`, no restart. (The `docker update` behaviour is
   Docker's documented one. Not tested on lux.)
3. **Record every dead-letter depth.**
   `docker compose exec rabbitmq rabbitmqctl list_queues name messages | grep '\.dlq'` prints 16 lines: four
   consumers, four types each. Write the counts in the window's notes. Any count above 0 is handled as
   [Dead letters](#dead-letters-before-and-after-the-upgrade) says, before step 13.
4. **Copy the dumps you want to keep.** `discogs-ingestion` `v0.6.1` deletes every Discogs version but the newest
   two complete ones **at its first start**, even when it only logs `already processed, skipping`. That is
   `apply_retention` in `src/discogs/mod.rs`. `musicbrainz-ingestion` `v0.6.1` deletes every MusicBrainz version but
   the newest once it has processed one. List each volume with a throwaway container that never starts an extractor:

   ```bash
   IMG=$(docker inspect -f '{{.Config.Image}}' groovemap-rabbitmq)
   docker run --rm --network none --user 0:0 --entrypoint ls -v <project>_discogs_data:/v:ro "$IMG" -la /v
   docker run --rm --network none --user 0:0 --entrypoint ls -v <project>_musicbrainz_data:/v:ro "$IMG" -la /v
   ```

   Copy each older version you want, for example
   `docker compose cp extractor-musicbrainz:/musicbrainz-data/<version> <backup-dir>/` (`cp` reads a stopped
   container too), and check each copy with `du -sh` and `sha256sum` against the original. **The copies must be
   finished and checked before step 17**, the first step that starts a `v0.6.1` extractor. With `extractor-discogs`
   held, the Discogs copies must be done before step 22. A deleted dump cannot be brought back.
5. **Check that the secrets will start `catalog-api` `v0.22.0`.** Run this on lux. It prints two lines and never a
   value:

   ```bash
   docker exec -i groovemap-api python - <<'EOF'
   import base64, re
   def read(n):
       with open("/run/secrets/" + n) as f: return f.read().strip()
   j = read("jwt_secret_key"); e = read("encryption_master_key")
   print("jwt at least 32 bytes:", len(j.encode()) >= 32)
   try: ok = bool(re.fullmatch(r"[A-Za-z0-9_-]{43}=", e)) and len(base64.urlsafe_b64decode(e)) == 32
   except Exception: ok = False
   print("encryption key is url-safe base64 of 32 bytes:", ok)
   EOF
   ```

   Expect `True` twice. `just app-secrets-check-files` is not in the `1865c88` checkout, which is why this check runs
   in the container. `False` means a value someone made by hand. Stop and ask. Never regenerate either secret: a new
   signing secret signs everyone out, and a new master key makes the stored Discogs credentials unreadable.
6. **Check Valkey's memory limit.**
   `docker compose exec valkey sh -c 'VALKEYCLI_AUTH="$(cat /run/secrets/valkey_password)" valkey-cli CONFIG GET maxmemory'`.
   Expect `536870912` (512 MB, the compose default). `catalog-api` `v0.22.0` declares caches of up to about 241 MiB
   for a 512 MB `noeviction` store. A smaller limit: ask. (Not tested on lux.)
7. **Check free disk.** For each of `<project>_neo4j_data`, `<project>_musicbrainz_data` and
   `<project>_discogs_data`, run `df -h "$(docker volume inspect -f '{{.Mountpoint}}' <volume>)"` (as root if the
   path is not readable). **Neo4j's disk needs at least 5 GB free** for `brainzgraphinator`'s ledger, beyond its
   normal growth. The ledger holds one marker per MusicBrainz record. Lux's last full load held 5,903,813 releases,
   4,621,039 release groups, 3,032,660 artists and 355,197 labels
   ([hardware and sizing](homelab.md#hardware-and-sizing)), so 13,912,709 markers. At the release notes' 183 to 250
   bytes per marker, that is 2.55 to 3.48 GB. The 5 GB adds about 1.5 GB of margin over the top figure. The release
   notes' own 3 GB covers 10 million records, which is less than lux holds. Every figure here is an estimate: the bytes
   per marker were measured at 2 million markers on another machine. The MusicBrainz disk needs room for one more
   dump, and the Discogs disk for one more dump of about 11 GB. If any disk has less: ask.
8. **Find the visitor-address values.** Find Traefik's address on the network it shares with `explore` and
   `dashboard`:

   ```bash
   docker inspect -f '{{range $n, $c := .NetworkSettings.Networks}}{{$n}} {{$c.IPAddress}}{{"\n"}}{{end}}' <traefik-container>
   docker inspect -f '{{range $n, $c := .NetworkSettings.Networks}}{{$n}}{{"\n"}}{{end}}' groovemap-explore groovemap-dashboard
   ```

   The address on the shared network is the value for both `EXPLORE_FORWARDED_ALLOW_IPS` and
   `DASHBOARD_FORWARDED_ALLOW_IPS`. It stays right only while Traefik keeps that address, so ask the homelab
   repository to pin it (`ipv4_address`). If Traefik shares no network with them, it comes in through the published
   ports, and the value is the gateway ([Explore behind a reverse proxy](configuration.md#explore-behind-a-reverse-proxy)).
   Step 18 confirms the value. Also confirm the API's own setting:
   `docker network inspect <project>_groovemap -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}'` and
   `docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' groovemap-api | grep '^FORWARDED_ALLOW_IPS='` must
   both name `172.28.0.0/16`. If they differ, fix lux's override first.
9. **Check the dump-retention settings.** In lux's managed `.env`,
   `grep -E '^(MUSICBRAINZ|DISCOGS)_KEEP_VERSIONS=' .env | grep -vE '=[1-9][0-9]*$'` prints nothing, or only a blank
   entry. Any other line: fix it in `groovemap_host_env` first.
10. **Read the carried changes.** In any deployment checkout, read `git log --oneline 1865c88..<target>`, `<target>`
    being the commit the upgrade PR pins. `git diff 7b1d4ef <target> -- scripts/check-images.py docker-compose.yml docker-compose.prod.yml`
    must show no image change. If anything carried does not fit lux, stop and ask.
11. **Confirm the rollback commit and capture a recovery bundle.** In a checkout:

    ```bash
    git diff b592ee8 <target> -- docker-compose.yml docker-compose.prod.yml | grep -E '^[-+] +image:'
    diff <(git show 1865c88:scripts/check-images.py | grep -oE '"[A-Z_]+_IMAGE": "[0-9a-f]{64}"') \
         <(git show b592ee8:scripts/check-images.py | grep -oE '"[A-Z_]+_IMAGE": "[0-9a-f]{64}"')
    ```

    Both print nothing for `7b1d4ef`, checked when this plan was written: `b592ee8` pins lux's twelve images with this
    window's third-party images. Write `b592ee8` in the notes as the rollback commit. Then run
    `homelab-deploy --headless --preset groovemap-recovery-only`. Expect the manifest's `deployment_commit` to read
    `1865c88` and the bundle to hold `encryption_master_key`. If the capture fails, stop.
12. **Decide whether `extractor-discogs` is held in the window.** Open the current year's page on
    <https://data.discogs.com/>, the listing the extractor reads, and compare its newest `YYYYMMDD` with the newest
    complete version on the volume from step 4. Do this within the hour before step 14.
    - The same version: no hold. `v0.6.1` will log `already processed, skipping` and publish nothing.
    - Discogs has a newer one: the upgrade PR adds `services.extractor-discogs.deploy.replicas: 0` to lux's override.
      `scripts/deploy_helpers.py` accepts that change at both `b592ee8` and `7b1d4ef`: it fixes only `image`, `build`,
      `platform`, `container_name` and `profiles` on a stack service. `up --wait` with it returns 0, removes the
      container and never starts it. That was tested on a throwaway Compose stack with Docker Compose 5.8.1. A full
      deploy run with the override was not tested.

    The homelab PR then moves `groovemap_ref` to `<target>`, sets the settings above, moves the Cronduit
    `similar-artists` job's `image` to the new `ANALYTICS_ENGINE_IMAGE` digest
    ([Scheduling the nightly run](maintenance.md#scheduling-the-nightly-run)), and adds the hold if this step needs it.
    It is merged with the operator's approval.

### The window

13. **Check that nothing is loading.** The checks:
    - Every work queue (every name without `.dlq`) shows 0 in
      `docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers`.
    - `docker compose logs --tail 100 extractor-musicbrainz` shows no download or processing in progress.
    - `just discogs-import-status --prod -f docker-compose.override.yml` reports finished.
    - No `public.loader_extraction_latch` row for the current dumps is open.
    - No `insights.computation_log` row is `running`.
    - No backup of the `groovemap` database is running: `schema-init` needs brief `ACCESS EXCLUSIVE` locks on eight
      tables, and a long reader makes it exit 1.

    If any check fails, wait. An MB dump that `v0.6.1` half applied would count short under `v0.8.0`.
14. **Move the checkout and create the trigger tokens.** In lux's checkout, run
    `git fetch origin && git checkout --detach <target>`, then `just secrets-bootstrap`. It must report creating
    exactly `secrets/discogs_trigger_token.txt` and `secrets/musicbrainz_trigger_token.txt` and leave every other
    secret alone. Then `stat -c '%a %s %n' secrets/*_trigger_token.txt` prints `600` and a non-zero size for each. Run
    both as the checkout's owner account (`<runtime-user>`): files made as root fail the homelab play's check. The play does this
    itself in step 17, before `scripts/deploy.sh` starts. It hides the bootstrap output (`no_log`), and its own assert
    (both token files exist, are regular, `0600`, owned by `<runtime-user>`, not empty) takes the place of the report and the
    `stat` check above.
15. **Stop the writers and long readers.**
    `docker compose stop extractor-musicbrainz tableinator brainztableinator graphinator brainzgraphinator insights`.
    `extractor-discogs` is already stopped. Expect `docker compose ps -a` to show all seven exited. `api`, `dashboard`
    and `explore` keep serving until the deploy recreates them.
16. **Save every account's password hash, the one way back for sign-ins.** From its first successful sign-in on
    `catalog-api` `v0.22.0`, an account's stored hash is rewritten as `pbkdf2_sha256$600000$…` (`rehash_if_outdated`
    in `api/auth.py`, run by both sign-in routes), and `v0.18.0` cannot verify that format. So after the window
    **every account that merely signs in**, step 19's own sign-in check included, can no longer sign in on `v0.18.0`,
    not only accounts whose password changed. Save the hashes now, after step 15 and immediately before step 17. Run no
    `catalog-admin-setup` in between: `v0.18.0`'s `--email` changes a hash without moving `password_changed_at`, so the
    restore could not tell. On lux:

    ```bash
    umask 077; mkdir -p -m 0700 "$HOME/gm-lux-upgrade"
    docker exec <pg-container> psql -X -q -v ON_ERROR_STOP=1 -U <admin-user> -d groovemap \
      -c 'COPY (SELECT id, email, hashed_password, password_changed_at FROM users ORDER BY id) TO STDOUT WITH (FORMAT csv)' \
      > "$HOME/gm-lux-upgrade/users-hashes.csv"
    stat -c '%a %s' "$HOME/gm-lux-upgrade/users-hashes.csv"
    wc -l < "$HOME/gm-lux-upgrade/users-hashes.csv"
    docker exec <pg-container> psql -X -At -U <admin-user> -d groovemap -c 'SELECT count(*) FROM users'
    ```

    `<pg-container>` and `<admin-user>` are the container and superuser role of lux's external PostgreSQL server,
    the same ones [the catalog reset](catalog-reset.md#3-pre-flight) uses. Expect `600` with a non-zero size, and the
    two counts equal. If not, delete the file and ask. Never print the file: it holds every password hash. It stays
    on lux, in that `0700` directory outside the install directory. It never goes into the database, so `schema-init`
    sees no extra table, and never into any repository. If it must leave lux, encrypt it like the recovery bundle
    (SOPS with age). **Delete it** (`rm "$HOME/gm-lux-upgrade/users-hashes.csv"`) once a rollback is off the table: when
    the operator decides the final set stays, and at the latest when a later promotion replaces `b592ee8` as the
    rollback. The restore is rollback step 4.
17. **Deploy:** `homelab-deploy --headless --preset groovemap-only`. Expect `env-init` to refresh exactly the twelve
    `*_IMAGE` lines (keeping `.env.<timestamp>.bak`), `schema-init` to exit 0, and every GrooveMap service and the
    third-party services this set changes to be recreated: `neo4j`, `rabbitmq`, `valkey`, `valkey-exporter`
    (`v1.99.0` to `v1.100.0`) and `otel-collector` (`0.166.0` to `0.167.0`). `victoria-metrics` and `grafana` change
    their images too (`v1.157.0` to `v1.158.0`, `13.3.2` to `13.4.0`), but lux runs them at zero replicas, so the
    deploy starts neither. Anything else recreated: stop and ask. One failure is expected
    and harmless. If the deploy exits 1 naming `groovemap-brainzgraphinator` as unhealthy while step 18's ready line has
    not appeared yet, the split is still running. The container reads unhealthy after its 60 s start period and three
    failed 30 s probes. Wait for the ready line, then run the same deploy again. It recreates nothing and completes what the play skipped after the failure (the Grafana tasks and `lux-cronduit`). Not tested.
18. **Watch `brainzgraphinator` finish its split.**
    `docker compose logs -f brainzgraphinator | grep -E 'Split memberships|ready and consuming|Failed to|not removing data'`.
    Expect these lines, in order:
    - `Split memberships shared with Discogs into one edge per catalog` with `relationships_split`. It is absent when
      there was nothing to split.
    - `The withdrawal sweep is not removing data` with `mode=log-only`.
    - `musicbrainz-graph-enricher is ready and consuming MusicBrainz messages`.

    `Failed to split memberships shared with Discogs` or `Failed to prepare the withdrawal state` means the service
    exits and restarts in a loop. Then run `docker compose stop brainzgraphinator`, keep the log, and ask. The split is
    chunked and idempotent, so a restart continues where it stopped.
19. **Check the new set.** Every check is read-only. Each one has to pass before the next:
    - **Discogs extractor (skip it while held).** Run
      `docker compose logs extractor-discogs | grep -E 'Using version|Detected Discogs data version|already processed|Refusing to process|All processing complete'`.
      Expect `Using version <newest>`, `Version <newest> already processed, skipping`, and no `All processing complete`.
      `docker compose exec extractor-discogs cat /discogs-data/.discogs_high_water.json` names the same version in
      `newest_started`. An older version or `Refusing to process Discogs version` means stop:
      `docker compose stop extractor-discogs tableinator graphinator`. Do not purge, replay or delete anything. Keep the
      logs and the queue list, and ask. Never set `DISCOGS_RELOAD_VERSION` and never trigger a run to "fix" it.
    - **Versions.** `docker compose ps --format '{{.Service}} {{.Image}}'` shows the reviewed digests, and each service
      reports the version in the table at the top (its `org.opencontainers.image.version` label or its startup log).
    - **schema-init.** It exited 0. Its log has no `refusing to start`, `Schema drift` or retired-table refusal, and
      `SELECT * FROM public.database_schema_version` names `0.19.0`. A drift exit: leave the consumers stopped and roll
      back. Never edit columns in the window.
    - **Health.** Every service is `healthy` in `docker compose ps`. `tableinator` keeps its cap:
      `docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` prints
      `32212254720 32212254720`.
    - **Loaders.** `tableinator` logs `Out-of-order guard enabled`. `brainztableinator` logs `Reload mode shadow` and
      no `Out-of-order guard disabled` or `unavailable`. `graphinator` did not exit with `Neo4j schema incomplete`.
    - **api.** `http://localhost:8005/health` answers 200. With NLQ on, the log has no `is not served by the Anthropic
      API`, and `POST /api/auth/register` answers `403`.
    - **Trigger tokens, without starting a run.**
      `docker compose exec extractor-musicbrainz curl -s -o /dev/null -w '%{http_code}\n' -X POST http://localhost:8000/trigger`
      prints `401`, and the same for `extractor-discogs` once it runs. `503` means the extractor has no token.
    - **Visitor addresses.** One request through Traefik from a phone or laptop shows that device's LAN or Tailscale
      address at the start of the access line in `docker compose logs explore` and in `docker compose logs api`. One
      console sign-in through Traefik shows it in `docker compose logs dashboard`. Traefik's address in any of them
      means that setting is wrong: fix it in a follow-up PR (see [When a deploy stops on `brainzgraphinator`](#when-a-deploy-stops-on-brainzgraphinator)).
    - **A name with a slash, through Traefik.** Search `AC/DC` in Explore at the address Traefik serves and open the
      artist. Traefik `v3.6.4` to `v3.6.6` answer `400` to an encoded slash by default; move Traefik to `v3.6.7` or
      later, or allow it on the entry point, in the homelab repository. That is no reason to roll back.
    - **Console and admin sign-in.** From here on, each account that signs in can no longer sign in on `v0.18.0`
      without step 16's file (rollback step 4). The live feed badge reads `Live feed`. An operator without two-factor login signs
      in with the password alone. One with it is asked for the six-digit code. Recovery codes are not accepted there,
      and five wrong codes lock two-factor login for 15 minutes. Do not test wrong passwords: they count toward the lock.
    - **insights.** It logs `Scheduler started` with `start_utc` equal to `INSIGHTS_SCHEDULE_START`.
    - **Extractors.** Both answer `/health` 200 while idle. A MusicBrainz `503` after a failed run means alert, not
      restart. `extractor-musicbrainz` is not restarting, and its log has no
      `MUSICBRAINZ_KEEP_VERSIONS must be a whole number of 1 or more`.
20. **Capture a recovery bundle at the new commit:** `homelab-deploy --headless --preset groovemap-recovery-only`. It
    now includes the two trigger-token files.
21. **Only if accounts were erased on lux before:** `docker compose exec api catalog-admin-setup --scrub-erased-audit`,
    once. It rewrites only those audit rows.

### After the window

22. **If `extractor-discogs` was held:** once step 18's ready line is logged, a homelab PR removes the override, and the
    deploy runs again. Expect `Using version <newer>` and a download. That is the first full load (see the answers
    above). Then run step 19's Discogs and trigger-token checks.
23. **Reset passwords this way on `v0.22.0`.** Run `docker compose exec -it api catalog-admin-setup --reset-password <email>`.
    It asks for the new password at a hidden prompt (12 characters or more), or reads `ADMIN_PASSWORD_FILE`, and never
    takes it as an argument. It changes no role. `--email` makes the account an operator, so never use it to reset a
    password. `--unlock <email>` clears an account's sign-in locks. `scripts/reset-password.sh` does not work on lux:
    it runs `psql` in the `postgres` service, which the external-PostgreSQL overlay does not run, and it takes the
    password as an argument. The reset on `v0.18.0` is under the rollback. Not tested on lux.
24. **The first MusicBrainz dump (D1), when it completes.** `brainzgraphinator` logs one line per stream (`artists`,
    `labels`, `release-groups`, `releases`). Expect
    `MB_WITHDRAWAL=log-only: the withdrawal sweep would run; nothing was withdrawn` with `expected` equal to
    `applied`, and `nodes` and `relationships` at 0. `would be refused` with a `reason`, or non-zero counts, is
    unexpected on this graph: keep the lines and ask.
25. **Back to `seen`, after D1 has settled.** Read each `Seen-list shadow for musicbrainz.<kind>` line from
    `brainztableinator`. Each needs `matches = true` (`intact`, `refreshed_not_seen = 0` and `guard_passes`), and
    `seen_purge` should look like what upstream deleted or merged. A non-empty `.dlq` vetoes the purge, so empty it
    first ([Dead letters](#dead-letters-before-and-after-the-upgrade)). If every line passes, a homelab PR sets
    `RELOAD_MODE=seen`. If one fails, stay on `shadow` and ask. `intact = false` after an extraction that began before
    the deploy is expected; wait for the next one.
26. **The second MusicBrainz dump (D2).** The same four lines now count what `v0.6.1` left behind. `nodes` against
    `nodes_held`, and `relationships` against `relationships_held`, are what the first real sweep will remove. Above
    5 % of `held` and above 100 is logged as `would be refused` (`withdrawal_share`). Decide with the operator whether
    the removal is genuine. If it is, raise `MB_WITHDRAWAL_MAX_SHARE` above the logged share in the same PR as step 27.
27. **Switch `MB_WITHDRAWAL` to `true`.** Do it after D2's four lines are read, and before D3's `extraction_complete`:
    best while `extractor-musicbrainz` is idle, after D2 and before D3 starts (it checks every 3 days). A homelab PR
    removes the `MB_WITHDRAWAL` entry. Expect the recreated `brainzgraphinator` to log no `not removing data` warning.
    D3 then sweeps for real.
28. **After each Discogs load.** Read the four `groovemap-discogs-graphinator-<type>.dlq` depths and compare them with
    the earlier counts in the notes. Follow [Dead letters](#dead-letters-before-and-after-the-upgrade). `graphinator`
    logs `Not marking removed records` for a type whose `.dlq` holds messages. The first versioned load marks nothing,
    because nodes `v0.10.1` wrote carry no stamp and the marking skips them (`coalesce(last_seen_dump, dump_version)` in
    `mark_removed_records`). From the second versioned load on, records Discogs removed get `removed_from_discogs`, and
    `catalog-api` `v0.22.0` leaves them out of graph reads.

### Dead letters, before and after the upgrade

Queues are `groovemap-<source>-<consumer>-<type>.dlq`. A dead letter from before the window carries no `dump_version`
if `discogs-ingestion` `v0.5.1` published it, because every Discogs record from `v0.5.1` is unversioned. Lux's
MusicBrainz producer, `v0.5.1`, stamps `dump_version`; `0.4.0` and later all do. Look at the payloads in the RabbitMQ
management UI with Get messages and "Nack message requeue true". Replay means moving the messages back to the live
queue. No GrooveMap tool does it: use a shovel or the UI's move-messages action, which need the `rabbitmq_shovel`
plugin, and the UI action also `rabbitmq_shovel_management`. Neither is enabled by this deployment, and enabling them
is an operator step. Every `.dlq` is capped at 50,000 messages, dropping from the head.

| Consumer | Replay | Never | Discarding is right |
| --- | --- | --- | --- |
| `graphinator` (Discogs graph) | Always, after the load's `extraction_complete` has settled. An unversioned one from before the window is written as before while its node has no version, and acknowledged without a write once a versioned record has written the node (`unversioned_changes_skipped`). Either way it empties the queue | Purge. A non-empty `.dlq` stops removed-record marking for that type | Never |
| `tableinator` (Discogs SQL) | Versioned ones, after that run's `extraction_complete` has settled (an older copy is `superseded`, nothing written). Unversioned ones from before the window, only before the first versioned Discogs load finishes, while their rows have no `dump_version` yet | Replay an unversioned one after a versioned load: it is refused as `unversioned` and goes back, and keeps vetoing the purge | Unversioned dead letters after a versioned load has settled, once nothing in the queue is a real failure (`POST /admin/api/dlq/purge/{queue}` in the console purges the whole queue). See `discogs-sql-loader`'s [Unversioned dead letters](https://github.com/groovemap-music/discogs-sql-loader/blob/v0.8.1/docs/operations.md#unversioned-dead-letters) |
| `brainzgraphinator` (MusicBrainz graph) | Ones with a `dump_version`, from the dump in flight (an older one is skipped as `records_skipped_older`). Leave those from before the window alone until D1 completes. A replayed pre-window record stamps its node with an older dump, which makes D1's sweep include unstamped data | One without `dump_version`: it is a `ContractViolation` and blocks the stream | Pre-window ones after D1, and any whose dump is already superseded: the next dump resends every record. Discarding one of the dump in flight makes that dump's sweep refuse (`record_count_shortfall`) |
| `brainztableinator` (MusicBrainz SQL) | Ones of the newest dump. With the guard on (`database-schema` `v0.19.0`), an older one is acknowledged without a write | Expect a replay to restore older values: it no longer does | Older ones, or records that can never be written (fix the producer). A non-empty `.dlq` vetoes the purge, also in `shadow` |

### When a deploy stops on `brainzgraphinator`

`brainzgraphinator` `v0.8.0` reports `unhealthy` from the moment a record is dead-lettered (`FLAG_CONTRACT_VIOLATION`,
in every `MB_WITHDRAWAL` mode) or a sweep is refused. Only a real sweep (`MB_WITHDRAWAL=true`) of a newer, clean dump
lifts it. In `log-only` and `false` nothing lifts it. Restarting does not either. `deploy.sh` runs
`docker compose up -d --wait`, which exits 1 for an unhealthy container, changed or not.

| Later deploy | Can it stop on `brainzgraphinator`? |
| --- | --- |
| The window itself (step 17) | Yes, while the split runs; step 17 says what to do |
| Releasing the Discogs hold (step 22), `RELOAD_MODE=seen` (step 25), a visitor-address fix | Yes, if any MusicBrainz record was dead-lettered since the deploy |
| `MB_WITHDRAWAL` to `true` (step 27) | Yes, in the same case: the block persists across the switch until D3 sweeps |
| A raised `MB_WITHDRAWAL_MAX_SHARE` | Yes, always: the `withdrawal_share` block stays until the next dump sweeps |
| A rollback to `b592ee8` | No: `v0.6.1` answers 200 from process start |

Before each of these, read the state:

```bash
docker inspect -f '{{.State.Health.Status}}' groovemap-brainzgraphinator
docker compose exec brainzgraphinator python -c "import urllib.request as u, urllib.error as e
try: print(u.urlopen('http://localhost:8001/health').read().decode())
except e.HTTPError as x: print(x.read().decode())"
```

If it reads `healthy`, deploy as usual. If it reads `unhealthy` with a stream under `withdrawal_blocked`, deploy this
way:

1. Run the deploy as planned: `homelab-deploy --headless --preset groovemap-only`. It writes `.env`, and
   `docker compose up -d --wait` creates or recreates every changed service before it waits.
2. Expect it to fail: Compose prints `container groovemap-brainzgraphinator is unhealthy`, `deploy.sh` exits 1, and the
   play reports the deploy as failed. Nothing else is wrong.
3. Wait for everything else, the way [Reading `withdrawal_blocked`](release-records.md#reading-withdrawal_blocked)
   documents: `docker compose up -d --wait --no-deps $(docker compose ps --services --status running | grep -vx brainzgraphinator)`.
   Only running services are named, so the one-shot `schema-init` is not run again. Expect exit 0 and every listed
   service `healthy`. If it still fails, the failure is not the block: read which container it names and ask.
4. Check the change took effect: `Reload mode seen` in `docker compose logs brainztableinator` for step 25. For a change
   to `brainzgraphinator` itself (steps 26 and 27),
   `docker inspect -f '{{.State.StartedAt}}' groovemap-brainzgraphinator` is later than the deploy, and its log has no
   `not removing data` warning. It stays `unhealthy` until the next clean dump sweeps.
5. Rerun the same preset once the ready line has appeared. In the window, that completes what the play skipped after the
   failure: the Grafana dashboard copy, the datasource, the shared-Grafana restart, the checklist line and
   `lux-cronduit`, which otherwise keeps the old analytics-engine image. A `withdrawal_blocked` stop is not cleared by a
   rerun, so for that case steps 1 to 4 above apply. The recovery bundle is never part of `groovemap-only`: capture it
   with `--preset groovemap-recovery-only` when step 20 or the plan asks for it.

`deploy.sh` exiting 1 was reproduced for an unchanged unhealthy container. For one the deploy just recreated, steps 2
to 4 were not tested. A block is no reason to roll back.

### Known issues, and what this set fixes

- **Fixed:** `catalog-admin-setup --email` used to be the only way to reset a password, and it made the user an
  operator. `catalog-api` `v0.21.0` adds `--reset-password`.
- **Fixed:** the lockout counted wrong passwords per email for everyone. Since `v0.21.0` it counts per account and
  address, which is why the two visitor-address settings matter.
- **Fixed:** records dead-lettered during a load were marked `removed_from_discogs` (`discogs-graph-enricher`
  `v0.11.0`). `v0.11.1` marks nothing for a type while its `.dlq` holds messages.
- **Still open:** credits and collaborator pages for a name with a slash. `catalog-api` `v0.22.0` accepts the slash,
  but `graph-explorer` `v0.10.1` still refuses it on those routes until it promotes the new routes registry.
- **Still true:** until one full Discogs load on the new images has finished, lux's Discogs rows and nodes have no
  stored dump version, so the only guard against an older dump is the extractor's high-water mark (step 19's first
  check).

### Rollback to `b592ee8`

Roll back the whole set, never one image. `check-images.py` refuses mixed sets, and a deployment override cannot pin an
image on a stack service (deploy exits 3). Never use the recovery bundle's `deployment_commit` (`1865c88` pins
`neo4j` `2026.10.2`).

1. **Clear catalog-api's revocation markers, or wait.** `v0.21.0` and later write `password_changed:<user>` as
   decimal seconds. `v0.18.0` reads it with `int()` (`api/auth.py`, read in the code) and raises, so that account's
   requests fail. Either wait at least an hour after the last password change, reset or erasure, or run
   `docker compose exec valkey sh -c 'export VALKEYCLI_AUTH="$(cat /run/secrets/valkey_password)"; valkey-cli --scan --pattern "groovemap:password_changed:*" | xargs -r valkey-cli DEL'`.
   Deleting them lets those accounts' older tokens stand. Not tested.
2. **Homelab PR.** It moves `groovemap_ref` to `b592ee8` and the Cronduit job's `image` back. It holds both
   extractors at zero replicas through the homelab switches, which write `services.<extractor>.deploy.replicas: 0` into
   lux's override (the reasons are below). Homelab has both switches, `groovemap_extractor_discogs_disabled` and
   `groovemap_extractor_musicbrainz_disabled`; the musicbrainz one lands with the upgrade PR, so no manual stop is
   needed. The settings and the trigger-token files can stay, because the older images ignore
   them. Merge it with the operator's approval.
3. **Deploy and check.** Run `homelab-deploy --headless --preset groovemap-only`. Then
   `docker compose ps --format '{{.Service}} {{.Image}}'` should show the twelve previous digests (listed at
   `b592ee8` in `scripts/check-images.py`), `neo4j:2026.11.0-community` with the same `rabbitmq` and `valkey`, and no
   extractor. A full deploy run with the zero-replica overrides was not tested. If the deploy refuses them, drop
   them and stop both extractors the moment it returns.
4. **Restore the saved hashes.** With `v0.18.0` running after step 3, on lux:

   ```bash
   { cat <<'SQL'
   BEGIN;
   CREATE TEMP TABLE saved_hashes (id uuid PRIMARY KEY, email text NOT NULL, hashed_password text NOT NULL,
     password_changed_at timestamptz) ON COMMIT DROP;
   COPY saved_hashes FROM STDIN WITH (FORMAT csv);
   SQL
     cat "$HOME/gm-lux-upgrade/users-hashes.csv"
     cat <<'SQL'
   \.
   WITH restored AS (
     UPDATE users u SET hashed_password = s.hashed_password
     FROM saved_hashes s
     WHERE u.id = s.id
       AND u.email = s.email
       AND u.password_changed_at IS NOT DISTINCT FROM s.password_changed_at
       AND u.hashed_password LIKE 'pbkdf2\_sha256$%'
       AND s.hashed_password NOT LIKE 'pbkdf2\_sha256$%'
     RETURNING u.id)
   SELECT count(*) AS restored FROM restored;
   COMMIT;
   SQL
   } | docker exec -i <pg-container> psql -X -q -v ON_ERROR_STOP=1 -U <admin-user> -d groovemap -At
   ```

   It prints one number, the accounts restored, and nothing else. An error rolls the whole transaction back. It puts
   back an account's saved hash only when all of these hold, each read in the code at both tags:
   - The same row and not erased: `id` and `email` match. `v0.22.0`'s erasure replaces the email and the hash and
     leaves `password_changed_at`.
   - The password did not change: `password_changed_at` is unchanged. Every `v0.22.0` change, reset and
     `catalog-admin-setup` write goes through `SET_PASSWORD_SQL`, which moves it forward, and the upgrade at sign-in
     leaves it alone. `v0.18.0`'s own change and reset set it to `NOW()`.
   - The current hash is the new format, which only `v0.20.0` and later write, and the saved one the old.

   A restored hash is the account's same password in the old format, so nothing else changes: no
   `password_changed_at`, no Valkey marker (step 1 handled those), no session and no app token. Roles stay as they
   are now. The temporary table is gone at `COMMIT`, and a second run prints `0`. It is safe while `v0.18.0` serves:
   those accounts cannot sign in before it, and a reset on `v0.18.0` moves `password_changed_at`, so the restore skips
   that account. Then list the active accounts that still cannot sign in:

   ```bash
   docker exec -i <pg-container> psql -X -At -U <admin-user> -d groovemap <<'SQL'
   SELECT id, email, is_admin FROM users WHERE is_active AND hashed_password LIKE 'pbkdf2\_sha256$%' ORDER BY email;
   SQL
   ```

   These are the accounts whose password changed after the window and the accounts created since. They take the
   reset path in the table below. Both statements were tested on a throwaway PostgreSQL 19 with made-up rows, each
   shaped by the code's own SQL:
   - A rehashed account was restored, also with `password_changed_at` empty.
   - A changed password, an erased account and a new account were left alone.
   - An account that never signed in was untouched.
   - A second run restored 0.

   Not tested on lux.

What each service does after the rollback, read in the code at both tags:

| Service | After the rollback | What stays from the final set |
| --- | --- | --- |
| `api` `v0.18.0` | Reads the Discogs credentials `v0.22.0` encrypted: the same Fernet key, derived by HKDF-SHA256 with `oauth-tokens` from the same `ENCRYPTION_MASTER_KEY` (`api/auth.py`), and it decrypts the app's consumer key and secret in `api.py`, `syncer.py`, `setup.py` and `routers/insights_compute.py`. With the key missing it sends the ciphertext and Discogs calls fail. With a different key every Discogs call fails. TOTP secrets use the same `totp-secrets` derivation | `v0.22.0` rewrites an account's hash as `pbkdf2_sha256$600000$…` at **every successful sign-in**, not only at a password change, and `v0.18.0` verifies only `<salt>:<key>`. Every account that signed in after the window gets its old hash back from rollback step 4, with its roles and password unchanged. That needs step 16's file. The accounts step 4 lists, whose password changed after the window or that were created since, cannot sign in until their password is reset on `v0.18.0`, and for them **there is no role-preserving reset on `v0.18.0` without email.** The sign-in page's reset (`POST /api/auth/reset-request`) works only if Resend is set up on lux; without it, `v0.18.0`'s log channel logs `Password reset link generated` and not the link (`api/notifications.py`). For an operator account, `docker compose exec -it api catalog-admin-setup --email <email>` asks for the password at a hidden prompt (or reads `ADMIN_PASSWORD_FILE`) and writes `v0.18.0`'s own form, but it makes any account an operator, so never use it for an ordinary user. Not tested. Encrypted values stay encrypted. Audit addresses that step 21 scrubbed stay scrubbed. Whether `v0.18.0` reads cache entries `v0.22.0` left in Valkey was not checked |
| `dashboard` `v0.5.1`, `explore` `v0.9.2` | Agree with `v0.18.0`. `b592ee8` passes no `DASHBOARD_FORWARDED_ALLOW_IPS`. `v0.9.2` lacks the `v0.10.0` path-traversal fix, which lux, reachable only from the LAN and Tailscale, accepts | Nothing |
| `tableinator` `v0.7.1` | Writes rows without reading or updating `dump_version`. With the extractor held it receives nothing | The `dump_version` values in the Discogs rows and the `loader_extraction_latch` records |
| `graphinator` `v0.10.1` | Ignores the properties `v0.11.2` added. With the extractor held it receives nothing | `dump_version`, `last_seen_dump`, `projection_version` and `removed_from_discogs` on the nodes. `catalog-api` `v0.18.0` does not filter `removed_from_discogs`, so marked records show again. Artist and label edges `v0.11.2` pruned stay deleted |
| `brainzgraphinator` `v0.6.1` | Its membership write is `MERGE (a)-[r:MEMBER_OF]->(b) SET r.source = 'musicbrainz'` (`_projections.py`). On a pair the split made into two edges, the `MERGE` matches both and labels the Discogs edge MusicBrainz's. That is why `extractor-musicbrainz` is held too. What a later re-split makes of such pairs was not checked | The split edges and their `mb_created` marks, the ledger (about 3.5 GB) with its four constraints, the `MusicBrainzEnricherState` nodes, `mb_dump_version` stamps, and whatever a `true` sweep withdrew |
| `brainztableinator` `v0.9.1`, `schema-init` `v0.17.0` | `v0.17.0` accepts the added columns and lists. `v0.9.1` ignores them | The `dump_version` columns, the four MusicBrainz seen lists, `public.database_schema_version`, and every entity a `seen` purge deleted |
| Both extractors `v0.5.1` | Held at zero replicas. `extractor-discogs` because `v0.5.1` can publish an older Discogs dump and re-announces a finished version. `extractor-musicbrainz` because every dump it sends would reach `brainzgraphinator` `v0.6.1` (row above). Never start either to "see what happens", never trigger a run, and never delete `.discogs_high_water.json`. **What ends the holds:** the homelab PR that moves `groovemap_ref` forward again to a commit pinning `discogs-ingestion` `v0.6.1` or later and `musicbrainz-graph-enricher` `v0.8.0` or later, which is the final set, removes both switches in the same PR. Never remove one on its own while lux runs `b592ee8` | The dumps the new extractors deleted (only step 4's copies bring them back) |
| `insights` `v0.11.1` | Runs as before the window | The insights rows `v0.12.0` wrote |

**What cannot be undone:** the third-party images and what they wrote to their volumes, the deleted dumps, the schema
additions, the password hashes of accounts that changed their password or were created after the window (rollback
step 4 restores the others), the scrubbed audit addresses, the graph rewrites listed above, and the
entities a `seen` purge deleted. Everything else rolls back with the images.

## Lux: Neo4j Browser over https

Lux's Traefik serves the Neo4j Browser on a hostname under the homelab's own domain, shown here as
`groovemap-neo4j.example.net`, which resolves to a LAN address, shown here as `192.168.1.20`. Neo4j refuses a forwarded hostname that resolves to a private address unless
`server.http.x_forward.private_ips_enabled` is true, so with only `NEO4J_X_FORWARD_ALLOW_HOSTS` set,
discovery still hands back `http://` URLs and `debug.log` logs `Rejected X-Forwarded-Host
'groovemap-neo4j.example.net' from 127.0.0.1: private IP address blocked` on every request. Homelab must set both
variables in lux's managed `.env` (through Ansible, not by hand):

```bash
NEO4J_X_FORWARD_ALLOW_HOSTS=groovemap-neo4j.example.net
NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS=true
```

Applying it recreates `neo4j` only (`docker compose up -d --no-deps neo4j`), a short graph outage that needs
operator approval. Afterwards `curl -s -H 'Accept: application/json' https://groovemap-neo4j.example.net/` returns
`https://groovemap-neo4j.example.net/...` URLs and the warning is gone. Details:
[Neo4j behind a reverse proxy](configuration.md#neo4j-behind-a-reverse-proxy).

