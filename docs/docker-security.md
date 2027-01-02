# Docker Security Configuration

This document is for operators and reviewers of the GrooveMap Compose stack. It describes the container hardening, secret handling, and production overlay behavior that `docker-compose.yml` and `docker-compose.prod.yml` implement.

## Security Features

### 1. Non-Root User Execution

Every source-owned application image is assigned the configurable host UID/GID:

```yaml
user: "${UID:-1000}:${GID:-1000}"
```

- Default: UID=1000, GID=1000
- Customize by setting `UID` and `GID` environment variables
- Matches host user to avoid permission issues with volumes
- Third-party infrastructure images keep their image-defined user; Compose
  does not falsely override a UID their entrypoint may require
- **The one root exception: `data-volume-init`.** The extractor images create
  `/discogs-data` and `/musicbrainz-data` owned by 1000:1000, and a fresh named
  volume inherits that on first mount (Docker's copy-up), so an extractor running
  as any other host UID could not write its own volume (the hosted UID 1001 smoke
  failed on exactly this). `data-volume-init` is a one-shot that re-owns both
  volumes to `${UID}:${GID}`. It runs the already-pinned third-party `rabbitmq`
  image as `0:0` (no source-owned image runs as root), with `cap_drop: ALL` plus
  only `CHOWN` and `DAC_READ_SEARCH`, `no-new-privileges`, a read-only root and
  `network_mode: none`. `scripts/data-volume-init.sh` only changes the owner of
  entries whose owner or group differs: it never deletes, `chmod`s or rewrites
  contents, and it changes nothing when ownership already matches. The
  extractors mount the volumes with `nocopy`: without it, Docker re-applies the
  image directory's 1000:1000 ownership to a still-empty volume when the
  extractor container is created, undoing the init. Overlays that redeclare
  those mounts must use the long syntax with `nocopy: true`; Compose merges
  volumes by target, so a short-syntax entry silently drops it (a rendered-config
  test covers every supported overlay).

### 2. Capability Dropping

All source-owned application containers drop all Linux capabilities. The
collector and metrics/exporter containers do too; cAdvisor then adds back only
`DAC_READ_SEARCH` and `SYSLOG` for host filesystem and OOM observation.

```yaml
cap_drop:
  - ALL
```

This prevents containers from:

- Modifying network configuration
- Loading kernel modules
- Accessing raw sockets
- Other privileged operations

### 3. No New Privileges

Every service except RabbitMQ declares this option to prevent privilege
escalation:

```yaml
security_opt:
  - no-new-privileges:true
```

### 4. Read-Only Root Filesystem

Schema-init, API, every consumer, Dashboard, Explore, Insights, and the
embeddings job use read-only root filesystems with an explicit temporary
filesystem:

```yaml
read_only: true
tmpfs:
  - /tmp
```

- Prevents malicious writes to the container filesystem
- `/tmp` is mounted as tmpfs for temporary files
- Application data uses explicit volumes
- The two extractor containers are exceptions: they drop all capabilities and
  write their source-specific data/log volumes, but their root filesystems are
  not marked read-only in the current Compose contract

### 5. Health Checks

Health checks match what each image can execute. Application services use HTTP
probes, databases use native clients, Grafana and some exporters use HTTP, and
the distroless collector/trace images validate their own binaries or config.
For example:

```yaml
healthcheck:
  test: ["CMD", "curl", "-f", "http://localhost:8000/health"]
  interval: 30s
  timeout: 10s
  retries: 3
  start_period: 60s
```

### 6. Network Isolation

Services use a dedicated Docker network:

```yaml
networks:
  groovemap:
    driver: bridge
    ipam:
      config:
        - subnet: 172.20.0.0/16
```

### 7. Restart Policies (Production)

Production sets `restart: always` on every long-running service in `docker-compose.prod.yml`, so a
crashed container is restarted (with Docker's backoff between attempts) and comes back after a daemon
or host restart. The one-shot `schema-init`, `rabbitmq-dlq-policy-init`, `data-volume-init` and `embeddings` jobs keep the
base file's policy.

The overlay does not set `deploy.restart_policy`. Docker Compose lets it override `restart:`, and the
engine accepts a retry cap (`max_attempts`) only with `on-failure`, so `restart: always` together
with `max_attempts` fails at `docker compose up` with `maximum retry count can only be used with
'on-failure'` (observed on Compose 5.6.1). A test (`tests/deploy/test_docker_compose_prod.py`) keeps
both mechanisms from being combined. The fix relies on no minimum Compose version.

## Environment Variables

### Security-Sensitive Variables

These secrets are **never passed as plain environment variables in production**.
Instead, the production overlay mounts them at `/run/secrets/*` and services
read them through the `_FILE` convention. With this repository's local
Compose `file:` provider, the source files remain on the Docker host under the
untracked `secrets/` directory; they are not ephemeral Swarm secrets. See
[Production Secrets Setup](#production-secrets-setup) below.

| Secret                 | `_FILE` env var                     | Plain env var (dev only)       |
| ---------------------- | ----------------------------------- | ------------------------------ |
| RabbitMQ password      | `RABBITMQ_PASSWORD_FILE`            | `RABBITMQ_PASSWORD`            |
| RabbitMQ username      | `RABBITMQ_USERNAME_FILE`            | `RABBITMQ_USERNAME`            |
| PostgreSQL password    | `POSTGRES_PASSWORD_FILE`            | `POSTGRES_PASSWORD`            |
| PostgreSQL username    | `POSTGRES_USERNAME_FILE`            | `POSTGRES_USERNAME`            |
| Neo4j password         | (via entrypoint wrapper)            | `NEO4J_AUTH`                   |
| JWT secret key         | `JWT_SECRET_KEY_FILE`               | `JWT_SECRET_KEY`               |
| Encryption master key  | `ENCRYPTION_MASTER_KEY_FILE`        | `ENCRYPTION_MASTER_KEY`        |
| Resend API key         | `RESEND_API_KEY_FILE`               | `RESEND_API_KEY`               |
| NLQ API key            | `NLQ_API_KEY_FILE`                  | `NLQ_API_KEY`                  |
| Valkey password        | `VALKEY_PASSWORD_FILE`              | `VALKEY_PASSWORD`              |
| Insights internal key  | `INSIGHTS_INTERNAL_SECRET_FILE`     | `INSIGHTS_INTERNAL_SECRET`     |
| Grafana admin password | `GF_SECURITY_ADMIN_PASSWORD__FILE`  | `GF_SECURITY_ADMIN_PASSWORD`   |
| Grafana viewer token   | `GRAFANA_TOKEN_FILE`                | (none; read only from a file)  |
| Embedding pipeline login | `EMBEDDING_PIPELINE_POSTGRES_USERNAME_FILE` / `EMBEDDING_PIPELINE_POSTGRES_PASSWORD_FILE` | `EMBEDDING_PIPELINE_POSTGRES_USERNAME` / `EMBEDDING_PIPELINE_POSTGRES_PASSWORD` |

The Dashboard holds no RabbitMQ credential: it reads queue metrics from the broker's unauthenticated `rabbitmq_prometheus` endpoint (`RABBITMQ_PROMETHEUS_URL`) on the internal network. The catalog API keeps the credentials above for its AMQP connection, including the dead-letter queue purge; it no longer calls the management API.

Plain env vars work in development. The production overlay (`docker-compose.prod.yml`) switches to the `_FILE` convention automatically. The shared secret-loading implementation is owned by [`python-libraries`](https://github.com/groovemap-music/python-libraries).

### User Configuration

Set these to match your host user:

```dotenv
UID=1000
GID=1000
```

Use the output of `id -u` and `id -g` for the values in the untracked `.env`
copied from `.env.example`; `UID` is read-only in common shells.

## Production Secrets Setup

### 8. Runtime Secrets via `docker-compose.prod.yml`

The production overlay mounts secrets at `/run/secrets/<name>`. Secret values
are not embedded in container environment variables or normal
`docker inspect` output, but the backing files are written to the Docker host's
untracked `secrets/` directory. Protect, rotate, and remove those files through
the approved host secret-management process.

**Step 1 — Generate secrets** (idempotent, skips existing files):

```bash
bash scripts/create-secrets.sh
```

This creates `secrets/` (mode `700`) with one file per secret (mode `600`), and sets every
file already there to `600` as well. It stops with exit 3, writing nothing, while any file
still holds a `secrets.example/` placeholder (`your-...-here`): those values are public. It
also stops with exit 3 when a secret it generates exists but is empty (left by a failed earlier
run: delete it and re-run), and with exit 1, without writing the file, when python3 fails to
generate a value.

| File | Value or generation method |
| --- | --- |
| `jwt_secret_key.txt` | 64 random hex characters (32 bytes) |
| `encryption_master_key.txt` | URL-safe base64 of 32 random bytes |
| `resend_api_key.txt` | Optional Resend API key; empty disables delivery |
| `nlq_api_key.txt` | Optional NLQ provider API key; empty unless enabled |
| `postgres_username.txt` | `groovemap` |
| `postgres_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `rabbitmq_username.txt` | `groovemap` |
| `rabbitmq_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `neo4j_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `valkey_password.txt` | 36 random `[A-Za-z0-9]` characters |
| `valkey_exporter_passwords.json` | Derived from `valkey_password.txt` by `scripts/create-secrets.sh` on every run: `{"redis://valkey:6379": "<password>"}` |
| `insights_internal_secret.txt` | 64 random hex characters (32 bytes); shared by API and insights |
| `grafana_admin_password.txt` | 36 random `[A-Za-z0-9]` characters; required because production disables anonymous access |
| `grafana_viewer_token.txt` | Optional Grafana Viewer service-account token (`GRAFANA_VIEWER_TOKEN`); empty turns the console's alerts off |
| `embedding_pipeline_username.txt` | `embedding_pipeline` |
| `embedding_pipeline_password.txt` | 36 random `[A-Za-z0-9]` characters; the embedding pipeline's own least-privilege login |

Use `secrets.example/` as a reference for each file's format and generation command.
Never copy it into `secrets/`: delete a copied file so the script generates it, or write the
real value for one you supply.

**Step 2 — Start with production overlay**:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

**Neo4j note**: Neo4j does not natively support the `_FILE` convention. The production overlay overrides Neo4j's entrypoint with `scripts/neo4j-entrypoint.sh`, which reads `/run/secrets/neo4j_password` and sets `NEO4J_AUTH=neo4j/<password>` before delegating to the official Neo4j entrypoint.

**Wrapper secrets are required**: `scripts/neo4j-entrypoint.sh`, `scripts/valkey-entrypoint.sh` and `scripts/rabbitmq-entrypoint.sh` exit, and the container does not start, when a secret file they read is missing or empty. None of them falls back to a development credential or, for Valkey, to no password. The production overlay also removes, with `!reset null`, every plain development credential the base file sets next to a secret file (`JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, `NEO4J_AUTH` and so on), so `docker inspect` on a production container shows only the `*_FILE` paths.

**Valkey note**: Valkey does not natively support the `_FILE` convention either. The production overlay overrides Valkey's entrypoint with `scripts/valkey-entrypoint.sh`, which reads `/run/secrets/valkey_password` and appends `--requirepass <password>` before delegating to the official Valkey entrypoint. It also rebinds the published port to `127.0.0.1:6379` instead of the base file's `0.0.0.0:6379`, since Valkey is meant to be reached over the internal `groovemap` docker network by api/dashboard/insights, not from the host's public interfaces. The `valkey-exporter` authenticates with the same password, but `oliver006/redis_exporter` reads `REDIS_PASSWORD_FILE` (its `--redis.password-file`) as a JSON map of Redis URI to password rather than a plain password, so it reads the derived `valkey_exporter_passwords` secret instead. The map's URI must equal the base file's `REDIS_ADDR` for the exporter. The password stays out of the exporter's environment and out of the rendered Compose configuration.

### Running Securely

The commands below change environment state. Run them only after reviewing the
rendered configuration and obtaining approval for the exact target.

**Development**:

```bash
# Copy and configure environment
cp .env.example .env
# Edit .env to set UID/GID

# Run with security features
docker compose up -d
```

**Production**:

```bash
# 1. Generate secrets (first time only — safe to re-run)
just secrets-bootstrap

# 2. Start with production overlay (secrets + restart policies)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

## Security Best Practices

1. **Regular Updates**

   - Update base images regularly
   - Rebuild containers for security patches
   - Monitor for vulnerabilities with tools like Trivy

1. **Secrets Management**

   - Use `docker-compose.prod.yml` with `scripts/create-secrets.sh` for Docker Compose deployments
   - For Kubernetes, use Kubernetes Secrets or an external secrets operator
   - For cloud deployments, consider AWS Secrets Manager, Azure Key Vault, or HashiCorp Vault
   - Never use default passwords in production
   - Rotate secrets by the procedure in [maintenance.md](maintenance.md#secrets). Replacing the file and restarting is not a
     rotation for PostgreSQL, Neo4j or RabbitMQ: they read their password only when the data volume is created

1. **Monitoring**

   - Monitor container logs for suspicious activity
   - Set up alerts for health check failures
   - Track resource usage for anomalies

1. **Network Security**

   - Use TLS for all external connections
   - Restrict exposed ports to minimum required
   - Consider using reverse proxy (nginx, traefik) for services

## Verification

### Check Security Configuration

```bash
# Verify user execution (extractor runs as two services)
docker compose exec extractor-discogs id
docker compose exec extractor-musicbrainz id

# Check capabilities
docker inspect groovemap-extractor-discogs | jq '.[0].HostConfig.CapDrop'

# Verify read-only filesystem (the extractors are not read-only; see above)
docker compose exec api touch /test.txt  # Should fail

# Check security options
docker inspect groovemap-extractor-discogs | jq '.[0].HostConfig.SecurityOpt'
```

### Security Scanning

```bash
# Scan each promoted source-owned extractor image by its exact approved digest;
# the two Compose services do not share an image.
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
  aquasec/trivy image "${DISCOGS_INGESTION_IMAGE:?set the approved digest}"
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
  aquasec/trivy image "${MUSICBRAINZ_INGESTION_IMAGE:?set the approved digest}"

# Check for misconfigurations
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
  aquasec/trivy config .
```

## Troubleshooting

### Permission Issues

If you encounter permission errors:

1. Check UID/GID match your user:

   ```bash
   echo "Host: UID=$(id -u) GID=$(id -g)"
   docker compose exec service id
   ```

1. Volume permissions. This stack uses Docker named volumes, not a
   `./volumes/` directory. The ones the extractors write to are `discogs_data`
   and `musicbrainz_data`; the `data-volume-init` one-shot hands both to the
   service `UID:GID` on every `just deploy`, so no manual step is needed. (`/logs`
   is a UID-owned tmpfs, not a volume, so it needs no fix.) A manual `chown` is
   only for the case the init cannot reach: a volume you removed the init from
   through your own override, or inspecting one while the stack is down. Compose
   prefixes each name with the project name, which defaults to the checkout
   directory name (so `deployment_discogs_data`). Find the full name, check who
   owns it, and `chown` it to the service UID:GID with a one-off helper container:

   ```bash
   docker volume ls --filter name=discogs_data
   docker compose run --rm --no-deps --user 0 --entrypoint ls -v <full-volume-name>:/data data-volume-init -ln /data
   docker compose run --rm --no-deps --user 0 --entrypoint chown \
     -v <full-volume-name>:/data data-volume-init -R "$(id -u):$(id -g)" /data
   ```

   Use the `UID` and `GID` the stack runs with (default `1000:1000`; see
   `user:` in `docker-compose.yml`) if they differ from your own login.

### Read-Only Filesystem Errors

Some applications may need writable directories:

1. Add specific tmpfs mounts:

   ```yaml
   tmpfs:
     - /tmp
     - /run
     - /var/cache
   ```

1. Or use volumes for persistent data:

   ```yaml
   volumes:
     - app_cache:/app/.cache
   ```
