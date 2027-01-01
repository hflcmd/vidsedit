"""Per-pack ``README.md`` parsing, validation, and asset path resolution.

The pack README is the agent's brief (README §4): YAML frontmatter holds hard
constraints, the free-form body holds soft guidance. Frontmatter is the only
place the agent reads *instructions* from; it never invents values.
"""

from __future__ import annotations

import fnmatch
import glob
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from . import config
from .errors import AssetMissing
from .util import read_text

try:  # PyYAML is a hard dependency, but keep the import local so the rest of
    import yaml  # the package degrades to a clear error instead of an ImportError.

    _HAVE_YAML = True
except Exception:  # pragma: no cover
    _HAVE_YAML = False


FRONTMATTER_DELIM = "---"

#: Known top-level keys, used only for friendly validation messages.
KNOWN_KEYS = {
    "pack_id", "title", "type", "license", "attribution", "locked",
    "audio", "video", "mood", "tags", "sync", "manual_listen",
    "effects_allowed", "effects_forbidden", "transition_default",
    "transition_pool", "color", "intensity_curve", "output",
}

MEDIA_TYPE_DEFAULT = "music_video"


class FrontmatterError(Exception):
    """The README frontmatter is malformed YAML."""


@dataclass
class ResolvedAsset:
    """A media file an asset spec resolved to, plus how it was found."""

    path: str          # repo-relative, POSIX separators
    abspath: Path
    bytes: int
    resolved_via: str  # pack_root | repo_root | glob | directory


@dataclass
class Issue:
    """A validation problem. ``code`` matches the guardrail names in README §14."""

    code: str
    message: str
    field: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "field": self.field}


@dataclass
class PackSpec:
    """Parsed view of one pack README."""

    path: Path                     # absolute path to the README
    pack_root: Path                # folder containing it
    meta: dict[str, Any]
    body: str
    issues: list[Issue] = field(default_factory=list)

    # --- convenience accessors -------------------------------------------------

    @property
    def pack_id(self) -> Optional[str]:
        value = self.meta.get("pack_id")
        return str(value) if value else None

    @property
    def title(self) -> Optional[str]:
        value = self.meta.get("title")
        return str(value) if value else None

    @property
    def license(self) -> Optional[str]:
        value = self.meta.get("license")
        return str(value) if value else None

    @property
    def attribution(self) -> Optional[str]:
        value = self.meta.get("attribution")
        return str(value) if value else None

    @property
    def locked(self) -> bool:
        return bool(self.meta.get("locked", False))

    @property
    def audio_master(self) -> Optional[str]:
        audio = self.meta.get("audio") or {}
        value = audio.get("master") if isinstance(audio, dict) else None
        return str(value) if value else None

    @property
    def body_text(self) -> str:
        return self.body.strip()

    def get(self, dotted: str, default: Any = None) -> Any:
        """Read a nested frontmatter key using dot syntax (``audio.bpm``)."""

        node: Any = self.meta
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


def split_frontmatter(text: str) -> tuple[str, str]:
    """Split a README into ``(frontmatter_text, body)``.

    Frontmatter must start on the very first line with ``---``. Anything else
    means the file has no frontmatter (the common case for a plain note), and
    the whole text is returned as the body.
    """

    if not text.startswith(FRONTMATTER_DELIM):
        return "", text
    lines = text.splitlines(keepends=True)
    if lines[0].strip() != FRONTMATTER_DELIM:
        return "", text
    for idx in range(1, len(lines)):
        if lines[idx].strip() == FRONTMATTER_DELIM:
            return "".join(lines[1:idx]), "".join(lines[idx + 1:])
    # Unterminated fence: treat everything after the opening delimiter as body.
    return "", "".join(lines[1:])


