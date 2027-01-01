"""Auditory perception pass (README §8)."""

from __future__ import annotations

from pathlib import Path

import pytest

from beatforge.audio_analysis import analyze_audio
from beatforge.listen import LISTEN_MODEL_VERSION, gate, run_listen


@pytest.fixture(scope="module")
def audio(fixture_repo: Path) -> dict:
    return analyze_audio(fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3")


def test_gate_opens_for_the_fixture(audio):
    allowed, reason, checks = gate(audio)
    assert allowed, reason
    assert checks == {
        "music_confidence": True,
        "bpm_confidence": True,
        "duration": True,
        "decodes_cleanly": True,
    }


def test_gate_closes_for_short_audio(audio):
    short = dict(audio)
    short["duration_s"] = 4.0
    allowed, reason, checks = gate(short)
    assert not allowed
    assert "duration" in reason


def test_listening_report_shape(fixture_repo: Path, audio):
    report = run_listen(fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3", audio)
    assert report["manual_listen"] is True
    assert report["model_version"] == LISTEN_MODEL_VERSION
    assert report["method"] == "feature-proxy"
    assert "disclaimer" in report
    assert report["windows"]
    window = report["windows"][0]
    for key in (
        "start_s",
        "end_s",
        "felt_intensity",
        "textures",
        "vocals",
        "valence",
        "arousal",
        "boundary_hint",
        "accents_s",
    ):
        assert key in window
    assert 1 <= window["felt_intensity"] <= 10


def test_windows_cover_the_track(fixture_repo: Path, audio):
    report = run_listen(fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3", audio)
    windows = report["windows"]
    assert windows[0]["start_s"] == 0.0
    assert windows[-1]["end_s"] >= audio["duration_s"] - report["hop_s"] - 0.01


def test_skipped_report_is_honest(audio):
    quiet = dict(audio)
    quiet["music_confidence"] = 0.2
    quiet["bpm_confidence"] = 0.2
    report = run_listen("whatever.mp3", quiet)
    assert report["manual_listen"] is False
    assert "music_confidence" in report["skipped_reason"]
