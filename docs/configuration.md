# ⚙️ Configuration Guide

<div align="center">

**Complete configuration reference for all GrooveMap services**

[🏠 Back to Main](../README.md) | [📚 Documentation Index](README.md) | [🚀 Quick Start](quick-start.md)

</div>

## Overview

GrooveMap's deployment inputs are the digest-pinned image variables and local
development defaults in `.env.example`, plus the file-backed secrets declared
by `docker-compose.prod.yml`. Compose also sets source-owned runtime variables
on each service. Treat the rendered Compose model, rather than this prose or a
source repository's example environment, as the final value presented to a
container.

## Configuration Methods

### 1. Environment File (.env) — Development

Image references and host-side Compose interpolation come from an untracked `.env`
file. `just env-init` writes it from `.env.example` with every image digest filled in
from the reviewed set (`RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py`), and run
again it upgrades the file in place, moving only the `*_IMAGE` lines and appending keys
the template gained:

```bash
just env-init
# then edit the settings you want to change
nano .env
```

Change a reviewed digest in `RELEASED_IMAGE_DIGESTS`, not in `.env`: the next
`just env-init` sets every `*_IMAGE` line back to that table.

Only values referenced as `${NAME}` in the Compose files are interpolated from
this file. Entries such as `RABBITMQ_HOST` and `POSTGRES_HOST` are useful when
running a source-owned process directly, but they do not override the literal
container environment in `docker-compose.yml`. Use a Compose override for that.

