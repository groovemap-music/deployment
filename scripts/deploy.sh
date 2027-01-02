#!/usr/bin/env bash
# One command from a fresh Docker host to a fully loaded GrooveMap: `bash scripts/deploy.sh`
# (or `just deploy`, which runs the same script). Needs only Docker, git and python3 >= 3.10.
#
# Phase 1 starts the stack without the musicbrainz profile and waits until the Discogs import
# has finished (scripts/discogs_import_status.py --wait). Phase 2 sets COMPOSE_PROFILES=musicbrainz
# in .env and brings the MusicBrainz path up. Every step is idempotent: re-running after an
# interruption or a reboot resumes the wait, and once the profile is enabled a run only
# reconciles the stack. A deployment that already runs the MusicBrainz path keeps it.
#
# Host-specific settings (reverse-proxy labels and networks, data on another disk, restart
# policies) go in an untracked docker-compose.override.yml. When it exists, every Compose call
# and the gate add it last, after it passes the override check.
#
# PostgreSQL and Valkey are the stack's own containers unless .env sets GROOVEMAP_POSTGRES or
# GROOVEMAP_VALKEY to external. Then every Compose call adds that store's overlay
# (docker-compose.external-*.yml) after the production overlay, the gate adds it the same way,
# and its read-only store-check one-shot must pass before anything starts. Likewise
# GROOVEMAP_MONITORING=shared adds docker-compose.shared-monitoring.yml after them: the stack then
# runs no Grafana, VictoriaMetrics, VictoriaTraces, node-exporter or cAdvisor of its own.
#
# The decisions (preflight minimums, Neo4j and PostgreSQL sizing, the override check, .env edits, endpoints)
# live in scripts/deploy_helpers.py, which runs on the distro's own python3 (stdlib only). This starts containers, so it is operator-run only and never part
# of `just check`.
#
# Exit codes: 0 done (or phase 1 started with --no-wait), 1 a step failed, 2 bad arguments,
# 3 preflight, an existing .env that pins only some images, the store settings or an external
# store's check stopped before changing anything,
# or the override check or the PostgreSQL data check (the data volume's major differs from the
# image's, docs/postgres-upgrade.md) stopped before the stack started, 130 interrupted while waiting (the
# import keeps running in Docker; re-run to resume).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# The command the user typed, so help, resume and status hints can be pasted back as they are.
# `just deploy` sets DEPLOY_INVOKED_AS; running the script directly leaves it unset.
INVOKED_AS="${DEPLOY_INVOKED_AS:-bash scripts/deploy.sh}"
MIN_PYTHON="3.10"
DEFAULT_INTERVAL=300
OVERRIDE=docker-compose.override.yml
MUSICBRAINZ_SERVICES=(extractor-musicbrainz brainzgraphinator brainztableinator)

usage() {
  cat <<EOF
Usage: $INVOKED_AS [options]

Installs GrooveMap on this Docker host, or picks up where an earlier run stopped.
Checks the host, creates .env and secrets/, sizes Neo4j and PostgreSQL for this machine,
starts the stack, waits for the Discogs import (about 22 hours on the measured host), then starts
MusicBrainz.
Host-specific settings in docker-compose.override.yml, if present, are checked and applied.

Options:
  --dev                 use the base development stack instead of the production overlay
  --no-wait             start phase 1 and exit; re-run later to continue
  --no-admin            do not offer to create the first admin account
  --admin-email EMAIL   create the first admin with this email (asks for the password)
  -p, --project-name N  Compose project name (default: COMPOSE_PROJECT_NAME or this directory)
  --interval SECONDS    seconds between import status checks while waiting (default 300)
  -y, --yes             accepted for compatibility; deploy no longer asks anything on arm64
  --force               go ahead even below the memory and disk minimums
  -h, --help            show this help

Exit codes: 0 done, 1 a step failed, 2 bad arguments, 3 stopped by the host, store, override
or PostgreSQL data checks, 130 interrupted while waiting (the import keeps running; re-run to resume).
EOF
}

usage_error() {
  echo "deploy: $1" >&2
  echo "Run '$INVOKED_AS --help' for the options." >&2
  exit 2
}

mode=prod
wait_for_import=1
offer_admin=1
assume_yes=0
force=0
project=""
admin_email=""
interval=$DEFAULT_INTERVAL

