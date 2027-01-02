#!/usr/bin/env bash
# Bootstrap the secrets/ directory for production deployment.
# Run this once on the host before starting docker-compose.prod.yml.
#
# Usage: bash scripts/create-secrets.sh
#
# Behaviour:
#   - Skips files that already exist (idempotent — safe to re-run). It never overwrites,
#     rotates or deletes an existing secret: on a host being recovered, restore secrets/
#     from the encrypted bundle first (docs/maintenance.md#recovery-bundle). The one
#     exception is valkey_exporter_passwords.json, rebuilt from valkey_password.txt.
#   - Stops (exit 3) before writing anything when a file in secrets/ still holds a
#     secrets.example/ placeholder (your-...-here): that value is public, in this repository.
#     secrets.example/ documents each file's format; it is never copied into secrets/.
#   - Stops (exit 3) before writing anything when a secret it generates exists but is empty: a
#     generated secret is never empty, so the file is left from a run that failed to generate it.
#   - Generates every random value with python3 (its secrets module), which deploy already needs,
#     and stops (exit 1) without writing the file when a generator fails or prints nothing.
#   - Sets secrets/ to mode 700 and every regular file in it to 600, the ones it found as
#     well as the ones it wrote. A symlinked secret is left alone (its target lives elsewhere).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECRETS_DIR="$ROOT/secrets"

# GROOVEMAP_MONITORING (the shell, then .env, as Compose reads it), through the same reader deploy
# uses (scripts/stores.py). An unreadable or unknown value stops here rather than guessing.
monitoring_mode() {
  python3 - "$ROOT/scripts/stores.py" "$ROOT/.env" <<'PY'
import importlib.util, os, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("groovemap_stores", sys.argv[1])
stores = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = stores
spec.loader.exec_module(stores)
try:
    print(stores.read_stores(stores.read_env(Path(sys.argv[2])), os.environ).monitoring)
except stores.StoreConfigError as error:
    sys.exit(f"create-secrets: {error}")
PY
}
monitoring="$(monitoring_mode)"

# An install that already ran has its own keys; only then is a secret created below "new in this release".
existing_install=0
[ -e "$SECRETS_DIR/jwt_secret_key.txt" ] && existing_install=1

mkdir -p "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"

