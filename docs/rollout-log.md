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
  pins (the run on v0.4.5 and v0.6.1 is recorded in the [promotion record](maintenance.md#promotion-of-the-reset-release-set-2026-11-05)). A pin-only upgrade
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
[the promotion record](maintenance.md#promotion-of-database-schema-v063-and-discogs-sql-loader-v043-2026-11-04) (or the `.env.<timestamp>.bak` that `env-init` left, which holds what lux actually ran) and recreate only that service with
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
[promotion record](maintenance.md#promotion-of-discogs-sql-loader-v044-and-discogs-graph-enricher-v060-2026-11-05) (or the `.env.<timestamp>.bak` pin) and recreate only that
service with `up -d --no-deps`. The newly written Neo4j properties stay; `v0.5.0` ignores them.

## Lux reset: the release set on a fresh database

Applies to the reset: a new, empty PostgreSQL and Neo4j, then the Discogs load. Pins, all from the
[promotion record](maintenance.md#promotion-of-the-reset-release-set-2026-11-05): `database-schema`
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

Pins and revisions are in the [promotion record](maintenance.md#promotion-of-the-2026-11-07-release-set).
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
   `extractor-musicbrainz` (`v0.4.1`, which re-encodes the dump with a multi-threaded xz, `MUSICBRAINZ_XZ_THREADS`, default 6; see the [v0.4.1 record](maintenance.md#promotion-of-musicbrainz-ingestion-v041-2026-11-07)), `brainztableinator` (SQL loader `v0.6.1`, which serializes concurrent releases that resolve to one Discogs release; see the [v0.6.1 record](maintenance.md#promotion-of-musicbrainz-sql-loader-v061-2026-11-07)) and `brainzgraphinator`
   (graph enricher `v0.5.0`). Recreate between runs, never mid-extraction, and `brainztableinator` only after
   step 3 (stop it before `schema-init` if it is running).

**Schema `v0.9.0` supersedes `v0.8.0` in this order** (see its
[record](maintenance.md#promotion-of-database-schema-v090-2026-11-07)). Step 3's `schema-init` now runs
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
[record](maintenance.md#promotion-of-database-schema-v0100-analytics-engine-v070-and-catalog-api-v0100-2026-11-07).

**Rollback.** Set a pin back to the rollback digest in the record and recreate only that service with
`up -d --no-deps`. Never roll the schema back; `v0.8.0` is additive, so `catalog-api` `v0.7.0` and the
`v0.7.0` loaders still run on it, except that `discogs-sql-loader` `v0.4.5` ignores `purge_vetoed`.

## Lux upgrade: the 2026-11-09 set

Pins, revisions and rollback digests are in the
[promotion record](maintenance.md#promotion-of-the-2026-11-09-set-database-schema-v0130-discogs-sql-loader-v060-musicbrainz-sql-loader-v070-and-discogs-graph-enricher-v070).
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
[promotion record](maintenance.md#promotion-of-the-seen-list-keeper-loaders-2026-12-06-discogs-sql-loader-v071-and-musicbrainz-sql-loader-v090).

**Status: deployed on lux 2026-12-06** at deployment `f6746a5`. It did not go through the loader-only steps below. A full
homelab deploy (`deploy-groovemap.yml`, after homelab PR #352) ran the playbook, which recreated the same two loaders
(`tableinator`, `brainztableinator`) at 21:17:41Z and re-ran the one-shot inits. The playbook was harmless that time only
because the two loader pins were the only ones that differed. The full record, with the checks, is in
[Lux upgrade to deployment `f6746a5`](maintenance.md#lux-upgrade-to-deployment-f6746a5-2026-12-06).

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
[promotion record](maintenance.md#promotion-of-the-2026-12-07-release-set). The steps below are the plan; the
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
[promotion record](maintenance.md#promotion-of-the-2026-12-07-release-set)) by moving `groovemap_ref` back to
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
[promotion record](maintenance.md#promotion-of-the-2026-12-08-follow-up-releases). The steps below are the plan; the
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
[promotion record](maintenance.md#promotion-of-the-2026-12-08-follow-up-releases)) by moving `groovemap_ref` back to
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

## Lux upgrade: the 2026-12-26 release set

Pins, revisions, rollback digests and the breaking-change table are in the
[promotion record](maintenance.md#promotion-of-the-2026-12-26-release-set). This section is the plan; nothing below
has run yet. Every step that changes lux needs the operator's approval.

**What changes.** All twelve GrooveMap images move, so every GrooveMap service and one-shot is recreated:
`schema-init` (`database-schema` `v0.19.0`), `api` (`catalog-api` `v0.20.0`), both extractors (`v0.6.1`), `graphinator`
(`v0.11.0`), `brainzgraphinator` (`v0.7.0`), `tableinator` (`v0.8.0`), `brainztableinator` (`v0.10.0`), `dashboard`
(`operations-console` `v0.7.0`), `explore` (`v0.10.1`), `insights` and its two jobs (`v0.12.0`), and `store-check-postgres` (`postgres`
`v19.0.3`; lux's PostgreSQL itself is external and is not touched). `schema-init` adds columns and tables. The
extractors start deleting old dumps and need trigger tokens. Four of the twelve are the final patch releases (both
extractors, `dashboard` and `explore`; see [the final lux set](maintenance.md#the-final-lux-set-four-patch-releases)), and
the `discogs-ingestion` one is the reason the Discogs extractor starts only on its new image (step 6). Plan a whole-stack window of a few hours: the first
`graphinator` start runs a full stats sweep, the first `brainzgraphinator` start splits shared memberships before it
reports ready, and nothing should extract or reload meanwhile.

**Also carried if lux is still on `1865c88`.** The last rollout record above moved `groovemap_ref` to `1865c88`.
If step 3's recovery bundle still names it, the same deploy also brings `main`'s changes since then, which this
promotion did not review for lux: Dependabot image bumps (`rabbitmq` `4-management` rebuilt, `neo4j`
`2026.10.2` to `2026.11.0`, `valkey` `9.2.2`, and the observability images, which lux's shared monitoring may not
run), production PostgreSQL, Neo4j and RabbitMQ published on loopback only (`4dff7b0`: a client that reaches them
from another machine, Traefik included if it uses the published port, needs `DATA_BIND_ADDRESS`), secrets that must be
`0600` and may not be `secrets.example` placeholders (`cd164ed`), and `COMPOSE_FILE` written by deploy (`e3ba96d`).
Read `git log 1865c88..<merged commit>` before the window and stop if any of it does not fit lux.

**The third-party images move forward for good.** Those bumps recreate `neo4j` on `2026.11.0` (from `2026.10.2`),
`rabbitmq` on `4.4.2` (from `4.4.1`, the same `4-management` tag rebuilt) and `valkey` on `9.2.2` (from `9.2.1`,
if lux runs the bundled one), and each of them keeps its data in a volume. Neo4j's
[Upgrade and Migration Guide](https://neo4j.com/docs/upgrade-migration-guide/current/) says, under
*Downgrades*: "Neo4j does not support downgrades. If the upgrade or migration is not successful, you have to do a
full rollback, including restoring a pre-upgrade or a pre-migration backup." So once `neo4j` `2026.11.0` has
started on lux's graph, `2026.10.2` must never start on it again, and a rollback to `1865c88` is not safe. The
rollback below keeps the newer third-party images and moves only the twelve GrooveMap images back; it needs no
Neo4j backup, which this plan does not take. RabbitMQ's and Valkey's own downgrade rules were not checked (the
RabbitMQ documentation could not be fetched for this plan), so treat their data the same way: never start an
older `rabbitmq` or `valkey` on these volumes. `otel-collector` and `redis-exporter` keep no data, and lux's shared
monitoring runs none of `grafana`, `victoria-metrics` or `victoria-traces`.

### Settings to choose before the window

All of these go in lux's managed `.env` through the homelab repository's `groovemap_host_env`, never by hand on
the host. The trigger tokens are files, not settings (step 5). A setting chosen as "unset" has no entry at all: Compose passes a
blank entry (`NAME=`) to the container as an empty string, and for `NLQ_MODEL` that stops the API
([Unset, never blank](configuration.md#effective-compose-inputs)).

| Setting | Value for lux | Why |
| --- | --- | --- |
| `RELOAD_MODE` | `shadow` for this window and one full MusicBrainz extraction after it; then `seen` again (step 9) | lux runs `seen`. `musicbrainz-sql-loader` `v0.10.0` starts purging whole entities, and its four new seen lists are empty. Its release notes require one shadow reload first |
| `EXPLORE_FORWARDED_ALLOW_IPS` | Traefik's own address as Explore sees it: one address, never a whole network, never `*` | Until it lists Traefik, catalog-api's per-address limits count every visitor as Traefik. How to find the address is in step 8 |
| `EXPLORE_PUBLIC_URL` | lux's public Explore origin, `https://` with no path (example: `https://groovemap.example.net`) | Link previews otherwise point at groovemap.music |
| catalog-api `FORWARDED_ALLOW_IPS` | Nothing, if `docker network inspect <project>_groovemap -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}'` prints `172.20.0.0/16`. Otherwise that subnet, in lux's override under `services.api.environment` ([configuration](configuration.md#explore-behind-a-reverse-proxy)) | catalog-api must trust Explore, and its default is `172.20.0.0/16` |
| `INSIGHTS_SCHEDULE_START` | A UTC `HH:MM` outside every reload window, with at least three hours free after it | `analytics-engine` `v0.12.0` runs a full cycle (rarity takes about two hours) at that time every `INSIGHTS_SCHEDULE_HOURS` (24 by default, so daily), and nothing at a restart; see [the catalog reset](catalog-reset.md) |
| `REGISTRATION_ENABLED` | Unset (no entry, not a blank one), unless lux should accept public sign-ups (then `true`) | `catalog-api` `v0.19.0` closes self-service registration by default. Existing accounts are unaffected |
| `NLQ_MODEL` | Unset: no `NLQ_MODEL` entry at all. Remove any that names `claude-sonnet-4-20250514`, and never leave `NLQ_MODEL=` blank | With NLQ on, `catalog-api` `v0.19.0` refuses to start on a retired model, and `v0.20.0` also on a blank one (the empty string reaches it; see [Unset, never blank](configuration.md#effective-compose-inputs)). Unset uses `claude-sonnet-5-5` |
| `DISCOGS_KEEP_VERSIONS`, `MUSICBRAINZ_KEEP_VERSIONS` | The defaults, `2` and `1` (no entry), or larger whole numbers in digits. Check the value before the window (step 1) | Older dumps are deleted. From `musicbrainz-ingestion` `v0.6.1` a `MUSICBRAINZ_KEEP_VERSIONS` that is not a whole number of 1 or more (`0`, `-1`, `1.5`, `two`, `3x`) **stops the extractor at startup**, before it downloads or deletes anything; `v0.6.0` read it as `1`. Unset or blank is `1`. `DISCOGS_KEEP_VERSIONS` of `0`, a negative number or a non-number has stopped startup since `v0.6.0` |
| `DISCOGS_MAX_MALFORMED_RECORDS`, `MUSICBRAINZ_MAX_SKIPPED_LINES`, `MUSICBRAINZ_MAX_RECORD_DROP_PERCENT`, `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` | Unset: no entry, not a blank one. A blank behaves like unset in these releases, but only by fallback | The safe defaults. Set `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` only if a later dump is refused for a genuine drop, to the version its message names, and remove it once that version is announced |

### Order

1. **Not during a running extraction or reload.** Every consumer restarts. Go ahead only when the work queues are
   empty (`docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers`), neither extractor's log
   shows a download or parse in progress (`docker compose logs --tail 100 <service>` reads a stopped container too), and no `public.loader_extraction_latch` row for the current dumps is open.
   No rarity run may be in progress (`insights.computation_log` has no `running` row), and no backup of the
   `groovemap` database may run during the window: `schema-init` needs a brief `ACCESS EXCLUSIVE` lock on eight
   entity tables, and a long reader makes it time out and exit 1. Also check `MUSICBRAINZ_KEEP_VERSIONS` in lux's managed
   `.env` (and in `groovemap_host_env` in the homelab repository, which writes it): it must have no entry, or be
   digits of 1 or more. On lux, `grep -E '^(MUSICBRAINZ|DISCOGS)_KEEP_VERSIONS=' .env | grep -vE '=[1-9][0-9]*$'`
   prints nothing, or only an entry left blank (a blank one means the default). A typo such as `3x` or `0` would stop
   `extractor-musicbrainz` at startup in step 7; fix it in `groovemap_host_env` first.
   Also record, once, the depth of every dead-letter queue, so old dead letters are not mistaken for new ones after a load:
   `docker compose exec rabbitmq rabbitmqctl list_queues name messages | grep -E 'groovemap-discogs-graphinator-.*\.dlq'`
   (read-only; four lines, one per type). Write the four counts in the window's notes.
2. **Copy the dumps you want to keep.** The new extractors delete older dumps after their next complete run, and a
   deleted dump cannot be restored. List what is on disk with a throwaway container that mounts each volume read-only, so it
   works whether the extractors are running or stopped and never starts one. It reuses an image already on lux (the
   running `rabbitmq` container's), with no network:

   ```bash
   IMG=$(docker inspect -f '{{.Config.Image}}' groovemap-rabbitmq)
   docker run --rm --network none --user 0:0 --entrypoint ls -v <project>_discogs_data:/v:ro "$IMG" -l /v
   docker run --rm --network none --user 0:0 --entrypoint ls -v <project>_musicbrainz_data:/v:ro "$IMG" -l /v
   ```

   Discogs keeps the two newest complete versions (four `.xml.gz` files and a state marker each); MusicBrainz keeps
   only the newest processed `YYYYMMDD-HHMMSS` directory. Copy each older one you want off the volume, for example
   `docker compose cp extractor-musicbrainz:/musicbrainz-data/<version> <backup-dir>/` (`cp` also reads a stopped
   container; for Discogs use `docker compose cp extractor-discogs:/discogs-data/<file> <backup-dir>/` the same way), and check the copies
   (`du -sh` and `sha256sum` against the originals). Also check that the MusicBrainz volume has room for two dumps,
   since the next one downloads before the old one is deleted.
3. **Capture a recovery bundle and choose the rollback commit, before anything changes.** Run
   `homelab-deploy --headless --preset groovemap-recovery-only` and stop if the capture fails. Its manifest's
   `deployment_commit` is what lux runs now (expected `1865c88`), and it is **not** the rollback commit: it pins
   `neo4j` `2026.10.2`. The rollback commit is `b592ee8`, the last `main` commit before the 2026-12-26 promotion, and
   it stays that however many commits land after it (the first parent of the merge that lands this plan is not it:
   `main` pins the new releases by then). It pins the same twelve GrooveMap digests as `1865c88`
   with the third-party images this window deploys. Check it in a deployment checkout, `<running>` being the
   manifest's `deployment_commit`, `<rollback>` that commit and `<merged>` the one step 4 deploys:

   ```bash
   git diff <rollback> <merged> -- docker-compose.yml docker-compose.prod.yml | grep -E '^[-+] +image:'
   diff <(git show <running>:scripts/check-images.py | grep -oE '"[A-Z_]+_IMAGE": "[0-9a-f]{64}"') \
        <(git show <rollback>:scripts/check-images.py | grep -oE '"[A-Z_]+_IMAGE": "[0-9a-f]{64}"')
   ```

   Both must print nothing: no third-party image differs between the two commits, and the rollback commit's
   twelve reviewed digests are those lux runs today. (The GrooveMap images are `${…_IMAGE}` variables in Compose,
   so only third-party image lines can appear in the first diff.) Write the rollback commit into the window's
   notes. If either command prints a line, stop and ask before going on. `main`'s homelab smoke passed at
   `b592ee8`, which is this exact combination: the previous twelve images with `neo4j` `2026.11.0`, `rabbitmq`
   `4.4.2` and `valkey` `9.2.2`.
4. **Homelab PR.** Once this promotion is merged here, one homelab PR moves `groovemap_ref` (in
   `playbooks/deploy-groovemap.yml`) to the merged deployment commit, sets the settings above in
   `groovemap_host_env`, and moves the Cronduit `similar-artists` job's `image` to the new
   `ANALYTICS_ENGINE_IMAGE` digest ([Scheduling the nightly run](maintenance.md#scheduling-the-nightly-run)). Merge
   it with the operator's approval.
5. **Update the checkout and create the trigger tokens, before any service restarts.** In lux's deployment
   checkout: `git fetch origin && git checkout --detach <merged commit>`, then `just secrets-bootstrap`. It must
   report creating exactly `secrets/discogs_trigger_token.txt` and `secrets/musicbrainz_trigger_token.txt`, say the
   tokens are new, and leave every existing secret untouched. Check:
   `stat -c '%a %s %n' secrets/discogs_trigger_token.txt secrets/musicbrainz_trigger_token.txt` prints `600` and a
   non-zero size for each. If the homelab play is the only thing allowed to write the checkout, do this step
   through it instead, but it must happen before step 7: the production overlay hands both files to `api` and the
   extractors.
6. **Stop the writers and the long readers**, so `schema-init`'s brief `ACCESS EXCLUSIVE` locks find no open
   transaction:
   `docker compose stop extractor-discogs extractor-musicbrainz tableinator brainztableinator graphinator brainzgraphinator insights`.
   Check that `docker compose ps -a` shows all seven exited. `api`, `dashboard` and `explore` keep serving until
   step 7 recreates them; their reads are short.

   **`extractor-discogs` may already be stopped, because the operator stopped it ahead of the window. Leave it stopped,
   and never start it before step 7 with `docker compose start`, `up` or a restart.** The image it would start is the
   old `v0.5.1`, which rechecks at every start and can publish an older dump when one Discogs year page fails to load.
   The purge in `discogs-sql-loader` `v0.7.1` and `v0.8.0` then deletes rows the older dump lacks (unless 90 % or more
   of a table would go), and lux's loaders store no dump version yet to refuse it. No full Discogs load may happen on
   lux before `v0.6.1` is running. Step 7 starts the extractor on the `v0.6.1` image, and step 8's first check confirms
   it. Before step 7, check the checked-out commit, not Compose: `.env` still holds the old pins until `env-init` runs
   inside step 7, so `docker compose config --images` would print the old `v0.5.1` digest now. In the checkout,
   `grep '"DISCOGS_INGESTION_IMAGE"' scripts/check-images.py` shows the reviewed digest
   `da7ff3d80e43064af20441bf597d7af88fd26aff46b9ec701fdf7c6a2412a19a` (`# discogs-ingestion v0.6.1`). Right after step 7,
   `docker compose config --images | grep discogs-ingestion` (or `docker compose ps --format '{{.Service}} {{.Image}}'`)
   must show that digest. (Do not paste a full `docker compose config` anywhere: it holds secrets.)
7. **Deploy:** `homelab-deploy --headless --preset groovemap-only`. `env-init` must refresh exactly the twelve
   `*_IMAGE` lines (`.env` backed up as `.env.<timestamp>.bak`; it may also append, commented, keys that
   `.env.example` gained), and the checkout step finds the commit already there. Compose runs `schema-init` first and starts every loader, `api`, `explore`, `dashboard` and `insights`
   only after it exits 0, so the schema leads, and `api` (`v0.20.0`) comes up in the same run as the
   token-checking extractors. Recreated: every GrooveMap service, plus whatever the "Also carried" paragraph lists.
   Stop and ask if anything else is.
8. **Run the checks below in order, starting with the first, the Discogs extractor's version** (the deploy starts the
   extractor together with the loaders, so nothing can sequence that check ahead of them: what keeps the loaders from
   consuming an old dump is that `v0.6.1` publishes nothing for a finished version, and fails without publishing for an
   older one). Then capture a fresh recovery bundle at the new commit
   (`--preset groovemap-recovery-only`), which now includes the two trigger-token files.
9. **After one full MusicBrainz extraction has settled in `shadow`**, read `brainztableinator`'s
   `Seen-list shadow for musicbrainz.<kind>` lines. Each needs `matches = true` (`intact`,
   `refreshed_not_seen = 0` and `guard_passes`), and `seen_purge` must look like what upstream deleted or merged.
   Then a second homelab PR sets `RELOAD_MODE=seen` again, with the operator's approval
   ([Loader seen-list modes](configuration.md#loader-seen-list-modes)). If any line fails, stay on `shadow` and ask.

### Checks after each step

All read-only. `<project>` is lux's Compose project name.

- **Discogs extractor: the version it picked, first, before the loaders consume anything.** Within a minute or two of
  its start:

  ```bash
  docker compose logs extractor-discogs | grep -E 'Using version|Detected Discogs data version|already processed|Refusing to process|All processing complete'
  docker compose exec extractor-discogs ls -A /discogs-data
  docker compose exec extractor-discogs cat /discogs-data/.discogs_high_water.json
  ```

  The newest version on the volume is the highest `.extraction_status_<version>.json` (and `discogs_<version>_*.xml.gz`).
  Expect `Using version <newest>` and `Detected Discogs data version: <newest>`, the same version in
  `newest_started` in `.discogs_high_water.json` (the first start of `v0.6.1` writes it from the files on disk, so an
  existing install keeps its mark), and `Version <newest> already processed, skipping`: a finished version publishes
  nothing, so no loader receives anything, and `All processing complete` is absent. A newer dump than the volume holds
  is a valid run that started by itself (a new month): `Using version` then names that newer version, it is a full load
  and not a fault, and it is the load that gives the new loaders their first stored dump version (see below). **If the line names an older version than the newest on the volume, or the log
  says `Refusing to process Discogs version`, or the log shows a download or `Starting processing phase` you did not
  expect, stop:**

  1. `docker compose stop extractor-discogs`. Do not restart it and do not set `DISCOGS_RELOAD_VERSION`.
  2. `docker compose stop tableinator graphinator`, so nothing consumes. Do not purge or replay a queue, and do not
     delete anything on `discogs_data`, a marker or `.discogs_high_water.json`.
  3. Record `docker compose logs extractor-discogs`, and
     `docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers`, and
     `docker compose logs tableinator graphinator | grep -E 'Received extraction_complete'`.
  4. Leave all three stopped and ask. The rollback below does not help for the extractor: its `v0.5.1` is the release
     with this hazard.

  This check is not a one-off: `Refusing to process` in the log later means a year page failed and the check is being
  retried by itself, which is the guard working. Until one full load with the new loaders has finished (the first dump
  Discogs publishes after the window), the guard in the extractor is the only one, because `discogs-sql-loader` `v0.7.1`
  and `discogs-graph-enricher` `v0.10.1` stored no dump version and `v0.8.0` lets any record replace a row that has none.
  That first load rewrites every graph record, so it takes as long as a full load: `discogs-graph-enricher` `v0.10.1` never
  wrote `projection_version`, `v0.11.0` rewrites any node whose stored value is missing or older than its own (`1`), and the
  content-hash skip does not apply to those. Plan for it, and do the dead-letter check above when it finishes.
  A restart or recreate of the extractor no longer re-announces the finished version, so after this window the loaders
  receive nothing until Discogs publishes a newer dump; do not trigger a Discogs run before then (a forced run is a
  full reload of the same version).
- **Discogs graph dead letters, after every Discogs load, before anything else about that load.** A record that ends in a `groovemap-discogs-graphinator-<type>.dlq` during a Discogs load never gets `last_seen_dump`, so when the load completes `discogs-graph-enricher` `v0.11.0`'s removed-record marking (`mark_removed_records`) sets `removed_from_discogs = true` on it, and a coming `catalog-api` release hides such records from graph reads.
  Read the four depths (`docker compose exec rabbitmq rabbitmqctl list_queues name messages | grep -E
  'groovemap-discogs-graphinator-.*\.dlq'`, read-only) and compare them with the counts noted in step 1. If any is higher,
  **do not purge it** (a purge destroys the only copy of those records), note the four counts and the time, and ask. In
  `v0.11.0` replaying such a message after the load does clear the mark, if the replay is delivered: every delivery runs
  `seen_cypher` (in `graphinator/record_version.py`), which sets `last_seen_dump` to the message's dump
  version and removes `removed_from_discogs` and `removed_in_dump`, and a copy older than what the node records changes
  nothing, so a late replay cannot un-remove a node by moving the mark backwards. That decision is still the operator's.
  Each DLQ is capped (50,000 messages or 512 MiB, drop-head), so a long load can lose the oldest dead letters before anyone
  looks.
- **schema-init** exited 0 (`docker compose ps -a schema-init`). Its log has no `refusing to start`, no
  `Schema drift` and no refused retired-table drop. In PostgreSQL, `SELECT * FROM public.database_schema_version`
  names `0.19.0`, `artists`, `labels`, `masters`, `releases` and the four `musicbrainz` entity tables have a
  `dump_version` column, and `loader_seen` has the four `musicbrainz_*` lists. An exit 1 on drift: stop, leave every
  consumer stopped, and roll back (below); do not edit columns in the window.
- **Every GrooveMap service is `healthy`** in `docker compose ps`, with two expected waits: `brainzgraphinator`
  answers `503` (`starting`) until it logs `musicbrainz-graph-enricher is ready and consuming`, after the one-time
  `Split memberships shared with Discogs` line, and may read unhealthy until then; `graphinator`'s first start runs
  the stats sweep and the label-longevity rank. `tableinator` keeps its memory cap
  (`docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' groovemap-tableinator` prints
  `32212254720 32212254720`).
- **Versions:** each recreated service reports its new version (the `org.opencontainers.image.version` label of its
  running image, or its `/health` or startup log): `schema-init` `v0.19.0`, `api` `v0.20.0`, `extractor-discogs`
  `v0.6.1`, `extractor-musicbrainz` `v0.6.1`, `graphinator` `v0.11.0`, `brainzgraphinator` `v0.7.0`, `tableinator`
  `v0.8.0`, `brainztableinator` `v0.10.0`, `dashboard` `v0.7.0`, `explore` `v0.10.1`, `insights` `v0.12.0`.
- **Loaders:** `tableinator` logs `Out-of-order guard enabled`. `brainztableinator` logs `Reload mode shadow` and
  no `Out-of-order guard disabled` or `Out-of-order guard unavailable` line. `graphinator` did not
  exit with `Neo4j schema incomplete`.
- **api:** `http://localhost:8005/health` returns 200. With NLQ on, the log has no `is not served by the Anthropic
  API`. `POST /api/auth/register` answers `403` unless `REGISTRATION_ENABLED=true` was chosen.
- **Trigger tokens, without starting an extraction:**
  `docker compose exec extractor-discogs curl -s -o /dev/null -w '%{http_code}\n' -X POST http://localhost:8000/trigger`
  prints `401` (no token sent, nothing started), and the same for `extractor-musicbrainz`; `503` would mean the
  extractor has no token. The console's own extraction button is proven only when it is next used; a refusal
  then names the setting to fix.
- **Visitor address:** before `EXPLORE_FORWARDED_ALLOW_IPS` is set, one request through Traefik puts Traefik's
  address at the start of the access line in `docker compose logs explore`; that address is the value to set (use
  it in step 4's PR, or a follow-up PR and an `explore` recreate). Once it is set, one request from a phone or laptop
  through Traefik shows that client's own LAN or Tailscale address (lux has no public one) at the start of the line in both `docker compose logs explore`
  and `docker compose logs api`, never Traefik's.
- **A name with a slash opens, through Traefik.** In a browser at the Explore address Traefik serves (LAN
  or Tailscale, never Explore's own port), search for `AC/DC` and open the artist. `explore` `v0.10.1` relies on the
  encoded slash (`%2F`) reaching it, and Traefik `v3.6.4` to `v3.6.6` answer `400` to an encoded slash by default
  (`entryPoints.<name>.http.encodedCharacters.allowEncodedSlash`); `v3.6.7` and later allow it (confirmed against Traefik's v3
  migration notes). Opening it on Explore's own port would skip Traefik and prove nothing about this. Read the Traefik version
  first (`docker inspect` on its container, or its dashboard). If the page says it could not look the name up, or
  Traefik's access log shows `400` for the request, do not roll back: move Traefik to `v3.6.7` or later, or allow the
  encoded slash on that entry point, in the homelab repository. `v0.10.0` answered `404` for every such name, so a `404`
  with `v0.10.1` means the old image is still running (check the Versions bullet). Credits and collaborator pages still
  fail for a name with a slash; that is a known issue below, not a fault of this window.
- **Console:** through Traefik, the live feed badge reads `Live feed` and updates, and `docker compose logs
  dashboard` has no refused-origin warning. A refusal means Traefik rewrites `Host`; turn that off.
- **Admin sign-in, with and without two-factor login.** `dashboard` `v0.7.0` is the first console that asks for the
  two-factor code, and `catalog-api` `v0.19.0` and later refuse an admin with two-factor login on until the login carries
  it. Through lux's public console address, sign in as an operator account **without** two-factor login: the password
  alone signs in. Then sign in as one **with** two-factor login: the password is accepted, the form asks for the
  six-digit code from the authenticator app, and the code signs in. Have the authenticator at hand: recovery codes are
  not accepted at the admin login, so an admin who lost the app cannot sign in. Each code works once, so wait for the next
  one after a failed or repeated try, and five wrong codes lock two-factor login for 15 minutes. Do not try wrong
  passwords to test the refusal: they count towards the account lock (known issues, below). The two-factor sign-in answers `503` while `valkey`
  is unreachable (it holds the used-code state); the one without it does not need Valkey.
- **insights:** the log shows `Scheduler started` with `start_utc` equal to `INSIGHTS_SCHEDULE_START`, and no
  computation runs before that time.
- **Extractors:** both answer `/health` 200 while idle. A MusicBrainz `503` after a failed run is now expected
  until the next attempt: alert on it, do not restart for it.
- **`MUSICBRAINZ_KEEP_VERSIONS`:** `docker compose ps extractor-musicbrainz` shows it running and not restarting, and its
  log has no `Configuration error: MUSICBRAINZ_KEEP_VERSIONS must be a whole number of 1 or more`. `v0.6.1` exits with
  status 1 on anything but a whole number of 1 or more, before it downloads or deletes a dump, and keeps restarting
  until the value is fixed (in `groovemap_host_env`, then a homelab apply). It deletes nothing until a version has been
  fully processed and announced.

### Known issues in this set

None blocks the window. Each is fixed in a later release of the owning service.

- **`catalog-admin-setup --email` on an ordinary user makes that user an operator** and does not end their sessions or
  app tokens (`ON CONFLICT (email) DO UPDATE SET ... is_admin = TRUE` in `api/admin_setup.py`, confirmed at `catalog-api` `v0.20.0` and at lux's `v0.18.0`). Use it only
  for operator accounts.
- **Repeated wrong passwords for one email lock that account's sign-in for everyone,** its owner and the console
  included, since `catalog-api` `v0.19.0` (`api/login_throttle.py`). The first 3 wrong passwords cost nothing; each later
  one locks the email for 30 seconds, doubling to a cap of 15 minutes (900 seconds), answered `429` with `Retry-After`.
  A correct password clears the lock, an idle counter expires after an hour, and the throttle fails open when Valkey is
  unreachable. Lux is reachable from the LAN and Tailscale only, so who can trigger it is limited to those networks.
- **Credits and collaborator pages still fail for names with a slash** (gm-catalog-api-ovqn). Other pages
  open them (the check above).
- **Discogs records that end in a graphinator dead letter during a load are marked `removed_from_discogs`** when the load
  completes, and a coming `catalog-api` release hides them from graph reads (the check above).
- **The first Discogs load after this window rewrites every graph record** (the projection version changed), so it takes
  as long as a full load.
- **After this window the Discogs loaders have no stored dump version** until one full load with `tableinator` `v0.8.0`
  and `graphinator` `v0.11.0` has finished, so the extractor's `v0.6.1` guard is the only protection against an older
  dump (the first check above).

### Rollback

Put the previous GrooveMap images back by moving `groovemap_ref` to the **rollback commit chosen in step 3**, never
to the recovery bundle's `deployment_commit` (`1865c88` pins `neo4j` `2026.10.2`, which Neo4j does not support
opening a `2026.11.0` store with). Do it in a homelab PR and redeploy with `--preset groovemap-only`, and move the
Cronduit job's `image` back too. `env-init` moves the twelve `*_IMAGE` lines to the rollback commit's reviewed
digests (they are listed in the [promotion record](maintenance.md#promotion-of-the-2026-12-26-release-set)), and
Compose leaves `neo4j`, `rabbitmq` and `valkey` running, because their pins are the same. Check after the
redeploy: `docker compose ps --format '{{.Service}} {{.Image}}'` shows `neo4j:2026.11.0-community`, the same
`rabbitmq` and `valkey` digests as before, and the previous digest on each GrooveMap service. A deployment
override cannot pin a different image on a stack service (deploy stops with exit 3), so the rollback commit is
the only way to keep the newer third-party images. Roll back the whole set, never one image:
`check-images.py` refuses the ingestion releases with an older `catalog-api`, and a `catalog-api` of `0.19.0` or later
with an `operations-console` older than `0.7.0`. The rollback commit pins `catalog-api` `v0.18.0` and `dashboard`
`v0.5.1`, which agree, and `explore` `v0.9.2`, which lacks the `v0.10.0` proxy path-traversal fix (lux is reachable from
the LAN and Tailscale only). `RELOAD_MODE=shadow` and the trigger-token files can stay; older images ignore the tokens.

**What a rollback means for the Discogs importer.** The rollback commit pins `discogs-ingestion` `v0.5.1`, which
rechecks at every restart and on `PERIODIC_CHECK_DAYS`, re-announces a finished version, and can publish an older dump
when one Discogs year page fails to load; the purge in `discogs-sql-loader` `v0.7.1` and `v0.8.0` then deletes rows only
the newer dump has. **So after a rollback `extractor-discogs` must not start at all**: a plain redeploy starts it, and `v0.5.1` can pick a
version in its first minutes. Put it in the rollback PR as a lux override, `services.extractor-discogs.deploy.replicas: 0`
(the production overlay sets `1`). `scripts/deploy_helpers.py`'s override check accepts it (it fixes only `image`, `build`,
`platform`, `container_name` and `profiles` on a stack service, and reports `ok` for a `replicas` change), and `up --wait`
returns 0 with it, removes a stopped or running container and never starts it, and removing the override brings it back;
that was tested with a throwaway Compose stack on Docker Compose 5.8.1. A full `deploy.sh` run with the override is
untested: `just status` may list the extractor as missing, which is expected, and if the redeploy itself refuses, drop the
override and run `docker compose stop extractor-discogs` the moment it returns, then read its log for the version it
picked. To undo it, remove the override (or set `replicas: 1`) in the PR that deploys `discogs-ingestion`
`v0.6.1` or later, and not before. The cost is that no new Discogs
dump is imported meanwhile (the loaders keep serving what they hold, and the gate and MusicBrainz are unaffected). Do not
start it to "see what happens", do not trigger a run from the console, and do not delete `.discogs_high_water.json`
from the `discogs_data` volume (`v0.5.1` ignores it, `v0.6.1` and later need it).

**These do not roll back**, so decide on them before step 7:

- **Third-party images.** `neo4j` `2026.11.0`, `rabbitmq` `4.4.2` and `valkey` `9.2.2` stay, with whatever
  they wrote to their volumes. Going back to `neo4j` `2026.10.2` would need a Neo4j backup taken before the window
  and restored, which this plan does not take. If a problem later points at a third-party image, stop and ask;
  do not move `groovemap_ref` to a commit that pins an older one.
- **Deleted dumps.** Whatever the extractors delete after their next run is gone; only the copies from step 2 bring
  it back.
- **Schema additions.** The `dump_version` columns, the four MusicBrainz seen lists and
  `public.database_schema_version` stay. They are additive, `database-schema` `v0.17.0` accepts them, and no step
  removes them.
- **Password hashes.** `catalog-api` `v0.20.0` rewrites a user's hash in its new `pbkdf2_sha256$600000$…` form at
  their next sign-in, and `v0.18.0` cannot read that form. Anyone who signed in after the upgrade cannot sign in
  after a rollback until their password is reset (`scripts/reset-password.sh`).
- **Graph rewrites.** `brainzgraphinator`'s one-time membership split, the MusicBrainz properties and edges it
  withdraws, and `graphinator`'s `removed_from_discogs` marks and withdrawn artist and label edges stay in Neo4j.
  The older images do not undo them.

The rollback moves only the twelve GrooveMap images back (and the Cronduit job's image). The third-party images,
the `groovemap_host_env` settings, the trigger-token files and all data stay as the window left them, unless the
rollback PR changes a setting itself.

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

