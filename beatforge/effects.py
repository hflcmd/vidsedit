"""Effects library (README §10).

Effects are discovered from ``*.effect.json`` files anywhere in the repo; the
classic ``effects/`` folder is a convention, not a requirement. This module
ships the built-in descriptors listed in README §10 and layers discovered
definitions on top (a discovered file with the same name overrides the built-in,
so a pack can re-tune a look without touching the agent).

A descriptor is::

    {
      "name": "pulse_zoom",
      "description": "...",
      "params": {"intensity": {"min": 0, "max": 1, "default": 0.5}},
      "filter": "zoompan=z='1+{zoom}':..."
    }

``{placeholder}`` tokens in ``filter`` are substituted from the normalised
params plus the render context (``width``, ``height``, ``fps``, ``duration_s``,
``seed``). Effects that need randomness take a deterministic ``seed`` derived
from ``job_id + segment_index`` (README §10, Determinism).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Iterable, Optional

from .util import LOG, clamp, load_json

#: Built-in LUT matrices for ``color_grade`` (colorchannelmixer 12-tuple).
LUTS: dict[str, str] = {
    "none": "1:0:0:0:0:1:0:0:0:0:1:0",
    "teal_magenta": "0.90:0.10:0.10:0:0.10:0.90:0.10:0:0.20:0.20:1.00:0",
    "warm": "1.05:0.05:0.00:0:0.05:1.00:0.00:0:0.00:0.05:0.95:0",
    "cool": "0.90:0.05:0.10:0:0.05:0.95:0.10:0:0.10:0.10:1.05:0",
    "mono": "0.299:0.587:0.114:0:0.299:0.587:0.114:0:0.299:0.587:0.114:0",
}


def _p(
    default: Any,
    min_: Any = None,
    max_: Any = None,
    type_: str = "float",
    description: str = "",
) -> dict[str, Any]:
    return {
        "default": default,
        "min": min_,
        "max": max_,
        "type": type_,
        "description": description,
    }


#: Built-in effect descriptors (README §10).
BUILTIN_EFFECTS: dict[str, dict[str, Any]] = {
    "pulse_zoom": {
        "description": "Beat-synced zoom punch that decays over N frames.",
        "params": {
            "intensity": _p(0.5, 0.0, 1.0),
            "decay_frames": _p(4, 1, 12, "int"),
            "on_beat": _p(True, None, None, "bool"),
        },
        "filter": (
            "zoompan=z='1+{zoom}*max(0,1-(on-1)/{decay_frames})'"
            ":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            ":d=1:s={width}x{height}:fps={fps}"
        ),
    },
    "flash": {
        "description": "Two-frame white ramp; the peak lands on the beat frame.",
        "params": {
            "intensity": _p(0.6, 0.0, 1.0),
            "frames": _p(2, 1, 6, "int"),
        },
        "filter": (
            "drawbox=x=0:y=0:w=iw:h=ih:color=white@{alpha}:t=fill"
            ":enable='between(t,0,{flash_s})'"
        ),
    },
    "shake": {
        "description": "Deterministic per-frame translation (±N px).",
        "params": {
            "intensity": _p(0.5, 0.0, 1.0),
            "frequency": _p(18.0, 1.0, 60.0),
        },
        "filter": (
            # Crop then scale back up: the crop shifts the frame, the scale
            # keeps the segment's dimensions identical for concat.
            "crop=iw-{amp}:ih-{amp}"
            ":'{half}+{half}*sin(t*{frequency})'"
            ":'{half}+{half}*cos(t*{frequency})',"
            "scale={width}:{height}"
        ),
    },
    "rgb_split": {
        "description": "Chromatic aberration by channel shift.",
        "params": {"intensity": _p(0.35, 0.0, 1.0)},
        "filter": "chromashift=cbh=-{shift}:crh={shift}",
    },
    "glitch": {
        "description": "Deterministic temporal noise burst (slice-style glitch).",
        "params": {"intensity": _p(0.5, 0.0, 1.0)},
        "filter": "noise=alls={strength}:allf=t+u",
    },
    "whip_pan": {
        "description": "Fast directional blur pan, used on transitions.",
        "params": {"intensity": _p(0.5, 0.0, 1.0)},
        "filter": (
            "convolution=0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0 0 0 0"
        ),
    },
    "color_grade": {
        "description": "LUT matrix plus contrast/saturation.",
        "params": {
            "lut": _p("teal_magenta", None, None, "str"),
            "contrast": _p(1.15, 0.5, 2.0),
            "saturation": _p(1.05, 0.0, 2.0),
        },
        "filter": "eq=contrast={contrast}:saturation={saturation},colorchannelmixer={matrix}",
    },
    "particles": {
        "description": "Deterministic grain/sparkle burst (approximation).",
        "params": {"intensity": _p(0.5, 0.0, 1.0)},
        "filter": "noise=alls={strength}:allf=t+u,format=yuva420p",
    },
    "vignette": {
        "description": "Static vignette.",
        "params": {"angle": _p("PI/4", None, None, "str")},
        "filter": "vignette={angle}",
    },
    "text_overlay": {
        "description": "Caption. Requires effects_allowed and a font asset.",
        "params": {
            "text": _p("", None, None, "str"),
            "font": _p("", None, None, "str"),
            "size": _p(48, 8, 200, "int"),
            "color": _p("white", None, None, "str"),
            "x": _p("(w-text_w)/2", None, None, "str"),
            "y": _p("h-text_h-40", None, None, "str"),
            "box": _p(True, None, None, "bool"),
        },
        "filter": (
            "drawtext=fontfile={font}:text='{text}':fontsize={size}"
            ":fontcolor={color}:x={x}:y={y}:box={box}:boxcolor=black@0.5"
        ),
    },
}


class EffectLibrary:
    """Discovered + built-in effect descriptors with parameter validation."""

    def __init__(
        self,
        repo_root: os.PathLike[str] | str,
        effect_files: Optional[Iterable[str]] = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self._effects: dict[str, dict[str, Any]] = {}
        self._sources: dict[str, str] = {}
        for name, descriptor in BUILTIN_EFFECTS.items():
            self._register(name, descriptor, "builtin")
        for rel in effect_files or []:
            self._load_file(rel)

    # --- registration -------------------------------------------------------

    def _register(self, name: str, descriptor: dict[str, Any], source: str) -> None:
        if "filter" not in descriptor:
            LOG.warning("effect %r has no 'filter'; ignoring", name)
            return
        descriptor = dict(descriptor)
        descriptor.setdefault("params", {})
        descriptor.setdefault("description", "")
        self._effects[name] = descriptor
        self._sources[name] = source

    def _load_file(self, rel: str) -> None:
        path = self.repo_root / rel
        data = load_json(path)
        if not isinstance(data, dict):
            LOG.warning("effect file %s is not a JSON object; ignoring", rel)
            return
        name = data.get("name") or Path(rel).stem
        try:
            self._register(str(name), data, rel)
            LOG.debug("loaded effect %s from %s", name, rel)
        except Exception as exc:
            LOG.warning("could not load effect %s: %s", rel, exc)

    # --- access -------------------------------------------------------------

    def names(self) -> list[str]:
        return sorted(self._effects)

    def has(self, name: str) -> bool:
        return name in self._effects

    def source(self, name: str) -> Optional[str]:
        return self._sources.get(name)

    def get(self, name: str) -> dict[str, Any]:
        return self._effects.get(name)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": n, "source": self._sources.get(n), **self._effects[n]}
            for n in self.names()
        ]

    # --- parameter handling -------------------------------------------------

    def normalize(self, name: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        descriptor = self._effects.get(name)
        if descriptor is None:
            raise KeyError(name)
        params = params or {}
        out: dict[str, Any] = {}
        for key, spec in descriptor["params"].items():
            value = params.get(key, spec.get("default"))
            out[key] = self._coerce(key, value, spec)
        for key, value in params.items():
            if key not in out:
                out[key] = value
        return out

    @staticmethod
    def _coerce(key: str, value: Any, spec: dict[str, Any]) -> Any:
        type_ = spec.get("type", "float")
        if type_ == "int":
            try:
                value = int(round(float(value)))
            except (TypeError, ValueError):
                value = int(spec.get("default", 0))
        elif type_ == "bool":
            from .util import to_bool

            value = to_bool(value, bool(spec.get("default", False)))
        elif type_ == "str":
            value = "" if value is None else str(value)
        else:
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = float(spec.get("default", 0.0))
        lo, hi = spec.get("min"), spec.get("max")
        if lo is not None:
            value = max(type(value)(lo) if not isinstance(value, str) else value, value)
        if hi is not None and not isinstance(value, str):
            value = min(value, type(value)(hi))
        return value

    # --- rendering ----------------------------------------------------------

    def render(self, name: str, params: Optional[dict[str, Any]], ctx: dict[str, Any]) -> str:
        """Return the ffmpeg filter string for *name* with params substituted."""

        descriptor = self._effects.get(name)
        if descriptor is None:
            raise KeyError(name)
        values = self.normalize(name, params)
        values.update({k: v for k, v in ctx.items() if isinstance(v, (int, float, str))})

        # Derived tokens.
        intensity = float(values.get("intensity", 0.5) or 0.0)
        fps = float(ctx.get("fps", 30))
        if "zoom" not in values:
            values["zoom"] = round(0.08 * intensity, 4)
        if "alpha" not in values:
            values["alpha"] = round(clamp(0.35 + 0.55 * intensity, 0.0, 1.0), 4)
        if "flash_s" not in values:
            frames = int(values.get("frames", 2))
            values["flash_s"] = round(frames / fps, 4)
        if "amp" not in values:
            values["amp"] = max(2, int(round(12 * intensity)))
        if "half" not in values:
            values["half"] = round(values["amp"] / 2.0, 4)
        if "shift" not in values:
            values["shift"] = max(1, int(round(8 * intensity)))
        if "strength" not in values:
            values["strength"] = max(1, int(round(20 * intensity)))
        if "matrix" not in values:
            lut = str(values.get("lut", "teal_magenta"))
            values["matrix"] = LUTS.get(lut, LUTS["teal_magenta"])

        try:
            return descriptor["filter"].format(**{k: v for k, v in values.items()})
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError(f"could not render effect {name!r}: {exc}") from exc


def split_effect_spec(spec: str) -> tuple[str, dict[str, Any]]:
    """Split ``"color_grade:teal_magenta"`` into ``("color_grade", {"lut": ...})``."""

    if ":" not in spec:
        return spec.strip(), {}
    name, _, arg = spec.partition(":")
    params: dict[str, Any] = {}
    if arg:
        # Accept either key=value pairs or a single positional value.
        if "=" in arg:
            for part in arg.split(","):
                if "=" in part:
                    key, _, value = part.partition("=")
                    params[key.strip()] = value.strip()
        else:
            params["value"] = arg.strip()
    return name.strip(), params
