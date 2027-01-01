"""Repository discovery — the agent's "what is actually in this repo" pass.

Implements README §3 (discovery algorithm, edge cases), §4.1 (path resolution),
§5 (``manifest.json``) and §14 (``UNANCHORED_MEDIA`` / ``PACK_LOCKED`` /
duplicate ``pack_id`` handling).

Nothing about layout is hardcoded: pack roots, effects, recipes and the output
root are all found by walking the tree.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from . import config
from .errors import AssetMissing, DiscoveryError
from .frontmatter import (
    Issue,
    PackSpec,
    parse_pack_readme,
    resolve_assets,
    resolve_single_asset,
    validate_pack,
)
from .media import is_media, probe_with_hash
from .util import LOG, dump_json, load_json, read_text, utc_now_iso, unique_names


# --- dataclasses ---------------------------------------------------------


@dataclass
class DiscoveredPack:
    spec: PackSpec
    rel_path: str
    signals: list[str] = field(default_factory=list)
    assets: dict[str, list[Any]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    lock_reasons: list[str] = field(default_factory=list)

    @property
    def pack_id(self) -> Optional[str]:
        return self.spec.pack_id

    @property
    def locked(self) -> bool:
        return bool(self.spec.locked) or bool(self.lock_reasons)

    @property
    def export_blocked(self) -> bool:
        return any(i.code == "LICENSE_UNKNOWN" for i in self.issues)

    def all_assets(self) -> list[Any]:
        out: list[Any] = []
        for group in self.assets.values():
            out.extend(group)
        return out

    def audio_assets(self) -> list[Any]:
        return list(self.assets.get("audio.master", [])) + list(self.assets.get("audio.stems", []))

    def video_assets(self) -> list[Any]:
        return list(self.assets.get("video.clips", []))


@dataclass
class Discovery:
    repo_root: Path
    packs: list[DiscoveredPack]
    unanchored_media: list[str]
    effect_files: list[str]
    recipe_files: list[str]
    output_root: Path
    output_root_source: str
    manifest_path: Path
    manifest_source: str
    ignore_globs: list[str] = field(default_factory=list)
    signals_used: dict[str, int] = field(default_factory=dict)
    repo_commit: Optional[str] = None
    config: dict[str, Any] = field(default_factory=dict)

    # --- reporting ----------------------------------------------------------

    def summary(self) -> str:
        lines = [
            f"repo root: {self.repo_root}",
            f"commit: {self.repo_commit or 'unknown'}",
            f"packs: {len(self.packs)} "
            f"({sum(1 for p in self.packs if p.locked)} locked)",
            f"effects: {len(self.effect_files)}",
            f"recipes: {len(self.recipe_files)}",
            f"output root: {self.output_root} (via {self.output_root_source})",
            f"manifest: {self.manifest_path} (via {self.manifest_source})",
        ]
        if self.unanchored_media:
            lines.append(f"unanchored media: {len(self.unanchored_media)} file(s)")
        return "\n".join(lines)

    def to_manifest(self) -> dict[str, Any]:
        """Build the manifest described in README §5."""

        return {
            "generated_at": utc_now_iso(),
            "schema_version": config.schema_version(),
            "repo_commit": self.repo_commit,
            "repo_root": str(self.repo_root),
            "discovery": {
                "pack_roots": [p.rel_path for p in self.packs],
                "effect_files": list(self.effect_files),
                "recipe_files": list(self.recipe_files),
                "output_root": self.output_root.as_posix(),
                "output_root_source": self.output_root_source,
                "unanchored_media": list(self.unanchored_media),
                "signals_used": dict(self.signals_used),
                "ignore_globs": list(self.ignore_globs),
            },
            "config": self.config,
            "packs": [self._pack_entry(p) for p in self.packs],
        }

    def _pack_entry(self, pack: DiscoveredPack) -> dict[str, Any]:
        assets = []
        seen: set[str] = set()
        for group, items in pack.assets.items():
            for asset in items:
                if asset.path in seen:
                    continue
                seen.add(asset.path)
                entry = {
                    "path": asset.path,
                    "resolved_via": asset.resolved_via,
                    "group": group,
                    "bytes": asset.bytes,
                }
                try:
                    info = probe_with_hash(asset.abspath)
                    entry["sha256"] = info.get("sha256")
                    entry["duration_s"] = info.get("duration_s")
                    entry["kind"] = info.get("kind")
                except Exception as exc:  # pragma: no cover - defensive
                    entry["probe_error"] = str(exc)
                assets.append(entry)

        return {
            "pack_id": pack.pack_id,
            "title": pack.spec.title,
            "path": pack.rel_path,
            "license": pack.spec.license,
            "attribution": pack.spec.attribution,
            "locked": pack.locked,
            "lock_reasons": list(pack.lock_reasons),
            "export_blocked": pack.export_blocked,
            "signals": list(pack.signals),
            "issues": [i.as_dict() for i in pack.issues],
            "bpm": pack.spec.get("audio.bpm"),
            "duration_target_s": pack.spec.get("audio.duration_target_s"),
            "assets": assets,
        }


# --- helpers -------------------------------------------------------------


def _git_commit(repo_root: Path) -> Optional[str]:
    from .util import run

    proc = run(["git", "-C", str(repo_root), "rev-parse", "HEAD"])
    if proc.returncode == 0:
        return proc.stdout.strip()
    return None


def load_ignore_globs(repo_root: Path) -> list[str]:
    path = repo_root / config.IGNORE_FILE
    if not path.exists():
        return []
    globs = []
    for line in read_text(path).splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            globs.append(line)
    return globs


def _ignored(rel_path: str, globs: Iterable[str]) -> bool:
    rel = Path(rel_path).as_posix()
    for pattern in globs:
        if fnmatch.fnmatch(rel, pattern):
            return True
        # Also allow directory-style patterns like "exports/"
        if pattern.endswith("/") and rel.startswith(pattern):
            return True
        if fnmatch.fnmatch(Path(rel).name, pattern):
            return True
    return False


def walk_files(
    root: os.PathLike[str] | str,
    ignore_globs: Optional[Iterable[str]] = None,
) -> list[str]:
    """Return every file under *root* as a POSIX relative path.

    Skips the directory names in :data:`config.SKIP_DIR_NAMES` and anything
    matched by ``.beatforgeignore`` (README §3.1 step 2).
    """

    root = Path(root).resolve()
    globs = list(ignore_globs or [])
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in config.SKIP_DIR_NAMES)
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            if globs and _ignored(rel, globs):
                continue
            out.append(rel)
    return sorted(out)


def load_repo_config(repo_root: Path) -> dict[str, Any]:
    for candidate in config.CONFIG_PATHS:
        path = repo_root / candidate
        if not path.exists():
            continue
        try:
            import yaml

            data = yaml.safe_load(read_text(path))
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            LOG.warning("could not parse %s: %s", path, exc)
            return {}
    return {}


def _repo_readme_frontmatter(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "README.md"
    if not path.exists():
        return {}
    try:
        spec = parse_pack_readme(path)
        return spec.meta
    except Exception as exc:
        LOG.warning("could not parse repo README frontmatter: %s", exc)
        return {}


def _resolve_output_root(
    repo_root: Path, cli_value: Optional[str], repo_meta: dict[str, Any], cfg: dict[str, Any]
) -> tuple[Path, str]:
    if cli_value:
        return (repo_root / cli_value).resolve(), "cli"
    for source, value in (("repo_readme", repo_meta.get("output_dir")), ("config", cfg.get("output_dir"))):
        if value:
            return (repo_root / str(value)).resolve(), source
    return config.default_output_root(repo_root), "default"


def _resolve_manifest_path(
    repo_root: Path, cli_value: Optional[str]
) -> tuple[Path, str]:
    if cli_value:
        return (repo_root / cli_value).resolve(), "cli"
    for candidate in config.MANIFEST_PATHS:
        if (repo_root / candidate).exists():
            return (repo_root / candidate).resolve(), "existing"
    return (repo_root / config.MANIFEST_PATHS[0]).resolve(), "default"


# --- discovery -----------------------------------------------------------


def _read_packs_override(repo_root: Path) -> list[str]:
    path = repo_root / config.PACKS_OVERRIDE_FILE
    if not path.exists():
        return []
    out = []
    for line in read_text(path).splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _directories(files: Iterable[str]) -> list[str]:
    dirs: set[str] = set()
    for rel in files:
        parts = Path(rel).parts
        for i in range(1, len(parts)):
            dirs.add(Path(*parts[:i]).as_posix())
    return sorted(dirs)


def discover(
    repo_root: Optional[os.PathLike[str] | str] = None,
    *,
    output_dir: Optional[str] = None,
    manifest_path: Optional[str] = None,
    packs_override: Optional[Iterable[str]] = None,
    verbose: bool = False,
) -> Discovery:
    """Walk the repo and build the full discovery index (README §3.1)."""

    root = Path(repo_root).resolve() if repo_root else config.find_repo_root()
    if not root.exists():
        raise DiscoveryError(f"repo root does not exist: {root}")

    ignore_globs = load_ignore_globs(root)
    cfg = load_repo_config(root)
    repo_meta = _repo_readme_frontmatter(root)
    files = walk_files(root, ignore_globs)

    output_root, output_source = _resolve_output_root(root, output_dir, repo_meta, cfg)
    manifest_path_resolved, manifest_source = _resolve_manifest_path(root, manifest_path)

    signals: dict[str, int] = {
        "pack_id_frontmatter": 0,
        "media_type_frontmatter": 0,
        "media_plus_readme": 0,
        "manual_override": 0,
    }

    candidates: dict[str, list[str]] = {}

    # Signal 1/2: README frontmatter.
    for rel in files:
        if Path(rel).name.lower() != "readme.md":
            continue
        directory = Path(rel).parent.as_posix()
        if directory == ".":
            directory = ""
        try:
            spec = parse_pack_readme(root / rel)
        except Exception as exc:
            LOG.warning("skipping unreadable README %s: %s", rel, exc)
            continue
        if spec.pack_id:
            candidates.setdefault(directory, [])
            if "pack_id" not in candidates[directory]:
                candidates[directory].append("pack_id")
                signals["pack_id_frontmatter"] += 1
        elif spec.meta.get("type"):
            candidates.setdefault(directory, [])
            if "media_type" not in candidates[directory]:
                candidates[directory].append("media_type")
                signals["media_type_frontmatter"] += 1

    # Signal 3: directory containing both media and a README.
    readme_dirs = {
        Path(rel).parent.as_posix() or "." for rel in files if Path(rel).name.lower() == "readme.md"
    }
    media_files = [rel for rel in files if is_media(rel)]
    for rel in media_files:
        directory = Path(rel).parent.as_posix()
        # Walk upwards: any ancestor that has a README is a pack root candidate.
        parts = Path(directory).parts
        for i in range(len(parts), 0, -1):
            ancestor = Path(*parts[:i]).as_posix() if i else "."
            if ancestor in readme_dirs and ancestor not in candidates:
                candidates[ancestor] = ["media_plus_readme"]
                signals["media_plus_readme"] += 1
                break

    # Signal 4: manual override / hint list.
    overrides = list(packs_override or []) or _read_packs_override(root)
    for entry in overrides:
        rel_dir = str(Path(entry)).rstrip("/")
        target = (root / rel_dir).resolve()
        if not target.is_dir():
            LOG.warning("manual pack override does not exist: %s", entry)
            continue
        resolved_rel = Path(rel_dir).as_posix()
        candidates.setdefault(resolved_rel, [])
        if "manual_override" not in candidates[resolved_rel]:
            candidates[resolved_rel].append("manual_override")
            signals["manual_override"] += 1

    packs: list[DiscoveredPack] = []
    seen_ids: dict[str, str] = {}

    for rel_dir in sorted(candidates):
        readme_path = root / rel_dir / "README.md"
        if not readme_path.exists():
            LOG.warning("pack candidate %s has no README.md; skipping", rel_dir)
            continue
        spec = parse_pack_readme(readme_path)
        pack = DiscoveredPack(
            spec=spec,
            rel_path=rel_dir,
            signals=candidates[rel_dir],
        )

        issues = validate_pack(spec)
        pack.issues.extend(issues)

        if spec.locked:
            pack.lock_reasons.append("frontmatter locked: true")
        # Missing required frontmatter fields lock the pack (README §7.1 step 3).
        for issue in issues:
            if issue.code == "PACK_LOCKED":
                pack.lock_reasons.append(f"{issue.field}: {issue.message}")

        # Resolve declared assets.
        audio_master = spec.audio_master
        if audio_master:
            try:
                asset = resolve_single_asset(root, spec.pack_root, audio_master)
                pack.assets["audio.master"] = [asset]
            except AssetMissing as exc:
                pack.issues.append(Issue("ASSET_MISSING", str(exc), "audio.master"))
                pack.lock_reasons.append(f"ASSET_MISSING: audio.master ({audio_master})")
        stems = spec.get("audio.stems")
        if stems:
            pack.assets["audio.stems"] = resolve_assets(root, spec.pack_root, stems)

        clips = spec.get("video.clips")
        if clips:
            pack.assets["video.clips"] = resolve_assets(root, spec.pack_root, clips)

        if pack.pack_id:
            if pack.pack_id in seen_ids and seen_ids[pack.pack_id] != rel_dir:
                raise DiscoveryError(
                    f"two packs share pack_id {pack.pack_id!r}: "
                    f"{seen_ids[pack.pack_id]} and {rel_dir} (README §14)"
                )
            seen_ids[pack.pack_id] = rel_dir

        packs.append(pack)

    # Unanchored media: media in a directory with no README anywhere above it.
    anchored_dirs = set(candidates)
    unanchored: list[str] = []
    for rel in media_files:
        parts = Path(rel).parent.parts
        anchored = False
        for i in range(len(parts), -1, -1):
            ancestor = Path(*parts[:i]).as_posix() if i else "."
            if ancestor in anchored_dirs:
                anchored = True
                break
        if not anchored:
            unanchored.append(rel)

    effect_files = [
        rel
        for rel in files
        if rel.endswith(config.EFFECT_FILE_SUFFIX) or (
            Path(rel).parent.name == "effects" and Path(rel).suffix == ".json"
        )
    ]
    recipe_files = [
        rel
        for rel in files
        if rel.endswith(config.RECIPE_FILE_SUFFIX) or (
            Path(rel).parent.name == "recipes" and Path(rel).suffix in {".yaml", ".yml"}
        )
    ]

    if verbose:
        LOG.info("scanned %d files under %s", len(files), root)
        LOG.info("pack candidates: %s", sorted(candidates) or "none")
        LOG.info("signals: %s", signals)

    return Discovery(
        repo_root=root,
        packs=packs,
        unanchored_media=sorted(set(unanchored)),
        effect_files=sorted(set(effect_files)),
        recipe_files=sorted(set(recipe_files)),
        output_root=output_root,
        output_root_source=output_source,
        manifest_path=manifest_path_resolved,
        manifest_source=manifest_source,
        ignore_globs=ignore_globs,
        signals_used=signals,
        repo_commit=_git_commit(root),
        config=cfg,
    )


def write_manifest(discovery: Discovery, path: Optional[os.PathLike[str] | str] = None) -> Path:
    target = Path(path) if path else discovery.manifest_path
    dump_json(target, discovery.to_manifest())
    LOG.info("wrote manifest: %s", target)
    return target


def load_manifest(repo_root: Optional[os.PathLike[str] | str] = None) -> dict[str, Any]:
    root = Path(repo_root).resolve() if repo_root else config.find_repo_root()
    for candidate in config.MANIFEST_PATHS:
        path = root / candidate
        if path.exists():
            data = load_json(path)
            if isinstance(data, dict):
                return data
    return {}


def find_pack(
    discovery: Discovery, pack: Optional[str] = None, pack_path: Optional[str] = None
) -> DiscoveredPack:
    """Select one pack by ``pack_id`` or by relative path."""

    from .errors import BeatforgeError

    if pack_path:
        rel = Path(pack_path).as_posix().rstrip("/")
        for p in discovery.packs:
            if p.rel_path == rel:
                return p
        raise BeatforgeError(f"no discovered pack at path {pack_path!r}")
    if pack:
        for p in discovery.packs:
            if p.pack_id == pack:
                return p
        for p in discovery.packs:  # locked packs have no id; accept their path
            if p.rel_path == Path(pack).as_posix().rstrip("/"):
                return p
        raise BeatforgeError(
            f"no discovered pack with pack_id {pack!r} "
            f"(discovered: {', '.join(sorted(str(p.pack_id) for p in discovery.packs)) or 'none'})"
        )
    if len(discovery.packs) == 1:
        return discovery.packs[0]
    raise BeatforgeError(
        "select a pack with --pack <pack_id> or --pack-path <path> "
        f"({len(discovery.packs)} discovered)"
    )