while (($#)); do
  case "$1" in
    --dev) mode=dev ;;
    --no-wait) wait_for_import=0 ;;
    --no-admin) offer_admin=0 ;;
    -y | --yes) assume_yes=1 ;;
    --force) force=1 ;;
    -p | --project-name | --admin-email | --interval)
      (($# >= 2)) && [[ -n "$2" ]] || usage_error "$1 needs a value"
      case "$1" in
        -p | --project-name) project="$2" ;;
        --admin-email) admin_email="$2" ;;
        --interval) interval="$2" ;;
      esac
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *) usage_error "unknown option: $1" ;;
  esac
  shift
done
[[ "$interval" =~ ^[1-9][0-9]*$ ]] || usage_error "--interval must be a whole number of seconds above zero"

if [[ -n "${DEPLOY_PYTHON:-}" ]]; then
  read -r -a PYTHON <<<"$DEPLOY_PYTHON"
elif command -v uv >/dev/null 2>&1; then
  PYTHON=(uv run --no-project --python ">=$MIN_PYTHON" --quiet python)
else
  PYTHON=(python3)
fi

if ! "${PYTHON[@]}" -c "import sys; sys.exit(sys.version_info < tuple(map(int, '$MIN_PYTHON'.split('.'))))" >/dev/null 2>&1; then
  found="$("${PYTHON[@]}" -c 'import platform; print(platform.python_version())' 2>/dev/null || true)"
  echo "deploy: Python $MIN_PYTHON or newer is needed (${PYTHON[*]}: ${found:-not found})." >&2
  echo "Install python3 $MIN_PYTHON+ (Debian 12 and Ubuntu 22.04 ship it), or point DEPLOY_PYTHON at one." >&2
  exit 1
fi

helper() { "${PYTHON[@]}" scripts/deploy_helpers.py "$@"; }

say() { printf '\n==> %s\n' "$*"; }
note() { printf '    %s\n' "$@"; }
indent() { sed 's/^/    /'; }

# The command that continues from here, with every option that changes what it does.
resume_command() {
  local -a command
  read -r -a command <<<"$INVOKED_AS"
  [[ "$mode" == dev ]] && command+=(--dev)
  [[ -n "$project" ]] && command+=(--project-name "$project")
  ((assume_yes)) && command+=(--yes)
  ((force)) && command+=(--force)
  ((offer_admin)) || command+=(--no-admin)
  ((interval == DEFAULT_INTERVAL)) || command+=(--interval "$interval")
  local quoted
  printf -v quoted '%q ' "${command[@]}"
  printf '%s' "${quoted% }"
}

status_command() {
  local command=("${PYTHON[@]}" scripts/discogs_import_status.py)
  [[ "$INVOKED_AS" == "just deploy" ]] && command=(just discogs-import-status)
  [[ -n "$project" ]] && command+=(-p "$project")
  [[ "$mode" == prod ]] && command+=(--prod)
  [[ -f "$OVERRIDE" ]] && command+=(-f "$OVERRIDE")
  local quoted
  printf -v quoted '%q ' "${command[@]}"
  printf '%s' "${quoted% }"
}

stack_name() { [[ "$mode" == prod ]] && echo "production stack" || echo "development stack"; }

# --- 1. host checks --------------------------------------------------------------------

say "Checking this host for the GrooveMap $(stack_name)"
preflight_args=(--mode "$mode")
((assume_yes)) && preflight_args+=(--yes)
((force)) && preflight_args+=(--force)
status=0
helper preflight "${preflight_args[@]}" || status=$?
if ((status == 3)); then
  exit 3
elif ((status != 0)); then
  echo "deploy: the host checks failed unexpectedly (exit $status)" >&2
  exit 1
fi

# --- 2. configuration ------------------------------------------------------------------

say "Preparing configuration"
if [[ -f .env ]]; then
  # A .env deploy did not write may hold only the operator's own lines (a port the preflight said
  # to move, say) and no image pins. env-init's in-place merge adds what it lacks and keeps every
  # line already there. A .env with only some pins is an older one: stop and name the command,
  # since env-init would also move the pins it has (helper env-images).
  status=0
  helper env-images || status=$?
  if ((status == 0)); then
    note ".env already exists; keeping it."
  elif ((status == 10)); then
    note ".env has no image digests yet: completing it from .env.example with the reviewed ones;"
    note "every line already in it stays as it is."
    "${PYTHON[@]}" scripts/env-init.py | indent
  elif ((status == 3)); then
    exit 3
  else
    echo "deploy: the .env image check failed unexpectedly (exit $status)" >&2
    exit 1
  fi