> **Production**: Do not put real credentials in `.env`. The file still carries
> required image references and non-secret interpolation inputs; use Docker
> Compose runtime secrets for credentials — see [Production Secrets](#production-secrets).

### 2. Direct Compose interpolation — development

Shell variables override matching `.env` interpolation inputs, such as an image
reference or host UID:

```bash
export CATALOG_API_IMAGE="ghcr.io/groovemap-music/catalog-api@sha256:<digest>"
env UID="$(id -u)" GID="$(id -g)" docker compose config
```

This does not replace `services.api.environment.POSTGRES_HOST`, for example,
because that value is declared directly in Compose rather than interpolated.

### 3. Docker Compose Runtime Secrets — Production

In production, credentials are mounted at `/run/secrets/*` via
`docker-compose.prod.yml`, so their values are not embedded in container
environment variables or normal `docker inspect` output. The source files
under untracked `secrets/` still exist on the Docker host: protect and remove
them according to the environment's secret-management policy.

```bash
# Generate secrets once (idempotent)
just secrets-bootstrap

# Render the production overlay without starting it
just config-prod
```

See [Production Secrets](#production-secrets) below and [Docker Security](docker-security.md) for full details.

### 4. Docker Compose Override

Put host-specific, non-secret settings in an untracked
`docker-compose.override.yml` (`.gitignore` already lists it) rather than
editing the tracked Compose files:

```yaml
services:
  dashboard:
    environment:
      - LOG_LEVEL=DEBUG
      - SESSION_CACHE_SECONDS=10
```

Compose reads `docker-compose.override.yml` by itself only when no `-f` is
given, so a plain `docker compose up` merges it into the base stack, but the
production stack has to name it last:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.override.yml config
```

`just deploy` does this for you: when the file exists, it adds it to every
Compose call and to the import gate. First it renders the stack with and
without the override (`config --format json`, every profile included) and stops
with exit code 3 if the override changes what only `.env` or deploy may
change on a stack service: `image`, `build`, `platform`, `container_name` or
`profiles`, or the `ports` or `network_mode` of PostgreSQL, Neo4j, RabbitMQ,
Valkey, VictoriaMetrics or VictoriaTraces, or their `networks`, `labels` or
`extra_hosts` (a proxy network, Traefik TCP router labels or a hosts entry would
expose or redirect the data tier). Reverse-proxy labels and networks on
other services such as `explore`, `dashboard` and `grafana`, volume locations,
restart policies and the `groovemap` network's subnet are fine. The check denies
what it does not understand. An existing service may not gain `privileged`, `cap_add`,
`devices`, `security_opt`, `device_cgroup_rules`, `sysctls`, `runtime`, `isolation`, `group_add`, `pid`, `ipc`, `uts`, `cgroup` or `volumes_from`, or change `network_mode` on any service, or a mount of
the Docker socket, another sensitive host path or another service's data volume; it may
still move its own data volume to a host path. An extra service of your own may set
only `image`, `command`, `entrypoint`, `environment`, `env_file`, `labels`, `networks`,
`restart`, `healthcheck`, `logging`, `user`, `working_dir`, `read_only`, `tmpfs`, `init`,
`stop_grace_period`, `deploy.resources`, `container_name`, `depends_on` and `volumes`
(new named volumes, tmpfs or non-sensitive host paths), its image must be pinned by
digest (`repo@sha256:...`) and it may not publish ports or join the `groovemap` network.
List a service that must break any of these (a backup sidecar that reads `postgres_data`,
a forwarder into PostgreSQL) in `OVERRIDE_ALLOW_SERVICES` in `.env`
(comma-separated names, for example `OVERRIDE_ALLOW_SERVICES=pg-forward,backup`).
Volumes are compared by what the engine sees, not by Compose key: a top-level volume
declared with `name:` or `external: true` that resolves to a stack volume
(`<project>_postgres_data`) counts as that stack volume, and a bind mount or a
`driver_opts.device` that is, contains or lies inside the host directory another service's
data was relocated to is stopped for every other service. The override may not change `name`,
`external` or `driver` of the stack's own top-level volumes (`driver_opts`, the data's
location, may change), and two services may not relocate their data into overlapping
directories. Host paths are compared after leading slashes are collapsed and `.`/`..` resolved
(`//var/run/docker.sock` is the Docker socket). On a local engine the check also follows
symlinks, so a link to a sensitive or relocated path is judged by where it leads; with a
remote `DOCKER_HOST` the paths are on another machine, so symlinks are not resolved.
Existing services are checked against this denylist, not a key allowlist, because overrides
legitimately change labels, networks, environment, restart and volumes on web-tier services.
The digest and no-`build` rules have no opt-in, and neither do the rules for existing
services. Sensitive host paths are `/`, the Docker, containerd and podman sockets
(`/var/run/docker.sock`, `/run/docker.sock`, `/run/podman`, `/run/containerd`,
`/run/user/<uid>/...`), `/var/lib/docker`, `/var/lib/containerd`, `/var/lib/podman`,
`/var/lib/containers`, `/proc`, `/sys`, `/dev`, `/etc`, `/root` and `/boot`, anything
under them, and any parent that contains one (`/var/lib`, `/run`). The override may
not redefine a network that a data-tier service uses (`name`, `external`, `driver`,
`attachable`, `internal`, `driver_opts`), which would move the data tier without touching any
service's `networks`; changing its `ipam` subnet is fine. A new service that omits `networks`
joins the project's default network, a separate network from `groovemap`, so it needs no
network opt-in; that says nothing about what the service reaches on the host or LAN, which
the key and mount rules cover. The override may not point GrooveMap at an external PostgreSQL or Valkey, with no opt-in:
the check stops (exit 3, before any `compose up`) when it changes `POSTGRES_HOST`,
`POSTGRES_PORT`, `POSTGRES_DATABASE`, `POSTGRES_USERNAME`, `VALKEY_HOST` or `VALKEY_PORT`, or
their `_FILE` variants, on any stack service (an `env_file` counts, because Compose inlines it
into the rendered environment), or changes a `postgres_*` or `valkey_*` secret's source. An
existing PostgreSQL or Valkey is reached only through the supported
[external-stores mode](#external-postgresql-and-valkey), whose overlays are part of the render
on both sides of this comparison: the deploy gate and the MusicBrainz latch probe follow that
mode, not an override. See `gm-deployment-e1uh` and [homelab.md](homelab.md#existing-postgresql-and-valkey).
`POSTGRES_HOST_PORT` and `VALKEY_HOST_PORT` only publish a port and stay allowed. Move published ports with the
[host port and bind address variables](#host-ports-and-bind-addresses) in
`.env` instead. Run `just discogs-import-status --prod -f docker-compose.override.yml`
to address the same stack by hand.

## Core Settings

### Effective Compose inputs

For these interpolated values, Compose reads the shell first, then `.env`, then the declared
default. A shell variable that exists but is empty still takes precedence over `.env`; for a
`${NAME:-default}` expression Compose chooses the default. Preflight and `just status` report the
same effective value and its source, so their decision summaries match the rendered stack.

The following groups are interpolated by the executable stack:

| Inputs | Purpose |
| --- | --- |
| `DATABASE_SCHEMA_IMAGE`, `CATALOG_API_IMAGE`, `DISCOGS_INGESTION_IMAGE`, `MUSICBRAINZ_INGESTION_IMAGE`, `DISCOGS_GRAPH_ENRICHER_IMAGE`, `MUSICBRAINZ_GRAPH_ENRICHER_IMAGE`, `DISCOGS_SQL_LOADER_IMAGE`, `MUSICBRAINZ_SQL_LOADER_IMAGE`, `OPERATIONS_CONSOLE_IMAGE`, `GRAPH_EXPLORER_IMAGE`, `ANALYTICS_ENGINE_IMAGE` | Required immutable source-owned images |
| `UID`, `GID` | Host identity stamped on internal-image containers |
| `APP_BASE_URL`, `DB_PROFILING`, `INSIGHTS_INTERNAL_SECRET`, `NLQ_ENABLED`, `NLQ_API_KEY` | Optional base-stack application settings (`APP_BASE_URL` is required by the production overlay) |
| `NLQ_MODEL` | The model catalog-api's natural-language queries use. Passed through from `.env` when set; unset leaves it unset, so catalog-api keeps its own default (`claude-sonnet-5-5` in v0.20.0). With NLQ on, catalog-api v0.19.0 and later refuse to start when the Anthropic API does not serve the model, so only set it to a current model id |
| `REGISTRATION_ENABLED` | `true` opens self-service sign-up (`POST /api/auth/register`). Passed through from `.env` when set; unset leaves it unset, and catalog-api v0.19.0 and later then answer `403`. Create the first account with `catalog-admin-setup` ([admin guide](admin-guide.md)); since v0.19.0 every new password needs 12 characters and must not be a common one |
| `DISCOGS_MAX_MALFORMED_RECORDS` | Malformed records a Discogs dump file may hold before `extractor-discogs` fails it (discogs-ingestion v0.6.0 and later). Unset keeps the image default, `0`. A raised limit accepts that many lost records per file, and each one becomes a deleted row downstream once the extraction completes. A value that is not a whole number silently means `0` |
| `MUSICBRAINZ_MAX_SKIPPED_LINES`, `MUSICBRAINZ_MAX_RECORD_DROP_PERCENT`, `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` | `extractor-musicbrainz` (musicbrainz-ingestion v0.6.0 and later) fails a dump file with more unparsable lines than the first (default `0`), and refuses to announce a version with an empty entity type or an entity count more than the second (default `10`) percent below the last announced one. If such a drop is genuine, set `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` to the dump version the refusal names (for example `20260101-000001`), run the extraction, and remove the setting once that version is announced. All three are unset unless `.env` sets them, so the image defaults apply |
| `DISCOGS_OAUTH_CALLBACK_URL`, `DISCOGS_USER_AGENT` | Optional Discogs OAuth settings for the API (see [JWT Configuration](#jwt-configuration)). Passed through from `.env` when set; unset leaves them unset, so catalog-api keeps its out-of-band flow and default User-Agent |
| `GRAFANA_URL`, `TRACES_URL` | Browser-facing Grafana and traces base URLs for the operations console's deep links (default `http://localhost:3000`) |
| `RABBITMQ_DLQ_MAX_LENGTH`, `RABBITMQ_DLQ_MAX_LENGTH_BYTES`, `RABBITMQ_DLQ_OVERFLOW` | Catalog dead-letter queue size-cap policy (defaults `50000`, `536870912`, `drop-head`); see [the admin guide](admin-guide.md#dlq-size-cap-policy) |
| `PUBLISH_MAX_RECORDS_PER_SEC` | Total publish ceiling for `extractor-discogs`, across all files (default `1500`; `0` turns pacing off). Consumers write 530 to 800 records/s, so more only deepens the RabbitMQ backlog |
| `DISCOGS_KEEP_VERSIONS` | Complete Discogs dump versions `extractor-discogs` keeps on disk (default `2`). Older complete dumps are **deleted** after a run |
| `MUSICBRAINZ_KEEP_VERSIONS` | The same for `extractor-musicbrainz` (default `1`). Older complete dumps are **deleted** after a run. Unset or blank means `1`. From musicbrainz-ingestion v0.6.1 any other value that is not a whole number of 1 or more (`0`, `-1`, `1.5`, `two`, `3x`) **stops startup** (the log says `MUSICBRAINZ_KEEP_VERSIONS must be a whole number of 1 or more`, and the container exits with status 1; a restart policy keeps restarting it until the value is fixed), before anything is downloaded or deleted. Spaces around the number and a leading `+` are accepted. v0.6.0 read such a value as `1` without a warning, so a typo such as `3x` deleted every dump but the newest |
| `DISCOGS_TRIGGER_TOKEN`, `MUSICBRAINZ_TRIGGER_TOKEN` | Development stack only (default: a published dev value, like `INSIGHTS_INTERNAL_SECRET`). Production reads the two `secrets/*_trigger_token.txt` files instead |
| `RABBITMQ_DISK_FREE_LIMIT_BYTES` | RabbitMQ `disk_free_limit` in bytes (default `2147483648`, 2 GiB, so small self-hosted disks are not left in a permanent alarm). Publishers block below it. A host shared with other databases sets it higher; lux sets `53687091200` (50 GiB). Smoke scripts lower it for small runner disks |
| `SOURCE_DUMP_ID`, `SOURCE_DUMP_DATE`, `EMBEDDING_PIPELINE_POSTGRES_USERNAME`, `EMBEDDING_PIPELINE_POSTGRES_PASSWORD` | One-shot `embeddings` job only; see [Embeddings job](#embeddings-job) |
| `RESEND_SENDER_EMAIL`, `RESEND_SENDER_NAME` | Production overlay email sender (defaults `noreply@groovemap.music`, `GrooveMap`). Set `RESEND_SENDER_EMAIL` to an address your mail provider has verified before you add a Resend key; `just deploy` says so when a key is present and it is unset |
| `EMBEDDINGS_MEMORY_LIMIT` | Memory limit (and swap limit) of the monthly `embeddings` job (default `24g`; the measured peak on 9M artists is 15.8 GiB) |
| `NEO4J_HEAP_SIZE`, `NEO4J_PAGECACHE_SIZE`, `NEO4J_MEMORY_LIMIT`, `NEO4J_TRANSACTION_MEMORY_MAX` | Production overlay sizing (defaults `8g`, `16g`, `48G`, `8G`); see [Neo4j sizing written by `just deploy`](#neo4j-sizing-written-by-just-deploy) |
| `POSTGRES_SHARED_BUFFERS`, `POSTGRES_EFFECTIVE_CACHE_SIZE`, `POSTGRES_MAINTENANCE_WORK_MEM` | Production overlay PostgreSQL memory (defaults `6GB`, `18GB`, `1GB`); see [PostgreSQL sizing written by `just deploy`](#postgresql-sizing-written-by-just-deploy) |
| `TABLEINATOR_MEMORY_LIMIT` | Optional production overlay hard cap on the SQL loader, for example `30g`. Sets both `mem_limit` and `memswap_limit`, so the container cannot spill into swap. Unset leaves it unlimited. Set it here, not with `docker update`, which a recreate drops |
| `RELOAD_MODE` | MusicBrainz SQL loader (`brainztableinator`) reload mode: `touch`, `shadow` or `seen`. Unset or empty is `shadow`; any other value fails startup. See [Loader seen-list modes](#loader-seen-list-modes) |
| `SEEN_LIST_MODE`, `SEEN_MIN_FRACTION` | Discogs SQL loader (`tableinator`) seen-list mode (`touch`, `shadow` or `seen`; unset or empty is `shadow`) and the minimum share of the extractor's counts a seen list must hold before `seen` purges (unset or empty is `0.95`, must lie in (0, 1]). See [Loader seen-list modes](#loader-seen-list-modes) |
| `BRAINZTABLEINATOR_MEMORY_LIMIT`, `BRAINZGRAPHINATOR_MEMORY_LIMIT` | Production overlay hard caps on the MusicBrainz SQL and graph loaders. Default `1g` each: the first load on lux (2026-11-07, 164 samples) peaked at 160 MiB and 136 MiB, so that is about 6x and 7x headroom. Each sets both `mem_limit` and `memswap_limit`, so the container cannot spill into swap. `0` removes the cap. Set them here, not with `docker update`, which a recreate drops |
| `EXTERNAL_POSTGRES_HOST`, `EXTERNAL_POSTGRES_PORT`, `EXTERNAL_POSTGRES_DATABASE`, `EXTERNAL_VALKEY_HOST`, `EXTERNAL_VALKEY_PORT`, `EXTERNAL_VALKEY_DB`, `EXTERNAL_VALKEY_KEY_PREFIX` | External-store overlays only, selected by `GROOVEMAP_POSTGRES` and `GROOVEMAP_VALKEY`; see [External PostgreSQL and Valkey](#external-postgresql-and-valkey) |
| `GM_EXTRACTION_RULES_FILE` | Optional host path for the Discogs extraction rules mounted by the infrastructure-smoke overlay (`docker-compose.smoke.yml`) |
| `SMOKE_MEDIA_API_PORT`, `SMOKE_MEDIA_RABBITMQ_PORT`, `SMOKE_MEDIA_SUBNET` | Isolated media-smoke settings only |
| `SMOKE_ERASURE_API_PORT`, `SMOKE_ERASURE_SUBNET` | Isolated erasure-smoke settings only |
| `SMOKE_RELEASED_FIXTURE_RABBITMQ_PORT`, `SMOKE_RELEASED_FIXTURE_SUBNET` | Isolated released-fixture-smoke settings only |


**Unset, never blank.** `NLQ_MODEL`, `REGISTRATION_ENABLED`, `DISCOGS_MAX_MALFORMED_RECORDS` and the three
`MUSICBRAINZ_*` settings above are passed through as written, with no Compose default. A line such as
`NLQ_MODEL=` in `.env`, or an empty shell variable, therefore reaches the container as an empty string, not as
"unset". To use the image default, delete the line or comment it out. In the released images a blank value does
this:

| Setting | A blank value in the released image | Effect |
| --- | --- | --- |
| `NLQ_MODEL` | catalog-api v0.20.0 reads `getenv("NLQ_MODEL", default)`, so the model is `""`. With NLQ on, the startup model check calls the Anthropic SDK with an empty id, which raises before any request is sent | **The API does not start** (NLQ on). With NLQ off, nothing reads it |
| `REGISTRATION_ENABLED` | Only `1`, `true`, `yes` or `on` enable it; blank is off | Sign-up stays closed, the same as unset |
| `DISCOGS_MAX_MALFORMED_RECORDS` | discogs-ingestion v0.6.0 trims and parses a whole number; blank does not parse and falls back to `0` | The default, the strictest limit |
| `MUSICBRAINZ_MAX_SKIPPED_LINES` | musicbrainz-ingestion v0.6.0 falls back to `0` for anything that does not parse | The default, the strictest limit |
| `MUSICBRAINZ_MAX_RECORD_DROP_PERCENT` | Falls back to the default `10` for anything that does not parse (and caps a number at `100`) | The default |
| `MUSICBRAINZ_ACCEPT_RECORD_COUNTS` | A blank (after trimming) is treated as unset | No version is accepted, the same as unset |

So a blank never loosens a check; only `NLQ_MODEL` behaves differently from unset, and it fails loudly. A
malformed number (`ten`, `-1`) falls back to the default the same way, so a typo does not raise a limit either.

### Loader seen-list modes

The two SQL loaders decide whether a reload proves a row is still upstream with a mode variable. Compose
passes each one from `.env` to its loader and defaults it to the loader's own default, so leaving them unset
changes nothing on any host:

| Service | Variable | Default | Loader reference |
| --- | --- | --- | --- |
| `brainztableinator` | `RELOAD_MODE` | `shadow` | `musicbrainz-sql-loader` `docs/configuration.md` |
| `tableinator` | `SEEN_LIST_MODE` | `shadow` | `discogs-sql-loader` `docs/operations.md` |
| `tableinator` | `SEEN_MIN_FRACTION` | `0.95` | `discogs-sql-loader` `docs/operations.md` |

The loaders read these values themselves. An empty value is the default; any other unknown value fails
startup, and nothing rewrites it, so a typo shows up in the loader's logs instead of as a silent fallback.

**The rule.** Never set `RELOAD_MODE=seen` or `SEEN_LIST_MODE=seen` without a matching shadow reload of that
same loader and the operator's approval for that loader. `seen` deletes the rows its seen list does not hold,
so an incomplete list deletes live data. Each loader's reference states the pass criteria for the shadow
comparison (MusicBrainz: "Reload mode" in its configuration guide; Discogs: "Reload seen lists" in its
operations guide), and the Discogs guide uses `seen_ratio` to calibrate `SEEN_MIN_FRACTION`. Roll back by
setting the variable to `touch` and restarting; the loader references say which reload must precede the first
purge after switching back.

This repository only passes the settings through. Switching a loader to `seen` is a reviewed change to that
host's `.env`, made per loader.

**musicbrainz-sql-loader v0.10.0 and later** also purge whole entities (artists, labels, release groups and
releases) that a new dump no longer carries, using four new seen lists that `database-schema` v0.19.0 creates
empty. A host that runs `RELOAD_MODE=seen` sets `shadow` for one full MusicBrainz reload after upgrading, checks
that each `Seen-list shadow for musicbrainz.<kind>` line has `matches = true` and a `seen_purge` it expects, and
only then sets `seen` again.

### Host ports and bind addresses

Every published host port is an interpolation input whose default is the stock
mapping, so an unset variable renders the same Compose configuration as before.
Only the host side moves; container ports and in-network addresses are fixed.
If you move a port that a browser or link uses, update `APP_BASE_URL`,
`GRAFANA_URL` and `TRACES_URL` to match.

| Variable | Default | Publishes |
| --- | --- | --- |
| `GRAFANA_HOST_PORT` | `3000` | Grafana |
| `API_HOST_PORT`, `API_HEALTH_HOST_PORT` | `8004`, `8005` | Catalog API, API health |
| `DASHBOARD_HOST_PORT` | `8003` | Operations console |
| `EXPLORE_HOST_PORT`, `EXPLORE_HEALTH_HOST_PORT` | `8006`, `8007` | Graph Explorer, Explorer health |
| `POSTGRES_HOST_PORT` | `5433` | PostgreSQL (container port 5432) |
| `NEO4J_HTTP_HOST_PORT`, `NEO4J_BOLT_HOST_PORT` | `7474`, `7687` | Neo4j browser, Bolt |
| `RABBITMQ_AMQP_HOST_PORT`, `RABBITMQ_MANAGEMENT_HOST_PORT` | `5672`, `15672` | RabbitMQ AMQP, management UI |
| `RABBITMQ_METRICS_HOST_PORT` | `15692` | RabbitMQ Prometheus metrics (loopback) |
| `VALKEY_HOST_PORT` | `6379` | Valkey |
| `VICTORIA_METRICS_HOST_PORT` | `8428` | VictoriaMetrics |
| `VICTORIA_TRACES_HOST_PORT` | `10428` | VictoriaTraces |

| Bind address | Default | Applies to |
| --- | --- | --- |
| `WEB_BIND_ADDRESS` | unset (all interfaces) | API, dashboard, Explore; also Grafana and both health ports in the base file only |
| `DATA_BIND_ADDRESS` | `127.0.0.1` in the production overlay; unset (all interfaces) in the base file | PostgreSQL, Neo4j, RabbitMQ AMQP and management; Valkey, VictoriaMetrics and VictoriaTraces in the base file |
| `GRAFANA_BIND_ADDRESS` | `127.0.0.1` in the production overlay (the base file uses `WEB_BIND_ADDRESS`) | Grafana alone, so it can be published without the other loopback-only ports |
| `INTERNAL_BIND_ADDRESS` | `127.0.0.1` | RabbitMQ metrics in both files; Valkey, VictoriaMetrics, VictoriaTraces, and the API and explorer health ports in the production overlay |

Set `WEB_BIND_ADDRESS` or `DATA_BIND_ADDRESS` to an IP (for example
`127.0.0.1`) to stop publishing on every interface. The production overlay
publishes PostgreSQL, Neo4j and RabbitMQ on loopback only; reach them from another
machine through an SSH tunnel (`ssh -L 7474:127.0.0.1:7474 -L 7687:127.0.0.1:7687 <host>`),
or set `DATA_BIND_ADDRESS` to a trusted address. They have a password but no TLS.

`JWT_SECRET_KEY` and `ENCRYPTION_MASTER_KEY` reach the API from `.env` as bare keys in the base file
(`just deploy` or `just app-secrets` writes them; the base file ships no value), and the production
overlay resets both and reads the `jwt_secret_key` and `encryption_master_key` file secrets. `RESEND_API_KEY`
is not interpolated: the base file carries it only as a commented-out entry, and the production overlay
delivers it as the `resend_api_key` file secret.

`docker compose config --environment` shows interpolation inputs, while
`just config` and `just config-prod` show the complete effective container
configuration. The sections below describe service runtime contracts; change a
literal Compose value with a reviewed override file, not by assuming every
source-level variable is an `.env` interpolation.

### Neo4j sizing written by `just deploy`

`just deploy` writes `NEO4J_HEAP_SIZE`, `NEO4J_PAGECACHE_SIZE`,
`NEO4J_MEMORY_LIMIT` and `NEO4J_TRANSACTION_MEMORY_MAX` into `.env` for the
production overlay, sized from the
memory Docker reports (`docker info` MemTotal, rounded up to whole GB, so a
16 GB machine counts as 16). For total memory T in GB:

- heap + page cache = half of T, at most 24 GB (the overlay's 8g + 16g)
- heap = a third of that, at least 1 GB and at most 8 GB; page cache = the rest
- limit = twice heap + page cache, but at most T − 4 GB, and always at least
  1 GB above heap + page cache
- transaction memory cap = 70% of the heap, rounded down to whole GB, at least
  1 GB

| Memory | Heap | Page cache | Limit | Transaction cap |
| --- | --- | --- | --- | --- |
| 16 GB | `2g` | `6g` | `12G` | `1g` |
| 32 GB | `5g` | `11g` | `28G` | `3g` |
| 64 GB or more | `8g` | `16g` | `48G` | `5g` |

From 64 GB the heap, page cache and limit are the overlay's own defaults. The
transaction cap is not: the overlay's `NEO4J_TRANSACTION_MEMORY_MAX` default
of 8G equals its 8g heap. Neo4j tracks transaction memory inside the heap, so a
cap that is not below the heap bounds nothing, and a large transaction can
exhaust the heap and stop the JVM (the overlay sets `ExitOnOutOfMemoryError`).
Keeping the cap at 70% leaves the rest of the heap for Neo4j itself, so such a
transaction fails on its own instead. Only a 1 GB heap, below the production
minimum and reached only with `--force`, gets a cap as large as the heap.

It writes a value only when nobody has chosen one: the variable is absent or
empty, or it is still exactly what `.env.example` ships. The template's
`NEO4J_HEAP_SIZE=2G` counts as unset, because left alone it would hold the
production heap at 2 GB beside a 16 GB page cache. Deploy marks what it wrote
with a comment and never rewrites any of it, so edit the values freely
afterwards. If you set the heap yourself and leave the transaction cap unset,
deploy derives the cap from your heap. The base stack (`just deploy --dev`)
fixes Neo4j's memory in `docker-compose.yml`, so nothing is written there.

### PostgreSQL sizing written by `just deploy`

`just deploy` also writes `POSTGRES_SHARED_BUFFERS`,
`POSTGRES_EFFECTIVE_CACHE_SIZE` and `POSTGRES_MAINTENANCE_WORK_MEM` into
`.env` for the production overlay, from the same total memory T and beside the
Neo4j sizing above:

- `shared_buffers` = an eighth of T, at least 1 GB and at most the overlay's
  6 GB
- `maintenance_work_mem` = 16 MB per GB of T, at most the overlay's 1 GB. Each
  autovacuum worker may take this much, so it scales with the host too
- `effective_cache_size` is a planner hint, not an allocation: the memory
  nothing else claims, that is T less Neo4j's heap and page cache, 4 GB for the
  other services and 1 GB for the OS. It is at least `shared_buffers` and at
  most the overlay's 18 GB

| Memory | `shared_buffers` | `effective_cache_size` | `maintenance_work_mem` |
| --- | --- | --- | --- |
| 16 GB | `2GB` | `3GB` | `256MB` |
| 32 GB | `4GB` | `11GB` | `512MB` |
| 64 GB or more | `6GB` | `18GB` | `1GB` |

From 64 GB these are the overlay's own defaults. Deploy writes a value under
the same rule as for Neo4j (absent, empty, or still the `.env.example` value)
and marks what it wrote with its own comment, so a deployment that `just
deploy` sized before PostgreSQL was gets these values on its next run, and its
Neo4j values stay as they are. With `GROOVEMAP_POSTGRES=external` nothing is
written: that server's memory is its own.

The two formulas together keep the stack inside the host's memory. At 16 GB
they allocate Neo4j 8 GB (heap and page cache), PostgreSQL 2.25 GB (shared
buffers and maintenance memory), the other services 4 GB (their measured peak,
see [Hardware and sizing](homelab.md#hardware-and-sizing)) and the OS 1 GB:
15.25 GB, leaving 0.75 GB for Neo4j's own overhead and PostgreSQL's per-query
`work_mem`. That is arithmetic, not a measurement; no host this small has run
a full import.

### Identity ledger refresh

The Identity Ledger's works list and density read precomputed views that `catalog-api` rebuilds.
Re-attachment and backfill runs rebuild them inline whether or not anything else is set.
After loads, a background poll in `catalog-api` compares the sources' write counts, so
`docker-compose.yml` sets `IDENTITY_LEDGER_REFRESH_ENABLED=true` on the `api` service. The
production and smoke overlays inherit it. `catalog-api` defaults it to `false`, and with the poll
off, link changes from loads never reach the ledger until the next re-attachment run, and a new
deployment answers `503` on the list and density until that run.

| Variable | Default | Meaning |
| --- | --- | --- |
| `IDENTITY_LEDGER_REFRESH_ENABLED` | `false` in `catalog-api`, `true` in this stack | Run the change-detection poll |
| `IDENTITY_LEDGER_REFRESH_INTERVAL` | `300` | Seconds between polls (at least 1) |
| `IDENTITY_LEDGER_REFRESH_QUIET` | `600` | Seconds the sources must hold still after a change before the poll refreshes |
| `IDENTITY_LEDGER_MAX_STALENESS` | `21600` (6 h) | Age of the last refresh after which the poll refreshes a changed ledger even while writes continue |

Staleness bounds, with the stack's settings: a new deployment builds the unpopulated views at the
first poll, which starts within `IDENTITY_LEDGER_REFRESH_INTERVAL` (5 minutes) of `catalog-api`
starting. That first build takes about 2 to 3 minutes at 50% synthetic scale and longer at full
scale, and until it completes the works list and density answer `503` with `Retry-After`.
After a load, the poll refreshes once the sources have been quiet for 10 minutes and the next poll
runs, so the refresh starts within about 15 minutes of the load's last write. The refresh itself
then takes 195 seconds at 50% scale and several minutes at full catalog size (about 6 to 7
minutes extrapolated), so the ledger catches up about 22 minutes after the load's last write at
full size. During continuous writes it still refreshes once the last refresh is 6 hours old.
Every ledger payload carries `refreshed_at`, the
instant the last refresh started, so a console shows how old the data is. A failed refresh is
logged with `alert=identity_ledger_refresh_failed` and keeps the previous rows. See
[`catalog-api`'s README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md#keeping-the-identity-ledger-fresh).
These are `catalog-api` settings, not Compose interpolation inputs; change one with a reviewed
override file. `IDENTITY_LEDGER_REFRESH_ENABLED` is the exception: the [catalog reset](catalog-reset.md)
passes it to Compose to turn the poll off for the length of one load.

### Structured log environment

The production overlay explicitly sets `ENVIRONMENT=production` on every
GrooveMap application service, including the schema and embedding jobs. Apply
both `docker-compose.yml` and `docker-compose.prod.yml` to obtain that runtime
setting; the base development configuration leaves it unset.

The shared Python logger reads `ENVIRONMENT` when logging is configured and
falls back to `development` when the variable is absent. This adds the
`environment` field to structured logs; it does not set verbosity. `LOG_LEVEL`
controls verbosity independently. The telemetry resource attribute remains
`deployment.environment.name=prod`; its abbreviated value does not set the
logger's `ENVIRONMENT` variable.

`ENVIRONMENT` is a literal container value in the production overlay, rather
than an `.env` interpolation input. Changing a host shell variable or adding
`ENVIRONMENT` to `.env` does not override it. A reviewed Compose override may
change the literal value. Existing containers retain their old environment
until an operator applies the reviewed configuration and recreates them.

For post-deployment verification, inspect a newly emitted application JSON log
and confirm its `environment` field is `production`. A local Compose validation
proves the configuration supplied to containers; it does not prove that a live
host has applied it or that every third-party image emits the same log fields.

### Container log files (`/logs`)

Each service that writes `/logs` gets a per-service tmpfs there, owned by `${UID}:${GID}`
(Neo4j: `7474:7474`), mode `0750`, `noexec,nosuid`. Application services are capped at **64 MiB**
of RAM; Neo4j gets a **1 GiB** cap because the pinned Neo4j image ships 20 MB log files with
up to seven archives (HTTP keeps five). That allows about 760 MiB across the five log streams,
including HTTP even though it is disabled by default; with its optional GC log's five archives,
the conservative budget is 880 MiB. Content is lost when the container is recreated; the durable
copy is the container's stdout through Docker's json-file driver (`docker compose logs <service>`).

The shared Python logger rotates `/logs/<service>.log` by `LOG_FILE_MAX_BYTES` (compose sets
`20971520`, 20 MiB) with `LOG_FILE_BACKUP_COUNT` backups (compose sets `2`). The worst case is
(1 + 2) x 20 MiB = 60 MiB, which fits the 64 MiB cap; raise the cap and the rotation settings
together (a test checks that the budget fits). The monthly `embeddings` job uses the same file
logger at `/logs/embeddings.log`. The Rust extractors log JSON to stdout only, so their `/logs`
tmpfs stays empty.

### RabbitMQ Configuration

RabbitMQ connections are configured using individual component variables.

| Variable            | Description        | Default          | Required |
| ------------------- | ------------------ | ---------------- | -------- |
| `RABBITMQ_HOST`     | RabbitMQ hostname  | `rabbitmq`       | No       |
| `RABBITMQ_PORT`     | RabbitMQ AMQP port | `5672`           | No       |
| `RABBITMQ_USERNAME` | RabbitMQ username  | `groovemap` | No       |
| `RABBITMQ_PASSWORD` | RabbitMQ password  | `groovemap` | No       |

**Used By**: both extractors, API, Graphinator, Tableinator, Brainzgraphinator, Brainztableinator. The Dashboard holds no RabbitMQ credential; it reads broker metrics from `RABBITMQ_PROMETHEUS_URL` (see [Dashboard Configuration](#dashboard-configuration)).

**Secret convention**: `RABBITMQ_USERNAME_FILE` / `RABBITMQ_PASSWORD_FILE` paths are supported for Docker Compose runtime secrets.

**Examples**:

```bash
# Local development
RABBITMQ_HOST=localhost
RABBITMQ_USERNAME=groovemap
RABBITMQ_PASSWORD=groovemap

# Docker Compose (internal network — these are the defaults)
RABBITMQ_HOST=rabbitmq

# Remote broker with custom credentials
RABBITMQ_HOST=rabbitmq.example.com
RABBITMQ_USERNAME=myuser
RABBITMQ_PASSWORD=mypassword
```

**Connection Properties**:

- Automatic reconnection on failure (up to 5 connection attempts with exponential backoff, behind a circuit breaker)
- Heartbeat: 600 seconds
- Prefetch count is set per consumer, not by a variable: 200 for Brainzgraphinator; in batch
  mode, the larger of 200 and twice the batch size for Graphinator and Tableinator (Tableinator
  without batch mode uses its connection-pool maximum); and the connection-pool maximum
  (channel-global) for Brainztableinator

### Data Storage

| Variable              | Description                      | Effective Compose value | Required |
| --------------------- | -------------------------------- | ----------------------- | -------- |
| `DISCOGS_ROOT`        | Discogs producer data path       | `/discogs-data`         | Yes      |
| `MUSICBRAINZ_ROOT`    | MusicBrainz producer data path   | `/musicbrainz-data`     | Yes      |
| `PERIODIC_CHECK_DAYS` | Per-source update check interval | `5` Discogs / `3` MusicBrainz | No |

**Used By**: `extractor-discogs` and `extractor-musicbrainz`, with separate
named volumes (`discogs_data` and `musicbrainz_data`).

**DISCOGS_ROOT Details**:

- Must be writable by the service user (`${UID}:${GID}` from `.env`); the
  `data-volume-init` one-shot hands `discogs_data` and `musicbrainz_data` to that user
- Needs about 11.3 GB for the Discogs dump (measured); the MusicBrainz dump takes another 39.6 GB in
  its own volume. See [Hardware and sizing](homelab.md#hardware-and-sizing)
- Contains downloaded XML files and metadata cache

**Directory layout**: the Discogs extractor keeps every dump file directly under
`DISCOGS_ROOT`, with no per-type subdirectories:

| Path | Purpose |
| --- | --- |
| `/discogs-data/discogs_20250115_artists.xml.gz` (and `_labels`, `_masters`, `_releases`) | Downloaded dump files |
| `/discogs-data/.discogs_metadata.json` | Checksums and sizes of the downloaded files |
| `/discogs-data/.extraction_status_<version>.json` | Per-dump processing state marker |
| `/discogs-data/flagged/<version>/<type>/` | Records flagged by the data-quality rules |

#### Disk check per-volume shares

`just deploy` resolves each data volume from the rendered Compose
config (override included), groups the volumes by filesystem, and checks every filesystem
against the sum of its volumes' shares (`DATA_VOLUMES` in `scripts/deploy_helpers.py`):

| Volume | Minimum | Recommended |
| --- | --- | --- |
| `postgres_data` | 220 GB | 292 GB |
| `neo4j_data` | 65 GB | 80 GB |
| `discogs_data` | 12 GB | 15 GB |
| `victoria_metrics_data` | 2 GB | 2 GB |
| `rabbitmq_data` | 2 GB | 2 GB |
| Docker's data root (images, layers, logs, small volumes) | 9 GB | 9 GB |
| `musicbrainz_data` | 0 | 50 GB (39.6 GB measured) |

Named volumes on the default driver count against Docker's data root. Docker Desktop's VM
disk, a remote `DOCKER_HOST` and network filesystems cannot be measured, so they warn with
the sizes. The shares come from the first full load measured on lux (252 GB PostgreSQL, of which 43 GB is
the `musicbrainz` schema; 61 GB Neo4j; 39.6 GB `musicbrainz_data`; see
[Hardware and sizing](homelab.md#hardware-and-sizing)): minimums cover Discogs alone, recommended sizes add MusicBrainz and 15-25% headroom. The 2 GB, 2 GB and 9 GB allowances are rough (RabbitMQ measured 0.25 GB).

**PERIODIC_CHECK_DAYS**:

- How often to check for new data dumps
- The minimum is `1`; a value of `0` is raised to one day, so periodic checks
  cannot be disabled
- The source-level default is 15 days; Compose deliberately overrides it per
  producer as shown above

## Database Connections

### Neo4j Configuration

| Variable            | Description                                             | Default     | Required |
| ------------------- | ------------------------------------------------------- | ----------- | -------- |
| `NEO4J_HOST`        | Neo4j hostname, or a full `scheme://host[:port]` URI    | `localhost` | Yes      |
| `NEO4J_PORT`        | Bolt port (used when `NEO4J_HOST` is a bare hostname)   | `7687`      | No       |
| `NEO4J_USERNAME`    | Neo4j username                                          | `neo4j`     | Yes      |
| `NEO4J_PASSWORD`    | Neo4j password                                          | (none)      | Yes      |
| `NEO4J_TLS_ENABLED` | Encrypt the Bolt connection to Neo4j (TLS)             | `false`     | No       |
| `NEO4J_TLS_VERIFY`  | Verify the Neo4j server certificate when TLS is enabled | `true`      | No       |

**Used By**: Graphinator, API, Schema-Init, Dashboard, Brainzgraphinator

**Connection Details**:

- Protocol: Bolt (binary protocol)
- Default port: 7687
- Connection pool: 50 connections (max), 60-second connection acquisition timeout
- Retry logic: Exponential backoff (max 5 attempts)
- Transaction timeout: set on the server, `120s` in the base file and `600s` in the
  production overlay (`NEO4J_db_transaction_timeout`)

**Examples**:

```bash
# Local development
NEO4J_HOST="localhost"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="password"

# Docker Compose
NEO4J_HOST="neo4j"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="groovemap"

# Neo4j Aura (cloud) — NEO4J_HOST accepts a full "scheme://host" URI, passed
# through unchanged (Aura requires the neo4j+s:// routing+TLS scheme; do not
# set NEO4J_TLS_ENABLED here — the scheme already encrypts the connection)
NEO4J_HOST="neo4j+s://xxxxx.databases.neo4j.io"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="your-secure-password"

# TLS for a non-local deployment (verify a real/CA-issued certificate)
NEO4J_HOST="neo4j.example.com"
NEO4J_TLS_ENABLED="true"
NEO4J_TLS_VERIFY="true"
```

### Enabling TLS for Neo4j (production)

By default, services connect to Neo4j over **unencrypted Bolt** (`bolt://host:7687`), which is
acceptable only when the connection stays on a trusted host/network. For any deployment where
Bolt traffic crosses an untrusted network (separate host/VM, overlay network, cloud), enable TLS:

- `NEO4J_TLS_ENABLED=true` — encrypt the Bolt connection.
- `NEO4J_TLS_VERIFY=true` (default) — verify the server certificate against the system CA bundle.
  Set to `false` only for self-signed/internal certificates: traffic stays encrypted, but the
  server identity is not verified (no protection against an active man-in-the-middle).

> **Bolt is not HTTP.** A reverse proxy that TLS-terminates the Neo4j _Browser_ (HTTP, port 7474)
> does **not** secure the Bolt protocol (port 7687) that these services use. To actually encrypt
> Bolt you must terminate TLS at one of:
>
> 1. **Neo4j-native Bolt TLS** — configure an SSL policy + certificate on the Neo4j server
>    (`NEO4J_dbms_ssl_policy_bolt_*`, mounted cert); services keep `bolt://neo4j:7687` and set
>    `NEO4J_TLS_ENABLED=true`. Real/CA cert → `NEO4J_TLS_VERIFY=true`; self-signed → `false`.
> 2. **Reverse-proxy TCP router** (e.g. Traefik TCP router / nginx `stream`) — add a dedicated
>    **TCP** (not HTTP) router with TLS that forwards to `neo4j:7687`; point services at that
>    endpoint with `NEO4J_HOST=<bolt-fqdn>`, `NEO4J_TLS_ENABLED=true`, `NEO4J_TLS_VERIFY=true`
>    (the proxy's managed certificate validates via SNI). The proxy→Neo4j hop is then plaintext on
>    the trusted internal network.

**Security Notes**:

- Use strong passwords in production
- Enable encryption with `bolt+s://` or `bolt+ssc://`
- Consider certificate validation for production
- Rotate credentials regularly

### Neo4j behind a reverse proxy

| Variable | Default | Purpose |
| --- | --- | --- |
| `NEO4J_X_FORWARD_ALLOW_HOSTS` | unset | Comma-separated hostnames an HTTP reverse proxy serves the Neo4j Browser on |
| `NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS` | `false` | `true` lets an allow-listed hostname that resolves to a private (RFC 1918, loopback or link-local) address through. Takes effect only when `NEO4J_X_FORWARD_ALLOW_HOSTS` is set |

When a proxy terminates TLS for the Browser (for example Traefik routing a hostname to a TCP
forwarder in front of `neo4j:7474`), Neo4j has to honour the proxy's `X-Forwarded-Host` and
`X-Forwarded-Proto` headers. Without them its discovery endpoint (`GET /`) hands back
`http://` URLs, which a Browser loaded over `https://` cannot use. Set the hostnames the proxy
serves in `.env`:

```bash
NEO4J_X_FORWARD_ALLOW_HOSTS=neo4j.internal.example
```

The base file turns that into two
[Neo4j settings](https://neo4j.com/docs/operations-manual/current/configuration/configuration-settings/):

| `NEO4J_X_FORWARD_ALLOW_HOSTS` | `server.http.x_forward.allow_hosts` | `server.http.x_forward.allow_proxies` | Effect |
| --- | --- | --- | --- |
| unset | `none` | `none` | No source is trusted: every forwarded header is refused |
| set | its value | `127.0.0.1,none` | Forwarded headers are honoured for those hostnames only |

- **The host list is the real control.** On the pinned Neo4j image, Neo4j sees every HTTP client as
  `127.0.0.1`, behind a proxy or not, so `allow_proxies` cannot name the proxy: a proxy or
  network address never matches, and `127.0.0.1` admits every client. A client that reaches
  port 7474 directly can therefore still send a forwarded header naming an allowed host. Every
  other hostname is refused. Keep the published port bound to a trusted address
  (`DATA_BIND_ADDRESS`).
- **Neither list may be empty.** An empty list means "any source" or "any hostname", and Neo4j
  logs a `SECURITY WARNING` at startup. `none` is an inert entry that keeps each list non-empty.
- **A LAN hostname also needs `NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS=true`.** Neo4j resolves every
  `X-Forwarded-Host` name through DNS and refuses it when the address is loopback, link-local or
  private (`server.http.x_forward.private_ips_enabled`, default `false`). A self-hosted proxy
  name that resolves to a `192.168.x.x`, `10.x` or `172.16-31.x` address is therefore dropped
  even when it is in the allow-list: `debug.log` shows `Rejected X-Forwarded-Host '<name>' from
  127.0.0.1: private IP address blocked`, and discovery falls back to `http://` URLs. Set both:

  ```bash
  NEO4J_X_FORWARD_ALLOW_HOSTS=neo4j.internal.example
  NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS=true
  ```

  | `NEO4J_X_FORWARD_ALLOW_HOSTS` | `NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS` | `server.http.x_forward.private_ips_enabled` |
  | --- | --- | --- |
  | unset | any | `false` (the setting renders empty, the image skips it, and Neo4j keeps its default) |
  | set | unset or `false` | `false` |
  | set | `true` | `true` |

  The opt-in is tied to the host allow-list on purpose. The exact host list (plus
  `allow_proxies` limited to `127.0.0.1`) is the safety control; private addresses are
  accepted only for names in that list. Without a list, no forwarded host is trusted, so the
  opt-in alone must not open private addresses, and the base file keeps them blocked.
- **Bolt is unaffected.** A TCP forwarder in front of `neo4j:7687` carries Bolt unchanged. The
  discovery endpoint advertises `neo4j://<host>:7687`, so the forwarder must listen on 7687 under
  the same hostname for the Browser's default connection URL to work.

The removed `dbms.logs.debug.level` setting is not set either. The `debug.log` level is now part
of Neo4j's Log4j `server-logs.xml` (default `INFO`, at most 8 files of 20 MB inside the `/logs`
tmpfs).

### PostgreSQL Configuration

> These variables describe how a service reaches PostgreSQL. The stack sets them for its own `postgres`; to use an existing PostgreSQL, select the [external-stores mode](#external-postgresql-and-valkey) in `.env` instead of changing them (the override check refuses that; `gm-deployment-e1uh`, [Existing PostgreSQL and Valkey](homelab.md#existing-postgresql-and-valkey)). Reuse needs PgBouncer in session mode only.

| Variable            | Description                                  | Default          | Required |
| ------------------- | -------------------------------------------- | ---------------- | -------- |
| `POSTGRES_HOST`     | PostgreSQL hostname, optionally `host:port`  | `localhost`      | Yes      |
| `POSTGRES_PORT`     | PostgreSQL port (used when not in host)       | `5432`           | No       |
| `POSTGRES_USERNAME` | PostgreSQL username                          | (none)           | Yes      |
| `POSTGRES_PASSWORD` | PostgreSQL password                          | (none)           | Yes      |
| `POSTGRES_DATABASE` | Database name                                | `groovemap` | Yes      |
| `POSTGRES_POOL_MIN_SIZE` | Override the connection-pool minimum for **all** pooled services | per-service default | No |
| `POSTGRES_POOL_MAX_SIZE` | Override the connection-pool maximum for **all** pooled services | per-service default | No |

**Used By**: Tableinator, Dashboard, API, Insights, Brainztableinator, Schema-Init, and the
`embeddings` job (which logs in with its own `EMBEDDING_PIPELINE_POSTGRES_*` credentials)

**Shared memory for the bundled server.** The `postgres` service sets `shm_size` from `POSTGRES_SHM_SIZE`
(Docker size syntax, e.g. `2g`, `4g`). Default `2g`. Parallel hash joins keep their hash tables in
`/dev/shm`: each participant gets `hash_mem_multiplier` (2) × `work_mem` (64MB) = 128 MB, and a gather
runs its leader plus up to `max_parallel_workers_per_gather` (4) workers, so one parallel hash can
use about 640 MB. `max_parallel_workers` (8) bounds the workers across all gathers. 2g covers two
full-width gathers. Raise it when the server runs more concurrent parallel queries, or when you
raise `work_mem` or the parallel settings. Docker's default of 64 MB is too small for these settings.
The cap is not reserved memory. Changing it recreates the `postgres` container, so apply it in a
maintenance window.

**Data volume of the bundled server.** `POSTGRES_DATA_VOLUME` picks the volume `postgres` mounts:
`postgres_data` (the default, where installs so far keep their PostgreSQL 18 data) or
`postgres19_data`, the copy `just pg-upgrade run` writes. Compose renders no other value. Do not set
it by hand: `just pg-upgrade cutover` and `just pg-upgrade rollback` set it together with the matching
`POSTGRES_IMAGE`, because a PostgreSQL 19 image cannot start on the 18 volume or the reverse.
Before it starts anything, `just deploy` compares the image's major with the `PG_VERSION` of the
data directory the stack would mount, and stops with exit 3 when they differ. See
[PostgreSQL 18 to 19 upgrade](postgres-upgrade.md#the-check-just-deploy-makes).

> **Note**: `POSTGRES_HOST` may include a port, e.g. `pgbouncer:6432` (useful when
> connecting through a connection pooler). An embedded port always takes precedence
> over `POSTGRES_PORT`; if no port is present, `POSTGRES_PORT` (default `5432`) is used.
> IPv6 hosts may be bracketed, e.g. `[::1]:6432`.

> **Connection-pool sizing**: Under a shared pooler in *session* mode (e.g. PgBouncer),
> each client connection pins a dedicated Postgres backend for its lifetime, so the sum
> of every service's pool maximum is the deployment's real backend footprint and must
> stay under the pooler's per-database cap. Each service ships a conservative, workload-
> appropriate default (api 2/8, tableinator 2/12, brainztableinator 2/12, insights 1/4;
> dashboard uses a single connection). The two `POSTGRES_POOL_*` overrides clamp the whole
> fleet uniformly without a code change. See
> [PostgreSQL pool exhaustion analysis](https://github.com/groovemap-music/discogs-sql-loader/blob/main/docs/postgres-pool-exhaustion-analysis.md) for the
> rationale.

**Connection Details**:

- Protocol: PostgreSQL wire protocol
- Default port: 5432 (mapped to 5433 in Docker)
- Connection pool: budget-aware per-service sizing (see note above)
- Retry logic: Exponential backoff (max 5 attempts), behind a circuit breaker with a
  30-second recovery window
- Query timeout: none set globally; individual queries set their own `statement_timeout`
  where needed

**Examples**:

```bash
# Local development
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# Docker Compose
POSTGRES_HOST="postgres"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# Remote server
POSTGRES_HOST="db.example.com"
POSTGRES_USERNAME="app_user"
POSTGRES_PASSWORD="secure-password"
POSTGRES_DATABASE="groovemap_prod"

# Through a connection pooler (port embedded in host)
POSTGRES_HOST="pgbouncer:6432"
POSTGRES_USERNAME="app_user"
POSTGRES_PASSWORD="secure-password"
POSTGRES_DATABASE="groovemap_prod"
```

**Performance Tuning**:

```bash
# Clamp the connection-pool min/max across the whole fleet (see the
# "Connection-pool sizing" note above — per-service defaults otherwise apply)
POSTGRES_POOL_MIN_SIZE=10
POSTGRES_POOL_MAX_SIZE=20
```

### Valkey Configuration

> These variables describe how a service reaches Valkey. The stack sets them for its own `valkey`; to use an existing Valkey, select the [external-stores mode](#external-postgresql-and-valkey) in `.env` instead of changing them (the override check refuses that; `gm-deployment-e1uh`, [Existing PostgreSQL and Valkey](homelab.md#existing-postgresql-and-valkey)). A separate logical database is not a security boundary.

| Variable         | Description                            | Default     | Required                               |
| ---------------- | -------------------------------------- | ----------- | -------------------------------------- |
| `VALKEY_HOST`     | Valkey hostname                        | `localhost` | Yes (API, Insights)            |
| `VALKEY_PORT`     | Valkey port                            | `6379`      | No                                     |
| `VALKEY_PASSWORD` | Valkey password (`requirepass`)        | _(none)_    | No (required if Valkey enforces auth)  |

**Used By**: API, Insights. The Dashboard does not read `VALKEY_*`; its platform-health page
only pings `VALKEY_HEALTH_ADDRESS` (default `valkey:6379`).

**Connection Details**:

- Protocol: RESP, spoken by the `valkey-py` client
- TLS: supported. The bundled Valkey is plain `valkey://` on the internal network. For an
  external Valkey, `EXTERNAL_VALKEY_TLS` defaults to `true` (`valkeys://`, verified against
  `secrets/valkey_ca.crt`); see [External Valkey](#external-postgresql-and-valkey)
- Default port: 6379 (override with `VALKEY_PORT`)
- Database: 0 (default)
- Authentication: when `VALKEY_PASSWORD` is set it is embedded in the connection URL (`valkey://:<password>@host:port/0`); omitted entirely when unset. Supports the `_FILE` secret convention (`VALKEY_PASSWORD_FILE`).
- Connection pool: Automatic
- Retry logic: Exponential backoff

**Examples**:

```bash
# Local development (no auth)
VALKEY_HOST="localhost"

# Docker Compose
VALKEY_HOST="valkey"

# Authenticated Valkey (e.g. requirepass enabled)
VALKEY_HOST="valkey"
VALKEY_PASSWORD="<password>"
# or, via Docker secret:
VALKEY_PASSWORD_FILE="/run/secrets/valkey_password"
```

**Cache Configuration**:

- Default TTL: 3600 seconds (1 hour)
- Max memory: 512MB in the base file (change through a reviewed Compose override)
- Eviction policy: `noeviction` (`--maxmemory-policy noeviction`). Valkey never
  drops a key to make room; once `maxmemory` is reached, commands that add
  memory (`SET`, `SETEX`, `INCR`) fail with `OOM command not allowed when used
  memory > 'maxmemory'`, while reads, `DEL`, `GETDEL` and `EXPIRE` keep working.
  Valkey also holds security state that exists nowhere else, namely
  `revoked:jti:*` (logout and admin-logout token revocation) and
  `password_changed:*` (session invalidation after a password reset or change).
  An evicting policy such as `allkeys-lru` could silently drop those keys and
  make a revoked token valid again, so the policy is pinned by
  `tests/deploy/test_docker_compose_prod.py`. The trade-off is that a full
  Valkey fails writes loudly instead of degrading quietly; watch
  `ValkeyMemoryHigh` (see [observability](observability.md)) and raise
  `maxmemory` through a reviewed Compose override before it fills.
- Persistence: append-only file enabled (`--appendonly yes`) on the
  `valkey_data` volume; Valkey is used as a cache plus security state, and
  container replacement does not discard the volume automatically.

### External PostgreSQL and Valkey

Production overlay only. `just deploy` and `just discogs-import-status --prod` read these from
the shell, then `.env`, and add `docker-compose.external-postgres.yml` or
`docker-compose.external-valkey.yml` after `docker-compose.prod.yml`. Unset, they change nothing:
the rendered stack is byte for byte the dedicated one. `just deploy` refuses an external store
(exit 3) unless the reviewed images support it (`EXTERNAL_STORE_FLOORS` in
`scripts/check-images.py`; the reviewed release set meets both floors). The procedure and what each server needs
are in [Existing PostgreSQL and Valkey](homelab.md#existing-postgresql-and-valkey).

| Variable | Default | Meaning |
| --- | --- | --- |
| `GROOVEMAP_POSTGRES` | `local` | `local`: the stack's own `postgres`. `external`: the server below; `postgres` and `postgres-exporter` move to the never-enabled `local-stores` profile |
| `EXTERNAL_POSTGRES_HOST` | none, required | Host of the existing server, reachable from containers (`host.docker.internal` for one on the Docker host) |
| `EXTERNAL_POSTGRES_PORT` | `5432` | Its port; a PgBouncer there must pool by session |
| `EXTERNAL_POSTGRES_DATABASE` | `groovemap` | GrooveMap's own database, never `postgres` or a template |
| `EXTERNAL_POSTGRES_SSLMODE` | `verify-full` | libpq `sslmode` for every PostgreSQL client (`PGSSLMODE`). `verify-full` and `verify-ca` check the server against `secrets/postgres_ca.crt` (`PGSSLROOTCERT`); `require` encrypts without verifying (a warning); `disable`, `allow` and `prefer` are cleartext |
| `EXTERNAL_POSTGRES_ALLOW_PLAINTEXT` | `false` | `true` accepts a cleartext mode to a server off this machine; the password and every query can then be read and the server impersonated on the network path |
| `EXTERNAL_POSTGRES_EXPORTER_ADDRESS` | none | `host:port` of a PostgreSQL exporter that already watches that server. Set: the collector scrapes it and the console probes `http://<address>/` as shared. Unset: nothing scrapes it and the console's row reads disabled. Either way the omitted local exporter is never reported unreachable |
| `GROOVEMAP_VALKEY` | `local` | `local`: the stack's own `valkey`. `external`: the server below; `valkey` and `valkey-exporter` move to `local-stores` |
| `EXTERNAL_VALKEY_HOST` | none, required | Host of the existing Valkey or Redis |
| `EXTERNAL_VALKEY_PORT` | `6379` | Its port |
| `EXTERNAL_VALKEY_DB` | `0` | Logical database number (0-255) |
| `EXTERNAL_VALKEY_KEY_PREFIX` | none, required | Prefix of every GrooveMap key (`VALKEY_KEY_PREFIX`), letters, digits and `_-.:`; no other application may use it |
| `EXTERNAL_VALKEY_TLS` | `true` | TLS (`VALKEY_TLS`, `valkeys://`), verified against `secrets/valkey_ca.crt` (`VALKEY_TLS_CA_FILE`). Strict: true/false, 1/0, yes/no, on/off |
| `EXTERNAL_VALKEY_TLS_VERIFY_HOSTNAME` | `true` | `false` checks the certificate chain but not the host name (a warning) |
| `EXTERNAL_VALKEY_ALLOW_PLAINTEXT` | `false` | `true` accepts `EXTERNAL_VALKEY_TLS=false` to a server off this machine; the password and every key and value can then be read on the network path |

Off this machine means any host but loopback and `host.docker.internal` (this Docker host, which
the overlays map to the host gateway). A container name on a shared Docker network counts as off
this machine, because nothing can tell that network from one that spans hosts.

The credentials are Docker secrets you write before deploying: the GrooveMap role in
`secrets/postgres_username.txt` and `secrets/postgres_password.txt`, the Valkey password in
`secrets/valkey_password.txt`, and the CA certificates in `secrets/postgres_ca.crt` and
`secrets/valkey_ca.crt` when that store verifies its server (with TLS off, or a non-verifying
`sslmode`, `just deploy` leaves an empty placeholder that nothing reads, because the overlay
mounts the file either way). In this mode `just deploy` never lets `create-secrets.sh` invent
them. No GrooveMap service sets `sslmode` itself (they all connect through libpq), so the
`PGSSLMODE` and `PGSSLROOTCERT` environment applies to every one. The services read them through the same `_FILE` variables as with the local stores;
`schema-init` also gets `POSTGRES_PREPROVISIONED=true`, so it verifies the database, role and
`pg_trgm` and never creates a database, role or extension.

The server must also have what the dedicated stack has; the administrator sets it up, and the
SQL is in [homelab.md](homelab.md#what-groovemap-needs-from-each-server):

- **pgvector**: `ghcr.io/groovemap-music/postgres` (the official `postgres:19-alpine` plus
  pgvector, the stack's own `postgres` image) or an equivalent of the server's own major. A
  PostgreSQL 18 server stays on 18 until its administrator upgrades it. Keep the data directory's libc:
  musl to glibc reorders text and needs a full `REINDEX`.
- **`shared_preload_libraries=pg_stat_statements` with `pg_stat_statements.track_utility=off`**,
  as `docker-compose.prod.yml` sets for the stack's own server, so `ALTER ROLE ... PASSWORD` is
  never stored in plaintext.
- **`vector` and `pg_stat_statements` created by a superuser in GrooveMap's database** (neither
  is a trusted extension). GrooveMap's role needs no `pg_read_all_stats`: every service connects
  as that one login, and a role sees its own statements' text. The grant would expose other
  tenants' query text on a shared server.
- **No stored role passwords**: after turning `track_utility` off, remove the
  `CREATE`/`ALTER ROLE ... PASSWORD` entries collected while it was on (the SQL is in homelab.md).

Without them, schema init skips the artist-embedding schema and `pg_stat_statements` with a
notice. The store check below notes a missing `vector` without refusing it, and does not check
`pg_stat_statements`.

Two read-only one-shots verify each server before any service connects, on every
`docker compose up` and first on their own in `just deploy`. They run the stack's own pinned
images, read the credentials from the secret files, and print `ok:` lines or one `FAILED:`
line with the reason:

- `store-check-postgres` (`scripts/store-check-postgres.sh`): the TLS settings (and that the
  session really is encrypted when they ask for it), connection, PostgreSQL 18 or newer,
  `pg_trgm`, `CREATE` on the database and `public`, at least 60 usable connections and no lower
  role or database limit, and session pooling (two concurrent sessions must get two server
  backends, which a PgBouncer in transaction or statement mode does not give). It runs `SELECT`
  and `SHOW` only, inside the configured database.
- `store-check-valkey` (`scripts/store-check-valkey.sh`): the TLS settings, the prefix,
  connection, authentication required, Valkey 8.0 or newer (or Redis 7.2),
  `maxmemory-policy noeviction` and AOF on. It sends `AUTH`, `SELECT`, `PING`, `INFO` and
  `QUIT` only, never a key, `FLUSH*` or `CONFIG`. Over TLS it sends no credential until the
  server's certificate has verified against `secrets/valkey_ca.crt` for `EXTERNAL_VALKEY_HOST`
  (`openssl s_client -verify_hostname -verify_return_error`), and it sends the password only on
  a connection verified that way: `valkey-cli` checks the certificate chain but never the host
  name, so it is used only in cleartext mode. `EXTERNAL_VALKEY_TLS_VERIFY_HOSTNAME=false` skips
  the host name, still verifies the chain, and warns.

On the production stack, and whenever a store is external or monitoring is shared (below),
`just deploy` keeps `COMPOSE_FILE` in `.env` equal to the files it uses (base, production
overlay, external overlays, the shared-monitoring overlay, `docker-compose.override.yml` when
present, joined by the platform's path separator) under a marker comment, so a bare
`docker compose` addresses the same stack and never the development one. It refuses a
`COMPOSE_FILE` it did not write, in `.env` or the shell, and removes its own only on
`just deploy --dev` with both stores local and monitoring local.

With an external Valkey the local `valkey-exporter` is omitted too: the collector's
`valkey-exporter` job gets no target and the console's row reads disabled.

### Shared monitoring

`GROOVEMAP_MONITORING=shared` makes GrooveMap report to an existing Grafana, VictoriaMetrics,
VictoriaTraces, node-exporter and cAdvisor instead of running its own. `just deploy` and
`just discogs-import-status` read it from the shell, then `.env`, and add
`docker-compose.shared-monitoring.yml` after the external-store overlays; it works with the
production overlay and with `--dev`. Unset or `local`, nothing changes: the rendered stack is byte
for byte the dedicated one. The procedure is in [Shared monitoring](homelab.md#shared-monitoring).

| Variable | Default | Meaning |
| --- | --- | --- |
| `GROOVEMAP_MONITORING` | `local` | `local`: the stack's own monitoring services. `shared`: `grafana`, `victoria-metrics`, `victoria-traces`, `node-exporter` and `cadvisor` move to the never-enabled `local-monitoring` profile |
| `SHARED_VICTORIA_METRICS_URL` | none, required | Base URL of the shared VictoriaMetrics (`http://` or `https://`, optional path, no trailing `/`). The collector remote-writes to `<url>/api/v1/write`; the console reads history and probes `<url>/health` |
| `SHARED_VICTORIA_TRACES_URL` | none, required | Base URL of the shared VictoriaTraces. The collector pushes spans to `<url>/insert/opentelemetry/v1/traces`; the console probes `<url>/health` |
| `SHARED_GRAFANA_URL` | `GRAFANA_URL` | The shared Grafana as the console's server reaches it (alerts and its health row), such as `http://grafana:3000` on the shared monitoring network. `GRAFANA_URL` stays the browser's address for deep links; point it at the shared Grafana |
| `SHARED_NODE_EXPORTER_ADDRESS` | none | `host:port` of the shared node-exporter. Set: the collector scrapes it for GrooveMap's dashboards and the console probes it. Unset: neither, and the console lists it as shared but not configured |
| `SHARED_CADVISOR_ADDRESS` | none | `host:port` of the shared cAdvisor, the same way |

The collector keeps one configuration file, `config/otel-collector.yaml`. Its write endpoints and
the scrape targets of the exporters an overlay may omit are `${env:COLLECTOR_*:-default}`
references with the local services as defaults, and the overlays set only those container
variables (`COLLECTOR_METRICS_WRITE_URL`, `COLLECTOR_TRACES_WRITE_URL`, and the
`COLLECTOR_*_TARGETS` lists). The healthcheck validates the same file in the same environment,
so a shared endpoint the collector cannot use turns it unhealthy. Never set `COLLECTOR_*` in
`.env`; the overlays derive them. `just deploy` checks the shape of every `SHARED_*` value before
anything starts.

The console gets the operations-console configurable targets (`<NAME>_MODE` and its URL):
`shared` with the URLs above for VictoriaMetrics, VictoriaTraces, Grafana, node-exporter and
cAdvisor, and `disabled` or `shared` for an omitted PostgreSQL or Valkey exporter. The reviewed
operations-console v0.3.0 reads them. A console that predates them ignores the variables, which is
harmless, but keeps probing the omitted services by their compose names and shows them
unreachable; `just deploy` warns while `.env` pins a console below `CONSOLE_TARGETS_FLOOR` in
`scripts/check-images.py`.

Shared endpoints must accept unauthenticated writes and reads from this host (the usual homelab
setup on an internal Docker network); an `https://` endpoint must present a certificate the system
roots trust. Authenticated or privately signed endpoints are not supported yet.

## JWT Configuration

| Variable                       | Description                                                       | Default | Required  |
| ------------------------------ | ----------------------------------------------------------------- | ------- | --------- |
| `JWT_SECRET_KEY`               | HMAC-SHA256 signing secret                                        | (none)  | Yes (API) |
| `JWT_EXPIRE_MINUTES`           | Token lifetime in minutes (`docker-compose.yml` sets `60`)        | `30`    | No        |
| `JWT_ALGORITHM`                | Signing algorithm; any value other than `HS256` stops the API starting | `HS256` | No   |
| `DISCOGS_USER_AGENT`           | User-Agent for Discogs API requests                               | `GrooveMap-catalog-api/1.0 +https://github.com/groovemap-music/catalog-api` | No |
| `DISCOGS_OAUTH_CALLBACK_URL`   | URL Discogs redirects the user's browser to after the user authorizes the app; Discogs itself never calls it. It must be reachable from the browser that connects (LAN or Tailscale is fine; it need not be public) and sit on the same origin as the Explore page, which hosts `oauth-discogs-callback.html`. When set, the value must exactly match the **Callback URL** field on your Discogs developer app settings page (e.g. `http://groovemap.home.arpa:8006/oauth-discogs-callback.html`, shaped as `<APP_BASE_URL>/oauth-discogs-callback.html`). When unset, the OAuth flow uses out-of-band (OOB) mode: the user copy/pastes a verifier code into the app. | (none)  | No        |
| `APP_BASE_URL`                 | Public origin of the user-facing Explore frontend, used to build absolute links in outbound email (currently the password reset link). Must be reachable from a recipient's mail client — a relative or internal-only URL produces an unclickable link. Any trailing slash is stripped. | `http://localhost:8006` | Yes in production |

**Used By**: API

**`APP_BASE_URL` vs `API_BASE_URL`**: these are different addresses and are easy to confuse.
`API_BASE_URL` is the internal service-to-service address of the API (e.g. `http://api:8004`),
used by Explore, Insights, and the MCP server. `APP_BASE_URL` is the **public** origin a real
user's browser reaches — the one that must appear in email. In production, leaving
`APP_BASE_URL` at its localhost default means every password reset link mails out pointing at
the recipient's own machine.

**JWT Details**:

- Algorithm: HS256 (HMAC-SHA256)
- Token format: Standard JWT (`header.body.signature`, base64url-encoded)
- Payload claims: `sub` (user UUID), `email`, `iat`, `exp`, `jti` (the token ID that logout revokes)

**Security Notes**:

- Use a cryptographically random secret of at least 32 bytes in production
- Rotate the secret to invalidate all existing tokens
- Never log or expose `JWT_SECRET_KEY`
- In the development stack, `just deploy` or `just app-secrets` generates one in `.env` (replacing only the old published value, which signs everyone out)
- In production, supply via `JWT_SECRET_KEY_FILE` pointing to a Docker secret file — see [Production Secrets](#production-secrets)

**Examples**:

```bash
# Generate a secure random secret (32 bytes as 64 hex characters)
JWT_SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')

# Set token lifetime
JWT_EXPIRE_MINUTES=30     # 30 minutes (default)
JWT_EXPIRE_MINUTES=60     # 1 hour
JWT_EXPIRE_MINUTES=1440   # 24 hours

# Discogs User-Agent (optional; overrides the catalog-api default)
DISCOGS_USER_AGENT="GrooveMap/1.0 +https://groovemap.music"

# Optional — Discogs OAuth callback URL. Discogs redirects the user's browser
# there after authorization; it does not call it, so it only has to be reachable
# from the browser that connects (not from the internet), on the Explore origin.
# When set, end users no longer have to copy/paste a verifier code. The URL must
# also be registered as the "Callback URL" on the Discogs developer app settings page.
DISCOGS_OAUTH_CALLBACK_URL="http://groovemap.home.arpa:8006/oauth-discogs-callback.html"
```

## Logging Configuration

| Variable    | Description       | Default | Valid Values                                    |
| ----------- | ----------------- | ------- | ----------------------------------------------- |
| `LOG_LEVEL` | Logging verbosity | `INFO`  | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |

**Used By**: All services

**Log Level Behavior**:

| Level      | Output                                    | Use Case               |
| ---------- | ----------------------------------------- | ---------------------- |
| `DEBUG`    | All logs + query details + internal state | Development, debugging |
| `INFO`     | Normal operation logs                     | Production (default)   |
| `WARNING`  | Warnings and errors                       | Production (minimal)   |
| `ERROR`    | Errors only                               | Production (alerts)    |
| `CRITICAL` | Critical errors only                      | Production (severe)    |

**Examples**:

```bash
# Development - see everything
LOG_LEVEL=DEBUG

# Production - normal operation
LOG_LEVEL=INFO

# Production - minimal logging
LOG_LEVEL=WARNING
```

**Debug Level Features**:

- PostgreSQL query logging
- RabbitMQ message details
- Cache hit/miss statistics
- Internal state transitions

See [Logging Guide](https://github.com/groovemap-music/catalog-api/blob/main/docs/logging-guide.md) for detailed logging information.

## Consumer Management

| Variable                | Description                             | Default       | Range     |
| ----------------------- | --------------------------------------- | ------------- | --------- |
| `CONSUMER_CANCEL_DELAY` | Seconds before canceling idle consumers | `300` (5 min) | 60-3600   |
| `QUEUE_CHECK_INTERVAL`  | Seconds between queue checks when idle  | `3600` (1 hr) | 300-86400 |
| `STUCK_CHECK_INTERVAL`  | Seconds between stuck-state checks      | `30`          | 5-300     |
| `STARTUP_IDLE_TIMEOUT`  | Seconds after startup with no messages before entering idle mode | `30` | — |
| `IDLE_LOG_INTERVAL`     | Seconds between idle status log lines   | `300` (5 min) | —         |
| `STARTUP_DELAY`         | Seconds to wait before starting (Compose: `15` Graphinator, `20` Tableinator and Brainzgraphinator, `25` Brainztableinator). Read only by these consumers; `api` and `insights` do not read it and are ordered by `depends_on` health conditions | `5` | — |
| `HEALTH_PORT`           | Internal health port                    | `8001` graph consumers, `8002` table consumers | — |

**Used By**: Graphinator, Tableinator, Brainzgraphinator, Brainztableinator

**Purpose**: Smart resource management for RabbitMQ connections

**How It Works**:

1. Service processes messages from all queues
1. When all queues are empty for `CONSUMER_CANCEL_DELAY` seconds:
   - Close RabbitMQ connections
   - Stop progress logging
   - Enter "waiting" mode
1. Every `QUEUE_CHECK_INTERVAL` seconds:
   - Briefly connect to RabbitMQ
   - Check all queues for new messages
   - If messages found, restart consumers
1. When new messages detected:
   - Reconnect to RabbitMQ
   - Resume all consumers
   - Resume progress logging

**Configuration Examples**:

```bash
# Aggressive resource saving (testing)
CONSUMER_CANCEL_DELAY=60     # 1 minute
QUEUE_CHECK_INTERVAL=300     # 5 minutes

# Balanced (default)
CONSUMER_CANCEL_DELAY=300    # 5 minutes
QUEUE_CHECK_INTERVAL=3600    # 1 hour

# Conservative (always connected)
CONSUMER_CANCEL_DELAY=3600   # 1 hour
QUEUE_CHECK_INTERVAL=300     # 5 minutes (doesn't matter if rarely triggered)
```

See [Consumer Cancellation](https://github.com/groovemap-music/discogs-graph-enricher/blob/main/docs/consumer-cancellation.md) for details.

## Batch Processing Configuration

| Variable                        | Description                              | Code Default | Docker Compose | Range      |
| ------------------------------- | ---------------------------------------- | ------------ | -------------- | ---------- |
| `NEO4J_BATCH_MODE`              | Enable batch processing for Neo4j writes | `true`       | `true`         | true/false |
| `NEO4J_BATCH_SIZE`              | Records per batch for Neo4j              | `100`        | `500`          | 10-1000    |
| `NEO4J_BATCH_FLUSH_INTERVAL`    | Seconds between automatic flushes        | `5.0`        | `2.0`          | 1.0-60.0   |
| `POSTGRES_BATCH_MODE`           | Enable batch processing for PostgreSQL   | `true`       | `true`         | true/false |
| `POSTGRES_BATCH_SIZE`           | Records per batch for PostgreSQL         | `100`        | `500`          | 10-1000    |
| `POSTGRES_BATCH_FLUSH_INTERVAL` | Seconds between automatic flushes        | `5.0`        | `2.0`          | 1.0-60.0   |

**Used By**: Graphinator (Neo4j), Tableinator (PostgreSQL), Brainzgraphinator (Neo4j). Brainztableinator does **not** use batch flushing — it commits one PostgreSQL transaction per message and instead couples RabbitMQ prefetch to its connection-pool size (channel-global QoS = pool max); the `POSTGRES_BATCH_*` variables have no effect on it.

**Purpose**: Improve write performance by batching multiple database operations

**How Batch Processing Works**:

1. Messages are collected into batches instead of being processed individually
1. When batch reaches `BATCH_SIZE` or `BATCH_FLUSH_INTERVAL` expires:
   - All records in batch are written in a single database operation
   - Message acknowledgments are sent after successful write
1. On service shutdown:
   - All pending batches are flushed automatically
   - No data loss occurs during graceful shutdown

**Performance Impact**:

- **Throughput**: 3-5x improvement in write operations per second
- **Database Load**: Fewer transactions, reduced connection overhead
- **Latency**: Slight increase (up to `BATCH_FLUSH_INTERVAL` seconds)
- **Memory**: Increased by approximately `BATCH_SIZE * record_size`

**Configuration Examples**:

```bash
# High throughput (recommended for initial data load)
NEO4J_BATCH_MODE=true
NEO4J_BATCH_SIZE=500
NEO4J_BATCH_FLUSH_INTERVAL=10.0

# Low latency (real-time updates)
NEO4J_BATCH_MODE=true
NEO4J_BATCH_SIZE=10
NEO4J_BATCH_FLUSH_INTERVAL=1.0

# Disabled (per-message processing)
NEO4J_BATCH_MODE=false
# BATCH_SIZE and FLUSH_INTERVAL ignored when disabled
```

**Best Practices**:

- **Initial Load**: Use larger batch sizes (500-1000) for faster initial data loading
- **Real-time Updates**: Use smaller batches (10-50) for lower latency
- **Memory Constrained**: Reduce batch size if memory usage is a concern
- **High Throughput**: Increase flush interval to accumulate more records
- **Testing**: Disable batch mode to debug individual record processing

**Monitoring**:

Batch processing logs provide visibility into performance:

```
🚀 Batch processing enabled (batch_size=100, flush_interval=5.0)
📦 Flushing batch for artists (size=100)
✅ Batch flushed successfully (artists: 100 records in 0.45s)
```

See [Performance Guide](performance-guide.md) for detailed optimization strategies.

## Dashboard Configuration

| Variable                | Description                                  | Default           | Required |
| ------------------------ | --------------------------------------------- | ----------------- | -------- |
| `RABBITMQ_PROMETHEUS_URL` | Base URL of the broker's `rabbitmq_prometheus` endpoint; queue stats are read from `/metrics/detailed` | `http://rabbitmq:15692` | No       |
| `CORS_ORIGINS`                 | Comma-separated list of allowed CORS origins | (none — disabled) | No       |
| `CACHE_WARMING_ENABLED`        | Pre-warm cache on startup                    | `true`            | No       |
| `CACHE_WEBHOOK_SECRET`         | Secret for cache invalidation webhooks       | (none — disabled) | No       |
| `API_HOST`                     | API service hostname for admin proxy         | `api`             | No       |
| `API_PORT`                     | API service port for admin proxy             | `8004`            | No       |
| `VICTORIA_METRICS_URL`         | VictoriaMetrics base URL for the history tabs and its health probe | `http://victoria-metrics:8428` | No |
| `GRAFANA_API_URL`              | In-network Grafana the server asks for firing alerts | falls back to `GRAFANA_URL` | No |
| `GRAFANA_URL`                  | Browser-facing Grafana base for deep links; Compose default `http://localhost:3000` | (none — no links) | No |
| `TRACES_URL`                   | Browser-facing base for trace links          | `GRAFANA_URL`     | No       |
| `GRAFANA_TOKEN_FILE`           | File holding a Grafana Viewer token for alerts; the production overlay mounts `grafana_viewer_token` | (none — alerts off) | No |
| `SESSION_COOKIE_SECURE`        | Secure attribute on the session cookie; see [below](#console-session-cookie-and-https) | `true` | No |
| `SESSION_CACHE_SECONDS`        | Seconds a validated session is cached (capped at 30) | `30`      | No       |
| `VICTORIA_TRACES_URL`, `OTEL_COLLECTOR_HEALTH_URL`, `VALKEY_HEALTH_ADDRESS` | Platform-health probe targets | `http://victoria-traces:10428`, `http://otel-collector:13133`, `valkey:6379` | No |

**Used By**: Dashboard only (for `CACHE_WARMING_ENABLED`, `CACHE_WEBHOOK_SECRET`); `CORS_ORIGINS` is also supported by the API and Explore — see the [API](#api) and [Explore](#explore) sections below. `API_HOST` / `API_PORT` are used by the admin proxy router to forward authenticated admin requests to the API service.

**Notes**:

- The dashboard reads queue depth, consumers, and publish/ack rates from the broker's unauthenticated `rabbitmq_prometheus` endpoint on the internal network. It holds no RabbitMQ credential and opens no AMQP or management-API connection, so the production overlay mounts no RabbitMQ secrets into it
- `CORS_ORIGINS` is optional; omit it to restrict cross-origin access
- `CACHE_WEBHOOK_SECRET` enables an authenticated endpoint to invalidate cached queries
- `API_HOST` / `API_PORT` configure the admin proxy — the dashboard forwards admin panel requests (login, extraction trigger, DLQ purge) to the API service at `http://{API_HOST}:{API_PORT}`

## Python Version

| Variable         | Description               | Default | Used By       |
| ---------------- | ------------------------- | ------- | ------------- |
| `PYTHON_VERSION` | Python version for builds | `3.14`  | Docker, CI/CD |

**Used By**: Source-repository build systems, not this repository's Compose
services. Deployment consumes already-built images.

**Purpose**: Compatibility metadata retained in `.env.example`; it does not
select the Python interpreter inside a promoted image.

**Notes**:

- Supported version line: Python 3.14
- Managed runtime pins use Python 3.14.7
- Older and newer minor versions are not supported

## Service-Specific Settings

### API

```bash
# Required
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"
NEO4J_HOST="localhost"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="groovemap"
JWT_SECRET_KEY="your-secret-key-here"

# Valkey (default: localhost)
VALKEY_HOST="localhost"

# Optional — overrides the catalog-api default User-Agent
DISCOGS_USER_AGENT="GrooveMap/1.0 +https://groovemap.music"

# Optional — HKDF master encryption key (derives OAuth + TOTP encryption keys)
# Required for TOTP 2FA. Without it, OAuth tokens are stored unencrypted and 2FA is disabled.
# Generate with: python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'
# In production, supply via ENCRYPTION_MASTER_KEY_FILE (Docker secret)
ENCRYPTION_MASTER_KEY="your-master-key-here"

# Shared secret gating the internal /api/internal/insights/* router.
# These endpoints are mounted on the public app and reachable through the explore proxy,
# so the /api/internal prefix alone provides NO isolation. Callers must present this value
# as the X-Internal-Secret header; the insights service is configured with the same value.
# When unset, the router fails closed (rejects every caller). Supply via
# INSIGHTS_INTERNAL_SECRET_FILE (Docker secret) in production.
# Full trust-model rationale: architecture.md § "Why insights needs a shared secret".
INSIGHTS_INTERNAL_SECRET="change-me-in-production"

# Optional — Resend transactional email for password reset notifications
# When not set, password reset links are logged to stdout instead of emailed.
# Get your API key from https://resend.com/api-keys
# RESEND_API_KEY="your-resend-api-key"
# RESEND_SENDER_EMAIL="noreply@yourdomain.com"   # Must be verified in Resend
# RESEND_SENDER_NAME="GrooveMap"

# Optional — CORS origins (comma-separated; omit to disable CORS)
CORS_ORIGINS="http://localhost:8003,http://localhost:8006"

# Optional — snapshot settings
SNAPSHOT_TTL_DAYS=28     # Snapshot expiry in days (default: 28)
SNAPSHOT_MAX_NODES=100   # Max nodes per snapshot (default: 100)

# Optional
JWT_EXPIRE_MINUTES=1440
LOG_LEVEL=INFO
```

Published endpoints: <http://localhost:8004> (service) and
<http://localhost:8005/health> (health probe).

After configuring Resend, follow the
[transactional email live-verification runbook](transactional-email-verification.md).
The final send and password change require explicit operator approval; the
configuration examples above do not prove live delivery.

**Notes**: After startup, set Discogs app credentials using the `catalog-setup` CLI bundled in the API container.
`catalog-setup --set` (catalog-api v0.18.0 and later) reads `DISCOGS_CONSUMER_KEY` / `DISCOGS_CONSUMER_SECRET` (or
their `_FILE` variants) from the environment, and otherwise asks for each with a hidden prompt, so the secret never
lands in shell history or the process list. **Breaking change in v0.18.0:** `--consumer-key` and `--consumer-secret`
are no longer accepted; use `--set`.

```bash
# Interactive: hidden getpass prompts for the key and the secret
docker exec -it <api-container> catalog-setup --set

# Verify (values are masked; unchanged)
docker exec <api-container> catalog-setup --show
```

See the [API README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md) for full setup instructions.

### Schema-Init

```bash
# Required
NEO4J_HOST="localhost"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="groovemap"
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# Optional
LOG_LEVEL=INFO
```

**Notes**: database-schema v0.18.0 and later refuse to start (exit 2) without `POSTGRES_HOST` and `NEO4J_HOST`, or
with the built-in `groovemap` password for either store unless `GROOVEMAP_ALLOW_DEFAULT_PASSWORDS=1`. The
development compose file sets that flag, because its stores use the built-in passwords; the production overlay
removes it, so production always reads the passwords from `secrets/`. Since v0.18.0 an exit 0 also means every
declared column matches the catalog: a column changed by hand is logged as `Schema drift` and the init exits 1.

Schema-init is a one-shot initializer — it exits 0 on success and 1 on failure. It has no health check port. In Docker Compose, all dependent services use `condition: service_completed_successfully`. Re-running on an already-initialized database is a no-op (all DDL uses `IF NOT EXISTS`).

### Extractor

The extractor runs as two Docker services: `extractor-discogs` and `extractor-musicbrainz`.

```bash
# Required (Discogs mode)
DISCOGS_ROOT="/discogs-data"

# Required (MusicBrainz mode)
MUSICBRAINZ_ROOT="/musicbrainz-data"

# RabbitMQ
RABBITMQ_HOST=rabbitmq           # default: rabbitmq
RABBITMQ_USERNAME=groovemap # default: groovemap
RABBITMQ_PASSWORD=groovemap # default: groovemap

# Optional
PERIODIC_CHECK_DAYS=5            # Days between update checks (code default: 15, docker-compose: 5 Discogs / 3 MusicBrainz)
BATCH_SIZE=100                   # Records per AMQP publish batch (default: 100)
MAX_WORKERS=4                    # Concurrent processing workers (default: number of CPU cores)
FORCE_REPROCESS=false            # Force reprocess even if already extracted (default: false)
QUEUE_SIZE=5000                  # Internal pipeline channel capacity (default: 5000)
PROGRESS_LOG_INTERVAL=1000       # Records between progress log lines (default: 1000)
STATE_SAVE_INTERVAL=5000         # Records between state-marker saves (default: 5000)
FAILURE_COOLDOWN_SECS=600        # Pause after a failed run before exiting (default: 600)
HEALTH_PORT=8000                 # Internal health port (default: 8000)
LOG_LEVEL=INFO

# Discogs only — promoted data-quality rules mounted by Compose
DATA_QUALITY_RULES=/config/extraction-rules.yaml

# MusicBrainz only
MUSICBRAINZ_DUMP_URL=https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/  # default
MUSICBRAINZ_XZ_THREADS=6          # xz encoder threads for the dump re-encode (default: min(cores, 6))
```

Internal health port: 8000 on each extractor. It is not published to the host;
use `docker compose ps` for status.

### Graphinator

```bash
# Required
NEO4J_HOST="localhost"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="groovemap"

# RabbitMQ
RABBITMQ_HOST=rabbitmq           # default: rabbitmq
RABBITMQ_USERNAME=groovemap # default: groovemap
RABBITMQ_PASSWORD=groovemap # default: groovemap

# Optional - Consumer Management
CONSUMER_CANCEL_DELAY=300
QUEUE_CHECK_INTERVAL=3600
STUCK_CHECK_INTERVAL=30    # Seconds between stuck-state checks

# Optional - Batch Processing (enabled by default)
NEO4J_BATCH_MODE=true
NEO4J_BATCH_SIZE=500
NEO4J_BATCH_FLUSH_INTERVAL=2.0

# Optional - Startup
STARTUP_DELAY=15                 # Seconds to wait before starting (code default: 5, docker-compose: 15)

# Optional - Logging
LOG_LEVEL=INFO
```

Internal health port: 8001. It is not published to the host; use
`docker compose ps` for status.

### Tableinator

```bash
# Required
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# RabbitMQ
RABBITMQ_HOST=rabbitmq           # default: rabbitmq
RABBITMQ_USERNAME=groovemap # default: groovemap
RABBITMQ_PASSWORD=groovemap # default: groovemap

# Optional - Consumer Management
CONSUMER_CANCEL_DELAY=300
QUEUE_CHECK_INTERVAL=3600
STUCK_CHECK_INTERVAL=30    # Seconds between stuck-state checks

# Optional - Batch Processing (enabled by default)
POSTGRES_BATCH_MODE=true
POSTGRES_BATCH_SIZE=500
POSTGRES_BATCH_FLUSH_INTERVAL=2.0

# Optional - Startup
STARTUP_DELAY=20                 # Seconds to wait before starting (code default: 5, docker-compose: 20)

# Optional - Logging
LOG_LEVEL=INFO
```

Internal health port: 8002. It is not published to the host; use
`docker compose ps` for status.

### Explore

```bash
# Required
API_BASE_URL="http://api:8004"   # URL of the API service to proxy requests to

# Optional
CORS_ORIGINS="http://localhost:3000,http://localhost:8003"  # comma-separated origins
LOG_LEVEL=INFO
```

Compose also passes two settings from `.env`. An unset or empty value gives the image's own default:

| `.env` variable | Reaches Explore as | Default | Purpose |
| --- | --- | --- | --- |
| `EXPLORE_FORWARDED_ALLOW_IPS` | `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxies whose `X-Forwarded-For` Explore believes. See [Behind a reverse proxy](#explore-behind-a-reverse-proxy). |
| `EXPLORE_PUBLIC_URL` | `PUBLIC_URL` | `APP_BASE_URL`, else `https://groovemap.music` | Public origin written into the page's link-preview tags (`og:url`, `og:image`). It follows `APP_BASE_URL`, which `just deploy` fills in; set it only when the address people share differs from it, as an `https://` origin with no trailing path. |

The `EXPLORE_` prefix keeps the first one apart from catalog-api's own `FORWARDED_ALLOW_IPS`, which
this compose file does not take from `.env`. These two settings need Graph Explorer v0.10.0 or later;
older images ignore them.

Graph Explorer v0.10.0 also no longer serves `/docs`, `/redoc` or `/openapi.json`; its `/api` proxy forwards
only the operations in its promoted catalog-api contract (anything else is `404`, so call catalog-api directly
for other routes) and answers `413` to a body over 1 MiB; and every response carries a
`Content-Security-Policy` with `X-Frame-Options: DENY`, so it cannot be framed by another site.

Published health endpoint: <http://localhost:8007/health>.

#### Explore behind a reverse proxy

Explore is the public edge. It drops every forwarding header a visitor sends and sets
`X-Forwarded-For` and `X-Forwarded-Proto` itself, from the connection it accepted. Behind a reverse
proxy that connection comes from the proxy, so unless `EXPLORE_FORWARDED_ALLOW_IPS` lists the proxy,
catalog-api sees every visitor as the proxy's address and its per-address rate limits treat them as
one client. Once the proxy is listed, Explore reads `X-Forwarded-For` from the right and takes the
first address that is not listed as the visitor. The proxy must append the address it saw (Traefik,
Caddy and nginx's `$proxy_add_x_forwarded_for` do) and set `X-Forwarded-Proto`.

Which address Explore sees depends on where the proxy runs. Check it rather than guess: before you list
the proxy, send one request through it and read `docker compose logs explore`, whose access line starts
with the peer address (for example `INFO:     172.20.0.30:56972 - "GET /api/auth/me HTTP/1.1" 401`).
Once the proxy is listed, the same line shows the visitor's address instead, which is how to confirm the
setting took. Or run
`docker network inspect <network> -f '{{range .IPAM.Config}}{{.Gateway}}{{end}}'` for the gateway.

| The proxy runs | Explore sees | Set `EXPLORE_FORWARDED_ALLOW_IPS` to |
| --- | --- | --- |
| In Docker, on the `groovemap` network (or a network shared with Explore) | the proxy container's address on the network it shares with Explore | that container's address. Pin it with `ipv4_address` in your override, or list its network's subnet if you accept the caveat below |
| On the host, through the published port (`WEB_BIND_ADDRESS=127.0.0.1`) | on a tested Docker Desktop engine, the `groovemap` network's gateway, `172.20.0.1`, not the proxy's own address | the gateway address |

**Listing a whole network trusts everything on it.** A visitor who is a member of a listed network, or
who reaches the published port directly when Docker presents them as the gateway, is trusted too, and
can then choose the address catalog-api sees. Prefer a single address. With the gateway listed, restrict
the published port so that only the proxy can reach it: set `WEB_BIND_ADDRESS=127.0.0.1` (the proxy then
connects to `127.0.0.1:8006`). If the port stays reachable from the LAN, a visitor connecting directly
may arrive as a listed address, so do not list the gateway unless the bind is restricted.

**Never set `EXPLORE_FORWARDED_ALLOW_IPS=*`.** Uvicorn would then trust every connection and take the
leftmost `X-Forwarded-For` entry, which the visitor writes, so a visitor could claim any address.

**catalog-api must trust Explore too.** catalog-api believes `X-Forwarded-For` only from its own
`FORWARDED_ALLOW_IPS` (default `172.20.0.0/16`). That default covers Explore because the base compose file
pins the `groovemap` network to `172.20.0.0/16`. If you change that subnet in an override
([override.md](../skills/groovemap-homelab/references/override.md#subnet)), set catalog-api's value to the
new subnet in the same override, or catalog-api sees Explore's address for every visitor:

```yaml
services:
  api:
    environment:
      FORWARDED_ALLOW_IPS: 172.28.0.0/16
```

### Dashboard

```bash
# Required
NEO4J_HOST="localhost"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="groovemap"
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# Broker metrics (queue depth and publish/ack rates)
RABBITMQ_PROMETHEUS_URL=http://rabbitmq:15692  # default: http://rabbitmq:15692

# History, alerts and deep links (Compose values)
VICTORIA_METRICS_URL=http://victoria-metrics:8428
GRAFANA_API_URL=http://grafana:3000
GRAFANA_URL=http://localhost:3000   # set to the public Grafana URL outside local dev
TRACES_URL=http://localhost:3000    # defaults to GRAFANA_URL

# Optional - Session cookie
SESSION_COOKIE_SECURE=false        # true/1/yes or false/0/no; anything else stops the console starting

# Optional - CORS (off unless set; then GET-only and without credentials)
CORS_ORIGINS="http://localhost:8003,http://localhost:8006"  # comma-separated origins

# Optional - Cache
CACHE_WARMING_ENABLED=true         # Pre-warm cache on startup
CACHE_WEBHOOK_SECRET=              # Secret for cache invalidation webhooks

# Optional - Logging
LOG_LEVEL=INFO
```

Published health endpoint: <http://localhost:8003/health>.

Compose also passes one setting from `.env` to the console. An unset or empty value gives the default:

| `.env` variable | Reaches the console as | Default | Purpose |
| --- | --- | --- | --- |
| `DASHBOARD_FORWARDED_ALLOW_IPS` | `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxies whose `X-Forwarded-For` the console believes. See [Console behind a reverse proxy](#console-behind-a-reverse-proxy). |

The `DASHBOARD_` prefix keeps it apart from catalog-api's own `FORWARDED_ALLOW_IPS`, which this compose file does
not take from `.env`.

#### Console behind a reverse proxy

The console's admin proxy forwards the peer address it sees to catalog-api. Behind a reverse proxy that peer
is the proxy, so every admin sign-in reaches catalog-api from the proxy's address, and catalog-api's protection
against a stranger locking the operator out does not work for the console. Set `DASHBOARD_FORWARDED_ALLOW_IPS`
to the proxy's address as the console sees it, the same way as Graph Explorer in
[Explore behind a reverse proxy](#explore-behind-a-reverse-proxy): one address, never a whole network unless
the bind is restricted there, and never `*`. Unset or empty means `127.0.0.1`, which trusts no proxy.

Check the address rather than guess. Before you list the proxy, send one sign-in through it and read
`docker compose logs dashboard`; the access line shows the peer address. Once the proxy is listed, the same
line shows the visitor's address instead.

**Never set `DASHBOARD_FORWARDED_ALLOW_IPS=*`.** The console would then take the leftmost `X-Forwarded-For`
entry, which the visitor writes, so a visitor could claim any address to catalog-api.

**catalog-api must trust the console too.** catalog-api believes `X-Forwarded-For` only from its own
`FORWARDED_ALLOW_IPS` (default `172.20.0.0/16`), which covers the console on the `groovemap` network. If you
change that subnet in an override, set catalog-api's value to the new subnet in the same override
([override.md](../skills/groovemap-homelab/references/override.md#subnet)), as for Explore above.

#### Console session cookie and HTTPS

The console signs operators in with an HttpOnly session cookie
(`__Host-groovemap_console_session`) that is **Secure by default**, whatever scheme the console
itself sees. Only an explicit `SESSION_COOKIE_SECURE=false` turns Secure off.

- **Development:** `docker-compose.yml` sets `SESSION_COOKIE_SECURE=false` on `dashboard`, because
  the dev stack serves the console over plain http on port 8003. Without it, Safari (on any
  host) and every browser on `http://<host>:8003` drop the Secure cookie and sign-in silently
  returns to the login form. Chromium and Firefox accept a Secure cookie on `http://localhost`.
- **Production:** `docker-compose.prod.yml` resets the base file's value (`!reset null`; Compose
  merges `environment` key by key, so the opt-out would otherwise carry over), so the Secure default applies. The
  production console should be reached over HTTPS. Reached over plain http away from
  localhost, the browser drops the cookie and sign-in silently returns to the login form. The
  fix is a TLS endpoint in front (below).
- **Production on a trusted LAN without TLS:** set `GROOVEMAP_ALLOW_INSECURE_CONSOLE=true` in
  `.env`, then recreate the console
  (`docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps dashboard`,
  with your project name and override file if you use them). The overlay then loads
  `config/console-insecure.true.env`, which sets `SESSION_COOKIE_SECURE=false` for `dashboard`
  only. Unset, or any value but exactly `true`, leaves today's Secure default and an identical
  Compose render. With the opt-in the session cookie crosses the network unencrypted, so anyone
  on the path can read it: use it only where you trust every device on the network.
- **What `just deploy` does:** after the stack is up and before it prints the endpoints, a
  production run explains this and the two options when `APP_BASE_URL` (the TLS heuristic) or
  the console's own published URL (the one in the endpoints block, `DASHBOARD_HOST_PORT`) is
  plain `http://` on a host other than localhost. It names the console URL, for example
  "GrooveMap is configured for plain http (APP_BASE_URL=http://nas:8006), so the console at
  http://nas:8003 is reached without TLS". With a TLS proxy, set `https://` in `APP_BASE_URL`
  and bind the raw ports to `127.0.0.1` (`WEB_BIND_ADDRESS`) and it stays quiet. On a terminal
  it offers to set the opt-in and recreate only `dashboard`, defaulting to no; otherwise it only
  prints the guidance. It is also silent with the opt-in set and for `--dev`.

The TLS endpoint in front of the production console must:

- pass `Cookie` and `Set-Cookie` unchanged (no `SESSION_COOKIE_SECURE` is needed behind it);
- pass `X-GrooveMap-Console`, `Sec-Fetch-Site`, `Origin` and `Authorization`;
- keep the browser's `Host` header, unchanged. From operations-console v0.6.0 the live feed (`/ws`) refuses
  a handshake whose `Origin` host and port differ from `Host` (close code 1008, logged as a refused origin);
  it does not read `X-Forwarded-Host`. In nginx set `proxy_set_header Host $http_host;` (nginx's default sends
  the upstream name); in Traefik and Caddy leave Host rewriting off;
- not frame the console, inject scripts into its pages, or replace its security headers with weaker ones:
  v0.6.0 sends a strict `Content-Security-Policy` (`default-src 'self'`, `frame-ancestors 'none'`) and
  `X-Frame-Options: DENY` on every response;
- serve the console at the root of its own host name (no path prefix);
- forward `/ws` with `Upgrade` (WebSocket);
- not log `/ws` query strings or `Cookie`/`Set-Cookie` headers.

Credentialed CORS is gone: nothing in this repository sets `CORS_ORIGINS` for `dashboard`, and
Grafana only navigates to the console.

### Insights

```bash
# Required
API_BASE_URL="http://api:8004"       # URL of the API service (fetches raw query data over HTTP)
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# Optional - Valkey Caching
VALKEY_HOST="localhost"                        # Valkey hostname for result caching (default: localhost)

# Internal API authentication — MUST match the API service's INSIGHTS_INTERNAL_SECRET.
# The API's /api/internal/insights/* router is mounted on the public app and reachable
# through the explore proxy, so it is gated by this shared secret (sent as the
# X-Internal-Secret header). When unset on the API, the router fails closed (rejects all
# callers); when unset here, the insights service cannot fetch its computation data.
# Full trust-model rationale: architecture.md § "Why insights needs a shared secret".
INSIGHTS_INTERNAL_SECRET="change-me-in-production"

# Optional - Scheduler
INSIGHTS_SCHEDULE_HOURS=24                    # Hours between computation cycles; blank, zero, negative or non-integer means 24 (default: 24)
INSIGHTS_SCHEDULE_START=                      # UTC time of day (HH or HH:MM) cycles start at, then every interval (default: unset, first cycle ~30 s after startup)
INSIGHTS_COMPUTATIONS=                        # Comma-separated computations to run, by insight_type (default: unset or empty, all twelve)
INSIGHTS_RETRY_BACKOFF_S=60                   # Backoff before re-running a failed computation, doubling to 15 min (default: 60)
INSIGHTS_DATABASE_PROBE_TIMEOUT_S=3           # Seconds a health probe waits for PostgreSQL (default: 3)

# Optional - Milestones
INSIGHTS_MILESTONE_YEARS="25,30,40,50,75,100" # Anniversary years to highlight (default: 25,30,40,50,75,100)

# Optional - Logging
LOG_LEVEL=INFO
```

`insights` has no startup delay. Compose orders it with `depends_on` health
conditions.

Internal health port: 8009. It is not published to the host; use
`docker compose ps` for status.

**Notes**: The Insights service uses Valkey for caching computed results (cache-aside pattern). The cache TTL matches the `INSIGHTS_SCHEDULE_HOURS` interval and is invalidated after each computation run. If Valkey is unavailable, the service operates without caching.

#### `INSIGHTS_SCHEDULE_HOURS` and `INSIGHTS_SCHEDULE_START`

`INSIGHTS_SCHEDULE_HOURS` is the interval between cycles, read as a whole number of hours. Compose passes
it through with a default of `24`, so unset or empty gives 24 here as well. The engine (analytics-engine
`v0.12.0`, `insights/config.py`) accepts only a whole number of 1 or more:

| Value in `.env` | Used |
|---|---|
| unset, empty, or `24` | 24 |
| `6`, `12`, any whole number of 1 or more | that many hours |
| `0`, or a negative number | 24 |
| text (`daily`), a decimal (`6.0`), or anything else that is not a whole number | 24 |

Unlike `INSIGHTS_SCHEDULE_START`, a bad value is not refused: the engine falls back to 24 without a
warning, so a typo quietly gives a daily cycle. Check the value with `Scheduler started` in the `insights`
log, where `interval_hours` shows what was used.

The interval and the start time combine as follows:

- **`INSIGHTS_SCHEDULE_START` unset:** the first cycle runs about 30 seconds after startup, and runs only the
  computations with no successful run in the last interval. Later cycles follow every interval and keep the
  time of day of that first start.
- **`INSIGHTS_SCHEDULE_START` set** (`HH` or `HH:MM`, UTC): cycles start at that time of day, then every
  `INSIGHTS_SCHEDULE_HOURS` after it, counted from midnight UTC on 1970-01-01. An interval that divides 24
  (`1`, `2`, `3`, `4`, `6`, `8`, `12`, `24`) gives the same clock times every day: with `6` and a start of
  `03:00`, cycles run at 03:00, 09:00, 15:00 and 21:00. A whole number of days (`48`, `72`) keeps the clock
  time too, every second or third day. Any other interval that does not divide 24, such as `5`, `7` or `36`,
  moves the clock time from one cycle to the next. A restart runs nothing until the next scheduled start, and a cycle that
  overruns its interval waits for the next scheduled start rather than starting off-schedule.

### Embeddings job

The one-shot `embeddings` service (Compose profile `jobs`) runs the analytics-engine image's
`analytics-engine-embeddings` entry point for the monthly FastRP recompute. Run it with
`just embeddings-run`; see [Maintenance](maintenance.md#monthly-embedding-refresh).

```bash
# Required — no default; they change every month
SOURCE_DUMP_ID=discogs-2026-09                 # the dump this run embeds
SOURCE_DUMP_DATE=2026-09-01                    # that dump's release date, YYYY-MM-DD

# The pipeline's own least-privilege login (a member of database-schema's
# NOLOGIN embedding_pipeline role), never POSTGRES_USERNAME
EMBEDDING_PIPELINE_POSTGRES_USERNAME=embedding_pipeline  # Compose default
EMBEDDING_PIPELINE_POSTGRES_PASSWORD=groovemap           # Compose default; a file secret in production

# Optional
ENABLE_SIMILAR_ARTISTS=false                   # exactly true or false; true also precomputes similar artists
```

Provision the login once per stack with `just embeddings-provision-login`.

### Similar-artists job

The one-shot `similar-artists` service (Compose profile `jobs`) runs `analytics-engine-similar-artists`
in bounded windows until the exact similar-artist lists are published. Run one window with
`just similar-artists-run`; see [Maintenance](maintenance.md#nightly-similar-artists-job). It uses the
`EMBEDDING_PIPELINE_POSTGRES_*` login above, and its spool is the volume `similar_artists_spool`
(explicit name `groovemap_similar_artists_spool`).

```bash
# Optional
SIMILAR_ARTISTS_MAX_RUNTIME=19800              # seconds of one window; keep it below the scheduler's timeout
SIMILAR_ARTISTS_THREADS=8                      # kernel threads; does not change the lists
```

### Brainzgraphinator

```bash
# Required
NEO4J_HOST="localhost"
NEO4J_USERNAME="neo4j"
NEO4J_PASSWORD="groovemap"

# RabbitMQ
RABBITMQ_HOST=rabbitmq           # default: rabbitmq
RABBITMQ_USERNAME=groovemap # default: groovemap
RABBITMQ_PASSWORD=groovemap # default: groovemap

# Optional - Consumer Management
CONSUMER_CANCEL_DELAY=300
QUEUE_CHECK_INTERVAL=3600

# Optional - Batch Processing (enabled by default)
NEO4J_BATCH_MODE=true
NEO4J_BATCH_SIZE=500
NEO4J_BATCH_FLUSH_INTERVAL=2.0

# Optional - Startup
STARTUP_DELAY=20                 # Seconds to wait before starting (code default: 5, docker-compose: 20)

# Optional - Withdrawal sweep (musicbrainz-graph-enricher v0.8.0 and later)
MB_WITHDRAWAL=true               # true | log-only | false (default: true)
MB_WITHDRAWAL_MAX_SHARE=0.05     # refuse a sweep that would withdraw more than this share (default: 0.05)
MB_WITHDRAWAL_SHARE_FLOOR=100    # ... and more than this many records (default: 100)

# Optional - Logging
LOG_LEVEL=INFO
```

Internal health port: 8001 (`HEALTH_PORT`). It is not published to the host; use
`docker compose ps` for status.

**Notes**: Brainzgraphinator enriches existing Neo4j nodes with MusicBrainz metadata (properties, relationships, cross-references). It skips entities without Discogs matches. Consumes from the `groovemap-musicbrainz-{artists,labels,release-groups,releases}` exchanges (prefix set by `MUSICBRAINZ_EXCHANGE_PREFIX`).

#### `MB_WITHDRAWAL`, `MB_WITHDRAWAL_MAX_SHARE` and `MB_WITHDRAWAL_SHARE_FLOOR`

At the end of a MusicBrainz dump (`extraction_complete`) the service withdraws the MusicBrainz data the dump no longer asserts, but
only for a dump it applied in full. Compose passes the three settings through as `${NAME:-default}`, so **unset or empty gives the
image's default** (`true`, `0.05`, `100`); an empty value never reaches the image, which would stop at startup with exit status 2.

| Setting | Values | Default | Effect |
|---|---|---|---|
| `MB_WITHDRAWAL` | `true`, `log-only`, `false` | `true` | `true` sweeps. `log-only` runs every check and logs, at error level, the refusal the sweep would make with its counts, or, at warning level, what it would withdraw, and changes nothing (that dump is not swept either, so stale data stays one dump longer). `false` skips the sweep. |
| `MB_WITHDRAWAL_MAX_SHARE` | a share from `0` to `1` | `0.05` | A sweep that would withdraw more than this share of a stream's nodes holding MusicBrainz data, or of its MusicBrainz artist relationships, and more than the floor, is refused. `1` turns the check off. |
| `MB_WITHDRAWAL_SHARE_FLOOR` | a whole number of `0` or more | `100` | A sweep that withdraws at most this many nodes and this many relationships is never refused for its share, so a small graph can still lose a few entries. |

Any other value stops the service at startup (exit status 2, one log line per setting), and with `restart: on-failure` it loops until the
value is fixed. A refused sweep is not a failure: the service reports `unhealthy` with the stream under `withdrawal_blocked` and keeps
consuming. What that means, and what ends it, is in
[Reading `withdrawal_blocked`](maintenance.md#reading-withdrawal_blocked).

### Brainztableinator

```bash
# Required
POSTGRES_HOST="localhost"
POSTGRES_USERNAME="groovemap"
POSTGRES_PASSWORD="groovemap"
POSTGRES_DATABASE="groovemap"

# RabbitMQ
RABBITMQ_HOST=rabbitmq           # default: rabbitmq
RABBITMQ_USERNAME=groovemap # default: groovemap
RABBITMQ_PASSWORD=groovemap # default: groovemap

# Optional - Consumer Management
CONSUMER_CANCEL_DELAY=300
QUEUE_CHECK_INTERVAL=3600

# Optional - PostgreSQL pool sizing (also bounds RabbitMQ prefetch — see notes below)
POSTGRES_POOL_MIN_SIZE=2         # code default: 2
POSTGRES_POOL_MAX_SIZE=12        # code default: 12

# Optional - Startup
STARTUP_DELAY=25                 # Seconds to wait before starting (code default: 5, docker-compose: 25)

# Optional - Logging
LOG_LEVEL=INFO
```

Internal health port: 8002 (`HEALTH_PORT`). It is not published to the host; use
`docker compose ps` for status.

**Notes**: Brainztableinator stores all MusicBrainz data in the `musicbrainz` PostgreSQL schema — including entities without Discogs matches — with relationships and external links. Consumes from the `groovemap-musicbrainz-{artists,labels,release-groups,releases}` exchanges (prefix set by `MUSICBRAINZ_EXCHANGE_PREFIX`). Unlike Graphinator/Tableinator/Brainzgraphinator, it does **not** batch writes — it commits one PostgreSQL transaction per message and instead sets RabbitMQ prefetch (channel-global QoS) equal to its connection-pool maximum, so in-flight message handlers never exceed pool capacity.

### MCP Server

```bash
API_BASE_URL="http://api:8004"   # Base URL for the GrooveMap API (default: http://localhost:8004)

# Optional — Catalog API app token (see the release note below)
GROOVEMAP_CATALOG_APP_TOKEN="<app-token>"
# Optional — offers the consent and outcome tools (see the release note below)
GROOVEMAP_MCP_ENABLE_DELEGATED_TOOLS=on
```

**Delegated tools, from the mcp-server release after v0.4.0** (through v0.4.0 the token alone turned
the delegated tools on): `GROOVEMAP_CATALOG_APP_TOKEN` signs `nlq_query` only. The consent and outcome
tools (`get_consent`, `set_consent`, `record_recommendation_outcome`) also need `GROOVEMAP_MCP_ENABLE_DELEGATED_TOOLS=on`; without it the server does not list them at all, and with it on but no token the server refuses to start. `API_BASE_URL` may not carry a query
string, nor `user:password@` together with the token.

**Notes**: The MCP server is not part of this Compose stack. It has no direct database dependencies — all data is fetched via the API service over HTTP. It supports `stdio` (default when run directly, for local use with Claude Desktop/Cursor/Zed) and `streamable-http` (the image's default command, for hosted deployments) transports.

## Environment Templates

### Development example

The repository ships `.env.example`; it does not ship `.env.development`.
Start from the former so all eleven required image variables remain present.
The fragment below illustrates the variables a source-owned process reads when
it runs directly outside Compose. It is not a complete Compose input, and inside
the stack these values change only through a reviewed Compose override (see
[Configuration Methods](#configuration-methods)).

```bash
# RabbitMQ (built from components)
RABBITMQ_HOST=localhost
RABBITMQ_USERNAME=groovemap
RABBITMQ_PASSWORD=groovemap

# Neo4j
NEO4J_HOST=localhost
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=development

# PostgreSQL
POSTGRES_HOST=localhost
POSTGRES_USERNAME=postgres
POSTGRES_PASSWORD=development
POSTGRES_DATABASE=groovemap_dev

# Valkey
VALKEY_HOST=localhost

# JWT (API)
JWT_SECRET_KEY=dev-secret-key-not-for-production
JWT_EXPIRE_MINUTES=1440
DISCOGS_USER_AGENT="GrooveMap/1.0-dev +https://groovemap.music"

# Data
DISCOGS_ROOT=/tmp/discogs-data-dev
PERIODIC_CHECK_DAYS=1    # minimum; checks cannot be disabled

# Logging
LOG_LEVEL=DEBUG

# Consumer Management (aggressive for testing)
CONSUMER_CANCEL_DELAY=60
QUEUE_CHECK_INTERVAL=300
```

### Production Secrets

In production, all sensitive credentials are delivered as Docker Compose runtime secrets — never as plain environment variables. The `docker-compose.prod.yml` overlay wires everything up automatically.

**Step 1 — Bootstrap secrets** (run once; safe to re-run, skips existing files):

```bash
bash scripts/create-secrets.sh
```

This creates `secrets/` with these files (all `chmod 600`, directory `chmod 700`). Files that
already exist are kept and set to `600` too. While any file still holds a `secrets.example/`
placeholder (`your-...-here`), it stops with exit 3 and writes nothing: those values are public.
It does the same when a secret it generates exists but is empty, which only a failed earlier run
leaves behind: delete the file and re-run. Every random value comes from python3's `secrets`
module, so nothing beyond python3 is needed, and a generator that fails or prints nothing stops
the script (exit 1) without writing that file.

| File | Value or generation method |
| --- | --- |
| `resend_api_key.txt` | Optional Resend API key |
| `nlq_api_key.txt` | Optional NLQ provider API key; empty unless enabled |
| `encryption_master_key.txt` | URL-safe base64 of 32 random bytes |
| `jwt_secret_key.txt` | 64 random hex characters (32 bytes) |
| `neo4j_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `postgres_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `postgres_username.txt` | `groovemap` |
| `rabbitmq_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `rabbitmq_username.txt` | `groovemap` |
| `valkey_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `valkey_exporter_passwords.json` | Derived from `valkey_password.txt` by `scripts/create-secrets.sh` on every run (JSON map of Redis URI to password, for `valkey-exporter`) |
| `insights_internal_secret.txt` | 64 random hex characters (32 bytes); shared by API and insights |
| `discogs_trigger_token.txt` | 64 random hex characters; shared only by `extractor-discogs` (`TRIGGER_TOKEN_FILE`) and the API (`EXTRACTOR_DISCOGS_TRIGGER_TOKEN_FILE`). Gates the extractor's `POST /trigger`. An existing install gets it from `just deploy` (or `just secrets-bootstrap`); nothing is rotated |
| `musicbrainz_trigger_token.txt` | The same for `extractor-musicbrainz` and `EXTRACTOR_MUSICBRAINZ_TRIGGER_TOKEN_FILE`; a separate token, never the Discogs one |
| `grafana_admin_password.txt` | 36 random `[A-Za-z0-9]` characters; Grafana admin login |
| `grafana_viewer_token.txt` | Optional Grafana Viewer token for the console's alerts (`GRAFANA_VIEWER_TOKEN`); empty unless supplied |
| `embedding_pipeline_username.txt` | `embedding_pipeline` |
| `embedding_pipeline_password.txt` | 36 random `[A-Za-z0-9]` characters; grant the role with `just embeddings-provision-login` |

A host that does not use `just deploy` (one run by its own playbook) must run `just secrets-bootstrap` once
before its next `up`, so the two trigger token files exist: Compose stops on a missing secret file.

Generated passwords avoid `/` and `+`, which Neo4j rejected and which would need
percent-encoding in connection URLs.

See `secrets.example/` for reference placeholders and generation commands. It is a
reference only: never copy it into `secrets/`.

**Step 2 — Set the non-secret production interpolation inputs** in the target
environment's untracked `.env`, next to the image digests. The values are
non-secret, but this repository still forbids committing `.env` or rendered
environment configuration:

```bash
# Required by the production overlay: the public Explore origin used in email links
APP_BASE_URL=https://groovemap.example.com

# Browser-facing Grafana for the console's deep links (TRACES_URL follows it)
GRAFANA_URL=https://grafana.example.com

# Optional email sender (defaults shown)
RESEND_SENDER_EMAIL=noreply@groovemap.music
RESEND_SENDER_NAME=GrooveMap

# Optional Neo4j sizing (defaults shown)
NEO4J_HEAP_SIZE=8g
NEO4J_PAGECACHE_SIZE=16g
NEO4J_MEMORY_LIMIT=48G
NEO4J_TRANSACTION_MEMORY_MAX=8G

# Optional PostgreSQL memory, production overlay (defaults shown)
POSTGRES_SHARED_BUFFERS=6GB
POSTGRES_EFFECTIVE_CACHE_SIZE=18GB
POSTGRES_MAINTENANCE_WORK_MEM=1GB

# Optional hard cap on the SQL loader, memory and swap alike (unset: no limit)
# TABLEINATOR_MEMORY_LIMIT=30g

# Hard caps on the MusicBrainz loaders, memory and swap alike (default 1g each; 0: no limit)
# BRAINZTABLEINATOR_MEMORY_LIMIT=1g
# BRAINZGRAPHINATOR_MEMORY_LIMIT=1g
```

Hosts, data paths, log levels, and consumer timings are literal Compose values,
not interpolation inputs; change them only with a reviewed Compose override.

**Step 3 — after reviewing the render and obtaining operator approval, start
with the production overlay**:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

Credentials are mounted at `/run/secrets/<name>` inside each container and read automatically. See [Docker Security](docker-security.md) for the full secrets table and Neo4j entrypoint details.

## Security Best Practices

### Password Management

**Never commit credentials**:

```bash
# ❌ BAD — hardcoded password in any committed file
NEO4J_PASSWORD=supersecret

# ✅ GOOD — Docker Compose runtime secret (production)
# secrets/neo4j_password.txt contains the value, mounted at /run/secrets/neo4j_password
# docker-compose.prod.yml wires it up automatically via get_secret()
```

For production deployments, use `docker-compose.prod.yml` with `scripts/create-secrets.sh`. For other platforms:

- **Kubernetes**: Kubernetes Secrets or an external secrets operator
- **HashiCorp Vault**: Vault Agent Injector or the Vault CSI provider
- **AWS**: Secrets Manager with the AWS Secrets and Configuration Provider
- **Azure**: Azure Key Vault with the CSI Secrets Store driver

### Connection Encryption

Enable encryption for production:

```bash
# Neo4j with TLS (encrypted Bolt via NEO4J_TLS_ENABLED — see "Enabling TLS
# for Neo4j" above; for Aura, pass a full "neo4j+s://host" URI instead)
NEO4J_HOST=neo4j.example.com
NEO4J_TLS_ENABLED=true

# PostgreSQL hostname
POSTGRES_HOST=postgres.example.com
```

The shared Valkey client supports TLS, and it is on by default for an external Valkey
(`EXTERNAL_VALKEY_TLS`). Keep the bundled Valkey on the internal network; reach another host's
Valkey over TLS only.

### Access Control

Use least-privilege principles:

```bash
# ❌ BAD - using admin credentials
NEO4J_USERNAME=admin
POSTGRES_USERNAME=postgres

# ✅ GOOD - dedicated service accounts
NEO4J_USERNAME=groovemap_app
POSTGRES_USERNAME=groovemap_app
```

## Validation and Testing

### Health Checks

Verify all services are configured correctly:

```bash
docker compose ps
curl --fail http://localhost:8003/health  # Dashboard
curl --fail http://localhost:8005/health  # API health port
curl --fail http://localhost:8007/health  # Explore health port
```

Only those three application health probes are published (Grafana's
`/api/health` on port 3000 and VictoriaMetrics' `/health` on port 8428 are also
reachable in the base stack). Compose runs the remaining health
checks inside containers; some are HTTP, while databases and other
infrastructure use their native commands. Inspect the exact commands with
`docker compose config` rather than assuming every check returns the same JSON.

## Troubleshooting

### Common Configuration Issues

**Connection Refused Errors**:

- Check host and port are correct
- Verify service is running
- Check firewall rules
- Wait for service startup (databases can take 30-60s)

**Authentication Failures**:

- Verify username and password
- Check password special characters are properly escaped
- Ensure credentials match database configuration

**Cache Directory Errors**:

- Verify directory exists
- Check write permissions for the service user (`${UID}:${GID}` from `.env`)
- Ensure sufficient disk space

**Environment Variables Not Loading**:

- Check `.env` file is in correct location
- Verify no syntax errors in `.env`
- Recreate the affected containers after an approved change (a restart keeps
  the old environment); this repository never builds images
- Remember that `.env` only feeds `${NAME}` interpolation, not literal Compose values

See [Troubleshooting Guide](troubleshooting.md) for more solutions.

## Related Documentation

- [Quick Start Guide](quick-start.md) - Get started with default configuration
- [Docker Security](docker-security.md) - Runtime secrets, container hardening, and production setup
- [Architecture Overview](architecture.md) - Understand service dependencies
- [Database Resilience](database-resilience.md) - Connection patterns
- [Logging Guide](https://github.com/groovemap-music/catalog-api/blob/main/docs/logging-guide.md) - Logging configuration details
- [Performance Guide](performance-guide.md) - Performance tuning settings
