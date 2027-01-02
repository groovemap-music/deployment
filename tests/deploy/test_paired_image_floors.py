"""check-images refuses a reviewed release set whose images only work together but are not together."""

from __future__ import annotations

import runpy
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[2]
LOADER = "DISCOGS_SQL_LOADER_IMAGE"
SCHEMA = "DATABASE_SCHEMA_IMAGE"


@pytest.fixture(scope="module")
def policy() -> dict[str, Any]:
    return runpy.run_path(str(ROOT / "scripts" / "check-images.py"))


def pair(policy: dict[str, Any], loader: str, schema: str) -> tuple[tuple[str, str, str, str], ...]:
    assert policy["UNRELEASED"] == "unreleased"
    return ((LOADER, loader, SCHEMA, schema),)


MB_LOADER = "MUSICBRAINZ_SQL_LOADER_IMAGE"
CATALOG = "CATALOG_API_IMAGE"
ANALYTICS = "ANALYTICS_ENGINE_IMAGE"
DISCOGS_INGESTION = "DISCOGS_INGESTION_IMAGE"
MB_INGESTION = "MUSICBRAINZ_INGESTION_IMAGE"
MB_GRAPH_ENRICHER = "MUSICBRAINZ_GRAPH_ENRICHER_IMAGE"
GRAPH_ENRICHER = "DISCOGS_GRAPH_ENRICHER_IMAGE"
CONSOLE = "OPERATIONS_CONSOLE_IMAGE"
# Releases that predate the dump_version stamp, so a test that sets an old extractor does not also trip the
# rows that tie the enricher and the loader to a stamping extractor.
BEFORE_DUMP_VERSION = {GRAPH_ENRICHER: "0.10.1", LOADER: "0.7.1"}


def test_both_loaders_are_tied_to_their_schema(policy: dict[str, Any]) -> None:
    assert list(policy["PAIRED_IMAGE_FLOORS"]) == [
        (LOADER, "0.5.0", SCHEMA, "0.8.0"),
        (MB_LOADER, "0.6.0", SCHEMA, "0.9.0"),
        (CATALOG, "0.11.0", SCHEMA, "0.11.0"),
        (CATALOG, "0.11.2", SCHEMA, "0.12.0"),
        (MB_LOADER, "0.8.0", SCHEMA, "0.14.0"),
        (ANALYTICS, "0.9.0", SCHEMA, "0.15.1"),
        (SCHEMA, "0.16.0", CATALOG, "0.15.2"),
        (DISCOGS_INGESTION, "0.6.0", CATALOG, "0.20.0"),
        (MB_INGESTION, "0.6.0", CATALOG, "0.20.0"),
        (GRAPH_ENRICHER, "0.11.0", SCHEMA, "0.4.0"),
        (CATALOG, "0.19.0", CONSOLE, "0.7.0"),
        (CATALOG, "0.21.0", GRAPH_ENRICHER, "0.11.1"),
        (GRAPH_ENRICHER, "0.11.2", DISCOGS_INGESTION, "0.6.0"),
        (LOADER, "0.8.1", DISCOGS_INGESTION, "0.6.0"),
        (MB_GRAPH_ENRICHER, "0.8.0", MB_INGESTION, "0.4.0"),
        (MB_LOADER, "0.11.0", SCHEMA, "0.19.0"),
        (MB_LOADER, "0.11.0", MB_INGESTION, "0.4.0"),
    ]


