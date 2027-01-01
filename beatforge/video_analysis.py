"""Video clip analysis — the other half of ANALYZE (README §7.2).

Produces ``analysis/clips.json``: duration, fps, resolution, motion score,
brightness and dominant hue per clip. Uses OpenCV when available and degrades
to container metadata otherwise.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .media import probe


def _opencv_metrics(path: Path, sample_fps: float = 2.0) -> dict[str, Any]:
    import cv2  # type: ignore

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"error": "could not open video"}

    native_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    frame_count = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
    step = max(1, int(round(native_fps / sample_fps))) if native_fps else 1

    brightness: list[float] = []
    hues: list[float] = []
    diffs: list[float] = []
    prev: Optional[np.ndarray] = None
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            small = cv2.resize(frame, (160, 90)) if frame.size else frame
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            brightness.append(float(gray.mean()))
            hues.append(float(hsv[:, :, 0].mean()))
            if prev is not None:
                diffs.append(float(cv2.absdiff(gray, prev).mean()))
            prev = gray
        idx += 1
    cap.release()

    total_frames = idx or 1
    return {
        "motion_score": round(float(np.mean(diffs) / 255.0), 4) if diffs else 0.0,
        "brightness": round(float(np.mean(brightness) / 255.0), 4) if brightness else 0.0,
        "dominant_hue": round(float(np.mean(hues)), 2) if hues else None,
        "sampled_frames": total_frames,
        "backend": f"opencv-{cv2.__version__}",
    }


def analyze_clip(path: os.PathLike[str] | str, sample_fps: float = 2.0) -> dict[str, Any]:
    """Analyse one clip and return its ``clips.json`` entry."""

    p = Path(path)
    info = probe(p)
    entry: dict[str, Any] = {
        "path": str(p),
        "duration_s": info.get("duration_s"),
        "fps": None,
        "width": None,
        "height": None,
        "motion_score": None,
        "brightness": None,
        "dominant_hue": None,
        "backend": "container-metadata",
        "error": info.get("error"),
    }
    video = info.get("video") or {}
    entry["fps"] = video.get("fps")
    entry["width"] = video.get("width")
    entry["height"] = video.get("height")
    entry["codec"] = video.get("codec")

    try:
        metrics = _opencv_metrics(p, sample_fps=sample_fps)
    except Exception as exc:
        metrics = {"error": str(exc)}
    if "error" not in metrics:
        entry.update(metrics)
    else:
        entry["metrics_error"] = metrics["error"]
    return entry


def analyze_clips(paths: list[Any], sample_fps: float = 2.0) -> list[dict[str, Any]]:
    out = []
    for item in paths:
        path = getattr(item, "abspath", item)
        entry = analyze_clip(path, sample_fps=sample_fps)
        resolved = getattr(item, "path", None)
        if resolved:
            entry["repo_path"] = resolved
            entry["resolved_via"] = getattr(item, "resolved_via", None)
        out.append(entry)
    return out
