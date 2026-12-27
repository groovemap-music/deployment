"""The maintainers' own host stays out of the public newcomer guide, and its real domain and LAN address out of the repository.

The ship-readiness review (gm-deployment-fdqc) found half of docs/homelab.md was lux's upgrade runbooks, with
lux's real Neo4j hostname and LAN address, while the README promises that environment-specific values stay
untracked. The pinned publication-hygiene script (groovemap-music/automation) only hunts home-directory paths
and bytecode, so it passed. These checks cover what it cannot.
"""

from __future__ import annotations

import ipaddress
import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "homelab.md"
ROLLOUT_LOG = ROOT / "docs" / "rollout-log.md"
GIT = shutil.which("git") or "git"

# Lux's own values, assembled from parts so this file never contains the strings it hunts for (the same rule
# the publication-hygiene script follows). Add any other real domain or address of an environment here.
OWNER_DOMAINS = ("w8k" + "." + "us",)
OWNER_ADDRESSES = (".".join(("192", "168", "20", "20")),)
# The operator's account name and install path, likewise. Docs say `<admin-user>` and `<install-dir>`.
OWNER_ACCOUNTS = ("dat" + "um",)
OWNER_PATHS = ("/opt/" + "groove" + "map",)

# RFC 1918. Loopback, 0.0.0.0 and the RFC 5737 documentation ranges are fine anywhere.
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
# Private addresses a tracked file may use: the documentation's example LAN, the 10.0.0.0/24 examples in
# tests, and the Docker bridge subnets the Compose files and smokes declare. Any other private address is
# taken to be a real environment's.
EXAMPLE_PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in ("192.168.1.0/24", "10.0.0.0/24", "172.16.0.0/12"))

# A dotted quad, with its CIDR prefix if it has one, that is not part of a longer dotted version (1.2.3.4.5) or a word.
IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?:/(\d{1,2}))?(?!\w|\.\d)")


def _ip(*octets: int) -> str:
    """A test address built from parts, so this file holds no private address outside the examples."""
    return ".".join(str(octet) for octet in octets)