def parse_yaml(text: str) -> dict[str, Any]:
    if not _HAVE_YAML:
        raise FrontmatterError(
            "PyYAML is required to parse pack README frontmatter "
            "(pip install pyyaml)"
        )
    if not text.strip():
        return {}
    data = yaml.safe_load(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise FrontmatterError("frontmatter must be a YAML mapping")
    return dict(data)


def parse_pack_readme(path: os.PathLike[str] | str) -> PackSpec:
    p = Path(path)
    fm_text, body = split_frontmatter(read_text(p))
    meta = parse_yaml(fm_text) if fm_text.strip() else {}
    return PackSpec(path=p, pack_root=p.parent, meta=meta, body=body)


def validate_pack(spec: PackSpec) -> list[Issue]:
    """Validate required fields and obvious type errors (README §7.1 step 3).

    Missing ``pack_id``, ``license`` or ``audio.master`` locks the pack; the
    caller turns these issues into a ``PACK_LOCKED`` record.
    """

    issues: list[Issue] = []

    if not spec.pack_id:
        issues.append(Issue("PACK_LOCKED", "missing required field: pack_id", "pack_id"))
    elif not isinstance(spec.meta.get("pack_id"), str):
        issues.append(Issue("PACK_LOCKED", "pack_id must be a string", "pack_id"))

    if not spec.license:
        issues.append(Issue("PACK_LOCKED", "missing required field: license", "license"))
    elif str(spec.license).strip().lower() in {"unknown", "none", "n/a", "tbd"}:
        issues.append(
            Issue(
                "LICENSE_UNKNOWN",
                f"license is {spec.license!r}; public export is refused "
                "(use --preview-only for a watermarked preview)",
                "license",
            )
        )

    if not spec.audio_master:
        issues.append(Issue("PACK_LOCKED", "missing required field: audio.master", "audio.master"))

    if "type" in spec.meta and spec.meta.get("type") not in {
        "music_video", "music", "video", "audio", "edit"
    }:
        issues.append(
            Issue("SCHEMA_WARNING", f"unknown media type: {spec.meta.get('type')!r}", "type")
        )

    sync = spec.meta.get("sync")
    if isinstance(sync, dict) and "grid" in sync:
        if sync["grid"] not in config.SYNC_GRIDS:
            issues.append(
                Issue(
                    "SCHEMA_WARNING",
                    f"sync.grid must be one of {', '.join(config.SYNC_GRIDS)}",
                    "sync.grid",
                )
            )

    if spec.meta.get("manual_listen") not in (None, True, False):
        issues.append(Issue("SCHEMA_WARNING", "manual_listen must be a boolean", "manual_listen"))

    return issues


# --- asset resolution (README §4.1) --------------------------------------


def _is_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _media_files_in(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    found: list[Path] = []
    for entry in sorted(directory.rglob("*")):
        if entry.is_file() and entry.suffix.lower() in config.MEDIA_EXTS:
            found.append(entry)
    return found


def resolve_assets(
    repo_root: os.PathLike[str] | str,
    pack_root: os.PathLike[str] | str,
    spec: Any,
    *,
    extra_search_roots: Iterable[os.PathLike[str] | str] = (),
) -> list[ResolvedAsset]:
    """Resolve an asset spec to concrete files.

    ``spec`` may be a path, a glob, a directory, or a list of any of those.
    Resolution order is the one documented in README §4.1:

    1. relative to the pack root,
    2. relative to the repo root,
    3. glob search within the repo (last resort, logged by the caller).

    Unresolvable specs simply yield no assets; the caller decides whether that
    is fatal (``ASSET_MISSING`` + pack lock).
    """

    repo_root = Path(repo_root).resolve()
    pack_root = Path(pack_root).resolve()

    specs: list[str]
    if spec is None:
        specs = []
    elif isinstance(spec, (list, tuple)):
        specs = [str(s) for s in spec if s]
    else:
        specs = [str(spec)]

    out: list[ResolvedAsset] = []

    def add(path: Path, via: str) -> None:
        path = path.resolve()
        if not path.is_file() or path.suffix.lower() not in config.MEDIA_EXTS:
            return
        rel = _rel(path, repo_root)
        if any(existing.path == rel for existing in out):
            return
        out.append(
            ResolvedAsset(
                path=rel,
                abspath=path,
                bytes=path.stat().st_size,
                resolved_via=via,
            )
        )

    for item in specs:
        item = item.strip()
        if not item:
            continue

        # 1. pack root
        candidate = (pack_root / item)
        if _is_glob(item):
            hits = sorted(glob.glob(str(candidate), recursive=True))
            for hit in hits:
                add(Path(hit), "pack_root_glob")
            if hits:
                continue
        else:
            if candidate.is_dir():
                for f in _media_files_in(candidate):
                    add(f, "pack_root")
                if any(a.resolved_via == "pack_root" for a in out):
                    continue
            elif candidate.is_file():
                add(candidate, "pack_root")
                continue

        # 2. repo root
        candidate = (repo_root / item)
        if _is_glob(item):
            hits = sorted(glob.glob(str(candidate), recursive=True))
            for hit in hits:
                add(Path(hit), "repo_root_glob")
            if hits:
                continue
        else:
            if candidate.is_dir():
                for f in _media_files_in(candidate):
                    add(f, "repo_root")
                if any(a.resolved_via == "repo_root" for a in out):
                    continue
            elif candidate.is_file():
                add(candidate, "repo_root")
                continue

        # 3. last resort: search by basename anywhere in the repo
        base = os.path.basename(item)
        hits: list[Path] = []
        for root in (repo_root, *extra_search_roots):
            root = Path(root).resolve()
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in config.SKIP_DIR_NAMES]
                if base in filenames:
                    hits.append(Path(dirpath) / base)
                if len(hits) > 64:
                    break
        for hit in sorted(hits):
            add(hit, "glob_search")

    return out


def resolve_single_asset(
    repo_root: os.PathLike[str] | str,
    pack_root: os.PathLike[str] | str,
    spec: Any,
) -> ResolvedAsset:
    """Resolve a spec that must name exactly one file (e.g. ``audio.master``)."""

    assets = resolve_assets(repo_root, pack_root, spec)
    if not assets:
        raise AssetMissing(f"could not resolve {spec!r}")
    if len(assets) > 1:
        # Prefer the shallowest match, then the lexicographically first.
        assets.sort(key=lambda a: (a.abspath.parts.__len__(), a.path))
    return assets[0]
