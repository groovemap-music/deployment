#!/usr/bin/env bash
# Operator-approved, disposable end-to-end assertion that the ADR 0007 canonical media
# block reaches both stores and that the ADR 0011 identifier path reaches the alias table,
# the graph, and the lookup endpoint. It starts containers and destroys their volumes on
# exit, so it never runs inside `just check` or CI. See docs/testing-guide.md.
set -euo pipefail
export RABBITMQ_DISK_FREE_LIMIT_BYTES="${RABBITMQ_DISK_FREE_LIMIT_BYTES:-50000000}"  # disposable runner disks are far below the live 50 GiB limit

project="${SMOKE_MEDIA_PROJECT:-groovemap-media-smoke}"
broker_port="${SMOKE_MEDIA_RABBITMQ_PORT:-15673}"
api_port="${SMOKE_MEDIA_API_PORT:-18005}"
timeout="${SMOKE_MEDIA_TIMEOUT:-300}"
env_file="${SMOKE_MEDIA_ENV_FILE:-.env}"
project_directory="${SMOKE_MEDIA_PROJECT_DIRECTORY:-}"
repository_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# The stack the assertion needs. Compose starts each service's declared dependencies, so
# this pulls in the schema initializer, the broker, and both stores. The extractors are
# deliberately absent: this run publishes the producers' promoted contract fixtures itself
# instead of downloading a dump. The catalog API is named because the identifier assertion
# ends at `GET /api/lookup/barcode/...`, which nothing else in this stack would start.
services=(tableinator brainztableinator graphinator brainzgraphinator api)

# The brainz consumers sit behind the musicbrainz profile; every compose call below, and
# the smoke_media.py ones that inherit this environment, must see them.
export COMPOSE_PROFILES=musicbrainz

compose=(
  docker compose
  --project-name "$project"
)
if [[ -n "$project_directory" ]]; then
  compose+=(--project-directory "$project_directory")
fi
compose+=(--env-file "$env_file" -f "$repository_root/docker-compose.yml" -f "$repository_root/docker-compose.media-smoke.yml")

[[ -f "$env_file" ]] || {
  echo "smoke-media: $env_file is missing. The operator provides it: copy .env.example and" >&2
  echo "             replace every image placeholder with an approved digest-pinned GHCR" >&2
  echo "             reference (docs/release-records.md records the promoted digests)." >&2
  exit 2
}

# A media assertion is only worth its runtime against the images an environment would
# actually run, so refuse the placeholder and validation-only digests outright. An .env
# that declares no image at all is refused too: the loop below would otherwise never run
# and the gate would pass without having inspected a single image.
image_assignments=0
while IFS= read -r assignment; do
  image_assignments=$((image_assignments + 1))
  variable="${assignment%%=*}"
  value="${assignment#*=}"
  case "$value" in
    *REPLACE_WITH*)
      echo "smoke-media: $variable still holds the .env.example placeholder." >&2
      exit 2
      ;;
    *@sha256:1111111111111111111111111111111111111111111111111111111111111111)
      echo "smoke-media: $variable holds a config/validation.env digest, which names no published image." >&2
      exit 2
      ;;
  esac
  [[ "$value" =~ @sha256:[0-9a-f]{64}$ ]] || {
    echo "smoke-media: $variable must promote an approved image by manifest digest, got $value" >&2
    exit 2
  }
done < <(grep -E '^[A-Z0-9_]+_IMAGE=' "$env_file")

[[ "$image_assignments" -gt 0 ]] || {
  echo "smoke-media: $env_file declares no *_IMAGE assignment, so no image was checked." >&2
  echo "             Copy .env.example and set every image variable to an approved" >&2
  echo "             digest-pinned GHCR reference (docs/release-records.md records the" >&2
  echo "             promoted digests)." >&2
  exit 2
}

cleanup() {
  "${compose[@]}" down --volumes --remove-orphans
}
trap cleanup EXIT

# catalog-api v0.22.0 refuses to start with a weak signing secret or a malformed encryption key: say so
# before the wait times out. Names only, never a value.
"${compose[@]}" config --format json | bash "$repository_root/scripts/operator-python.sh" "$repository_root/scripts/check_app_secrets.py" rendered

"${compose[@]}" up -d "${services[@]}"
"${compose[@]}" ps

smoke_args=()
if [[ -n "$project_directory" ]]; then
  smoke_args+=(--project-directory "$project_directory")
fi

uv run python scripts/smoke_media.py \
  "${smoke_args[@]}" \
  --project "$project" \
  --env-file "$env_file" \
  --compose-file "$repository_root/docker-compose.yml" \
  --compose-file "$repository_root/docker-compose.media-smoke.yml" \
  --broker-port "$broker_port" \
  --api-port "$api_port" \
  --timeout "$timeout"
