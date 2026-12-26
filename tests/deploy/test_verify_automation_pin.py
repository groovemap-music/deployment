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


PIN = f"uses: groovemap-music/automation/.github/workflows/reusable-ci.yml@{COMMIT} # v0.1.0"
ESCAPED_KEY = 'uses: "groovemap-music\\u002fautomation/x.yml@' + COMMIT + '"'


@pytest.mark.parametrize("header", ["run: |", "run: |2", "run: |-", "run: >+", "run: |2-", "run: >-2", "- |", "- run: |  # note"])
def test_block_scalar_headers_with_indicators_hold_literal_backslashes(header: str) -> None:
    text = f"steps:\n  {header}\n      echo a \\\n      b\n"
    assert pin_check.find_pins([text]) == set()


@pytest.mark.parametrize("header", ["run: |", "run: |2", "run: |-", "run: >+"])
def test_uses_dedented_right_after_a_block_is_checked(header: str) -> None:
    # The sibling key sits at the key's own column, so it ends the block and is scanned.
    text = f"steps:\n  - {header}\n      echo hi\n    {ESCAPED_KEY}\n"
    with pytest.raises(pin_check.PinError, match="backslash"):
        pin_check.find_pins([text])
    assert pin_check.find_pins([f"steps:\n  - {header}\n      echo hi\n    {PIN}\n"]) == {(COMMIT, "v0.1.0")}


def test_sibling_key_at_the_dash_column_after_a_bare_item_block_is_checked() -> None:
    with pytest.raises(pin_check.PinError, match="backslash"):
        pin_check.find_pins([f"steps:\n  - |\n    text\n  - {ESCAPED_KEY}\n"])


def test_tab_indented_body_line_is_not_trusted_as_block_text() -> None:
    text = "steps:\n  - run: |\n\techo a \\\n"
    with pytest.raises(pin_check.PinError, match="backslash"):
        pin_check.find_pins([text])


def test_block_whose_first_body_line_is_blank_still_holds_its_body() -> None:
    text = "steps:\n  - run: |\n\n      echo a \\\n      b\n    name: x\n"
    assert pin_check.find_pins([text]) == set()
    text = f"steps:\n  - run: |\n\n      echo hi\n    {ESCAPED_KEY}\n"
    with pytest.raises(pin_check.PinError, match="backslash"):
        pin_check.find_pins([text])


@pytest.mark.parametrize(
    "text",
    [
        'a: "x: |\n  \\u0075ses: y"\n',
        "a: {b: 'x: |\n  c'}\n",
        'jobs: # note: |\n  x: "\\u0075"\n',
        'k: "run: |"\n  \\x2f\n',
        "k: [run: |]\n  \\x2f\n",
    ],
)
def test_block_headers_in_quoted_flow_or_comment_context_are_not_trusted(text: str) -> None:
    with pytest.raises(pin_check.PinError):
        pin_check.find_pins([text])


def test_automation_reference_hidden_in_a_multiline_uses_value_fails_closed() -> None:
    for header in ("|", ">", ""):
        text = f"    uses: {header}\n      groovemap-music/automation/x.yml@{COMMIT}\n".replace("uses: \n", "uses:\n")
        with pytest.raises(pin_check.PinError, match="plain scalar"):
            pin_check.find_pins([text])


def test_automation_mention_outside_a_pin_line_fails_closed() -> None:
    with pytest.raises(pin_check.PinError, match="not '@<40-hex sha>"):
        pin_check.find_pins([f"? uses\n: groovemap-music/automation/x.yml@{COMMIT}\n"])
    assert pin_check.find_pins(["steps:\n  - run: |\n      echo groovemap-music/automation\n"]) == set()


@pytest.mark.parametrize("char", ["\x85", "\u2028", "\u2029", "\x0b", "\x0c", "\x00"])
def test_hidden_line_breaks_and_control_characters_are_rejected(char: str) -> None:
    with pytest.raises(pin_check.PinError, match="hidden"):
        pin_check.find_pins([f"name: x{char}{PIN}\n"])


@pytest.mark.parametrize("line", ["k: '\"' \"", "k: \"a' b", "k: ] [", "k: {a: [1}]"])
def test_quote_and_bracket_tricks_that_balance_by_count_are_rejected(line: str) -> None:
    with pytest.raises(pin_check.PinError, match="unbalanced"):
        pin_check.find_pins([line + "\n  run: |\n"])


@pytest.mark.parametrize("header", ["- |", "name: |", "uses: |", "description: >-"])
def test_automation_reference_in_a_non_run_block_fails_closed(header: str) -> None:
    text = f"steps:\n  {header}\n      groovemap-music/automation/x.yml@{COMMIT}\n"
    with pytest.raises(pin_check.PinError):
        pin_check.find_pins([text])


def test_comment_cannot_hide_a_closing_bracket() -> None:
    with pytest.raises(pin_check.PinError, match="unbalanced"):
        pin_check.find_pins(["k: [ # ]\n  run: |\n    \\u0075\n"])


def _workflow_tree(tmp_path: Path, name: str, body: str) -> Path:
    directory = tmp_path / ".github" / "workflows"
    directory.mkdir(parents=True)
    (directory / "ci.yml").write_text(f"jobs:\n  a:\n    {PIN}\n", encoding="utf-8")
    (directory / name).write_text(body, encoding="utf-8")
    return tmp_path


def test_workflow_files_include_yaml_and_yml_sorted(tmp_path: Path) -> None:
    root = _workflow_tree(tmp_path, "extra.yaml", "name: x\n")
    assert [path.name for path in pin_check.workflow_files(root)] == ["ci.yml", "extra.yaml"]


def test_bad_pin_in_a_yaml_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    bad = f"jobs:\n  b:\n    uses: groovemap-music/automation/x.yml@{OTHER} # v0.1.0\n"
    root = _workflow_tree(tmp_path, "extra.yaml", bad)
    listing = f"{TAG_OBJECT}\trefs/tags/v0.1.0\n{COMMIT}\trefs/tags/v0.1.0^{{}}\n"
    monkeypatch.setattr(pin_check, "list_tags", lambda _tag: listing)
    assert pin_check.main([], root) == 2
    assert OTHER in capsys.readouterr().err


def test_unparseable_reference_in_a_yaml_file_fails(tmp_path: Path) -> None:
    root = _workflow_tree(tmp_path, "extra.yaml", 'k: "groovemap-music\\u002fautomation"\n')
    assert pin_check.main([], root) == 2


def test_bare_carriage_return_in_a_workflow_file_fails_the_file_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Bytes on disk, so the CR reaches the checker only through the file-reading path in main().
    root = _workflow_tree(tmp_path, "extra.yaml", "name: x\n")
    (root / ".github" / "workflows" / "extra.yaml").write_bytes(f"name: x\r{PIN}\n".encode())
    monkeypatch.setattr(pin_check, "list_tags", lambda _tag: ANNOTATED)
    assert pin_check.main([], root) == 2
    assert "carriage return" in capsys.readouterr().err
