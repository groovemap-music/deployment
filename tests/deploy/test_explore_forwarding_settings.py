"""Deploy-config tests for graph-explorer's trusted-proxy and public-URL settings.

docker-compose.yml's explore service must pass FORWARDED_ALLOW_IPS and PUBLIC_URL from the
operator's .env under names that cannot be confused with catalog-api's own FORWARDED_ALLOW_IPS
(EXPLORE_FORWARDED_ALLOW_IPS, EXPLORE_PUBLIC_URL). An unset or empty value must give exactly the
image's own default, so an empty setting never widens who is trusted. The defaults below are copied
from graph-explorer (explore/runtime_config.py: DEFAULT_PUBLIC_URL; Uvicorn's FORWARDED_ALLOW_IPS
default, documented in docs/configuration.md), not from this repo.

catalog-api trusts its own FORWARDED_ALLOW_IPS (default 172.20.0.0/16, api/api.py in v0.20.0) and
that default must cover the explore container on the network compose creates.
"""

from __future__ import annotations

import ipaddress
import re

import pytest

from tests.deploy.test_docker_compose_prod import _base_compose


# (name explore reads, compose variable that feeds it, the image's default when unset or empty)
SETTINGS = {
    "FORWARDED_ALLOW_IPS": ("EXPLORE_FORWARDED_ALLOW_IPS", "127.0.0.1"),
    # Follows APP_BASE_URL (the operator's own address) before the image's default.
    "PUBLIC_URL": ("EXPLORE_PUBLIC_URL", "${APP_BASE_URL:-https://groovemap.music}"),
}

_SUBSTITUTION = re.compile(r"\$\{([A-Z0-9_]+):-([^${}]*)\}")
CATALOG_API_DEFAULT_TRUST = "172.20.0.0/16"


def _environment(service: str) -> dict[str, str]:
    environment: dict[str, str] = _base_compose()["services"][service]["environment"]
    return environment


def _interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's ``${NAME:-default}``: the default when NAME is unset or empty."""

    def replace(match: re.Match[str]) -> str:
        return env.get(match.group(1)) or match.group(2)

    while (result := _SUBSTITUTION.sub(replace, value)) != value:  # innermost first, so defaults may nest
        value = result
    return value


@pytest.mark.parametrize("name", sorted(SETTINGS))
def test_explore_passes_the_setting_from_the_environment(name: str) -> None:
    variable, default = SETTINGS[name]
    expected = f"${{{variable}:-{default}}}"
    assert _environment("explore")[name] == expected


@pytest.mark.parametrize("name", sorted(SETTINGS))
@pytest.mark.parametrize("supplied", [None, ""], ids=["unset", "empty"])
def test_unset_or_empty_gives_the_image_default(name: str, supplied: str | None) -> None:
    variable, default = SETTINGS[name]
    env = {} if supplied is None else {variable: supplied}
    assert _interpolate(_environment("explore")[name], env) == _interpolate(default, {})


def test_a_supplied_value_is_used() -> None:
    env = {"EXPLORE_FORWARDED_ALLOW_IPS": "172.20.0.50", "EXPLORE_PUBLIC_URL": "https://maps.example"}
    assert _interpolate(_environment("explore")["FORWARDED_ALLOW_IPS"], env) == "172.20.0.50"
    assert _interpolate(_environment("explore")["PUBLIC_URL"], env) == "https://maps.example"


def test_the_default_trusts_no_one_but_loopback() -> None:
    assert _SUBSTITUTION.search(_environment("explore")["FORWARDED_ALLOW_IPS"]).group(2) == "127.0.0.1"  # type: ignore[union-attr]


def test_catalog_api_is_not_given_the_explore_setting() -> None:
    """catalog-api keeps its own FORWARDED_ALLOW_IPS; nothing here may feed it from the explore name."""
    for value in _environment("api").values():
        assert "EXPLORE_FORWARDED_ALLOW_IPS" not in str(value)


def test_catalog_api_default_trust_covers_the_compose_network() -> None:
    """The explore container connects from the groovemap network's pinned subnet."""
    subnet = _base_compose()["networks"]["groovemap"]["ipam"]["config"][0]["subnet"]
    assert ipaddress.IPv4Network(subnet).subnet_of(ipaddress.IPv4Network(CATALOG_API_DEFAULT_TRUST))


def test_link_previews_use_the_operators_own_address_unless_told_otherwise() -> None:
    public_url = _environment("explore")["PUBLIC_URL"]
    assert _interpolate(public_url, {"APP_BASE_URL": "http://lab:8006"}) == "http://lab:8006"
    both = {"APP_BASE_URL": "http://lab:8006", "EXPLORE_PUBLIC_URL": "https://maps.example"}
    assert _interpolate(public_url, both) == "https://maps.example"
