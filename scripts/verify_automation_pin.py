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
    r"^[ \t]*(?:-[ \t]+)?uses:[ \t]*groovemap-music/automation/[^ \t]+@(?P<sha>[0-9a-f]{40})[ \t]+#[ \t]+(?P<tag>v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))[ \t]*$"
)
# A block scalar header (`run: |`, `- |`, `key: >-`, `|2`, ...). Only a plain key or a bare sequence item can
# introduce one: anything else (quotes, flow brackets, a `#` before the indicator) is not trusted.
BLOCK_SCALAR_HEADER = re.compile(r"^(?P<lead>[ ]*(?:-[ ]+)*)(?:[A-Za-z0-9_.-]+:[ \t]+)?[|>][-+0-9]*(?:[ \t]+#.*)?$")
MENTION = re.compile(r"groovemap-music/automation", re.IGNORECASE)
# A `uses` key whose value is empty or not a plain scalar could carry the reference on a later line.
USES_NONPLAIN = re.compile(r"^[ \t-]*[\"']?uses[\"']?[ \t]*:[ \t]*(?:$|[|>&*!\"'\[{?#])")
# Control characters and Unicode line breaks that YAML reads as line breaks or that hide text from the scan.
HIDING_CHARACTERS = re.compile(r"\r(?!\n)|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029\ufeff]")


class PinError(Exception):
    """The pin cannot be shown to be a release commit."""


def balanced(line: str) -> bool:
    """True when the line cannot open a quote or flow collection that runs onto the next line.

    Lines mixing both quote kinds are refused outright, since one quote kind can hide the other.
    """
    line = re.split(r"[ \t]#", line, maxsplit=1)[0]  # a comment can hide a closing bracket
    if '"' in line and "'" in line:
        return False
    if line.count('"') % 2 or line.count("'") % 2:
        return False
    stack: list[str] = []
    for char in line:
        if char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and (not stack or stack.pop() != char):
            return False
    return not stack


def find_pins(workflow_texts: list[str]) -> set[tuple[str, str]]:
    """Return every distinct (sha, tag) automation pin in the workflow files.

    The scan is line based, so it fails closed on anything whose YAML meaning could differ from what the
    line regexes read: backslashes (YAML escapes such as `\\u002f` in a double-quoted scalar), bare CR and
    other hiding characters, unbalanced quotes or flow brackets, a `uses` key with a non-plain value, and
    any mention of groovemap-music/automation that is not a canonical pin line. Block scalar bodies
    (`run: |`) are literal text in YAML, so backslashes there are allowed; the header detection is strict and
    the body ends at the first line indented no deeper than its key.
    """
    pins: set[tuple[str, str]] = set()
    for text in workflow_texts:
        if HIDING_CHARACTERS.search(text):
            raise PinError("workflow contains a bare carriage return or a hidden control/line-break character")
        block_indent: int | None = None
        block_key = ""
        for raw in text.split("\n"):
            line = raw.rstrip("\r")
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            if block_indent is not None:
                if indent >= block_indent and not line.startswith("\t"):
                    if block_key != "run" and MENTION.search(line):
                        raise PinError(f"automation reference inside a block scalar that is not a run body: {line.strip()}")
                    continue
                block_indent = None
            if line.lstrip(" \t").startswith("#"):
                continue
            where = line.strip()
            if "\\" in line:
                raise PinError(f"workflow contains a backslash outside a block scalar: {where}")
            if not balanced(line):
                raise PinError(f"workflow line has an unbalanced quote or flow bracket: {where}")
            if USES_NONPLAIN.match(line):
                raise PinError(f"workflow 'uses' value is not a plain scalar: {where}")
            header = BLOCK_SCALAR_HEADER.match(line)
            if header:
                lead = header["lead"]
                keyed = line[len(lead) :].lstrip()[:1] not in ("|", ">")
                block_indent = len(lead) + 1 if keyed else len(lead)
                block_key = line[len(lead) :].split(":", 1)[0] if keyed else ""
                continue
            if MENTION.search(line):
                match = PIN_LINE.match(line)
                if match is None:
                    raise PinError(f"automation reference is not '@<40-hex sha> # vX.Y.Z': {where}")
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


def workflow_files(root: Path) -> list[Path]:
    """Every workflow file GitHub runs: both `.yml` and `.yaml`, in a stable order."""
    directory = root / ".github" / "workflows"
    return sorted([*directory.glob("*.yml"), *directory.glob("*.yaml")])


def main(argv: list[str], root: Path = Path()) -> int:
    try:
        pins = find_pins([path.read_bytes().decode("utf-8") for path in workflow_files(root)])
    except PinError as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 2
    if not pins:
        print("ERROR .github/workflows/*.y{,a}ml has no groovemap-music/automation '@<40-hex sha> # vX.Y.Z' pin", file=sys.stderr)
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
