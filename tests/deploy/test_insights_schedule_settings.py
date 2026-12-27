"""Deploy-config tests for the analytics-engine v0.12.0 scheduler and probe settings.

docker-compose.yml's insights service must pass INSIGHTS_SCHEDULE_HOURS, INSIGHTS_SCHEDULE_START,
INSIGHTS_COMPUTATIONS, INSIGHTS_RETRY_BACKOFF_S and INSIGHTS_DATABASE_PROBE_TIMEOUT_S from the
operator's .env, and an unset or empty value must give exactly the engine's own default. The
defaults below are copied from analytics-engine v0.12.0 (insights/config.py: parse_schedule_start,
parse_computations; insights/insights.py: RETRY_BACKOFF_BASE_S, DATABASE_PROBE_TIMEOUT_S), not from
this repo.
SCHEDULE_HOURS is read with int() and the engine itself falls back to 24 on blank, zero, negative
or non-integer input (config.py from_env).

The engine reads the two numeric settings with float() and no blank guard, so an empty compose
value would stop it at import: each one must keep its default in compose as well.
"""

from __future__ import annotations

import re

import pytest

from tests.deploy.test_docker_compose_prod import _base_compose


# (compose variable, the engine's default when unset or empty)
ENGINE_DEFAULTS = {
    # Hours between cycles; the engine's own fallback for a blank or invalid value is 24 too.
    "INSIGHTS_SCHEDULE_HOURS": "24",
    # No start time: the first cycle runs shortly after startup.
    "INSIGHTS_SCHEDULE_START": "",
    # Blank means every computation (the engine's twelve), so an empty value is the default.
    "INSIGHTS_COMPUTATIONS": "",
    "INSIGHTS_RETRY_BACKOFF_S": "60",
    "INSIGHTS_DATABASE_PROBE_TIMEOUT_S": "3",
}

_SUBSTITUTION = re.compile(r"\$\{([A-Z0-9_]+):-([^}]*)\}")


def _insights_environment() -> dict[str, str]:
    environment: dict[str, str] = _base_compose()["services"]["insights"]["environment"]
    return environment


def _interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's ``${NAME:-default}``: the default when NAME is unset or empty."""

    def replace(match: re.Match[str]) -> str:
        return env.get(match.group(1)) or match.group(2)

    return _SUBSTITUTION.sub(replace, value)


@pytest.mark.parametrize("name", sorted(ENGINE_DEFAULTS))
def test_insights_passes_the_setting_from_the_environment(name: str) -> None:
    value = _insights_environment()[name]
    expected = f"${{{name}:-{ENGINE_DEFAULTS[name]}}}"
    assert value == expected, f"{name} must read {expected} from .env, not a literal: got {value!r}"


@pytest.mark.parametrize("name", sorted(ENGINE_DEFAULTS))
@pytest.mark.parametrize("supplied", [None, ""], ids=["unset", "empty"])
def test_unset_or_empty_gives_the_engine_default(name: str, supplied: str | None) -> None:
    env = {} if supplied is None else {name: supplied}
    assert _interpolate(_insights_environment()[name], env) == ENGINE_DEFAULTS[name]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("INSIGHTS_SCHEDULE_HOURS", "6"),
        ("INSIGHTS_SCHEDULE_START", "03:00"),
        ("INSIGHTS_COMPUTATIONS", "release_rarity,genre_trends"),
        ("INSIGHTS_RETRY_BACKOFF_S", "120"),
        ("INSIGHTS_DATABASE_PROBE_TIMEOUT_S", "5"),
    ],
)
def test_a_set_value_reaches_the_container_unchanged(name: str, value: str) -> None:
    assert _interpolate(_insights_environment()[name], {name: value}) == value


def test_schedule_hours_is_not_a_literal() -> None:
    value = _insights_environment()["INSIGHTS_SCHEDULE_HOURS"]
    assert value != "24", "INSIGHTS_SCHEDULE_HOURS must read from .env, not be hard-coded to 24"
    assert _interpolate(value, {}) == "24"
