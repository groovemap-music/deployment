"""A public deployment repository needs a security contact and user-facing release notes."""

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_security_policy_uses_private_advisories_and_no_personal_email() -> None:
    policy = (ROOT / "SECURITY.md").read_text()

    assert "security/advisories/new" in policy
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", policy)


def test_changelog_is_dated_and_free_of_owner_only_notes() -> None:
    log = (ROOT / "CHANGELOG.md").read_text()

    assert re.search(r"^## \d{4}-\d{2}-\d{2}$", log, re.MULTILINE)
    assert "SECURITY.md" in log
    assert "lux" not in log.lower()


def test_readme_links_both_files() -> None:
    readme = (ROOT / "README.md").read_text()

    assert "](SECURITY.md)" in readme
    assert "](CHANGELOG.md)" in readme