def test_the_musicbrainz_loader_is_refused_on_an_older_schema(policy: dict[str, Any]) -> None:
    """The real declaration: loader 0.8.0 on schema 0.8.0 (which has purge_vetoed but not the single key) is refused."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.8.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.9.0 or newer, and the reviewed set has 0.8.0",
        f"{CATALOG} 0.22.0 needs {SCHEMA} 0.11.0 or newer, and the reviewed set has 0.8.0",
        f"{CATALOG} 0.22.0 needs {SCHEMA} 0.12.0 or newer, and the reviewed set has 0.8.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.14.0 or newer, and the reviewed set has 0.8.0",
        f"{ANALYTICS} 0.12.0 needs {SCHEMA} 0.15.1 or newer, and the reviewed set has 0.8.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.19.0 or newer, and the reviewed set has 0.8.0",
    ]
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.7.0"})
    assert len(policy["paired_floor_problems"](versions)) == 7  # the Discogs loader is refused too


def test_the_musicbrainz_refresh_owner_is_refused_without_the_refresh_lock(policy: dict[str, Any]) -> None:
    """The real declaration: loader 0.8.0 refreshes the shared derived tables, and schema 0.13.0 lacks the lock."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.13.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.14.0 or newer, and the reviewed set has 0.13.0",
        f"{ANALYTICS} 0.12.0 needs {SCHEMA} 0.15.1 or newer, and the reviewed set has 0.13.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.19.0 or newer, and the reviewed set has 0.13.0",
    ]
    older_loader = dict(versions, **{MB_LOADER: "0.7.0"})
    assert policy["paired_floor_problems"](older_loader) == [
        f"{ANALYTICS} 0.12.0 needs {SCHEMA} 0.15.1 or newer, and the reviewed set has 0.13.0",
    ]


def test_the_promoted_catalog_api_is_refused_on_the_previous_schema(policy: dict[str, Any]) -> None:
    """The real declaration: catalog-api 0.15.3 reads release_search and master_search, which schema 0.10.0 lacks."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.10.0"})
    problems = policy["paired_floor_problems"](versions)
    assert problems == [
        f"{CATALOG} 0.22.0 needs {SCHEMA} 0.11.0 or newer, and the reviewed set has 0.10.0",
        f"{CATALOG} 0.22.0 needs {SCHEMA} 0.12.0 or newer, and the reviewed set has 0.10.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.14.0 or newer, and the reviewed set has 0.10.0",
        f"{ANALYTICS} 0.12.0 needs {SCHEMA} 0.15.1 or newer, and the reviewed set has 0.10.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.19.0 or newer, and the reviewed set has 0.10.0",
    ]


def test_the_catalog_api_is_refused_on_schema_0_11_because_it_lacks_master_search(policy: dict[str, Any]) -> None:
    """The real declaration: schema 0.11.0 has release_search but not the master_search or facet columns 0.12.0 adds."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.11.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{CATALOG} 0.22.0 needs {SCHEMA} 0.12.0 or newer, and the reviewed set has 0.11.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.14.0 or newer, and the reviewed set has 0.11.0",
        f"{ANALYTICS} 0.12.0 needs {SCHEMA} 0.15.1 or newer, and the reviewed set has 0.11.0",
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.19.0 or newer, and the reviewed set has 0.11.0",
    ]


def test_the_nightly_similar_artists_job_is_refused_without_the_latch_grant(policy: dict[str, Any]) -> None:
    """The real declaration: analytics-engine 0.9.0 and newer (0.10.0 reviewed) read loader_extraction_latch as embedding_pipeline, and 0.15.0 lacks the grant."""
    # The MusicBrainz loader 0.11.0 needs schema 0.19.0 on its own row, so leave it on the release before.
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.15.0", MB_LOADER: "0.10.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{ANALYTICS} 0.12.0 needs {SCHEMA} 0.15.1 or newer, and the reviewed set has 0.15.0",
    ]
    assert policy["paired_floor_problems"](dict(versions, **{ANALYTICS: "0.8.0"})) == []
    assert policy["paired_floor_problems"](dict(versions, **{SCHEMA: "0.15.1"})) == []


def test_the_catalog_api_is_accepted_on_schema_0_12_and_newer(policy: dict[str, Any]) -> None:
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.12.0"})
    assert [p for p in policy["paired_floor_problems"](versions) if p.startswith(CATALOG)] == []


