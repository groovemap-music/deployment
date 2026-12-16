"""The Discogs OAuth settings reach catalog-api and are documented where operators look.

catalog-api reads DISCOGS_OAUTH_CALLBACK_URL and DISCOGS_USER_AGENT from its environment. Before this
was wired, neither compose file passed them to the api service and .env.example did not list them, so
an operator who set them in .env was silently ignored. The rendered Compose behaviour (unset stays
unset, set is passed through) is checked by scripts/check-compose.sh, which runs docker compose; these
tests pin the source text it depends on, so they run without Docker.
"""

from __future__ import annotations

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "docker-compose.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
CONFIGURATION = REPO_ROOT / "docs" / "configuration.md"
VARIABLES = ("DISCOGS_OAUTH_CALLBACK_URL", "DISCOGS_USER_AGENT")


def _api_block(text: str) -> str:
    match = re.search(r"^  api:\n(.*?)(?=^  \S)", text, re.MULTILINE | re.DOTALL)
    assert match, "docker-compose.yml must define the api service"
    return match.group(1)


def test_api_passes_both_discogs_settings_through_without_defaulting_them() -> None:
    api = _api_block(COMPOSE.read_text())
    for name in VARIABLES:
        # A bare key (null value) passes .env through and stays unset otherwise. A "${NAME:-}" form
        # would hand catalog-api an empty User-Agent instead of its default.
        assert re.search(rf"^      {name}:\s*$", api, re.MULTILINE), f"api must pass {name} through as a bare key"
        assert f'{name}: "${{' not in api, f"{name} must not default to an empty value"


def test_env_example_lists_both_discogs_settings_commented() -> None:
    text = ENV_EXAMPLE.read_text()
    for name in VARIABLES:
        assert re.search(rf"^# {name}=", text, re.MULTILINE), f".env.example must list {name} as a commented line"


def test_env_example_callback_example_is_shaped_like_the_explore_callback_page() -> None:
    text = ENV_EXAMPLE.read_text()
    match = re.search(r"^# DISCOGS_OAUTH_CALLBACK_URL=(\S+)", text, re.MULTILINE)
    assert match, ".env.example must show a commented DISCOGS_OAUTH_CALLBACK_URL example"
    assert match.group(1).strip('"').endswith("/oauth-discogs-callback.html")


def test_configuration_docs_call_the_callback_browser_reachable_not_public() -> None:
    text = CONFIGURATION.read_text()
    assert "Public callback URL" not in text
    assert "public Discogs OAuth callback" not in text
    assert "Discogs itself never calls it" in text
    assert "Callback URL" in text


def test_configuration_effective_compose_inputs_list_both_settings() -> None:
    text = CONFIGURATION.read_text()
    section = text.split("### Effective Compose inputs", 1)[1].split("\n### ", 1)[0]
    for name in VARIABLES:
        assert f"`{name}`" in section, f"the Effective Compose inputs table must list {name}"
