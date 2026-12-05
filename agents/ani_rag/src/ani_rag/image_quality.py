"""Resolution-aware image candidate ranking shared by storage and generation."""

from __future__ import annotations

from dataclasses import replace

from PIL import Image

from ani_rag.content import ImageAsset


def _card_target(width: int, height: int) -> tuple[int, int]:
    ratio = width / height
    if ratio >= 2.4:
        return 1080, 432
    if ratio < 0.82:
        return 850, 1200
    if ratio < 1.25:
        return 900, 900
    return 1080, 700


def card_image_candidate(asset: ImageAsset) -> ImageAsset | None:
    """Remove thumbnails that need more than 2× enlargement even when fitted without cropping."""
    width, height = asset.width or 0, asset.height or 0
    if width <= 0 or height <= 0:
        try:
            with Image.open(asset.local_path) as image:
                width, height = image.size
        except (OSError, ValueError):
            # An unmeasured legacy asset still needs the downstream visual check.
            return asset
        asset = replace(asset, width=width, height=height)
    target_width, target_height = _card_target(width, height)
    if width * 2 < target_width and height * 2 < target_height:
        return None
    return asset


def image_resolution_tier(width: int | None, height: int | None) -> int:
    """Return a preference tier for likely card-size sharpness; 0 is best, 2 is weakest."""
    width, height = width or 0, height or 0
    if width <= 0 or height <= 0:
        return 2
    target_width, target_height = _card_target(width, height)
    coverage = min(width / target_width, height / target_height)
    return 0 if coverage >= 1.0 else 1 if coverage >= 0.65 else 2
