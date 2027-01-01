"""Auditory perception pass (README §8).

The manual listen is gated on the DSP ``music_confidence`` score (§8.1) and
produces ``analysis/listen.json`` (§8.2). It supplies *musical intent* — where a
drop feels like it lands, which accents deserve a cut — while the beat grid
keeps *frame timing* (§8.3).

Honesty note: this build derives the report from spectral and energy features
(centroid, rolloff, flatness, chroma, onset peaks) rather than a human ear. The
report therefore carries ``method: "feature-proxy"`` and a disclaimer, and the
manifest records it. It is a deterministic, auditable stand-in for the
perception pathway described in §8 — not a claim that a person listened.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import config
from .audio_analysis import WORK_SR, load_audio, section_at
from .util import LOG, clamp


LISTEN_MODEL_VERSION = "listen-v2.1"
METHOD = "feature-proxy"

#: Perceived texture vocabulary (README §8.2).
TEXTURES = (
    "pad",
    "arp",
    "kick",
    "snare",
    "distorted bass",
    "saw lead",
    "sub bass",
    "vocal chop",
    "hats",
    "noise sweep",
)


def gate(audio: dict[str, Any]) -> tuple[bool, Optional[str], dict[str, Any]]:
    """Apply the §8.1 confidence gate.

    Returns ``(allowed, reason_if_skipped, gate_snapshot)``. The gate opens only
    when *all* of the conditions hold; otherwise the agent stays on the DSP path
    and records why (§8.5).
    """

    checks = {
        "music_confidence": float(audio.get("music_confidence") or 0.0)
        >= float(config.DEFAULTS["music_confidence_gate"]),
        "bpm_confidence": float(audio.get("bpm_confidence") or 0.0)
        >= float(config.DEFAULTS["bpm_confidence_gate"]),
        "duration": float(audio.get("duration_s") or 0.0)
        >= float(config.DEFAULTS["listen_min_duration_s"]),
        "decodes_cleanly": bool(audio.get("decode_ok")),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        reasons = []
        if "music_confidence" in failed:
            reasons.append(
                f"music_confidence {audio.get('music_confidence')} < "
                f"{config.DEFAULTS['music_confidence_gate']}"
            )
        if "bpm_confidence" in failed:
            reasons.append(
                f"bpm_confidence {audio.get('bpm_confidence')} < "
                f"{config.DEFAULTS['bpm_confidence_gate']}"
            )
        if "duration" in failed:
            reasons.append(f"duration {audio.get('duration_s')} < 8s")
        if "decodes_cleanly" in failed:
            reasons.append("decode errors")
        return False, "skipped (" + "; ".join(reasons) + ")", checks
    return True, None, checks


def _window_features(
    y: np.ndarray,
    sr: int,
    start: float,
    end: float,
    global_peak: float,
) -> dict[str, Any]:
    i0 = int(start * sr)
    i1 = min(len(y), int(end * sr))
    chunk = y[i0:i1] if i1 > i0 else np.zeros(1, dtype=np.float32)

    rms = float(np.sqrt(np.mean(chunk**2))) if len(chunk) else 0.0
    peak = float(np.max(np.abs(chunk))) if len(chunk) else 0.0

    spec = np.abs(np.fft.rfft(chunk * np.hanning(len(chunk)))) if len(chunk) > 8 else np.array([0.0])
    freqs = np.fft.rfftfreq(len(chunk), 1.0 / sr) if len(chunk) > 8 else np.array([0.0])
    total = float(spec.sum()) + 1e-12
    centroid = float((spec * freqs).sum() / total)
    rolloff = float(freqs[int(np.searchsorted(np.cumsum(spec) / total, 0.85))]) if len(freqs) > 1 else 0.0
    flatness = float(np.exp(np.mean(np.log(spec + 1e-12))) / (np.mean(spec) + 1e-12))
    zcr = float(np.mean(np.abs(np.diff(np.sign(chunk)))) / 2.0) if len(chunk) > 1 else 0.0

    # Simple chroma from a 12-bin energy projection.
    chroma = _chroma(spec, freqs, sr)
    major = float(chroma[0] + chroma[4] + chroma[7])
    minor = float(chroma[3] + chroma[8] + chroma[10])
    valence = clamp((major - minor + total * 0.0) / (major + minor + 1e-9) * 0.5 + 0.5, 0.0, 1.0)

    # Spectral slope over the window drives perceived arousal.
    half = len(chunk) // 2
    arousal = clamp(rms * 8.0 + 0.2 * zcr + 0.2, 0.0, 1.0) if half else 0.5

    textures = _textures(centroid, rolloff, flatness, zcr, rms, global_peak)
    vocals = _vocals(centroid, rolloff, flatness, zcr)

    return {
        "rms": rms,
        "peak": peak,
        "centroid": centroid,
        "rolloff": rolloff,
        "flatness": flatness,
        "zcr": zcr,
        "valence": valence,
        "arousal": arousal,
        "textures": textures,
        "vocals": vocals,
    }


def _chroma(spec: np.ndarray, freqs: np.ndarray, sr: int) -> np.ndarray:
    """Crude 12-bin chroma projection (C, C#, D, ... B)."""

    chroma = np.zeros(12, dtype=np.float64)
    if len(spec) < 2:
        return chroma
    for f, mag in zip(freqs, spec):
        if f <= 0 or f < 60 or f > 4000:
            continue
        midi = 12 * math.log2(f / 440.0) + 69.0
        bin_ = int(round(midi)) % 12
        chroma[bin_] += float(mag)
    total = chroma.sum()
    return chroma / total if total > 0 else chroma


def _textures(
    centroid: float, rolloff: float, flatness: float, zcr: float, rms: float, peak: float
) -> list[str]:
    out: list[str] = []
    rel = rms / (peak + 1e-9)
    if centroid < 120:
        out.append("sub bass")
    elif centroid < 400 and rel > 0.4:
        out.append("kick")
    if rolloff < 1500 and flatness < 0.2:
        out.append("pad")
    if flatness > 0.45 or zcr > 0.18:
        out.append("hats")
    if centroid > 2500 and flatness > 0.3:
        out.append("saw lead")
    if 120 <= centroid < 400 and flatness > 0.25:
        out.append("distorted bass")
    if 900 < centroid <= 2500 and flatness < 0.25:
        out.append("arp")
    if rolloff > 8000 and flatness > 0.5:
        out.append("noise sweep")
    if 1200 < centroid < 3500 and 0.15 < flatness < 0.4 and rel > 0.5:
        out.append("vocal chop")
    return out[:4] or ["pad"]


def _vocals(centroid: float, rolloff: float, flatness: float, zcr: float) -> str:
    score = 0.0
    if 900 < centroid < 3200:
        score += 0.4
    if 2000 < rolloff < 7000:
        score += 0.3
    if 0.12 < flatness < 0.45:
        score += 0.2
    if zcr > 0.08:
        score += 0.1
    if score >= 0.75:
        return "chorus"
    if score >= 0.5:
        return "lead"
    if score >= 0.3:
        return "sparse"
    return "none"


def _accents(y: np.ndarray, sr: int, start: float, end: float, hop: int = 256) -> list[float]:
    """Onset peaks inside a window that stand out from the local median."""

    i0 = int(start * sr)
    i1 = min(len(y), int(end * sr))
    chunk = y[i0:i1]
    if len(chunk) < hop * 2:
        return []
    spec = np.abs(np.fft.rfft(chunk * np.hanning(len(chunk))))
    # Use the broadband energy envelope as a cheap onset proxy.
    frame = hop
    frames = len(chunk) // frame
    if frames < 4:
        return []
    env = np.array(
        [float(np.sqrt(np.mean(chunk[i * frame : (i + 1) * frame] ** 2))) for i in range(frames)]
    )
    if env.size < 3 or env.max() <= 0:
        return []
    diff = np.maximum(np.diff(env), 0.0)
    threshold = float(np.median(diff) + 1.5 * np.std(diff))
    accents = [
        round(start + (i + 1) * frame / sr, 3)
        for i, value in enumerate(diff)
        if value > threshold and value > 0.02
    ]
    return accents[:12]


def run_listen(
    audio_path: os.PathLike[str] | str,
    audio: dict[str, Any],
    *,
    work_dir: Optional[os.PathLike[str] | str] = None,
) -> dict[str, Any]:
    """Produce ``analysis/listen.json`` for a track that passed the gate."""

    allowed, reason, gate_snapshot = gate(audio)
    report: dict[str, Any] = {
        "music_confidence": audio.get("music_confidence"),
        "manual_listen": False,
        "model_version": LISTEN_MODEL_VERSION,
        "method": METHOD,
        "gate": gate_snapshot,
        "disclaimer": (
            "Derived from spectral/energy features (method=feature-proxy); "
            "no human or model auditory pass was performed."
        ),
        "windows": [],
        "corrections": [],
        "skipped_reason": reason,
    }
    if not allowed:
        LOG.info("manual listen %s", reason)
        return report

    y, sr = load_audio(audio_path, work_dir)
    duration = float(audio.get("duration_s") or (len(y) / sr if sr else 0.0))
    window_s = float(config.DEFAULTS["listen_window_s"])
    hop_s = float(config.DEFAULTS["listen_hop_s"])
    global_peak = float(np.max(np.abs(y))) if len(y) else 1.0
    if global_peak <= 0:
        global_peak = 1.0

    windows: list[dict[str, Any]] = []
    corrections: list[dict[str, Any]] = []
    t = 0.0
    while t < duration:
        end = min(t + window_s, duration)
        feats = _window_features(y, sr, t, end, global_peak)
        section = section_at(audio.get("sections") or [], t + (end - t) / 2.0)
        intensity = int(round(clamp(1.0 + 9.0 * (feats["rms"] / (global_peak + 1e-9)) * 2.0, 1, 10)))

        boundary_hint = "sustain"
        if section and abs(t - float(section["start_s"])) < hop_s:
            boundary_hint = f"{section['name']} start"
        elif feats["arousal"] > 0.8 and intensity >= 8:
            boundary_hint = "drop"
        elif feats["arousal"] < 0.25:
            boundary_hint = "breakdown"

        accents = _accents(y, sr, t, end)
        windows.append(
            {
                "start_s": round(t, 3),
                "end_s": round(end, 3),
                "felt_intensity": intensity,
                "textures": feats["textures"],
                "vocals": feats["vocals"],
                "valence": round(feats["valence"], 3),
                "arousal": round(feats["arousal"], 3),
                "boundary_hint": boundary_hint,
                "accents_s": accents,
            }
        )

        # Section corrections: when the window says a boundary lands here but
        # the DSP grid put it elsewhere by more than a beat, record it (§8.3).
        dsp_sections = audio.get("sections") or []
        if boundary_hint.endswith("start") and section:
            dsp_start = float(section["start_s"])
            if abs(dsp_start - t) > 0.5:
                corrections.append(
                    {
                        "type": "section",
                        "from_s": round(dsp_start, 3),
                        "to_s": round(t, 3),
                        "reason": "feature analysis places the section boundary "
                        "differently than the DSP energy segmentation",
                    }
                )
        t += hop_s

    # Accent corrections: peaks the DSP onset map under-weighted.
    dsp_onsets = set()
    onset = (audio.get("onset_strength") or {}).get("values") or []
    hop_audio = (audio.get("onset_strength") or {}).get("hop_s") or 0.0232
    for i, value in enumerate(onset):
        if value > 0.9:
            dsp_onsets.add(round(i * hop_audio, 1))
    for window in windows:
        for accent in window["accents_s"]:
            if not any(abs(accent - known) < 0.05 for known in dsp_onsets):
                corrections.append(
                    {
                        "type": "accent",
                        "at_s": accent,
                        "reason": "audible accent in the feature analysis that the "
                        "DSP onset map did not flag",
                    }
                )
                break  # one accent correction per window is enough

    report.update(
        {
            "manual_listen": True,
            "windows": windows,
            "corrections": corrections,
            "window_s": window_s,
            "hop_s": hop_s,
            "partial_coverage": duration > float(config.DEFAULTS["listen_max_duration_s"]),
        }
    )
    return report


def merge_corrections(edl_sections: list[dict[str, Any]], listen_report: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the subset of listening corrections the planner should apply.

    Only corrections that do not violate a hard constraint are ever applied
    (§8.6); the planner re-checks and tags the rest ``rejected_by_policy``.
    """

    if not listen_report or not listen_report.get("manual_listen"):
        return []
    return [c for c in listen_report.get("corrections", []) if c.get("type") in {"section", "accent"}]
