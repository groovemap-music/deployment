# Monitoring guide

This guide covers observation of a running GrooveMap Compose environment. The
deployment repository defines health checks and topology; application metrics,
alerts, and logging behavior are owned by the corresponding source repository.

## Safe first checks

The following commands are read-only against the running environment:

```bash
docker compose ps
docker compose config --services
docker compose logs --tail=100
docker compose logs --tail=100 api
```

For one read-only summary of the whole deployment, run `just status` (or
`python3 scripts/status.py`): per service installed, healthy, importing or waiting on the
Discogs gate, the store and monitoring decisions resolved with Compose's shell-over-`.env`
precedence, and each running image against the reviewed release table. A present but empty shell
variable selects the Compose default; it does not fall through to `.env`. Services that are
external or shared appear as such rather than missing. Exit 0 means the state was determined, 2
that it could not be. After a production
`just deploy`, plain `docker compose` commands in the checkout follow the files it keeps in
`COMPOSE_FILE`, so they see the same stack.

Add timestamps when correlating events:

```bash
docker compose logs --timestamps --since=30m
```

Interactive log following is useful during an incident, but it remains attached
until interrupted:

```bash
docker compose logs --follow --timestamps api
```

## Health endpoints

The base configuration publishes these probes:

| Service | Endpoint |
| --- | --- |
| Operations console | <http://localhost:8003/health> |
| Catalog API | <http://localhost:8005/health> |
| Graph explorer | <http://localhost:8007/health> |
| Neo4j HTTP | <http://localhost:7474> |
| RabbitMQ management | <http://localhost:15672> |
| Grafana | <http://localhost:3000/api/health> |
| VictoriaMetrics | <http://localhost:8428/health> |

Compose also evaluates container-native checks for PostgreSQL, Neo4j,
RabbitMQ, Valkey, the exporters and telemetry backends that ship a probe, and
every long-running application. The schema initializer has no healthcheck: it
is a one-shot job, and dependents wait for it to exit successfully. Use
`docker compose ps` as the canonical summary of those checks.

## Dependency inspection

Only run `exec` probes when the target environment and credentials are
approved. These examples do not intentionally mutate data:

```bash
docker compose exec postgres pg_isready -U groovemap -d groovemap
docker compose exec neo4j sh -c 'NEO4J_PASSWORD="$(cat /run/secrets/neo4j_password)"; export NEO4J_PASSWORD; exec cypher-shell -u neo4j "RETURN 1"'
docker compose exec rabbitmq rabbitmq-diagnostics -q ping
docker compose exec valkey sh -c 'VALKEYCLI_AUTH="$(cat /run/secrets/valkey_password)"; export VALKEYCLI_AUTH; exec valkey-cli ping'
```

The neo4j and valkey lines read the production overlay's mounted secrets inside
the container and hand them to the client in its environment (`NEO4J_PASSWORD`,
`VALKEYCLI_AUTH`). Never pass a password as `cypher-shell -p` or `valkey-cli -a`:
a process's arguments are readable by every local user (`ps`,
`/proc/<pid>/cmdline`), its environment only by its owner and root. The stack's
own healthchecks follow the same rule. Do not print file-backed secrets.

## Queue monitoring

RabbitMQ's management interface at <http://localhost:15672> shows queue depth
and consumer count. Its message-rate charts are empty by design: the broker runs
with the management metrics collector disabled (ADR 0017), so publish and
acknowledgement rates come from the `rabbitmq_prometheus` endpoint instead
(the operations console's live view, the broker-wide rates on the Grafana
Infrastructure dashboard, or
`curl 'http://127.0.0.1:15692/metrics/detailed?family=queue_coarse_metrics&family=queue_delivery_metrics&family=queue_exchange_metrics'`).
A useful incident snapshot records:

| Queue | Messages | Consumers | Publish rate | Ack rate | Observation time |
| --- | ---: | ---: | ---: | ---: | --- |
| Example queue | 1,234 | 2 | 45.2/s | 45.1/s | ISO-8601 timestamp |

