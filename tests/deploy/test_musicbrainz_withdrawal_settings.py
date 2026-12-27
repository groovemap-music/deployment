"""brainzgraphinator passes musicbrainz-graph-enricher v0.8.0's withdrawal settings from .env.

An invalid value of MB_WITHDRAWAL, MB_WITHDRAWAL_MAX_SHARE or MB_WITHDRAWAL_SHARE_FLOOR stops the service at startup
with exit status 2 (v0.8.0 notes, "New settings"), so an empty value in .env must give the image's default, not an
empty string. The defaults are copied from that release's README (true, 0.05, 100), not from this repository.
scripts/check-compose.sh renders the same three cases with Compose itself.
"""

from __future__ import annotations

import re

import pytest

from tests.deploy.test_docker_compose_prod import _base_compose


IMAGE_DEFAULTS = {
    "MB_WITHDRAWAL": "true",
    "MB_WITHDRAWAL_MAX_SHARE": "0.05",
    "MB_WITHDRAWAL_SHARE_FLOOR": "100",
}
CUSTOM = {"MB_WITHDRAWAL": "log-only", "MB_WITHDRAWAL_MAX_SHARE": "0.2", "MB_WITHDRAWAL_SHARE_FLOOR": "500"}

_SUBSTITUTION = re.compile(r"\$\{([A-Z0-9_]+):-([^}]*)\}")


def _environment() -> dict[str, str]:
    environment: dict[str, str] = _base_compose()["services"]["brainzgraphinator"]["environment"]
    return environment


def _interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's ``${NAME:-default}``: the default when NAME is unset or empty."""
    return _SUBSTITUTION.sub(lambda match: env.get(match.group(1)) or match.group(2), value)


@pytest.mark.parametrize("name", sorted(IMAGE_DEFAULTS))
def test_the_setting_reads_from_the_environment_with_the_image_default(name: str) -> None:
    assert _environment()[name] == f"${{{name}:-{IMAGE_DEFAULTS[name]}}}"


@pytest.mark.parametrize("name", sorted(IMAGE_DEFAULTS))
@pytest.mark.parametrize("supplied", [None, ""], ids=["unset", "empty"])
def test_unset_or_empty_gives_the_image_default(name: str, supplied: str | None) -> None:
    env = {} if supplied is None else {name: supplied}
    assert _interpolate(_environment()[name], env) == IMAGE_DEFAULTS[name]


@pytest.mark.parametrize("name", sorted(CUSTOM))
def test_a_set_value_reaches_the_container_unchanged(name: str) -> None:
    assert _interpolate(_environment()[name], {name: CUSTOM[name]}) == CUSTOM[name]
