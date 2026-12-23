#!/bin/sh
# Thin wrapper for the rabbitmq container.
# Reads /run/secrets/rabbitmq_username and /run/secrets/rabbitmq_password and
# sets RABBITMQ_DEFAULT_USER / RABBITMQ_DEFAULT_PASS before delegating to the
# official RabbitMQ entrypoint. This is needed because RabbitMQ does not
# natively support the Docker _FILE secret convention.
# Only the production overlay runs this wrapper, and it removes the base file's
# development values, so a missing or empty secret file stops the container
# instead of letting it start with some other credential.
set -e

# Sets secret_value from the file at $1, or exits when it is missing, unreadable or empty.
require_secret() {
  if [ ! -r "$1" ]; then
    echo "rabbitmq-entrypoint: $1 is missing or unreadable; refusing to start without it" >&2
    exit 1
  fi
  secret_value="$(cat "$1")"
  case "$secret_value" in
    *[![:space:]]*) ;;
    *)
      echo "rabbitmq-entrypoint: $1 is empty; refusing to start without it" >&2
      exit 1
      ;;
  esac
}

require_secret /run/secrets/rabbitmq_username
RABBITMQ_DEFAULT_USER="$secret_value"
require_secret /run/secrets/rabbitmq_password
RABBITMQ_DEFAULT_PASS="$secret_value"
export RABBITMQ_DEFAULT_USER RABBITMQ_DEFAULT_PASS

exec docker-entrypoint.sh "$@"