else
  note "No .env yet: creating one from .env.example with the reviewed image digests."
  "${PYTHON[@]}" scripts/env-init.py | indent
fi
# Where PostgreSQL and Valkey live. Checked before secrets/ is filled: an external store's
# credentials are the operator's, and create-secrets.sh must not invent them.
store_args=(--mode "$mode")
[[ -n "$project" ]] && store_args+=(--project-name "$project")
status=0
helper stores "${store_args[@]}" || status=$?
if ((status == 3)); then
  exit 3
elif ((status != 0)); then
  echo "deploy: the store settings check failed unexpectedly (exit $status)" >&2
  exit 1
fi
store_files=()
store_checks=()
while read -r file service; do
  [[ -n "$file" ]] || continue
  store_files+=("$file")
  # The shared-monitoring overlay has no check one-shot.
  if [[ -n "$service" ]]; then
    store_checks+=("$service")
  fi
done < <(helper store-files)
stack_container="$(helper stack-container)"
# The stack's own postgres container, or neo4j when PostgreSQL is external (helper stack-container).
stack_running() { [[ -n "$(docker ps -q --filter "name=^${stack_container}\$")" ]]; }

if [[ "$mode" == prod ]]; then
  note "Creating any missing secrets in secrets/ (existing ones are never replaced):"
  # An existing secret is never regenerated: the bootstrap skips it, and this refuses to go on if
  # one still came out different (a restored host keeps the keys its data was written with).
  secrets_snapshot="$(mktemp)"
  "${PYTHON[@]}" scripts/recovery_manifest.py snapshot "$secrets_snapshot"
  # The bootstrap stops (exit 3) on a secrets.example/ placeholder, whose value is public, and on a
  # file it cannot make 0600; deploy stops with it.
  secrets_status=0
  bash scripts/create-secrets.sh | indent || secrets_status=$?
  if ((secrets_status == 0)); then
    "${PYTHON[@]}" scripts/recovery_manifest.py verify "$secrets_snapshot" || secrets_status=$?
  fi
  rm -f "$secrets_snapshot"
  ((secrets_status == 0)) || exit "$secrets_status"
  helper configure --mode prod
else
  note "The development stack uses the fixed local credentials and sizes in docker-compose.yml;"
  note "no database secrets or sizing to write. It does need its own API signing secret and encryption key in .env:"
  status=0
  helper app-secrets || status=$?
  ((status == 0)) || exit "$status"
fi

# The files every Compose call names, in order. The external-store overlays come right after the
# production overlay, then the shared-monitoring one; the gate reads the same GROOVEMAP_* settings
# and adds them itself.
files=(docker-compose.yml)
gate=("${PYTHON[@]}" scripts/discogs_import_status.py)
[[ -n "$project" ]] && gate+=(--project-name "$project")
if [[ "$mode" == prod ]]; then
  files+=(docker-compose.prod.yml)
  gate+=(--prod)
fi
files+=(${store_files[@]+"${store_files[@]}"})
compose_with() {
  compose=(docker compose)
  [[ -n "$project" ]] && compose+=(--project-name "$project")
  local file
  for file in "$@"; do
    compose+=(-f "$file")
  done
}
compose_with "${files[@]}"
# Compose reads docker-compose.override.yml by itself only when no -f is given, so name it, last.
stack_without_override=("${compose[@]}")
if [[ -f "$OVERRIDE" ]]; then
  files+=("$OVERRIDE")
  compose_with "${files[@]}"
  gate+=(-f "$OVERRIDE")
fi
# A bare `docker compose` must use these files too: on the production stack it would otherwise
# start the development stack with its fixed, public credentials, and with an external store or
# shared monitoring the local stores or monitoring too. So keep COMPOSE_FILE in .env equal to them
# whenever they include the production overlay or any other overlay. On the development stack
# with no overlay this removes only a COMPOSE_FILE deploy wrote.
helper compose-file "${files[@]}"

