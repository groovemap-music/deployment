"""Automation policy for ordinary, scheduled, and dependency-update changes."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github" / "workflows" / "ci.yml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
just_executable = shutil.which("just")
if just_executable is None:
    raise RuntimeError("just is required to validate the recipe graph")
JUST: str = just_executable


# Recipes beyond the shared capability vocabulary (automation docs/justfile-contract.md, "Repository-specific extensions").
REPOSITORY_EXTENSIONS = {
    "app-secrets",
    "catalog-reset",
    "config",
    "config-prod",
    "deploy",
    "discogs-import-status",
    "down",
    "embeddings-provision-login",
    "embeddings-run",
    "env-init",
    "hygiene",
    "app-secrets-check",
    "app-secrets-check-files",
    "performance",
    "pg-upgrade",
    "recovery-manifest",
    "rehearse-catalog-reset",
    "secrets-bootstrap",
    "similar-artists-run",
    "smoke",
    "smoke-erasure",
    "smoke-homelab",
    "smoke-infra",
    "smoke-media",
    "smoke-pg-upgrade",
    "smoke-released",
    "smoke-released-fixture",
    "source-check",
    "status",
}
SHARED_RECIPES = {
    "audit",
    "build",
    "check",
    "coverage",
    "default",
    "install-check",
    "license-check",
    "secret-scan",
    "setup",
    "test",
    "typecheck",
}


def dry_run(*recipes: str) -> list[str]:
    result: subprocess.CompletedProcess[str] = subprocess.run(
        (JUST, "--dry-run", *recipes),
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    # The maintainer-only uv guard (_require-uv) is not part of the validation graph under test.
    return [line for line in result.stderr.splitlines() if not line.startswith("command -v uv ")]


def test_ci_uses_immutable_public_automation() -> None:
    text = CI.read_text()
    references = re.findall(r"uses:\s+groovemap-music/automation/[^@\s]+@([^\s]+)", text)
    assert references
    assert all(re.fullmatch(r"[0-9a-f]{40}", reference) for reference in references)
    assert "@main" not in text


# Shape of an automation pin Dependabot can move: a full commit SHA, then a version comment.
# The check is on shape only, so each release bump keeps passing without a test edit.
AUTOMATION_PIN_SHAPE = re.compile(r"uses:\s+groovemap-music/automation/\S+@[0-9a-f]{40} # v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


@pytest.mark.parametrize(
    "line",
    [
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8e00573c94eac5e4f9a5cad6b989b51f6572fde5 # v0.1.0",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8e00573c94eac5e4f9a5cad6b989b51f6572fde5 # v10.20.30",
    ],
)
def test_automation_pin_shape_accepts_sha_with_version_comment(line: str) -> None:
    assert AUTOMATION_PIN_SHAPE.fullmatch(line)


@pytest.mark.parametrize(
    "line",
    [
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8e00573c94eac5e4f9a5cad6b989b51f6572fde5",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8e00573c94eac5e4f9a5cad6b989b51f6572fde5 # main",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8e00573c94eac5e4f9a5cad6b989b51f6572fde5 # v0.1",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8E00573C94EAC5E4F9A5CAD6B989B51F6572FDE5 # v0.1.0",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@8e00573c94 # v0.1.0",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@main # v0.1.0",
        "uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@v0.1.0",
    ],
)
def test_automation_pin_shape_rejects_unversioned_or_short_refs(line: str) -> None:
    assert AUTOMATION_PIN_SHAPE.fullmatch(line) is None


def test_ci_pins_automation_with_sha_and_version_comment() -> None:
    lines = [line.strip() for line in CI.read_text().splitlines() if "groovemap-music/automation/" in line]
    assert lines
    assert all(AUTOMATION_PIN_SHAPE.fullmatch(line) for line in lines)


def test_ci_runs_the_same_required_graph_for_every_pull_request() -> None:
    text = CI.read_text()
    assert "pull_request:" in text
    assert "pull_request_target:" not in text
    assert "github.actor" not in text
    assert "dependabot[bot]" not in text
    assert re.search(r"^  required:\n", text, re.MULTILINE)

    for required_input in (
        "setup-command",
        "check-command",
        "coverage-command",
        "audit-command",
        "license-command",
        "secret-scan-command",
        "package-command",
        "install-command",
        "coverage-files",
    ):
        assert f"{required_input}:" in text


def test_ci_runs_scheduled_security_and_validation_checks() -> None:
    text = CI.read_text()
    assert "schedule:" in text
    assert text.count("cron:") == 2
    assert "audit-command: just audit" in text
    assert "secret-scan-command: just secret-scan" in text
    assert "license-command: just license-check" in text


def test_dependabot_covers_every_repository_ecosystem_with_ci_labels() -> None:
    config = yaml.safe_load(DEPENDABOT.read_text())
    updates = config["updates"]
    assert {update["package-ecosystem"] for update in updates} == {"docker-compose", "github-actions", "uv"}
    for update in updates:
        assert "dependencies" in update["labels"]
        assert update["open-pull-requests-limit"] > 0


def test_retired_automation_is_absent() -> None:
    active_files = [*ROOT.glob("renovate*"), *(ROOT / ".github" / "workflows").glob("*claude*")]
    assert not active_files


def test_recipe_dag_preserves_the_required_validation_graph() -> None:
    expected = [
        "uvx --from ruff==0.16.4 ruff format --check .",
        "uvx --from ruff==0.16.4 ruff check .",
        "uv run python scripts/check-images.py",
        "uv run python scripts/check-dashboards.py",
        "uv run python scripts/check-rabbitmq-dlq-policy.py",
        "git ls-files -z -- '*.sh' | xargs -0 shellcheck -x",
        "uv run python scripts/check-licenses.py",
        'uv run pip-licenses --fail-on "GPL-2.0-only;GPL-3.0-only;AGPL-3.0-only"',
        "bash scripts/check-compose.sh",
        "gitleaks git --config .gitleaks.toml --redact --no-banner",
        "bash scripts/secret-scan-worktree.sh",
        *dry_run("hygiene", "--base", "origin/main"),
        "uv run mypy",
        "uv run pytest --cov=scripts --cov-report=term-missing --cov-report=xml",
    ]
    assert dry_run("check") == expected


def test_public_recipe_surface_remains_stable() -> None:
    result: subprocess.CompletedProcess[str] = subprocess.run(
        (JUST, "--summary"),
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert not SHARED_RECIPES & REPOSITORY_EXTENSIONS
    assert set(result.stdout.split()) == SHARED_RECIPES | REPOSITORY_EXTENSIONS


def test_setup_fetches_the_pinned_hygiene_script_and_check_only_runs_it() -> None:
    assert "just hygiene --fetch" in dry_run("setup")
    assert "set -- --base origin/main" in dry_run("check")
    assert "just hygiene --fetch" not in dry_run("check")
    assert "set -- --fetch" not in dry_run("check")
    assert "setup-command: just setup" in CI.read_text()


def test_equivalent_public_recipes_share_one_command_body() -> None:
    justfile = (ROOT / "Justfile").read_text()
    test_command = "uv run pytest --cov=scripts --cov-report=term-missing --cov-report=xml"
    compose_command = "bash scripts/check-compose.sh"

    assert justfile.count(test_command) == 1
    assert justfile.count(compose_command) == 1
    assert dry_run("test") == dry_run("coverage") == [test_command]
    assert dry_run("build") == dry_run("install-check") == [compose_command]


def test_live_network_and_stateful_recipes_stay_outside_check() -> None:
    expanded_check = set(dry_run("check"))
    outside_check = {
        "uv run pip-audit",
        "docker compose config",
        "docker compose -f docker-compose.yml -f docker-compose.prod.yml config",
        "bash scripts/create-secrets.sh",
        "bash scripts/run-perftest.sh",
        "bash scripts/run-embeddings.sh",
        "bash scripts/run-similar-artists.sh",
        "bash scripts/provision-embedding-pipeline-login.sh",
        "docker compose up -d --wait",
        "docker compose ps",
        "bash scripts/smoke-erasure.sh",
        "bash scripts/smoke-homelab.sh",
        "bash scripts/smoke-media.sh",
        "bash scripts/smoke-released-fixture.sh",
        "bash scripts/smoke-infra.sh",
        "bash scripts/smoke-released-stack.sh",
        'uv run python scripts/discogs_import_status.py "$@"',
        "docker compose down",
    }
    assert expanded_check.isdisjoint(outside_check)


def test_ci_has_a_caller_owned_automation_pin_job() -> None:
    workflow = yaml.safe_load(CI.read_text())
    job = workflow["jobs"]["automation-pin"]
    assert job["name"] == "Automation pin"
    assert "uses" not in job
    assert job["runs-on"]
    assert job["permissions"] == {"contents": "read"}
    assert "secrets" not in job and "needs" not in job
    steps = job["steps"]
    assert [step.get("uses", "").split("@")[0] for step in steps] == ["actions/checkout", ""]
    assert re.fullmatch(r"actions/checkout@[0-9a-f]{40}( # .*)?", steps[0]["uses"])
    assert steps[1]["run"] == "python3 -I -B scripts/verify_automation_pin.py"
    # Nothing the pinned code controls may gate or feed the check.
    assert "automation-pin" not in str(workflow["jobs"]["required"])
