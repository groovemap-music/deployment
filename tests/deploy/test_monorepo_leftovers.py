"""This repository was split out of a monorepo; none of that, and no owner-only wording, may come back."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]

# This repository has no Dockerfile, extractor, dashboard or JavaScript: those belong to the service repositories.
OLD_MONOREPO_NAMES = ("cargo", "rustfmt", "tarpaulin", "node_modules", "tailwind", "extractor/", "dashboard/", "explore/")
OWNER_ONLY_PHRASES = ("as the operator already does", "as the owner does", "my homelab", "my host")


def test_no_docker_build_context_ignore_file() -> None:
    assert not (ROOT / ".dockerignore").exists(), "there is no Dockerfile here, so nothing reads .dockerignore"


def test_gitignore_has_no_monorepo_sections() -> None:
    text = (ROOT / ".gitignore").read_text().casefold()
    assert [name for name in OLD_MONOREPO_NAMES if name in text] == []


def test_unversioned_repository_has_no_commitizen_release_config() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "commitizen" not in pyproject.get("tool", {})
    assert not any(re.match(r"commitizen\b", dep) for dep in pyproject["dependency-groups"]["dev"])


def test_user_facing_scripts_have_no_owner_only_wording() -> None:
    found = [
        f"{path.relative_to(ROOT)}: {phrase}"
        for path in sorted((ROOT / "scripts").glob("*.py"))
        for phrase in OWNER_ONLY_PHRASES
        if phrase in path.read_text().casefold()
    ]
    assert found == []


def test_status_points_at_the_readme_main_path() -> None:
    text = (ROOT / "scripts" / "status.py").read_text()
    assert "run `just deploy`" not in text
    assert "bash scripts/deploy.sh" in text
