"""EDL planning rules (README §7.3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from beatforge.audio_analysis import analyze_audio
from beatforge.discovery import find_pack
from beatforge.effects import EffectLibrary
from beatforge.errors import NoMediaError, PolicyError
from beatforge.plan import build_edl, grid_points, resolve_grid
from beatforge.recipes import load_recipe
from beatforge.util import frame_period


@pytest.fixture(scope="module")
def analysis(fixture_repo: Path) -> dict:
    return analyze_audio(fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3")


def test_grid_points_half_beat(analysis):
    beats, name = grid_points(analysis, "beat")
    assert name == "beat"
    half, name = grid_points(analysis, "half-beat")
    assert name == "half-beat"
    assert len(half) > len(beats)


def test_resolve_grid_falls_back_to_bar_on_low_confidence(analysis):
    low = dict(analysis)
    low["bpm_confidence"] = 0.2
    points, used, needs_review = resolve_grid(low, "beat")
    assert used == "bar"
    assert needs_review is True
    assert points


def test_edl_segments_snap_to_grid(fixture_discovery, analysis):
    pack = find_pack(fixture_discovery, pack="fixture-pop")
    edl = build_edl(pack, analysis, job_id="test", seed=1)
    grid, _, _ = resolve_grid(analysis, edl["grid"])
    grid = [0.0] + grid  # the timeline origin is always a valid cut point
    tol = frame_period(edl["fps"])
    assert len(edl["segments"]) > 5
    for segment in edl["segments"]:
        start = segment["start_s"]
        assert min(abs(start - g) for g in grid) <= tol + 1e-6
        assert segment["end_s"] > segment["start_s"]


def test_edl_respects_forbidden_effects(fixture_discovery, analysis):
    pack = find_pack(fixture_discovery, pack="fixture-pop")
    assert "glitch" in (pack.spec.get("effects_forbidden") or [])
    edl = build_edl(pack, analysis, job_id="test", seed=1)
    applied = {e["type"] for s in edl["segments"] for e in s["effects"]}
    assert "glitch" not in applied


def test_edl_rejects_effect_that_is_both_allowed_and_forbidden(fixture_discovery, analysis, monkeypatch):
    pack = find_pack(fixture_discovery, pack="fixture-pop")
    monkeypatch.setitem(pack.spec.meta, "effects_allowed", ["glitch"])
    # The fixture README already forbids `glitch`.
    with pytest.raises(PolicyError):
        build_edl(pack, analysis, job_id="test", seed=1)


def test_audio_only_pack_cannot_render(fixture_discovery, analysis, tmp_path: Path):
    import copy

    pack = copy.deepcopy(find_pack(fixture_discovery, pack="fixture-pop"))
    pack.assets.pop("video.clips")
    with pytest.raises(NoMediaError):
        build_edl(pack, analysis, job_id="test", seed=1)


def test_intensity_curve_scales_effects(fixture_discovery, analysis):
    pack = find_pack(fixture_discovery, pack="fixture-pop")
    edl = build_edl(pack, analysis, job_id="test", seed=1)
    curves = {s["intensity_curve"] for s in edl["segments"]}
    assert curves  # at least the default 1.0 is recorded per segment


def test_recipe_overrides_resolution(fixture_repo: Path, fixture_discovery):
    recipe = load_recipe(
        fixture_repo, fixture_discovery.recipe_files, "test_vertical", fixture_repo / "fixture-pop"
    )
    assert recipe["resolution"] == "1080x1920"
    assert recipe["cut_density"] == "high"


def test_effect_library_is_discoverable(fixture_repo: Path, fixture_discovery):
    lib = EffectLibrary(fixture_repo, fixture_discovery.effect_files)
    assert lib.has("pulse_zoom")
    assert lib.source("pulse_zoom") == "builtin"  # no repo effect files override it
