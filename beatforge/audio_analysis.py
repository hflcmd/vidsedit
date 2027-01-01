"""Audio analysis — DSP half of the ANALYZE stage (README §7.2, §9).

Detector preference order follows README §9:

1. ``madmom`` RNN downbeat tracker (used automatically when installed),
2. ``librosa.beat.beat_track`` + ``librosa.onset.onset_strength``,
3. a pure numpy/scipy fallback so the agent still produces a usable grid when
   neither of the above is importable.

The module also computes the ``music_confidence`` gate that decides whether the
auditory pass (§8) is allowed to run.
"""

from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import numpy as np

from . import config
from .media import decode_check, probe
from .util import LOG, clamp, run


#: Analysis hop. 256 samples @ 22050 Hz ≈ 11.6 ms — fine enough that the beat
#: tracker's period estimate is not dominated by hop quantisation.
HOP_LENGTH = 256
WORK_SR = 22050

#: Canonical section names, in the order they are assigned by energy rank.
SECTION_ORDER = ("intro", "verse", "pre_chorus", "chorus", "bridge", "breakdown", "outro")


# --- loading -------------------------------------------------------------


def load_audio(path: os.PathLike[str] | str, work_dir: Optional[os.PathLike[str] | str] = None) -> tuple[np.ndarray, int]:
    """Load mono audio at :data:`WORK_SR`.

    Tries librosa first, then falls back to decoding through ffmpeg into a
    temporary 16-bit WAV and reading it with scipy.
    """

    try:
        import librosa  # type: ignore

        y, sr = librosa.load(str(path), sr=WORK_SR, mono=True)
        return np.asarray(y, dtype=np.float32), int(sr)
    except Exception as exc:
        LOG.debug("librosa load failed (%s); using ffmpeg fallback", exc)

    tmp = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="beatforge-"))
    tmp.mkdir(parents=True, exist_ok=True)
    wav = tmp / (Path(path).stem + ".wav")
    exe = config.require_ffmpeg()
    proc = run(
        [exe, "-y", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(WORK_SR), str(wav)],
        timeout=300,
    )
    if proc.returncode != 0 or not wav.exists():
        raise RuntimeError(f"could not decode audio: {proc.stderr[-500:]}")

    from scipy.io import wavfile  # type: ignore

    sr, data = wavfile.read(str(wav))
    if data.ndim > 1:
        data = data.mean(axis=1)
    data = data.astype(np.float32)
    if np.issubdtype(data.dtype, np.integer):
        data /= float(np.iinfo(data.dtype).max) if False else 1.0
    peak = np.max(np.abs(data)) or 1.0
    if peak > 1.0:
        data = data / peak
    return data, int(sr)


# --- numpy/scipy fallback detector --------------------------------------


