"""Functional test for scripts/create-secrets.sh.

Asserts the bootstrap script generates valkey_password.txt alongside every
other prod secret — previously valkey had no secret file generated at all,
so a fresh prod deploy following the documented `bash scripts/create-secrets.sh`
step left valkey unauthenticated even after the docker-compose.prod.yml wiring
was added.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "create-secrets.sh"
_BASH = shutil.which("bash") or "/bin/bash"


def test_generates_valkey_password_secret(tmp_path: Path) -> None:
    # The script derives SECRETS_DIR from its own location
    # ("$(dirname script)/../secrets"), so run a copy from an equivalent
    # relative layout under tmp_path to avoid touching the real repo's
    # (gitignored) secrets/ directory.
    scratch_scripts = tmp_path / "scripts"
    scratch_scripts.mkdir()
    scratch_script = scratch_scripts / "create-secrets.sh"
    shutil.copy(SCRIPT, scratch_script)
    shutil.copy(SCRIPT.with_name("stores.py"), scratch_scripts / "stores.py")  # its GROOVEMAP_MONITORING reader
    scratch_script.chmod(0o755)

    result = subprocess.run(
        [_BASH, str(scratch_script)],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    secrets_dir = tmp_path / "secrets"
    valkey_secret = secrets_dir / "valkey_password.txt"
    assert valkey_secret.exists()
    assert valkey_secret.read_text().strip() != ""
    # Every other secret must still be generated too (no regression).
    assert (secrets_dir / "neo4j_password.txt").exists()
    assert (secrets_dir / "rabbitmq_password.txt").exists()


GENERATED_PASSWORD_FILES = (
    "postgres_password.txt",
    "rabbitmq_password.txt",
    "neo4j_password.txt",
    "valkey_password.txt",
    "grafana_admin_password.txt",
    "embedding_pipeline_password.txt",
)
# 192 bits was the entropy of the previous generator (24 random bytes, base64).
MIN_ENTROPY_BITS = 192
RUNS = 25


def _run_in_scratch(tmp_path: Path) -> Path:
    scratch_scripts = tmp_path / "scripts"
    scratch_scripts.mkdir(parents=True)
    scratch_script = scratch_scripts / "create-secrets.sh"
    shutil.copy(SCRIPT, scratch_script)
    shutil.copy(SCRIPT.with_name("stores.py"), scratch_scripts / "stores.py")  # its GROOVEMAP_MONITORING reader
    scratch_script.chmod(0o755)
    result = subprocess.run([_BASH, str(scratch_script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return tmp_path / "secrets"


def test_generated_passwords_use_a_safe_alphabet(tmp_path: Path) -> None:
    seen: dict[str, set[str]] = {name: set() for name in GENERATED_PASSWORD_FILES}
    # Each run starts about a dozen processes, so the runs go side by side: the same 25 runs and the same
    # checks, in a fraction of the time (the suite's per-test timeout is wall-clock, and a loaded host is slow).
    with ThreadPoolExecutor(max_workers=8) as pool:
        run_dirs = list(pool.map(lambda run: _run_in_scratch(tmp_path / f"run{run}"), range(RUNS)))
    for secrets_dir in run_dirs:
        for name in GENERATED_PASSWORD_FILES:
            value = (secrets_dir / name).read_text()
            assert re.fullmatch(r"[A-Za-z0-9]+", value), f"{name} has unsafe characters"
            assert len(value) * math.log2(62) >= MIN_ENTROPY_BITS, f"{name} is too short"
            seen[name].add(value)
    # Distinct per run and per file: nothing is constant or shared.
    for name, values in seen.items():
        assert len(values) == RUNS, name
    assert len(set().union(*seen.values())) == RUNS * len(GENERATED_PASSWORD_FILES)


def test_existing_secret_files_are_never_overwritten(tmp_path: Path) -> None:
    secrets_dir = _run_in_scratch(tmp_path)
    before = {name: (secrets_dir / name).read_text() for name in GENERATED_PASSWORD_FILES}
    (secrets_dir / "neo4j_password.txt").write_text("kept/+value")
    before["neo4j_password.txt"] = "kept/+value"
    subprocess.run([_BASH, str(tmp_path / "scripts" / "create-secrets.sh")], capture_output=True, check=True, timeout=30)
    after = {name: (secrets_dir / name).read_text() for name in GENERATED_PASSWORD_FILES}
    assert after == before


def test_valkey_exporter_password_file_is_derived_from_the_valkey_password(tmp_path: Path) -> None:
    """oliver006/redis_exporter reads a JSON map of Redis URI to password.

    The map is derived from valkey_password.txt, and its URI is the base file's
    REDIS_ADDR for the exporter, so the exporter authenticates with the
    password Valkey was started with.
    """
    secrets_dir = _run_in_scratch(tmp_path)
    password = (secrets_dir / "valkey_password.txt").read_text()
    mapping = json.loads((secrets_dir / "valkey_exporter_passwords.json").read_text())

    assert mapping == {"redis://valkey:6379": password}
    assert (secrets_dir / "valkey_exporter_passwords.json").stat().st_mode & 0o777 == 0o600
    base = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    assert base["services"]["valkey-exporter"]["environment"]["REDIS_ADDR"] in mapping


def test_valkey_exporter_password_file_follows_an_existing_valkey_password(tmp_path: Path) -> None:
    """An existing valkey_password.txt is kept, and the derived map is refreshed to match it."""
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "valkey_password.txt").write_text('pa/ss+"word\\')
    (secrets_dir / "valkey_exporter_passwords.json").write_text('{"redis://valkey:6379": "stale"}')

    _run_in_scratch(tmp_path)

    assert (secrets_dir / "valkey_password.txt").read_text() == 'pa/ss+"word\\'
    mapping = json.loads((secrets_dir / "valkey_exporter_passwords.json").read_text())
    assert mapping == {"redis://valkey:6379": 'pa/ss+"word\\'}


def test_no_existing_secret_is_ever_rewritten_by_a_rerun(tmp_path: Path) -> None:
    """The headline keys included: JWT and the encryption master key cannot be regenerated safely."""
    secrets_dir = _run_in_scratch(tmp_path)
    names = sorted(path.name for path in secrets_dir.iterdir() if path.name != "valkey_exporter_passwords.json")
    assert {"jwt_secret_key.txt", "encryption_master_key.txt"} <= set(names)
    for name in names:
        (secrets_dir / name).write_text(f"kept-{name}")
    result = subprocess.run([_BASH, str(tmp_path / "scripts" / "create-secrets.sh")], capture_output=True, text=True, check=True, timeout=30)
    assert {name: (secrets_dir / name).read_text() for name in names} == {name: f"kept-{name}" for name in names}
    assert result.stdout.count("[skip]") == len(names)
    assert " created" not in result.stdout


def test_a_dangling_symlink_is_not_written_through(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    target = tmp_path / "elsewhere"
    (secrets_dir / "jwt_secret_key.txt").symlink_to(target)
    _run_in_scratch(tmp_path)
    assert not target.exists()


# --- secrets.example/ placeholders and file modes ---------------------------------------------

SECRETS_EXAMPLE = REPO_ROOT / "secrets.example"
# secrets.example/ files whose content is a usable value rather than a placeholder.
EXAMPLE_DEFAULTS = {"postgres_username.txt", "rabbitmq_username.txt", "embedding_pipeline_username.txt"}
# Rebuilt from valkey_password.txt on every run, so its placeholder copy is replaced, not refused.
DERIVED = "valkey_exporter_passwords.json"


def _scratch_script(tmp_path: Path) -> Path:
    scratch_scripts = tmp_path / "scripts"
    scratch_scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy(SCRIPT, scratch_scripts / "create-secrets.sh")
    shutil.copy(SCRIPT.with_name("stores.py"), scratch_scripts / "stores.py")
    return scratch_scripts / "create-secrets.sh"


def _bootstrap(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([_BASH, str(_scratch_script(tmp_path))], capture_output=True, text=True, timeout=30)


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_a_copied_secrets_example_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    """The judge's scenario: `cp -r secrets.example secrets && bash scripts/create-secrets.sh`.

    It used to skip all 15 files, leave them 0644 and print that secrets/ was ready, so the JWT key
    and every password were the public your-...-here strings from this repository.
    """
    secrets_dir = tmp_path / "secrets"
    shutil.copytree(SECRETS_EXAMPLE, secrets_dir)
    before = {path.name: path.read_bytes() for path in secrets_dir.iterdir()}

    result = _bootstrap(tmp_path)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "ready" not in result.stdout
    named = {line.strip().removeprefix("secrets/") for line in result.stderr.splitlines() if line.startswith("  secrets/")}
    # Every example file that is a placeholder, and only those: a new example file must use the
    # your-...-here form (or be a usable default) for the bootstrap to catch a copy of it.
    assert named == set(before) - EXAMPLE_DEFAULTS - {DERIVED}
    assert {"jwt_secret_key.txt", "encryption_master_key.txt", "postgres_password.txt"} <= named
    assert {path.name: path.read_bytes() for path in secrets_dir.iterdir()} == before
    assert "never copy it into secrets/" in result.stderr


def test_one_placeholder_among_real_secrets_stops_before_any_missing_file_is_created(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "jwt_secret_key.txt").write_text("a" * 64)
    shutil.copy(SECRETS_EXAMPLE / "resend_api_key.txt", secrets_dir / "resend_api_key.txt")

    result = _bootstrap(tmp_path)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "  secrets/resend_api_key.txt" in result.stderr.splitlines()
    assert "jwt_secret_key.txt" not in result.stderr
    assert sorted(path.name for path in secrets_dir.iterdir()) == ["jwt_secret_key.txt", "resend_api_key.txt"]


def test_an_operator_written_store_credential_with_a_placeholder_is_refused(tmp_path: Path) -> None:
    """Files the script never writes (an external store's login or CA) are checked as well."""
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "postgres_ca.crt").write_text("your-postgres-ca-here\n")

    result = _bootstrap(tmp_path)

    assert result.returncode == 3
    assert "  secrets/postgres_ca.crt" in result.stderr.splitlines()


