#!/usr/bin/env bash
set -euo pipefail

check_compose() {
  # The MusicBrainz path sits behind a profile; validate every merge with it active so its
  # services and their overlay entries are checked too.
  local command=(docker compose --profile musicbrainz --env-file config/validation.env)
  local compose_file
  for compose_file in "$@"; do
    command+=(-f "$compose_file")
  done
  "${command[@]}" config --quiet
}

# The Discogs OAuth settings reach the api service from .env. Unset, they must stay unset (catalog-api
# then keeps its out-of-band flow and default User-Agent, and an empty User-Agent would be sent as
# given); set, they must arrive verbatim. Both renders read config/validation.env and clear the
# caller's shell copies so the result depends only on what this check sets.
check_discogs_oauth() {
  local discogs_ua="GrooveMap-validation/1.0"
  local callback="http://validation.invalid:8006/oauth-discogs-callback.html"
  local unset_json set_json
  unset_json=$(env -u DISCOGS_USER_AGENT -u DISCOGS_OAUTH_CALLBACK_URL docker compose --profile musicbrainz \
    --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml config --format json)
  set_json=$(env DISCOGS_USER_AGENT="$discogs_ua" DISCOGS_OAUTH_CALLBACK_URL="$callback" docker compose --profile musicbrainz \
    --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml config --format json)
  local failed=0
  if ! grep -qF '"DISCOGS_USER_AGENT": null' <<<"$unset_json" || ! grep -qF '"DISCOGS_OAUTH_CALLBACK_URL": null' <<<"$unset_json"; then
    echo "check-compose: api must leave DISCOGS_USER_AGENT and DISCOGS_OAUTH_CALLBACK_URL unset when .env does not set them" >&2
    failed=1
  fi
  if ! grep -qF "\"DISCOGS_USER_AGENT\": \"$discogs_ua\"" <<<"$set_json" ||
    ! grep -qF "\"DISCOGS_OAUTH_CALLBACK_URL\": \"$callback\"" <<<"$set_json"; then
    echo "check-compose: api must pass DISCOGS_USER_AGENT and DISCOGS_OAUTH_CALLBACK_URL through from .env when set" >&2
    failed=1
  fi
  return "$failed"
}

# The 2026-12-26 release settings passed as bare keys: unset, each must stay unset, so the image keeps its
# own default (an empty NLQ_MODEL would stop catalog-api, an empty limit would change the extractors'
# meaning); set, each must arrive verbatim. The production render must also drop schema-init's
# GROOVEMAP_ALLOW_DEFAULT_PASSWORDS, which only the development stack sets.
check_release_passthrough() {
  local names=(NLQ_MODEL REGISTRATION_ENABLED DISCOGS_MAX_MALFORMED_RECORDS MUSICBRAINZ_MAX_SKIPPED_LINES
    MUSICBRAINZ_MAX_RECORD_DROP_PERCENT MUSICBRAINZ_ACCEPT_RECORD_COUNTS)
  local unset_args=() set_args=() name
  for name in "${names[@]}"; do
    unset_args+=(-u "$name")
    set_args+=("$name=validation-$name")
  done
  local stack=(docker compose --profile musicbrainz --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml)
  local unset_json set_json dev_json failed=0
  unset_json=$(env "${unset_args[@]}" "${stack[@]}" config --format json)
  set_json=$(env "${set_args[@]}" "${stack[@]}" config --format json)
  dev_json=$(docker compose --profile musicbrainz --env-file config/validation.env -f docker-compose.yml config --format json)
  for name in "${names[@]}"; do
    if ! grep -qF "\"$name\": null" <<<"$unset_json"; then
      echo "check-compose: $name must stay unset when .env does not set it" >&2
      failed=1
    fi
    if ! grep -qF "\"$name\": \"validation-$name\"" <<<"$set_json"; then
      echo "check-compose: $name must pass through from .env when set" >&2
      failed=1
    fi
  done
  if grep -qF '"GROOVEMAP_ALLOW_DEFAULT_PASSWORDS"' <<<"$unset_json"; then
    echo "check-compose: the production stack must not let schema-init accept a default password" >&2
    failed=1
  fi
  if ! grep -qF '"GROOVEMAP_ALLOW_DEFAULT_PASSWORDS": "1"' <<<"$dev_json"; then
    echo "check-compose: the development stack's schema-init must accept its built-in passwords" >&2
    failed=1
  fi
  return "$failed"
}

