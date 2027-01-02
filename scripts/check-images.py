"""Enforce immutable image inputs and repository ownership boundaries."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
REGISTRY = "ghcr.io/groovemap-music"

# Compose service -> the required image variable. Each Discogs/MusicBrainz producer
# owns its own image after the ADR 0005 split; no variable is shared by two services,
# except ANALYTICS_ENGINE_IMAGE: `embeddings` is the one-shot analytics-engine-embeddings
# entry point (ADR 0013) and `similar-artists` the nightly analytics-engine-similar-artists one,
# each invoked with an entrypoint override against the same released image the always-on
# `insights` service runs, never a second published artifact.
INTERNAL_IMAGES = {
    "schema-init": "DATABASE_SCHEMA_IMAGE",
    "api": "CATALOG_API_IMAGE",
    "extractor-discogs": "DISCOGS_INGESTION_IMAGE",
    "extractor-musicbrainz": "MUSICBRAINZ_INGESTION_IMAGE",
    "graphinator": "DISCOGS_GRAPH_ENRICHER_IMAGE",
    "brainzgraphinator": "MUSICBRAINZ_GRAPH_ENRICHER_IMAGE",
    "tableinator": "DISCOGS_SQL_LOADER_IMAGE",
    "brainztableinator": "MUSICBRAINZ_SQL_LOADER_IMAGE",
    "dashboard": "OPERATIONS_CONSOLE_IMAGE",
    "explore": "GRAPH_EXPLORER_IMAGE",
    "insights": "ANALYTICS_ENGINE_IMAGE",
    "embeddings": "ANALYTICS_ENGINE_IMAGE",
    "similar-artists": "ANALYTICS_ENGINE_IMAGE",
    # groovemap-music/postgres: the official postgres:19-alpine plus pgvector, published from its own
    # repository (gm-deployment-p9ql) and reviewed here like every other GrooveMap release. It stays
    # Alpine (musl), so data carried over from postgres:18-alpine with pg_upgrade keeps its collation
    # (docs/postgres-upgrade.md). A new major needs its data upgraded; `just deploy` refuses a mismatch.
    "postgres": "POSTGRES_IMAGE",
}

# Image variables allowed to be shared by more than one service in INTERNAL_IMAGES —
# the ANALYTICS_ENGINE_IMAGE exception above. Every other variable must promote exactly
# one service, so a variable colliding by accident (a copy-paste bug, not a deliberate
# shared-image job) is still caught.
SHARED_IMAGE_VARIABLES = {"ANALYTICS_ENGINE_IMAGE"}

# Image variable -> the repository that owns and publishes it. The repository name is
# also the GHCR image name, so a variable must never promote another repository's image.
IMAGE_OWNERS = {
    "DATABASE_SCHEMA_IMAGE": "database-schema",
    "CATALOG_API_IMAGE": "catalog-api",
    "DISCOGS_INGESTION_IMAGE": "discogs-ingestion",
    "MUSICBRAINZ_INGESTION_IMAGE": "musicbrainz-ingestion",
    "DISCOGS_GRAPH_ENRICHER_IMAGE": "discogs-graph-enricher",
    "MUSICBRAINZ_GRAPH_ENRICHER_IMAGE": "musicbrainz-graph-enricher",
    "DISCOGS_SQL_LOADER_IMAGE": "discogs-sql-loader",
    "MUSICBRAINZ_SQL_LOADER_IMAGE": "musicbrainz-sql-loader",
    "OPERATIONS_CONSOLE_IMAGE": "operations-console",
    "GRAPH_EXPLORER_IMAGE": "graph-explorer",
    "ANALYTICS_ENGINE_IMAGE": "analytics-engine",
    "POSTGRES_IMAGE": "postgres",
}

# Image variable -> the multi-arch INDEX digest of the release this deployment has reviewed (never a
# per-platform manifest digest). The
# released-stack smoke (`just smoke-released`) refuses an operator env file that promotes
# anything else. `.env.example` and `config/validation.env` deliberately stay on
# placeholder and syntax-only digests, so these are the only real digests in the tree.
RELEASED_IMAGE_DIGESTS = {
    "DATABASE_SCHEMA_IMAGE": "0bb516c1f9f59982cde50588a33c51171f1c9044d70e8381b8582eb29d796b09",  # database-schema v0.19.0  gitleaks:allow
    "CATALOG_API_IMAGE": "3340506f8d9cba50a311a942b6dfef3d34184a9515a01ce50e0ca0a7b699f8b7",  # catalog-api v0.22.0  gitleaks:allow
    "DISCOGS_INGESTION_IMAGE": "da7ff3d80e43064af20441bf597d7af88fd26aff46b9ec701fdf7c6a2412a19a",  # discogs-ingestion v0.6.1  gitleaks:allow
    "MUSICBRAINZ_INGESTION_IMAGE": "c8c4c3cdd09812174a4267f84315aa25a63dca7f209e1a4e8e5d54c76383a967",  # musicbrainz-ingestion v0.6.1  gitleaks:allow
    "DISCOGS_GRAPH_ENRICHER_IMAGE": "0f249b74aeed2163c510a14e501d2f84c6bccda4b0137fc27e96dbfb9c49164d",  # discogs-graph-enricher v0.11.3  gitleaks:allow
    "MUSICBRAINZ_GRAPH_ENRICHER_IMAGE": "dbf4524e3ce17fc51e1e35f1341bac41e10c3e28f0563bb6f9018b72ad1c4008",  # musicbrainz-graph-enricher v0.8.1  gitleaks:allow
    "DISCOGS_SQL_LOADER_IMAGE": "49a8f5dd8e43f3748db3364908d37fccdd69e19d516e704f5124472582b593ec",  # discogs-sql-loader v0.8.2  gitleaks:allow
    "MUSICBRAINZ_SQL_LOADER_IMAGE": "39172be319e96f0d563357cf1d9e7352b6d68e51cf22b5144991d0d368f0dd9a",  # musicbrainz-sql-loader v0.11.0  gitleaks:allow
    "OPERATIONS_CONSOLE_IMAGE": "6267a23635da40fc6758108c13a573419f3c528aba4a9e82f135a3d67b10494b",  # operations-console v0.7.0  gitleaks:allow
    "GRAPH_EXPLORER_IMAGE": "01a6bb93ffc98cbc48694f9d4f1c072080427254b0b55b8577eab92ff4a0d580",  # graph-explorer v0.10.1  gitleaks:allow
    "ANALYTICS_ENGINE_IMAGE": "2aef7552ed1f3cdf51016d4e03c3031f9e022cb7ff3ae0ea9ca53f3180b78ecf",  # analytics-engine v0.12.0  gitleaks:allow
    "POSTGRES_IMAGE": "80378c04e3f7426f8e51217b4607abcdd0303ef3056e544108c6a3fc43276748",  # postgres v19.0.5  gitleaks:allow
}

# Image variable -> the release RELEASED_IMAGE_DIGESTS pins, as written in the comment beside each
# digest (tests keep the two in step). The capability floors below are judged against these.
RELEASED_IMAGE_VERSIONS = {
    "DATABASE_SCHEMA_IMAGE": "0.19.0",
    "CATALOG_API_IMAGE": "0.22.0",
    "DISCOGS_INGESTION_IMAGE": "0.6.1",
    "MUSICBRAINZ_INGESTION_IMAGE": "0.6.1",
    "DISCOGS_GRAPH_ENRICHER_IMAGE": "0.11.3",
    "MUSICBRAINZ_GRAPH_ENRICHER_IMAGE": "0.8.1",
    "DISCOGS_SQL_LOADER_IMAGE": "0.8.2",
    "MUSICBRAINZ_SQL_LOADER_IMAGE": "0.11.0",
    "OPERATIONS_CONSOLE_IMAGE": "0.7.0",
    "GRAPH_EXPLORER_IMAGE": "0.10.1",
    "ANALYTICS_ENGINE_IMAGE": "0.12.0",
    # MAJOR.MINOR is the PostgreSQL release; the last number is groovemap-music/postgres's own revision.
    "POSTGRES_IMAGE": "19.0.5",
}

# The platforms a release's index lists, as read from the index at promotion (see
# docs/maintenance.md, "Promote a service release"). A pin is only reviewable when its index lists
# both of these, so an arm64 host runs the whole stack natively. check_declarations fails closed
# on any variable whose recorded platforms miss one.
REQUIRED_PLATFORMS = ("linux/amd64", "linux/arm64")
RELEASED_IMAGE_PLATFORMS = dict.fromkeys(RELEASED_IMAGE_DIGESTS, REQUIRED_PLATFORMS)

# The digest a release is recorded with before it is published. check_declarations refuses it.
UNPUBLISHED_DIGEST = "0" * 64

# A capability floor that no release meets yet. `just deploy` refuses the external store it guards.
UNRELEASED = "unreleased"

# External stores (docker-compose.external-*.yml) -> image variable -> the first release that
# supports it. `just deploy` refuses GROOVEMAP_POSTGRES=external or GROOVEMAP_VALKEY=external until
# RELEASED_IMAGE_VERSIONS meets every floor of that store and .env runs those reviewed digests.
# Promoting a release that supports it means replacing UNRELEASED with its version here.
EXTERNAL_STORE_FLOORS = {
    # POSTGRES_PREPROVISIONED: verify an operator-provisioned database instead of creating one
    # (gm-database-schema-2aty), first released in database-schema v0.6.0.
    "postgres": {"DATABASE_SCHEMA_IMAGE": "0.6.0"},
    # VALKEY_KEY_PREFIX applied to every key (python-libraries fd0e548, gm-python-libraries-3sm),
    # adopted by the only two Valkey clients (gm-catalog-api-rchs, gm-analytics-engine-bah5), and
    # VALKEY_TLS (valkeys://, python-libraries 5f35c03), adopted in gm-catalog-api-vd7n and
    # gm-analytics-engine-m0sz: the floor is the first release of each with both.
    "valkey": {"CATALOG_API_IMAGE": "0.6.0", "ANALYTICS_ENGINE_IMAGE": "0.5.0"},
}

# The first operations-console release that reads the configurable Platform Health targets
# (<NAME>_MODE / <NAME>_URL, operations-console 5af1a0d, after v0.2.0). The shared-monitoring and
# external-store overlays set them; an older console ignores them, which is harmless, but keeps
# probing the omitted local services by their compose names, so `just deploy` warns (never stops)
# while the reviewed console is below this floor. Met by the v0.3.0 promotion (gm-deployment-8nbg).
CONSOLE_TARGETS_FLOOR = {"OPERATIONS_CONSOLE_IMAGE": "0.3.0"}

# Releases that only work together: (image, its first release that needs the other, the image it
# needs, the first release of that image that has it). check-images refuses a reviewed set that
# breaks a pair, so it cannot be promoted. A pair is both UNRELEASED, which leaves it inert, or both
# set: one value alone is refused. The promotion replaces UNRELEASED with versions.
PAIRED_IMAGE_FLOORS = (
    # gm-discogs-sql-loader-gna2 writes purge_vetoed on loader_extraction_latch and its startup probe
    # requires the column, so against an older schema it declines the latch and reports degraded.
    ("DISCOGS_SQL_LOADER_IMAGE", "0.5.0", "DATABASE_SCHEMA_IMAGE", "0.8.0"),
    # gm-musicbrainz-sql-loader: v0.6.0 writes purge_vetoed, and its hash ON CONFLICT target is the only
    # key once database-schema v0.9.0 drops relationships_natural_key. An older schema lacks the column.
    ("MUSICBRAINZ_SQL_LOADER_IMAGE", "0.6.0", "DATABASE_SCHEMA_IMAGE", "0.9.0"),
    # catalog-api v0.11.0 ranks unfiltered release search from public.release_search, which
    # database-schema v0.11.0 creates. An older schema lacks the table, so search would fail.
    ("CATALOG_API_IMAGE", "0.11.0", "DATABASE_SCHEMA_IMAGE", "0.11.0"),
    # catalog-api v0.11.2 reads release_search's facet columns and master_search, which database-schema
    # v0.12.0 creates. An older schema lacks them, so the facets and master search would fail.
    ("CATALOG_API_IMAGE", "0.11.2", "DATABASE_SCHEMA_IMAGE", "0.12.0"),
    # No row for the 2026-11-09 loaders (discogs-sql-loader v0.6.0, musicbrainz-sql-loader v0.7.0): their
    # loader_seen seen lists need database-schema v0.13.0, but on an older schema a startup probe makes
    # them fall back to touch mode, so no paired floor is required.
    # No row for discogs-sql-loader v0.7.1 or musicbrainz-sql-loader v0.9.0 (seen-list keepers): neither changes the
    # schema contract, so the rows below already cover them.
    # musicbrainz-sql-loader v0.8.0 refreshes graph.artist_member_of and graph.vertex_degree as a second
    # refresh owner; database-schema v0.14.0 adds the advisory lock that queues it behind a Discogs
    # refresh. On an older schema the two refreshes' TRUNCATEs could interleave.
    ("MUSICBRAINZ_SQL_LOADER_IMAGE", "0.8.0", "DATABASE_SCHEMA_IMAGE", "0.14.0"),
    # analytics-engine v0.9.0's nightly similar-artists job reads public.loader_extraction_latch as
    # embedding_pipeline before each run; database-schema v0.15.1 grants that read. Without it the
    # load check is refused and every night ends failed.
    ("ANALYTICS_ENGINE_IMAGE", "0.9.0", "DATABASE_SCHEMA_IMAGE", "0.15.1"),
    # database-schema v0.16.0 drops public.identity_ledger_work_summary_day (gm-database-schema-ahg8).
    # catalog-api before v0.15.2 reads it for a works-list window of full days; v0.15.2
    # (gm-catalog-api-l7ek.3) reads identity_ledger_work_events instead. An older API would fail that route.
    ("DATABASE_SCHEMA_IMAGE", "0.16.0", "CATALOG_API_IMAGE", "0.15.2"),
    # discogs-ingestion v0.6.0 and musicbrainz-ingestion v0.6.0 answer POST /trigger 401 without
    # `Authorization: Bearer <TRIGGER_TOKEN>` (503 while none is set). catalog-api v0.20.0 is the first that
    # sends EXTRACTOR_<SOURCE>_TRIGGER_TOKEN, so with an older API the console's extraction buttons fail.
    ("DISCOGS_INGESTION_IMAGE", "0.6.0", "CATALOG_API_IMAGE", "0.20.0"),
    ("MUSICBRAINZ_INGESTION_IMAGE", "0.6.0", "CATALOG_API_IMAGE", "0.20.0"),
    # discogs-graph-enricher v0.11.0 exits at startup ("Neo4j schema incomplete") unless the ten uniqueness
    # constraints its MERGEs rely on exist (contracts/neo4j-schema/v1/constraints.json). database-schema
    # v0.4.0 is the first initializer that creates all ten (v0.2.0 and v0.3.0 create nine).
    ("DISCOGS_GRAPH_ENRICHER_IMAGE", "0.11.0", "DATABASE_SCHEMA_IMAGE", "0.4.0"),
    # From catalog-api v0.19.0, POST /api/admin/auth/login answers 401 `requires_2fa` to an admin with two-factor
    # login on until the request carries `totp_code`. operations-console v0.6.0 and earlier never send the code,
    # so that admin cannot sign in; v0.7.0 is the first console that asks for it and resends the credentials.
    # An admin without two-factor login is unaffected, and a newer console works against an older API.
    ("CATALOG_API_IMAGE", "0.19.0", "OPERATIONS_CONSOLE_IMAGE", "0.7.0"),
    # catalog-api v0.21.0 leaves records marked `removed_from_discogs` out of graph reads. With discogs-graph-enricher
    # v0.11.0 still running, a record whose new copy failed to load is wrongly marked removed, so the API would hide
    # it; v0.11.1 is the first enricher that holds that marking back while a dead letter exists.
    ("CATALOG_API_IMAGE", "0.21.0", "DISCOGS_GRAPH_ENRICHER_IMAGE", "0.11.1"),
    # discogs-graph-enricher v0.11.2 orders every changed record by `dump_version`, which discogs-ingestion stamps from
    # v0.6.0. A changed record without one is held back (logged, counted as unversioned_changes_skipped), so an older
    # extractor would leave the graph stale.
    ("DISCOGS_GRAPH_ENRICHER_IMAGE", "0.11.2", "DISCOGS_INGESTION_IMAGE", "0.6.0"),
    # discogs-sql-loader v0.8.1 dead-letters a record with no `dump_version` as `unversioned`, which vetoes that type's
    # purge until someone discards it. discogs-ingestion stamps one from v0.6.0; an older extractor fills the DLQ.
    ("DISCOGS_SQL_LOADER_IMAGE", "0.8.1", "DISCOGS_INGESTION_IMAGE", "0.6.0"),
    # musicbrainz-graph-enricher v0.8.0 dead-letters a record without a usable `dump_version` as a ContractViolation and
    # refuses that stream's withdrawal sweep (record_count_shortfall), and it needs `record_counts` on extraction_complete
    # for all four streams. musicbrainz-ingestion stamps both from v0.4.0; an older extractor would leave the graph
    # unswept and the service unhealthy.
    ("MUSICBRAINZ_GRAPH_ENRICHER_IMAGE", "0.8.0", "MUSICBRAINZ_INGESTION_IMAGE", "0.4.0"),
    # musicbrainz-sql-loader v0.11.0 checks every table and column it writes at start-up and exits 1 naming what is
    # missing when database-schema is older than v0.19.0 (v0.10.0 only logged that a guard was off). It also
    # dead-letters a record without `sha256`, and never lets a record without `dump_version` replace a stored row that
    # has one (acknowledged and skipped, no error). musicbrainz-ingestion sends sha256 from v0.2.0 and stamps `dump_version`
    # from v0.4.0; an older extractor's updates would be skipped.
    ("MUSICBRAINZ_SQL_LOADER_IMAGE", "0.11.0", "DATABASE_SCHEMA_IMAGE", "0.19.0"),
    ("MUSICBRAINZ_SQL_LOADER_IMAGE", "0.11.0", "MUSICBRAINZ_INGESTION_IMAGE", "0.4.0"),
    # No row for the 2026-12-25 dump_version guards: discogs-sql-loader v0.8.0 needs database-schema v0.18.0's
    # dump_version columns, but it probes at startup and, without them, logs that the guard is off and loads
    # as before. analytics-engine v0.12.0 refuses to start without the insights tables (database-schema v0.5.0),
    # which the 0.9.0/0.15.1 row above already requires.
)

# Overlay service -> the base service whose pinned image it must run, byte for byte: the external
# store checks use the stack's own postgres and valkey images, so one Dependabot bump moves both.
OVERLAY_IMAGES = {
    "docker-compose.external-postgres.yml": {"store-check-postgres": "postgres"},
    "docker-compose.external-valkey.yml": {"store-check-valkey": "valkey"},
}

# Compose service -> the reviewed repository (registry host included when it is not Docker
# Hub) of the third-party image it runs. These are public registry images nobody here
# publishes. The review is of WHERE an image comes from and that it is immutable, not of
# which release it is: Dependabot's docker-compose ecosystem bumps the tag and the manifest
# digest together, and those routine bumps must not need a hand edit here. So the check
# pins the repository (an unknown, swapped, or re-hosted repository fails) and requires a
# versioned tag plus a sha256 digest (a bare, `latest`, or digest-less reference fails),
# but accepts any tag and digest for a reviewed repository. Every service NOT in
# INTERNAL_IMAGES must appear here.
THIRD_PARTY_REPOSITORIES = {
    "cadvisor": "gcr.io/cadvisor/cadvisor",
    "grafana": "grafana/grafana",
    "neo4j": "neo4j",
    "node-exporter": "prom/node-exporter",
    "otel-collector": "otel/opentelemetry-collector-contrib",
    "postgres-exporter": "prometheuscommunity/postgres-exporter",
    "rabbitmq": "rabbitmq",
    # rabbitmqadmin (the HTTP-API CLI that declares the catalog-DLQ cap policy,
    # gm-deployment-8mb.1) is bundled in the same image, so this one-shot init
    # service reuses rabbitmq's own repository rather than adding a new
    # third-party image.
    "rabbitmq-dlq-policy-init": "rabbitmq",
    # data-volume-init (chowns the extractor data volumes to the host UID) runs a shell script, so
    # it reuses the same pinned rabbitmq image (Ubuntu: sh, find, chown) rather than adding one.
    "data-volume-init": "rabbitmq",
    "valkey": "valkey/valkey",
    "valkey-exporter": "oliver006/redis_exporter",
    "victoria-metrics": "victoriametrics/victoria-metrics",
    "victoria-traces": "victoriametrics/victoria-traces",
}

# repository[:tag]@sha256:digest, where the repository may carry a registry host:port.
IMAGE_REFERENCE = re.compile(r"(?P<repository>[^@:]+(?::\d+)?(?:/[^@:]+)*?)(?::(?P<tag>[^@:/]+))?@sha256:[0-9a-f]{64}")

# A tag that names one CPU architecture (`0.162.0-386`, `v1.2.3-arm64`) resolves to a
# single-platform manifest, not the multi-arch index, so its digest runs on that platform
# only. Dependabot proposed exactly this for otel-collector (0.162.0 -> 0.162.0-386): the
# pinned linux/386 binary segfaulted at startup on an arm64 engine, and on amd64 it would
# run as a 32-bit process. A third-party pin must be the index digest of a platform-neutral
# tag. Variant suffixes such as `-alpine` or `-community` are not platforms and stay valid.
PLATFORM_TAG_SUFFIX = re.compile(r"-(?:386|i386|amd64|x86_64|arm64(?:v8)?|aarch64|arm(?:v[5-7])?|armhf|ppc64le|s390x|riscv64)$")


def check_third_party_reference(service_name: str, image: str) -> None:
    """Require a reviewed repository, a non-floating tag, and a digest; any version is fine."""
    assert DIGEST.search(image), f"{service_name} image is not digest-pinned: {image}"
    match = IMAGE_REFERENCE.fullmatch(image)
    assert match, f"{service_name} image is not a repository:tag@sha256 reference: {image}"
    expected = THIRD_PARTY_REPOSITORIES[service_name]
    assert match["repository"] == expected, f"{service_name} runs repository {match['repository']}, not the reviewed {expected}"
    assert match["tag"] and match["tag"] != "latest", f"{service_name} image needs a versioned tag, not {match['tag']!r}: {image}"
    assert not PLATFORM_TAG_SUFFIX.search(match["tag"]), (
        f"{service_name} image tag {match['tag']!r} names a single platform; pin the multi-arch index digest of the platform-neutral tag: {image}"
    )


def check_declarations() -> None:
    """Validate the static ownership and reviewed-release policy tables."""
    assert set(INTERNAL_IMAGES.values()) == set(IMAGE_OWNERS), "every required image variable needs a declared owning repository"
    unshared_variables = [variable for variable in INTERNAL_IMAGES.values() if variable not in SHARED_IMAGE_VARIABLES]
    assert len(set(unshared_variables)) == len(unshared_variables), (
        "each service must promote its own source-owned image unless declared in SHARED_IMAGE_VARIABLES"
    )
    for variable in SHARED_IMAGE_VARIABLES:
        assert variable in IMAGE_OWNERS, f"{variable} is declared shared but is not a known internal image variable"
    assert set(RELEASED_IMAGE_DIGESTS) == set(IMAGE_OWNERS), "every owned image variable needs a reviewed release digest"
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in RELEASED_IMAGE_DIGESTS.values()), (
        "a reviewed release digest must be a full manifest digest"
    )
    assert set(RELEASED_IMAGE_PLATFORMS) == set(RELEASED_IMAGE_DIGESTS), "every reviewed release digest needs its recorded index platforms"
    for variable, platforms in RELEASED_IMAGE_PLATFORMS.items():
        missing = [platform for platform in REQUIRED_PLATFORMS if platform not in platforms]
        assert not missing, f"{variable} pin is not a multi-arch index: its recorded platforms lack {', '.join(missing)}"
    unpinned = sorted(variable for variable, digest in RELEASED_IMAGE_DIGESTS.items() if digest == UNPUBLISHED_DIGEST)
    assert not unpinned, f"replace the placeholder digest with the reviewed published digest for: {', '.join(unpinned)}"
    assert set(RELEASED_IMAGE_VERSIONS) == set(RELEASED_IMAGE_DIGESTS), "every reviewed release digest needs its version"
    assert all(re.fullmatch(r"\d+\.\d+\.\d+", version) for version in RELEASED_IMAGE_VERSIONS.values()), "a reviewed version is X.Y.Z"
    for store, floors in EXTERNAL_STORE_FLOORS.items():
        assert floors, f"the external {store} floor must name at least one image"
        for variable, floor in floors.items():
            assert variable in IMAGE_OWNERS, f"the external {store} floor names {variable}, which is not an owned image"
            assert floor == UNRELEASED or re.fullmatch(r"\d+\.\d+\.\d+", floor), f"the external {store} floor for {variable} is X.Y.Z or UNRELEASED"
    for variable, floor in CONSOLE_TARGETS_FLOOR.items():
        assert variable in IMAGE_OWNERS, f"the console targets floor names {variable}, which is not an owned image"
        assert floor == UNRELEASED or re.fullmatch(r"\d+\.\d+\.\d+", floor), f"the console targets floor for {variable} is X.Y.Z or UNRELEASED"
    for image, image_floor, needed, needed_floor in PAIRED_IMAGE_FLOORS:
        for variable, floor in ((image, image_floor), (needed, needed_floor)):
            assert variable in IMAGE_OWNERS, f"a paired floor names {variable}, which is not an owned image"
            assert floor == UNRELEASED or re.fullmatch(r"\d+\.\d+\.\d+", floor), f"the paired floor for {variable} is X.Y.Z or UNRELEASED"
        # One value alone would leave the rule silently inert.
        assert (image_floor == UNRELEASED) == (needed_floor == UNRELEASED), f"the floors of {image} and {needed} are both UNRELEASED or both set"
    problems = paired_floor_problems(RELEASED_IMAGE_VERSIONS)
    assert not problems, "; ".join(problems)
    assert set(INTERNAL_IMAGES).isdisjoint(THIRD_PARTY_REPOSITORIES), "a service runs either a released GrooveMap image or a public one"
    assert all(
        repository and "@" not in repository and ":" not in repository.rsplit("/", 1)[-1] for repository in THIRD_PARTY_REPOSITORIES.values()
    ), "a reviewed third-party repository is a bare name, with no tag or digest"


def index_platforms(manifest: Mapping[str, Any]) -> list[str]:
    """The platforms an OCI image index or Docker manifest list lists; fails closed on anything else.

    `manifest` is the raw JSON of a pin (`docker buildx imagetools inspect --raw <ref>@sha256:...`).
    A single-platform image manifest has no `manifests` list and is refused, as is an index whose
    entries lack a platform. Attestation entries (`unknown/unknown`) are not platforms.
    """
    entries = manifest.get("manifests")
    assert isinstance(entries, list) and entries, "the pin is a single-platform manifest, not a multi-arch index"
    platforms = []
    for entry in entries:
        platform = entry.get("platform") or {}
        os_name, architecture = platform.get("os"), platform.get("architecture")
        assert os_name and architecture, "an index entry has no platform"
        if os_name == "unknown" and architecture == "unknown":
            continue
        platforms.append(f"{os_name}/{architecture}")
    missing = [required for required in REQUIRED_PLATFORMS if required not in platforms]
    assert not missing, f"the index lists {', '.join(platforms) or 'no platforms'} and lacks {', '.join(missing)}"
    return platforms


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def paired_floor_problems(versions: Mapping[str, str], floors: tuple[tuple[str, str, str, str], ...] = PAIRED_IMAGE_FLOORS) -> list[str]:
    """Each pair in `floors` that the reviewed `versions` break. See PAIRED_IMAGE_FLOORS."""
    problems = []
    for image, image_floor, needed, needed_floor in floors:
        if UNRELEASED in (image_floor, needed_floor) or version_key(versions[image]) < version_key(image_floor):
            continue
        if version_key(versions[needed]) < version_key(needed_floor):
            problems.append(f"{image} {versions[image]} needs {needed} {needed_floor} or newer, and the reviewed set has {versions[needed]}")
    return problems


def parse_assignments(text: str) -> dict[str, str]:
    """Parse the simple, unquoted assignments used by repository env templates."""
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))


def check_compose(compose_text: str, env_templates: Mapping[str, str]) -> None:
    """Validate image ownership and immutability without reading the filesystem."""
    import yaml  # noqa: PLC0415

    compose: dict[str, Any] = yaml.safe_load(compose_text)
    services = compose["services"]
    assert not any("build" in service for service in services.values()), "deployment must consume images, not sibling build contexts"

    for service_name, variable in INTERNAL_IMAGES.items():
        image = services[service_name]["image"]
        assert image.startswith(f"${{{variable}:?"), f"{service_name} must require {variable}"

    third_party_services = sorted(set(services) - set(INTERNAL_IMAGES))
    assert third_party_services == sorted(THIRD_PARTY_REPOSITORIES), (
        f"THIRD_PARTY_REPOSITORIES does not match the compose services: {sorted(set(third_party_services) ^ set(THIRD_PARTY_REPOSITORIES))}"
    )
    for service_name in third_party_services:
        check_third_party_reference(service_name, services[service_name]["image"])

    assert ":latest" not in compose_text

    for env_name, env_text in env_templates.items():
        assignments = parse_assignments(env_text)
        for variable, repository in IMAGE_OWNERS.items():
            assert variable in assignments, f"{env_name} is missing {variable}"
            reference = assignments[variable]
            assert reference.startswith(f"{REGISTRY}/{repository}@sha256:"), (
                f"{env_name}: {variable} must promote {REGISTRY}/{repository} by digest, got {reference}"
            )


def check_overlay_images(base_text: str, overlay_texts: Mapping[str, str]) -> None:
    """Each overlay service in OVERLAY_IMAGES runs exactly the image of its base service."""
    import yaml  # noqa: PLC0415

    class ComposeLoader(yaml.SafeLoader):
        """Reads Compose's merge tags (`!reset`, `!override`) as their plain value."""

    ComposeLoader.add_multi_constructor(
        "!", lambda loader, _suffix, node: loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None
    )
    base = yaml.safe_load(base_text)["services"]
    for name, text in overlay_texts.items():
        services = yaml.load(text, Loader=ComposeLoader)["services"]  # noqa: S506 - a SafeLoader subclass
        for service, source in OVERLAY_IMAGES[name].items():
            assert services[service]["image"] == base[source]["image"], f"{name}: {service} must run {source}'s image {base[source]['image']}"


