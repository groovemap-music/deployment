# Changelog

What changed in this deployment repository, and what to do about it when you run GrooveMap on
your own host. This repository is unversioned, so entries are dated; newest first. To upgrade,
follow [Upgrading an existing deployment](docs/homelab.md#upgrading-an-existing-deployment):
`git pull`, `just env-init`, `just deploy`. Report vulnerabilities as described in
[SECURITY.md](SECURITY.md).

## 2027-01-01

- **Five images are promoted: the four services that survive a long outage, and `postgres` v19.0.5 with pgvector 1.0.0.**
  `discogs-sql-loader` is `v0.8.2`, `discogs-graph-enricher` `v0.11.3`, `musicbrainz-graph-enricher` `v0.8.1` and
  `musicbrainz-sql-loader` `v0.11.0`: a store that stays down for about 17 hours no longer leaves their messages unsettled, and
  `urllib3` is 2.8.1. Two of them rewrite everything once on their first load, and **the two loads should not overlap**:
  `discogs-graph-enricher` re-projects every artist, label, master and release in Neo4j, and `musicbrainz-sql-loader` rewrites
  every MusicBrainz entity row, which can take up to about the current size of `musicbrainz.artists`, `labels`, `releases` and
  `release_groups` again on the PostgreSQL volume until autovacuum reclaims it, so check free disk first. `musicbrainz-sql-loader`
  `v0.11.0` needs `database-schema` `v0.19.0` and `musicbrainz-ingestion` `v0.4.0` or newer, which `just check` now enforces, and exits at
  start-up naming what the schema lacks. `NEO4J_TLS_ENABLED`, `NEO4J_TLS_VERIFY` and `POSTGRES_PORT` are now read strictly (nothing in
  this stack sets them). **pgvector cannot be downgraded:** **back up first**, swap the image with `just deploy`, run `ALTER EXTENSION vector UPDATE` in each
  database that has the extension, and check `SELECT extversion FROM pg_extension WHERE extname = 'vector'` reads `1.0.0`. No `REINDEX`
  is needed. Going back means restoring the backup under v19.0.3. `just pg-upgrade` still runs v19.0.3. Nothing is deployed by this
  change: the [promotion record](docs/release-records.md#promotion-of-the-2027-01-01-release-set-2027-01-01) has the digests, the breaking changes and the steps.
  **What to do:** back up, `git pull`, `just env-init`, `just deploy`, then `ALTER EXTENSION vector UPDATE` in each database that has it and check the version reads `1.0.0` (the extension update needs the v19.0.5 server running).

- **The setup, promotion and configuration guides now teach `just env-init`.** README, quick start and the configuration
  guide no longer tell you to copy `.env.example` and paste digests; the promotion steps change `RELEASED_IMAGE_DIGESTS`
  first, because the next `just env-init` moves every `*_IMAGE` line back to that table. The configuration guide now says
  Valkey TLS is supported (on by default for an external Valkey), drops stale sizes and versions, and describes the
  MCP server's delegated tools for the release after v0.4.0. The guides say 16 GB of memory is untested, and the Neo4j
  password step runs `cypher-shell -d system`. **What to do:** nothing.

- **`just deploy` no longer builds the developer environment, and stops on a disk it cannot measure.** With `uv` installed,
  the installer and the operator recipes ran `uv run`, which downloaded 72 development packages first; they now pass
  `--no-project`. An engine that runs in a VM (Docker Desktop, Colima, OrbStack, every engine on macOS) has its free
  disk measured with `df` in a throwaway container from an image already present (nothing is pulled); if none can be
  measured, deploy stops instead of warning and starting a 310 GB load. **What to do:** on macOS check the VM's disk
  size (Docker Desktop: Settings > Resources), then re-run with `--force` if deploy stops. Separately,
  `scripts/create-secrets.sh` now makes every file in `secrets/` owner-only before it refuses a copied placeholder.

- **`just deploy` names an unhealthy container, and a self-hosted copy uses your address.** When the start fails because a
  container is unhealthy (a refused MusicBrainz dump leaves `brainzgraphinator` so until the next dump), deploy now says which
  one and prints the `--no-deps` command for the rest. Link previews follow `APP_BASE_URL` instead of groovemap.music;
  **to keep another address, set `EXPLORE_PUBLIC_URL`.** Deploy warns when a mail key is present and `RESEND_SENDER_EMAIL` is
  unset (mail then comes from noreply@groovemap.music). Deploy writes `SIMILAR_ARTISTS_THREADS` from your core count (at most 8),
  `embeddings` now has a memory limit (`EMBEDDINGS_MEMORY_LIMIT`, default 24g), and the index-build command in the
  maintenance guide takes its memory from `INDEX_MEM` instead of a pasted 10GB. homelab.md describes both monthly jobs.

- **The `groovemap-homelab` agent skill repeats no version, size or time it cannot keep current.** It told an agent that the
  Discogs import takes "hours to about two days" (about 22 hours on the measured host), to promote `tableinator` and `graphinator` to
  old pins (which contradicted its own rule never to edit an image value), named Neo4j 2026.10 and Valkey 9.1, carried a
  paragraph written for the owner's host, and gave users internal ticket ids. It now points at `docs/homelab.md` and the
  Compose files, sends an upgrade through this changelog first, and says the health ports are on `INTERNAL_BIND_ADDRESS` and
  Grafana on `GRAFANA_BIND_ADDRESS`. A test fails when the skill names a duration, version or ticket id the repository does not.
  **What to do:** nothing; update the skill with `/plugin update`.

## 2026-12-31

- **Production publishes only the pages people use on every interface.** In the production overlay, Grafana (3000) and the
  API and explorer health ports (8005, 8007) now listen on `127.0.0.1`; before, they listened on every interface over plain
  HTTP. The API (8004), the explorer (8006) and the console (8003) still follow `WEB_BIND_ADDRESS`; the console stays,
  because it is the page a proxy fronts and it only signs in over HTTPS. **What to do:** to publish Grafana again, set
  `GRAFANA_BIND_ADDRESS` to a trusted address (it moves Grafana alone). To publish a health port, set
  `INTERNAL_BIND_ADDRESS`, which also moves RabbitMQ metrics, Valkey, VictoriaMetrics and VictoriaTraces, so prefer a proxy
  or an SSH tunnel. **Anything on another machine that probes 8005 or 8007 (an uptime check, a scraper, a proxy) stops
  reaching it;** probe through the proxy or run the check on the host. Probes on the host itself (`localhost:8005`) are
  unchanged. Add `GRAFANA_BIND_ADDRESS` to `.env` only if you need it; unset is the safe default.
- **The README no longer promises what was not run.** 32 GB is what the guide stands behind; 16 GB is an untested floor, and
  the one-command install has not been run end to end on a clean host (the load was measured in stages).

## 2026-12-27

- **`musicbrainz-graph-enricher` is `v0.8.0`: it no longer withdraws MusicBrainz data a dump still had.** `v0.7.0` swept at
  the end of a dump even when a record had been dead-lettered for a reason other than a missing match key, and the record
  lost its MusicBrainz properties and relationships. `v0.8.0` sweeps only a dump it applied in full. Upgrade between dumps with
  the queues drained, and **never replay a dead letter that has no `dump_version`** (those that have one are safe). It needs
  `musicbrainz-ingestion` `0.4.0` or newer, which `just check` now enforces, about 3 GB more free space in Neo4j (an estimate),
  and passes three new settings: `MB_WITHDRAWAL`, `MB_WITHDRAWAL_MAX_SHARE` and `MB_WITHDRAWAL_SHARE_FLOOR`. Empty or unset
  gives the defaults. `unhealthy` with `withdrawal_blocked` is a refused sweep, not a fault: restarting does not clear it and it is
  no reason to roll back. While it lasts `just deploy` stops at `docker compose up --wait`. Read the
  [promotion record](docs/release-records.md#promotion-of-musicbrainz-graph-enricher-v080-2026-12-27) before you upgrade.
- **`just catalog-reset` needs an explicit admin role.** `scripts/catalog_reset.py` no longer defaults to a real account:
  export `CATALOG_RESET_ADMIN_USER=<admin-user>` (the superuser role on the shared PostgreSQL server) or pass
  `--admin-user`, in every new shell. Without one it exits 2. The [runbook](docs/catalog-reset.md) sets it.
- **`catalog-api` is `v0.22.0`, `discogs-graph-enricher` `v0.11.2` and `discogs-sql-loader` `v0.8.1`.** `catalog-api`
  now refuses to start with a `JWT_SECRET_KEY` under 32 bytes, the documentation placeholder, or a malformed
  `ENCRYPTION_MASTER_KEY`; it also needs the key to link Discogs. Deploy it with the base stack that carries such values,
  and keep the key. Read the [promotion record](docs/release-records.md#promotion-of-catalog-api-v0220-discogs-graph-enricher-v0112-and-discogs-sql-loader-v081-2026-12-27)
  before you upgrade. `just check` now also refuses a reviewed set that pairs `catalog-api` `0.21.0` or newer with a `discogs-graph-enricher`
  older than `0.11.1`, and the enricher or loader with a `discogs-ingestion` older than `0.6.0`.
  Before upgrading, run `just app-secrets-check` (or `just app-secrets-check-files` on the production overlay): it says
  whether the signing secret and the key will start `catalog-api`, naming the setting and never printing a value. The
  released, erasure and media smoke runs now make the same check before they start the stack. After the upgrade, run
  `catalog-admin-setup --scrub-erased-audit` once if accounts were erased on an earlier version.
- **Behind a reverse proxy, set `DASHBOARD_FORWARDED_ALLOW_IPS` too.** The operations console now takes it as its
  `FORWARDED_ALLOW_IPS`, so admin sign-ins reach catalog-api with the visitor's address instead of the proxy's. Unset
  means `127.0.0.1`, which trusts no proxy and changes nothing for a console that is not behind one. Never `*`.
  See [Console behind a reverse proxy](docs/configuration.md#console-behind-a-reverse-proxy).

## 2026-12-26

- **Every GrooveMap image moves to the 2026-12-26 release set.** Read
  [The 2026-12-26 release set](docs/homelab.md#the-2026-12-26-release-set) before you upgrade.
  `discogs-ingestion` and `musicbrainz-ingestion` are `v0.6.1`, `operations-console` `v0.7.0` and `graph-explorer`
  `v0.10.1`.
- **The extractors delete old dumps.** Copy any dump you want to keep first. Discogs keeps two
  complete versions (`DISCOGS_KEEP_VERSIONS`), MusicBrainz one (`MUSICBRAINZ_KEEP_VERSIONS`).
- **A mistyped `MUSICBRAINZ_KEEP_VERSIONS` stops `extractor-musicbrainz`.** Unset or blank is still `1`. Anything else
  that is not a whole number of 1 or more (`0`, `-1`, `1.5`, `3x`) exits at startup, before a dump is downloaded or
  deleted, where `v0.6.0` read it as `1` and deleted every dump but the newest. Check the value before you upgrade.
- **The Discogs extractor never goes back to an older dump.** `discogs-ingestion` `v0.6.1` records the newest version it
  started in `.discogs_high_water.json` in the data volume (do not delete it) and publishes nothing for a version it has
  already finished, so a restart no longer announces it again. Do not start an older extractor image on an existing
  volume: `v0.5.1` and `v0.6.0` can publish an older dump when one Discogs year page fails to load.
- **Admins with two-factor login need `operations-console` `v0.7.0` with `catalog-api` `v0.19.0` or later.** The reviewed
  set has both, and `just check` refuses a set that pairs them with an older console.
- **Names with a slash open in Graph Explorer** (`AC/DC`) with `v0.10.1`, as long as your reverse proxy passes an encoded
  slash: Traefik `v3.6.4` to `v3.6.6` refuse it by default, `v3.6.7` and later allow it.
- **The extractors need trigger tokens.** Run `just secrets-bootstrap` after `git pull`; it adds
  the two token files and changes nothing else.
- **Self-service sign-up is closed** unless you set `REGISTRATION_ENABLED=true`.
- **`NLQ_MODEL` now defaults to catalog-api's own model.** Remove a pinned
  `claude-sonnet-4-20250514` from `.env`: with NLQ on, the API no longer starts with it.
- **Behind a reverse proxy,** set `EXPLORE_FORWARDED_ALLOW_IPS` and `EXPLORE_PUBLIC_URL`, and make
  the proxy keep the console's `Host` header unchanged.

## 2026-12-16

- **Production containers no longer receive development credentials.** Nothing to do beyond the
  normal upgrade.
- **Generated secrets** are always created with `python3`, are never empty, and are mode 0600.
  `just deploy` refuses a `secrets/` file that still holds a public `secrets.example`
  placeholder (`your-...-here`). Replace any such file with a generated secret.

## 2026-12-15

- **PostgreSQL is sized from host memory**, so the memory budget fits a 16 GB host.
  `just deploy` writes the sizing to `.env`; nothing to do.
- **`just env-init` completes a `.env` that has no image pins** instead of keeping it as it was.

## 2026-12-14

- **PostgreSQL, Neo4j and RabbitMQ listen on loopback only in production.** If another machine
  connects to them, set `DATA_BIND_ADDRESS` in `.env` before you redeploy, or use an SSH tunnel.
- **`just deploy` owns `COMPOSE_FILE`** for the production stack. Leave the line it writes in
  `.env` alone, so a bare `docker compose` command targets the same files.
- **Database and broker passwords are passed to clients in the environment, never on a command
  line.**

## Earlier changes that need care on your install

- **PostgreSQL 19.** If your bundled PostgreSQL holds version 18 data, do the
  [PostgreSQL 18 to 19 upgrade](docs/postgres-upgrade.md) in a maintenance window first. Until
  then `just deploy` stops before starting anything.
- **Grafana runs as your user.** An older `grafana_data` volume needs a one-time re-own; see
  [Grafana now runs as your user](docs/homelab.md#grafana-now-runs-as-your-user).
- **`/logs` is a tmpfs.** Read logs with `docker compose logs <service>`; the old `*_logs` volumes
  stay on disk until you remove them. See
  [`/logs` is now a tmpfs](docs/homelab.md#logs-is-now-a-tmpfs-any-host-uid-works).
- **MusicBrainz sits behind the `musicbrainz` Compose profile.** `just deploy` sets
  `COMPOSE_PROFILES` for an existing MusicBrainz deployment; otherwise add it to `.env`.
