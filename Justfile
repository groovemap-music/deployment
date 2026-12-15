set shell := ["bash", "-euo", "pipefail", "-c"]

# Operator recipes (deploy, env-init, discogs-import-status, status, the embeddings steps, secrets-bootstrap)
# need only Docker, git and python3 >= 3.10; just is the only optional convenience. They run
# stdlib scripts through this runner, which uses uv when present and python3 otherwise, the same
# selection scripts/deploy.sh makes (DEPLOY_PYTHON overrides). Exit codes pass through unchanged.
# Maintainer recipes (setup, check, test, typecheck, audit, smoke-*) require uv and say so.
operator_python := "bash scripts/operator-python.sh"

default:
    @just --list

# Fails with a clear message when uv is missing; maintainer recipes depend on it.
_require-uv:
    @command -v uv >/dev/null 2>&1 || { echo "error: this is a maintainer recipe and needs uv (https://docs.astral.sh/uv/), which is not on PATH." >&2; echo "Operator recipes (deploy, env-init, discogs-import-status) work without it." >&2; exit 1; }

setup: _require-uv
    just hygiene --fetch
    uv sync --dev --frozen

_source-analysis: _require-uv
    uvx --from ruff==0.16.4 ruff format --check .
    uvx --from ruff==0.16.4 ruff check .
    uv run python scripts/check-images.py
    uv run python scripts/check-dashboards.py
    uv run python scripts/check-rabbitmq-dlq-policy.py

_compose-check: _require-uv
    bash scripts/check-compose.sh

source-check: _source-analysis _shell-lint license-check _compose-check secret-scan (hygiene "--base" "origin/main")

# Every tracked shell script, at the shellcheck version .mise.toml pins (SC2337 arrived in 0.12.0).
_shell-lint:
    git ls-files -z -- '*.sh' | xargs -0 shellcheck -x

# CI's required publication-hygiene step, at the revision this repository pins reusable-ci.yml to.
hygiene *args:
    #!/usr/bin/env bash
    set -euo pipefail
    set -- {{args}}
    pin="$(cat .github/workflows/*.yml | sed -nE 's#^[[:space:]]*(-[[:space:]]+)?uses:[[:space:]]*groovemap-music/automation/\.github/workflows/reusable-ci\.yml@([^[:space:]]+).*#\2#p' | sort -u)"
    if [[ ! "$pin" =~ ^[0-9a-f]{40}$ ]]; then
      echo "ERROR .github/workflows/*.yml must pin reusable-ci.yml to exactly one full commit SHA" >&2
      exit 2
    fi
    cache="$(git rev-parse --git-common-dir)/publication-hygiene"
    script="$cache/$pin.py"
    if [[ "${1:-}" == --fetch ]]; then
      if [[ ! -s "$script" ]]; then
        mkdir -p "$cache"
        work="$(mktemp -d "$cache/fetch.XXXXXX")"
        trap 'rm -rf "$work"' EXIT
        git init --quiet --bare "$work/source"
        git --git-dir="$work/source" fetch --quiet --depth=1 --no-tags https://github.com/groovemap-music/automation.git "$pin"
        git --git-dir="$work/source" show "$pin:scripts/publication-hygiene.py" > "$work/script.py"
        mv "$work/script.py" "$script"
      fi
      exit 0
    fi
    if [[ ! -s "$script" ]]; then
      echo "ERROR publication hygiene for $pin is not fetched; run: just hygiene --fetch" >&2
      exit 2
    fi
    exec python3 -I -B "$script" "$@"

check: source-check typecheck test

typecheck: _require-uv
    uv run mypy

test: _require-uv
    uv run pytest --cov=scripts --cov-report=term-missing --cov-report=xml

coverage: test

audit: _require-uv
    uv run pip-audit

license-check: _require-uv
    uv run python scripts/check-licenses.py
    uv run pip-licenses --fail-on "GPL-2.0-only;GPL-3.0-only;AGPL-3.0-only"

