"""Platform and index-digest evidence shared by the delivery validators.

The supported platforms and the index check are the ones `check-images.py` applies at promotion;
this module only binds an operator's copy of the raw index to the digest a record pins.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any


def _load_image_policy() -> Any:
    spec = importlib.util.spec_from_file_location("check_images", Path(__file__).with_name("check-images.py"))
    if spec is None or spec.loader is None:
        raise ImportError("check-images.py is required beside the delivery tooling")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_POLICY = _load_image_policy()
SUPPORTED_PLATFORMS: tuple[str, ...] = _POLICY.REQUIRED_PLATFORMS


def require_index_platform(image: str, platform: Any, index_manifest: Any) -> None:
    """Require a supported target platform, listed by the multi-arch index that `image` pins.

    `index_manifest` is the exact text of `docker buildx imagetools inspect --raw <image>`. Its
    sha256 must be the pinned digest, so a per-platform digest (a manifest with no index) is refused.
    """
    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError("unsupported target platform")
    if not isinstance(index_manifest, str) or "sha256:" + hashlib.sha256(index_manifest.encode()).hexdigest() != image.rpartition("@")[2]:
        raise ValueError("raw index manifest does not match the pinned digest")
    manifest = json.loads(index_manifest)
    if not isinstance(manifest, dict):
        raise ValueError("pinned digest is not a multi-arch index")
    try:
        listed = _POLICY.index_platforms(manifest)
    except (AssertionError, AttributeError, TypeError) as error:
        raise ValueError("pinned digest is not a multi-arch index of the supported platforms") from error
    if platform not in listed:
        raise ValueError("pinned index does not list the target platform")
