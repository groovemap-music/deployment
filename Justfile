set shell := ["bash", "-euo", "pipefail", "-c"]

# Operator recipes (deploy, env-init, discogs-import-status, status, the embeddings steps, secrets-bootstrap)
# need only Docker, git and python3 >= 3.10; just is the only optional convenience. They run
# stdlib scripts through this runner, which uses uv when present and python3 otherwise, the same
# selection scripts/deploy.sh makes (DEPLOY_PYTHON overrides). Exit codes pass through unchanged.
# Maintainer recipes (setup, check, test, typecheck, audit, smoke-*) require uv and say so.
operator_python := "bash scripts/operator-python.sh"

[group('2-maintainer')]
[doc('List the recipes, grouped: operator recipes first.')]
default:
    @just --list

# Fails with a clear message when uv is missing; maintainer recipes depend on it.
_require-uv:
    @command -v uv >/dev/null 2>&1 || { echo "error: this is a maintainer recipe and needs uv (https://docs.astral.sh/uv/), which is not on PATH." >&2; echo "Operator recipes (deploy, env-init, discogs-import-status) work without it." >&2; exit 1; }

[group('2-maintainer')]
[doc('Fetch the pinned publication-hygiene script and sync the dev environment (needs uv).')]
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

[group('2-maintainer')]
[doc('Lint, image, dashboard, compose, licence, secret and hygiene checks.')]
source-check: _source-analysis _shell-lint license-check _compose-check secret-scan (hygiene "--base" "origin/main")

# Every tracked shell script, at the shellcheck version .mise.toml pins (SC2337 arrived in 0.12.0).
_shell-lint:
    git ls-files -z -- '*.sh' | xargs -0 shellcheck -x

# CI's required publication-hygiene step, at the revision this repository pins reusable-ci.yml to.
[group('2-maintainer')]
[doc('Run the CI publication-hygiene step at the pinned reusable-ci.yml revision.')]
hygiene *args:
    #!/usr/bin/env bash
    set -euo pipefail
    set -- {{args}}
    pin="$(find .github/workflows -maxdepth 1 \( -name '*.yml' -o -name '*.yaml' \) -exec cat {} + | sed -nE 's#^[[:space:]]*(-[[:space:]]+)?uses:[[:space:]]*groovemap-music/automation/\.github/workflows/reusable-ci\.yml@([^[:space:]]+).*#\2#p' | sort -u)"
    if [[ ! "$pin" =~ ^[0-9a-f]{40}$ ]]; then
      echo "ERROR .github/workflows/*.yml and *.yaml must pin reusable-ci.yml to exactly one full commit SHA" >&2
      exit 2
    fi
    cache="$(git rev-parse --git-common-dir)/publication-hygiene"
    script="$cache/$pin.py"
    if [[ "${1:-}" == --fetch ]]; then
      python3 -I -B scripts/verify_automation_pin.py "$pin"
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

[group('2-maintainer')]
[doc('The required local gate: source-check, typecheck and tests; starts nothing.')]
check: source-check typecheck test

[group('2-maintainer')]
[doc('Run mypy over the scripts (needs uv).')]
typecheck: _require-uv
    uv run mypy

[group('2-maintainer')]
[doc('Run the pytest suite with coverage (needs uv).')]
test: _require-uv
    uv run pytest --cov=scripts --cov-report=term-missing --cov-report=xml

[group('2-maintainer')]
[doc('Alias of test: pytest with coverage.')]
coverage: test

[group('2-maintainer')]
[doc('Audit the locked Python dependencies with pip-audit (needs uv).')]
audit: _require-uv
    uv run pip-audit

[group('2-maintainer')]
[doc('Fail on disallowed dependency licences (needs uv).')]
license-check: _require-uv
    uv run python scripts/check-licenses.py
    uv run pip-licenses --fail-on "GPL-2.0-only;GPL-3.0-only;AGPL-3.0-only"

[group('2-maintainer')]
[doc('Scan git history and the worktree for secrets with gitleaks.')]
secret-scan:
    gitleaks git --config .gitleaks.toml --redact --no-banner
    bash scripts/secret-scan-worktree.sh