# The override may add host-specific settings, but not swap an image, flip the musicbrainz
# profile, rename a container or publish a data-tier port: compare Compose's renders without and
# with it, every profile included.
check_override() {
  local before after status=0
  before="$(mktemp)"
  after="$(mktemp)"
  if "${stack_without_override[@]}" --profile '*' config --format json >"$before" &&
    "${compose[@]}" --profile '*' config --format json >"$after"; then
    helper override-check "$before" "$after" || status=$?
  else
    echo "deploy: docker compose could not read the stack with $OVERRIDE (see above)" >&2
    status=3
  fi
  rm -f "$before" "$after"
  return "$status"
}

if [[ -f "$OVERRIDE" ]]; then
  say "Checking your host-specific settings in $OVERRIDE"
  status=0
  check_override || status=$?
  if ((status == 3)); then
    exit 3
  elif ((status != 0)); then
    echo "deploy: the override check failed unexpectedly (exit $status)" >&2
    exit 1
  fi
fi

# One render of the whole stack (every profile, override included) serves the disk check and the
# search for MusicBrainz-only volumes below. If Compose cannot render, both fall back safely.
RENDERED="$(mktemp)"
trap 'rm -f "$RENDERED"' EXIT
render_ok=0
"${compose[@]}" --profile '*' config --format json >"$RENDERED" && render_ok=1

# Free space is judged on the disk behind each data volume, so it waits for the render that
# includes the override (and .env, which Compose needs to render at all). If Compose cannot
# render, every volume is assumed to be on Docker's data root.
disk_check() {
  local args=() status=0
  ((force)) && args+=(--force)
  if ((render_ok)); then
    helper disk-check "$RENDERED" ${args[@]+"${args[@]}"} || status=$?
  else
    echo "deploy: docker compose could not render the stack; assuming the data is on Docker's data root" >&2
    helper disk-check ${args[@]+"${args[@]}"} || status=$?
  fi
  return "$status"
}

say "Checking free disk space behind the data volumes"
status=0
disk_check || status=$?
if ((status == 3)); then
  exit 3
elif ((status != 0)); then
  echo "deploy: the disk check failed unexpectedly (exit $status)" >&2
  exit 1
fi

# The postgres this run starts must be able to open the data directory it mounts: a PostgreSQL
# server cannot start on another major's data, and `just env-init` moves POSTGRES_IMAGE to the
# reviewed major. Judged on the same render (POSTGRES_DATA_VOLUME and the override applied), before
# anything starts; an external PostgreSQL is its administrator's.
say "Checking that PostgreSQL can open its data volume"
data_check_args=(--mode "$mode")
((render_ok)) && data_check_args+=("$RENDERED")
status=0
helper postgres-data-check "${data_check_args[@]}" || status=$?
if ((status == 3)); then
  exit 3
elif ((status != 0)); then
  echo "deploy: the PostgreSQL data check failed unexpectedly (exit $status)" >&2
  exit 1
fi

