#!/usr/bin/env python3
"""Check that the automation pin is the commit its `# vX.Y.Z` tag peels to.

Run by `just hygiene --fetch` before anything is fetched from
groovemap-music/automation. The lookup is by tag on that repository's own
refs, never by SHA: GitHub resolves fork-network SHAs through the parent
repository, so a SHA lookup would accept an impostor commit.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


REPOSITORY_URL = "https://github.com/groovemap-music/automation.git"
PIN_LINE = re.compile(
    r"^\s*(?:-\s+)?uses:\s*groovemap-music/automation/\S+@(?P<sha>[0-9a-f]{40})\s+#\s+(?P<tag>v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))\s*$"
)
ANY_AUTOMATION_USE = re.compile(r"^[^#]*\buses\b.*groovemap-music/automation", re.IGNORECASE)


class PinError(Exception):
    """The pin cannot be shown to be a release commit."""


def find_pins(workflow_texts: list[str]) -> set[tuple[str, str]]:
    """Return every distinct (sha, tag) automation pin in the workflow files."""
    pins: set[tuple[str, str]] = set()
    for text in workflow_texts:
        for line in text.splitlines():
            if not ANY_AUTOMATION_USE.match(line):
                continue
            match = PIN_LINE.match(line)
            if match is None:
                raise PinError(f"automation reference is not '@<40-hex sha> # vX.Y.Z': {line.strip()}")
            if match:
                pins.add((match["sha"], match["tag"]))
    return pins


def peeled_commit(ls_remote: str, tag: str) -> str:
    """Commit a tag points at, from `git ls-remote --tags` output.

    An annotated tag lists its tag object at refs/tags/<tag> and the commit at
    refs/tags/<tag>^{}; a lightweight tag lists the commit directly.
    """
    direct = peeled = None
    for line in ls_remote.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        sha, ref = fields
        if ref == f"refs/tags/{tag}":
            direct = sha
        elif ref == f"refs/tags/{tag}^{{}}":
            peeled = sha
    commit = peeled or direct
    if commit is None:
        raise PinError(f"tag {tag} does not exist in groovemap-music/automation")
    return commit


def verify(pin: str, tag: str, ls_remote: str) -> None:
    commit = peeled_commit(ls_remote, tag)
    if commit != pin:
        raise PinError(
            f"pin {pin} is not the commit tag {tag} peels to in groovemap-music/automation ({commit}); refusing to fetch or run automation code"
        )


def list_tags(tag: str) -> str:
    # tag is validated against PIN_LINE; git is resolved from PATH like the rest of the recipes.
    result = subprocess.run(  # noqa: S603
        ["git", "ls-remote", "--tags", REPOSITORY_URL, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PinError(f"git ls-remote failed: {result.stderr.strip()}")
    return result.stdout


def main(argv: list[str]) -> int:
    workflows = sorted(Path(".github/workflows").glob("*.yml"))
    try:
        pins = find_pins([path.read_text() for path in workflows])
    except PinError as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 2
    if not pins:
        print("ERROR .github/workflows/*.yml has no groovemap-music/automation '@<40-hex sha> # vX.Y.Z' pin", file=sys.stderr)
        return 2
    if argv and {pin for pin, _ in pins} != set(argv):
        print(f"ERROR the SHA to be fetched ({' '.join(argv)}) is not the verified pin", file=sys.stderr)
        return 2
    for pin, tag in sorted(pins):
        try:
            verify(pin, tag, list_tags(tag))
        except PinError as error:
            print(f"ERROR {error}", file=sys.stderr)
            return 2
        print(f"automation pin {pin} is {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
