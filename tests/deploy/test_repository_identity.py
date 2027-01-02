"""Repository naming and documentation boundary checks."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

import yaml

from tests.deploy.test_docker_compose_prod import default_port


ROOT = Path(__file__).resolve().parents[2]


def _markdown_files() -> list[Path]:
    return [ROOT / "README.md", *(ROOT / "docs").glob("*.md"), *(ROOT / "tests" / "perftest").glob("*.md")]


def _heading_anchors(path: Path) -> set[str]:
    """Return the GitHub-style anchors declared by one Markdown file."""
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    for heading in re.findall(r"^#{1,6}\s+(.+?)\s*#*\s*$", path.read_text(), re.MULTILINE):
        plain = re.sub(r"\[([^]]+)]\([^)]+\)", r"\1", heading).replace("`", "")
        slug = re.sub(r"[^\w\- ]", "", plain.casefold(), flags=re.ASCII)
        slug = re.sub(r"\s+", "-", slug.strip())
        duplicate = counts.get(slug, 0)
        counts[slug] = duplicate + 1
        anchors.add(f"{slug}-{duplicate}" if duplicate else slug)
    return anchors


def test_readme_links_repository_local_details() -> None:
    readme = (ROOT / "README.md").read_text()
    for link in (
        "docs/README.md",
        "docs/quick-start.md",
        "docs/dockerfile-standards.md",
        "docs/architecture.md",
    ):
        assert f"]({link})" in readme


def test_public_repository_identity_preserves_the_private_operational_boundary() -> None:
    readme = (ROOT / "README.md").read_text()
    agents = (ROOT / "AGENTS.md").read_text()
    assert "Public whole-stack deployment configuration" in readme
    assert "This public repository owns" in agents
    for document in (readme, agents):
        assert "operational values and secrets remain private" in document
        assert "private repository" not in document.casefold()


def test_database_resilience_describes_the_operator_json_endpoint() -> None:
    document = (ROOT / "docs" / "database-resilience.md").read_text()
    metrics = document.split("### Metrics", maxsplit=1)[1].split("## Testing Database Outages", maxsplit=1)[0]
    assert "`operations-console`" in metrics
    assert "`/api/metrics`" in metrics
    assert "operator-facing JSON" in metrics
    assert "not a Prometheus scrape endpoint" in metrics


def test_repository_local_markdown_links_resolve() -> None:
    problems: list[str] = []
    for source in _markdown_files():
        for raw_target in re.findall(r"!?\[[^]]*]\(([^)]+)\)", source.read_text()):
            target = unquote(raw_target.split(maxsplit=1)[0].strip("<>"))
            if re.match(r"(?:https?|mailto):", target):
                continue
            path_text, separator, fragment = target.partition("#")
            destination = (source.parent / path_text).resolve() if path_text else source
            if not destination.exists():
                problems.append(f"{source.relative_to(ROOT)} -> {target} (missing file)")
            elif separator and destination.suffix == ".md" and fragment not in _heading_anchors(destination):
                problems.append(f"{source.relative_to(ROOT)} -> {target} (missing heading)")
    assert not problems, "broken repository-local links:\n" + "\n".join(problems)


def test_architecture_and_lifecycle_diagrams_are_mermaid() -> None:
    markdown = _markdown_files()
    diagrams = 0
    for path in markdown:
        for language, body in re.findall(r"```([^\n]*)\n(.*?)```", path.read_text(), re.DOTALL):
            if re.search(r"^(?:graph|flowchart|stateDiagram(?:-v2)?)\b", body, re.MULTILINE):
                diagrams += 1
                assert language.strip() == "mermaid", f"{path.relative_to(ROOT)} has a non-Mermaid diagram"
    assert diagrams > 0

    architecture = (ROOT / "docs/architecture.md").read_text()
    assert "stateDiagram-v2" in architecture


def test_observability_conceptual_diagrams_match_the_collector_topology() -> None:
    document = (ROOT / "docs" / "observability.md").read_text()
    architecture, pipeline = re.findall(r"```mermaid\n(.*?)```", document, re.DOTALL)[:2]

    for token in (
        'APPS -->|"OTLP/HTTP :4318"| COLLECTOR',
        'COLLECTOR -->|"Prometheus remote write"| METRICS',
        'COLLECTOR -->|"OTLP/HTTP traces"| TRACES',
        'METRICS -->|"Prometheus query API"| GRAFANA',
        'TRACES -->|"Tempo query API"| GRAFANA',
    ):
        assert token in architecture

    for token in (
        "SPANMETRICS --> METRICS_LIMITER",
        "METRICS_LIMITER --> VALKEY_NAMES --> METRICS_BATCH --> REMOTE_WRITE --> VICTORIA_METRICS",
        "TRACES_BATCH --> SPANMETRICS",
        'TRACES_BATCH -->|"otlp_http/victoria_traces"| VICTORIA_TRACES',
    ):
        assert token in pipeline


def test_architecture_lists_every_named_volume() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    architecture = (ROOT / "docs" / "architecture.md").read_text()
    for volume in compose["volumes"]:
        assert f"`{volume}`" in architecture, f"docs/architecture.md does not name volume {volume}"


def test_image_guide_matches_every_compose_image_identity() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    guide = (ROOT / "docs" / "dockerfile-standards.md").read_text()
    for service_name, service in compose["services"].items():
        image = service["image"]
        if image.startswith("${"):
            variable = image.removeprefix("${").split(":?", maxsplit=1)[0]
            assert f"| `{service_name}` |" in guide
            assert f"| `{variable}` |" in guide
        else:
            # The guide names the reviewed repository only; versions are tracked by Dependabot.
            repository = image.split("@sha256:", maxsplit=1)[0].rsplit(":", maxsplit=1)[0]
            assert f"| `{service_name}` | `{repository}` |" in guide


def test_quick_start_lists_only_the_published_application_and_backend_ports() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    quick_start = (ROOT / "docs" / "quick-start.md").read_text()
    published = {default_port(port).split(":")[-2] for service in compose["services"].values() for port in service.get("ports", [])}
    for port in published:
        assert f"localhost:{port}" in quick_start, f"docs/quick-start.md does not list published port {port}"

    for internal_port in (8000, 8001, 8002, 8008, 8009):
        assert f"localhost:{internal_port}" not in quick_start


def test_guide_anchors_named_outside_markdown_exist() -> None:
    """Scripts, Compose files and the skill name `docs/maintenance.md#anchor` or `docs/release-records.md#anchor`
    in text no link checker reads, for example the message `just deploy` prints for a refused MusicBrainz dump."""
    anchors = {name: _heading_anchors(ROOT / "docs" / name) for name in ("maintenance.md", "release-records.md")}
    found = 0
    suffixes = {".sh", ".py", ".yml", ".yaml", ".txt"}
    for path in [*ROOT.glob("scripts/*"), *ROOT.glob("docker-compose*.yml"), *ROOT.glob("skills/**/*"), *ROOT.glob("secrets.example/*")]:
        if path.suffix not in suffixes and path.suffix != ".md":
            continue
        for name, fragment in re.findall(r"docs/(maintenance\.md|release-records\.md)#([a-z0-9_-]+)", path.read_text()):
            found += 1
            assert fragment in anchors[name], f"{path.relative_to(ROOT)} names docs/{name}#{fragment}, which is not a heading"
    assert found, "expected at least the refused-dump anchor in scripts/deploy.sh"
    assert "a-refused-musicbrainz-dump" in anchors["maintenance.md"]
    assert "docs/maintenance.md#a-refused-musicbrainz-dump" in (ROOT / "scripts/deploy.sh").read_text()
