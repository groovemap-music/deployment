# GrooveMap deployment

Public whole-stack deployment configuration for GrooveMap. This repository
owns Compose topology, production hardening, secret-file bootstrap, runtime
configuration promotion, and stack-level validation. Each service's source,
Dockerfile, release version, and image publication remain in its own source
repository. Environment-specific operational values and secrets remain private
and untracked. The [rollout log](docs/rollout-log.md) for the maintainers' own
host uses example values for its domain and addresses. Git history is retained and
may still hold earlier values, so the current files are what this repository vouches for.

Current source is licensed under the [MIT License](LICENSE). Historical license
states remain in retained Git history.

## Run GrooveMap in your homelab

GrooveMap is a self-hosted music knowledge graph built from the Discogs and MusicBrainz
datasets. On a Docker host with 32 GB of memory (16 GB is an untested floor: no host that small has loaded the data) and 310 GB of
free disk (450 GB recommended with MusicBrainz), you need Docker (with Compose v2), git and python3 3.10 or newer, which Debian 12
and Ubuntu 22.04 already ship. Nothing else to install:

```bash
git clone https://github.com/groovemap-music/deployment.git
cd deployment
bash scripts/deploy.sh
```

The script checks the host, creates `.env` and `secrets/`, starts the stack, waits for the
Discogs import (about 22 hours on the measured host), then starts MusicBrainz and prints your URLs. It is
safe to interrupt and re-run. This one-command path has not yet been run end to end on a clean host:
the full load was measured in stages on a 125 GiB host (see the [homelab guide](docs/homelab.md)). The images are multi-arch (`linux/amd64` and `linux/arm64`) and run natively on either, and the operations console
needs HTTPS in front of it to sign in. PostgreSQL, Neo4j and RabbitMQ (with its management UI),
Grafana and both health ports are published on `127.0.0.1` only. The explorer (8006), API (8004) and
console (8003) are published on every interface over plain HTTP: set `WEB_BIND_ADDRESS=127.0.0.1` in
`.env` when a reverse proxy on the same host fronts them.

Prefer to have an AI agent fit GrooveMap into your reverse proxy, storage and ports? In
Claude Code, run `/plugin marketplace add groovemap-music/deployment` and then
`/plugin install groovemap-homelab@groovemap`. Other
[agentskills.io](https://agentskills.io)-compatible agents can use `skills/groovemap-homelab`.

Read the [homelab guide](docs/homelab.md) for sizing, ports, reverse proxies, upgrades and
known limitations. Already running GrooveMap? See
[Upgrading an existing deployment](docs/homelab.md#upgrading-an-existing-deployment): MusicBrainz
is now behind a Compose profile.

After the first load, two jobs you start yourself fill in the similar-artist lists: `just embeddings-run`
(monthly, about 16 GiB of memory at peak) and `just similar-artists-run` (nightly). See
[After the first load](docs/homelab.md#after-the-first-load-two-jobs-you-run-yourself).

Maintainers who use [mise](https://mise.jdx.dev/) and [just](https://just.systems/) can run the
same script as `just deploy`; both are optional.

The rest of this README is for maintainers of this repository.

## Setup and validation

```bash
mise install
just setup
just check
```

`just check` is credential-free: it validates formatting, image ownership and
digest policy, base and production Compose merges, deployment regression tests,
and secret leaks. `config/validation.env` supplies syntax-only digest
references, which identify no published image, so static Compose validation
runs without real images or a running stack. The reviewed release digests are
recorded in `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py`.

`just build` validates the base, production, infrastructure-smoke,
media-smoke, released-fixture-smoke, and erasure-smoke Compose combinations
without starting containers.
The [quick start](docs/quick-start.md) explains the complete local workflow.

## Configure an environment

1. Run `just env-init`. It writes untracked `.env` from `.env.example` with every image
   digest filled in from the reviewed set in `RELEASED_IMAGE_DIGESTS`
   (`scripts/check-images.py`). Run again later, it moves only the `*_IMAGE` lines to
   the reviewed digests and keeps everything else; `--force` starts over and keeps a
   timestamped backup.
2. Promote another approved release by changing `RELEASED_IMAGE_DIGESTS`, not `.env`
   (see [Promote a service release](docs/maintenance.md#promote-a-service-release)).
   Tags alone are not accepted.
3. For production, run `just secrets-bootstrap` locally. It creates untracked
   `secrets/` files with restrictive permissions and never prints values.
4. Review `just config` (development) or `just config-prod` (production) in full.
5. Start or change an environment only with operator approval.

`just config`, `just smoke` and `just down` are bare `docker compose` commands. In a checkout
configured by hand they address the development stack. A production `just deploy` writes
`COMPOSE_FILE` to `.env` listing its files, so after it they, and any plain `docker compose`
command, address the production stack.

```bash
just config
just config-prod
just smoke
just smoke-media
```

`just smoke-media` is the end-to-end proof that ADR 0007's canonical `media` block reaches
both stores. It starts a disposable stack under its own Compose project, publishes the
producers' promoted contract fixtures, asserts the block in PostgreSQL and Neo4j, and
destroys the stack and its volumes. See the
[deployment validation guide](docs/testing-guide.md).

The development Compose defaults contain deliberately non-production
credentials. The production overlay replaces credential values with Docker
file secrets and hardens exposed services. Never deploy the base file alone as
a production configuration.

## One-time data migrations

The retained cleanup and backfill scripts default to read-only counts. Each requires an
explicit `--apply` argument before it can mutate data and accepts
`NEO4J_PASSWORD_FILE` ahead of `NEO4J_PASSWORD`:

```bash
scripts/cleanup-implausible-years.sh
scripts/compute-label-stats.sh
scripts/migrate-master-year-to-int.sh
```

Run them only against an approved environment after reviewing the script, current backup,
affected-record count, and rollback procedure. `just check` and CI never invoke them.

## Security and changes

- Report a vulnerability privately as described in [SECURITY.md](SECURITY.md).
- Read the [CHANGELOG](CHANGELOG.md) before you upgrade: it lists what changed and what to do.

## Boundaries

- Internal service images are required, digest-pinned inputs.
- Database, broker, and cache images are pinned to registry manifest digests.
- `discogs-ingestion` owns the editable extraction rules (ADR 0005 assigned
  ownership to it, retiring the combined `catalog-ingestion` repository); this
  repository owns the promoted runtime copy and records producer provenance in
  `config/provenance.json`.
- Runtime secrets, `.env`, Docker authentication, volumes, and performance
  results are untracked.
- `catalog-api` owns the performance-runner source and image. This repository owns its
  environment configuration and an explicitly invoked, digest-pinned `just performance`
  recipe; CI never starts it.
- This repository is intentionally unversioned: deployable source repositories
  own artifact versions, while environments record their exact image digests.
- CI performs source/Compose validation, and starts only disposable smoke stacks:
  the homelab-shape smoke (`just smoke-homelab`) rebuilds the installation on
  lux, the maintainers' reference host, on a Linux runner with its own Compose
  projects, pinned images and generated credentials, and removes everything on
  exit. CI never starts a live environment or reads deployment secrets. See the
  [deployment validation guide](docs/testing-guide.md#the-homelab-shape-smoke).

Primary GrooveMap images are named after their source repositories. The stack
retains shorter Compose service names such as `api`, `graphinator`, and
`dashboard` because they are internal DNS and operator compatibility
identifiers, not product or image names. See the local [container image and
identifier map](docs/dockerfile-standards.md) and [architecture
guide](docs/architecture.md) for the complete mapping.

The [documentation index](docs/README.md) links configuration, operations,
testing, performance, and troubleshooting guidance.