# musicbrainz-graph-enricher v0.8.0 stops startup (exit 2) on an invalid withdrawal setting, so compose must turn an
# empty .env value into the image's default (true, 0.05, 100), not pass the empty string. Unset and empty must render
# the default; set must arrive verbatim. Rendered by Compose itself, on the development and production stacks.
check_withdrawal_settings() {
  # name:default:custom, split by parameter expansion (bash 3.2 has no associative arrays).
  local rows=(MB_WITHDRAWAL:true:log-only MB_WITHDRAWAL_MAX_SHARE:0.05:0.2 MB_WITHDRAWAL_SHARE_FLOOR:100:500)
  local overlay mode row name default custom rendered value expected failed=0
  for overlay in "" "-f docker-compose.prod.yml"; do
    for mode in unset empty set; do
      local args=()
      for row in "${rows[@]}"; do
        name=${row%%:*}
        custom=${row##*:}
        case "$mode" in
          unset) args+=(-u "$name") ;;
          empty) args+=("$name=") ;;
          set) args+=("$name=$custom") ;;
        esac
      done
      # shellcheck disable=SC2086 # the overlay is zero or two words
      rendered=$(env "${args[@]}" docker compose --profile musicbrainz --env-file config/validation.env -f docker-compose.yml $overlay config --format json)
      for row in "${rows[@]}"; do
        name=${row%%:*}
        custom=${row##*:}
        default=${row#*:}
        default=${default%:*}
        expected=$default
        [[ $mode == set ]] && expected=$custom
        value=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["brainzgraphinator"]["environment"].get(sys.argv[1], "<missing>"))' "$name" <<<"$rendered")
        if [[ $value != "$expected" ]]; then
          echo "check-compose: brainzgraphinator $name is '$value' with the value ${mode} in .env${overlay:+ (production)}; expected '$expected'" >&2
          failed=1
        fi
      done
    done
  done
  return "$failed"
}

check_compose
check_compose docker-compose.yml docker-compose.prod.yml
check_discogs_oauth
check_release_passthrough
check_withdrawal_settings
# The cache-isolation overlay is opt-in and renders only on the production stack (it reuses its valkey_password secret).
check_compose docker-compose.yml docker-compose.prod.yml docker-compose.cache-isolation.yml
check_compose docker-compose.yml docker-compose.smoke.yml
check_compose docker-compose.yml docker-compose.smoke.yml docker-compose.pg-upgrade-smoke.yml
check_compose docker-compose.yml docker-compose.media-smoke.yml
check_compose docker-compose.yml docker-compose.released-fixture-smoke.yml
check_compose docker-compose.yml docker-compose.erasure-smoke.yml

# The homelab smoke's own PostgreSQL (scripts/smoke-homelab.sh) is a separate Compose project, never
# merged with the stack; the smoke supplies its image (the reviewed POSTGRES_IMAGE), certificate
# directory, password file and networks. The image value here is config/validation.env's syntax-only one.
POSTGRES_IMAGE=ghcr.io/groovemap-music/postgres@sha256:1111111111111111111111111111111111111111111111111111111111111111 SMOKE_HOMELAB_TLS_DIR=./config/homelab-smoke SMOKE_HOMELAB_ADMIN_PASSWORD_FILE=./config/homelab-smoke/compose.yml \
  SMOKE_HOMELAB_NETWORK=validation-homelab SMOKE_HOMELAB_MONITORING_NETWORK=validation-monitoring docker compose --project-name validation -f config/homelab-smoke/compose.yml config --quiet

# The external-store overlays render only on the production stack, each alone and together, with
# syntax-only external settings: a service still depending on an omitted local store fails here.
external_stores=(
  EXTERNAL_POSTGRES_HOST=db.validation.invalid
  EXTERNAL_VALKEY_HOST=cache.validation.invalid
  EXTERNAL_VALKEY_KEY_PREFIX=groovemap:
)
check_external() {
  local command=(env "${external_stores[@]}" docker compose --profile '*' --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml)
  local compose_file
  for compose_file in "$@"; do
    command+=(-f "$compose_file")
  done
  "${command[@]}" config --quiet
}
check_external docker-compose.external-postgres.yml
check_external docker-compose.external-valkey.yml
check_external docker-compose.external-postgres.yml docker-compose.external-valkey.yml

