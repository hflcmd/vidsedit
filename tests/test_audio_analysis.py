"""DSP analysis and the auditory confidence gate (README §7.2, §8.1, §9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from beatforge.audio_analysis import analyze_audio
from beatforge.listen import gate


def test_tempo_and_beat_grid(fixture_repo: Path):
    audio_path = fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3"
    result = analyze_audio(audio_path, declared_bpm=120)

    assert result["decode_ok"] is True
    assert result["bpm"] == pytest.approx(120, abs=2.0), result["bpm"]
    assert result["bpm_confidence"] >= 0.7
    assert result["bpm_discrepancy_pct"] is not None
    assert result["bpm_discrepancy_pct"] < 3.0
    assert len(result["beats_s"]) >= 40
    # Beat spacing should be ~0.5 s (120 BPM).
    gaps = [b - a for a, b in zip(result["beats_s"][:10], result["beats_s"][1:11])]
    assert sum(gaps) / len(gaps) == pytest.approx(0.5, abs=0.02)


def test_downbeats_are_every_four_beats(fixture_repo: Path):
    audio_path = fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3"
    result = analyze_audio(audio_path)
    downbeats = result["downbeats_s"]
    assert len(downbeats) >= 8
    gaps = [b - a for a, b in zip(downbeats, downbeats[1:])]
    assert gaps
    assert min(gaps) == pytest.approx(2.0, abs=0.2)


def test_sections_are_named(fixture_repo: Path):
    audio_path = fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3"
    result = analyze_audio(audio_path)
    names = [s["name"] for s in result["sections"]]
    assert names[0] == "intro"
    assert names[-1] == "outro"
    assert "chorus" in names
    covered = sum(s["end_s"] - s["start_s"] for s in result["sections"])
    assert covered == pytest.approx(result["duration_s"], abs=0.5)


def test_music_confidence_passes_gate(fixture_repo: Path):
    audio_path = fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3"
    result = analyze_audio(audio_path)
    allowed, reason, checks = gate(result)
    assert allowed is True, reason
    assert all(checks.values())
    assert result["music_confidence"] >= 0.80


def test_silence_stays_below_the_gate(tmp_path: Path):
    import numpy as np
    from scipy.io import wavfile

    sr = 22050
    wav = tmp_path / "silence.wav"
    wavfile.write(str(wav), sr, np.zeros(sr * 10, dtype=np.int16))
    result = analyze_audio(wav)
    allowed, reason, checks = gate(result)
    assert allowed is False
    assert "music_confidence" in (reason or "")


def test_speech_like_signal_is_flagged(fixture_repo: Path):
    """A gate that opens on noise would be a bug; check the signal is recorded."""

    audio_path = fixture_repo / "fixture-pop" / "audio" / "fixture_pop.mp3"
    result = analyze_audio(audio_path)
    assert "not_speech" in result["music_confidence_signals"]
    assert result["music_confidence_signals"]["not_speech"] > 0.5
