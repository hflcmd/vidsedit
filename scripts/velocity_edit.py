"""Beat-synced velocity (speed-ramp) edit: source video + soundtrack audio.

Each beat of the chosen bar window gets its own speed from a repeating
pattern, so the footage stutters between slow-motion hits and fast bursts in
time with the music. Output length is an exact whole number of bars, and the
audio is cut from the same point in the track so the beats line up.

Usage (from the repo root):
    .venv/bin/python scripts/velocity_edit.py \
        --video "littlebabyboy/Work it Willis.mp4" \
        --audio "littlebabyboy/My Little Baby Boy (Tik Tok Remix) - BILLIONS MUST DANCE [IYHaW6Kruhk].mp3" \
        --from-s 86.1 --bars 12 --out exports/velocity_edit/final.mp4
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from beatforge import config  # noqa: E402
from beatforge.audio_analysis import analyze_audio  # noqa: E402

# Speed for each beat within a bar. 0.5 = slow-mo, 2.0 = fast burst.
# Beat 1 (the downbeat) is a slow hit; the fast bursts drive into the next one.
DEFAULT_PATTERN = (0.5, 2.0, 1.0, 2.0)


def plan_beats(audio: dict, from_s: float | None, bars: int) -> tuple[float, list[float]]:
    """Return (window start in the track, beat durations) snapped to downbeats."""

    downbeats = [float(d) for d in audio["downbeats_s"]]
    if from_s is None:
        start = downbeats[0]
    else:
        start = next((d for d in downbeats if d >= from_s - 1e-3), None)
        if start is None:
            raise SystemExit(f"no downbeat at or after {from_s}s")
    i = downbeats.index(start)
    if i + bars >= len(downbeats):
        raise SystemExit(f"only {len(downbeats) - i - 1} bars left after {start:.2f}s")
    window_end = downbeats[i + bars]
    beats = [float(b) for b in audio["beats_s"] if start - 1e-3 <= b < window_end - 1e-3]
    if len(beats) != bars * 4:
        raise SystemExit(f"expected {bars * 4} beats in the window, found {len(beats)}")
    # Each beat lasts until the next beat; the last one ends at the next downbeat.
    edges = beats + [window_end]
    durations = [b1 - b0 for b0, b1 in zip(edges, edges[1:])]
    return start, durations


def build_filter(durations: list[float], pattern: tuple[float, ...], fps: float) -> tuple[str, float]:
    """Trim and retime each beat, then concatenate. Returns (graph, output seconds)."""

    parts: list[str] = []
    src_t = 0.0
    out_t = 0.0
    for n, dur in enumerate(durations):
        speed = pattern[n % len(pattern)]
        src_len = dur * speed
        parts.append(
            f"[0:v]trim=start={src_t:.4f}:end={src_t + src_len:.4f},"
            f"setpts=(PTS-STARTPTS)/{speed:g},"
            f"fps={fps:g},format=yuv420p[v{n}]"
        )
        src_t += src_len
        out_t += dur
    labels = "".join(f"[v{n}]" for n in range(len(durations)))
    parts.append(f"{labels}concat=n={len(durations)}:v=1:a=0[vout]")
    return ";".join(parts), out_t


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True, type=Path)
    ap.add_argument("--audio", required=True, type=Path)
    ap.add_argument("--from-s", type=float, default=None, help="track time to start at (snaps to next downbeat)")
    ap.add_argument("--bars", type=int, default=12)
    ap.add_argument("--pattern", type=str, default=",".join(str(p) for p in DEFAULT_PATTERN))
    ap.add_argument("--out", type=Path, default=Path("exports/velocity_edit/final.mp4"))
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--preset", type=str, default="medium")
    args = ap.parse_args(argv)

    pattern = tuple(float(x) for x in args.pattern.split(","))
    ffmpeg = config.require_ffmpeg()

    audio = analyze_audio(args.audio)
    start, durations = plan_beats(audio, args.from_s, args.bars)
    fps = 30.0
    graph, out_len = build_filter(durations, pattern, fps)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    fade_start = max(0.0, out_len - 0.6)
    audio_graph = (
        f"[1:a]atrim=start={start:.4f}:end={start + out_len:.4f},asetpts=PTS-STARTPTS,"
        f"afade=t=out:st={fade_start:.3f}:d=0.6[aout]"
    )
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(args.video), "-i", str(args.audio),
        "-filter_complex", f"{graph};{audio_graph}",
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
        "-pix_fmt", "yuv420p", "-r", f"{fps:g}",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", "-t", f"{out_len:.4f}",
        str(args.out),
    ]
    subprocess.run(cmd, check=True)

    meta = {
        "video": str(args.video),
        "audio": str(args.audio),
        "track_start_s": round(start, 3),
        "bars": args.bars,
        "pattern": list(pattern),
        "bpm": audio["bpm"],
        "output_s": round(out_len, 3),
        "beats": len(durations),
    }
    args.out.with_suffix(".json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
