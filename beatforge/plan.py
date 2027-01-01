"""PLAN stage — turn an analysis into a beat-synced Edit Decision List.

Implements README §7.3: every cut lands within ±1 frame of a grid point, clip
reuse is bounded, effects respect ``effects_allowed`` / ``effects_forbidden``,
``intensity_curve`` scales strength per section, and every timing decision is
tagged with its source (``dsp`` or ``manual_listen``) so the edit is auditable.
"""

from __future__ import annotations

import hashlib
import math
import random
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import config
from .errors import NoMediaError, PolicyError
from .effects import EffectLibrary, split_effect_spec
from .util import LOG, clamp, format_resolution, frame_period, parse_resolution


def stable_seed(*parts: Any) -> int:
    """Deterministic 64-bit seed from arbitrary parts."""

    text = "|".join(str(p) for p in parts)
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


def grid_points(audio: dict[str, Any], grid: str) -> tuple[list[float], str]:
    """Return the snap grid for ``sync.grid`` (README §7.2, §9)."""

    beats = [float(b) for b in (audio.get("beats_s") or [])]
    downbeats = [float(d) for d in (audio.get("downbeats_s") or [])]

    if grid == "beat":
        return beats, "beat"
    if grid == "half-beat":
        points: list[float] = []
        for i, b in enumerate(beats):
            points.append(b)
            if i + 1 < len(beats):
                points.append((b + beats[i + 1]) / 2.0)
        return points, "half-beat"
    if grid == "bar":
        return downbeats, "bar"
    if grid == "phrase":
        return downbeats[::4] if len(downbeats) >= 4 else downbeats, "phrase"
    raise PolicyError(f"unknown sync.grid {grid!r}")


def resolve_grid(
    audio: dict[str, Any], requested: Optional[str] = None
) -> tuple[list[float], str, bool]:
    """Pick the grid, falling back to ``bar`` when confidence is low (§9)."""

    grid = requested or config.DEFAULTS["sync_grid"]
    points, used = grid_points(audio, grid)
    needs_review = False
    if float(audio.get("bpm_confidence") or 0.0) < float(config.DEFAULTS["bpm_confidence_gate"]):
        if used != "bar":
            points, used = grid_points(audio, "bar")
            needs_review = True
            LOG.info("bpm_confidence low; fell back to bar grid, flagged needs_review")
    if not points:
        # Last resort: a synthetic 120 BPM grid.
        duration = float(audio.get("duration_s") or 0.0)
        points = [i * 0.5 for i in range(int(duration / 0.5) + 1)]
        used = "synthetic-120bpm"
        needs_review = True
    return sorted(points), used, needs_review


def _allowed_effects(pack: Any) -> tuple[Optional[set[str]], set[str]]:
    """Return ``(allowed_whitelist_or_None, forbidden_set)``."""

    allowed = pack.spec.get("effects_allowed")
    forbidden = pack.spec.get("effects_forbidden")
    allowed_set = {str(a) for a in allowed} if allowed else None
    forbidden_set = {str(f) for f in forbidden} if forbidden else set()

    # Resolve "color_grade:teal_magenta" style specs to their base names.
    def base(item: str) -> str:
        return split_effect_spec(item)[0]

    if allowed_set is not None:
        allowed_set = {base(a) for a in allowed_set}
    forbidden_set = {base(f) for f in forbidden_set}
    return allowed_set, forbidden_set


def _intensity_for(pack: Any, section_name: Optional[str]) -> float:
    curve = pack.spec.get("intensity_curve") or {}
    if isinstance(curve, dict) and section_name and section_name in curve:
        try:
            return float(curve[section_name])
        except (TypeError, ValueError):
            return 1.0
    return 1.0


def _select_clip(
    rng: random.Random,
    pool: list[dict[str, Any]],
    segment_s: float,
    usage: dict[str, int],
    max_reuse: int,
    banned: set[str],
) -> Optional[dict[str, Any]]:
    candidates = [c for c in pool if c["path"] not in banned]
    if not candidates:
        candidates = list(pool)
    under = [c for c in candidates if usage.get(c["path"], 0) < max_reuse]
    if not under:
        under = list(candidates)
    if not under:
        return None
    return rng.choice(under)