[group('2-maintainer')]
[doc('Validate the Compose files; there is nothing to build (alias of _compose-check).')]
build: _compose-check

[group('2-maintainer')]
[doc('Validate the Compose files for an install; starts nothing.')]
install-check: _compose-check

# Requires an approved, published catalog-api performance image and a running environment.
[group('1-operator')]
[doc('Run the catalog-api performance test against a running environment with an approved image.')]
performance:
    bash scripts/run-perftest.sh

# Bare Compose: after a production `just deploy` it follows COMPOSE_FILE in .env (the production
# stack and its overlays); in a checkout deploy has not configured, the development stack.
[group('1-operator')]
[doc('Print the resolved Compose config for the stack COMPOSE_FILE in .env selects.')]
config:
    docker compose config

[group('1-operator')]
[doc('Print the resolved Compose config for the production stack.')]
config-prod:
    docker compose -f docker-compose.yml -f docker-compose.prod.yml config

[group('1-operator')]
[doc('Create the secrets/ files the stack reads.')]
secrets-bootstrap:
    bash scripts/create-secrets.sh

# The one-command install for a homelab: checks the host, writes .env and secrets/, sizes Neo4j
# and PostgreSQL for this machine, starts the stack without MusicBrainz, waits for the Discogs import, then
# enables the musicbrainz profile. Idempotent: re-run to resume or to bring the stack up to date.
# Starts containers, so it is operator-run only and never part of `check`. `just deploy --help`.
# Without mise or just, the same command is `bash scripts/deploy.sh` on the host's own python3.
[group('1-operator')]
[doc('The one-command homelab install: checks the host, writes .env and secrets, starts the stack. Re-run to resume. `just deploy --help`.')]
[positional-arguments]
deploy *args:
    DEPLOY_INVOKED_AS="just deploy" bash scripts/deploy.sh "$@"

# Read-only checklist of what to capture for recovery: .env, the override, the secrets/ file names
# (mode, owner, short SHA-256 fingerprint; never a value), the deployment commit and the promoted
# image digests, and the external stores that need their own backups. Encrypt the bundle (SOPS/age).
# See docs/maintenance.md#recovery-bundle. Standard library only; uv is optional.
[group('1-operator')]
[doc('Read-only checklist of what to capture for recovery: .env, secrets file names, digests, external stores.')]
[positional-arguments]
recovery-manifest *args:
    {{operator_python}} scripts/recovery_manifest.py "$@"

# Read-only, run before upgrading to catalog-api v0.22.0: would it start with the signing secret and the
# encryption key this stack will give it? Asks Compose what the api will get (.env, the shell and an
# override included; .env is not opened). Never prints a value. For the production overlay use
# app-secrets-check-files.
[group('1-operator')]
[doc('Read-only: will catalog-api v0.22.0 start with the signing secret and encryption key Compose gives it? Names only.')]
app-secrets-check:
    docker compose config --format json | {{operator_python}} scripts/check_app_secrets.py rendered

# The same check for the production overlay, which reads secrets/jwt_secret_key.txt and
# secrets/encryption_master_key.txt. Never prints a value.
[group('1-operator')]
[doc('Read-only: are the production signing secret and encryption key files usable by catalog-api v0.22.0? Names only.')]
app-secrets-check-files:
    {{operator_python}} scripts/check_app_secrets.py files --secrets-dir secrets

# Writes .env from .env.example, filling every image digest from the reviewed release set in
# scripts/check-images.py. An existing .env is upgraded in place: only the *_IMAGE lines move to the
# reviewed digests and missing template keys are appended. --force regenerates it from the template
# and keeps the old file as a timestamped backup.
[group('1-operator')]
[doc('Write .env from .env.example with every image digest filled in; --force keeps a timestamped backup.')]
env-init *args:
    {{operator_python}} scripts/env-init.py {{args}}

# Idempotent: gives the development stack (docker-compose.yml alone) its own API signing secret and
# encryption key in .env when they are missing or empty. Never overwrites a value; stops on a bad one.
[group('1-operator')]
[doc('Write JWT_SECRET_KEY and ENCRYPTION_MASTER_KEY to .env when missing; never overwrites a value.')]
app-secrets:
    {{operator_python}} scripts/deploy_helpers.py app-secrets

