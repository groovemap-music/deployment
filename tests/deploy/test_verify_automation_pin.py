"""verify_automation_pin against recorded `git ls-remote --tags` output (no network)."""

import importlib.util
from pathlib import Path

import pytest


SPEC = importlib.util.spec_from_file_location("verify_automation_pin", Path(__file__).resolve().parents[2] / "scripts/verify_automation_pin.py")
assert SPEC is not None and SPEC.loader is not None
pin_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pin_check)

COMMIT = "8e00573c94eac5e4f9a5cad6b989b51f6572fde5"
TAG_OBJECT = "1111111111111111111111111111111111111111"
OTHER = "2222222222222222222222222222222222222222"

ANNOTATED = f"{TAG_OBJECT}\trefs/tags/v0.1.0\n{COMMIT}\trefs/tags/v0.1.0^{{}}\n"
LIGHTWEIGHT = f"{COMMIT}\trefs/tags/v0.1.0\n"
OTHER_TAG_ONLY = f"{OTHER}\trefs/tags/v0.2.0\n"


@pytest.mark.parametrize("recorded", [ANNOTATED, LIGHTWEIGHT])
def test_matching_pin_passes_for_annotated_and_lightweight_tags(recorded: str) -> None:
    pin_check.verify(COMMIT, "v0.1.0", recorded)


def test_annotated_tag_object_is_not_accepted_as_the_commit() -> None:
    with pytest.raises(pin_check.PinError, match="peels to"):
        pin_check.verify(TAG_OBJECT, "v0.1.0", ANNOTATED)


@pytest.mark.parametrize("recorded", [ANNOTATED, LIGHTWEIGHT])
def test_mismatched_sha_fails(recorded: str) -> None:
    with pytest.raises(pin_check.PinError, match="refusing to fetch"):
        pin_check.verify(OTHER, "v0.1.0", recorded)


@pytest.mark.parametrize("recorded", ["", OTHER_TAG_ONLY])
def test_missing_tag_fails(recorded: str) -> None:
    with pytest.raises(pin_check.PinError, match="does not exist"):
        pin_check.verify(COMMIT, "v0.1.0", recorded)


def test_tag_match_is_exact_not_a_prefix() -> None:
    with pytest.raises(pin_check.PinError, match="does not exist"):
        pin_check.verify(COMMIT, "v0.1.0", f"{COMMIT}\trefs/tags/v0.1.01\n")


def test_find_pins_reads_sha_and_tag_from_the_comment() -> None:
    text = f"jobs:\n  ci:\n    uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@{COMMIT} # v0.1.0\n"
    assert pin_check.find_pins([text]) == {(COMMIT, "v0.1.0")}
    assert pin_check.find_pins(["name: ci\n"]) == set()


def test_current_workflow_pin_is_found() -> None:
    root = Path(__file__).resolve().parents[2]
    pins = pin_check.find_pins([path.read_text() for path in (root / ".github/workflows").glob("*.yml")])
    assert pins == {(COMMIT, "v0.1.0")}


def test_unparseable_automation_reference_fails_closed() -> None:
    line = f"    uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@{COMMIT}\n"
    with pytest.raises(pin_check.PinError, match="not '@<40-hex sha>"):
        pin_check.find_pins([line])


@pytest.mark.parametrize(
    "line",
    [
        f"    uses: GrooveMap-Music/Automation/.github/workflows/reusable-ci.yml@{COMMIT} # v0.1.0",
        f'    uses: "groovemap-music/automation/.github/workflows/reusable-ci.yml@{COMMIT}" # v0.1.0',
        "    uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@main # v0.1.0",
    ],
)
def test_non_canonical_automation_references_fail_closed(line: str) -> None:
    with pytest.raises(pin_check.PinError):
        pin_check.find_pins([line])


@pytest.mark.parametrize(
    "line",
    [
        f'    uses: "groovemap-music\\u002fautomation/.github/workflows/reusable-ci.yml@{COMMIT}" # v0.1.0',
        f'    uses: "groovemap-music\\x2fautomation/.github/workflows/reusable-ci.yml@{COMMIT}" # v0.1.0',
        f'    "u\\u0073es": groovemap-music/automation/.github/workflows/reusable-ci.yml@{COMMIT} # v0.1.0',
    ],
)
def test_yaml_escapes_are_rejected(line: str) -> None:
    with pytest.raises(pin_check.PinError, match="backslash"):
        pin_check.find_pins([line + "\n"])


def test_bare_carriage_return_is_rejected_but_crlf_is_not() -> None:
    pinned = f"uses: groovemap-music/automation/x.yml@{COMMIT} # v0.1.0"
    with pytest.raises(pin_check.PinError, match="carriage return"):
        pin_check.find_pins([f"name: x\ruses: y\r{pinned}\n"])
    assert pin_check.find_pins([f"name: x\r\n    {pinned}\r\n"]) == {(COMMIT, "v0.1.0")}


def test_backslashes_inside_block_scalars_are_literal_and_allowed() -> None:
    text = "steps:\n  - run: |\n      curl -o x \\\n        https://example.test\n  - name: next\n"
    assert pin_check.find_pins([text]) == set()
    with pytest.raises(pin_check.PinError, match="backslash"):
        pin_check.find_pins(['steps:\n  - run: |\n      echo\n  - name: "a\\x2f"\n'])


def test_tab_before_the_comment_is_not_a_pin_line_shape_gap() -> None:
    line = f"uses: groovemap-music/automation/x.yml@{COMMIT}\t# v0.1.0"
    assert pin_check.find_pins([line]) == {(COMMIT, "v0.1.0")}
