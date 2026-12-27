"""The deploy-time scripts must run on a stock distro python3 (3.10: Ubuntu 22.04, 3.11: Debian 12).

`uv run --python 3.10` provisions the interpreter, so this executes the scripts rather than only
compiling them: syntax (PEP 758 `except A, B`), 3.11+ stdlib names (datetime.UTC) and third-party
imports all fail here. There is no skip: without uv the test fails, because a green run that
never touched 3.10 is the failure this test exists to prevent.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
MIN_PYTHON = "3.10"
UV = shutil.which("uv")
# Deploy-time entry points with a --help. env-init.py loads check-images.py (a validator that imports
# yaml inside check_compose), so the probe below covers that import path instead.
HELP_SCRIPTS = ("deploy_helpers.py", "discogs_import_status.py", "env-init.py", "pg_upgrade.py", "recovery_manifest.py", "status.py")

# A script an operator recipe or a shell caller runs on the host's own python3 goes through operator-python.sh
# (`{{operator_python}} scripts/x.py`, `bash scripts/operator-python.sh scripts/x.py`) or deploy.sh's ${PYTHON[@]}.
OPERATOR_CALL = re.compile(r'(?:operator_python\}\}|operator-python\.sh"?|\$\{PYTHON\[@\]\}"?)\s+"?\S*?(scripts/[\w-]+\.py)')


def operator_scripts() -> set[str]:
    """Every script the operator recipes and shell scripts run on the host python3, found rather than listed."""
    sources = [ROOT / "Justfile", *sorted((ROOT / "scripts").glob("*.sh"))]
    return {match for source in sources for match in OPERATOR_CALL.findall(source.read_text())}


# Loads each script by path (as env-init.py does) and exercises code that differs across versions.
PROBE = """
import importlib.util, sys
from pathlib import Path

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

scripts = Path(sys.argv[1]) / "scripts"
status = load("discogs_import_status", scripts / "discogs_import_status.py")
helpers = load("deploy_helpers", scripts / "deploy_helpers.py")
env_init = load("env_init", scripts / "env-init.py")
stores = helpers.stores
assert stores is status.stores, "one store-access layer"
assert stores.read_stores({"GROOVEMAP_POSTGRES": "external"}, {}).overlays == ["docker-compose.external-postgres.yml"]
assert stores.version_tuple("v0.5.0") == (0, 5, 0) and stores.version_tuple("unreleased") is None
policy = helpers.load_image_policy()
assert stores.floor_problems("postgres", policy.EXTERNAL_STORE_FLOORS, policy.RELEASED_IMAGE_VERSIONS, policy.RELEASED_IMAGE_DIGESTS, policy.IMAGE_OWNERS, {}, {})
assert "yaml" not in sys.modules, "yaml must stay a lazy import in check-images.py"
for stamp in ("2026-10-01T01:25:43.89805+00:00", "2026-10-01T00:00:00Z", "2026-10-01T01:25:43.5+00:00"):
    assert status._timestamp(stamp).tzinfo is not None, stamp
digests = env_init.load_release_digests()
assert digests and "yaml" not in sys.modules
print(sys.version_info[:2])
"""


def _python310(*args: str) -> subprocess.CompletedProcess[str]:
    assert UV is not None, f"uv is required to run the tests under Python {MIN_PYTHON}; install it (https://docs.astral.sh/uv/)"
    return subprocess.run(
        [UV, "run", "--no-project", "--python", MIN_PYTHON, "python", "-I", *args],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        cwd=ROOT,
    )


@pytest.mark.parametrize("script", HELP_SCRIPTS)
def test_script_help_runs_on_python_3_10(script: str) -> None:
    result = _python310(f"scripts/{script}", "--help")
    assert result.returncode == 0, result.stderr


def test_deploy_time_code_paths_run_on_python_3_10_with_only_the_stdlib() -> None:
    result = _python310("-c", PROBE, str(ROOT))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"({MIN_PYTHON.replace('.', ', ')})"


def test_env_init_writes_env_on_python_3_10(tmp_path: Path) -> None:
    for relative in ("scripts/env-init.py", "scripts/check-images.py", "scripts/deploy_helpers.py", "scripts/stores.py", ".env.example"):
        (tmp_path / relative).parent.mkdir(exist_ok=True)
        shutil.copy(ROOT / relative, tmp_path / relative)
    for _ in range(2):
        result = _python310(str(tmp_path / "scripts" / "env-init.py"), "--force")
        assert result.returncode == 0, result.stderr
    assert "REPLACE_WITH_64_HEX_CHARACTERS" not in (tmp_path / ".env").read_text()
    assert len(list(tmp_path.glob(".env.*.bak"))) == 1
    (tmp_path / ".env").write_text((tmp_path / ".env").read_text() + "WEB_BIND_ADDRESS=10.0.0.5\n")
    result = _python310(str(tmp_path / "scripts" / "env-init.py"))
    assert result.returncode == 0, result.stderr
    assert "WEB_BIND_ADDRESS=10.0.0.5" in (tmp_path / ".env").read_text()


def test_discovery_finds_the_known_operator_scripts() -> None:
    """Guards the pattern itself: a regex that matched nothing would make the next two tests vacuous."""
    assert {"scripts/recovery_manifest.py", "scripts/status.py", "scripts/check_app_secrets.py", "scripts/deploy_helpers.py"} <= operator_scripts()


def test_every_operator_script_is_held_to_python_3_10_syntax() -> None:
    """The formatter keeps PEP 758 `except A, B` out only for a script listed in per-file-target-version."""
    configured = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"]["per-file-target-version"]
    missing = sorted(script for script in operator_scripts() if configured.get(script) != "py310")
    assert not missing, f"add these to [tool.ruff.per-file-target-version] as py310: {missing}"


@pytest.mark.parametrize("script", sorted(operator_scripts()))
def test_every_operator_script_imports_and_answers_help_on_python_3_10(script: str) -> None:
    result = _python310(script, "--help")
    assert result.returncode == 0, result.stderr


def test_the_app_secrets_check_runs_both_modes_on_python_3_10(tmp_path: Path) -> None:
    good_key = base64.urlsafe_b64encode(bytes(range(32))).decode()
    render = json.dumps({"services": {"api": {"environment": {"JWT_SECRET_KEY": "a1" * 32, "ENCRYPTION_MASTER_KEY": good_key}}}})
    rendered = subprocess.run(
        [UV or "uv", "run", "--no-project", "--python", MIN_PYTHON, "python", "-I", "scripts/check_app_secrets.py", "rendered"],
        input=render,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        cwd=ROOT,
    )
    assert rendered.returncode == 0, rendered.stderr
    (tmp_path / "jwt_secret_key.txt").write_text("a1" * 32)
    (tmp_path / "encryption_master_key.txt").write_text(good_key)
    assert _python310("scripts/check_app_secrets.py", "files", "--secrets-dir", str(tmp_path)).returncode == 0
    (tmp_path / "jwt_secret_key.txt").write_text("tooSmall")
    assert _python310("scripts/check_app_secrets.py", "files", "--secrets-dir", str(tmp_path)).returncode == 3