# The shared-monitoring overlay renders alone and after the external-store overlays (the lux shape is
# an external PostgreSQL with shared monitoring), with syntax-only endpoints: a service still
# depending on an omitted monitoring service, or a required SHARED_* variable, fails here.
shared_monitoring=(
  SHARED_VICTORIA_METRICS_URL=http://metrics.validation.invalid:8428
  SHARED_VICTORIA_TRACES_URL=http://traces.validation.invalid:10428
)
check_shared() {
  env "${shared_monitoring[@]}" "${external_stores[@]}" docker compose --profile '*' --env-file config/validation.env \
    -f docker-compose.yml -f docker-compose.prod.yml "$@" -f docker-compose.shared-monitoring.yml config --quiet
}
check_shared
check_shared -f docker-compose.external-postgres.yml
check_shared -f docker-compose.external-postgres.yml -f docker-compose.external-valkey.yml

# The profile is what keeps a bare `docker compose up` safe on first load, so assert both
# sides: absent by default, present when enabled, for the base and the production overlay.
musicbrainz_services=(extractor-musicbrainz brainzgraphinator brainztableinator)

check_profile() {
  local command=(docker compose --env-file config/validation.env)
  local compose_file service
  for compose_file in "$@"; do
    command+=(-f "$compose_file")
  done
  local without with
  without=$("${command[@]}" config --services)
  with=$("${command[@]}" --profile musicbrainz config --services)
  for service in "${musicbrainz_services[@]}"; do
    if grep -qx "$service" <<<"$without"; then
      echo "check-compose: $service must not start without the musicbrainz profile" >&2
      return 1
    fi
    if ! grep -qx "$service" <<<"$with"; then
      echo "check-compose: $service is missing with the musicbrainz profile" >&2
      return 1
    fi
  done
}

check_profile docker-compose.yml
check_profile docker-compose.yml docker-compose.prod.yml

# The homelab skill's example overrides must merge onto the production stack and pass the
# override check `just deploy` runs (scripts/deploy_helpers.py override-check).
# Examples named override-external-*.yml attach the external-store services, so they render on
# top of both external-store overlays (with the syntax-only settings above); override-shared-*.yml
# attach the monitoring clients, so they render on top of the shared-monitoring overlay.
check_override_example() {
  local stack=(docker compose --profile '*' --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml)
  if [[ "$(basename "$1")" == override-external-* ]]; then
    stack=(env "${external_stores[@]}" "${stack[@]}" -f docker-compose.external-postgres.yml -f docker-compose.external-valkey.yml)
  elif [[ "$(basename "$1")" == override-shared-* ]]; then
    stack=(env "${shared_monitoring[@]}" "${stack[@]}" -f docker-compose.shared-monitoring.yml)
  fi
  local before after output status=0
  before="$(mktemp)"
  after="$(mktemp)"
  "${stack[@]}" config --format json >"$before"
  "${stack[@]}" -f "$1" config --format json >"$after"
  if ! output=$(uv run --quiet python scripts/deploy_helpers.py override-check "$before" "$after" 2>&1); then
    echo "check-compose: $1 does not pass the override check:" >&2
    echo "$output" >&2
    status=1
  fi
  rm -f "$before" "$after"
  return "$status"
}

for example in skills/groovemap-homelab/assets/override-*.yml; do
  if [[ "$(basename "$example")" == override-external-* ]]; then
    check_external docker-compose.external-postgres.yml docker-compose.external-valkey.yml "$example"
  elif [[ "$(basename "$example")" == override-shared-* ]]; then
    env "${shared_monitoring[@]}" docker compose --profile '*' --env-file config/validation.env -f docker-compose.yml \
      -f docker-compose.prod.yml -f docker-compose.shared-monitoring.yml -f "$example" config --quiet
  else
    check_compose docker-compose.yml docker-compose.prod.yml "$example"
  fi
  check_override_example "$example"
done