# One-time (per stack), idempotent: grants the embedding pipeline's login
# membership in database-schema's embedding_pipeline role. Run once that role
# exists (pgvector — see docs/maintenance.md#monthly-embedding-refresh),
# before the first embeddings-run.
[group('1-operator')]
[doc('Grant the embedding pipeline login its role membership; once per stack, before the first embeddings-run.')]
embeddings-provision-login:
    bash scripts/provision-embedding-pipeline-login.sh

# Requires SOURCE_DUMP_ID and SOURCE_DUMP_DATE, and a running dev/CI stack whose
# Discogs consumer queues have drained. See docs/maintenance.md#monthly-embedding-refresh.
[group('1-operator')]
[doc('Run the embedding refresh; needs SOURCE_DUMP_ID, SOURCE_DUMP_DATE and drained Discogs queues.')]
embeddings-run:
    bash scripts/run-embeddings.sh

# Runs one --max-runtime window of the exact similar-artists job (SIMILAR_ARTISTS_MAX_RUNTIME,
# default 19800 s) and exits with the job's own code: 0 done or skipped, 75 paused (run it again),
# 1 or 2 failed. See docs/maintenance.md#nightly-similar-artists-job.
[group('1-operator')]
[doc('Run one window of the similar-artists job; exit 0 done, 75 paused (run again), 1 or 2 failed.')]
similar-artists-run:
    bash scripts/run-similar-artists.sh

# Requires approved, real digest-pinned image values in .env.
# Bare Compose: after a production `just deploy` it follows COMPOSE_FILE in .env (the production
# stack and its overlays); in a checkout deploy has not configured, the development stack.
[group('3-smoke')]
[doc('Start the stack from approved digest-pinned .env images and wait until healthy.')]
smoke: app-secrets
    docker compose up -d --wait
    docker compose ps

# Starts a disposable stack under its own project name, publishes the producers' promoted
# contract fixtures, and destroys the stack and its volumes on exit.
# Requires approved, real digest-pinned .env images; asserts the ADR 0007 media block end to end.
[group('3-smoke')]
[doc('Disposable stack: assert the ADR 0007 media block end to end (needs uv).')]
smoke-media: _require-uv
    bash scripts/smoke-media.sh

# Starts a disposable stack under its own project name, registers a throwaway account,
# exports it, erases it, and asserts every store is empty of it before destroying the
# stack and its volumes. Requires approved, real digest-pinned .env images; asserts the
# ADR 0010 erasure and export boundary end to end.
[group('3-smoke')]
[doc('Disposable stack: register, export and erase an account, assert every store is empty (needs uv).')]
smoke-erasure: _require-uv
    bash scripts/smoke-erasure.sh

# Runs the digest-pinned Discogs extractor against the packaged v1 tiny dump and
# asserts its RabbitMQ writes in both databases. Operator-gated and disposable.
[group('3-smoke')]
[doc('Disposable: run the Discogs extractor on the packaged tiny dump and assert its writes (needs uv).')]
smoke-released-fixture: _require-uv
    bash scripts/smoke-released-fixture.sh

# Credential-free infrastructure smoke; uses validation-only service image
# values because Compose resolves all variables before selecting services.
[group('3-smoke')]
[doc('Credential-free infrastructure smoke with validation-only image values.')]
smoke-infra:
    bash scripts/smoke-infra.sh

# lux's homelab shape on real Docker (Linux only): a TLS "homelab" PostgreSQL on its own
# network, the production stack against it via `just deploy` with uv off PATH, the gate from 3 to 0
# on the Discogs extractor's packaged fixture, and the negative cases that must fail closed.
# Disposable: its own projects, removed by label on every exit. CI runs it on PRs touching the stack.
[group('3-smoke')]
[doc('Disposable, Linux only: the lux homelab shape on real Docker with its negative cases (needs uv).')]
smoke-homelab: _require-uv
    bash scripts/smoke-homelab.sh

