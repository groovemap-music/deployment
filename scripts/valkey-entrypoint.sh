#!/bin/sh
# Thin wrapper for the valkey container.
# Reads /run/secrets/valkey_password and appends --requirepass to the
# valkey-server arguments before delegating to the official Valkey entrypoint.
# This is needed because Valkey does not natively support the Docker _FILE
# secret convention. Without this, prod valkey runs unauthenticated even
# though every other prod data store gets a _FILE-secret credential.
# Only the production overlays run this wrapper, so a missing or empty secret
# file stops the container: it never starts without a password, and never
# with `--requirepass ""`.
set -e

secret=/run/secrets/valkey_password
if [ ! -r "$secret" ]; then
  echo "valkey-entrypoint: $secret is missing or unreadable; refusing to start without the valkey password" >&2
  exit 1
fi
VALKEY_PASSWORD="$(cat "$secret")"
case "$VALKEY_PASSWORD" in
  *[![:space:]]*) ;;
  *)
    echo "valkey-entrypoint: $secret is empty; refusing to start without the valkey password" >&2
    exit 1
    ;;
esac

exec docker-entrypoint.sh "$@" --requirepass "$VALKEY_PASSWORD"
