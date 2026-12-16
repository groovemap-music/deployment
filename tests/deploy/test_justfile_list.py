"""`just --list` must describe every recipe in one line, with the operator recipes first."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]

JUST = shutil.which("just")

pytestmark = pytest.mark.skipif(JUST is None, reason="just is not installed")


def _recipes() -> dict[str, dict]:
    dump = subprocess.run([str(JUST), "--dump", "--dump-format", "json"], cwd=ROOT, check=True, capture_output=True, text=True)
    return {n: r for n, r in json.loads(dump.stdout)["recipes"].items() if not r["private"]}


def _group(recipe: dict) -> str | None:
    for attribute in recipe["attributes"]:
        if isinstance(attribute, dict) and "group" in attribute:
            return str(attribute["group"])
    return None


def test_every_public_recipe_has_a_one_line_summary() -> None:
    bad = {
        name: recipe["doc"]
        for name, recipe in _recipes().items()
        if not recipe["doc"] or not recipe["doc"][0].isupper() or not recipe["doc"].endswith((".", "`"))
    }
    assert not bad, f"recipes without a self-contained one-line summary: {bad}"


def test_summaries_are_not_the_tail_of_a_longer_comment() -> None:
    # The doc comes from the last comment line; an explicit [doc()] replaces it.
    for name, recipe in _recipes().items():
        assert any(isinstance(a, dict) and "doc" in a for a in recipe["attributes"]), name


def test_every_public_recipe_is_grouped_with_operator_recipes_first() -> None:
    recipes = _recipes()
    groups = {name: _group(recipe) for name, recipe in recipes.items()}
    assert all(groups.values()), f"ungrouped: {[n for n, g in groups.items() if not g]}"
    assert min(g or "" for g in groups.values()) == groups["deploy"] == groups["status"]
    listing = subprocess.run([str(JUST), "--list"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    assert listing.index(f"[{groups['deploy']}]") < listing.index(f"[{groups['check']}]")
