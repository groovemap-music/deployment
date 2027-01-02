"""The maintainers' own host stays out of the public newcomer guide, and its real domain and LAN address out of the repository.

The ship-readiness review (gm-deployment-fdqc) found half of docs/homelab.md was lux's upgrade runbooks, with
lux's real Neo4j hostname and LAN address, while the README promises that environment-specific values stay
untracked. The pinned publication-hygiene script (groovemap-music/automation) only hunts home-directory paths
and bytecode, so it passed. These checks cover what it cannot.
"""

from __future__ import annotations

import hashlib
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

# Lux's own values, kept as SHA-256 digests of the casefolded value so that neither this file nor the history
# it adds holds a private string. A digest only matches; it never prints a value. It only keeps a value from
# being read at a glance: a short value, above all a LAN address, can be guessed from its digest. To add another real domain,
# address, account or install path of an environment: `python3 -c "import hashlib,sys;print(hashlib.sha256(sys.argv[1].casefold().encode()).hexdigest())" '<value>'`.
# Domains are matched on every run of two or more dot-separated labels in a host name, so a host under one is caught too.
OWNER_DOMAIN_HASHES = frozenset({"26377aef3f31de1405ed267ae347d53a7c86beb240093e8aaf2165e49aa62625"})
OWNER_ADDRESS_HASHES = frozenset({"9ac979c69190e87c3c3c5e1a7edd00b293ea61b9d6bd9b024406d58e9b03f3e4"})
# The operator's account name and install path, likewise. Docs say `<admin-user>` and `<install-dir>`.
OWNER_ACCOUNT_HASHES = frozenset({"f5259fbfbce9732c4b7628a3244a5ae14e95460b33f80222fcf5dd4fdc21784e"})
OWNER_PATH_HASHES = frozenset({"93d9f48960ba7f38e4d3bf75004713150d11a19650e715339f4a40f9afce215f"})


def _digest(value: str) -> str:
    return hashlib.sha256(value.casefold().encode()).hexdigest()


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


HOSTNAME = re.compile(r"(?<![\w-])[\w-]+(?:\.[\w-]+)+(?![\w-])")
WORD = re.compile(r"(?<![\w-])\w+(?![\w-])")
PATH = re.compile(r"(?<![\w.-])/[\w.-]+(?:/[\w.-]+)*")


def _hash_findings(text: str, domains: frozenset[str], accounts: frozenset[str], paths: frozenset[str]) -> list[str]:
    found: list[str] = []
    for host in HOSTNAME.finditer(text):
        labels = host.group(0).split(".")
        if any(_digest(".".join(labels[i:j])) in domains for i in range(len(labels)) for j in range(i + 2, len(labels) + 1)):
            found.append("names an owner domain")
            break
    if any(_digest(word.group(0)) in accounts for word in WORD.finditer(text)):
        found.append("names the operator account")
    for match in PATH.finditer(text):
        segments = [seg.rstrip(".") for seg in match.group(0).split("/")[1:]]
        if any(_digest("/" + "/".join(segments[i : i + n])) in paths for i in range(len(segments)) for n in range(1, len(segments) - i + 1)):
            found.append("names the operator install path")
            break
    return found


def owner_value_findings(
    name: str,
    text: str,
    *,
    domains: frozenset[str] = OWNER_DOMAIN_HASHES,
    addresses: frozenset[str] = OWNER_ADDRESS_HASHES,
    accounts: frozenset[str] = OWNER_ACCOUNT_HASHES,
    paths: frozenset[str] = OWNER_PATH_HASHES,
) -> list[str]:
    """Where a file names an owner domain (or a host under it), an owner address, the operator account or install path, or a private address outside the examples."""
    findings = [f"{name}: {what}" for what in _hash_findings(text, domains, accounts, paths)]
    for match in IPV4.finditer(text):
        try:
            network = ipaddress.IPv4Network(match.group(0), strict=False)
        except ValueError:
            continue
        if _digest(match.group(1)) in addresses:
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


# Stand-ins for the real values, so the check's matching is exercised without spelling any real one.
FAKE = {
    "domains": frozenset({_digest("owner-host.test")}),
    "addresses": frozenset({_digest("192.168.1.77")}),
    "accounts": frozenset({_digest("ownerlogin")}),
    "paths": frozenset({_digest("/srv/ownerstack")}),
}


@pytest.mark.parametrize(
    "text",
    [
        "Traefik serves `groovemap-neo4j.owner-host.test`",
        "NEO4J_X_FORWARD_ALLOW_HOSTS=neo4j.OWNER-HOST.TEST",
        "https://owner-host.test/",
        "see owner-host.test.example for more",
        "resolves to `192.168.1.77`",
        "the NAS at " + _ip(192, 168, 7, 4),
        "host " + _ip(10, 20, 30, 40) + " on the LAN",
        "LAN " + _ip(192, 168, 7, 0) + "/24",
        "Run everything as `ownerlogin` in the checkout",
        "psql -U OWNERLOGIN",
        "Not touched: `/srv/ownerstack`",
        "/srv/ownerstack/.env",
    ],
    ids=[
        "hostname",
        "env-uppercase",
        "apex-url",
        "domain-inside-a-longer-host",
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
    assert owner_value_findings("doc.md", text, **FAKE)


@pytest.mark.parametrize(
    "text",
    [
        "`groovemap-neo4j.example.net` resolves to `192.168.1.20`",
        "subnet: 172.28.0.0/16, gateway 172.28.0.1, any of 192.168.0.0/16 or 10.0.0.0/8",
        "DATA_BIND_ADDRESS=10.0.0.5 and 127.0.0.1 and 0.0.0.0",
        "image 1.2.3.4-alpine, version 0.166.0, 8.8.8.8, docs 192.0.2.7, build 10.20.30.40.1",
        "not-owner-host.testable.example",
        "Run as `<admin-user>` in `<install-dir>`, or in /srv/ownerstack-notes",
    ],
    ids=["example-values", "docker-subnet", "example-ten-loopback-any", "versions-and-public", "lookalike", "placeholders"],
)
def test_the_check_accepts_example_values(text: str) -> None:
    assert owner_value_findings("doc.md", text, **FAKE) == []


def test_the_stored_digests_are_well_formed_and_the_real_values_are_not_spelled_here() -> None:
    for group in (OWNER_DOMAIN_HASHES, OWNER_ADDRESS_HASHES, OWNER_ACCOUNT_HASHES, OWNER_PATH_HASHES):
        assert group and all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in group)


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
