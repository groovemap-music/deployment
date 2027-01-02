# Run GrooveMap in your homelab

GrooveMap is a self-hosted music knowledge graph. It loads the public Discogs and
MusicBrainz datasets (about 34 million Discogs records alone) into PostgreSQL and Neo4j and
serves them through an explorer, an API and an operations console. This guide takes you from a
Docker host to a fully loaded instance. The quick path comes first, the technical detail after.

## Quick path

You need a Linux (or macOS) machine with Docker Engine and Docker Compose v2, git, python3 3.10
or newer (Debian 12 and Ubuntu 22.04 ship it), at least 16 GB of memory for Docker (an untested floor: no host that small has loaded the data; 32 GB recommended) and about 310 GB of free disk (450 GB recommended with MusicBrainz). See
[Hardware and sizing](#hardware-and-sizing) for the numbers.

```bash
git clone https://github.com/groovemap-music/deployment.git
cd deployment
bash scripts/deploy.sh
```

The script checks the host, writes `.env` and `secrets/`, sizes Neo4j and PostgreSQL for your memory,
starts GrooveMap, waits for the Discogs import, then starts MusicBrainz. It prints your URLs and
offers to create the first admin account. Expect the first load to take about a day and a half
in all: on the measured host Discogs took about 22 hours and MusicBrainz about 10 hours
([timings](#hardware-and-sizing); the [dataset scale table in the architecture guide](architecture.md) has the Discogs detail). Ctrl-C, a closed terminal or a reboot loses
nothing: the import keeps running in Docker, and running `bash scripts/deploy.sh` again resumes. Use
`tmux` or `screen` anyway so you can watch it. If you use [mise](https://mise.jdx.dev/) and
[just](https://just.systems/), both optional, `just deploy` runs the same script.

Before you start, read these two notes:

- Putting a reverse proxy with HTTPS in front is required to sign in to the operations console.
  See [Known limitations](#known-limitations).
- Already running GrooveMap? See [Upgrading an existing deployment](#upgrading-an-existing-deployment).

### Let an agent do it

If you use an AI coding agent on the Docker host, the `groovemap-homelab` skill reads your
host first (reverse proxy, storage, ports, stack manager), proposes a plan, writes only
`docker-compose.override.yml` and `.env` values, and leaves the digests, secrets and staged
first load to the repository's recipes. In Claude Code:

```text
/plugin marketplace add groovemap-music/deployment
/plugin install groovemap-homelab@groovemap
```

Then ask it to install GrooveMap on this host. Other agents that support the
[agentskills.io](https://agentskills.io) format can be pointed at `skills/groovemap-homelab` in
a checkout. The skill's [SKILL.md](../skills/groovemap-homelab/SKILL.md) states its rules and
workflow.

## Prerequisites

- Docker Engine with Docker Compose v2. Deploy stops if Compose is older than v2.
- git and python3 3.10 or newer. The deploy helpers use only the Python standard library, so
  the distro's `python3` is enough. `just` is an optional convenience: every operator recipe
  (`just deploy`, `env-init`, `discogs-import-status`, `embeddings-*`) also runs without `uv`, on
  `python3`. With `uv` installed they use it without building the project's developer
  environment (`--no-project`) and ask it for a Python 3.10 or newer (`--python ">=3.10"`): uv uses one
  already on the host and fetches one only when none is new enough. Set `DEPLOY_PYTHON` to pick another
  interpreter. Only maintainer recipes (`check`, `test`, `typecheck`, `audit`, `smoke-*`) need
  `uv`, and they stop with a message saying so. `discogs-import-status` exits 0 when the import is
  complete, 3 while it is still running (normal progress, not a failure: use `--wait` or run it
  again later) and 2 when it cannot tell; `just` passes these codes through unchanged.
- A host that meets [the sizing minimums](#hardware-and-sizing).
- Free host ports for the services you publish (see [Ports and bind addresses](#ports-and-bind-addresses)).
  Deploy refuses to start if a configured port is taken by something other than this stack.
- Network access to GitHub Container Registry (several GB of images) and, for the first load,
  to the Discogs and MusicBrainz dump hosts.

## Hardware and sizing

`just deploy` enforces these minimums and warns below the recommended sizes. `--force` goes
ahead anyway; it also skips the memory minimum, so a relocated data volume does not need it. The values come from `scripts/deploy_helpers.py`.

| Check | Minimum | Recommended |
| --- | --- | --- |
| Memory for Docker, production | 16 GB (untested) | 32 GB |
| Memory for Docker, `--dev` | 8 GB | 16 GB |
| Free disk, new install, summed over the disks the data volumes live on | 310 GB (Discogs only) | 450 GB (Discogs and MusicBrainz) |

On an existing deployment the disk check only warns below 20 GB free.

The disk figures below are measured, not estimated. They come from the first full load on
`lux`, the maintainers' own homelab server and GrooveMap's reference installation
(2026-11-06 and 07; host Intel Core Ultra 5 235HX, 14 cores, 125 GiB RAM, 1.7 TB NVMe root).
That load ran through the [catalog-reset runbook](catalog-reset.md) in
stages, not through a single `just deploy`, so the times below are the runbook's, and a plain
`just deploy` on a fresh host runs the same extractors and loaders with the same work.

| Data | Size on disk (after Discogs and MusicBrainz) |
| --- | --- |
| Discogs dump (`discogs_data`) | about 11.3 GB |
| MusicBrainz dump (`musicbrainz_data`) | 39.6 GB |
| PostgreSQL database `groovemap` (`postgres_data`) | 252 GB, of which the `musicbrainz` schema is 43 GB |
| Neo4j store (`neo4j_data`) | 59 GB, plus 2.1 GB of transaction logs |
| RabbitMQ (`rabbitmq_data`) | 248 MB |

That is about 373 GB with images and the small volumes. Free host disk went from 1,086 GB to
975 GB at its lowest during the MusicBrainz load, so that load needs about 111 GB of room
beyond what Discogs left. The minimum (310 GB) covers a Discogs-only install: PostgreSQL's 252 GB
less the 43 GB `musicbrainz` schema is 209 GB, rounded up to 220 GB, and Neo4j keeps its full
65 GB because the split between the two sources was not measured. The recommendation (450 GB)
is the measured total plus about 20% headroom for the next dump, table bloat and WAL.

| Phase (lux, same load) | Wall-clock |
| --- | --- |
| Discogs extraction and load, 34,886,446 records | about 20 h (2026-11-06 00:23:50 to 20:20 UTC) |
| Discogs derived refresh, after the load | 2 h 09 min |
| Post-import graph maintenance | about 25 min |
| MusicBrainz dump download (dump 20261104-001002) | about 3 h, after the `v0.4.1` xz fix (4.8 MB/s before it) |
| MusicBrainz processing | about 10 h 20 min (04:52 to 18:13 UTC on 2026-11-07, download included) |

MusicBrainz loaded 5,903,813 releases, 4,621,039 release groups, 3,032,660 artists and 355,197
labels.

Peak resident memory per service on that host (MusicBrainz: 164 samples, one every 5 minutes;
Discogs: `tableinator`):

| Service | Peak |
| --- | --- |
| `neo4j` | 57.7 GiB (the host sets a 60 GiB limit: 8 GB heap and 48 GB page cache) |
| `extractor-musicbrainz` | 2,720 MiB |
| `tableinator` | 702.7 MiB (with the leak fix, 0 restarts) |
| `brainztableinator` | 160 MiB |
| `brainzgraphinator` | 136 MiB |

The memory minimums (16 GB, 32 GB recommended) were **not** measured: lux runs Neo4j with
a hand-sized budget far above what `just deploy` writes for a small host, its PostgreSQL is a
separate server, and no smaller host was loaded. The services other than Neo4j and PostgreSQL
peak at about 3.6 GiB together, so the Neo4j and PostgreSQL budgets are what a smaller host has
to size. How a host near the minimum behaves (the 59 GB Neo4j store will not fit its page cache)
was not measured.

Both databases are sized from the memory Docker reports. Neo4j gets half of it for heap plus
page cache, up to 24 GB; PostgreSQL gets an eighth for shared buffers, up to 6 GB, and a
maintenance allowance that grows to 1 GB at 64 GB. The tables and rules are in
[Neo4j sizing](configuration.md#neo4j-sizing-written-by-just-deploy) and
[PostgreSQL sizing](configuration.md#postgresql-sizing-written-by-just-deploy). `just deploy`
writes these values to `.env` only where you have not set them, so you can edit them afterwards.
On paper the stack then fits each size:

| Memory | Neo4j heap + page cache | PostgreSQL shared buffers + maintenance | Other services (measured peak) | OS | Left |
| --- | --- | --- | --- | --- | --- |
| 16 GB | 8 GB | 2.25 GB | 4 GB | 1 GB | 0.75 GB |
| 32 GB | 16 GB | 4.5 GB | 4 GB | 1 GB | 6.5 GB |
| 64 GB | 24 GB | 7 GB | 4 GB | 1 GB | 28 GB |

What is left covers Neo4j's own overhead beyond heap and page cache, PostgreSQL's per-query
`work_mem` and the OS page cache. At 16 GB that is thin, and it is arithmetic, not a
measured load; 32 GB is the recommendation for that reason.

The disk check runs after `.env` and the override are in place and follows each data volume
to the disk it lives on, including bind mounts and `driver_opts: {o: bind, device: ...}`
volumes from `docker-compose.override.yml` (see [Data on a large disk](#data-on-a-large-disk)).
Volumes that share a filesystem share its free space, so each disk needs the sum of its
volumes' shares of the sizes above. The per-volume shares are in
[configuration](configuration.md#disk-check-per-volume-shares). An engine that runs in a VM
(Docker Desktop, Colima, OrbStack; every engine on macOS) keeps its data on the VM's disk, which
deploy measures with `df` in a throwaway container from an image already on the engine (it pulls
nothing). If no image can do that, deploy stops and names the sizes: check the VM's disk size
(Docker Desktop: Settings > Resources), then add `--force`. A remote `DOCKER_HOST` and network
filesystems cannot be measured from the host; deploy warns with the sizes instead, and you check
those yourself.

### Architecture support

GrooveMap's own images are multi-arch (`linux/amd64` and `linux/arm64`), so an arm64 host runs the
whole stack natively, with no emulation and no question from deploy. Deploy stops on any other
architecture.

## What `just deploy` does

The step-by-step flags and exit codes are in the [quick start](quick-start.md#the-short-way-bash-scriptsdeploysh).
In order, it:

1. Runs the host checks above, stopping with exit code 3 before changing anything if a
   minimum is not met.
2. Creates `.env` from `.env.example` with the reviewed image digests (`just env-init`) unless
   one exists, and creates any missing files under `secrets/` (`just secrets-bootstrap`),
   never replacing existing ones. A `.env` you wrote yourself with no image digests in it (just
   a `*_HOST_PORT` the host checks asked you to move, say) is completed the same way, keeping
   every line you wrote. A `.env` that pins only some of the images is an older one: deploy stops
   with exit code 3 and asks you to run `just env-init`, which moves every pin to the reviewed digests.
3. Sizes Neo4j and PostgreSQL for the machine, sets `SIMILAR_ARTISTS_THREADS` to its core count (at most 8), and fills
   `APP_BASE_URL` with a LAN default if it is unset. Link previews follow `APP_BASE_URL` too.
4. If `docker-compose.override.yml` exists, runs the [override check](#the-override-and-its-safety-check).
5. Starts the production stack (`-f docker-compose.yml -f docker-compose.prod.yml`, plus the
   override last) without the `musicbrainz` profile, and waits for the Discogs import with
   `just discogs-import-status`.
6. Sets `COMPOSE_PROFILES=musicbrainz` in `.env`, starts MusicBrainz, prints the endpoints and
   offers to create the first admin account.

`just deploy --no-wait` stops after step 5 starts, and `just deploy --dev` uses the base
development stack instead (fixed public credentials; not for a host others can reach). To
watch the import on its own: `just discogs-import-status --prod` (exit 0 complete, 3 in
progress, 2 cannot determine), or add `--wait` to poll.

## The first load: Discogs before MusicBrainz

The Discogs import must finish before MusicBrainz starts. MusicBrainz entities attach to the
Discogs id that already exists for the same thing; if MusicBrainz loads first or at the same
time, they mint separate ids instead, and no later reload heals the split. A measurement on the
predecessor system found about 3.66 million entities that would be affected
([maintenance](maintenance.md#post-import-identity-maintenance)).

The order is enforced in two places. The three MusicBrainz services (`extractor-musicbrainz`,
`brainzgraphinator`, `brainztableinator`) sit behind the `musicbrainz` Compose profile, so a
plain `up` leaves them out. The gate, `just discogs-import-status`, reports the import complete
only when the loader's latch, Neo4j's completion marker and the eight Discogs queues all agree
for the newest dump version. `just deploy` runs both for you. Done by hand, run the gate
until it exits 0 and only then enable the profile.

`just deploy` treats a host as already running MusicBrainz only on evidence that MusicBrainz
itself produced: one of the three MusicBrainz containers (any state), a Compose volume that
only `musicbrainz`-profile services mount (computed from the rendered Compose config; none
exists today), the three legacy `*_logs` volumes of the old layout, or a `loader_extraction_latch` row with
`loader = 'musicbrainz'` while PostgreSQL runs. `musicbrainz_data` is not evidence: the API
mounts it read-only, so phase 1 creates it before MusicBrainz ever runs. If the render or the
query fails, `just deploy` does not guess; it goes through the Discogs gate.

### Later cycles

After the first load the order cannot be strictly enforced: MusicBrainz publishes twice weekly
and Discogs monthly, so new MusicBrainz links keep arriving ahead of their Discogs targets.
catalog-api re-attaches and projects by itself after each completed Discogs extraction
(`IDENTITY_AUTO_REATTACH_ENABLED` is `true` on the `api` service), so later cycles heal without
an operator. The manual `catalog-identity-reattach` and `catalog-identity-projection` commands
remain for a dry run, a forced re-run, or a stack that sets the switch to `false`
([maintenance](maintenance.md#post-import-identity-maintenance)).

## After the first load: two jobs you run yourself

`just deploy` does not run these. Without them the similar-artist lists stay empty.

| Job | Command | Cost |
| --- | --- | --- |
| Embeddings (monthly, after a new dump) | `just embeddings-run` | About 16 GiB of memory at peak on the 9M-artist catalog (limit `EMBEDDINGS_MEMORY_LIMIT`, default 24g), so not on a 16 GB host; about 40 minutes on the measured host |
| Similar artists (nightly, in windows) | `just similar-artists-run` | Up to `SIMILAR_ARTISTS_THREADS` cores (deploy sets it to yours) and 16 GiB; about 34 hours of compute at 8 threads, spread over many windows |

Both read the database the import filled, so start them once the first load is done. The setup and the
index build for the embeddings are in [maintenance](maintenance.md#monthly-embedding-refresh), the windows in
[maintenance](maintenance.md#nightly-similar-artists-job). The index build's memory is set by hand for your host.

## Service map

About two dozen containers, all on one `groovemap` bridge network (`172.20.0.0/16`).

| Group | Services | Role |
| --- | --- | --- |
| Data stores | `postgres`, `neo4j`, `rabbitmq`, `valkey` | Relational store, graph, message broker, cache |
| Schema | `schema-init`, `rabbitmq-dlq-policy-init`, `data-volume-init` | One-shot initialisers for the schemas, broker policy and extractor data-volume ownership |
| Discogs path | `extractor-discogs`, `graphinator`, `tableinator` | Download the dump, load the graph and PostgreSQL |
| MusicBrainz path | `extractor-musicbrainz`, `brainzgraphinator`, `brainztableinator` | Same for MusicBrainz; profile `musicbrainz` |
| Applications | `api`, `explore`, `dashboard`, `insights` | Catalog API, graph explorer (the app), operations console, insights |
| Observability | `grafana`, `victoria-metrics`, `victoria-traces`, `otel-collector`, `postgres-exporter`, `valkey-exporter`, `cadvisor`, `node-exporter` | Metrics, traces, dashboards |
| Jobs | `embeddings` | Monthly embedding refresh; profile `jobs`, run on demand |

The [architecture guide](architecture.md) has the data flow.

## Compose files

| File | Purpose |
| --- | --- |
| `docker-compose.yml` | The base stack with local development credentials. Never deploy it alone as production |
| `docker-compose.prod.yml` | Production overlay: Docker file secrets, hardening, Neo4j and PostgreSQL sizing, loopback binding for unauthenticated backends, Grafana without anonymous access |
| `docker-compose.override.yml` | Yours, untracked, optional: host-specific settings. `.gitignore` already lists it |
| `docker-compose.external-postgres.yml`, `docker-compose.external-valkey.yml` | Added by `just deploy` and the gate when `.env` selects an existing PostgreSQL or Valkey ([Existing PostgreSQL and Valkey](#existing-postgresql-and-valkey)); never apply them by hand otherwise |
| `docker-compose.shared-monitoring.yml` | Added by `just deploy` and the gate when `.env` sets `GROOVEMAP_MONITORING=shared` ([Shared monitoring](#shared-monitoring)); never apply it by hand otherwise |

Production is always `-f docker-compose.yml -f docker-compose.prod.yml`, then any
external-store overlay `.env` selects, then the shared-monitoring overlay, and
`-f docker-compose.override.yml` last when you have one. Compose reads the override by itself only when no `-f` is given, so name it explicitly.

### Profiles

| Profile | Services | When |
| --- | --- | --- |
| `musicbrainz` | `extractor-musicbrainz`, `brainzgraphinator`, `brainztableinator` | After the Discogs import; `just deploy` sets `COMPOSE_PROFILES=musicbrainz` in `.env` |
| `jobs` | `embeddings` | Run on demand ([monthly embedding refresh](maintenance.md#monthly-embedding-refresh)) |
| `local-stores` | `postgres`, `postgres-exporter`, `valkey`, `valkey-exporter` | Never enabled. Only an external-store overlay puts a store and its exporter here, so that store is left out without removing the service; the base files never use it |

### The override and its safety check

Put proxy labels and networks, volume locations, restart policies, the `groovemap` network's
subnet and services of your own in `docker-compose.override.yml`; see
[Docker Compose Override](configuration.md#4-docker-compose-override). Before starting
anything, `just deploy` renders the stack with and without the override and stops with exit
code 3 if the override changes what only `.env` or deploy may change: `image`, `build`,
`platform`, `container_name` or `profiles` on a stack service, or `ports` or `network_mode` of
PostgreSQL, Neo4j, RabbitMQ, Valkey, VictoriaMetrics or VictoriaTraces.

## Ports and bind addresses

Every published host port is an `.env` variable, and so are the bind addresses. The full tables
are in [Host ports and bind addresses](configuration.md#host-ports-and-bind-addresses). The
ones you are likely to touch:

| Service | Default host port | Variable |
| --- | --- | --- |
| Operations console | 8003 | `DASHBOARD_HOST_PORT` |
| Catalog API (health) | 8004 (8005) | `API_HOST_PORT` (`API_HEALTH_HOST_PORT`) |
| Graph explorer (health) | 8006 (8007) | `EXPLORE_HOST_PORT` (`EXPLORE_HEALTH_HOST_PORT`) |
| Grafana | 3000 | `GRAFANA_HOST_PORT` |
| PostgreSQL | 5433 | `POSTGRES_HOST_PORT` |
| Neo4j HTTP, Bolt | 7474, 7687 | `NEO4J_HTTP_HOST_PORT`, `NEO4J_BOLT_HOST_PORT` |
| RabbitMQ AMQP, management | 5672, 15672 | `RABBITMQ_AMQP_HOST_PORT`, `RABBITMQ_MANAGEMENT_HOST_PORT` |

`WEB_BIND_ADDRESS` covers the API, the console and the explorer. In production, the two health ports (8005, 8007) follow `INTERNAL_BIND_ADDRESS` and Grafana follows its own `GRAFANA_BIND_ADDRESS`; all listen on `127.0.0.1` unless you set them. Reach Grafana through your proxy or an SSH tunnel, or set `GRAFANA_BIND_ADDRESS` to a trusted address (that publishes Grafana alone, not the other loopback-only ports). The console (8003) stays on `WEB_BIND_ADDRESS` because it must be reachable by whatever puts HTTPS in front of it: it only signs in over HTTPS, so its raw port helps nobody on its own; bind it with `WEB_BIND_ADDRESS=127.0.0.1` when the proxy runs on this host. `DATA_BIND_ADDRESS`
covers PostgreSQL, Neo4j and RabbitMQ (and Valkey and the Victoria backends in the base file).
The API, console and explorer default to all interfaces over plain HTTP. The production stack publishes PostgreSQL, Neo4j and
RabbitMQ on `127.0.0.1` only: from another machine, use an SSH tunnel
(`ssh -L 7474:127.0.0.1:7474 -L 7687:127.0.0.1:7687 <host>`) or set `DATA_BIND_ADDRESS` to a
trusted address. Docker-published ports bypass host firewalls such as ufw, and these stores have
no TLS. Set `WEB_BIND_ADDRESS=127.0.0.1` when a reverse proxy on the same host fronts the web
services. If you move a port that a
browser or link uses, update `APP_BASE_URL`, `GRAFANA_URL` and `TRACES_URL`.

## Reverse proxy and `APP_BASE_URL`

`APP_BASE_URL` is the public origin of the explorer as users reach it, for example
`https://groovemap.example.com`. Password-reset emails link to it, and the production overlay
requires it. Behind a proxy it is the proxied `https://` URL. The explorer is the user-facing
app; the operations console is for admins (prefer LAN or VPN access); Grafana is optional.

The skill's
[reverse-proxy recipes](../skills/groovemap-homelab/references/reverse-proxy.md) cover
Traefik, Caddy, nginx, Nginx Proxy Manager, Cloudflare Tunnel and Tailscale, with override
examples in `skills/groovemap-homelab/assets/`. The proxy in front of the console has to meet
the requirements in
[Console session cookie and HTTPS](configuration.md#console-session-cookie-and-https).

## Data on a large disk

Volumes live under Docker's data root by default. To put the large ones elsewhere, redefine
them in `docker-compose.override.yml`; the skill's
[storage notes](../skills/groovemap-homelab/references/storage.md) and
`assets/override-storage.yml` show how. The big three are `postgres_data` (209 GB with
Discogs, 252 GB with MusicBrainz), `neo4j_data` (59 GB plus 2.1 GB of logs) and `discogs_data` (about 11.3 GB). The other volumes
are logs and the observability stores. Set `COMPOSE_PROJECT_NAME` in `.env` on a fresh
install so volume names do not depend on the checkout directory, and never change it or rename
the directory on an existing deployment: the stack would come up on new, empty volumes.

## Upgrading an existing deployment

> **If you already run GrooveMap, read this after pulling this change.** MusicBrainz now sits
> behind the `musicbrainz` Compose profile. Add `COMPOSE_PROFILES=musicbrainz` to `.env`, or
> run `just deploy`, which detects an existing MusicBrainz deployment (see
> [how it decides](#the-first-load-discogs-before-musicbrainz)) and sets it for you. Otherwise a plain `docker compose up -d` no longer manages the MusicBrainz services.

> **PostgreSQL, Neo4j and RabbitMQ are now loopback-only in production.** They used to be
> published on every interface. If another machine connects to them (a database client, a backup
> job, a Bolt connection from your laptop), set `DATA_BIND_ADDRESS` in `.env` to the address it
> connects to, such as this host's LAN IP, before you redeploy, or use an SSH tunnel. The stack's
> own services use the Docker network and need no change.

> **The development stack (`docker-compose.yml` alone) now has its own API signing secret and encryption key.** It used
> to sign logins with a value published in this repository and had no encryption key, so anyone who could reach the API
> could forge a login. `just deploy` (or `just app-secrets`) now writes `JWT_SECRET_KEY` and `ENCRYPTION_MASTER_KEY` to
> `.env` when they are missing or empty, and never replaces a usable value. Replacing the old published signing secret
> signs everyone out. This change ships together with the catalog-api release after v0.21.0, so upgrade in one step
> (`just env-init`, then `just deploy`): catalog-api v0.21.0 and earlier fail on a Discogs token stored in clear as soon as
> a key is set (`decrypt_oauth_token` raises), so an install that already linked Discogs must not get the key on the old
> API. The release after v0.21.0 encrypts the stored Discogs credentials the first time it starts with the key and
> keeps working with them; from then on they cannot be read without that key, so **back the key up with `.env`**.
> If you once added the placeholder `your-master-key-here` by hand, catalog-api v0.21.0 and earlier accepted it and may
> have stored data under it. The current API refuses such a value as a key (it must be URL-safe base64 of 32 bytes), but the values stored
> under it can still be read: that release derived its keys from the decoded value with no length check, and
> `scripts/migrate-encryption-key.sh` reads an old key the same way, so you can move them to a real key
> ([replacing the key](maintenance.md#replacing-the-key)). See [the encryption key](maintenance.md#the-encryption-key) before changing anything. A bad value exported in your shell, or an `ENCRYPTION_MASTER_KEY` that is set but is
> not a key, stops `just deploy` with a message naming the setting; it is never overwritten. Production
> (`docker-compose.prod.yml`) is unchanged: it reads both from `secrets/`.

To move to newly reviewed image digests, pull this repository, refresh `.env` and redeploy:

```bash
git pull
just env-init      # or: python3 scripts/env-init.py
just deploy        # or: bash scripts/deploy.sh
```

> **PostgreSQL 19.** The reviewed `POSTGRES_IMAGE` is now v19.0.5, and `just env-init` writes it.
> v19.0.5 ships pgvector 1.0.0 (v19.0.3 shipped 0.8.7), and updating the extension cannot be undone: back up, swap the
> image, run `ALTER EXTENSION vector UPDATE` in each database that has it, and check it reads 1.0.0. The steps are in
> [the promotion record](release-records.md#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded).
> An install whose bundled PostgreSQL holds 18 data needs
> [the PostgreSQL 18 to 19 upgrade](postgres-upgrade.md) in a maintenance window. Until then
> `just deploy` stops with exit 3 before starting anything; `just pg-upgrade rollback` puts the
> v18.6.1 image back. Don't run a bare `docker compose up` in that state: it has no such check, and
> it replaces the running PostgreSQL 18 container with one that cannot start.

With an existing `.env`, `just env-init` rewrites only the `*_IMAGE` lines to the reviewed
digests and appends any key the new `.env.example` has and your file lacks, under a comment.
Every other line stays byte for byte: `APP_BASE_URL`, the bind addresses, `*_HOST_PORT` remaps,
`COMPOSE_PROFILES` and the Neo4j and PostgreSQL sizing that `just deploy` wrote. It keeps the previous file as
`.env.<timestamp>.bak`, lists what it changed, and does nothing when `.env` is already current.
`just env-init --force` instead regenerates `.env` from the template; it warns which of your
values it drops, and the backup still has them.
`.env` is created private (mode 0600); a rewrite and its backup keep the mode the file already has.

### The 2026-12-26 release set

Every GrooveMap image moves in this set; the full list of breaking changes and how each is handled is in
[the promotion record](release-records.md#promotion-of-the-2026-12-26-release-set). Before you redeploy:

- **Copy any dump you want to keep.** The extractors now delete old dumps after a complete run: Discogs keeps
  the two newest complete versions (`DISCOGS_KEEP_VERSIONS`), MusicBrainz only the newest
  (`MUSICBRAINZ_KEEP_VERSIONS`: unset or blank means 1, and from `musicbrainz-ingestion` `v0.6.1` any other value that
  is not a whole number of 1 or more stops the extractor at startup). A deleted dump cannot be brought back.
- **Start the Discogs extractor only on `discogs-ingestion` `v0.6.1` or later.** Older releases can publish an older
  dump when one Discogs year page fails to load, and the loaders then overwrite newer rows with it and purge the rest. If
  you stopped `extractor-discogs`, leave it stopped until the new image is in place. `v0.6.1` keeps the newest version it
  started in `.discogs_high_water.json` in its data volume (never delete it) and publishes nothing for a version it has
  already finished, so a restart does not announce it again.
- **Admins with two-factor login need `operations-console` `v0.7.0`** when `catalog-api` is `v0.19.0` or later; the
  reviewed set has both, and `just check` refuses a set that does not. Keep the authenticator at hand: recovery codes
  are not accepted at the admin login.
- **Run `just secrets-bootstrap` after `git pull`.** It creates the two extractor trigger tokens
  (`secrets/discogs_trigger_token.txt`, `secrets/musicbrainz_trigger_token.txt`) and leaves every other secret
  alone. The extractors refuse `POST /trigger` without them, and the console's extraction buttons need them.
- **Stop the loaders and extractors first** if they are busy, so the schema update finds no open writes.
  `just deploy` runs `schema-init` before every other GrooveMap service.
- **Check these settings in `.env`** ([configuration](configuration.md#effective-compose-inputs)):
  `NLQ_MODEL` must not name the retired `claude-sonnet-4-20250514` (with NLQ on the API would not start; leave it
  unset); `REGISTRATION_ENABLED=true` only if strangers may sign up (it is closed otherwise); behind a reverse
  proxy, `EXPLORE_FORWARDED_ALLOW_IPS` and `EXPLORE_PUBLIC_URL`
  ([Explore behind a reverse proxy](configuration.md#explore-behind-a-reverse-proxy)), and
  `DASHBOARD_FORWARDED_ALLOW_IPS` for the console
  ([Console behind a reverse proxy](configuration.md#console-behind-a-reverse-proxy)); and
  `INSIGHTS_SCHEDULE_START` if you run the rarity computation.
- **Your proxy must keep the console's `Host` header unchanged**, or its live feed is refused
  ([the console's proxy requirements](configuration.md#console-session-cookie-and-https)).
- **With `RELOAD_MODE=seen`,** switch it to `shadow` for one full MusicBrainz reload after the upgrade and check
  the shadow lines before you go back to `seen` ([Loader seen-list modes](configuration.md#loader-seen-list-modes)).
- **A rollback to the previous images** brings back neither deleted dumps nor the old password hashes: anyone
  who signed in on the new API needs a password reset on the old one. Roll back only to a commit that pins the
  same Neo4j, RabbitMQ and Valkey images you are running: `git diff <that commit> HEAD -- docker-compose.yml`
  must show no changed `image:` line. Neo4j does not support downgrades
  ([Upgrade and Migration Guide](https://neo4j.com/docs/upgrade-migration-guide/current/)), so a commit that pins
  an older Neo4j needs a Neo4j backup taken before the upgrade, restored.
- **Leave a setting you don't use out of `.env`, never blank.** An empty `NLQ_MODEL=` line stops the API when
  NLQ is on ([Unset, never blank](configuration.md#effective-compose-inputs)).

### Grafana now runs as your user

The production overlay runs Grafana as `${UID:-1000}:${GID:-1000}`, the owner of the 0600 files
in `secrets/`. The image's own user is UID 472, which cannot read them. A `grafana_data` volume
created before this change holds files owned by 472, and Grafana as your user cannot write
them: it exits with `permission denied` on `/var/lib/grafana/grafana.db`. A fresh volume needs
nothing.

To tell, with the stack's project name (the `.env` `COMPOSE_PROJECT_NAME`, else the checkout
directory name) in `<project>`:

```bash
docker run --rm --entrypoint ls -v <project>_grafana_data:/v grafana/grafana:13.2.4@sha256:dbbc38ea21103cefb50396340cd88afec779c7e070b0a7bf5a75b4ce46651d3f -ln /v
```

Owner `472` on `grafana.db` means the volume predates this change. Re-own it in place; this
changes ownership only and keeps every file:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml stop grafana
docker run --rm --user root --entrypoint chown -v <project>_grafana_data:/v \
  grafana/grafana:13.2.4@sha256:dbbc38ea21103cefb50396340cd88afec779c7e070b0a7bf5a75b4ce46651d3f \
  -R "$(id -u):$(id -g)" /v
just deploy
```

Run it against the `grafana_data` volume only. If the listing shows the volume is empty, it
holds nothing and `docker volume rm` of that one volume is also safe; never remove a volume
that has data. Dashboards are provisioned from `config/grafana/`, but users, preferences and
API tokens live in `grafana.db`.
### `/logs` is now a tmpfs (any host UID works)

The services run as `${UID}:${GID}`, but the named `*_logs` volumes that used to back `/logs`
initialised with the image user's ownership (UID 1000). Under any other host UID the consumers
crash-looped on `Permission denied: /logs/<service>.log`. Each service that writes `/logs` now
gets a size-capped tmpfs there, owned by `${UID}:${GID}` (Neo4j: its own `7474`), so no
`chown` of a volume is needed.

The extractor data volumes had the same defect: the extractor images create `/discogs-data` and
`/musicbrainz-data` owned by 1000:1000, which a fresh named volume inherits, so a non-1000 UID could
not write them. The one-shot `data-volume-init` now re-owns both volumes to `${UID}:${GID}` before
the extractors start, and the extractors mount them `nocopy` so Docker cannot re-apply the image's
ownership. It only changes the owner of mismatched entries (never deleting or `chmod`ing anything).

- On an existing UID 1000 install it is a no-op, except possibly re-owning a root-owned, empty
  `musicbrainz_data` root that phase 1 created before MusicBrainz ever ran.
- Recreating the extractors (they pick up the `nocopy` mount and the new dependency) belongs in the
  maintenance window; nothing else restarts.
- No `chown` of the data volumes (or of bind-backed directories for them) is needed.

- Logs are ephemeral inside containers. Read them with `docker compose logs <service>`
  (json-file driver, 10 MB x 3 per service) or through the telemetry stack.
- The old volumes (`neo4j_logs`, `api_logs`, `graphinator_logs`, ... twelve in all, prefixed
  with the Compose project name) are no longer mounted. `just deploy` never deletes volumes, so
  they stay on disk. Once you no longer need their old log files you may remove them yourself
  (`docker volume ls --filter name=_logs`, then `docker volume rm`), only after reviewing the list.
- `just deploy` still counts the three old MusicBrainz log volumes as evidence that MusicBrainz
  ran here. If you remove them, the MusicBrainz containers or the `loader_extraction_latch` row
  remain as evidence.
### The RabbitMQ container is recreated (the unread default queue type is gone)

`docker-compose.yml` no longer sets `RABBITMQ_DEFAULT_QUEUE_TYPE: quorum` on `rabbitmq`. RabbitMQ never
read it: the default queue type is `default_queue_type` in `rabbitmq.conf` or a per-vhost setting, and a
queue declared without `x-queue-type` came up classic (checked on RabbitMQ 4.4.0). Nothing changes for
GrooveMap's queues, because every consumer declares its own type: quorum for work queues, classic for
dead-letter queues.

Changing the service's environment makes the next `just deploy` **recreate the RabbitMQ container**, so
the consumers and extractors reconnect. No action is needed. The queues and their messages stay on the
`rabbitmq_data` volume: on a throwaway volume, a quorum queue with a published message was read back
after the container was recreated without the variable.

## Existing PostgreSQL and Valkey

The agent skill discovers existing PostgreSQL, PgBouncer, Valkey and Redis instances read-only
(versions, networks, connections, memory, eviction policy, persistence, PgBouncer pool mode),
never displays credentials and never modifies them. When PostgreSQL and Valkey both exist, it
asks: "This homelab already has PostgreSQL and Valkey. Would you prefer GrooveMap to reuse
compatible existing services, or run dedicated instances?" It recommends dedicated instances;
discovery alone never authorizes reusing anything.

GrooveMap supports an existing PostgreSQL, an existing Valkey, or both, through an
**external-stores mode**. The Discogs-before-MusicBrainz gate stays
authoritative in it: the gate and deploy's probes read the external database the loaders write
to, an external store that cannot be reached or is wrong gives "cannot determine" or a refusal,
and neither ever enables MusicBrainz.

**Status: supported.** The reviewed release set meets the capability floors. `just deploy`
refuses each external store (exit 3, nothing changed) unless `.env` pins images that support it,
recorded as `EXTERNAL_STORE_FLOORS` beside `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py`:

| Store | Needs | Upstream work | Floor |
| --- | --- | --- | --- |
| PostgreSQL | database-schema with `POSTGRES_PREPROVISIONED` (verify the database, role and `pg_trgm` instead of creating them) | `gm-database-schema-2aty` | database-schema 0.6.0 |
| Valkey | catalog-api and analytics-engine that apply `VALKEY_KEY_PREFIX` to every key and speak TLS (`VALKEY_TLS`) | `gm-python-libraries-3sm` and its TLS settings, `gm-catalog-api-rchs`, `gm-analytics-engine-bah5`, `gm-catalog-api-vd7n`, `gm-analytics-engine-m0sz` | catalog-api 0.6.0 and analytics-engine 0.5.0 |

Your `.env` must run exactly the reviewed digests (`just env-init`), or `just deploy` still
refuses. A later release that raises a floor is recorded in `EXTERNAL_STORE_FLOORS` the same way.

### What GrooveMap needs from each server

PostgreSQL:

- **PostgreSQL 18 or newer** (the schema uses `uuidv7()`).
- **pgvector on the server**: run `ghcr.io/groovemap-music/postgres`, built from
  [groovemap-music/postgres](https://github.com/groovemap-music/postgres), or an equivalent
  PostgreSQL 18 or newer with pgvector. The image the dedicated stack runs is v19.0.5 (the official
  `postgres:19-alpine` plus pgvector); a PostgreSQL 18 data directory cannot start on it, so a
  server on PostgreSQL 18 runs the v18.6.1 release (`postgres:18-alpine` plus pgvector) until its
  administrator upgrades it. Keep the libc your data directory was initialised with: both releases
  are Alpine (musl), so a server already on `postgres:18-alpine` switches to v18.6.1 by changing
  its image only, and its collation and text indexes stay as they are. Moving between musl and
  glibc (Debian `pgvector/pgvector`) reorders text and needs a full `REINDEX`.
- **`pg_stat_statements` preloaded with utility tracking off**:
  `shared_preload_libraries = 'pg_stat_statements'` (a restart) and
  `pg_stat_statements.track_utility = off` (a reload is enough). With utility tracking on,
  `ALTER ROLE ... PASSWORD` is stored with the password in plaintext.
- **A database and a role of GrooveMap's own**, created by an administrator: the role owns the
  database (or holds `CREATE` on it and on its `public` schema) and needs no `SUPERUSER`,
  `CREATEDB` or `CREATEROLE`. Never another application's database, `postgres` or a template.
- **`pg_trgm`, `vector` and `pg_stat_statements` created in that database by a superuser**.
  `vector` and `pg_stat_statements` are not trusted extensions, so GrooveMap's role cannot create
  them itself. Grant GrooveMap's role nothing more: every GrooveMap service connects as that one
  login, and a role sees the full text of its own statements in `pg_stat_statements`.
  `pg_read_all_stats` would also show it every other tenant's query text on a shared server.
  Without `vector`, schema init skips the artist-embedding schema; without
  `pg_stat_statements`, there is no query audit. Both skips are notices, so GrooveMap still runs.
  `store-check-postgres` notes a missing `vector` without refusing it, and does not check
  `pg_stat_statements`.
- **At least 60 usable connections** for GrooveMap, on top of other applications, and no role or
  database connection limit below that.
- **No transaction pooling.** A PgBouncer must pool by session: catalog-api holds a
  session-level advisory lock that transaction and statement pooling break silently.
- **TLS with a certificate GrooveMap can verify.** Every client connects with
  `EXTERNAL_POSTGRES_SSLMODE` (default `verify-full`: the certificate and the host name are
  checked against the CA in `secrets/postgres_ca.crt`).

Set the server first. `shared_preload_libraries` needs a restart; `track_utility` takes effect on
a reload (`ALTER SYSTEM SET pg_stat_statements.track_utility = off; SELECT pg_reload_conf();`):

```text
shared_preload_libraries = 'pg_stat_statements'
pg_stat_statements.track_utility = off
```

The provisioning SQL, run once as an administrator (replace the names and password):

```sql
CREATE ROLE groovemap LOGIN PASSWORD '<password>' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE DATABASE groovemap OWNER groovemap;
\c groovemap
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS vector;              -- superuser only
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;  -- superuser only
```

Set `track_utility` off before creating the role. Turning it off does not purge what is already
stored: a `CREATE ROLE` or `ALTER ROLE ... PASSWORD` run while it was on stays in
`pg_stat_statements`, password included. After turning it off, check as a superuser and remove
only those entries, then rotate the passwords they contain:

```sql
SELECT count(*) FROM pg_stat_statements WHERE query ~* '\m(password|encrypted)\M';
SELECT pg_stat_statements_reset(userid, dbid, queryid) FROM pg_stat_statements WHERE query ~* '\m(password|encrypted)\M';
```

Valkey:

- **Valkey 8.0 or newer** (or Redis 7.2 or newer); GrooveMap is tested with Valkey 9.1.
- **Authentication on.** GrooveMap authenticates with a password only (the `default` user).
- **`maxmemory-policy noeviction` and AOF persistence.** GrooveMap keeps security state that must
  never be evicted. Never change a shared instance for GrooveMap; if it does not match, run a
  dedicated one.
- **TLS with a certificate GrooveMap can verify** (`EXTERNAL_VALKEY_TLS`, default on), signed by
  the CA in `secrets/valkey_ca.crt`; the host name is checked too unless
  `EXTERNAL_VALKEY_TLS_VERIFY_HOSTNAME=false`. Client certificates are not wired yet.
- **A key prefix no other application uses** (`EXTERNAL_VALKEY_KEY_PREFIX`, such as
  `groovemap:`). Every GrooveMap key lives under it. A prefix, like a separate logical database,
  keeps cooperating applications apart; neither is a security boundary, since any client with
  the password can read any key and `FLUSHALL` is instance-wide.

### Procedure

1. Provision the database, role and extensions above, and check the Valkey settings. These are
   operator-run changes on services GrooveMap does not own.
2. Write the credentials yourself, before deploying: the role's name in
   `secrets/postgres_username.txt`, its password in `secrets/postgres_password.txt`, and the
   Valkey password in `secrets/valkey_password.txt` (mode 0600; seed them from SOPS or your
   secret store), plus the CA certificates in `secrets/postgres_ca.crt` and
   `secrets/valkey_ca.crt`. `just deploy` stops if one is missing, because `create-secrets.sh`
   would otherwise invent a value the server does not know.
3. Set the mode and the servers in `.env` (all variables in
   [configuration.md](configuration.md#external-postgresql-and-valkey)):

   ```bash
   GROOVEMAP_POSTGRES=external
   EXTERNAL_POSTGRES_HOST=db.lan          # host.docker.internal for a server on this Docker host
   EXTERNAL_POSTGRES_DATABASE=groovemap
   GROOVEMAP_VALKEY=external
   EXTERNAL_VALKEY_HOST=cache.lan
   EXTERNAL_VALKEY_KEY_PREFIX=groovemap:
   ```

   Each store is independent: either one can stay local.
4. Run `just deploy`. Before anything starts it checks the settings (TLS included), the
   capability floors, the secrets, and that this project has no `postgres_data` volume; then it
   writes `COMPOSE_FILE` to `.env` (below), adds the overlays and
   runs each store's read-only check, `store-check-postgres` and `store-check-valkey`, which
   verify the list above and say exactly what fails. Every later `docker compose up` runs the
   checks again first, and the services wait for them instead of the local stores' health.
   The staged first load then runs as usual, the gate reading the external database.

The servers must be reachable from containers on the `groovemap` network: a LAN address, or
`host.docker.internal` for a server on the Docker host itself (the overlays map it to the host
gateway). A server bound only to the host's `127.0.0.1` is not. For a server in another Compose
project, attach its network to the GrooveMap services and store checks in your override.

**Cleartext is refused off this machine.** A server that is not loopback or
`host.docker.internal` (this Docker host, which the overlays map to the host gateway) must be
reached over TLS: `EXTERNAL_POSTGRES_SSLMODE=disable`, `allow` or `prefer`, or
`EXTERNAL_VALKEY_TLS=false`, stops `just deploy`, and the store checks refuse it again on every
`docker compose up`. Anyone on the network path could read the password and every query, key and
value, and impersonate the server. To accept that on a network you trust, set
`EXTERNAL_POSTGRES_ALLOW_PLAINTEXT=true` or `EXTERNAL_VALKEY_ALLOW_PLAINTEXT=true`; every run then
says so with a `[warn]` line. A container name on a shared Docker network is not recognized as
this machine, so it needs TLS or the opt-out too. `EXTERNAL_POSTGRES_SSLMODE=require` encrypts
without checking who answers and is accepted with a warning.

**Bare Compose uses the same files.** On every production deploy, external stores or not,
`just deploy` writes `COMPOSE_FILE` to `.env` (with the platform's path separator) listing
exactly the files it uses: `docker-compose.yml`, `docker-compose.prod.yml`, any external
overlays and `docker-compose.override.yml` when you have one. It rewrites it on every run, so a
plain `docker compose up -d`, `ps`, `logs` or `exec` in the checkout (and `just smoke`,
`just down` and `just config`, which are bare Compose) addresses the real stack: it can never
switch the host to the development stack and its public credentials, or start the local stores
and point the services at them. Leave that line alone. If you set a `COMPOSE_FILE` yourself (in
`.env` or the shell), `just deploy` refuses to continue in production instead of overwriting it.
When you switch the stores back to local it drops their overlays from the list; only
`just deploy --dev` removes the line, since the development stack is what Compose reads by
itself. The gate (`just discogs-import-status --prod`) and deploy's probes use
the same files. Run Compose from the checkout, and with the same `-p` if you deploy with one.

**Switching an existing deployment is a data migration**, not a setting. `just deploy` refuses
an external PostgreSQL in a project that already has a `postgres_data` volume, because its data
is there and the gate would read an empty server. Move the data first, or stay local.

**What becomes yours.** Backups, upgrades, restarts, disk space and monitoring of an external
store are its operator's responsibility. The disk check skips it, and `postgres-exporter` and
`valkey-exporter` do not run: their scrape jobs get no target and the console's rows read disabled,
so nothing reports them down. To keep watching an external PostgreSQL through an exporter that
already watches it, set `EXTERNAL_POSTGRES_EXPORTER_ADDRESS=host:port`: the collector scrapes it
for the infrastructure dashboard and the console probes it as shared. The maintenance scripts that exec into the local `postgres` (`reset-password.sh`,
`provision-embedding-pipeline-login.sh`, `cleanup-implausible-years.sh`) do not apply; run
their SQL against your server instead. An override may still never rewire `POSTGRES_*`,
`VALKEY_*` or the store secrets: the supported mode is the only route
([the override check](#the-override-and-its-safety-check)). Secrets stay in encrypted storage,
and nothing is applied on a shared server without your explicit approval. Details:
[shared-services.md](../skills/groovemap-homelab/references/shared-services.md).

**Shared memory on an external server.** GrooveMap's compose file does not run this server, so its
`/dev/shm` is yours to size. Parallel queries put their hash tables there (a parallel hash can use
about 640 MB, and two full-width gathers about 1.3 GB, at the production parallel settings:
`max_parallel_workers_per_gather=4`, `max_parallel_workers=8`, `work_mem=64MB`). The container
running the server needs `shm_size` (or `docker run --shm-size`) of at least 2g, and more if the
server runs more concurrent parallel work. Docker's default of 64 MB makes a parallel query fail with
"could not resize shared memory segment ... No space left on device". The bundled server's default
is `POSTGRES_SHM_SIZE`, see [configuration.md](configuration.md#postgresql-configuration).

## Shared monitoring

A homelab that already runs Grafana, VictoriaMetrics, VictoriaTraces, node-exporter and cAdvisor
for other stacks can have GrooveMap report to them instead of running its own copies. Set
`GROOVEMAP_MONITORING=shared` in `.env`; `just deploy` adds `docker-compose.shared-monitoring.yml`
(after any external-store overlay) and records it in `COMPOSE_FILE`, exactly as for
[existing stores](#existing-postgresql-and-valkey). Valkey, Neo4j and RabbitMQ are unaffected,
and so is the collector: it stays the one place every GrooveMap service sends telemetry to.

What changes in shared mode:

- `grafana`, `victoria-metrics`, `victoria-traces`, `node-exporter` and `cadvisor` move into the
  never-enabled `local-monitoring` profile, so they do not start; nothing waits for them. Their
  volumes are left alone, and their host ports are neither published nor checked.
- The collector remote-writes metrics to the shared VictoriaMetrics, pushes spans to the shared
  VictoriaTraces and scrapes the shared node-exporter and cAdvisor, from the same
  `config/otel-collector.yaml` (it reads the endpoints from its environment). Its healthcheck
  validates that configuration in the same environment, so an endpoint it cannot use turns it
  unhealthy instead of silently dropping telemetry.
- The operations console probes the shared services and shows them as Shared with their
  endpoints, instead of UNREACHABLE for the services this stack no longer runs.
- Every GrooveMap series carries `service_namespace="groovemap"`, and every dashboard and alert
  query selects it, so GrooveMap's panels on the shared Grafana never mix in another stack's series.
- `just secrets-bootstrap` writes no Grafana admin password: this stack has no Grafana to sign in to.
- `just status` lists `Monitoring shared` under the recorded decisions and shows the five omitted
  services as `shared`, not `not installed`.

### Procedure

1. Find the shared services' addresses as seen from a container: names on a shared Docker network
   (such as `http://victoria-metrics:8428`), LAN addresses, or `host.docker.internal` for one
   published on this Docker host. The agent skill can discover them read-only.
2. Set them in `.env` (all variables in [configuration.md](configuration.md#shared-monitoring)):

   ```bash
   GROOVEMAP_MONITORING=shared
   SHARED_VICTORIA_METRICS_URL=http://victoria-metrics:8428   # required
   SHARED_VICTORIA_TRACES_URL=http://victoria-traces:10428    # required
   SHARED_GRAFANA_URL=http://grafana:3000                     # the console server's address for it
   SHARED_NODE_EXPORTER_ADDRESS=node-exporter:9100            # optional host:port
   SHARED_CADVISOR_ADDRESS=cadvisor:8080                      # optional host:port
   GRAFANA_URL=https://grafana.example.net                    # the shared Grafana, as browsers reach it
   ```

   With an existing PostgreSQL watched by a shared exporter, add
   `EXTERNAL_POSTGRES_EXPORTER_ADDRESS=pg-exporter:9187`; without it the console shows the
   PostgreSQL exporter as disabled. An unset node-exporter or cAdvisor address leaves that
   exporter unscraped (GrooveMap's Containers & host dashboard then has no host data) and the
   console lists it as shared but not configured.
3. If the shared services are containers on another Docker network, attach exactly `dashboard`
   and `otel-collector` to it in `docker-compose.override.yml`
   ([example](../skills/groovemap-homelab/assets/override-shared-monitoring-network.yml)). No other
   GrooveMap service talks to them. The override check accepts this.
4. Import GrooveMap's dashboards and alert rules into the shared Grafana:
   [Shared Grafana](observability.md#shared-grafana). Optionally create a Viewer token there for
   the console's alerts: [Grafana Viewer token](maintenance.md#on-a-shared-grafana).
5. Run `just deploy`. Before anything starts it checks every `SHARED_*` value's shape and stops
   on a missing or malformed one; it warns about what it cannot monitor and prints the shared
   Grafana instead of a local login.

**The console needs its configurable-targets release.** The reviewed operations-console is v0.3.0,
the first release that reads the `<NAME>_MODE` targets the overlay sets, so the omitted services show
as shared. An older console ignores them, which is harmless, but keeps probing the omitted services by
their compose names and shows them unreachable; `just deploy` warns when `.env` runs one
(`CONSOLE_TARGETS_FLOOR` in `scripts/check-images.py`).

**History.** Series written before this change lack the stack label on the exporter and collector
series, so the scoped infrastructure panels start at the upgrade (application series always had it).
Switching an existing deployment to shared monitoring does not move its local VictoriaMetrics or
Grafana data; the volumes stay, and switching back to `local` brings them back.

**Not supported yet:** shared endpoints that need authentication, and `https://` endpoints signed
by a private CA. Use an internal network both stacks share.

**Switching back.** Remove `GROOVEMAP_MONITORING` (or set it to `local`) and run `just deploy`:
the local services start again, deploy drops the overlay from its `COMPOSE_FILE`, and
`just secrets-bootstrap` creates the local Grafana admin password if it is missing.

## Known limitations

These describe current behavior. A follow-up is planned; no dates are promised.

- **Console sign-in needs HTTPS, or an explicit opt-in.** The operations console's session
  cookie is Secure in the production overlay, so over plain http on a LAN IP sign-in would
  silently return to the login form. `just deploy` now says so before it prints the console
  URL and offers two ways out: a TLS reverse proxy (recommended; see
  [the reverse-proxy guide](../skills/groovemap-homelab/references/reverse-proxy.md)), or, on
  a trusted LAN only, `GROOVEMAP_ALLOW_INSECURE_CONSOLE=true` in `.env`, which `just deploy`
  offers to set (default no) and applies by recreating only `dashboard`
  ([details](configuration.md#console-session-cookie-and-https)).
- **`just env-init --force` drops host-specific values.** Plain `just env-init` keeps them; see
  [Upgrading](#upgrading-an-existing-deployment).
- **The disk check cannot measure everything.** A remote `DOCKER_HOST`, network filesystems and
  non-local volume drivers get a warning with the sizes, not a measurement; a VM disk that no
  image on the engine can measure stops deploy until you check it and add `--force`. See [Hardware and sizing](#hardware-and-sizing).
- **Later cycles re-attach automatically.** The manual commands are for dry runs and forced
  re-runs. See [Later cycles](#later-cycles).
- **Existing PostgreSQL and Valkey need the reviewed images and server prerequisites.** The
  external-stores mode is supported: the capability floors are met by the reviewed release set,
  and `just deploy` still refuses a store whose settings, secrets, TLS or server checks fail.
  See [Existing PostgreSQL and Valkey](#existing-postgresql-and-valkey).
- **Shared monitoring needs operations-console v0.3.0 or newer for truthful health rows.** The
  reviewed set pins v0.3.0; an older console ignores the configurable targets and shows shared
  services as unreachable. `just deploy` warns below the reviewed floor; see
  [Shared monitoring](#shared-monitoring).
- **A late Discogs-consumer upgrade cannot reconstruct acknowledged completion signals.** If
  v0.3.0 acknowledged the extraction-complete events before v0.4.0 was deployed, the latch stays
  absent and the gate must remain closed until an operator approves a full new Discogs pass. Never
  insert the latch manually or restart the extractor to try to recreate it.
- **The reviewed `discogs-graph-enricher` v0.3.0 can lose two completion markers in a concurrent
  cache version reset.** Empty queues do not prove all four durable markers were written. The
  source fix is released as v0.4.0, and v0.6.1 (the reviewed pin,
  `sha256:0e24f5dc94a6f5d58da35cfe351b877f137e6d928f0b485c4eb64ca22513c1ee`) includes it; the combined Linux
  smoke proved all four markers and drained queues for a fresh fixture pass. This does not recover
  an earlier acknowledged terminal signal.
- **An active first import is not a Compose-wide rollout window.** Take the read-only config and
  identity snapshot first, preserve the current extractor and MusicBrainz IDs, and use a bounded,
  operator-approved `tableinator` plus `graphinator` promotion. Schedule full-stack recreation for
  after the import; do not destroy or replace its data volumes. The UID-owned `/logs` tmpfs change
  remains separate until its dedicated bead lands.
- **Disk figures are from one host.** The sizes are measured on lux, the maintainers' reference host, after one Discogs and one MusicBrainz load (see [Hardware and sizing](#hardware-and-sizing)); other dump versions and hardware will differ, and the data keeps growing.

## Backups and operations

For the regressions found installing on a real host and the tests that now prevent each, see the
[failure-to-regression-test table](testing-guide.md#lux-regressions-failure-to-regression-test).
The maintainers' own upgrade windows on that host, lux, are in the
[rollout log](rollout-log.md); you do not need them to install or upgrade GrooveMap.

Backups are environment-specific and must be tested: see
[Backups and restore drills](maintenance.md#backups-and-restore-drills) and
[Database resilience](database-resilience.md). Day-to-day operation is covered by
[Administration](admin-guide.md), [Monitoring](monitoring.md) and
[Troubleshooting](troubleshooting.md); routine updates by [Maintenance](maintenance.md).
An external PostgreSQL or Valkey is backed up by its own operator, not by this stack
([what becomes yours](#existing-postgresql-and-valkey)).

**Reusing a shared PostgreSQL does not add GrooveMap's database to its backups.** Check that the
backup's protected-database list includes it, which schemas are excluded (an excluded
`musicbrainz` schema is fine to keep, but a restore needs a MusicBrainz re-import, a long job; about 10 hours
on the measured host, see [Hardware and sizing](#hardware-and-sizing)) and that restore verification covers it. The
[shared PostgreSQL checklist](maintenance.md#shared-postgresql-checklist) has the questions.
`just recovery-manifest` lists the files to keep in an encrypted bundle (SOPS/age) with the
generated secrets: see [Recovery bundle](maintenance.md#recovery-bundle). Never reset existing
secrets, and never purge keys or volumes after a failed staging.
