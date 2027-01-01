"""Synthetic pack builder used by the test-suite and by manual smoke runs.

It synthesizes a 24 s / 120 BPM track with numpy/scipy and renders four 6 s
test clips with ffmpeg, then writes a fully-conforming pack README. Nothing
here is committed as media; the fixture is generated into a temp directory.
"""

from __future__ import annotations

import math
import os
import shutil
from pathlib import Path
from typing import Any, Optional

import numpy as np

from beatforge import config
from beatforge.util import run, write_text


README_TEMPLATE = """---
pack_id: fixture-pop
title: "Fixture Pop"
type: music_video
license: CC-BY-4.0
attribution: "Synthetic fixture audio — Beatforge test suite"
locked: false

audio:
  master: audio/fixture_pop.mp3
  bpm: 120
  duration_target_s: 20

video:
  clips: video/*.mp4
  min_clip_len_s: 0.4
  max_clip_len_s: 2.5
  orientation: landscape
  fps: 30
  resolution: 1920x1080

mood: ["energetic", "test"]
tags: ["fixture", "synthetic"]

sync:
  grid: beat
  downbeat_cuts: true
  allow_offbeat_stabs: true

manual_listen: true

effects_allowed:
  - pulse_zoom
  - flash
  - rgb_split
  - shake
  - vignette
  - color_grade
effects_forbidden:
  - glitch

transition_default: cut
transition_pool: [cut, whip_pan]

color:
  lut: teal_magenta
  contrast: 1.15

intensity_curve:
  intro: 0.2
  verse: 0.5
  chorus: 1.0
  bridge: 0.4
  outro: 0.6

output:
  recipe: recipes/test_vertical.recipe.yaml
  filename: fixture-pop_final_v{{rev}}.mp4
---

# Fixture Pop

Synthetic pack used to exercise the whole pipeline end to end. The chorus is
meant to land around the 8 second mark.
"""


RECIPE_TEMPLATE = """name: test_vertical
resolution: 1080x1920
fps: 30
max_duration_s: 30
loudness_lufs: -14
default_transition: cut
cut_density: high
manual_listen: true
crf: 20
"""