A growing queue with no consumers is usually a consumer health or dependency
problem. A growing queue with active consumers may instead indicate throughput
pressure. Correlate queue state with the relevant service logs before taking
action.

## Database observation

For PostgreSQL, monitor connection count, long-running queries, lock waits,
storage, WAL growth, and checkpoint behavior. For Neo4j, monitor heap,
page-cache pressure, transaction duration, query latency, and storage. Keep
queries read-only unless a separately reviewed runbook authorizes mutation.

The source repositories own query-specific diagnostics:

- [`catalog-api`](https://github.com/groovemap-music/catalog-api) for API query
  and authentication behavior;
- [`discogs-graph-enricher`](https://github.com/groovemap-music/discogs-graph-enricher)
  and [`musicbrainz-graph-enricher`](https://github.com/groovemap-music/musicbrainz-graph-enricher)
  for Neo4j consumers;
- [`discogs-sql-loader`](https://github.com/groovemap-music/discogs-sql-loader)
  and [`musicbrainz-sql-loader`](https://github.com/groovemap-music/musicbrainz-sql-loader)
  for PostgreSQL consumers.

## Metrics, dashboards, and the OpenTelemetry backend

Application and infrastructure metrics are collected by an OpenTelemetry
collector, stored in VictoriaMetrics, and visualised in Grafana at
<http://localhost:3000>. Traces take the same collector and are stored in
VictoriaTraces, read back through the Tempo datasource in the same Grafana. The pipeline, the port map, the instrumentation
conventions, and the canonical metric catalog live in
[Observability](observability.md).

With `GROOVEMAP_MONITORING=shared` this stack runs no Grafana, VictoriaMetrics,
VictoriaTraces, node-exporter or cAdvisor: the collector writes to the shared ones
and GrooveMap's dashboards live in the shared Grafana, every query scoped to
`service_namespace="groovemap"`. Look there, at `GRAFANA_URL`, instead of
<http://localhost:3000>; there is no local Grafana login. See
[Shared monitoring](homelab.md#shared-monitoring) and
[Shared Grafana](observability.md#shared-grafana).

## Operations console and analytics

The operations console is published at <http://localhost:8003> in the base
configuration. Its implementation and alert behavior belong to
[`operations-console`](https://github.com/groovemap-music/operations-console).
The dashboard service reads history from `VICTORIA_METRICS_URL` (in-network
`victoria-metrics`, 90d retention) and builds its Grafana and trace deep links on
`GRAFANA_URL` and `TRACES_URL`; the base file defaults both to
<http://localhost:3000>. The console's server-side Grafana calls use
`GRAFANA_API_URL` (`http://grafana:3000`, in-network); in production only `GRAFANA_URL`
must be the browser-reachable address. In shared mode the console reads
VictoriaMetrics, VictoriaTraces and Grafana at the `SHARED_*` URLs and shows those
services as Shared in Platform Health. The optional alerts token is the
`grafana_viewer_token` secret, created on whichever Grafana evaluates GrooveMap's
alerts (see [maintenance](maintenance.md#grafana-viewer-token-for-the-console)).
Precomputed analytics behavior belongs to
[`analytics-engine`](https://github.com/groovemap-music/analytics-engine).

## Incident snapshot

Before restarting or stopping anything, capture:

```bash
docker compose ps > compose-ps.txt
docker compose logs --timestamps --since=1h > compose-last-hour.log
docker compose config > compose-rendered.yaml
```

Treat the rendered configuration and logs as potentially sensitive. Store and
share them according to the incident's data-handling requirements, then remove
local copies when no longer needed.

Record at least:

- observation time and timezone;
- environment name;
- exact service image digests;
- unhealthy or restarting containers;
- first observed error and correlated dependency errors;
- queue depth and consumer state;
- disk and memory pressure;
- any approved actions and their outcomes.

## Changes require approval

Restarting services, scaling consumers, clearing queues or caches, running
migrations, changing image digests, and invoking `just smoke`, `just down`, or
`just performance` all change environment state. Diagnose first, then obtain
operator approval for the exact action and target.
