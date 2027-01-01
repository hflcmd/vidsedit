"""Media probing, hashing, and decode checks.

``ffprobe`` is used when present (README §6). When it is not, the agent falls
back to parsing ``ffmpeg -i`` so that discovery and verification still work on
a bare Python + ffmpeg install.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from . import config
from .util import LOG, run, sha256_file

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_STREAM_RE = re.compile(r"Stream\s*#(\S+)\s*:\s*(.*)")
_VIDEO_RE = re.compile(r"(\d{2,5})x(\d{2,5})")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:fps|tbr)")


def media_kind(path: os.PathLike[str] | str) -> Optional[str]:
    ext = Path(path).suffix.lower()
    if ext in config.AUDIO_EXTS:
        return "audio"
    if ext in config.VIDEO_EXTS:
        return "video"
    if ext in config.IMAGE_EXTS:
        return "image"
    return None


def is_media(path: os.PathLike[str] | str) -> bool:
    return Path(path).suffix.lower() in config.MEDIA_EXTS


def hash_asset(path: os.PathLike[str] | str) -> str:
    return sha256_file(path)


# --- ffprobe -------------------------------------------------------------


def _probe_with_ffprobe(path: Path) -> Optional[dict[str, Any]]:
    exe = config.ffprobe_exe()
    if not exe:
        return None
    proc = run(
        [
            exe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next((s for s in streams if s.get("codec_type") == "video"), None)

    def _num(value: Any) -> Optional[float]:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    duration = _num(fmt.get("duration"))
    if duration is None:
        duration = _num(video or audio or {}.get("duration"))

    return {
        "duration_s": duration,
        "bitrate_kbps": (_num(fmt.get("bit_rate")) or 0) / 1000.0,
        "format_name": fmt.get("format_name"),
        "size_bytes": _num(fmt.get("size")),
        "audio": (
            {
                "codec": audio.get("codec_name"),
                "sample_rate": _num(audio.get("sample_rate")),
                "channels": _num(audio.get("channels")),
            }
            if audio
            else None
        ),
        "video": (
            {
                "codec": video.get("codec_name"),
                "width": _num(video.get("width")),
                "height": _num(video.get("height")),
                "fps": _num(video.get("avg_frame_rate") and _ratio(video.get("avg_frame_rate"))),
                "pix_fmt": video.get("pix_fmt"),
            }
            if video
            else None
        ),
        "backend": "ffprobe",
    }


def _ratio(value: Any) -> Optional[float]:
    if not value:
        return None
    text = str(value)
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            d = float(den)
            return float(num) / d if d else None
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _probe_with_ffmpeg(path: Path) -> dict[str, Any]:
    """Fallback probe: parse ``ffmpeg -i`` stderr."""

    exe = config.require_ffmpeg()
    proc = run([exe, "-hide_banner", "-i", str(path)])
    text = proc.stderr or ""
    if "Duration:" not in text and "Stream #" not in text:
        return {
            "duration_s": None,
            "bitrate_kbps": None,
            "format_name": None,
            "size_bytes": path.stat().st_size if path.exists() else None,
            "audio": None,
            "video": None,
            "backend": "ffmpeg-fallback",
            "error": text[-800:],
        }

    dur = _DURATION_RE.search(text)
    duration_s = None
    if dur:
        h, m, s = dur.group(1), dur.group(2), dur.group(3)
        duration_s = int(h) * 3600 + int(m) * 60 + float(s)

    bitrate = None
    br = re.search(r"bitrate:\s*(\d+)\s*kb/s", text)
    if br:
        bitrate = float(br.group(1))

    audio: Optional[dict[str, Any]] = None
    video: Optional[dict[str, Any]] = None
    for match in _STREAM_RE.finditer(text):
        desc = match.group(2)
        if "Audio:" in desc:
            sr = re.search(r"(\d+)\s*Hz", desc)
            ch = re.search(r"\b(mono|stereo|5\.1|7\.1)\b", desc)
            audio = {
                "codec": desc.split("Audio:")[1].strip().split(",")[0].strip() or None,
                "sample_rate": float(sr.group(1)) if sr else None,
                "channels": ch.group(1) if ch else None,
            }
        elif "Video:" in desc:
            wh = _VIDEO_RE.search(desc)
            fps = _FPS_RE.search(desc)
            video = {
                "codec": desc.split("Video:")[1].strip().split(",")[0].strip() or None,
                "width": float(wh.group(1)) if wh else None,
                "height": float(wh.group(2)) if wh else None,
                "fps": float(fps.group(1)) if fps else None,
                "pix_fmt": None,
            }

    return {
        "duration_s": duration_s,
        "bitrate_kbps": bitrate,
        "format_name": None,
        "size_bytes": path.stat().st_size if path.exists() else None,
        "audio": audio,
        "video": video,
        "backend": "ffmpeg-fallback",
    }


def probe(path: os.PathLike[str] | str) -> dict[str, Any]:
    """Probe a media file. Always returns a dict; ``error`` is set on failure."""

    p = Path(path)
    base: dict[str, Any] = {
        "path": str(p),
        "exists": p.exists(),
        "bytes": p.stat().st_size if p.exists() else None,
        "sha256": None,
        "kind": media_kind(p),
        "duration_s": None,
        "bitrate_kbps": None,
        "format_name": None,
        "audio": None,
        "video": None,
        "backend": None,
        "error": None,
    }
    if not p.exists():
        base["error"] = "file not found"
        return base

    data = _probe_with_ffprobe(p)
    if data is None:
        data = _probe_with_ffmpeg(p)
    base.update({k: v for k, v in data.items() if v is not None or k == "backend"})
    return base


def probe_with_hash(path: os.PathLike[str] | str) -> dict[str, Any]:
    data = probe(path)
    if data.get("exists"):
        data["sha256"] = hash_asset(path)
    return data


def decode_check(path: os.PathLike[str] | str, timeout: float = 120.0) -> tuple[bool, str]:
    """Decode the whole file and report whether ffmpeg found errors.

    Used by the auditory confidence gate (README §8.1: "the file decodes
    cleanly").
    """

    exe = config.require_ffmpeg()
    proc = run([exe, "-v", "error", "-i", str(path), "-f", "null", "-"], timeout=timeout)
    errors = (proc.stderr or "").strip()
    return (proc.returncode == 0 and not errors), errors


def duration_of(path: os.PathLike[str] | str) -> Optional[float]:
    return probe(path).get("duration_s")


def ensure_decode_clean(path: os.PathLike[str] | str) -> bool:
    ok, errors = decode_check(path)
    if not ok:
        LOG.warning("decode check failed for %s: %s", path, errors[-500:])
    return ok
