"""Recipe loading (README §11).

A recipe is a ``*.recipe.yaml`` anywhere in the repo. It supplies the output
format, cut density and loudness target. Recipes are discovered, never assumed
to live in a ``recipes/`` folder — though that folder is honoured as a
convenience convention.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from . import config
from .util import LOG, read_text

DEFAULT_RECIPE_NAME = "default"


DEFAULT_RECIPE: dict[str, Any] = {
    "name": DEFAULT_RECIPE_NAME,
    "resolution": config.DEFAULTS["resolution"],
    "fps": config.DEFAULTS["fps"],
    "max_duration_s": None,
    "loudness_lufs": config.DEFAULTS["loudness_lufs"],
    "default_transition": config.DEFAULTS["transition_default"],
    "cut_density": "medium",
    "safe_area": False,
    "caption_safe_zone": None,
    "manual_listen": True,
    "crf": config.DEFAULTS["crf"],
    "preset": config.DEFAULTS["preset"],
}


def parse_recipe(path: os.PathLike[str] | str) -> dict[str, Any]:
    try:
        import yaml
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("PyYAML is required to read recipes") from exc

    data = yaml.safe_load(read_text(path)) or {}
    if not isinstance(data, dict):
        raise RuntimeError(f"recipe must be a YAML mapping: {path}")
    recipe = dict(DEFAULT_RECIPE)
    recipe.update(data)
    recipe["_path"] = str(path)
    return recipe


def _recipe_stem(name: str) -> str:
    """``tiktok_vertical.recipe.yaml`` and ``tiktok_vertical`` share a stem."""

    base = Path(name).name
    for suffix in (".recipe.yaml", ".recipe.yml", ".yaml", ".yml"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return Path(base).stem


def find_recipe_file(
    repo_root: os.PathLike[str] | str,
    recipe_files: list[str],
    spec: Optional[str] = None,
    pack_root: Optional[os.PathLike[str] | str] = None,
) -> Optional[Path]:
    """Resolve a recipe spec (name or path) to a discovered recipe file."""

    if not spec:
        return None
    root = Path(repo_root)
    pack_root = Path(pack_root) if pack_root else None

    candidates: list[Path] = []
    if pack_root is not None:
        candidates.append(pack_root / spec)
    candidates.append(root / spec)

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()

    stem = _recipe_stem(spec)
    matches = [f for f in recipe_files if _recipe_stem(f) == stem]
    if not matches:
        matches = [f for f in recipe_files if Path(f).name == Path(spec).name]
    if matches:
        return (root / matches[0]).resolve()
    return None


def load_recipe(
    repo_root: os.PathLike[str] | str,
    recipe_files: list[str],
    spec: Optional[str] = None,
    pack_root: Optional[os.PathLike[str] | str] = None,
) -> dict[str, Any]:
    """Load a recipe, falling back to the built-in default.

    A missing or unresolvable recipe is a warning, not a hard failure: the
    default recipe keeps the pipeline usable.
    """

    path = find_recipe_file(repo_root, recipe_files, spec, pack_root)
    if path is None:
        if spec:
            LOG.warning(
                "recipe %r not found; using built-in defaults", spec
            )
        recipe = dict(DEFAULT_RECIPE)
        recipe["_path"] = None
        recipe["_requested"] = spec
        return recipe
    try:
        return parse_recipe(path)
    except Exception as exc:
        LOG.warning("could not parse recipe %s: %s; using defaults", path, exc)
        recipe = dict(DEFAULT_RECIPE)
        recipe["_path"] = str(path)
        recipe["_error"] = str(exc)
        return recipe