# A folder copied from secrets.example/ (cp -r) holds world-readable files, and the refusal below
# tells the user to write the real values into those same files: so make them private first, even
# when this run is about to stop. Only regular files: chmod would follow a symlink to its target.
for path in "$SECRETS_DIR"/* "$SECRETS_DIR"/.[!.]*; do
  [ -f "$path" ] && [ ! -L "$path" ] && chmod 600 "$path"
done

# The secrets.example/ placeholders all read your-<what>-here. A file still holding one was copied
# from that public directory, so its "secret" is known to anyone who can read this repository.
PLACEHOLDER='your-[a-z0-9-]+-here'
# Rebuilt from valkey_password.txt below on every run, so a placeholder copy of it is replaced, and
# the source file is checked like every other.
DERIVED="valkey_exporter_passwords.json"

placeholder_files() {
  local path
  for path in "$SECRETS_DIR"/* "$SECRETS_DIR"/.[!.]*; do
    [ -f "$path" ] || continue
    [ "$(basename "$path")" = "$DERIVED" ] && continue
    if LC_ALL=C grep -Eiq -- "$PLACEHOLDER" "$path"; then
      echo "secrets/$(basename "$path")"
    fi
  done
}
placeholders="$(placeholder_files)"
if [ -n "$placeholders" ]; then
  {
    echo "create-secrets: these files still hold a placeholder from secrets.example/, which is public:"
    printf '%s\n' "$placeholders" | sed 's/^/  /'
    echo "Nothing was written. secrets.example/ only documents each file's format: never copy it into secrets/."
    echo "If no stack has run with these files yet, delete each one above that this script generates, so the re-run"
    echo "writes a random value; for one you supply (an API key, an external store's login), write the real value,"
    echo "or leave an optional one empty."
    echo "If a stack already ran with one of them, its store was set up with it, and replacing the file alone locks"
    echo "the stack out. Safe to delete and re-run: jwt_secret_key, insights_internal_secret, discogs_trigger_token,"
    echo "musicbrainz_trigger_token, valkey_password. Change the password inside the store first (commands in"
    echo "docs/maintenance.md#store-passwords): postgres_password, neo4j_password, rabbitmq_password,"
    echo "embedding_pipeline_password, grafana_admin_password. Do not delete encryption_master_key while Discogs is"
    echo "linked or anyone uses two-factor sign-in (docs/maintenance.md#the-encryption-key)."
  } >&2
  exit 3
fi

# The files this script fills with a generated random value. None of them is ever empty, so an
# empty one was written by a run whose generator failed (earlier versions ran `openssl rand`, which
# on a host without openssl wrote 0 bytes and said "created"). Skipping it would leave it empty
# forever, and the service that reads it then fails far from the cause, so stop here, before
# anything is written.
# Grafana's admin password is only generated when this stack runs its own Grafana.
GENERATED=(jwt_secret_key.txt encryption_master_key.txt postgres_password.txt rabbitmq_password.txt
  neo4j_password.txt valkey_password.txt insights_internal_secret.txt embedding_pipeline_password.txt
  discogs_trigger_token.txt musicbrainz_trigger_token.txt)
[ "$monitoring" = shared ] || GENERATED+=(grafana_admin_password.txt)
empty_generated_files() {
  local name
  for name in "${GENERATED[@]}"; do
    # -f follows a symlink: an empty target is just as empty to the service that reads it.
    if [ -f "$SECRETS_DIR/$name" ] && [ ! -s "$SECRETS_DIR/$name" ]; then
      echo "secrets/$name"
    fi
  done
}
empties="$(empty_generated_files)"
if [ -n "$empties" ]; then
  {
    echo "create-secrets: these generated secrets exist but are empty, so an earlier run failed to generate them:"
    printf '%s\n' "$empties" | sed 's/^/  /'
    echo "Nothing was written. Delete each file above and re-run: the re-run writes a random value."
  } >&2
  exit 3
fi

write_secret() {
  local name="$1"
  local value="$2"
  local path="$SECRETS_DIR/$name"
  if [ -e "$path" ] || [ -L "$path" ]; then
    echo "[skip] $name already exists"
  else
    (umask 077 && printf '%s' "$value" >"$path")
    chmod 600 "$path"
    echo "[ok]   $name created"
  fi
}

# Generated passwords use [A-Za-z0-9] only. Base64 output can contain "/" and "+", which
# neo4j rejected as a password, and which would also need percent-encoding wherever a
# password is embedded in a URL or key=value connection string (AMQP, Postgres, Valkey)
# or handed to a client through a shell (cypher-shell, valkey-cli). 36 characters of a 62-symbol
# alphabet is about 214 bits, above the 192 bits of the previous 24 random bytes.
random_password() {
  python3 -c 'import secrets, string; a = string.ascii_letters + string.digits; print("".join(secrets.choice(a) for _ in range(36)), end="")'
}

# 32 random bytes as 64 lowercase hex characters (the JWT signing key, the insights secret).
random_hex() {
  python3 -c 'import secrets; print(secrets.token_hex(32), end="")'
}

# 32 random bytes as URL-safe base64 (the HKDF master encryption key).
random_urlsafe_key() {
  python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end="")'
}

# write_secret for a generated value: runs the generator (the arguments after the name) only when
# the file is missing, and writes nothing when it fails or prints nothing. A failed command inside
# "$(...)" passed as an argument does not stop a set -e script, so without this check its empty
# output became the secret.
write_generated_secret() {
  local name="$1"
  shift
  local value
  if [ -e "$SECRETS_DIR/$name" ] || [ -L "$SECRETS_DIR/$name" ]; then
    echo "[skip] $name already exists"
    return
  fi
  if ! value="$("$@")" || [ -z "$value" ]; then
    echo "create-secrets: could not generate $name (\`$*\` failed or printed nothing); it was not written." >&2
    echo "Check that python3 runs on this host (python3 --version), then re-run." >&2
    exit 1
  fi
  write_secret "$name" "$value"
}

# Like write_secret, but always rewritten: the content is derived from another
# secret, so a stale copy would disagree with its source.
write_derived_secret() {
  local name="$1"
  local value="$2"
  local path="$SECRETS_DIR/$name"
  rm -f "$path"
  (umask 077 && printf '%s' "$value" >"$path")
  chmod 600 "$path"
  echo "[ok]   $name derived"
}

# JWT secret key (hex, 32 bytes = 64 hex chars)
write_generated_secret "jwt_secret_key.txt" random_hex

# HKDF master encryption key (derives OAuth + TOTP keys)
write_generated_secret "encryption_master_key.txt" random_urlsafe_key

# Resend API key — required for prod email delivery; get from https://resend.com/api-keys
# When empty, password reset links are logged instead of emailed.
write_secret "resend_api_key.txt" "${RESEND_API_KEY:-}"

# NLQ (natural-language query) provider API key — optional, feature is off by
# default (NLQ_ENABLED unset). The file must exist regardless: docker-compose.prod.yml
# declares it as a file-backed secret for the api service, and compose refuses to
# create the container when the source file is missing.
write_secret "nlq_api_key.txt" "${NLQ_API_KEY:-}"

# PostgreSQL credentials
write_secret "postgres_username.txt" "groovemap"
write_generated_secret "postgres_password.txt" random_password

# RabbitMQ credentials
write_secret "rabbitmq_username.txt" "groovemap"
write_generated_secret "rabbitmq_password.txt" random_password

# Neo4j password
write_generated_secret "neo4j_password.txt" random_password

# Valkey password (requirepass — see scripts/valkey-entrypoint.sh)
write_generated_secret "valkey_password.txt" random_password

# valkey-exporter's password file. oliver006/redis_exporter reads
# --redis.password-file as a JSON map of Redis URI to password; the URI must equal
# REDIS_ADDR in docker-compose.yml. Derived from valkey_password.txt (whether just
# created or already present) and refreshed on every run.
VALKEY_EXPORTER_ADDR="redis://valkey:6379"
write_derived_secret "valkey_exporter_passwords.json" \
  "$(python3 -c 'import json, sys; print(json.dumps({sys.argv[1]: open(sys.argv[2]).read()}), end="")' \
    "$VALKEY_EXPORTER_ADDR" "$SECRETS_DIR/valkey_password.txt")"

# Shared secret gating /api/internal/insights/* — MUST match between api and
# insights (both read the same secrets/insights_internal_secret.txt file).
write_generated_secret "insights_internal_secret.txt" random_hex

# Bearer tokens for the extractors' POST /trigger, one per extractor. Each is shared only by that
# extractor (TRIGGER_TOKEN_FILE) and catalog-api (EXTRACTOR_<SOURCE>_TRIGGER_TOKEN_FILE). An existing
# install gets them here, on its next `just deploy` or `just secrets-bootstrap`; nothing is rotated.
if [ "$existing_install" = 1 ]; then
  for token in discogs_trigger_token.txt musicbrainz_trigger_token.txt; do
    if [ ! -e "$SECRETS_DIR/$token" ] && [ ! -L "$SECRETS_DIR/$token" ]; then
      echo "[new]  $token is new in this release: recreate catalog-api and its extractor to pick it up"
    fi
  done
fi
write_generated_secret "discogs_trigger_token.txt" random_hex
write_generated_secret "musicbrainz_trigger_token.txt" random_hex

# Grafana admin password. docker-compose.prod.yml disables anonymous access and
# reads this file via GF_SECURITY_ADMIN_PASSWORD__FILE, so without it the
# dashboards have no reachable login. With shared monitoring this stack runs no
# Grafana, so there is no local admin to give a password: nothing is written
# (an existing file from an earlier local deployment is left alone, never deleted).
if [ "$monitoring" = shared ]; then
  echo "[skip] grafana_admin_password.txt: Grafana is shared (GROOVEMAP_MONITORING=shared); this stack runs no Grafana of its own"
else
  write_generated_secret "grafana_admin_password.txt" random_password
fi

# Grafana Viewer service-account token for the console's alerts — optional. The
# file must exist regardless (docker-compose.prod.yml mounts it for the dashboard
# service); empty content means alerts are off, with no note. Create the token per
# docs/maintenance.md (on the shared Grafana when monitoring is shared), then write
# it to the file or re-run with GRAFANA_VIEWER_TOKEN set.
write_secret "grafana_viewer_token.txt" "${GRAFANA_VIEWER_TOKEN:-}"

# Embedding pipeline login (ADR 0013's 2026-09-24 amendment) — a member of
# database-schema's NOLOGIN embedding_pipeline group role, never the
# postgres_username superuser above. This only creates the credential file;
# scripts/provision-embedding-pipeline-login.sh grants the actual database role.
write_secret "embedding_pipeline_username.txt" "embedding_pipeline"
write_generated_secret "embedding_pipeline_password.txt" random_password

# Every regular file, including the ones skipped above and any the operator wrote (an external
# store's login or CA), ends owner-read-only. A symlink is not followed: its target lives outside
# secrets/ and is managed where it lives.
loose=()
linked=()
for path in "$SECRETS_DIR"/* "$SECRETS_DIR"/.[!.]*; do
  if [ -L "$path" ]; then
    linked+=("$(basename "$path")")
  elif [ -f "$path" ]; then
    chmod 600 "$path" 2>/dev/null || loose+=("$(basename "$path")")
  fi
done
if [ "${#loose[@]}" -gt 0 ]; then
  {
    echo "create-secrets: could not make these files owner-read-only (0600); they are not owned by $(id -un):"
    printf '  secrets/%s\n' "${loose[@]}"
    echo "Give them to the deploying user (sudo chown $(id -u):$(id -g) <file>), then re-run."
  } >&2
  exit 3
fi

echo ""
echo "✅ secrets/ is ready. Every file in it is owner-read-only (chmod 600)."
if [ "${#linked[@]}" -gt 0 ]; then
  echo "   Symlinks left as they are (set their targets to 0600 yourself): ${linked[*]}"
fi
echo "   Never commit secrets/ to version control."