def _visible_files() -> list[Path]:
    """Every file git would publish: tracked, plus untracked files that are not ignored."""
    listed = subprocess.run(
        [GIT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT, check=True, capture_output=True
    ).stdout.split(b"\0")
    return [ROOT / name.decode() for name in listed if name and (ROOT / name.decode()).is_file()]


def _text(path: Path) -> str | None:
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def owner_value_findings(name: str, text: str) -> list[str]:
    """Where a file names an owner domain (or a host under it), an owner address, the operator account or install path, or a private address outside the examples."""
    findings: list[str] = []
    lowered = text.casefold()
    for domain in OWNER_DOMAINS:
        if re.search(rf"(?<![\w-]){re.escape(domain)}(?![\w-])", lowered):
            findings.append(f"{name}: names an owner domain")
    for account in OWNER_ACCOUNTS:
        if re.search(rf"(?<![\w-]){re.escape(account)}(?![\w-])", lowered):
            findings.append(f"{name}: names the operator account")
    for owner_path in OWNER_PATHS:
        if re.search(rf"{re.escape(owner_path)}(?![\w-])", lowered):
            findings.append(f"{name}: names the operator install path")
    for match in IPV4.finditer(text):
        try:
            network = ipaddress.IPv4Network(match.group(0), strict=False)
        except ValueError:
            continue
        if match.group(1) in OWNER_ADDRESSES:
            findings.append(f"{name}: names an owner address")
        elif network in PRIVATE_NETWORKS:
            continue  # a whole RFC 1918 block names no one's LAN
        elif any(network.subnet_of(net) for net in PRIVATE_NETWORKS) and not any(network.subnet_of(net) for net in EXAMPLE_PRIVATE_NETWORKS):
            findings.append(f"{name}: names private address {match.group(0)}, outside the example ranges")
    return findings


def test_no_tracked_file_names_the_owners_domain_or_lan_address() -> None:
    findings = []
    for path in _visible_files():
        text = _text(path)
        if text is not None:
            findings += owner_value_findings(str(path.relative_to(ROOT)), text)
    assert not findings, "\n".join(["use example values (example.net, 192.168.1.0/24, <admin-user>, <install-dir>) for these:", *findings])


@pytest.mark.parametrize(
    "text",
    [
        "Traefik serves `groovemap-neo4j." + OWNER_DOMAINS[0] + "`",
        "NEO4J_X_FORWARD_ALLOW_HOSTS=neo4j." + OWNER_DOMAINS[0].upper(),
        "https://" + OWNER_DOMAINS[0] + "/",
        "resolves to `" + OWNER_ADDRESSES[0] + "`",
        "the NAS at " + _ip(192, 168, 7, 4),
        "host " + _ip(10, 20, 30, 40) + " on the LAN",
        "LAN " + _ip(192, 168, 7, 0) + "/24",
        "Run everything as `" + OWNER_ACCOUNTS[0] + "` in the checkout",
        "psql -U " + OWNER_ACCOUNTS[0].upper(),
        "Not touched: `" + OWNER_PATHS[0] + "`",
        OWNER_PATHS[0] + "/.env",
    ],
    ids=[
        "hostname",
        "env-uppercase",
        "apex-url",
        "owner-address",
        "other-lan",
        "other-ten",
        "other-subnet",
        "account",
        "account-upper",
        "path",
        "path-env",
    ],
)
def test_the_check_catches_what_the_review_found(text: str) -> None:
    assert owner_value_findings("doc.md", text)


@pytest.mark.parametrize(
    "text",
    [
        "`groovemap-neo4j.example.net` resolves to `192.168.1.20`",
        "subnet: 172.28.0.0/16, gateway 172.28.0.1, any of 192.168.0.0/16 or 10.0.0.0/8",
        "DATA_BIND_ADDRESS=10.0.0.5 and 127.0.0.1 and 0.0.0.0",
        "image 1.2.3.4-alpine, version 0.166.0, 8.8.8.8, docs 192.0.2.7, build 10.20.30.40.1",
        "not-w8k.usable.example",
        "Run as `<admin-user>` in `<install-dir>`, or in " + OWNER_PATHS[0] + "-notes",
    ],
    ids=["example-values", "docker-subnet", "example-ten-loopback-any", "versions-and-public", "lookalike", "placeholders"],
)
def test_the_check_accepts_example_values(text: str) -> None:
    assert owner_value_findings("doc.md", text) == []


def test_the_newcomer_guide_carries_no_host_runbooks() -> None:
    guide = GUIDE.read_text()
    headings = re.findall(r"^#{1,6} (.+)$", guide, re.MULTILINE)
    assert not [heading for heading in headings if re.match(r"lux\b", heading, re.IGNORECASE)], "lux's sections belong in rollout-log.md"
    for runbook in ("Ansible", "homelab-deploy", "groovemap_ref", "Rollout record", "groovemap_host_env"):
        assert runbook not in guide, runbook
    # What a newcomer looks for is reachable without scrolling past another host's upgrade history.
    assert headings.index("Known limitations") - headings.index("Shared monitoring") <= 3
    assert "[rollout log](rollout-log.md)" in guide


def test_the_rollout_log_introduces_lux_and_says_what_it_is_not() -> None:
    log = ROLLOUT_LOG.read_text()
    intro = log.split("\n## ", 1)[0]
    assert intro.startswith("# Rollout log: the maintainers' reference host\n")
    assert "**lux** is the maintainers' own homelab server" in intro
    assert "This is not part of installing GrooveMap" in intro
    assert "example value" in intro
    assert "## Lux upgrade from 6af13ec/160fe7d" in log
    assert "## Lux: Neo4j Browser over https" in log
    assert "groovemap-neo4j.example.net" in log
    assert "rollout-log.md" in (ROOT / "docs" / "README.md").read_text()
