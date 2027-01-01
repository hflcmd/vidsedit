"""Effects library (README §10)."""

from __future__ import annotations

import json

import pytest

from beatforge.effects import BUILTIN_EFFECTS, EffectLibrary, split_effect_spec


def test_builtin_effects_present():
    for name in (
        "pulse_zoom",
        "flash",
        "shake",
        "rgb_split",
        "glitch",
        "whip_pan",
        "color_grade",
        "particles",
        "vignette",
        "text_overlay",
    ):
        assert name in BUILTIN_EFFECTS
        assert "filter" in BUILTIN_EFFECTS[name]


def test_split_effect_spec():
    assert split_effect_spec("color_grade:teal_magenta") == ("color_grade", {"value": "teal_magenta"})
    assert split_effect_spec("cut") == ("cut", {})
    assert split_effect_spec("x:a=1,b=2") == ("x", {"a": "1", "b": "2"})


def test_normalize_clamps_params():
    lib = EffectLibrary(".", [])
    values = lib.normalize("pulse_zoom", {"intensity": 5.0, "decay_frames": 999})
    assert values["intensity"] == 1.0
    assert values["decay_frames"] == 12


def test_render_substitutes_context():
    lib = EffectLibrary(".", [])
    out = lib.render("rgb_split", {"intensity": 0.5}, {"fps": 30, "width": 1080, "height": 1920})
    assert out.startswith("chromashift=")
    assert "{intensity}" not in out


def test_discovered_effect_overrides_builtin(tmp_path):
    (tmp_path / "custom.effect.json").write_text(
        json.dumps(
            {
                "name": "pulse_zoom",
                "description": "custom",
                "params": {"intensity": {"min": 0, "max": 1, "default": 0.1, "type": "float"}},
                "filter": "scale=iw*2:ih*2,crop=iw:ih",
            }
        ),
        encoding="utf-8",
    )
    lib = EffectLibrary(tmp_path, ["custom.effect.json"])
    assert lib.source("pulse_zoom") == "custom.effect.json"
    assert lib.normalize("pulse_zoom", {})["intensity"] == 0.1
    assert lib.render("pulse_zoom", {}, {"fps": 30}).startswith("scale=iw*2")


def test_shake_keeps_frame_geometry():
    lib = EffectLibrary(".", [])
    out = lib.render("shake", {"intensity": 0.5}, {"width": 1080, "height": 1920, "fps": 30})
    assert "scale=1080:1920" in out


def test_unknown_effect_raises():
    lib = EffectLibrary(".", [])
    with pytest.raises(KeyError):
        lib.render("nope", {}, {})
