"""Contact sheet and beat-overlay review copies (README §7.5 outputs).

``contact_sheet.jpg``  — 12 evenly sampled frames in a grid.
``beat_overlay.mp4``   — final with a marker burned in on every beat.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Optional

from . import config
from .errors import ToolchainError
from .util import LOG, ensure_dir, run


def _frames_with_ffmpeg(video: Path, out_dir: Path, count: int, fps: int) -> list[Path]:
    exe = config.require_ffmpeg()
    pattern = out_dir / "frame_%03d.png"
    proc = run(
        [
            exe,
            "-y",
            "-v",
            "error",
            "-i",
            str(video),
            "-vf",
            f"fps={fps},scale=320:-1",
            "-frames:v",
            str(count),
            str(pattern),
        ],
        timeout=300,
    )
    if proc.returncode != 0:
        raise ToolchainError(f"could not extract frames: {proc.stderr[-500:]}")
    return sorted(out_dir.glob("frame_*.png"))


def make_contact_sheet(
    video: os.PathLike[str] | str,
    out_path: os.PathLike[str] | str,
    *,
    frames: int = 12,
    work_dir: Optional[os.PathLike[str] | str] = None,
    use_imagemagick: bool = True,
) -> Path:
    """Build a grid contact sheet from *video*."""

    video = Path(video)
    out_path = Path(out_path)
    ensure_dir(out_path.parent)
    if work_dir:
        work = Path(work_dir)
    else:
        import tempfile

        work = Path(tempfile.mkdtemp(prefix="beatforge-sheet-"))
    ensure_dir(work)

    # Evenly spaced timestamps: ffmpeg's fps filter is not sample-accurate for
    # this, so extract with select on a computed step instead.
    from .media import probe

    info = probe(video)
    duration = float(info.get("duration_s") or 0.0)
    if duration <= 0:
        raise ToolchainError(f"could not determine duration of {video}")
    times = [duration * (i + 0.5) / frames for i in range(frames)]

    exe = config.require_ffmpeg()
    pngs: list[Path] = []
    for i, t in enumerate(times):
        target = work / f"frame_{i:03d}.png"
        proc = run(
            [exe, "-y", "-v", "error", "-ss", f"{t:.4f}", "-i", str(video), "-frames:v", "1", str(target)],
            timeout=120,
        )
        if proc.returncode == 0 and target.exists():
            pngs.append(target)

    if not pngs:
        raise ToolchainError("no frames could be extracted for the contact sheet")

    # Prefer ImageMagick's montage when present; fall back to Pillow.
    if use_imagemagick and shutil.which("montage"):
        proc = run(
            ["montage", *[str(p) for p in pngs], "-tile", "4x", "-geometry", "+4+4", str(out_path)],
            timeout=120,
        )
        if proc.returncode == 0 and out_path.exists():
            return out_path

    from PIL import Image  # type: ignore

    images = [Image.open(p).convert("RGB") for p in pngs]
    cols = 4
    rows = (len(images) + cols - 1) // cols
    w = max(im.width for im in images)
    h = max(im.height for im in images)
    sheet = Image.new("RGB", (cols * w + (cols + 1) * 4, rows * h + (rows + 1) * 4), (20, 20, 20))
    for i, im in enumerate(images):
        r, c = divmod(i, cols)
        sheet.paste(im, (4 + c * (w + 4), 4 + r * (h + 4)))
    sheet.save(str(out_path), quality=90)
    LOG.info("wrote contact sheet: %s", out_path)
    return out_path


def make_beat_overlay(
    video: os.PathLike[str] | str,
    out_path: os.PathLike[str] | str,
    beats: list[float],
    *,
    fps: int = 30,
    max_markers: int = 240,
) -> Path:
    """Burn a marker on every beat (review copy)."""

    video = Path(video)
    out_path = Path(out_path)
    ensure_dir(out_path.parent)

    beats = sorted(float(b) for b in beats)[:max_markers]
    if not beats:
        LOG.warning("no beats supplied; beat overlay is a straight copy")
        exe = config.require_ffmpeg()
        run([exe, "-y", "-v", "error", "-i", str(video), "-c", "copy", str(out_path)], timeout=300)
        return out_path

    filters: list[str] = []
    for beat in beats:
        start = max(0.0, beat)
        filters.append(
            f"drawbox=x=0:y=0:w=iw:h=8:color=yellow@0.95:t=fill:"
            f"enable='between(t,{start:.4f},{start + 1.0 / fps:.4f})'"
        )
    exe = config.require_ffmpeg()
    proc = run(
        [
            exe,
            "-y",
            "-v",
            "error",
            "-i",
            str(video),
            "-vf",
            ",".join(filters),
            "-c:a",
            "copy",
            str(out_path),
        ],
        timeout=600,
    )
    if proc.returncode != 0 or not out_path.exists():
        raise ToolchainError(f"beat overlay failed: {proc.stderr[-500:]}")
    LOG.info("wrote beat overlay: %s", out_path)
    return out_path