def synthesize_track(
    path: Path,
    *,
    duration_s: float = 24.0,
    bpm: float = 120.0,
    sr: int = 44100,
) -> Path:
    """Write a deterministic synth-pop-ish WAV with a clear 4/4 grid."""

    rng = np.random.default_rng(20270101)
    n = int(duration_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    beat = 60.0 / bpm
    audio = np.zeros(n, dtype=np.float64)

    def place(times: np.ndarray, signal: np.ndarray) -> None:
        for start in times:
            i = int(start * sr)
            if i < 0 or i >= n:
                continue
            end = min(n, i + len(signal))
            if end > i:
                audio[i:end] += signal[: end - i]

    # Kick on every beat.
    kick_len = int(0.22 * sr)
    kt = np.arange(kick_len) / sr
    kick = np.sin(2 * np.pi * 58.0 * kt) * np.exp(-kt * 22.0) * 0.9
    place(np.arange(0.25, duration_s - 0.2, beat), kick)

    # Offbeat hats.
    hat_len = int(0.045 * sr)
    ht = np.arange(hat_len) / sr
    hats = rng.normal(0.0, 1.0, hat_len) * np.exp(-ht * 90.0) * 0.08
    place(np.arange(0.25 + beat / 2, duration_s - 0.2, beat), hats)

    # Bassline: root notes per bar.
    bar = beat * 4
    roots = [55.0, 55.0, 65.41, 49.0]
    note_len = int(beat * 0.9 * sr)
    nt = np.arange(note_len) / sr
    for bar_index, start in enumerate(np.arange(0.25, duration_s - 0.5, bar)):
        root = roots[bar_index % len(roots)]
        note = (
            np.sin(2 * np.pi * root * nt)
            + 0.5 * np.sin(2 * np.pi * root * 2 * nt)
            + 0.25 * np.sin(2 * np.pi * root * 3 * nt)
        )
        env = np.minimum(1.0, nt * 40.0) * np.exp(-nt * 3.0)
        place(np.array([start]), note * env * 0.22)

    # Sustained pad: the tonal bed that keeps harmonic content high.
    pad_freqs = (261.63, 329.63, 392.0, 523.25)
    pad = sum(np.sin(2 * np.pi * f * t) for f in pad_freqs)
    pad_slow = 0.5 + 0.5 * np.sin(2 * np.pi * t / (bar * 4))
    audio += (pad * 0.035 * pad_slow).astype(np.float64)

    # Chorus lead: chord stabs in the second half, louder than the verses.
    stab_len = int(0.30 * sr)
    st = np.arange(stab_len) / sr
    for start in np.arange(0.25 + 8.0, 16.0, beat * 2):
        chord = sum(np.sin(2 * np.pi * f * st) for f in (220.0, 277.18, 329.63))
        env = np.exp(-st * 6.0)
        place(np.array([start]), chord * env * 0.30)

    # Fade in/out.
    fade = int(0.05 * sr)
    audio[:fade] *= np.linspace(0.0, 1.0, fade)
    audio[-fade:] *= np.linspace(1.0, 0.0, fade)

    # Soft-clip to a realistic crest factor. A raw synth sum has ~18 dB of
    # crest, which is peaky enough that no loudness normaliser can reach a
    # −14 LUFS target; a real master sits around 12–14 dB.
    audio = np.tanh(audio * 2.5) / np.tanh(2.5)

    peak = float(np.max(np.abs(audio))) or 1.0
    audio = (audio / peak * 0.92).astype(np.float32)

    from scipy.io import wavfile

    path.parent.mkdir(parents=True, exist_ok=True)
    wavfile.write(str(path), sr, (audio * 32767).astype(np.int16))
    return path


def make_clip(path: Path, *, index: int, duration_s: float = 6.0, fps: int = 30) -> Path:
    """Render a deterministic test clip with ffmpeg."""

    exe = config.require_ffmpeg()
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = run(
        [
            exe,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=1920x1080:rate={fps}:duration={duration_s}",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x{(index * 40 + 20):02x}3060:size=1920x1080:rate={fps}:duration={duration_s}",
            "-filter_complex",
            (
                f"[0:v]hue=h={index * 40}:s=0.8[a];"
                f"[1:v]format=yuv420p[b];"
                f"[a][b]blend=all_mode=overlay:all_opacity=0.35[c];"
                f"[c]drawtext=text='CLIP {index}':fontsize=72:"
                f"fontcolor=white:x=(w-text_w)/2:y=(h-text_h)/2[out]"
            ),
            "-map",
            "[out]",
            "-t",
            str(duration_s),
            "-c:v",
            "libx264",
            "-crf",
            "20",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        timeout=300,
    )
    if proc.returncode != 0 or not path.exists():
        raise RuntimeError(f"could not build fixture clip: {proc.stderr[-800:]}")
    return path


def build(root: os.PathLike[str] | str, *, with_recipe: bool = True) -> Path:
    """Create a complete synthetic repo and return its root."""

    root = Path(root)
    pack = root / "fixture-pop"
    (pack / "audio").mkdir(parents=True, exist_ok=True)
    (pack / "video").mkdir(parents=True, exist_ok=True)

    wav = pack / "audio" / "fixture_pop.wav"
    synthesize_track(wav)
    mp3 = pack / "audio" / "fixture_pop.mp3"
    exe = config.require_ffmpeg()
    proc = run(
        [exe, "-y", "-v", "error", "-i", str(wav), "-c:a", "libmp3lame", "-b:a", "192k", str(mp3)],
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"could not encode fixture audio: {proc.stderr[-500:]}")
    wav.unlink(missing_ok=True)

    for i in range(1, 5):
        make_clip(pack / "video" / f"clip_{i:02d}.mp4", index=i)

    write_text(pack / "README.md", README_TEMPLATE)

    if with_recipe:
        (root / "recipes").mkdir(parents=True, exist_ok=True)
        write_text(root / "recipes" / "test_vertical.recipe.yaml", RECIPE_TEMPLATE)

    # A repo README with no frontmatter, so it is not itself a pack.
    write_text(
        root / "README.md",
        "# Fixture repo\n\nSynthetic repository used by Beatforge tests.\n",
    )
    return root


if __name__ == "__main__":  # pragma: no cover
    import tempfile

    target = Path(tempfile.mkdtemp(prefix="beatforge-fixture-"))
    print(build(target))
