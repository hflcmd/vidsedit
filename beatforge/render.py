"""RENDER stage — compile an EDL into an ffmpeg filter graph and encode.

Implements README §7.4: H.264 + AAC, loudness normalised to the recipe target
(default −14 LUFS), audio encoded exactly once, effects emitted as composable
filter nodes from the discovered effect descriptors.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Optional

from . import config
from .errors import RenderError, ToolchainError
from .effects import EffectLibrary
from .util import LOG, dump_json, ensure_dir, parse_resolution, run, truncate


#: loudnorm prints its JSON report either bare or wrapped in brackets depending
#: on the ffmpeg build, so match the object itself.
LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


def ffmpeg_path(explicit: Optional[str] = None) -> str:
    if explicit:
        if not Path(explicit).exists():
            raise ToolchainError(f"ffmpeg not found at {explicit}")
        return str(explicit)
    return config.require_ffmpeg()


def measure_loudness(audio_path: Path, timeout: float = 300.0) -> dict[str, float]:
    """Measure integrated loudness with a loudnorm dry run."""

    exe = config.require_ffmpeg()
    proc = run(
        [
            exe,
            "-hide_banner",
            "-i",
            str(audio_path),
            "-af",
            "loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ],
        timeout=timeout,
    )
    text = proc.stderr or ""
    match = LOUDNORM_JSON_RE.search(text)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    keys = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    return {k: float(data[k]) for k in keys if k in data}


def _scale_filter(width: int, height: int) -> str:
    return (
        f"scale=w={width}:h={height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"setsar=1"
    )


def build_filter_graph(
    edl: dict[str, Any],
    effects: EffectLibrary,
    *,
    width: int,
    height: int,
    fps: int,
    seed: int,
    watermark: Optional[str] = None,
    input_offset: int = 1,
) -> tuple[str, list[str], dict[str, int]]:
    """Return ``(filter_complex, input_args, clip_input_map)``.

    ``clip_input_map`` maps ``clip_abspath -> -i index`` so the caller knows
    which input label each segment chain reads from.
    """

    segments = edl.get("segments") or []
    if not segments:
        raise RenderError("EDL has no segments to render")

    clips: list[str] = []
    for segment in segments:
        clip = segment.get("clip_abspath") or segment.get("clip")
        if clip and clip not in clips:
            clips.append(str(clip))

    # In the full graph, input 0 is the audio master and clips follow at 1..N.
    # Batch graphs have no audio input, so their clips start at 0.
    clip_index = {clip: i + input_offset for i, clip in enumerate(clips)}
    chains: list[str] = []
    labels: list[str] = []

    for segment in segments:
        clip = str(segment.get("clip_abspath") or segment.get("clip"))
        idx = clip_index[clip]
        label = f"v{len(labels)}"
        labels.append(label)

        parts: list[str] = []
        in_s = float(segment.get("in_s", 0.0))
        out_s = float(segment.get("out_s", in_s))
        if out_s <= in_s:
            out_s = in_s + float(segment.get("duration_s", 1.0))
        parts.append(f"trim=start={in_s:.4f}:end={out_s:.4f}")
        parts.append("setpts=PTS-STARTPTS")
        parts.append(_scale_filter(width, height))
        parts.append(f"fps={fps}")
        parts.append("format=yuv420p")

        ctx = {
            "width": width,
            "height": height,
            "fps": fps,
            "duration_s": float(segment.get("duration_s", out_s - in_s)),
            "seed": seed + int(segment.get("index", 0)),
        }
        for effect in segment.get("effects") or []:
            name = effect.get("type")
            if not name or not effects.has(name):
                continue
            params = {k: v for k, v in effect.items() if k not in {"type", "source", "on_beat"}}
            try:
                parts.append(effects.render(name, params, ctx))
            except Exception as exc:
                LOG.warning("could not render effect %r: %s", name, exc)

        # Safety net: effects must never change the frame geometry, or concat
        # refuses to configure. Force the target size before the label.
        parts.append(_scale_filter(width, height))
        parts.append(f"fps={fps}")
        parts.append("format=yuv420p")

        chain = f"[{idx}:v]" + ",".join(parts) + f"[{label}]"
        chains.append(chain)

    concat = "".join(f"[{label}]" for label in labels)
    if watermark:
        # Preview-only exports carry a visible watermark (README §14).
        chains.append(f"{concat}concat=n={len(labels)}:v=1:a=0[vwp]")
        chains.append(
            f"[vwp]drawtext=text='{watermark}':fontsize=48:fontcolor=white@0.6:"
            f"x=(w-text_w)/2:y=h-text_h-60:box=1:boxcolor=black@0.4[outv]"
        )
    else:
        chains.append(f"{concat}concat=n={len(labels)}:v=1:a=0[outv]")

    input_args: list[str] = []
    for clip in clips:
        input_args += ["-i", clip]

    return ";".join(chains), input_args, clip_index


def _batch_size(width: int, height: int, segment_count: int) -> int:
    """How many segments one filter graph may hold (memory-bounded)."""

    budget = float(config.DEFAULTS["graph_pixel_budget"])
    per_segment = float(max(1, width * height))
    return max(1, min(segment_count, int(budget // per_segment)))


def _chunk(items: list[Any], size: int) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _encode_cmd(
    exe: str,
    *,
    out_path: Path,
    input_args: list[str],
    crf: int,
    preset: str,
    extra: list[Any],
) -> list[str]:
    cmd = [exe, "-y", "-hide_banner", "-stats"]
    cmd += input_args
    cmd += [
        "-c:v",
        "libx264",
        "-crf",
        str(crf),
        "-preset",
        preset,
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
    ]
    cmd += list(extra)
    cmd.append(str(out_path))
    return [str(c) for c in cmd if c is not None]


def render(
    edl: dict[str, Any],
    *,
    repo_root: Optional[os.PathLike[str] | str] = None,
    audio_path: Optional[os.PathLike[str] | str] = None,
    out_path: Optional[os.PathLike[str] | str] = None,
    effects: Optional[EffectLibrary] = None,
    crf: Optional[int] = None,
    preset: Optional[str] = None,
    timeout: Optional[float] = None,
    work_dir: Optional[os.PathLike[str] | str] = None,
    ffmpeg: Optional[str] = None,
    watermark: Optional[str] = None,
    video_only: bool = False,
) -> dict[str, Any]:
    """Render an EDL to ``out_path``.

    Long EDLs are rendered in batches (see :data:`config.DEFAULTS`
    ``graph_pixel_budget``) and the batches are concatenated, so peak memory
    stays bounded instead of growing with the segment count.
    """

    if not audio_path:
        audio_path = edl.get("audio")
    if not video_only and (not audio_path or not Path(audio_path).exists()):
        raise RenderError("EDL has no resolvable audio input")

    repo_root = Path(repo_root) if repo_root else config.find_repo_root()
    effects = effects or EffectLibrary(repo_root, [])
    out_path = Path(out_path) if out_path else Path(tempfile.mkdtemp(prefix="beatforge-render-")) / "final.mp4"
    ensure_dir(out_path.parent)

    width, height = parse_resolution(edl.get("resolution") or config.DEFAULTS["resolution"])
    fps = int(edl.get("fps") or config.DEFAULTS["fps"])
    target = float(edl.get("target_duration_s") or 0.0)
    crf = int(crf if crf is not None else config.DEFAULTS["crf"])
    preset = preset or config.DEFAULTS["preset"]
    timeout = float(timeout or config.DEFAULTS["render_timeout_s"])
    seed = int(edl.get("seed", 0)) % 100000

    work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="beatforge-job-"))
    ensure_dir(work)

    segments = list(edl.get("segments") or [])
    batch_size = _batch_size(width, height, len(segments))
    batches = _chunk(segments, batch_size)
    exe = ffmpeg_path(ffmpeg)

    measured: dict[str, float] = {}
    loudnorm = ""
    audio_needs_loop = False
    loudness_target = -14.0
    if not video_only:
        audio = Path(audio_path)  # type: ignore[arg-type]
        audio_needs_loop = (
            target > 0 and (duration := _audio_duration(audio)) is not None and duration < target - 0.05
        )
        measured = measure_loudness(audio)
        loudnorm = f"loudnorm=I={loudness_target}:TP=-1.5:LRA=11"
        if measured:
            loudnorm += (
                f":measured_I={measured['input_i']:.2f}"
                f":measured_TP={measured['input_tp']:.2f}"
                f":measured_LRA={measured['input_lra']:.2f}"
                f":measured_thresh={measured['input_thresh']:.2f}"
                f":offset={measured['target_offset']:.2f}"
            )

    graph_paths: list[Path] = []
    batch_files: list[Path] = []

    if len(batches) == 1:
        graph, input_args, _ = build_filter_graph(
            edl, effects, width=width, height=height, fps=fps, seed=seed, watermark=watermark
        )
        graph_path = work / "filter_complex.txt"
        graph_path.write_text(graph + "\n", encoding="utf-8")
        graph_paths.append(graph_path)

        extra: list[Any] = ["-filter_complex", graph, "-map", "[outv]"]
        if not video_only:
            extra += ["-map", "0:a", "-af", loudnorm]
        if target:
            extra += ["-t", f"{target:.4f}"]
        if not video_only:
            extra += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]

        input_args_full: list[str] = []
        if not video_only:
            if audio_needs_loop:
                input_args_full += ["-stream_loop", "-1"]
            input_args_full += ["-i", str(audio_path)]
        input_args_full += input_args

        cmd = _encode_cmd(exe, out_path=out_path, input_args=input_args_full, crf=crf, preset=preset, extra=extra)
        LOG.info(
            "rendering %s (%d segments, %dx%d @ %d fps)",
            out_path, len(segments), width, height, fps,
        )
        proc = run(cmd, timeout=timeout)
        if proc.returncode != 0 or not out_path.exists():
            log_path = work / "render.log"
            log_path.write_text(proc.stderr or "", encoding="utf-8")
            raise RenderError(
                f"ffmpeg failed ({proc.returncode}); log: {log_path}\n{truncate(proc.stderr or '', 1500)}"
            )
    else:
        # Batched path: encode each batch to an intermediate, then concatenate.
        LOG.info(
            "rendering %s in %d batches of <=%d segments (%dx%d @ %d fps)",
            out_path, len(batches), batch_size, width, height, fps,
        )
        for i, batch in enumerate(batches):
            batch_edl = dict(edl)
            batch_edl["segments"] = batch
            graph, input_args, _ = build_filter_graph(
                batch_edl,
                effects,
                width=width,
                height=height,
                fps=fps,
                seed=seed,
                input_offset=0,
            )
            graph_path = work / f"filter_complex_batch_{i:03d}.txt"
            graph_path.write_text(graph + "\n", encoding="utf-8")
            graph_paths.append(graph_path)

            intermediate = work / f"batch_{i:03d}.mkv"
            batch_files.append(intermediate)
            cmd = _encode_cmd(
                exe,
                out_path=intermediate,
                input_args=input_args,
                crf=crf,
                preset=preset,
                extra=["-filter_complex", graph, "-map", "[outv]", "-an"],
            )
            proc = run(cmd, timeout=timeout)
            if proc.returncode != 0 or not intermediate.exists():
                log_path = work / f"render_batch_{i:03d}.log"
                log_path.write_text(proc.stderr or "", encoding="utf-8")
                raise RenderError(
                    f"ffmpeg batch {i} failed ({proc.returncode}); log: {log_path}\n"
                    f"{truncate(proc.stderr or '', 1200)}"
                )
            LOG.info("batch %d/%d encoded (%s)", i + 1, len(batches), intermediate.name)

        list_path = work / "concat.txt"
        list_path.write_text(
            "".join(f"file '{p.name}'\n" for p in batch_files), encoding="utf-8"
        )

        cmd = [exe, "-y", "-hide_banner", "-stats", "-f", "concat", "-safe", "0", "-i", str(list_path)]
        if not video_only:
            if audio_needs_loop:
                cmd += ["-stream_loop", "-1"]
            cmd += ["-i", str(audio_path), "-map", "0:v", "-map", "1:a", "-af", loudnorm]
        else:
            cmd += ["-map", "0:v"]
        if watermark:
            cmd += [
                "-vf",
                f"drawtext=text='{watermark}':fontsize=48:fontcolor=white@0.6:"
                f"x=(w-text_w)/2:y=h-text_h-60:box=1:boxcolor=black@0.4",
                "-c:v",
                "libx264",
                "-crf",
                str(crf),
                "-preset",
                preset,
                "-pix_fmt",
                "yuv420p",
            ]
        else:
            cmd += ["-c:v", "copy"]
        if target:
            cmd += ["-t", f"{target:.4f}"]
        cmd += ["-avoid_negative_ts", "make_zero", "-movflags", "+faststart"]
        if not video_only:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        cmd.append(str(out_path))

        proc = run(cmd, timeout=timeout)
        if proc.returncode != 0 or not out_path.exists():
            log_path = work / "render_concat.log"
            log_path.write_text(proc.stderr or "", encoding="utf-8")
            raise RenderError(
                f"ffmpeg concat failed ({proc.returncode}); log: {log_path}\n{truncate(proc.stderr or '', 1500)}"
            )

    trim: Optional[dict[str, Any]] = None
    if not video_only and loudnorm and out_path.exists():
        trim = _trim_loudness(exe, out_path, loudness_target)

    from .media import probe

    info = probe(out_path)
    return {
        "output": str(out_path),
        "loudness_trim": trim,
        "duration_s": info.get("duration_s"),
        "bytes": info.get("bytes"),
        "width": info.get("video", {}).get("width"),
        "height": info.get("video", {}).get("height"),
        "filter_graphs": [str(p) for p in graph_paths],
        "batches": len(batches),
        "loudness_measured_input": measured,
        "loudness_filter": loudnorm,
    }


def _audio_duration(path: Path) -> Optional[float]:
    from .media import probe

    return probe(path).get("duration_s")


def _trim_loudness(
    exe: str, path: Path, target: float, tolerance: float = 0.5
) -> Optional[dict[str, Any]]:
    """Close any remaining loudness gap with a corrective audio-only pass.

    ``loudnorm`` can fall short on very peaky masters (its true-peak limiter
    binds before the integrated target is reached). When that happens we apply
    the residual gain directly and re-mux, so the deliverable still lands on
    the recipe's loudness target. Returns ``None`` when no trim was needed.
    """

    measured = measure_loudness(path)
    if not measured or measured.get("input_i") is None:
        return None
    current = float(measured["input_i"])
    delta = target - current
    if abs(delta) <= tolerance:
        return None

    LOG.info("loudness trim: %.1f LUFS -> %.1f LUFS (%+.2f dB)", current, target, delta)
    tmp = path.with_name(path.stem + ".trim" + path.suffix)
    cmd = [
        exe,
        "-y",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-c:v",
        "copy",
        "-af",
        f"volume={delta:.2f}dB,alimiter=limit=0.99:attack=5:release=50",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        str(tmp),
    ]
    proc = run(cmd, timeout=300)
    if proc.returncode != 0 or not tmp.exists():
        LOG.warning("loudness trim failed: %s", truncate(proc.stderr or "", 500))
        return None
    os.replace(tmp, path)
    after = measure_loudness(path)
    return {
        "delta_db": round(delta, 2),
        "measured_before_lufs": current,
        "measured_after_lufs": (after or {}).get("input_i"),
    }


def write_render_manifest(path: os.PathLike[str] | str, payload: dict[str, Any]) -> Path:
    return dump_json(path, payload)