secret-scan:
    gitleaks git --config .gitleaks.toml --redact --no-banner
    bash scripts/secret-scan-worktree.sh

build: _compose-check

install-check: _compose-check

# Requires an approved, published catalog-api performance image and a running environment.
performance:
    bash scripts/run-perftest.sh

# Bare Compose: after a production `just deploy` it follows COMPOSE_FILE in .env (the production
# stack and its overlays); in a checkout deploy has not configured, the development stack.
config:
    docker compose config

config-prod:
    docker compose -f docker-compose.yml -f docker-compose.prod.yml config

secrets-bootstrap:
    bash scripts/create-secrets.sh

# The one-command install for a homelab: checks the host, writes .env and secrets/, sizes Neo4j
# and PostgreSQL for this machine, starts the stack without MusicBrainz, waits for the Discogs import, then
# enables the musicbrainz profile. Idempotent: re-run to resume or to bring the stack up to date.
# Starts containers, so it is operator-run only and never part of `check`. `just deploy --help`.
# Without mise or just, the same command is `bash scripts/deploy.sh` on the host's own python3.
[positional-arguments]
deploy *args:
    DEPLOY_INVOKED_AS="just deploy" bash scripts/deploy.sh "$@"

# Read-only checklist of what to capture for recovery: .env, the override, the secrets/ file names
# (mode, owner, short SHA-256 fingerprint; never a value), the deployment commit and the promoted
# image digests, and the external stores that need their own backups. Encrypt the bundle (SOPS/age).
# See docs/maintenance.md#recovery-bundle. Standard library only; uv is optional.
[positional-arguments]
recovery-manifest *args:
    {{operator_python}} scripts/recovery_manifest.py "$@"

# Writes .env from .env.example, filling every image digest from the reviewed release set in
# scripts/check-images.py. Refuses to replace an existing .env unless --force is given, which
# keeps the old file as a timestamped backup.
env-init *args:
    {{operator_python}} scripts/env-init.py {{args}}

# One-time (per stack), idempotent: grants the embedding pipeline's login
# membership in database-schema's embedding_pipeline role. Run once that role
# exists (pgvector — see docs/maintenance.md#monthly-embedding-refresh),
# before the first embeddings-run.
embeddings-provision-login:
    bash scripts/provision-embedding-pipeline-login.sh

# Requires SOURCE_DUMP_ID and SOURCE_DUMP_DATE, and a running dev/CI stack whose
# Discogs consumer queues have drained. See docs/maintenance.md#monthly-embedding-refresh.
embeddings-run:
    bash scripts/run-embeddings.sh

# Runs one --max-runtime window of the exact similar-artists job (SIMILAR_ARTISTS_MAX_RUNTIME,
# default 19800 s) and exits with the job's own code: 0 done or skipped, 75 paused (run it again),
# 1 or 2 failed. See docs/maintenance.md#nightly-similar-artists-job.
similar-artists-run:
    bash scripts/run-similar-artists.sh

# Requires approved, real digest-pinned image values in .env.
# Bare Compose: after a production `just deploy` it follows COMPOSE_FILE in .env (the production
# stack and its overlays); in a checkout deploy has not configured, the development stack.
smoke:
    docker compose up -d --wait
    docker compose ps

# Starts a disposable stack under its own project name, publishes the producers' promoted
# contract fixtures, and destroys the stack and its volumes on exit.
# Requires approved, real digest-pinned .env images; asserts the ADR 0007 media block end to end.
smoke-media: _require-uv
    bash scripts/smoke-media.sh

# Starts a disposable stack under its own project name, registers a throwaway account,
# exports it, erases it, and asserts every store is empty of it before destroying the
# stack and its volumes. Requires approved, real digest-pinned .env images; asserts the
# ADR 0010 erasure and export boundary end to end.
smoke-erasure: _require-uv
    bash scripts/smoke-erasure.sh

