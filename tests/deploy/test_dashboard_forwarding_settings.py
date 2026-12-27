"""Deploy-config tests for the operations console's trusted-proxy setting.

The dashboard (operations console) runs behind a reverse proxy the same way Explore does. Its admin proxy
forwards the peer address it sees to catalog-api, so without this setting every admin sign-in reaches
catalog-api from the proxy's address and catalog-api's per-address protection against a stranger locking
the operator out does not work. docker-compose.yml must pass FORWARDED_ALLOW_IPS to the dashboard from the
operator's .env under DASHBOARD_FORWARDED_ALLOW_IPS, which cannot be confused with catalog-api's own
FORWARDED_ALLOW_IPS. An unset or empty value must give the default 127.0.0.1, and never `*`.

catalog-api trusts its own FORWARDED_ALLOW_IPS (default 172.20.0.0/16) and the dashboard must connect from
that network for the visitor's address to reach catalog-api through the console.
"""

from __future__ import annotations

import ipaddress
import re

import pytest

from tests.deploy.test_docker_compose_prod import _base_compose, _prod_compose


VARIABLE = "DASHBOARD_FORWARDED_ALLOW_IPS"
DEFAULT = "127.0.0.1"
CATALOG_API_DEFAULT_TRUST = "172.20.0.0/16"

_SUBSTITUTION = re.compile(r"\$\{([A-Z0-9_]+):-([^}]*)\}")


def _environment(service: str) -> dict[str, str]:
    environment: dict[str, str] = _base_compose()["services"][service]["environment"]
    return environment


def _interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's ``${NAME:-default}``: the default when NAME is unset or empty."""

    def replace(match: re.Match[str]) -> str:
        return env.get(match.group(1)) or match.group(2)

    return _SUBSTITUTION.sub(replace, value)


def test_dashboard_passes_the_setting_from_the_environment() -> None:
    assert _environment("dashboard")["FORWARDED_ALLOW_IPS"] == f"${{{VARIABLE}:-{DEFAULT}}}"


@pytest.mark.parametrize("supplied", [None, ""], ids=["unset", "empty"])
def test_unset_or_empty_gives_loopback_only(supplied: str | None) -> None:
    env = {} if supplied is None else {VARIABLE: supplied}
    assert _interpolate(_environment("dashboard")["FORWARDED_ALLOW_IPS"], env) == DEFAULT


def test_a_supplied_proxy_address_is_used() -> None:
    env = {VARIABLE: "172.20.0.50"}
    assert _interpolate(_environment("dashboard")["FORWARDED_ALLOW_IPS"], env) == "172.20.0.50"


def test_the_default_is_loopback_and_never_a_wildcard() -> None:
    value = _environment("dashboard")["FORWARDED_ALLOW_IPS"]
    assert _SUBSTITUTION.search(value).group(2) == DEFAULT  # type: ignore[union-attr]
    assert "*" not in _interpolate(value, {})
    assert "*" not in _interpolate(value, {VARIABLE: ""})


def test_no_other_service_is_given_the_dashboard_setting() -> None:
    for name, service in _base_compose()["services"].items():
        if name == "dashboard":
            continue
        assert VARIABLE not in str(service), f"{name} must not read the console's setting"


def test_the_production_overlay_keeps_the_base_setting() -> None:
    """The overlay must not reset or replace it: production needs the same trust as the base file."""
    assert "FORWARDED_ALLOW_IPS" not in (_prod_compose()["services"]["dashboard"].get("environment") or {})


def test_catalog_api_default_trust_covers_the_dashboard_network() -> None:
    """The console connects to catalog-api from the groovemap network's pinned subnet."""
    services = _base_compose()["services"]
    assert "groovemap" in services["dashboard"]["networks"]
    subnet = _base_compose()["networks"]["groovemap"]["ipam"]["config"][0]["subnet"]
    assert ipaddress.IPv4Network(subnet).subnet_of(ipaddress.IPv4Network(CATALOG_API_DEFAULT_TRUST))