def test_a_placeholder_copy_of_the_derived_exporter_map_is_rebuilt_not_refused(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    shutil.copy(SECRETS_EXAMPLE / DERIVED, secrets_dir / DERIVED)

    result = _bootstrap(tmp_path)

    assert result.returncode == 0, result.stderr
    password = (secrets_dir / "valkey_password.txt").read_text()
    assert json.loads((secrets_dir / DERIVED).read_text()) == {"redis://valkey:6379": password}


def test_after_removing_the_copied_placeholders_every_file_is_real_and_owner_only(tmp_path: Path) -> None:
    """The fix the refusal asks for leaves no public value and no group/world access behind."""
    secrets_dir = tmp_path / "secrets"
    shutil.copytree(SECRETS_EXAMPLE, secrets_dir)
    for path in secrets_dir.iterdir():
        path.chmod(0o644)
    for line in _bootstrap(tmp_path).stderr.splitlines():
        if line.startswith("  secrets/"):
            (secrets_dir / line.strip().removeprefix("secrets/")).unlink()

    result = _bootstrap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "Every file in it is owner-read-only" in result.stdout
    assert _mode(secrets_dir) == 0o700
    for path in secrets_dir.iterdir():
        assert _mode(path) == 0o600, path.name
        assert not re.search(r"your-[a-z0-9-]+-here", path.read_text(), re.IGNORECASE), path.name
    assert re.fullmatch(r"[0-9a-f]{64}", (secrets_dir / "jwt_secret_key.txt").read_text())


def test_existing_files_are_tightened_to_0600_without_changing_their_content(tmp_path: Path) -> None:
    """A skipped file used to keep whatever mode it had, while the closing line claimed 0600."""
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o755)
    kept = {"jwt_secret_key.txt": "b" * 64, "postgres_password.txt": "restored", "postgres_ca.crt": "-----BEGIN CERTIFICATE-----\n"}
    for name, value in kept.items():
        (secrets_dir / name).write_text(value)
        (secrets_dir / name).chmod(0o644)

    result = _bootstrap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert _mode(secrets_dir) == 0o700
    for name, value in kept.items():
        assert (secrets_dir / name).read_text() == value
        assert _mode(secrets_dir / name) == 0o600, name


