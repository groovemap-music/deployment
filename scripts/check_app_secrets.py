#!/usr/bin/env python3
"""Will catalog-api v0.22.0 or newer start with these two secrets? `just app-secrets-check`.

catalog-api refuses to start with a JWT_SECRET_KEY under 32 bytes or the documentation placeholder, and with an
ENCRYPTION_MASTER_KEY that is not URL-safe base64 of exactly 32 bytes. This reads the values the way the service
gets them and reports names and reasons only: it never prints a value, a length or a fingerprint.

    docker compose ... config --format json | check_app_secrets.py rendered
    check_app_secrets.py files [--secrets-dir secrets]

`rendered` judges what Compose will hand the api (so .env, the shell and an override are all accounted for, and
.env itself is never opened here). `files` judges the production secret files. Exit 0 when both are usable,
3 when one is not, 2 on a usage error. Standard library only (python3 >= 3.10).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import sys
from pathlib import Path
from typing import Any


JWT_MIN_BYTES = 32
# Values this repository or catalog-api's documentation has published: anyone can forge a login with them.
PUBLISHED_JWT = frozenset(
    {
        "dev-secret-change-in-production-use-a-256-bit-random-key",
        "dev-secret-key-not-for-production",
        "your-secret-key-here",
        "replace-with-at-least-32-random-bytes",
    }
)
# The secrets.example/ placeholders all read your-<what>-here (the rule scripts/create-secrets.sh applies).
PLACEHOLDER = re.compile(r"your-[a-z0-9-]+-here")
JWT_FILE = "jwt_secret_key.txt"
KEY_FILE = "encryption_master_key.txt"


def jwt_problem(value: str) -> str | None:
    if "\n" in value or PLACEHOLDER.fullmatch(value):
        return "is a placeholder or not a single line, so it is not a secret"
    if len(value.encode()) < JWT_MIN_BYTES:
        return "is empty or shorter than 32 bytes, so catalog-api refuses to start"
    if value in PUBLISHED_JWT or value.startswith("dev-secret-"):
        return "is a value that has been published, so anyone could forge a sign-in"
    return None


def key_problem(value: str) -> str | None:
    """None when empty is not allowed here: the deployment always sets a key."""
    if PLACEHOLDER.fullmatch(value.strip()):
        return "is a placeholder from the documentation, not a key"
    if not value:
        return "is empty, so Discogs linking answers 503 and nothing is encrypted"
    try:
        raw = base64.urlsafe_b64decode(value.strip().encode("ascii"))
    except (ValueError, binascii.Error):
        raw = b""
    if not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value.strip()) or len(raw) != 32:
        return "is not URL-safe base64 of exactly 32 bytes, so catalog-api refuses to start"
    return None


def judge(jwt: str, key: str, where: str) -> list[str]:
    problems = []
    if (reason := jwt_problem(jwt)) is not None:
        problems.append(f"JWT_SECRET_KEY ({where}) {reason}")
    if (reason := key_problem(key)) is not None:
        problems.append(f"ENCRYPTION_MASTER_KEY ({where}) {reason}")
    return problems


def rendered_problems(rendered: dict[str, Any]) -> list[str]:
    environment = (rendered.get("services", {}).get("api") or {}).get("environment") or {}
    if "JWT_SECRET_KEY_FILE" in environment or "ENCRYPTION_MASTER_KEY_FILE" in environment:
        return ["the api reads its secrets from files (the production overlay): run `files` against secrets/ instead"]
    return judge(environment.get("JWT_SECRET_KEY") or "", environment.get("ENCRYPTION_MASTER_KEY") or "", "as Compose renders it")


def file_problems(directory: Path) -> list[str]:
    problems = []
    values = {}
    for name in (JWT_FILE, KEY_FILE):
        try:
            values[name] = (directory / name).read_text().strip()
        except OSError:
            problems.append(f"{name} cannot be read, so the api would not start (run scripts/create-secrets.sh)")
    if problems:
        return problems
    return judge(values[JWT_FILE], values[KEY_FILE], f"{directory}/{JWT_FILE} and {KEY_FILE}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("rendered", help="read `docker compose config --format json` on stdin")
    files = commands.add_parser("files", help="read the production secret files")
    files.add_argument("--secrets-dir", type=Path, default=Path("secrets"))
    args = parser.parse_args(argv)
    if args.command == "rendered":
        try:
            rendered = json.load(sys.stdin)
        except json.JSONDecodeError:
            print("error: stdin is not `docker compose config --format json` output", file=sys.stderr)
            return 2
        problems = rendered_problems(rendered if isinstance(rendered, dict) else {})
    else:
        problems = file_problems(args.secrets_dir)
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 3
    print("JWT_SECRET_KEY and ENCRYPTION_MASTER_KEY are usable by catalog-api v0.22.0 (values not shown).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
