"""Compose settings the 2026-12-26 release set needs (gm-deployment-aruq).

- database-schema v0.18.0 and later refuse to start with the built-in `groovemap` passwords unless
  GROOVEMAP_ALLOW_DEFAULT_PASSWORDS is set (src/groovemap_schema/initializer.py, target_problems). The
  development stack uses those passwords, so its schema-init sets the flag; production must never.
- catalog-api v0.19.0 and later check NLQ_MODEL against the Anthropic Models API at startup and refuse to
  start when it is not served (api/nlq/model_check.py). Compose used to default it to the retired
  claude-sonnet-4-20250514, which would stop the API on any install with NLQ on.
- catalog-api v0.19.0 closes self-service registration unless REGISTRATION_ENABLED=true, and the
  ingestion v0.6.0 releases fail a dump on its first malformed record or line and refuse a shrunken
  MusicBrainz dump until MUSICBRAINZ_ACCEPT_RECORD_COUNTS names it. Each is a bare key, so an unset value
  keeps the image's own default and a set one reaches the service.

scripts/check-compose.sh renders both cases with docker compose; these tests pin the source text it
relies on, so they run without Docker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.deploy.test_docker_compose_prod import _base_compose, _prod_compose


REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIGURATION = REPO_ROOT / "docs" / "configuration.md"
BARE_KEYS = {
    "api": ("NLQ_MODEL", "REGISTRATION_ENABLED"),
    "extractor-discogs": ("DISCOGS_MAX_MALFORMED_RECORDS",),
    "extractor-musicbrainz": ("MUSICBRAINZ_MAX_SKIPPED_LINES", "MUSICBRAINZ_MAX_RECORD_DROP_PERCENT", "MUSICBRAINZ_ACCEPT_RECORD_COUNTS"),
}


def test_the_development_schema_init_accepts_its_built_in_passwords() -> None:
    environment = _base_compose()["services"]["schema-init"]["environment"]
    assert environment["POSTGRES_PASSWORD"] == environment["NEO4J_PASSWORD"] == "groovemap"
    assert environment["GROOVEMAP_ALLOW_DEFAULT_PASSWORDS"] == "1"


def test_the_production_schema_init_never_accepts_a_default_password() -> None:
    environment = _prod_compose()["services"]["schema-init"]["environment"]
    assert "GROOVEMAP_ALLOW_DEFAULT_PASSWORDS" in environment, "the overlay must reset the development flag"
    assert environment["GROOVEMAP_ALLOW_DEFAULT_PASSWORDS"] is None
    assert environment["POSTGRES_PASSWORD"] is None and environment["NEO4J_PASSWORD"] is None


@pytest.mark.parametrize(("service", "name"), [(service, name) for service, names in BARE_KEYS.items() for name in names])
def test_each_new_setting_is_a_bare_key(service: str, name: str) -> None:
    environment = _base_compose()["services"][service]["environment"]
    assert name in environment, f"{service} must pass {name} through from .env"
    assert environment[name] is None, f"{service} must pass {name} as a bare key, so unset keeps the image default"


def test_no_compose_file_pins_the_retired_nlq_model() -> None:
    for path in REPO_ROOT.glob("docker-compose*.yml"):
        assert "claude-sonnet-4-20250514" not in path.read_text(), path.name


def test_configuration_lists_every_new_setting() -> None:
    section = CONFIGURATION.read_text().split("### Effective Compose inputs", 1)[1].split("\n### ", 1)[0]
    for names in BARE_KEYS.values():
        for name in names:
            assert f"`{name}`" in section, f"the Effective Compose inputs table must list {name}"