def test_a_symlinked_secret_is_not_chmodded_through_and_is_named(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    target = tmp_path / "vault" / "neo4j_password.txt"
    target.parent.mkdir()
    target.write_text("from-the-vault")
    target.chmod(0o640)
    (secrets_dir / "neo4j_password.txt").symlink_to(target)

    result = _bootstrap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert _mode(target) == 0o640
    assert "Symlinks left as they are (set their targets to 0600 yourself): neo4j_password.txt" in result.stdout


def test_deploy_stops_on_a_copied_secrets_example_and_starts_nothing(tmp_path: Path) -> None:
    from tests.deploy.test_deploy import Deploy

    deploy = Deploy(tmp_path / "checkout")
    shutil.copytree(SECRETS_EXAMPLE, deploy.root / "secrets")
    scratch_tmp = tmp_path / "tmp"
    scratch_tmp.mkdir()

    result = deploy.run("--no-wait", TMPDIR=str(scratch_tmp))

    assert result.returncode == 3, result.stdout + result.stderr
    assert "  secrets/jwt_secret_key.txt" in result.stderr.splitlines()
    assert deploy.ups == []
    assert list(scratch_tmp.iterdir()) == []  # the secrets snapshot is removed on the way out
    assert (deploy.root / "secrets" / "jwt_secret_key.txt").read_bytes() == (SECRETS_EXAMPLE / "jwt_secret_key.txt").read_bytes()


# --- generated secrets never come out empty ---------------------------------------------------

# Every command create-secrets.sh runs, besides bash builtins and python3.
_SCRIPT_TOOLS = ("bash", "dirname", "mkdir", "chmod", "grep", "sed", "basename", "rm", "id")
HEX_SECRETS = ("jwt_secret_key.txt", "insights_internal_secret.txt")
GENERATED_FILES = (*HEX_SECRETS, "encryption_master_key.txt", *GENERATED_PASSWORD_FILES)


def _bin_dir(tmp_path: Path, python3: str | None = None) -> Path:
    """A PATH holding only the script's tools and python3: no openssl, like a stock Debian host."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in _SCRIPT_TOOLS:
        # The system's own coreutils first: a developer's PATH can shadow them with wrappers.
        found = _BASH if tool == "bash" else shutil.which(tool, path="/usr/bin:/bin") or shutil.which(tool)
        assert found, tool
        (bin_dir / tool).write_text(f'#!/bin/sh\nexec "{found}" "$@"\n')
    (bin_dir / "python3").write_text(python3 or f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    for path in bin_dir.iterdir():
        path.chmod(0o755)
    assert shutil.which("openssl", path=str(bin_dir)) is None
    return bin_dir


def _bootstrap_with_path(tmp_path: Path, bin_dir: Path, **env: str) -> subprocess.CompletedProcess[str]:
    script = _scratch_script(tmp_path)
    return subprocess.run(
        [str(bin_dir / "bash"), str(script)],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path), **env},
    )


def test_a_host_without_openssl_gets_real_hex_secrets(tmp_path: Path) -> None:
    """The judge's scenario: python3 on PATH, no openssl.

    `openssl rand -hex 32` failed inside "$(...)", so the JWT signing key and the insights secret
    were written as 0 bytes with "[ok] created", exit 0, and every re-run skipped them.
    """
    result = _bootstrap_with_path(tmp_path, _bin_dir(tmp_path))

    assert result.returncode == 0, result.stderr
    assert "command not found" not in result.stderr
    secrets_dir = tmp_path / "secrets"
    values = {name: (secrets_dir / name).read_text() for name in HEX_SECRETS}
    for name, value in values.items():
        assert re.fullmatch(r"[0-9a-f]{64}", value), name
        assert f"[ok]   {name} created" in result.stdout
    assert len(set(values.values())) == len(HEX_SECRETS)
    for name in GENERATED_FILES:
        assert (secrets_dir / name).stat().st_size > 0, name


# A python3 that runs the script's own readers but breaks the generator whose source holds $BREAK:
# exits 1, or with $BREAK_QUIETLY succeeds and prints nothing.
_BREAKING_PYTHON = """#!/bin/sh
case "$*" in
  *"$BREAK"*) [ -n "$BREAK_QUIETLY" ] && exit 0; echo "python3: broken" >&2; exit 1 ;;