def check_provenance(provenance: Mapping[str, Mapping[str, str]], promoted_files: Mapping[str, bytes]) -> None:
    """Validate promoted artifact metadata against supplied file content."""
    assert "extraction-rules.yaml" in provenance, "the promoted extraction rules must stay recorded"
    for relative_path, record in sorted(provenance.items()):
        assert relative_path in promoted_files, f"config/provenance.json records {relative_path}, which is not a promoted file"
        assert hashlib.sha256(promoted_files[relative_path]).hexdigest() == record["promoted_sha256"], (
            f"config/{relative_path} drifted from its recorded promoted digest"
        )
        assert record["owner"].startswith("groovemap-music/"), f"config/{relative_path} must name its owning repository"
        assert len(record["producer_commit"]) == 40, f"config/{relative_path} must record a full producer commit"
        assert len(record["source_sha256"]) == 64, f"config/{relative_path} must record the upstream source digest"
        assert record["source_path"], f"config/{relative_path} must record its path in the owning repository"

    for relative_path in ("media-smoke/discogs-releases.data.json", "media-smoke/musicbrainz-releases.data.json"):
        record = provenance[relative_path]
        assert record["promoted_sha256"] == record["source_sha256"], f"config/{relative_path} must be promoted verbatim from {record['owner']}"