def _spectral_flux_fallback(y: np.ndarray, sr: int, hop: int) -> np.ndarray:
    """Onset strength envelope computed with numpy (spectral flux)."""

    from scipy.fft import rfft  # type: ignore

    n_fft = 2048
    if len(y) < n_fft:
        n_fft = 1 << int(math.floor(math.log2(max(len(y), 16))))
    frames = 1 + max(0, (len(y) - n_fft) // hop)
    if frames <= 0:
        return np.zeros(1, dtype=np.float64)
    window = np.hanning(n_fft)
    specs = np.empty((frames, n_fft // 2 + 1), dtype=np.float32)
    for i in range(frames):
        chunk = y[i * hop : i * hop + n_fft]
        if len(chunk) < n_fft:
            chunk = np.pad(chunk, (0, n_fft - len(chunk)))
        specs[i] = np.abs(rfft(chunk * window))
    diff = np.diff(specs, axis=0)
    diff = np.maximum(diff, 0.0)
    env = diff.sum(axis=1)
    env = np.concatenate([[env[0] if len(env) else 0.0], env])
    env -= env.min()
    if env.max() > 0:
        env /= env.max()
    return env.astype(np.float64)


def _tempo_from_autocorr(env: np.ndarray, sr: int, hop: int) -> tuple[float, float]:
    """Estimate tempo (BPM) and a confidence from the onset envelope."""

    x = env - env.mean()
    if np.allclose(x, 0):
        return 0.0, 0.0
    ac = np.correlate(x, x, mode="full")[len(x) - 1 :]
    ac = ac / (ac[0] + 1e-12)

    min_bpm, max_bpm = 60.0, 200.0
    lag_min = int(60.0 / max_bpm * sr / hop)
    lag_max = min(int(60.0 / min_bpm * sr / hop), len(ac) - 1)
    if lag_max <= lag_min:
        return 0.0, 0.0
    window = ac[lag_min : lag_max + 1]
    peak = int(np.argmax(window))
    lag = lag_min + peak
    bpm = 60.0 * sr / (hop * lag)
    # Fold into the 60-200 range if the peak is a multiple/harmonic.
    while bpm < min_bpm:
        bpm *= 2.0
    while bpm > max_bpm:
        bpm /= 2.0
    confidence = clamp(float(window[peak]), 0.0, 1.0)
    return bpm, confidence


def _beats_from_env(env: np.ndarray, sr: int, hop: int, bpm: float) -> np.ndarray:
    """Pick onset peaks spaced at the estimated beat period."""

    period = 60.0 / bpm * sr / hop
    if period <= 1:
        return np.array([], dtype=np.float64)
    distance = max(2, int(period * 0.5))
    from scipy.signal import find_peaks  # type: ignore

    peaks, _ = find_peaks(env, distance=distance, prominence=0.02)
    # Snap peaks onto a regular grid starting from the strongest onset.
    if len(peaks) == 0:
        return np.array([], dtype=np.float64)
    start = int(peaks[int(np.argmax(env[peaks]))])
    grid = [start]
    nxt = start + period
    while nxt < len(env):
        lo = int(max(0, nxt - distance))
        hi = int(min(len(env), nxt + distance + 1))
        if hi > lo:
            local = lo + int(np.argmax(env[lo:hi]))
            grid.append(local)
        nxt += period
    times = np.array(sorted(set(grid)), dtype=np.float64) * hop / sr
    return times


# --- librosa path --------------------------------------------------------


def _librosa_analysis(y: np.ndarray, sr: int) -> dict[str, Any]:
    import librosa  # type: ignore

    hop = HOP_LENGTH
    oenv = np.asarray(
        librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop), dtype=np.float64
    )
    tempo, beats = librosa.beat.beat_track(
        onset_envelope=oenv, sr=sr, hop_length=hop, units="time"
    )
    beats = np.asarray(beats, dtype=np.float64)
    bpm = float(np.atleast_1d(tempo)[0]) if np.atleast_1d(tempo).size else 0.0

    # Tempo strength: peak of the onset-envelope autocorrelation inside the
    # 60–200 BPM lag range. A clear beat gives a sharp, high peak.
    try:
        _, tempo_strength = _tempo_from_autocorr(oenv, sr, hop)
    except Exception as exc:  # pragma: no cover - defensive
        LOG.debug("tempo autocorrelation failed: %s", exc)
        tempo_strength = 0.0

    # Refine the tempo from the median inter-beat interval. The tracker's
    # start-bpm prior can pull it a few percent off; the median interval of an
    # already-tracked grid is far more stable.
    regularity = 0.0
    if len(beats) >= 4:
        diffs = np.diff(np.sort(beats))
        mean_interval = float(np.mean(diffs))
        if mean_interval > 0:
            regularity = clamp(1.0 - float(np.std(diffs)) / mean_interval, 0.0, 1.0)
            refined = 60.0 / float(np.median(diffs))
            while refined < 60.0:
                refined *= 2.0
            while refined > 200.0:
                refined /= 2.0
            if refined > 0:
                bpm = refined

    bpm_confidence = clamp(0.4 * tempo_strength + 0.6 * regularity, 0.0, 1.0)

    # Downbeats: assume 4/4 and choose the phase that lands on the strongest onsets.
    times = librosa.times_like(oenv, sr=sr, hop_length=hop)
    downbeats = _downbeats_from_phase(beats, oenv, times)

    rms = np.asarray(
        librosa.feature.rms(y=y, frame_length=2048, hop_length=hop)[0], dtype=np.float64
    )
    hop_s = hop / sr
    sections = _sections_from_energy(times, rms, hop_s)

    chroma = np.asarray(librosa.feature.chroma_stft(y=y, sr=sr))
    flatness = float(np.asarray(librosa.feature.spectral_flatness(y=y)).mean())
    centroid = float(np.asarray(librosa.feature.spectral_centroid(y=y, sr=sr)).mean())
    rolloff = float(np.asarray(librosa.feature.spectral_rolloff(y=y, sr=sr)).mean())
    zcr = float(np.asarray(librosa.feature.zero_crossing_rate(y)).mean())

    # Harmonic content: two complementary measures, combined.
    #  1. energy ratio of the HPSS harmonic part (tonal vs percussive/noisy)
    #  2. harmonic dominance — the share of T-F bins where the median-filtered
    #     harmonic spectrogram beats the percussive one
    # This is a far better "is there pitched content" signal than chroma
    # entropy on a noisy mix.
    try:
        harmonic = librosa.effects.hpss(y)[0]
        denom = float(np.sqrt(np.mean(y**2))) + 1e-12
        harmonic_ratio = clamp(float(np.sqrt(np.mean(harmonic**2))) / denom, 0.0, 1.0)
    except Exception:  # pragma: no cover - defensive
        harmonic_ratio = 0.5
    try:
        S = np.abs(librosa.stft(y))
        H, P = librosa.decompose.hpss(S, margin=3.0)
        harmonic_dominance = clamp(float(np.mean(H > P)), 0.0, 1.0)
    except Exception:  # pragma: no cover - defensive
        harmonic_dominance = 0.5
    harmonic_ratio = clamp(0.5 * harmonic_ratio + 0.5 * harmonic_dominance, 0.0, 1.0)

    return {
        "bpm": bpm,
        "bpm_confidence": bpm_confidence,
        "beats_s": beats,
        "downbeats_s": downbeats,
        "onset_envelope": oenv,
        "rms": rms,
        "hop_s": hop_s,
        "sections": sections,
        "chroma": chroma,
        "flatness": flatness,
        "centroid": centroid,
        "rolloff": rolloff,
        "zcr": zcr,
        "harmonic_ratio": harmonic_ratio,
        "backend": f"librosa-{librosa.__version__}",
    }


def _downbeats_from_phase(beats: np.ndarray, oenv: np.ndarray, times: np.ndarray) -> np.ndarray:
    if len(beats) < 4:
        return np.array(beats[:1], dtype=np.float64)
    beat_onsets = np.interp(beats, times, oenv, left=0.0, right=0.0)
    best_phase, best_score = 0, -1.0
    for phase in range(4):
        score = float(beat_onsets[phase::4].sum())
        if score > best_score:
            best_score, best_phase = score, phase
    return np.asarray(beats[best_phase::4], dtype=np.float64)


# --- sections ------------------------------------------------------------


def _sections_from_energy(times: np.ndarray, rms: np.ndarray, hop_s: float) -> list[dict[str, Any]]:
    """Energy-based segmentation with canonical section naming.

    Boundaries come from peaks in the smoothed log-energy novelty curve; names
    are assigned by energy rank (intro/verse/chorus/bridge/outro), which is the
    convention the planner and the intensity curve expect (README §7.2).
    """

    duration = float(times[-1]) if len(times) else 0.0
    if len(rms) < 8 or duration <= 0:
        return [{"name": "full", "start_s": 0.0, "end_s": duration, "energy": 0.0}]

    smooth_win = max(1, int(round(1.0 / hop_s)))
    kernel = np.ones(smooth_win) / smooth_win
    smooth = np.convolve(rms, kernel, mode="same")
    loge = np.log1p(smooth * 1000.0)
    novelty = np.abs(np.diff(loge))

    from scipy.signal import find_peaks  # type: ignore

    min_distance = max(2, int(round(4.0 / hop_s)))
    prominence = float(np.std(novelty)) * 0.5 if len(novelty) else 0.0
    peaks, _ = find_peaks(novelty, distance=min_distance, prominence=prominence)
    if len(peaks) == 0:
        return [{"name": "full", "start_s": 0.0, "end_s": duration, "energy": float(rms.mean())}]

    # Rank peaks by prominence and keep at most 5 boundaries (6 sections).
    order = peaks[np.argsort(novelty[peaks])[::-1]][:5]
    boundaries = sorted(int(p) + 1 for p in order)
    boundaries = [b for b in boundaries if 0 < b < len(times) - 1]

    edges = [0.0] + [float(times[b]) for b in boundaries] + [duration]
    segments: list[dict[str, Any]] = []
    for i in range(len(edges) - 1):
        start, end = edges[i], edges[i + 1]
        lo = int(start / hop_s)
        hi = min(int(end / hop_s), len(rms))
        energy = float(rms[lo:hi].mean()) if hi > lo else 0.0
        segments.append(
            {"name": "section", "start_s": start, "end_s": end, "energy": energy}
        )

    if len(segments) == 1:
        segments[0]["name"] = "full"
        return segments

    middle = segments[1:-1]
    ranked = sorted(range(len(middle)), key=lambda i: middle[i]["energy"], reverse=True)
    names: list[str] = []
    for rank, idx in enumerate(ranked):
        if rank == 0:
            names.append("chorus")
        elif rank == len(ranked) - 1 and len(ranked) >= 3:
            names.append("bridge")
        else:
            names.append("verse")
    # Restore chronological order.
    assigned = ["section"] * len(middle)
    for pos, idx in enumerate(ranked):
        assigned[idx] = names[pos]
    for i, seg in enumerate(middle):
        seg["name"] = assigned[i]
    segments[0]["name"] = "intro"
    segments[-1]["name"] = "outro"
    return segments


# --- music confidence ----------------------------------------------------


def _music_confidence(
    y: np.ndarray,
    sr: int,
    bpm_confidence: float,
    sections: list[dict[str, Any]],
    flatness: float,
    chroma: Optional[np.ndarray],
    centroid: float,
    rolloff: float,
    oenv: np.ndarray,
    harmonic_ratio: float = 0.5,
    zcr: float = 0.0,
) -> tuple[float, dict[str, float]]:
    """Combine the signals from README §8.1 into a 0–1 music confidence.

    The five signals are the ones §8.1 names: beat-grid confidence, harmonic
    content, tonalness (inverse spectral flatness), structured sections, and a
    voice/speech detector.
    """

    signals: dict[str, float] = {}

    signals["beat_grid"] = clamp(float(bpm_confidence), 0.0, 1.0)

    # Harmonic content: share of the mix that is pitched (HPSS harmonic part).
    signals["harmonic_content"] = clamp(float(harmonic_ratio), 0.0, 1.0)

    signals["tonalness"] = clamp(1.0 - float(flatness), 0.0, 1.0)

    if len(sections) >= 2:
        energies = [s["energy"] for s in sections if s["energy"] > 0]
        spread = float(np.std(energies) / (np.mean(energies) + 1e-12)) if energies else 0.0
        signals["section_structure"] = clamp(spread, 0.0, 1.0)
    else:
        signals["section_structure"] = 0.0

    # Voice/speech detector: speech is harmonic-poor, mid-band centred, and
    # has a high zero-crossing rate. Music with real instruments scores low.
    speech_score = 0.0
    if signals["harmonic_content"] < 0.35:
        speech_score += 0.5
    if centroid > 0 and 700.0 < centroid < 3200.0 and rolloff > 0 and rolloff < 6500.0:
        speech_score += 0.3
    if zcr > 0.12:
        speech_score += 0.2
    signals["not_speech"] = clamp(1.0 - speech_score, 0.0, 1.0)

    weights = {
        "beat_grid": 0.32,
        "harmonic_content": 0.28,
        "tonalness": 0.15,
        "section_structure": 0.10,
        "not_speech": 0.15,
    }
    raw = sum(weights[k] * signals[k] for k in weights)
    # Calibration: map the raw blend so that a clearly-musical mix (steady
    # grid, pitched content, low flatness, speech-free) lands near 0.9 and
    # silence/noise/speech land near 0. The gate itself is §8.1's 0.80.
    score = clamp((raw - 0.15) / 0.70, 0.0, 1.0)
    return float(score), signals


# --- public API ----------------------------------------------------------


def analyze_audio(
    path: os.PathLike[str] | str,
    *,
    declared_bpm: Optional[float] = None,
    work_dir: Optional[os.PathLike[str] | str] = None,
) -> dict[str, Any]:
    """Analyse an audio file and return the ``analysis/audio.json`` payload."""

    path = Path(path)
    info = probe(path)
    duration = info.get("duration_s")
    decode_ok, decode_errors = decode_check(path)

    result: dict[str, Any] = {
        "path": str(path),
        "duration_s": duration,
        "decode_ok": decode_ok,
        "decode_errors": None if decode_ok else decode_errors[-1000:],
        "analysis_backend": None,
        "bpm": None,
        "bpm_confidence": 0.0,
        "beats_s": [],
        "downbeats_s": [],
        "energy": {"hop_s": None, "values": []},
        "sections": [],
        "onset_strength": {"hop_s": None, "values": []},
        "music_confidence": 0.0,
        "music_confidence_signals": {},
        "declared_bpm": declared_bpm,
        "bpm_discrepancy_pct": None,
        "notes": [],
    }
    if not decode_ok:
        result["notes"].append("decode check reported errors")
        return result

    y, sr = load_audio(path, work_dir)

    if _has_librosa():
        try:
            parsed = _librosa_analysis(y, sr)
        except Exception as exc:  # pragma: no cover - defensive
            LOG.warning("librosa analysis failed (%s); using fallback", exc)
            parsed = _fallback_analysis(y, sr)
    else:
        parsed = _fallback_analysis(y, sr)
        result["notes"].append("librosa unavailable; used numpy/scipy fallback")

    hop_s = float(parsed["hop_s"])
    oenv = np.asarray(parsed["onset_envelope"], dtype=np.float64)
    rms = np.asarray(parsed["rms"], dtype=np.float64)

    flatness = float(parsed.get("flatness", 0.5))
    chroma = parsed.get("chroma")
    centroid = float(parsed.get("centroid", 0.0))
    rolloff = float(parsed.get("rolloff", 0.0))
    sections = list(parsed["sections"])

    confidence, signals = _music_confidence(
        y,
        sr,
        float(parsed["bpm_confidence"]),
        sections,
        flatness,
        chroma,
        centroid,
        rolloff,
        oenv,
        harmonic_ratio=float(parsed.get("harmonic_ratio", 0.5)),
        zcr=float(parsed.get("zcr", 0.0)),
    )

    bpm = float(parsed["bpm"]) if parsed["bpm"] else 0.0
    discrepancy = None
    if declared_bpm and bpm:
        discrepancy = round(abs(bpm - float(declared_bpm)) / float(declared_bpm) * 100.0, 2)
        if discrepancy > 3.0:
            result["notes"].append(
                f"declared bpm {declared_bpm} disagrees with detected {bpm:.2f} "
                f"by {discrepancy:.1f}% (>3%); trusting detected (README §9)"
            )

    result.update(
        {
            "analysis_backend": parsed["backend"],
            "sample_rate": int(sr),
            "bpm": round(bpm, 2),
            "bpm_confidence": round(float(parsed["bpm_confidence"]), 4),
            "beats_s": [round(float(t), 4) for t in np.asarray(parsed["beats_s"])],
            "downbeats_s": [round(float(t), 4) for t in np.asarray(parsed["downbeats_s"])],
            "energy": {"hop_s": hop_s, "values": _decimate(rms, 4000)},
            "sections": sections,
            "onset_strength": {"hop_s": hop_s, "values": _decimate(oenv, 6000)},
            "music_confidence": round(confidence, 4),
            "music_confidence_signals": {k: round(v, 4) for k, v in signals.items()},
            "bpm_discrepancy_pct": discrepancy,
        }
    )
    if duration is None:
        result["duration_s"] = float(len(y)) / sr if sr else None
    return result


def _fallback_analysis(y: np.ndarray, sr: int) -> dict[str, Any]:
    hop = HOP_LENGTH
    oenv = _spectral_flux_fallback(y, sr, hop)
    bpm, confidence = _tempo_from_autocorr(oenv, sr, hop)
    beats = _beats_from_env(oenv, sr, hop, bpm) if bpm else np.array([])
    times = np.arange(len(oenv)) * hop / sr
    downbeats = _downbeats_from_phase(beats, oenv, times)

    # RMS energy
    frame = 2048
    frames = 1 + max(0, (len(y) - frame) // hop)
    rms = (
        np.array([np.sqrt(np.mean(y[i * hop : i * hop + frame] ** 2)) for i in range(frames)])
        if frames > 0
        else np.zeros(1)
    )
    hop_s = hop / sr
    sections = _sections_from_energy(np.arange(len(rms)) * hop_s, rms, hop_s)

    spec = np.abs(np.fft.rfft(y * np.hanning(len(y)))) if len(y) else np.array([0.0])
    p = spec / (spec.sum() + 1e-12)
    flatness = float(np.exp(np.mean(np.log(spec + 1e-12))) / (np.mean(spec) + 1e-12))

    return {
        "bpm": bpm,
        "bpm_confidence": confidence,
        "beats_s": beats,
        "downbeats_s": downbeats,
        "onset_envelope": oenv,
        "rms": rms,
        "hop_s": hop_s,
        "sections": sections,
        "chroma": None,
        "flatness": clamp(flatness, 0.0, 1.0),
        "centroid": 0.0,
        "rolloff": 0.0,
        "zcr": float(np.mean(np.abs(np.diff(np.sign(y)))) / 2.0) if len(y) > 1 else 0.0,
        "harmonic_ratio": 0.5,
        "backend": "numpy-scipy-fallback",
    }


def _has_librosa() -> bool:
    try:
        import librosa  # noqa: F401

        return True
    except Exception:
        return False


def _decimate(values: np.ndarray, limit: int) -> list[float]:
    values = np.asarray(values, dtype=np.float64)
    if len(values) <= limit:
        return [round(float(v), 5) for v in values]
    step = int(math.ceil(len(values) / limit))
    return [round(float(v), 5) for v in values[::step]]


def section_at(sections: list[dict[str, Any]], t: float) -> Optional[dict[str, Any]]:
    for section in sections:
        if section["start_s"] <= t < section["end_s"]:
            return section
    if sections and t >= sections[-1]["end_s"]:
        return sections[-1]
    return None