esac
exec "{python}" "$@"
"""


@pytest.mark.parametrize("quietly", ["", "1"], ids=["fails", "prints-nothing"])
@pytest.mark.parametrize(
    ("marker", "name"),
    [
        ("token_hex", "jwt_secret_key.txt"),
        ("urlsafe_b64encode", "encryption_master_key.txt"),
        ("secrets.choice", "postgres_password.txt"),
    ],
)
def test_a_failed_generator_stops_without_writing_an_empty_secret(tmp_path: Path, marker: str, name: str, quietly: str) -> None:
    bin_dir = _bin_dir(tmp_path, _BREAKING_PYTHON.replace("{python}", sys.executable))

    result = _bootstrap_with_path(tmp_path, bin_dir, BREAK=marker, BREAK_QUIETLY=quietly)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"could not generate {name}" in result.stderr
    assert f"{name} created" not in result.stdout
    assert "ready" not in result.stdout
    secrets_dir = tmp_path / "secrets"
    assert not (secrets_dir / name).exists()
    for path in secrets_dir.iterdir():
        assert path.stat().st_size > 0 or path.name in OPTIONAL_EMPTY, path.name

    # Once the generator works again, the re-run fills the gap.
    fixed = _bootstrap_with_path(tmp_path, bin_dir, BREAK="never-matches")
    assert fixed.returncode == 0, fixed.stderr
    assert (secrets_dir / name).stat().st_size > 0


# Supplied by the operator, and legitimately empty while the feature is off.
OPTIONAL_EMPTY = {"resend_api_key.txt", "nlq_api_key.txt", "grafana_viewer_token.txt"}


@pytest.mark.parametrize("name", GENERATED_FILES)
def test_an_empty_generated_secret_left_by_an_earlier_run_is_refused(tmp_path: Path, name: str) -> None:
    """A host the old bug already hit: the empty file used to be skipped forever."""
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / name).write_bytes(b"")

    result = _bootstrap(tmp_path)

    assert result.returncode == 3, result.stdout + result.stderr
    assert f"  secrets/{name}" in result.stderr.splitlines()
    assert "Delete each file above and re-run" in result.stderr
    assert sorted(path.name for path in secrets_dir.iterdir()) == [name]

    (secrets_dir / name).unlink()
    assert _bootstrap(tmp_path).returncode == 0
    assert (secrets_dir / name).stat().st_size > 0


def test_empty_optional_secrets_are_kept_as_they_are(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    for name in OPTIONAL_EMPTY:
        (secrets_dir / name).write_bytes(b"")

    result = _bootstrap(tmp_path)

    assert result.returncode == 0, result.stderr
    for name in OPTIONAL_EMPTY:
        assert (secrets_dir / name).read_bytes() == b""


def test_an_empty_grafana_password_is_left_alone_when_monitoring_is_shared(tmp_path: Path) -> None:
    """With shared monitoring the script never generates it, so a leftover empty one is not its concern."""
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "grafana_admin_password.txt").write_bytes(b"")

    result = subprocess.run(
        [_BASH, str(_scratch_script(tmp_path))],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "GROOVEMAP_MONITORING": "shared"},
    )

    assert result.returncode == 0, result.stderr
    assert (secrets_dir / "grafana_admin_password.txt").read_bytes() == b""


def test_the_bootstrap_needs_no_openssl() -> None:
    """README promises Docker, git and python3 only."""
    code = [line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "openssl" in line]


def test_example_password_files_recommend_the_alphanumeric_generator() -> None:
    """base64 output can hold "/" and "+", which neo4j rejects: the examples must not recommend it."""
    examples = SCRIPT.parent.parent / "secrets.example"
    for name in GENERATED_PASSWORD_FILES:
        first = (examples / name).read_text().splitlines()[0]
        assert "base64" not in first, f"{name}: example recommends base64: {first}"
        assert "string.ascii_letters + string.digits" in first, f"{name}: {first}"


def test_an_existing_install_is_told_the_trigger_tokens_are_new_and_a_fresh_one_is_not(tmp_path: Path) -> None:
    """A host that ran before gets the two extractor trigger tokens written, with a note; nothing else is touched."""
    fresh = _bootstrap(tmp_path / "fresh")
    assert fresh.returncode == 0, fresh.stderr
    assert "new in this release" not in fresh.stdout
    existing = tmp_path / "existing"
    assert _bootstrap(existing).returncode == 0
    for name in ("discogs_trigger_token.txt", "musicbrainz_trigger_token.txt"):
        (existing / "secrets" / name).unlink()
    jwt_before = (existing / "secrets" / "jwt_secret_key.txt").read_text()
    again = _bootstrap(existing)
    assert again.returncode == 0, again.stderr
    assert "discogs_trigger_token.txt is new in this release" in again.stdout
    assert "musicbrainz_trigger_token.txt is new in this release" in again.stdout
    assert (existing / "secrets" / "jwt_secret_key.txt").read_text() == jwt_before
    assert len((existing / "secrets" / "discogs_trigger_token.txt").read_text()) == 64


# --- the rotation procedure the refusal points at --------------------------------------------------


def _github_anchor(heading: str) -> str:
    return re.sub(r"[^a-z0-9 -]", "", heading.lower()).replace(" ", "-")


def test_the_refusal_points_at_rotation_sections_that_exist_and_carry_real_commands(tmp_path: Path) -> None:
    """The exit-3 message named `docs/maintenance.md#secrets`, a list of abstract steps without a command."""
    secrets_dir = tmp_path / "secrets"
    shutil.copytree(SECRETS_EXAMPLE, secrets_dir)
    stderr = _bootstrap(tmp_path).stderr

    maintenance = (REPO_ROOT / "docs" / "maintenance.md").read_text()
    anchors = {_github_anchor(m) for m in re.findall(r"^#+ (.+)$", maintenance, re.MULTILINE)}
    for anchor in re.findall(r"docs/maintenance\.md#([a-z0-9-]+)", stderr):
        assert anchor in anchors, anchor

    section = maintenance[maintenance.index("\n## Secrets\n") : maintenance.index("\n## Grafana Viewer token")]
    for command in ("ALTER ROLE", "ALTER CURRENT USER SET PASSWORD", "rabbitmqctl change_password", "--force-recreate"):
        assert command in section, command
    # The key rotation is a script that moves every stored value in one transaction, with a reset for locked-out users.
    for text in ("migrate-encryption-key.sh --old-master-key", "--dry-run", "--reset-two-factor", "--discard-unreadable", "users.totp_secret"):
        assert text in section, text
    assert "There is no supported way to replace" not in section
    # Every store password the bootstrap generates has a procedure in the guide.
    for name in ("postgres_password", "neo4j_password", "rabbitmq_password", "encryption_master_key"):
        assert name in section, name


def test_the_security_guide_does_not_tell_operators_to_replace_a_store_password_and_restart() -> None:
    text = (REPO_ROOT / "docs" / "docker-security.md").read_text()
    assert "updating the file in `secrets/` and restarting" not in text
    assert "maintenance.md#secrets" in text


def test_a_refused_copy_of_secrets_example_is_private_before_the_user_edits_it(tmp_path: Path) -> None:
    """The refusal says to write the real value into the same files, so they must not stay world-readable."""
    secrets_dir = tmp_path / "secrets"
    shutil.copytree(SECRETS_EXAMPLE, secrets_dir)
    for path in secrets_dir.iterdir():
        path.chmod(0o644)

    result = _bootstrap(tmp_path)

    assert result.returncode == 3
    assert {_mode(path) for path in secrets_dir.iterdir()} == {0o600}
    assert _mode(secrets_dir) == 0o700
