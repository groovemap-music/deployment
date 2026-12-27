# 🏛️ Architecture Overview

<div align="center">

**Detailed system architecture and component documentation for GrooveMap**

[🏠 Back to Main](../README.md) | [📚 Documentation Index](README.md)

</div>

## Overview

GrooveMap is built as a microservices platform that processes large-scale music data from Discogs and MusicBrainz and transforms it into queryable knowledge graphs and relational databases. The architecture emphasizes scalability, reliability, and performance.

## Core Services

### Service components

| Source repository | Compose service | Purpose | Stack port(s) |
| --- | --- | --- | --- |
| [`catalog-api`](https://github.com/groovemap-music/catalog-api) | `api` | User auth, graph queries, and sync triggers | 8004 and 8005 (published) |
| [`discogs-ingestion`](https://github.com/groovemap-music/discogs-ingestion) | `extractor-discogs` | Discogs XML extraction | 8000 (internal health) |
| [`musicbrainz-ingestion`](https://github.com/groovemap-music/musicbrainz-ingestion) | `extractor-musicbrainz` | MusicBrainz JSONL extraction | 8000 (internal health) |
| [`database-schema`](https://github.com/groovemap-music/database-schema) | `schema-init` | One-shot database schema initialization | — |
| [`discogs-graph-enricher`](https://github.com/groovemap-music/discogs-graph-enricher) | `graphinator` | Build the Discogs-backed Neo4j graph | 8001 (internal health) |
| [`discogs-sql-loader`](https://github.com/groovemap-music/discogs-sql-loader) | `tableinator` | Load Discogs data into PostgreSQL | 8002 (internal health) |
| [`graph-explorer`](https://github.com/groovemap-music/graph-explorer) | `explore` | Browser graph exploration application | 8006 and 8007 (published) |
| [`operations-console`](https://github.com/groovemap-music/operations-console) | `dashboard` | Runtime monitoring and administration | 8003 (published) |
| [`analytics-engine`](https://github.com/groovemap-music/analytics-engine) | `insights` | Precomputed analytics and music trends | 8008 and 8009 (internal) |
| [`mcp-server`](https://github.com/groovemap-music/mcp-server) | Not in this Compose stack | Expose catalog tools to AI assistants | stdio / streamable HTTP (from v0.4.0, HTTP off loopback refuses to start without `MCP_HTTP_TOKEN` or `MCP_HTTP_TOKEN_FILE`, and clients send it as a bearer token) |

### MusicBrainz Enrichment Services

| Source repository | Compose service | Purpose | Port(s) |
| --- | --- | --- | --- |
| [`musicbrainz-graph-enricher`](https://github.com/groovemap-music/musicbrainz-graph-enricher) | `brainzgraphinator` | Enrich the Neo4j graph with MusicBrainz metadata | 8001 (internal health) |
| [`musicbrainz-sql-loader`](https://github.com/groovemap-music/musicbrainz-sql-loader) | `brainztableinator` | Store MusicBrainz data in PostgreSQL | 8002 (internal health) |

### Infrastructure Components

| Component | Compose service | Purpose | Port(s) |
| --- | --- | --- | --- |
| RabbitMQ | `rabbitmq` | Message broker; management UI (15672) and Prometheus metrics (15692, loopback) | 5672, 15672, 15692 |
| Neo4j | `neo4j` | Graph database for relationships | 7474, 7687 |
| PostgreSQL | `postgres` | Relational database for analytics | 5433 (mapped) |
| Valkey | `valkey` | Cache for queries, sessions, and analytics | 6379 |
| VictoriaMetrics | `victoria-metrics` | Metrics store and Prometheus-compatible query API | 8428 (published in base; loopback in production) |
| VictoriaTraces | `victoria-traces` | Trace store and Tempo-compatible query API | 10428 (published in base; loopback in production) |
| OpenTelemetry Collector | `otel-collector` | OTLP ingest, infrastructure scrapes, and backend export | 4317, 4318, 8888, 13133 (internal) |
| Grafana | `grafana` | Provisioned metrics and trace dashboards | 3000 |
| PostgreSQL exporter | `postgres-exporter` | PostgreSQL metrics for the collector | 9187 (internal) |
| Valkey exporter | `valkey-exporter` | Valkey metrics for the collector | 9121 (internal) |
| cAdvisor | `cadvisor` | Per-container CPU, memory, network, and OOM metrics | 8080 (internal) |
| Node exporter | `node-exporter` | Host CPU, memory, load, and filesystem metrics | 9100 (internal) |
| DLQ policy initializer | `rabbitmq-dlq-policy-init` | One-shot: declares the catalog dead-letter queue size-cap policy | — |
| Data volume initializer | `data-volume-init` | One-shot: re-owns `discogs_data`, `musicbrainz_data` and `similar_artists_spool` to `${UID}:${GID}` for the extractors | — |

The `embeddings` service is a one-shot `analytics-engine` job in the `jobs` profile,
run monthly rather than started by `docker compose up`; see
[Maintenance](maintenance.md#monthly-embedding-refresh). The `similar-artists`
service is the same kind of job, run in nightly windows until the exact
similar-artist lists are done; see
[Maintenance](maintenance.md#nightly-similar-artists-job).

Compose service, hostname, container, exchange, and queue names are retained
compatibility identifiers. Canonical product and image identities come from
the source repository names. See the [complete identifier
map](dockerfile-standards.md#compatibility-identifiers).

### Persistent volumes

Compose owns named volumes for RabbitMQ (`rabbitmq_data`), PostgreSQL
(`postgres_data`, or `postgres19_data` after the [PostgreSQL 18 to 19
upgrade](postgres-upgrade.md); `POSTGRES_DATA_VOLUME` picks one), Valkey (`valkey_data`), Grafana (`grafana_data`),
VictoriaMetrics (`victoria_metrics_data`), and VictoriaTraces
(`victoria_traces_data`). Neo4j separates `neo4j_data`,
`neo4j_import`, and `neo4j_plugins`. The producers persist downloads in
`discogs_data` and `musicbrainz_data`; the API mounts both read-only. The
similar-artists job keeps its spool and checkpoints in `similar_artists_spool`
(explicit name `groovemap_similar_artists_spool`, so a scheduler outside this
project can mount it). `/logs`
in every service is a size-capped tmpfs owned by the runtime UID, not a
volume; logs are read with `docker compose logs`.

Removing a container does not remove these volumes. Any `down --volumes` or
volume replacement is a destructive, approval-gated operation with an explicit
backup/rollback decision.

## System Architecture Diagrams

### Data Pipeline

Shows the ingestion flow from Discogs and MusicBrainz data dumps through extraction, message distribution, and persistence into both databases.

```mermaid
graph TD
    S3[("🌐 Discogs S3<br/>Monthly Data Dumps<br/>~11.3GB XML")]
    MB[("🎵 MusicBrainz<br/>JSONL Dumps<br/>Twice Weekly")]
    SCHEMA[["database-schema<br/>Compose: schema-init"]]
    EXT_D[["discogs-ingestion<br/>Compose: extractor-discogs"]]
    EXT_MB[["musicbrainz-ingestion<br/>Compose: extractor-musicbrainz"]]
    RMQ{{"🐰 RabbitMQ 4.x<br/>Message Broker<br/>8 Fanout Exchanges"}}
    NEO4J[("🔗 Neo4j 2026<br/>Graph Database<br/>Relationships")]
    PG[("🐘 PostgreSQL 19<br/>Analytics DB<br/>Full-text Search")]
    GRAPH[["discogs-graph-enricher<br/>Compose: graphinator"]]
    TABLE[["discogs-sql-loader<br/>Compose: tableinator"]]
    BGRAPH[["musicbrainz-graph-enricher<br/>Compose: brainzgraphinator"]]
    BTABLE[["musicbrainz-sql-loader<br/>Compose: brainztableinator"]]

    SCHEMA -->|0. Create schemas| NEO4J
    SCHEMA -->|0. Create schemas| PG
    S3 -->|1a. Download & Parse XML| EXT_D
    MB -->|1b. Download & Parse JSONL| EXT_MB
    EXT_D -->|2a. 4 Discogs exchanges| RMQ
    EXT_MB -->|2b. 4 MB exchanges| RMQ
    RMQ -->|3a. Artists/Labels/Releases/Masters| GRAPH
    RMQ -->|3b. Artists/Labels/Releases/Masters| TABLE
    RMQ -->|3c. MB Artists/Labels/Release-Groups/Releases| BGRAPH
    RMQ -->|3d. MB Artists/Labels/Release-Groups/Releases| BTABLE
    GRAPH -->|4a. Build Graph| NEO4J
    TABLE -->|4b. Store Data| PG
    BGRAPH -->|4c. Enrich Nodes| NEO4J
    BTABLE -->|4d. Store MB Data| PG

    style S3 fill:#e1f5fe,stroke:#01579b,stroke-width:2px
    style MB fill:#e1f5fe,stroke:#01579b,stroke-width:2px
    style SCHEMA fill:#f9fbe7,stroke:#827717,stroke-width:2px
    style EXT_D fill:#ffccbc,stroke:#d84315,stroke-width:2px
    style EXT_MB fill:#ffccbc,stroke:#d84315,stroke-width:2px
    style RMQ fill:#fff3e0,stroke:#e65100,stroke-width:2px
    style NEO4J fill:#f3e5f5,stroke:#4a148c,stroke-width:2px
    style PG fill:#e8f5e9,stroke:#1b5e20,stroke-width:2px
    style GRAPH fill:#e0f2f1,stroke:#004d40,stroke-width:2px
    style TABLE fill:#fce4ec,stroke:#880e4f,stroke-width:2px
    style BGRAPH fill:#e0f2f1,stroke:#004d40,stroke-width:2px
    style BTABLE fill:#fce4ec,stroke:#880e4f,stroke-width:2px
```

### Service Communication

Shows how user-facing services interact with each other and with the storage layer at runtime.

```mermaid
graph TD
    NEO4J[("🔗 Neo4j 2026<br/>Graph Database")]
    PG[("🐘 PostgreSQL 19<br/>Analytics DB")]
    VALKEY[("🔴 Valkey<br/>Cache Layer")]

    EXPLORE[["graph-explorer<br/>Compose: explore"]]
    API[["catalog-api<br/>Compose: api"]]
    INSIGHTS[["analytics-engine<br/>Compose: insights"]]
    DASH[["operations-console<br/>Compose: dashboard"]]

    EXPLORE -.->|Proxy /api/*| API

    API -.->|User Accounts| PG
    API -.->|Graph Queries| NEO4J
    API -.->|OAuth State + Snapshots| VALKEY

    API -.->|Proxy /api/insights/*| INSIGHTS
    INSIGHTS -.->|Fetch /api/internal/*| API
    INSIGHTS -.->|Store Results| PG
    INSIGHTS -.->|Cache Results| VALKEY

    DASH -.->|Admin proxy| API
    DASH -.->|Stats| NEO4J
    DASH -.->|Stats| PG

    style NEO4J fill:#f3e5f5,stroke:#4a148c,stroke-width:2px
    style PG fill:#e8f5e9,stroke:#1b5e20,stroke-width:2px
    style VALKEY fill:#ffebee,stroke:#b71c1c,stroke-width:2px
    style EXPLORE fill:#e8eaf6,stroke:#283593,stroke-width:2px
    style API fill:#e3f2fd,stroke:#0d47a1,stroke-width:2px
    style INSIGHTS fill:#fff9c4,stroke:#f57f17,stroke-width:2px
    style DASH fill:#fce4ec,stroke:#880e4f,stroke-width:2px
```

### Dashboard Monitoring

Shows the Dashboard service's monitoring connections to pipeline services and infrastructure. The Dashboard monitors pipeline services grouped by source (Discogs and MusicBrainz). Its platform-health view also probes the API, Explore, and Insights health ports, Valkey, and the observability services, and its history views read VictoriaMetrics.

```mermaid
graph TD
    DASH[["operations-console<br/>Compose: dashboard"]]

    subgraph Discogs ["Discogs Pipeline"]
        EXT_D[["discogs-ingestion<br/>extractor-discogs"]]
        GRAPH[["discogs-graph-enricher<br/>graphinator"]]
        TABLE[["discogs-sql-loader<br/>tableinator"]]
    end

    subgraph MB ["MusicBrainz Pipeline"]
        EXT_MB[["musicbrainz-ingestion<br/>extractor-musicbrainz"]]
        BGRAPH[["musicbrainz-graph-enricher<br/>brainzgraphinator"]]
        BTABLE[["musicbrainz-sql-loader<br/>brainztableinator"]]
    end

    RMQ{{"🐰 RabbitMQ"}}
    NEO4J[("🔗 Neo4j")]
    PG[("🐘 PostgreSQL")]
    VALKEY[("🔴 Valkey")]

    DASH -.->|Monitor| EXT_D
    DASH -.->|Monitor| GRAPH
    DASH -.->|Monitor| TABLE
    DASH -.->|Monitor| EXT_MB
    DASH -.->|Monitor| BGRAPH
    DASH -.->|Monitor| BTABLE
    DASH -.->|Stats| RMQ
    DASH -.->|Stats| NEO4J
    DASH -.->|Stats| PG
    DASH -.->|Health ping| VALKEY

    style DASH fill:#fce4ec,stroke:#880e4f,stroke-width:2px
    style EXT_D fill:#ffccbc,stroke:#d84315,stroke-width:2px
    style EXT_MB fill:#ffccbc,stroke:#d84315,stroke-width:2px
    style GRAPH fill:#e0f2f1,stroke:#004d40,stroke-width:2px
    style TABLE fill:#fce4ec,stroke:#880e4f,stroke-width:2px
    style BGRAPH fill:#e0f2f1,stroke:#004d40,stroke-width:2px
    style BTABLE fill:#fce4ec,stroke:#880e4f,stroke-width:2px
    style RMQ fill:#fff3e0,stroke:#e65100,stroke-width:2px
    style NEO4J fill:#f3e5f5,stroke:#4a148c,stroke-width:2px
    style PG fill:#e8f5e9,stroke:#1b5e20,stroke-width:2px
    style VALKEY fill:#ffebee,stroke:#b71c1c,stroke-width:2px
```

### MCP Server Integration

Shows how the MCP server connects AI assistants to the knowledge graph through the API service.

```mermaid
graph LR
    AI["🤖 AI Assistant<br/>(Claude, Cursor, Zed)"]
    MCP[["mcp-server<br/>stdio / HTTP"]]
    API[["catalog-api<br/>Compose: api"]]

    NEO4J[("🔗 Neo4j")]
    PG[("🐘 PostgreSQL")]
    VALKEY[("🔴 Valkey")]

    AI <-->|MCP Protocol| MCP
    MCP -->|httpx| API
    API --- NEO4J & PG & VALKEY

    style AI fill:#e8eaf6,stroke:#283593,stroke-width:2px
    style MCP fill:#f3e5f5,stroke:#6a1b9a,stroke-width:2px
    style API fill:#e3f2fd,stroke:#0d47a1,stroke-width:2px
    style NEO4J fill:#f3e5f5,stroke:#4a148c,stroke-width:2px
    style PG fill:#e8f5e9,stroke:#1b5e20,stroke-width:2px
    style VALKEY fill:#ffebee,stroke:#b71c1c,stroke-width:2px
```

## Data Flow

### 1. Data Extraction Phase

**discogs-ingestion** (Compose service `extractor-discogs`) and
**musicbrainz-ingestion** (Compose service `extractor-musicbrainz`). ADR 0005
gave each source its own repository, image, and binary:

- **discogs-ingestion**: Downloads XML dumps from Discogs S3 bucket, high-performance XML parsing (20,000-400,000+ records/sec), SHA256 hash-based deduplication
- **musicbrainz-ingestion**: Downloads and verifies MusicBrainz JSON dumps (xz-compressed archives), parses their JSONL, extracts Discogs IDs from URL relationships, publishes to MusicBrainz-specific fanout exchanges
- Both publish JSON messages to per-data-type RabbitMQ fanout exchanges
- Each runs as a separate container with its own state markers

### 2. Message Distribution Phase

**RabbitMQ Fanout Exchanges** (8 total, one per data type per source, decoupled from consumers):

**Discogs exchanges** (4):

- `groovemap-discogs-artists`: Artist and band data
- `groovemap-discogs-labels`: Record label information
- `groovemap-discogs-releases`: Release records
- `groovemap-discogs-masters`: Master recording data

**MusicBrainz exchanges** (4):

- `groovemap-musicbrainz-artists`: MusicBrainz artist data with Discogs cross-references
- `groovemap-musicbrainz-labels`: MusicBrainz label data with Discogs cross-references
- `groovemap-musicbrainz-release-groups`: MusicBrainz release-group data with Discogs master cross-references
- `groovemap-musicbrainz-releases`: MusicBrainz release data with Discogs cross-references

Each consumer independently declares and binds its own queues to these exchanges.
Queues are named `{exchange_prefix}-{consumer}-{entity}` (for example
`groovemap-discogs-graphinator-artists`), and each has a `.dlx` dead-letter exchange and
`.dlq` dead-letter queue.

**Message Types**:

- `data` — Individual records with SHA256 hash
- `file_complete` — Sent per data type when a file finishes processing
- `extraction_complete` — Sent after a run finishes, only to the exchanges of the data types that run extracted (a full dump covers all four; a run that extracted one type signals only that type), carrying `started_at` timestamp and per-type record counts. It is scoped so that a single-type run cannot make a consumer purge the other types' rows' stale data. The deployment gate requires all four types' signals before the import counts as complete

```json
{
  "type": "data",
  "id": "<record_id>",
  "sha256": "<64-char hex hash>",
  ...entity-specific fields
}
```

See [Database Schema — Extractor Message Format](https://github.com/groovemap-music/database-schema) for detailed examples.

### 3. Data Persistence Phase

**discogs-graph-enricher** (Compose service `graphinator`, Neo4j):

- Consumes messages from all 4 queues
- Creates nodes: Artist, Label, Release, Master, Genre, Style, Person, Company, Medium, MediaFamily
- Builds relationships: BY, ON, MEMBER_OF, DERIVED_FROM, ISSUED_ON, CREDITED_TO, etc.
- On `extraction_complete`: deletes stub nodes (no `sha256` property) created by cross-type MERGE operations
- **Post-import computation** (after releases complete): Runs `compute_genre_style_stats()` to pre-compute aggregate properties on Genre and Style nodes (release_count, artist_count, label_count, style_count/genre_count, first_year). Uses `CALL {} IN TRANSACTIONS OF 1 ROWS` to process each node in its own transaction (avoids 120s timeout for mega-genres like Rock/Electronic). These properties replace expensive runtime traversals (~200M DB hits → 6 DB hits per query).

**discogs-sql-loader** (Compose service `tableinator`, PostgreSQL):

- Consumes messages from all 4 queues
- Stores JSONB documents in relational tables; always refreshes `updated_at`, only rewrites data when hash differs
- Creates indexes for fast queries
- On `extraction_complete`: purges stale rows where `updated_at < started_at`

See [Database Schema — Post-Extraction Cleanup](https://github.com/groovemap-music/database-schema) for details.

### 3b. MusicBrainz Enrichment Phase

**musicbrainz-graph-enricher** (Compose service `brainzgraphinator`, Neo4j):

- Consumes messages from 4 MusicBrainz queues (artists, labels, release-groups, releases)
- Enriches existing Discogs nodes with `mb_`-prefixed properties (type, gender, dates, area, disambiguation)
- Creates 8 new relationship edge types between Discogs-matched entities (COLLABORATED_WITH, TAUGHT, TRIBUTE_TO, FOUNDED, SUPPORTED, SUBGROUP_OF, RENAMED_TO, enriched MEMBER_OF)
- All MB-sourced edges carry `source: 'musicbrainz'` for provenance tracking
- Skips entities without a Discogs match — only enriches nodes already in the graph
- Idempotent: `MATCH...SET` for metadata, `MERGE` for edges — safe for re-import

**musicbrainz-sql-loader** (Compose service `brainztableinator`, PostgreSQL):

- Consumes messages from 4 MusicBrainz queues (artists, labels, release-groups, releases)
- Stores **all** MusicBrainz entities in the `musicbrainz` PostgreSQL schema — including entities without Discogs matches
- Records artist-to-artist relationships (collaborations, band membership, etc.)
- Stores external links (Wikipedia, Wikidata, AllMusic, Last.fm, IMDb)
- Idempotent via `ON CONFLICT DO UPDATE/NOTHING`

See [MusicBrainz Sync Guide](https://github.com/groovemap-music/musicbrainz-graph-enricher/blob/main/docs/musicbrainz-sync.md) for operational instructions.

### 4. Query and Analytics Phase

**API Service** (graph query endpoints):

- Interactive graph exploration (`/api/explore`, `/api/expand`)
- Trend analysis and pattern discovery (`/api/trends`)
- Entity autocomplete and node detail lookup (`/api/autocomplete`, `/api/node/{id}`)
- User collection and wantlist queries (`/api/user/collection`, `/api/user/wantlist`)
- Collection gap analysis (`/api/collection/gaps/label/{id}`, `/api/collection/gaps/artist/{id}`, `/api/collection/gaps/master/{id}`)
- Graph snapshot save/restore (`/api/snapshot`)

**API Service** (new feature endpoints):

- Path finder (`/api/path`)
- Unified full-text search (`/api/search`)
- Label DNA fingerprinting and comparison (`/api/label/{label_id}/dna`, `/api/label/{label_id}/similar`, `/api/label/dna/compare`)
- Taste fingerprint analytics (`/api/user/taste/*`)
- Time-travel filtering (`/api/explore/year-range`, `/api/explore/genre-emergence`, `before_year` parameter on `/api/expand`)
- Collection timeline evolution (`/api/user/collection/timeline`, `/api/user/collection/evolution`)
- Recommendation engine (`/api/recommend/similar/artist/{artist_id}` — find similar artists via shared genres/styles, `/api/recommend/explore/{entity_type}/{entity_id}` — explore-from-here discovery)
- Collaborator network (`/api/collaborators/{artist_id}` — artists sharing releases, with temporal breakdown)
- Collaboration network analysis (`/api/network/artist/{id}/collaborators` — multi-hop collaborator traversal, `/api/network/artist/{id}/centrality` — degree and collaboration centrality, `/api/network/cluster/{id}` — community detection via genre clustering)
- Genre tree hierarchy (`/api/genre-tree` — genre/style tree derived from release co-occurrence)
- Graph statistics (`/api/graph/stats` — aggregate node counts across all entity types)
- MusicBrainz enrichment status (`/api/enrichment/status` — coverage statistics for MB-enriched entities)
- MusicBrainz artist metadata (`/api/artist/{artist_id}/musicbrainz` — MB properties for a Discogs artist)
- MusicBrainz artist relationships (`/api/artist/{artist_id}/relationships` — MB-sourced edges)
- MusicBrainz artist external links (`/api/artist/{artist_id}/external-links` — Wikipedia, Wikidata, etc.)

**MCP Server** (AI assistant integration):

- Thin HTTP client that proxies all 16 tools through the API service — no direct database access
- Catalog tools: search, entity details (artist/label/release/genre/style), path finder, trends, graph stats, collaborators, genre tree, natural-language query, release lookup by provider identifier
- Delegated tools: recommendation-outcome recording and consent read/update, on the user's own behalf
- Transports: stdio (Claude Desktop, Cursor, Zed) or streamable-http (hosted)

**Insights Service** (precomputed analytics):

- Scheduled batch analytics fetched from API internal endpoints over HTTP (configurable interval, default: 24h)
- Top artists by graph centrality (`/api/insights/top-artists`)
- Genre trends by decade (`/api/insights/genre-trends`)
- Label longevity rankings (`/api/insights/label-longevity`)
- Monthly release anniversaries (`/api/insights/this-month`)
- Data completeness scores (`/api/insights/data-completeness`)
- Style atlas and style co-tags (`/api/insights/style-atlas`, `/api/insights/style-atlas/cotags`)
- Computation status monitoring (`/api/insights/status`)

**Why insights needs a shared secret** (`INSIGHTS_INTERNAL_SECRET`):

Insights holds no Neo4j credentials — it never connects to Neo4j (it holds only its own PostgreSQL and Valkey connections). Every request involving it makes two hops through the API service:

1. **Public hop** — a user calls `/api/insights/*` on the API, which proxies to the insights container.
2. **Internal hop** — insights computes its analytics by calling back to `/api/internal/insights/*` on the API, which runs the actual Neo4j aggregate queries.

The `internal` prefix on hop 2 is only a URL path: those routes live on the **same listener** as the public API, and the API is the one service intentionally exposed outside the stack. Without a credential, any internet client — or any other container on the compose network — could invoke the internal endpoints directly and run heavy, unauthenticated Neo4j aggregates, bypassing the public API's auth and rate limits. `INSIGHTS_INTERNAL_SECRET` is the service-to-service password that closes this: the API requires it on every `/api/internal/insights/*` call, and insights is the only other holder. Both services must therefore see the **same value** (in production, one Docker secret file mounted into both — see [configuration.md](configuration.md)). Network isolation alone was rejected as the boundary because a single compromised container would otherwise get unrestricted graph access; the shared secret is the defense-in-depth layer, provisioned like every other credential via `scripts/create-secrets.sh`.

**Explore Service** (static frontend):

- Serves the D3.js force-directed graph UI and Plotly.js trends frontend
- The browser sends same-origin `/api/*` requests to Explore, which proxies them to the **API service** (`API_BASE_URL`, port 8004)

**Dashboard Service**:

- Real-time WebSocket updates
- System health monitoring
- Queue metrics and processing rates
- Queue and health history read from VictoriaMetrics (up to the 90-day retention)
- Interactive visualizations

## Component Details

### discogs-ingestion and musicbrainz-ingestion (`extractor-*`)

**Responsibilities**:

- **discogs-ingestion**: Download XML dumps from S3, parse, deduplicate, publish to 4 fanout exchanges
- **musicbrainz-ingestion**: Parse JSONL dumps, extract Discogs IDs, publish to 4 fanout exchanges
- Validate checksums and metadata
- Track progress via version-specific state markers

**Key Features**:

- Async Rust with Tokio runtime
- 20,000-400,000+ records/sec processing (Discogs XML)
- Memory-efficient streaming parsers for both XML and JSONL
- Periodic update checks (configurable interval)
- Smart file completion tracking
- Automatic retry with exponential backoff
- Separate state markers per source: `.extraction_status_*.json` (Discogs) and `.mb_extraction_status_*.json` (MusicBrainz)

**Configuration**:

- `DISCOGS_ROOT` / `MUSICBRAINZ_ROOT`: Data storage directories
- `PERIODIC_CHECK_DAYS`: Update check interval
- `RABBITMQ_HOST`: RabbitMQ hostname
- `RABBITMQ_USERNAME`, `RABBITMQ_PASSWORD`: RabbitMQ auth credentials
- `DISCOGS_EXCHANGE_PREFIX` / `MUSICBRAINZ_EXCHANGE_PREFIX`: Exchange name prefix (defaults: `groovemap-discogs` and `groovemap-musicbrainz`)

Each source owns its own producer repository and image:
[`discogs-ingestion`](https://github.com/groovemap-music/discogs-ingestion) and
[`musicbrainz-ingestion`](https://github.com/groovemap-music/musicbrainz-ingestion).
See the matching README for details.

### Database schema initializer

**Responsibilities**:

- Create all Neo4j constraints and indexes on first run
- Create all PostgreSQL tables and indexes on first run
- Run as a one-shot init container before any other service starts
- All DDL uses `IF NOT EXISTS` — safe to re-run; it drops only objects a recorded decision has retired, always with `DROP ... IF EXISTS`

**Key Features**:

- Idempotent: re-running on an already-initialized database is a no-op
- Single source of truth for both Neo4j and PostgreSQL schema definitions
- Schema definitions are owned by the `database-schema` repository in
  [`src/groovemap_schema/neo4j.py`](https://github.com/groovemap-music/database-schema/blob/main/src/groovemap_schema/neo4j.py)
  and [`src/groovemap_schema/postgres.py`](https://github.com/groovemap-music/database-schema/blob/main/src/groovemap_schema/postgres.py)
- Parallel initialization: Neo4j and PostgreSQL schema creation run concurrently
- Exits 0 on success, 1 on any failure (so dependent services will not start)

**Configuration**:

- `NEO4J_HOST`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`: Neo4j connection
- `POSTGRES_HOST`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`, `POSTGRES_DATABASE`: PostgreSQL connection

See the [database-schema repository](https://github.com/groovemap-music/database-schema) for source and release details.

### discogs-graph-enricher (`graphinator`)

**Responsibilities**:

- Build Neo4j knowledge graph
- Create nodes and relationships
- Maintain graph indexes
- Handle schema evolution
- Pre-compute aggregate statistics on Genre/Style nodes after release import

**Key Features**:

- Automatic relationship detection
- Batch transaction processing
- Connection resilience with retry logic
- Smart consumer lifecycle management
- **Post-import aggregation**: `compute_genre_style_stats()` sets 5 pre-computed properties (release_count, artist_count, label_count, style_count/genre_count, first_year) on each Genre and Style node using `CALL {} IN TRANSACTIONS OF 1 ROWS`

**Configuration**:

- `NEO4J_HOST`: Neo4j hostname (wrapped as `bolt://<host>:7687`) or a full connection URI
- `NEO4J_USERNAME`, `NEO4J_PASSWORD`: Auth credentials
- `CONSUMER_CANCEL_DELAY`: Idle timeout before shutdown

See [Graphinator README](https://github.com/groovemap-music/discogs-graph-enricher/blob/main/graphinator/README.md) for details.

### discogs-sql-loader (`tableinator`)

**Responsibilities**:

- Store data in PostgreSQL
- Create and maintain indexes
- Handle JSONB documents
- Enable full-text search

**Key Features**:

- JSONB for flexible schema
- GIN indexes for fast queries
- Batch insert optimization
- Connection pool management

**Configuration**:

- `POSTGRES_HOST`: PostgreSQL host, optionally with an embedded port (`POSTGRES_PORT` otherwise, default 5432)
- `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`: Auth credentials
- `POSTGRES_DATABASE`: Database name

See [Tableinator README](https://github.com/groovemap-music/discogs-sql-loader/blob/main/tableinator/README.md) for details.

### Brainzgraphinator

**Responsibilities**:

- Enrich existing Neo4j nodes with MusicBrainz metadata
- Create new relationship edges between Discogs-matched entities
- Track enrichment statistics (entities enriched, skipped, relationships created)

**Key Features**:

- Enriches Artist, Label, Release, and Master nodes with `mb_`-prefixed properties (mbid, type, gender, dates, area, disambiguation, secondary_types, first_release_date)
- Creates 8 relationship edge types: MEMBER_OF (enriched), COLLABORATED_WITH, TAUGHT, TRIBUTE_TO, FOUNDED, SUPPORTED, SUBGROUP_OF, RENAMED_TO
- All MB-sourced edges carry `source: 'musicbrainz'` provenance
- Discogs-matched entities only — skips entities without a Discogs ID in the MB data
- Both sides required for edges — relationships only created when both entities exist in Neo4j
- Smart connection lifecycle: auto-close when idle, periodic queue checks, auto-reconnect
- Idempotent writes: safe for re-import

**Configuration**:

- `NEO4J_HOST`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`: Neo4j connection
- `RABBITMQ_HOST`, `RABBITMQ_USERNAME`, `RABBITMQ_PASSWORD`: RabbitMQ connection
- `CONSUMER_CANCEL_DELAY`: Idle timeout before consumer cancellation (default: 300s)

See [Brainzgraphinator README](https://github.com/groovemap-music/musicbrainz-graph-enricher/blob/main/brainzgraphinator/README.md) for details.

### Brainztableinator

**Responsibilities**:

- Store all MusicBrainz data in PostgreSQL `musicbrainz` schema
- Record entity relationships and external links
- Maintain data integrity with MBID-based primary keys

**Key Features**:

- Stores artists, labels, release-groups, and releases with structured columns plus JSONB `data` for full record
- Records relationships (collaborations, band membership, etc.) with source/target MBIDs
- Stores external links (Wikipedia, Wikidata, AllMusic, Last.fm, IMDb) per entity
- Stores **all** entities — including those without Discogs matches (available for future use)
- `ON CONFLICT DO UPDATE/NOTHING` for idempotent processing
- Smart connection lifecycle: auto-close when idle, periodic queue checks, auto-reconnect

**Configuration**:

- `POSTGRES_HOST`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`, `POSTGRES_DATABASE`: PostgreSQL connection
- `RABBITMQ_HOST`, `RABBITMQ_USERNAME`, `RABBITMQ_PASSWORD`: RabbitMQ connection
- `CONSUMER_CANCEL_DELAY`: Idle timeout before consumer cancellation (default: 300s)

See [Brainztableinator README](https://github.com/groovemap-music/musicbrainz-sql-loader/blob/main/brainztableinator/README.md) for details.

### graph-explorer (`explore`)

**Responsibilities**:

- Serve the interactive graph exploration frontend (Tailwind CSS, Alpine.js, D3.js, Plotly.js)
- Provide a health check endpoint
- All graph query API endpoints are routed through the **API service**

**Key Features**:

- FastAPI static file serving (HTML, JS, CSS)
- Tailwind CSS dark theme with Alpine.js reactive UI
- D3.js force-directed graph and Plotly.js trends visualizations
- Exposed on host ports 8006 (frontend) and 8007 (health check) in Docker Compose

**Configuration**:

- `API_BASE_URL`: URL of the API service to proxy graph query requests (default: `http://api:8004`)
- `CORS_ORIGINS`: Optional comma-separated list of allowed CORS origins

See [Explore README](https://github.com/groovemap-music/graph-explorer) for details.

### operations-console (`dashboard`)

**Responsibilities**:

- Real-time system monitoring
- WebSocket-based live updates
- Service health checks
- Queue metrics visualization
- Admin panel (login-gated) for extraction management and DLQ operations

**Key Features**:

- FastAPI backend
- WebSocket for real-time data
- Responsive HTML/CSS/JS frontend
- Activity log and event tracking
- Admin proxy router — forwards authenticated admin requests to the API service
- Per-source extraction trigger (forces full reprocessing) and history table
- Dead-letter queue purge interface

**Configuration**:

- Service health endpoint URLs
- Database connection strings
- `VICTORIA_METRICS_URL`: history store for the Queue Trends and System Health views
- `GRAFANA_API_URL` (in-network alert reads) and `GRAFANA_URL` / `TRACES_URL` (browser-facing deep links)
- `RABBITMQ_PROMETHEUS_URL`: the broker's `rabbitmq_prometheus` endpoint (`http://rabbitmq:15692`); queue depth, consumers, and publish/ack rates are read from `/metrics/detailed`, so the console needs no RabbitMQ credential
- `API_HOST` / `API_PORT` — API service connection for admin proxy

See [Dashboard README](https://github.com/groovemap-music/operations-console) for details.

### analytics-engine (`insights`)

**Responsibilities**:

- Run scheduled batch analytics by fetching raw query data from the API service over HTTP
- Compute artist centrality, genre trends, style year counts, the style atlas, style landmarks, style co-tags, label longevity, anniversaries, data completeness, community enrichment, release rarity, and the activity summary
- Store precomputed results in PostgreSQL `insights.*` tables
- Serve analytics via read-only HTTP endpoints

**Key Features**:

- FastAPI backend with async PostgreSQL and httpx (API client)
- Configurable scheduler interval (default: 24 hours)
- 12 computation types running sequentially; one failure does not stop the rest
- Valkey caching with cache-aside pattern (TTL matches schedule interval, invalidated after computation)
- Separate health server on port 8009
- Results proxied through the API service at `/api/insights/*`

**Configuration**:

- `API_BASE_URL`: URL of the API service for fetching raw query data over HTTP
- `POSTGRES_HOST`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`, `POSTGRES_DATABASE`: PostgreSQL connection
- `INSIGHTS_SCHEDULE_HOURS`: Computation interval in hours (default: 24)
- `INSIGHTS_SCHEDULE_START`: UTC time of day cycles start at (default: unset, first cycle ~30 s after startup)
- `INSIGHTS_COMPUTATIONS`: Comma-separated computations the scheduler runs (default: unset or empty, all twelve)
- `INSIGHTS_RETRY_BACKOFF_S`: Backoff before re-running a failed computation (default: 60)
- `INSIGHTS_DATABASE_PROBE_TIMEOUT_S`: Seconds a health probe waits for PostgreSQL (default: 3)
- `VALKEY_HOST`: Valkey hostname for result caching
- `INSIGHTS_MILESTONE_YEARS`: Configurable anniversary years to highlight

See [Insights README](https://github.com/groovemap-music/analytics-engine) for details.

### catalog-api (`api`)

**Responsibilities**:

- User registration and authentication (`/api/auth/*`)
- Self-service password reset with Valkey-backed tokens (`/api/auth/reset-*`)
- Optional TOTP two-factor authentication (`/api/auth/2fa/*`)
- JWT token generation and validation (HS256)
- Discogs OAuth 1.0a flow management (`/api/oauth/*`; out-of-band unless `DISCOGS_OAUTH_CALLBACK_URL` is set)
- Discogs OAuth token storage and retrieval
- Graph query endpoints (`/api/autocomplete`, `/api/explore`, `/api/expand`, `/api/node/{id}`, `/api/trends`)
- User collection and wantlist queries (`/api/user/collection`, `/api/user/wantlist`, `/api/user/recommendations`, `/api/user/collection/stats`, `/api/user/status`)
- Collection gap analysis (`/api/collection/gaps/{type}/{id}`, `/api/collection/media`)
- Collection and wantlist sync (`/api/sync`, `/api/sync/status`)
- Graph snapshot save/restore (`/api/snapshot`, `/api/snapshot/{token}`)
- Recommendation endpoints (`/api/recommend/similar/artist/{artist_id}`, `/api/recommend/explore/{entity_type}/{entity_id}`)
- Label DNA endpoints (`/api/label/{id}/dna`, `/api/label/{id}/similar`, `/api/label/dna/compare`)
- Taste fingerprint endpoints (`/api/user/taste/*`)
- Unified full-text search (`/api/search`)
- Collection timeline and evolution (`/api/user/collection/timeline`, `/api/user/collection/evolution`)
- Time-travel endpoints (`/api/explore/year-range`, `/api/explore/genre-emergence`)
- Path finder (`/api/path`)
- Reads Discogs app credentials from `app_config` table (set via the `catalog-setup` CLI in the API image)

**Key Features**:

- FastAPI backend with async PostgreSQL
- PBKDF2-SHA256 password hashing (100,000 iterations)
- Stateless JWT authentication using shared `JWT_SECRET_KEY`
- Valkey-backed OAuth state storage with TTL
- Token-protected endpoints for all user operations
- Self-service password reset (Valkey tokens, 15min TTL, anti-enumeration)
- Optional TOTP 2FA with pyotp (QR code setup, recovery codes, brute-force lockout)
- HKDF-SHA256 key derivation for per-purpose encryption (OAuth tokens, TOTP secrets)
- Resend transactional email integration (optional — falls back to log output)

**Configuration**:

- `JWT_SECRET_KEY`: Shared secret for HS256 token signing
- `POSTGRES_HOST`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`: PostgreSQL connection
- `VALKEY_HOST`: Valkey connection for OAuth state
- `DISCOGS_USER_AGENT`: User-Agent header for Discogs API calls

See [API README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md) for details.

## Message Queue Architecture

### Queue Structure

#### Discogs Pipeline

```mermaid
graph LR
    subgraph Producers
        EXT[discogs-ingestion<br/>extractor-discogs]
    end

    subgraph RabbitMQ
        subgraph Fanout Exchanges
            AX[groovemap-discogs-artists]
            LX[groovemap-discogs-labels]
            RX[groovemap-discogs-releases]
            MX[groovemap-discogs-masters]
        end

        subgraph Graphinator Queues
            GAQ[graphinator-artists]
            GLQ[graphinator-labels]
            GRQ[graphinator-releases]
            GMQ[graphinator-masters]
        end

        subgraph Tableinator Queues
            TAQ[tableinator-artists]
            TLQ[tableinator-labels]
            TRQ[tableinator-releases]
            TMQ[tableinator-masters]
        end
    end

    subgraph Consumers
        GRAPH[discogs-graph-enricher<br/>graphinator]
        TABLE[discogs-sql-loader<br/>tableinator]
    end

    EXT --> AX & LX & RX & MX

    AX --> GAQ & TAQ
    LX --> GLQ & TLQ
    RX --> GRQ & TRQ
    MX --> GMQ & TMQ

    GAQ & GLQ & GRQ & GMQ --> GRAPH
    TAQ & TLQ & TRQ & TMQ --> TABLE

    style EXT fill:#ffccbc,stroke:#d84315
    style GRAPH fill:#f3e5f5,stroke:#4a148c
    style TABLE fill:#e8f5e9,stroke:#1b5e20
```

#### MusicBrainz Pipeline

```mermaid
graph LR
    subgraph Producers
        EXT_MB[musicbrainz-ingestion<br/>extractor-musicbrainz]
    end

    subgraph RabbitMQ
        subgraph MB Fanout Exchanges
            MAQ[groovemap-musicbrainz-artists]
            MLQ[groovemap-musicbrainz-labels]
            MRGQ[groovemap-musicbrainz-release-groups]
            MRQ[groovemap-musicbrainz-releases]
        end

        subgraph Brainzgraphinator Queues
            BGA[brainzgraphinator-artists]
            BGL[brainzgraphinator-labels]
            BGRG[brainzgraphinator-release-groups]
            BGR[brainzgraphinator-releases]
        end

        subgraph Brainztableinator Queues
            BTA[brainztableinator-artists]
            BTL[brainztableinator-labels]
            BTRG[brainztableinator-release-groups]
            BTR[brainztableinator-releases]
        end
    end

    subgraph Consumers
        BGRAPH[musicbrainz-graph-enricher<br/>brainzgraphinator]
        BTABLE[musicbrainz-sql-loader<br/>brainztableinator]
    end

    EXT_MB --> MAQ & MLQ & MRGQ & MRQ

    MAQ --> BGA & BTA
    MLQ --> BGL & BTL
    MRGQ --> BGRG & BTRG
    MRQ --> BGR & BTR

    BGA & BGL & BGRG & BGR --> BGRAPH
    BTA & BTL & BTRG & BTR --> BTABLE

    style EXT_MB fill:#ffccbc,stroke:#d84315
    style BGRAPH fill:#f3e5f5,stroke:#4a148c
    style BTABLE fill:#e8f5e9,stroke:#1b5e20
```

### Queue Properties

- **Durability**: All queues are durable (survive broker restart)
- **Persistence**: Messages persisted to disk
- **Prefetch**: Set by each consumer (200 for the graph consumers; the SQL loaders couple it to their batch size or PostgreSQL pool)
- **Dead Letter**: Failed messages routed to DLX
- **TTL**: No message expiration (process all data)

### Consumer Lifecycle

The graph-enricher and SQL-loader repositories retain the same queue lifecycle
despite their older Compose and queue identifiers:

```mermaid
stateDiagram-v2
    [*] --> Active: service starts
    Active --> IdleCheck: queues empty
    IdleCheck --> Active: message arrives
    IdleCheck --> Disconnected: idle threshold reached
    Disconnected --> Polling: close RabbitMQ connection
    Polling --> Polling: periodic queue check finds no work
    Polling --> Active: work detected and connection reopened
    Active --> [*]: service stops
```

The default idle threshold is five minutes and the default disconnected poll
interval is one hour. These settings belong to the consumer repositories; the
deployment configuration supplies environment overrides only.

See [Consumer Cancellation](https://github.com/groovemap-music/discogs-graph-enricher/blob/main/docs/consumer-cancellation.md) for details.

## Database Architecture

### Neo4j Graph Database

**Purpose**: Store and query complex music relationships

**Node Types**:

- Artist (musicians, bands, producers)
- Label (record labels, imprints)
- Master (master recordings)
- Release (physical/digital releases)
- Genre (musical genres)
- Style (sub-genres, styles)
- Person (non-performing release credits, e.g. producer/engineer)
- Company (pressing plants, cutting rooms, rights holders and other manufacturing credits)
- User (authenticated Discogs users)
- Medium (a canonical medium such as `vinyl_12`, unique on `id`, carrying `family` and `label`)
- MediaFamily (a canonical family such as `vinyl`, unique on `name`)

**Relationship Types**:

- BY (release → artist)
- ON (release → label)
- DERIVED_FROM (release → master)
- IS (release → genre/style)
- MEMBER_OF (artist → band)
- ALIAS_OF (artist alias → primary artist)
- SUBLABEL_OF (label → parent label)
- PART_OF (style → genre)
- CREDITED_ON (person → release, non-performing credit)
- SAME_AS (person → artist, when a credited person is also a performing artist)
- CREDITED_TO (release → company, carrying `role` and `source`)
- COLLECTED (user → release)
- WANTS (user → release)
- IN_FAMILY (medium → media family)
- ISSUED_ON (release → medium, carrying `qty` and `source`)

**MusicBrainz-sourced Relationships** (all carry `source: 'musicbrainz'`):

- COLLABORATED_WITH (artist ↔ artist)
- TAUGHT (teacher → student)
- TRIBUTE_TO (tribute act → original)
- FOUNDED (person → group)
- SUPPORTED (supporter → main artist)
- SUBGROUP_OF (subgroup → parent)
- RENAMED_TO (old → new)

See [Database Schema](https://github.com/groovemap-music/database-schema) for details.

### PostgreSQL Database

**Purpose**: Fast structured queries and analytics

**Tables**:

- `artists`: Artist data in JSONB format
- `labels`: Label data in JSONB format
- `masters`: Master recording data
- `releases`: Release data with full-text indexes and the canonical `media` block
- `insights.artist_centrality`: Top artists by graph centrality
- `insights.genre_trends`: Genre release counts by decade
- `insights.label_longevity`: Labels ranked by years active
- `insights.monthly_anniversaries`: Notable release anniversaries
- `insights.data_completeness`: Data quality metrics per entity type
- `insights.release_rarity`: Rarity scoring for releases
- `insights.community_counts`: Genre/style community enrichment counts
- `insights.computation_log`: Audit log of computation runs

**MusicBrainz Schema** (`musicbrainz.*`):

- `musicbrainz.artists`: MBID, name, type, gender, dates, area, Discogs cross-reference
- `musicbrainz.labels`: MBID, name, type, label code, dates, Discogs cross-reference
- `musicbrainz.release_groups`: MBID, name, type, Discogs master cross-reference
- `musicbrainz.releases`: MBID, name, barcode, status, Discogs cross-reference, canonical `media` block
- `musicbrainz.relationships`: Source/target MBIDs, relationship type, direction, attributes
- `musicbrainz.external_links`: MBID, service name, URL (Wikipedia, Wikidata, AllMusic, etc.)

**Indexes**:

- B-tree indexes on common query fields
- GIN indexes on JSONB columns
- Full-text search indexes
- Filtered indexes on Discogs ID columns for MusicBrainz cross-reference lookups
- GIN indexes on the `media->'families'` list of every release-shaped table

See [Database Schema](https://github.com/groovemap-music/database-schema) for details.

### Canonical media

**Purpose**: Describe what a release was issued on once, in one vocabulary, for every
service — rather than re-deriving it from a bag of provider format strings.

Each producer emits an additive `media` block on every `releases` event alongside the raw
provider fields, which stay unchanged as the provenance record. The block names the medium
(`items[].medium`), its family (`items[].family`), the quantity, and the physical facts the
vocabulary can derive, plus release-level facts such as `release_kind`, `edition`, and
`packaging`. Values the vocabulary does not recognise are preserved under `unmapped` rather
than dropped, so coverage is measurable.

**Where it lands**:

| Store | Shape |
| --- | --- |
| PostgreSQL `releases.media` | The Discogs block as JSONB, GIN-indexed on `media->'families'` |
| PostgreSQL `musicbrainz.releases.media` | The MusicBrainz block as JSONB, indexed the same way |
| Neo4j `Medium` / `MediaFamily` | One node per canonical medium and family, joined by `IN_FAMILY` |
| Neo4j `(:Release)-[:ISSUED_ON]->(:Medium)` | One edge per release, medium, and source |

A release known to both catalogs carries one `ISSUED_ON` edge per source, so the two
catalogs' media can be compared rather than silently merged. The MusicBrainz enricher adds
its `source: 'musicbrainz'` edges only to releases that already have a Discogs match; it
never creates a release.

`just smoke-media` asserts this path end to end against a disposable stack. See
[ADR 0007](https://github.com/groovemap-music/design/blob/main/docs/adr/0007-canonical-media-taxonomy.md)
for the vocabulary and storage decision, and the
[deployment validation guide](testing-guide.md) for how to run the assertion.

### Valkey Cache

**Purpose**: Cache query results and OAuth state

**Cache Types**:

- OAuth state tokens (API — short TTL, used during Discogs OAuth flow)
- Graph snapshots (API — native Valkey TTL, default 28 days, survives service restarts)
- JWT revocation blacklist (API — JTI claims with TTL matching token expiry)
- Insights computation results (Insights — TTL matches schedule interval, invalidated after each run)
- **API query result caching** (cache-aside pattern):

| Cache Key Pattern                      | TTL | Endpoints Covered                           |
| -------------------------------------- | --- | ------------------------------------------- |
| `trends:{type}:{name}`                 | 24h | `/api/trends?type=genre\|style\|label`      |
| `label-dna:{label_id}`                 | 24h | `/api/label/{id}/dna`                       |
| `label-similar:{label_id}:{limit}`     | 24h | `/api/label/{id}/similar`                   |
| `recommend:similar:artist:{artist_id}` | 24h | `/api/recommend/similar/artist/{artist_id}` |
| `explore:{type}:{name}`                | 24h | `/api/explore?type=artist\|label`           |
| `search:{md5_digest}`                  | 1h  | `/api/search`                               |

**Configuration**:

- Default TTL: varies by cache type (see table above)
- Max memory: Configurable
- Eviction policy: `noeviction` (security state such as `revoked:jti:*` must never be evicted; see [Configuration](configuration.md#valkey-configuration))

## Security Architecture

### Container Security

- Source-owned containers run as the configured UID/GID and drop all
  capabilities.
- Schema-init, API, consumers, Dashboard, Explore, and Insights use read-only
  root filesystems; the two extractor roots remain writable while their data
  and logs use explicit volumes.
- Every service except RabbitMQ sets `no-new-privileges`; exporter and telemetry
  containers apply additional least-privilege controls where their upstream
  images permit them.
- The production overlay bounds Neo4j memory; other service capacity remains an
  environment-level limit rather than an undocumented Compose promise.

See [Docker Security](docker-security.md) for details.

### Network Security

- The base stack publishes API, Dashboard, Explore, RabbitMQ, Neo4j,
  PostgreSQL, Valkey, VictoriaMetrics, VictoriaTraces, and Grafana ports. The
  production overlay loopback-binds Valkey and both Victoria backends; other
  exposure is an environment-level responsibility.
- Pipeline consumers, extractors, Schema-Init, Insights, exporters, and the
  OpenTelemetry Collector are internal-only.
- Internal Docker network for services
- Database traffic is plaintext on the private Compose bridge unless an
  operator supplies a reviewed TLS-capable external endpoint.
- Development credentials are literal Compose values; the production overlay
  replaces credentials with file-backed Docker Compose secrets.

### Code Security

- Bandit security scanning
- Dependency vulnerability checks
- Type safety with mypy
- Input validation at boundaries

## Monitoring and Observability

### Health Checks

Only the application probes explicitly published by Compose are reachable on
the host. Use these without entering a container:

```bash
curl http://localhost:8003/health  # Dashboard
curl http://localhost:8005/health  # API health check port
curl http://localhost:8007/health  # Explore
```

Compose checks the internal-only application and infrastructure probes inside
their containers. `docker compose ps` is the authoritative health summary;
`docker compose config` shows each exact probe without requiring a live stack.

### Logging

- Structured logging with emojis
- Log levels: DEBUG, INFO, WARNING, ERROR, CRITICAL
- Service-specific log files
- Centralized log aggregation ready

See [Logging Guide](https://github.com/groovemap-music/catalog-api/blob/main/docs/logging-guide.md) for details.

### Metrics

- Processing rates (records/second)
- Queue depths and consumer counts
- Database connection pool stats
- Memory and CPU usage
- Error rates and retry counts

See [Monitoring](monitoring.md) for details.

## 💿 Dataset Scale

<div align="center">

|                   Data Type                    | Record Count | XML Size | Initial Load | Update Run |
| :--------------------------------------------: | :----------: | :------: | :----------: | :--------: |
| **Releases** | ~19 million  |  ~11GB   |  ~40 hours   | ~26 hours  |
| **Artists**  | ~10 million  |  ~461MB  |  ~21 hours   | ~14 hours  |
| **Masters**  | ~2.5 million |  ~575MB  |  ~4.5 hours  |  ~4 hours  |
|                 🏢 **Labels**                  | ~2.3 million |  ~84MB   |   ~4 hours   |  ~3 hours  |

**📊 Total: ~34 million records • ~11.3GB compressed • ~76GB on disk (28GB Neo4j + 48GB PostgreSQL)**

**⏱️ Per-type figures are from an earlier measurement; the current end-to-end timing (Discogs about 22 hours) is in the [homelab guide](homelab.md).**

</div>

### 🔗 Neo4j Graph Scale

<div align="center">

**Nodes: ~33.8 million**

| Node Label  |    Count     |
| :---------: | :----------: |
| **Release** | ~19 million  |
| **Artist**  | ~10 million  |
| **Master**  | ~2.5 million |
|  **Label**  | ~2.4 million |
|  **Style**  |     757      |
|  **Genre**  |      16      |

**Relationships: ~263 million** (counted on lux, 2026-11-04; the per-type table below predates this count and sums to less)

| Relationship Type |     Count     | Description                        |
| :---------------: | :-----------: | :--------------------------------- |
|      **IS**       | ~61.2 million | Release/Master → Style/Genre       |
|      **BY**       |  ~26 million  | Release/Master → Artist            |
|      **ON**       | ~20.6 million | Release → Label                    |
| **DERIVED_FROM**  |  ~19 million  | Release → Master                   |
|   **ALIAS_OF**    | ~4.9 million  | Artist → Artist (aliases)          |
|   **MEMBER_OF**   | ~2.3 million  | Artist → Artist (group membership) |
|  **SUBLABEL_OF**  |     ~278K     | Label → Label (parent/child)       |
|    **PART_OF**    |     ~10K      | Style → Genre membership           |

</div>

## Scalability Considerations

### Horizontal Scaling

**Stateless Services** (can scale horizontally):

- API (load balanced — JWT validation is stateless)
- Extractors (one instance per source)
- Graphinator (multiple consumers per queue)
- Tableinator (multiple consumers per queue)
- Brainzgraphinator (multiple consumers per queue)
- Brainztableinator (multiple consumers per queue)
- Explore (load balanced)
- Dashboard (load balanced)
- Insights (load balanced)

**Stateful Services** (scale vertically):

- Neo4j (clustering available in enterprise)
- PostgreSQL (replication supported)
- RabbitMQ (clustering supported)
- Valkey (clustering supported)

### Performance Tuning

- Batch size optimization
- Prefetch count tuning
- Connection pool sizing
- Index optimization
- Query caching strategies (Valkey cache-aside pattern)
- Pre-computed aggregate properties on graph nodes
- Neo4j Cypher query plan optimization (CALL {} barriers, pattern comprehension)

See [Performance Guide](performance-guide.md) for general strategies and [Query Performance Optimizations](https://github.com/groovemap-music/catalog-api/blob/main/docs/query-performance-optimizations.md) for the detailed Cypher optimization report (249x overall improvement).

## Deployment Options

### Docker Compose (Development)

```bash
docker compose up -d
```

**Pros**:

- Easy setup
- All services on one machine
- Good for development and testing

**Cons**:

- Limited scalability
- Single point of failure

### Docker Compose production overlay

`docker-compose.prod.yml` is the production-shaped configuration owned here.
It replaces literal development credentials with file-backed secrets, changes
restart policies and database tuning, applies the production telemetry resource
attributes and trace sample rate, and loopback-binds unauthenticated Valkey and
Victoria endpoints. Render it with `just config-prod` and review the full merge
before any approved start. This repository does not ship Kubernetes manifests.

## Related Documentation

- [Quick Start Guide](quick-start.md) - Get started quickly
- [Configuration Guide](configuration.md) - Environment variables and settings
- [Database Schema](https://github.com/groovemap-music/database-schema) - Detailed schema documentation
- [Performance Guide](performance-guide.md) - Optimization strategies
- [Monitoring Guide](monitoring.md) - Observability and debugging

______________________________________________________________________

**Last Updated**: 2026-10-26