# Runs the digest-pinned Discogs extractor against the packaged v1 tiny dump and
# asserts its RabbitMQ writes in both databases. Operator-gated and disposable.
smoke-released-fixture: _require-uv
    bash scripts/smoke-released-fixture.sh

# Credential-free infrastructure smoke; uses validation-only service image
# values because Compose resolves all variables before selecting services.
smoke-infra:
    bash scripts/smoke-infra.sh

# lux's homelab shape on real Docker (Linux only): a TLS "homelab" PostgreSQL on its own
# network, the production stack against it via `just deploy` with uv off PATH, the gate from 3 to 0
# on the Discogs extractor's packaged fixture, and the negative cases that must fail closed.
# Disposable: its own projects, removed by label on every exit. CI runs it on PRs touching the stack.
smoke-homelab: _require-uv
    bash scripts/smoke-homelab.sh

# Requires a reviewed env file containing approved immutable digests for every
# repository-owned image. Runs only a disposable, non-published stack.
smoke-released:
    bash scripts/smoke-released-stack.sh

# Read-only. Reports whether the Discogs import has finished from the durable completion
# signals in PostgreSQL, Neo4j, and RabbitMQ: exit 0 complete, 3 in progress (normal while the
# import runs, not a failure), 2 cannot determine. --prod addresses the production overlay; --wait [--interval N] polls.
# See docs/maintenance.md#post-import-identity-maintenance.
[positional-arguments]
discogs-import-status *args:
    {{operator_python}} scripts/discogs_import_status.py "$@"

# The one-off catalog reset and re-ingest (docs/catalog-reset.md). Each stage only prints what it
# would do unless given --apply. Destructive and operator-run only: never part of `check`, and never
# run without the operator's explicit go-ahead for that window.
[positional-arguments]
catalog-reset *args:
    {{operator_python}} scripts/catalog_reset.py "$@"

# PostgreSQL 18 -> 19 for the dedicated stack (docs/postgres-upgrade.md). `run` copies postgres_data into
# a new postgres19_data volume with pg_upgrade --copy, using only the reviewed v18.6.1 and v19.0.2 images
# (no build), verifies it against a snapshot of the 18 cluster and re-runs schema-init on it. `cutover` and
# `rollback` switch .env between the two volumes. `run` refuses unless postgres and its consumers are
# stopped and --backup-record names the backup. Starts and stops containers: operator-run only, never `check`.
[positional-arguments]
pg-upgrade *args:
    {{operator_python}} scripts/pg_upgrade.py "$@"

# Rehearses `just pg-upgrade` end to end on a disposable stack: v18.6.1 with the real schema and a fixture
# (pgvector HNSW and text indexes), the upgrade, cutover, rollback and the dump/restore fallback, with
# timings. Its own project, removed by label on every exit, no secrets. Starts containers: never `check`.
[positional-arguments]
smoke-pg-upgrade *args: _require-uv
    uv run python scripts/rehearse_pg_upgrade.py "$@"

# Rehearses docs/catalog-reset.md end to end on a disposable stack with a shared PostgreSQL beside
# neighbour databases: populate, reset, forced re-ingest, rollback, second reset, finish. Removed by
# label on every exit. Starts containers, so it is never part of `check`.
[positional-arguments]
rehearse-catalog-reset *args: _require-uv
    uv run python scripts/rehearse_catalog_reset.py "$@"

# Bare Compose: after a production `just deploy` it follows COMPOSE_FILE in .env (the production
# stack and its overlays); in a checkout deploy has not configured, the development stack.
down:
    docker compose down

# Read-only. Where the deployment stands: per service installed / healthy / importing /
# waiting-on-gate, the Discogs gate (0 complete, 3 in progress, 2 cannot determine), the decisions
# recorded in .env, and each running image's digest against the reviewed release table with its OCI
# version and revision labels. Changes nothing and pulls nothing. Exit 0 state determined (an
# unhealthy service is a finding, not an error), 2 it could not be. `--dev` addresses the dev stack.
[positional-arguments]
status *args:
    {{operator_python}} scripts/status.py "$@"