def test_the_catalog_api_0_11_2_pair_is_enforced_by_check_images_itself(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    row = '("CATALOG_API_IMAGE", "0.11.2", "DATABASE_SCHEMA_IMAGE", "0.12.0")'
    assert row in source
    broken = source.replace(row, '("CATALOG_API_IMAGE", "0.11.2", "DATABASE_SCHEMA_IMAGE", "0.20.0")')
    with pytest.raises(AssertionError, match=r"needs DATABASE_SCHEMA_IMAGE 0\.20\.0 or newer"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_the_catalog_api_pair_is_enforced_by_check_images_itself(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    row = '("CATALOG_API_IMAGE", "0.11.0", "DATABASE_SCHEMA_IMAGE", "0.11.0")'
    assert row in source
    broken = source.replace(row, '("CATALOG_API_IMAGE", "0.11.0", "DATABASE_SCHEMA_IMAGE", "0.20.0")')
    with pytest.raises(AssertionError, match=r"needs DATABASE_SCHEMA_IMAGE 0\.20\.0 or newer"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_it_refuses_the_loader_against_an_older_schema(policy: dict[str, Any]) -> None:
    problems = policy["paired_floor_problems"]({LOADER: "0.5.0", SCHEMA: "0.6.3"}, pair(policy, "0.5.0", "0.7.0"))
    assert problems == [f"{LOADER} 0.5.0 needs {SCHEMA} 0.7.0 or newer, and the reviewed set has 0.6.3"]


def test_the_promoted_pair_refuses_the_loader_against_the_previous_schema(policy: dict[str, Any]) -> None:
    """The real declaration, not a fixture: loader 0.8.2 on schema 0.7.0 is refused."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.7.0"})
    problems = policy["paired_floor_problems"](versions)
    assert problems[0] == f"{LOADER} 0.8.2 needs {SCHEMA} 0.8.0 or newer, and the reviewed set has 0.7.0"


def test_it_refuses_a_newer_loader_too(policy: dict[str, Any]) -> None:
    assert policy["paired_floor_problems"]({LOADER: "0.10.0", SCHEMA: "0.6.3"}, pair(policy, "0.5.0", "0.7.0"))


@pytest.mark.parametrize("schema", ["0.7.0", "0.7.1", "0.10.0", "1.0.0"])
def test_it_accepts_the_schema_at_or_above_the_floor(policy: dict[str, Any], schema: str) -> None:
    assert policy["paired_floor_problems"]({LOADER: "0.5.0", SCHEMA: schema}, pair(policy, "0.5.0", "0.7.0")) == []


def test_an_older_loader_needs_nothing(policy: dict[str, Any]) -> None:
    assert policy["paired_floor_problems"]({LOADER: "0.4.4", SCHEMA: "0.6.3"}, pair(policy, "0.5.0", "0.7.0")) == []


def test_the_rule_is_inert_while_both_are_unreleased(policy: dict[str, Any]) -> None:
    unreleased = policy["UNRELEASED"]
    assert policy["paired_floor_problems"]({LOADER: "9.9.9", SCHEMA: "0.0.1"}, pair(policy, unreleased, unreleased)) == []


def test_the_reviewed_set_passes_today(policy: dict[str, Any]) -> None:
    assert policy["paired_floor_problems"](policy["RELEASED_IMAGE_VERSIONS"]) == []


def _with(namespace: dict[str, Any], script: str) -> None:
    """Run check_declarations on a copy of the script with one line changed, so the assert itself is tested."""
    code = compile(script, "check-images.py", "exec")
    exec(code, namespace)  # noqa: S102 - the repository's own script
    namespace["check_declarations"]()


def test_check_images_itself_refuses_a_broken_pair(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    row = '("DISCOGS_SQL_LOADER_IMAGE", "0.5.0", "DATABASE_SCHEMA_IMAGE", "0.8.0")'
    assert row in source
    broken = source.replace(row, '("DISCOGS_SQL_LOADER_IMAGE", "0.5.0", "DATABASE_SCHEMA_IMAGE", "0.20.0")')
    with pytest.raises(AssertionError, match=r"needs DATABASE_SCHEMA_IMAGE 0\.20\.0 or newer"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


@pytest.mark.parametrize(
    "row",
    [
        '("DISCOGS_SQL_LOADER_IMAGE", "0.5.0", "DATABASE_SCHEMA_IMAGE", UNRELEASED)',
        '("DISCOGS_SQL_LOADER_IMAGE", UNRELEASED, "DATABASE_SCHEMA_IMAGE", "0.8.0")',
    ],
)
def test_check_images_refuses_half_a_pair(tmp_path: Path, row: str) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    broken = source.replace('("DISCOGS_SQL_LOADER_IMAGE", "0.5.0", "DATABASE_SCHEMA_IMAGE", "0.8.0")', row)
    assert broken != source
    with pytest.raises(AssertionError, match="both UNRELEASED or both set"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_check_images_refuses_a_malformed_floor(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    broken = source.replace(
        '("DISCOGS_SQL_LOADER_IMAGE", "0.5.0", "DATABASE_SCHEMA_IMAGE", "0.8.0")',
        '("DISCOGS_SQL_LOADER_IMAGE", "next", "DATABASE_SCHEMA_IMAGE", "0.8.0")',
    )
    with pytest.raises(AssertionError, match=r"X\.Y\.Z or UNRELEASED"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_the_schema_that_drops_the_day_rollup_is_refused_with_an_api_that_still_reads_it(policy: dict[str, Any]) -> None:
    """The real declaration: schema 0.16.0 drops identity_ledger_work_summary_day, which catalog-api before 0.15.2 reads."""
    # Extractors that predate the trigger token (0.5.1), which an API this old cannot send, so only this row speaks.
    versions = dict(
        policy["RELEASED_IMAGE_VERSIONS"], **{CATALOG: "0.15.1", DISCOGS_INGESTION: "0.5.1", MB_INGESTION: "0.5.1", **BEFORE_DUMP_VERSION}
    )
    # The problem names the reviewed schema version, which moves with every schema promotion.
    reviewed_schema = versions[SCHEMA]
    assert policy["paired_floor_problems"](versions) == [
        f"{SCHEMA} {reviewed_schema} needs {CATALOG} 0.15.2 or newer, and the reviewed set has 0.15.1",
    ]
    assert policy["paired_floor_problems"](dict(versions, **{CATALOG: "0.15.2"})) == []
    # Schema 0.15.1 predates what the MusicBrainz loader 0.11.0 checks at start-up, so that row speaks for it.
    assert policy["paired_floor_problems"](dict(versions, **{SCHEMA: "0.15.1"})) == [
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.19.0 or newer, and the reviewed set has 0.15.1",
    ]


def test_the_token_requiring_extractors_are_refused_with_an_api_that_sends_no_token(policy: dict[str, Any]) -> None:
    """The real declaration: both ingestion v0.6.0 releases refuse POST /trigger without a bearer token, and
    catalog-api v0.20.0 is the first that sends one, so the reviewed extractors are refused on v0.19.0."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{CATALOG: "0.19.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{DISCOGS_INGESTION} 0.6.1 needs {CATALOG} 0.20.0 or newer, and the reviewed set has 0.19.0",
        f"{MB_INGESTION} 0.6.1 needs {CATALOG} 0.20.0 or newer, and the reviewed set has 0.19.0",
    ]
    older_extractors = dict(versions, **{DISCOGS_INGESTION: "0.5.1", MB_INGESTION: "0.5.1", **BEFORE_DUMP_VERSION})
    assert policy["paired_floor_problems"](older_extractors) == []
    one_source = dict(versions, **{MB_INGESTION: "0.5.1"})
    assert policy["paired_floor_problems"](one_source) == [
        f"{DISCOGS_INGESTION} 0.6.1 needs {CATALOG} 0.20.0 or newer, and the reviewed set has 0.19.0",
    ]


def test_the_graph_enricher_is_refused_on_a_schema_without_its_key_constraints(policy: dict[str, Any]) -> None:
    """The real declaration: discogs-graph-enricher 0.11.0 exits without all ten constraints; schema 0.3.0 has nine."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.3.0"})
    assert f"{GRAPH_ENRICHER} 0.11.3 needs {SCHEMA} 0.4.0 or newer, and the reviewed set has 0.3.0" in policy["paired_floor_problems"](versions)
    on_0_4 = dict(versions, **{SCHEMA: "0.4.0"})
    assert not [p for p in policy["paired_floor_problems"](on_0_4) if p.startswith(GRAPH_ENRICHER)]
    older_enricher = dict(versions, **{GRAPH_ENRICHER: "0.10.1"})
    assert not [p for p in policy["paired_floor_problems"](older_enricher) if p.startswith(GRAPH_ENRICHER)]


def test_the_musicbrainz_enricher_is_refused_with_an_extractor_that_stamps_no_dump_version(policy: dict[str, Any]) -> None:
    """The real declaration: musicbrainz-graph-enricher 0.8.0 dead-letters a record without `dump_version`, which
    musicbrainz-ingestion stamps from 0.4.0, so the reviewed enricher is refused with 0.3.0 and accepted with 0.4.0."""
    # An extractor this old also predates the trigger token, so move it with the API that sends none.
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{MB_INGESTION: "0.3.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{MB_GRAPH_ENRICHER} 0.8.1 needs {MB_INGESTION} 0.4.0 or newer, and the reviewed set has 0.3.0",
        f"{MB_LOADER} 0.11.0 needs {MB_INGESTION} 0.4.0 or newer, and the reviewed set has 0.3.0",
    ]
    assert policy["paired_floor_problems"](dict(versions, **{MB_INGESTION: "0.4.0"})) == []
    without_enricher = dict(versions, **{MB_GRAPH_ENRICHER: "0.7.0"})
    assert policy["paired_floor_problems"](without_enricher) == [
        f"{MB_LOADER} 0.11.0 needs {MB_INGESTION} 0.4.0 or newer, and the reviewed set has 0.3.0",
    ]


def test_the_musicbrainz_enricher_pair_is_enforced_by_check_images_itself(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    row = '("MUSICBRAINZ_GRAPH_ENRICHER_IMAGE", "0.8.0", "MUSICBRAINZ_INGESTION_IMAGE", "0.4.0")'
    assert row in source
    broken = source.replace(row, '("MUSICBRAINZ_GRAPH_ENRICHER_IMAGE", "0.8.0", "MUSICBRAINZ_INGESTION_IMAGE", "0.9.0")')
    with pytest.raises(AssertionError, match=r"needs MUSICBRAINZ_INGESTION_IMAGE 0\.9\.0 or newer"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_the_ingestion_pair_is_enforced_by_check_images_itself(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    row = '("DISCOGS_INGESTION_IMAGE", "0.6.0", "CATALOG_API_IMAGE", "0.20.0")'
    assert row in source
    broken = source.replace(row, '("DISCOGS_INGESTION_IMAGE", "0.6.0", "CATALOG_API_IMAGE", "0.23.0")')
    with pytest.raises(AssertionError, match=r"needs CATALOG_API_IMAGE 0\.23\.0 or newer"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_the_console_that_never_asks_for_the_two_factor_code_is_refused_with_catalog_api_0_19_or_newer(policy: dict[str, Any]) -> None:
    """The real declaration: from catalog-api 0.19.0 an admin with two-factor login on gets 401 `requires_2fa` until the
    login carries `totp_code`; operations-console 0.6.0 never sends it and 0.7.0 is the first that does."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{CONSOLE: "0.6.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{CATALOG} 0.22.0 needs {CONSOLE} 0.7.0 or newer, and the reviewed set has 0.6.0",
    ]
    # The first catalog-api that asks for the code is the floor, not only the reviewed one.
    first = dict(versions, **{CATALOG: "0.19.0", DISCOGS_INGESTION: "0.5.1", MB_INGESTION: "0.5.1", **BEFORE_DUMP_VERSION})
    assert policy["paired_floor_problems"](first) == [
        f"{CATALOG} 0.19.0 needs {CONSOLE} 0.7.0 or newer, and the reviewed set has 0.6.0",
    ]
    last_before = dict(first, **{CATALOG: "0.18.0"})
    assert policy["paired_floor_problems"](last_before) == []
    assert policy["paired_floor_problems"](dict(versions, **{CONSOLE: "0.7.0"})) == []
    # An API that predates the code check works with any console, so a rollback of both images is allowed.
    assert (
        policy["paired_floor_problems"](
            dict(versions, **{CATALOG: "0.18.0", DISCOGS_INGESTION: "0.5.1", MB_INGESTION: "0.5.1", **BEFORE_DUMP_VERSION})
        )
        == []
    )
    # A newer console against an older API is fine: it only asks for the code when the API says it is required.
    assert (
        policy["paired_floor_problems"](
            dict(versions, **{CONSOLE: "0.7.0", CATALOG: "0.18.0", DISCOGS_INGESTION: "0.5.1", MB_INGESTION: "0.5.1", **BEFORE_DUMP_VERSION})
        )
        == []
    )


def test_the_console_pair_is_enforced_by_check_images_itself(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    row = '("CATALOG_API_IMAGE", "0.19.0", "OPERATIONS_CONSOLE_IMAGE", "0.7.0")'
    assert row in source
    broken = source.replace(row, '("CATALOG_API_IMAGE", "0.19.0", "OPERATIONS_CONSOLE_IMAGE", "0.8.0")')
    with pytest.raises(AssertionError, match=r"needs OPERATIONS_CONSOLE_IMAGE 0\.8\.0 or newer"):
        _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)


def test_the_api_is_refused_with_an_enricher_that_marks_records_removed_wrongly(policy: dict[str, Any]) -> None:
    """The real declaration: catalog-api 0.21.0 hides records marked removed, and enricher 0.11.0 marks a record whose
    new copy failed to load, so the reviewed API is refused with it."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{GRAPH_ENRICHER: "0.11.0"})
    assert f"{CATALOG} 0.22.0 needs {GRAPH_ENRICHER} 0.11.1 or newer, and the reviewed set has 0.11.0" in policy["paired_floor_problems"](versions)
    assert not [p for p in policy["paired_floor_problems"](dict(versions, **{GRAPH_ENRICHER: "0.11.1"})) if p.startswith(CATALOG)]


def test_the_dump_version_consumers_are_refused_with_an_extractor_that_stamps_none(policy: dict[str, Any]) -> None:
    """The real declaration: enricher 0.11.3 and loader 0.8.2 order records by dump_version, which discogs-ingestion
    stamps from 0.6.0, so both are refused with 0.5.1."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{DISCOGS_INGESTION: "0.5.1"})
    problems = policy["paired_floor_problems"](versions)
    assert f"{GRAPH_ENRICHER} 0.11.3 needs {DISCOGS_INGESTION} 0.6.0 or newer, and the reviewed set has 0.5.1" in problems
    assert f"{LOADER} 0.8.2 needs {DISCOGS_INGESTION} 0.6.0 or newer, and the reviewed set has 0.5.1" in problems


def test_the_musicbrainz_loader_is_refused_on_a_schema_older_than_the_tables_it_checks_at_start_up(policy: dict[str, Any]) -> None:
    """The real declaration: musicbrainz-sql-loader 0.11.0 exits at start-up naming what is missing unless the schema
    has every table and column it writes (database-schema 0.19.0), where 0.10.0 only logged that a guard was off."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{SCHEMA: "0.18.0"})
    assert policy["paired_floor_problems"](versions) == [
        f"{MB_LOADER} 0.11.0 needs {SCHEMA} 0.19.0 or newer, and the reviewed set has 0.18.0",
    ]
    assert policy["paired_floor_problems"](dict(versions, **{MB_LOADER: "0.10.0"})) == []


def test_the_musicbrainz_loader_is_refused_with_an_extractor_that_stamps_no_dump_version(policy: dict[str, Any]) -> None:
    """The real declaration: 0.11.0 never lets a record without `dump_version` replace a row that has one, so an
    extractor older than musicbrainz-ingestion 0.4.0 has its updates acknowledged and skipped."""
    versions = dict(policy["RELEASED_IMAGE_VERSIONS"], **{MB_INGESTION: "0.3.0"})
    assert f"{MB_LOADER} 0.11.0 needs {MB_INGESTION} 0.4.0 or newer, and the reviewed set has 0.3.0" in policy["paired_floor_problems"](versions)
    assert not [p for p in policy["paired_floor_problems"](dict(versions, **{MB_INGESTION: "0.4.0"})) if p.startswith(MB_LOADER)]


def test_the_musicbrainz_loader_pairs_are_enforced_by_check_images_itself(tmp_path: Path) -> None:
    source = (ROOT / "scripts" / "check-images.py").read_text()
    for partner, floor in (("DATABASE_SCHEMA_IMAGE", "0.19.0"), ("MUSICBRAINZ_INGESTION_IMAGE", "0.4.0")):
        row = f'("MUSICBRAINZ_SQL_LOADER_IMAGE", "0.11.0", "{partner}", "{floor}")'
        assert row in source
        broken = source.replace(row, f'("MUSICBRAINZ_SQL_LOADER_IMAGE", "0.11.0", "{partner}", "9.9.0")')
        with pytest.raises(AssertionError, match=rf"needs {partner} 9\.9\.0 or newer"):
            _with({"__name__": "broken", "__file__": str(tmp_path / "scripts" / "check-images.py")}, broken)
