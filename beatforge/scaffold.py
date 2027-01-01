"""``--scaffold-readme`` — propose a README for folders that have media but no
brief (README §3.4 ``unanchored_media``, §14).

Scaffolding is **never** automatic: it reports candidates and, unless
``write=True`` is passed, only shows what it would create. The generated
frontmatter is a template — it never invents a license or a BPM.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from . import config
from .discovery import Discovery, discover
from .media import is_media
from .util import LOG, write_text


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "pack"


def _title(value: str) -> str:
    return value.replace("-", " ").replace("_", " ").strip().title()


def candidate_dirs(repo_root: os.PathLike[str] | str) -> list[str]:
    """Directories containing media but no ``README.md``."""

    root = Path(repo_root)
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in config.SKIP_DIR_NAMES)
        media = [f for f in filenames if is_media(f)]
        if not media:
            continue
        if "README.md" in filenames:
            continue
        rel = Path(dirpath).relative_to(root).as_posix()
        if rel == ".":
            continue
        out.append(rel)
    return sorted(out)


def template_readme(dirname: str, audio_files: list[str], video_files: list[str]) -> str:
    """Build a README skeleton. Required fields are left explicitly blank."""

    pack_id = _slug(dirname)
    title = _title(dirname)
    master = audio_files[0] if audio_files else ""
    clips = os.path.commonpath(video_files) if video_files else ""
    clips = clips if clips and clips != "." else ("." if video_files else "")

    return f"""---
pack_id: {pack_id}
title: "{title}"
type: music_video
license: unknown          # TODO: set a real SPDX license before public export
attribution: ""           # TODO: credit line required in outputs
locked: false

audio:
  master: {master}
  bpm: null               # optional; the agent verifies it
  duration_target_s: null

video:
  clips: {clips}
  min_clip_len_s: 0.4
  max_clip_len_s: 2.5
  orientation: landscape     # landscape | portrait | square
  fps: 30
  resolution: 1920x1080

mood: []
tags: []

sync:
  grid: beat                # beat | half-beat | bar | phrase
  downbeat_cuts: true
  allow_offbeat_stabs: true

manual_listen: true

effects_allowed: []
effects_forbidden: []

transition_default: cut
transition_pool: [cut]

intensity_curve:
  intro: 0.2
  verse: 0.5
  chorus: 1.0
  bridge: 0.4
  outro: 0.6

output:
  filename: {pack_id}_final_v{{rev}}.mp4
---

# {title}

<!-- Editing notes for the agent and for humans. Body text is soft guidance;
     frontmatter is a hard constraint. -->
"""


def scaffold(
    repo_root: Optional[os.PathLike[str] | str] = None,
    *,
    discovery: Optional[Discovery] = None,
    write: bool = False,
    verbose: bool = False,
) -> list[dict[str, Any]]:
    """Return the scaffold plan; write READMEs only when ``write=True``."""

    root = Path(repo_root) if repo_root else config.find_repo_root()
    discovery = discovery or discover(root)
    candidates = [c for c in candidate_dirs(root) if c not in {p.rel_path for p in discovery.packs}]

    plans: list[dict[str, Any]] = []
    for rel in candidates:
        folder = root / rel
        files = sorted(p for p in folder.rglob("*") if p.is_file() and is_media(p))
        audio = [f for f in files if f.suffix.lower() in config.AUDIO_EXTS]
        video = [f for f in files if f.suffix.lower() in config.VIDEO_EXTS]

        def relpath(p: Path) -> str:
            return p.relative_to(folder).as_posix()

        content = template_readme(Path(rel).name, [relpath(p) for p in audio], [relpath(p) for p in video])
        target = folder / "README.md"
        plan = {
            "dir": rel,
            "target": str(target),
            "audio_files": [relpath(p) for p in audio],
            "video_files": [relpath(p) for p in video],
            "content": content,
            "written": False,
        }
        if write:
            write_text(target, content)
            plan["written"] = True
            LOG.info("wrote scaffold README: %s", target)
        plans.append(plan)

    if verbose:
        for plan in plans:
            LOG.info(
                "candidate %s (%d audio, %d video)", plan["dir"], len(plan["audio_files"]), len(plan["video_files"])
            )
    return plans