# An external store is verified by its read-only store-check one-shot before anything starts or
# is decided: unreachable, too old, wrongly configured or pooled by transaction, it stops here, so
# the stack never starts against it and MusicBrainz is never enabled on a guess.
if ((${#store_checks[@]})); then
  say "Checking the external stores"
  note "Each check only reads (scripts/store-check-*.sh); nothing starts until every one passes."
  check_output="$(mktemp)"
  trap 'rm -f "$RENDERED" "$check_output"' EXIT
  # A stack that already runs holds some of the server's connections; the check counts them as headroom.
  running_flag=()
  stack_running && running_flag=(-e STORE_CHECK_STACK_RUNNING=1)
  for service in "${store_checks[@]}"; do
    # The output is kept to tell a host that does not resolve (the check container is not on the
    # store's network) from a refusal by the server itself.
    if ! "${compose[@]}" run --rm --no-deps -T ${running_flag[@]+"${running_flag[@]}"} "$service" 2>&1 | tee "$check_output"; then
      echo "deploy: $service refused the external store (see above); nothing was started or changed" >&2
      if ((render_ok)); then
        helper store-check-failure "${service#store-check-}" "$check_output" "$RENDERED" || true
      fi
      exit 3
    fi
  done
fi

# --- 3. where are we? ------------------------------------------------------------------

# Evidence that MusicBrainz already ran here is MusicBrainz-exclusive only: its containers, a volume
# no other service mounts, or a loader_extraction_latch row for it. Phase 1 itself creates
# musicbrainz_data (the API mounts it read-only), so that volume proves nothing. When the evidence
# cannot be read, this says no and the Discogs gate decides.
musicbrainz_present() {
  local filters=() service name volumes exclusive key
  for service in "${MUSICBRAINZ_SERVICES[@]}"; do
    filters+=(--filter "name=^groovemap-${service}$")
  done
  [[ -n "$(docker ps -a -q "${filters[@]}")" ]] && return 0
  if ((render_ok)) && exclusive="$(helper musicbrainz-volumes "$RENDERED")" && [[ -n "$exclusive" ]]; then
    name="$(helper project-name ${project:+--project-name "$project"})"
    volumes="$(docker volume ls --filter "label=com.docker.compose.project=$name" --format '{{.Label "com.docker.compose.volume"}}')"
    while IFS= read -r key; do
      grep -qx "$key" <<<"$volumes" && return 0
    done <<<"$exclusive"
  fi
  stack_running && helper musicbrainz-latch -- "${compose[@]}" && return 0
  return 1
}


if helper profile-enabled; then
  phase=reconcile
  reason="MusicBrainz is already enabled in .env (COMPOSE_PROFILES), so this run only brings the stack up to date."
elif musicbrainz_present; then
  phase=enable
  reason="This host already ran MusicBrainz (its containers, MusicBrainz-only volumes or its loader latch row), so MusicBrainz stays on."
elif stack_running && "${gate[@]}" >/dev/null 2>&1; then
  phase=enable
  reason="The Discogs import has already finished, so MusicBrainz goes next."
else
  phase=first-load
  reason=""
fi

# --- 4. the stack ----------------------------------------------------------------------

# `up --wait` exits 1 for any unhealthy container, and a MusicBrainz dump the loaders refused leaves
# brainzgraphinator unhealthy until the next dump (docs/maintenance.md#a-refused-musicbrainz-dump). Say which container it is, and how to bring up the rest.
start_stack() {
  local rc=0 name unhealthy services quoted
  "${compose[@]}" up -d --wait || rc=$?
  ((rc == 0)) && return 0
  name="$(helper project-name ${project:+--project-name "$project"} 2>/dev/null || true)"
  unhealthy="$(docker ps --filter health=unhealthy ${name:+--filter "label=com.docker.compose.project=$name"} \
    --format '{{.Label "com.docker.compose.service"}}' 2>/dev/null || true)"
  if [[ -n "$unhealthy" ]]; then
    services="${unhealthy//$'\n'/ }"
    {
      echo ""
      echo "deploy: these containers are unhealthy, which is why the start exited $rc: $services"
      if [[ " $services " == *" brainzgraphinator "* ]]; then
        echo "  brainzgraphinator goes unhealthy when it refuses a MusicBrainz dump (for example a withdrawal share above"
        echo "  the limit). Nothing restarts it and it clears with the next dump that is applied in full; the rest of the"
        echo "  stack is not affected. docs/maintenance.md#a-refused-musicbrainz-dump explains the refusal and how to clear it. To start everything else:"
        local -a rest=()
        while IFS= read -r name; do
          [[ -n "$name" ]] && rest+=("$name")
        done < <("${compose[@]}" config --services 2>/dev/null | grep -vxF "$unhealthy" || true)
        if ((${#rest[@]})); then
          printf -v quoted '%q ' "${compose[@]}" up -d --wait --no-deps "${rest[@]}"
          printf '    %s\n' "${quoted% }"
        fi
      fi
      echo "  Why a container is unhealthy: ${compose[*]} logs <service>"
    } >&2
  fi
  return "$rc"
}

enable_musicbrainz() {
  helper enable-profile
  # The shell environment outranks .env for Compose; keep an exported value in step.
  if [[ -n "${COMPOSE_PROFILES+set}" ]] && ! [[ ",${COMPOSE_PROFILES}," == *",musicbrainz,"* ]]; then
    export COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}musicbrainz"
  fi
}

if [[ "$phase" != first-load ]]; then
  say "Picking up where things stand"
  note "$reason"
  [[ "$phase" == enable ]] && enable_musicbrainz
  say "Starting the full GrooveMap stack, MusicBrainz included"
  note "Containers that are already running and unchanged are left alone."
  start_stack
else
  say "Phase 1 of 2: starting GrooveMap without MusicBrainz"
  note "MusicBrainz waits until the Discogs import has finished; the two must not load at once."
  note "The first start downloads several GB of images, which can take a few minutes."
  start_stack

  if ((!wait_for_import)); then
    say "Phase 1 is running"
    note "The Discogs import is under way in Docker. It took about 22 hours on the measured"
    note "host, longer on a smaller or emulated host. To check on it:"
    note "" "  $(status_command)" ""
    note "When you want to continue (any time; it waits if the import is still going):"
    note "" "  $(resume_command)"
  else
    say "Waiting for the Discogs import to finish"
    note "GrooveMap is downloading the monthly Discogs dump (~11 GB) and loading about 34 million"
    note "records into PostgreSQL and Neo4j. On the measured host this took about 22 hours;"
    note "expect longer on a smaller or emulated host."
    note "" "A status line appears every $interval seconds, and MusicBrainz starts on its own once the"
    note "import is done. It is safe to press Ctrl-C or close this terminal: the import keeps"
    note "running in Docker, and running this again picks up where it left off:"
    note "" "  $(resume_command)" ""
    status=0
    "${gate[@]}" --wait --interval "$interval" || status=$?
    if ((status == 130)); then
      say "Stopped waiting; the Discogs import is still running in Docker"
      note "Continue any time with:" "" "  $(resume_command)"
      exit 130
    elif ((status != 0)); then
      echo "deploy: the Discogs import status check failed (exit $status)" >&2
      exit 1
    fi
    say "Phase 2 of 2: the Discogs import has finished, starting MusicBrainz"
    enable_musicbrainz
    start_stack
  fi
fi

# --- 5. endpoints and the first admin --------------------------------------------------

# The console's session cookie is Secure, so over plain http on a LAN host sign-in silently
# fails. Say so before the console URL is printed; on an interactive "yes", recreate only
# `dashboard` with the same project and files as the rest of the run.
console_sign_in() {
  [[ "$mode" == prod ]] || return 0
  local quoted status=0
  printf -v quoted '%q ' "${compose[@]}" up -d --wait --no-deps dashboard
  helper console-http --mode "$mode" --recreate-command "${quoted% }" || status=$?
  if ((status == 10)); then
    say "Recreating the console with the Secure cookie off"
    "${compose[@]}" up -d --wait --no-deps dashboard
  elif ((status != 0)); then
    echo "deploy: the console sign-in check failed (exit $status)" >&2
    exit 1
  fi
}

console_sign_in

say "Your GrooveMap"
helper endpoints --mode "$mode"

admin_command() {
  local quoted
  printf -v quoted '%q ' "${compose[@]}" exec api catalog-admin-setup --email "${1:-you@example.com}"
  printf '%s' "${quoted% }"
}

create_admin() {
  if ((!offer_admin)); then
    return 0
  fi
  if [[ -z "$admin_email" ]]; then
    local listing
    if listing="$("${compose[@]}" exec -T api catalog-admin-setup --list 2>/dev/null)" && [[ "$listing" == *'@'* ]]; then
      note "An admin account already exists. To add another: $(admin_command)"
      return 0
    fi
    if ! [[ -t 0 && -t 1 ]]; then
      note "To create the first admin account (it asks for a password): $(admin_command)"
      return 0
    fi
    read -r -p "    Email for the first admin account (Enter to skip): " admin_email
    if [[ -z "$admin_email" ]]; then
      note "Skipped. Create it later with: $(admin_command)"
      return 0
    fi
  fi
  say "Creating the admin account $admin_email"
  note "Choose a password of at least 8 characters; it is not echoed."
  if ! "${compose[@]}" exec api catalog-admin-setup --email "$admin_email"; then
    note "That did not work. Try again later with: $(admin_command "$admin_email")"
  fi
}

create_admin

if [[ "$phase" == first-load ]] && ((!wait_for_import)); then
  say "Phase 1 started. Re-run '$(resume_command)' to continue to MusicBrainz."
else
  say "GrooveMap is up with Discogs loaded and MusicBrainz enabled. Re-run '$(resume_command)' any time to bring it up to date."
fi
