#!/bin/sh
# Thin wrapper for the neo4j container.
# Reads /run/secrets/neo4j_password and sets NEO4J_AUTH before delegating
# to the official Neo4j entrypoint. This is needed because Neo4j does not
# natively support the Docker _FILE secret convention.
# Only the production overlay runs this wrapper, and it removes the base file's
# development NEO4J_AUTH, so a missing or empty secret file stops the container
# instead of letting it start with some other password.
set -e

secret=/run/secrets/neo4j_password
if [ ! -r "$secret" ]; then
  echo "neo4j-entrypoint: $secret is missing or unreadable; refusing to start without the neo4j password" >&2
  exit 1
fi
password="$(cat "$secret")"
case "$password" in
  *[![:space:]]*) ;;
  *)
    echo "neo4j-entrypoint: $secret is empty; refusing to start without the neo4j password" >&2
    exit 1
    ;;
esac

NEO4J_AUTH="neo4j/$password"
export NEO4J_AUTH

exec /startup/docker-entrypoint.sh "$@"
