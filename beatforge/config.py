"""Global configuration, defaults, and toolchain resolution.

Nothing here is pack-specific. Pack-level values come from frontmatter
(``beatforge.frontmatter``), repo-level defaults from ``.beatforge/config.yaml``,
and per-run overrides from the CLI. Resolution order is documented in
README §3.1 step 7 and §11.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from . import SCHEMA_VERSION

APP_NAME = "beatforge"
APP_TITLE = "Beatforge"

# --- filesystem contract -------------------------------------------------

#: Directory names never descended into during discovery (README §3.1 step 2).
SKIP_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "exports",
}

MEDIA_EXTS = {
    ".mp3", ".mp4", ".wav", ".flac", ".mov", ".m4a", ".aac", ".ogg",
    ".oga", ".webm", ".mkv", ".avi", ".m4v", ".mpg", ".mpeg", ".ts",
}
AUDIO_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mpg", ".mpeg", ".ts"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}

EFFECT_FILE_SUFFIX = ".effect.json"
RECIPE_FILE_SUFFIX = ".recipe.yaml"

#: Locations searched for the manifest, in priority order (README §5).
MANIFEST_PATHS = (
    Path(".beatforge") / "manifest.json",
    Path("beatforge-manifest.json"),
    Path("exports") / "manifest.json",
)

#: Locations searched for the agent config.
CONFIG_PATHS = (Path(".beatforge") / "config.yaml",)

#: File that lists pack roots manually (discovery override / hint list).
PACKS_OVERRIDE_FILE = Path(".beatforge") / "packs"

#: File whose globs are excluded from discovery.
IGNORE_FILE = ".beatforgeignore"

# --- defaults ------------------------------------------------------------

DEFAULTS = {
    "output_dir": "exports",
    "fps": 30,
    "resolution": "1920x1080",
    "crf": 18,
    "preset": "medium",
    "loudness_lufs": -14.0,
    "loudness_tolerance_lufs": 1.0,
    "sync_grid": "beat",
    "downbeat_cuts": True,
    "allow_offbeat_stabs": True,
    "min_clip_len_s": 0.4,
    "max_clip_len_s": 2.5,
    "transition_default": "cut",
    "render_timeout_s": 600,
    "listen_max_duration_s": 600,
    "listen_window_s": 12.0,
    "listen_hop_s": 6.0,
    "listen_min_duration_s": 8.0,
    "music_confidence_gate": 0.80,
    "bpm_confidence_gate": 0.70,
    "beat_align_tolerance_frames": 1,
    "min_beat_align_ratio": 0.95,
    "av_sync_tolerance_s": 0.050,
    "duration_tolerance_ratio": 0.02,
    "max_clip_reuse_factor": 2,
    "contact_sheet_frames": 12,
    "ffmpeg_threads": 0,
    #: Peak number of pixels kept in a single filter graph. Long EDLs are
    #: rendered in batches and the batches are concatenated, which keeps
    #: memory bounded on small machines (ffmpeg's concat buffers every input).
    "graph_pixel_budget": 12 * 1920 * 1080,
}

SYNC_GRIDS = ("beat", "half-beat", "bar", "phrase")

#: Field names the agent treats as required for an unlocked, renderable pack
#: (README §7.1 step 3).
REQUIRED_PACK_FIELDS = ("pack_id", "license", "audio.master")

# --- toolchain -----------------------------------------------------------

_UNSET = object()
_ffmpeg: object = _UNSET
_ffprobe: object = _UNSET


def find_repo_root(start: Optional[os.PathLike[str] | str] = None) -> Path:
    """Walk upwards from *start* (default: cwd) looking for a ``.git`` entry.

    Falls back to *start* itself when no git root is found, so the agent can
    still operate on an exported snapshot.
    """

    p = Path(start) if start is not None else Path.cwd()
    p = p.expanduser().resolve()
    if p.is_file():
        p = p.parent
    for candidate in (p, *p.parents):
        if (candidate / ".git").exists():
            return candidate
    return p


def ffmpeg_exe() -> Optional[str]:
    """Resolve the ffmpeg binary.

    Priority: ``BEATFORGE_FFMPEG``/``FFMPEG`` env vars, ``PATH``, then the
    ``imageio-ffmpeg`` bundled binary (which is how the agent gets ffmpeg on a
    bare Python install). Returns ``None`` when nothing is available.
    """

    global _ffmpeg
    if _ffmpeg is not _UNSET:
        return _ffmpeg or None  # type: ignore[return-value]
    for var in ("BEATFORGE_FFMPEG", "FFMPEG"):
        val = os.environ.get(var)
        if val and Path(val).exists():
            _ffmpeg = str(Path(val))
            return _ffmpeg
    found = shutil.which("ffmpeg")
    if found:
        _ffmpeg = found
        return found
    try:  # pragma: no cover - depends on the optional analysis extra
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            _ffmpeg = str(exe)
            return _ffmpeg
    except Exception:
        pass
    _ffmpeg = ""
    return None


def ffprobe_exe() -> Optional[str]:
    """Resolve ffprobe (optional — the agent falls back to ``ffmpeg -i``)."""

    global _ffprobe
    if _ffprobe is not _UNSET:
        return _ffprobe or None  # type: ignore[return-value]
    for var in ("BEATFORGE_FFPROBE", "FFPROBE"):
        val = os.environ.get(var)
        if val and Path(val).exists():
            _ffprobe = str(Path(val))
            return _ffprobe
    found = shutil.which("ffprobe")
    _ffprobe = found or ""
    return found or None


def require_ffmpeg() -> str:
    """Return the ffmpeg path or raise :class:`ToolchainError`."""

    from .errors import ToolchainError

    exe = ffmpeg_exe()
    if not exe:
        raise ToolchainError(
            "ffmpeg was not found. Install it (e.g. `pip install imageio-ffmpeg`) "
            "or set $BEATFORGE_FFMPEG."
        )
    return exe


def default_output_root(repo_root: Path) -> Path:
    return repo_root / str(DEFAULTS["output_dir"])


def schema_version() -> str:
    return SCHEMA_VERSION