def check_repository(root: Path = ROOT) -> None:
    """Read repository inputs and apply every image and provenance policy."""
    check_declarations()
    env_names = (".env.example", "config/validation.env")
    check_compose(
        (root / "docker-compose.yml").read_text(),
        {name: (root / name).read_text() for name in env_names},
    )
    check_overlay_images((root / "docker-compose.yml").read_text(), {name: (root / name).read_text() for name in OVERLAY_IMAGES})
    provenance: dict[str, dict[str, str]] = json.loads((root / "config/provenance.json").read_text())
    promoted_files = {
        relative_path: (root / "config" / relative_path).read_bytes() for relative_path in provenance if (root / "config" / relative_path).is_file()
    }
    check_provenance(provenance, promoted_files)


def released_digest_lines() -> str:
    """Render the reviewed release set for the released-stack shell adapter."""
    check_declarations()
    return "\n".join(f"{variable} {digest}" for variable, digest in RELEASED_IMAGE_DIGESTS.items())


if __name__ == "__main__":
    if "--index-platforms" in sys.argv[1:]:
        # Promotion step: docker buildx imagetools inspect --raw ghcr.io/...@sha256:<digest> | check-images.py --index-platforms
        print("\n".join(index_platforms(json.load(sys.stdin))))
    elif "--released-digests" in sys.argv[1:]:
        print(released_digest_lines())
    else:
        check_repository()