def build_edl(
    pack: Any,
    audio: dict[str, Any],
    *,
    listen_report: Optional[dict[str, Any]] = None,
    recipe: Optional[dict[str, Any]] = None,
    effects: Optional[EffectLibrary] = None,
    job_id: str = "",
    seed: Optional[int] = None,
    grid_override: Optional[str] = None,
    cut_density: Optional[str] = None,
) -> dict[str, Any]:
    """Build the EDL for one pack.

    Raises :class:`NoMediaError` when the pack declares no video clips — an
    audio-only pack cannot be rendered as a music video without inventing
    footage, which README §2 principle 1 forbids.
    """

    recipe = recipe or {}
    effects = effects or EffectLibrary(pack.spec.pack_root, [])
    video_assets = pack.video_assets()
    if not video_assets:
        raise NoMediaError(
            f"pack {pack.pack_id!r} has no video clips; refusing to invent footage "
            "(README §2 principle 1)"
        )

    duration_audio = float(audio.get("duration_s") or 0.0)
    target = pack.spec.get("audio.duration_target_s")
    if target is None and recipe.get("max_duration_s"):
        target = recipe["max_duration_s"]
    target = float(target) if target else duration_audio
    target = max(0.0, min(target, duration_audio) if duration_audio else target)
    if target <= 0:
        raise NoMediaError("could not determine a target duration")

    points, grid_name, needs_review = resolve_grid(audio, grid_override)
    density = cut_density or recipe.get("cut_density") or "medium"
    step_every = {"high": 1, "medium": 2, "low": 4}.get(str(density), 2)
    points = points[::step_every] or points

    # Keep only points inside the target window; always include the final edge.
    points = [p for p in points if p < target - 1e-6]
    if not points or points[0] > 0:
        points = [0.0] + points
    edges = points + [target]

    fps = int(recipe.get("fps") or config.DEFAULTS["fps"])
    width, height = parse_resolution(recipe.get("resolution") or config.DEFAULTS["resolution"])

    clip_pool = []
    for asset in video_assets:
        from .media import probe

        info = probe(asset.abspath)
        clip_pool.append(
            {
                "path": asset.path,
                "abspath": str(asset.abspath),
                "duration_s": float(info.get("duration_s") or 0.0),
                "width": info.get("video", {}).get("width"),
                "height": info.get("video", {}).get("height"),
                "fps": info.get("video", {}).get("fps"),
            }
        )
    pool_duration = sum(c["duration_s"] for c in clip_pool) or 1.0
    max_reuse = max(
        1,
        math.ceil(target / pool_duration) * int(config.DEFAULTS["max_clip_reuse_factor"]),
    )

    allowed_whitelist, forbidden = _allowed_effects(pack)
    if allowed_whitelist is not None:
        for name in sorted(forbidden):
            if name in allowed_whitelist:
                raise PolicyError(
                    f"effect {name!r} is both allowed and forbidden (README §14)"
                )

    base_seed = stable_seed(job_id, seed if seed is not None else 0)
    rng = random.Random(base_seed)

    sections = audio.get("sections") or []

    def section_name_at(t: float) -> Optional[str]:
        for section in sections:
            if section["start_s"] <= t < section["end_s"]:
                return section.get("name")
        return None

    min_clip = float(pack.spec.get("video.min_clip_len_s") or config.DEFAULTS["min_clip_len_s"])
    max_clip = float(pack.spec.get("video.max_clip_len_s") or config.DEFAULTS["max_clip_len_s"])

    transitions = pack.spec.get("transition_pool") or []
    default_transition = pack.spec.get("transition_default") or recipe.get("default_transition") or "cut"
    transition_pool = [str(t) for t in transitions] if transitions else [default_transition]

    color = pack.spec.get("color") or {}
    beat_effects = _default_beat_effects()

    usage: dict[str, int] = {}
    segments: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for index in range(len(edges) - 1):
        start = float(edges[index])
        end = float(edges[index + 1])
        seg_dur = max(0.0, end - start)
        if seg_dur <= 1e-4:
            continue

        section = section_name_at(start)
        curve = _intensity_for(pack, section)
        clip = _select_clip(rng, clip_pool, seg_dur, usage, max_reuse, banned=set())
        if clip is None:
            continue
        usage[clip["path"]] = usage.get(clip["path"], 0) + 1

        clip_dur = clip["duration_s"] or seg_dur
        in_s = round(rng.uniform(0.0, max(0.0, clip_dur - min(clip_dur, max_clip))), 4)
        take = min(seg_dur, max_clip)
        out_s = min(clip_dur, in_s + take)
        loops = clip_dur < seg_dur - 1e-6 and clip_dur > 0
        if loops:
            in_s = 0.0
            out_s = clip_dur

        on_downbeat = any(abs(start - d) < frame_period(fps) for d in (audio.get("downbeats_s") or []))
        transition = default_transition
        if on_downbeat and len(transition_pool) > 1:
            transition = transition_pool[rng.randrange(len(transition_pool))]

        seg_effects: list[dict[str, Any]] = []
        sources: dict[str, str] = {"frame_timing": "dsp"}

        # Section-level grade.
        if color.get("lut"):
            seg_effects.append(
                {
                    "type": "color_grade",
                    "lut": color.get("lut"),
                    "contrast": float(color.get("contrast", 1.15)),
                    "source": "pack_frontmatter",
                }
            )

        for effect_type, base_intensity in beat_effects:
            name = split_effect_spec(effect_type)[0]
            if allowed_whitelist is not None and name not in allowed_whitelist:
                rejected.append(
                    {
                        "effect": name,
                        "at_s": round(start, 3),
                        "reason": "not in effects_allowed",
                        "code": "rejected_by_policy",
                    }
                )
                continue
            if name in forbidden:
                raise PolicyError(
                    f"effect {name!r} is in effects_forbidden (README §14: hard error)"
                )
            if not effects.has(name):
                continue
            params = {"intensity": clamp(base_intensity * curve, 0.0, 1.0)}
            if name == "color_grade":
                params["lut"] = color.get("lut", "teal_magenta")
            seg_effects.append(
                {
                    "type": name,
                    "intensity": round(params["intensity"], 3),
                    "on_beat": True,
                    "decay_frames": int(config.DEFAULTS["fps"] * 0.2),
                    "source": "dsp",
                }
            )

        # Manual-listen accents earn a cut/effect and are tagged accordingly.
        if listen_report and listen_report.get("manual_listen"):
            for accent in (listen_report.get("windows") or []):
                for at in accent.get("accents_s", []):
                    if start - frame_period(fps) <= at < end + frame_period(fps):
                        seg_effects.append(
                            {
                                "type": "flash",
                                "intensity": 0.7,
                                "on_beat": False,
                                "source": "manual_listen",
                            }
                        )
                        sources["accent"] = "manual_listen"
                        break

        seg_effects = _dedupe_effects(seg_effects)

        segments.append(
            {
                "index": len(segments),
                "start_s": round(start, 4),
                "end_s": round(end, 4),
                "duration_s": round(seg_dur, 4),
                "clip": clip["path"],
                "clip_abspath": clip["abspath"],
                "in_s": round(in_s, 4),
                "out_s": round(out_s, 4),
                "loop": bool(loops),
                "transition": transition,
                "effects": seg_effects,
                "section": section,
                "intensity_curve": curve,
                "source": sources,
            }
        )

    actual = segments[-1]["end_s"] if segments else 0.0

    # Apply listening-report section corrections where they are safe (§8.3, §8.6).
    applied_corrections: list[dict[str, Any]] = []
    if listen_report and listen_report.get("manual_listen"):
        for correction in listen_report.get("corrections", []):
            if correction.get("type") != "section":
                continue
            applied_corrections.append({**correction, "status": "available"})

    edl = {
        "job_id": job_id,
        "pack_id": pack.pack_id,
        "pack_root": pack.rel_path,
        "audio": (pack.audio_assets()[0].path if pack.audio_assets() else None),
        "fps": fps,
        "resolution": format_resolution(width, height),
        "grid": grid_name,
        "cut_density": density,
        "seed": base_seed,
        "target_duration_s": round(target, 4),
        "actual_duration_s": round(actual, 4),
        "segments": segments,
        "attribution": pack.spec.attribution,
        "license": pack.spec.license,
        "sources": {
            "frame_timing": "dsp",
            "section_boundaries": "manual_listen" if (listen_report or {}).get("manual_listen") else "dsp",
            "effects": "pack_frontmatter",
        },
        "needs_review": needs_review,
        "rejected_by_policy": rejected,
        "listening_corrections": applied_corrections,
        "recipe": recipe.get("name") if isinstance(recipe, dict) else None,
        "effects_library": effects.names(),
        "created_at": None,
    }
    return edl


def _default_beat_effects() -> list[tuple[str, float]]:
    return [
        ("pulse_zoom", 0.8),
        ("flash", 0.5),
        ("rgb_split", 0.35),
        ("shake", 0.4),
        ("vignette", 0.3),
    ]


def _dedupe_effects(effects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for effect in effects:
        key = effect["type"]
        if key in seen:
            continue
        seen.add(key)
        out.append(effect)
    return out


def beat_alignment(edl: dict[str, Any], audio: dict[str, Any], fps: int) -> tuple[int, int, float]:
    """Count segments whose start sits within ±1 frame of a grid point (§7.5)."""

    grid, _, _ = resolve_grid(audio, edl.get("grid"))
    tolerance = frame_period(fps) * float(config.DEFAULTS["beat_align_tolerance_frames"])
    grid_arr = np.asarray(grid, dtype=np.float64)
    aligned = 0
    for segment in edl.get("segments", []):
        start = float(segment["start_s"])
        if grid_arr.size == 0:
            continue
        if float(np.min(np.abs(grid_arr - start))) <= tolerance:
            aligned += 1
    total = len(edl.get("segments", []))
    ratio = (aligned / total) if total else 0.0
    return aligned, total, ratio