# Requires a reviewed env file containing approved immutable digests for every
# repository-owned image. Runs only a disposable, non-published stack.
[group('3-smoke')]
[doc('Disposable stack from reviewed release digests; never published.')]
smoke-released:
    bash scripts/smoke-released-stack.sh

# Read-only. Reports whether the Discogs import has finished from the durable completion
# signals in PostgreSQL, Neo4j, and RabbitMQ: exit 0 complete, 3 in progress (normal while the
# import runs, not a failure), 2 cannot determine. --prod addresses the production overlay; --wait [--interval N] polls.
# See docs/maintenance.md#post-import-identity-maintenance.
[group('1-operator')]
[doc('Read-only: has the Discogs import finished? Exit 0 complete, 3 in progress, 2 cannot determine.')]
[positional-arguments]
discogs-import-status *args:
    {{operator_python}} scripts/discogs_import_status.py "$@"

# The one-off catalog reset and re-ingest (docs/catalog-reset.md). Each stage only prints what it
# would do unless given --apply. Destructive and operator-run only: never part of `check`, and never
# run without the operator's explicit go-ahead for that window.
[group('1-operator')]
[doc('The one-off catalog reset and re-ingest; dry run unless --apply; destructive, operator-run only.')]
[positional-arguments]
catalog-reset *args:
    {{operator_python}} scripts/catalog_reset.py "$@"

# PostgreSQL 18 -> 19 for the dedicated stack (docs/postgres-upgrade.md). `run` copies postgres_data into
# a new postgres19_data volume with pg_upgrade --copy, using only the reviewed v18.6.1 and v19.0.3 images
# (no build), verifies it against a snapshot of the 18 cluster and re-runs schema-init on it. `cutover` and
# `rollback` switch .env between the two volumes. `run` refuses unless postgres and its consumers are
# stopped and --backup-record names the backup. Starts and stops containers: operator-run only, never `check`.
[group('1-operator')]
[doc('PostgreSQL 18 to 19 upgrade (run, cutover, rollback); starts and stops containers, operator-run only.')]
[positional-arguments]
pg-upgrade *args:
    {{operator_python}} scripts/pg_upgrade.py "$@"

# Rehearses `just pg-upgrade` end to end on a disposable stack: v18.6.1 with the real schema and a fixture
# (pgvector HNSW and text indexes), the upgrade, cutover, rollback and the dump/restore fallback, with
# timings. Its own project, removed by label on every exit, no secrets. Starts containers: never `check`.
[group('3-smoke')]
[doc('Disposable rehearsal of pg-upgrade end to end, with timings (needs uv).')]
[positional-arguments]
smoke-pg-upgrade *args: _require-uv
    uv run python scripts/rehearse_pg_upgrade.py "$@"

# Rehearses docs/catalog-reset.md end to end on a disposable stack with a shared PostgreSQL beside
# neighbour databases: populate, reset, forced re-ingest, rollback, second reset, finish. Removed by
# label on every exit. Starts containers, so it is never part of `check`.
[group('3-smoke')]
[doc('Disposable rehearsal of the catalog reset end to end (needs uv).')]
[positional-arguments]
rehearse-catalog-reset *args: _require-uv
    uv run python scripts/rehearse_catalog_reset.py "$@"

# Bare Compose: after a production `just deploy` it follows COMPOSE_FILE in .env (the production
# stack and its overlays); in a checkout deploy has not configured, the development stack.
[group('1-operator')]
[doc('Stop the stack COMPOSE_FILE in .env selects.')]
down:
    docker compose down

# Read-only. Where the deployment stands: per service installed / healthy / importing /
# waiting-on-gate, the Discogs gate (0 complete, 3 in progress, 2 cannot determine), the decisions
# recorded in .env, and each running image's digest against the reviewed release table with its OCI
# version and revision labels. Changes nothing and pulls nothing. Exit 0 state determined (an
# unhealthy service is a finding, not an error), 2 it could not be. `--dev` addresses the dev stack.
[group('1-operator')]
[doc('Read-only: where the deployment stands per service, the Discogs gate and image digests; changes nothing.')]
[positional-arguments]
status *args:
    {{operator_python}} scripts/status.py "$@"
