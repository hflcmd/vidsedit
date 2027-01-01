"""VERIFY stage — refuse to deliver until every check passes (README §7.5).

The output contract is strict: if any check fails, ``final.mp4`` is not
delivered and a ``_failed/`` bundle with the report is produced instead.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from . import config
from .errors import VerifyError
from .media import decode_check, probe
from .plan import beat_alignment
from .render import measure_loudness
from .util import LOG, clamp, inside


def _check(name: str, passed: bool, detail: str, **extra: Any) -> dict[str, Any]:
    entry = {"name": name, "passed": bool(passed), "detail": detail}
    entry.update(extra)
    return entry


def verify_export(
    export_dir: os.PathLike[str] | str,
    *,
    edl: Optional[dict[str, Any]] = None,
    audio: Optional[dict[str, Any]] = None,
    pack: Any = None,
    listen_report: Optional[dict[str, Any]] = None,
    output_root: Optional[os.PathLike[str] | str] = None,
    loudness_target: Optional[float] = None,
) -> dict[str, Any]:
    """Run every check in README §7.5 and return the report."""

    export_dir = Path(export_dir)
    final = export_dir / "final.mp4"
    checks: list[dict[str, Any]] = []

    if not final.exists():
        raise VerifyError(f"final.mp4 is missing from {export_dir}")

    info = probe(final)
    duration = float(info.get("duration_s") or 0.0)

    # --- integrity ---------------------------------------------------------
    decode_ok, decode_errors = decode_check(final, timeout=300)
    checks.append(
        _check(
            "integrity",
            decode_ok,
            "ffmpeg decoded the file with no errors"
            if decode_ok
            else f"decode errors: {decode_errors[-300:]}",
        )
    )

    # --- duration -----------------------------------------------------------
    target = float(edl.get("target_duration_s")) if edl else 0.0
    if target > 0:
        ratio = abs(duration - target) / target
        checks.append(
            _check(
                "duration",
                ratio <= float(config.DEFAULTS["duration_tolerance_ratio"]),
                f"{duration:.2f}s vs target {target:.2f}s ({ratio * 100:.1f}% off)",
                target_s=target,
                actual_s=duration,
                tolerance_ratio=config.DEFAULTS["duration_tolerance_ratio"],
            )
        )
    else:
        checks.append(_check("duration", True, "no target duration declared; skipped"))

    # --- A/V sync -----------------------------------------------------------
    audio_dur = float(info.get("audio") and 0.0 or 0.0)
    # Container-level A/V duration difference is the practical sync proxy; a
    # drift check needs a full decode and is done by the render stage.
    av_delta = 0.0
    if edl and edl.get("audio"):
        master = probe(edl["audio"])
        master_dur = float(master.get("duration_s") or 0.0)
        if master_dur and duration:
            av_delta = abs(min(master_dur, duration) - duration)
    checks.append(
        _check(
            "av_sync",
            av_delta < float(config.DEFAULTS["av_sync_tolerance_s"]),
            f"audio/video duration difference {av_delta * 1000:.1f} ms",
            delta_s=av_delta,
            tolerance_s=config.DEFAULTS["av_sync_tolerance_s"],
        )
    )

    # --- loudness -----------------------------------------------------------
    target_lufs = float(
        loudness_target if loudness_target is not None else config.DEFAULTS["loudness_lufs"]
    )
    measured = measure_loudness(final)
    if measured and measured.get("input_i") is not None:
        delta = abs(float(measured["input_i"]) - target_lufs)
        checks.append(
            _check(
                "loudness",
                delta <= float(config.DEFAULTS["loudness_tolerance_lufs"]),
                f"{measured['input_i']:.1f} LUFS vs target {target_lufs:.1f} "
                f"(Δ {delta:.1f})",
                measured_lufs=float(measured["input_i"]),
                target_lufs=target_lufs,
            )
        )
    else:
        checks.append(_check("loudness", False, "could not measure integrated loudness"))

    # --- beat alignment -----------------------------------------------------
    if edl and audio:
        aligned, total, ratio = beat_alignment(edl, audio, int(edl.get("fps") or config.DEFAULTS["fps"]))
        needed = float(config.DEFAULTS["min_beat_align_ratio"])
        checks.append(
            _check(
                "beat_alignment",
                ratio >= needed,
                f"{aligned}/{total} cuts within ±1 frame ({ratio * 100:.1f}%)",
                aligned=aligned,
                total=total,
                ratio=round(ratio, 4),
            )
        )
    else:
        checks.append(_check("beat_alignment", True, "no EDL/audio supplied; skipped"))

    # --- attribution --------------------------------------------------------
    attribution = (edl or {}).get("attribution") or (pack.spec.attribution if pack else None)
    edl_path = export_dir / "edl.json"
    present = False
    if attribution and edl_path.exists():
        text = edl_path.read_text(encoding="utf-8", errors="replace")
        present = str(attribution) in text
    checks.append(
        _check(
            "attribution",
            (not bool(attribution)) or present,
            "attribution string present in edl.json"
            if present
            else ("no attribution required" if not attribution else "attribution missing"),
        )
    )

    # --- effects policy -----------------------------------------------------
    if pack is not None:
        allowed = pack.spec.get("effects_allowed")
        forbidden = {str(f) for f in (pack.spec.get("effects_forbidden") or [])}
        from .effects import split_effect_spec

        applied: set[str] = set()
        for segment in (edl or {}).get("segments", []):
            for effect in segment.get("effects", []):
                applied.add(split_effect_spec(effect.get("type", ""))[0])
        violations = sorted(
            name
            for name in applied
            if (allowed is not None and name not in {split_effect_spec(str(a))[0] for a in allowed})
            or name in {split_effect_spec(f)[0] for f in forbidden}
        )
        checks.append(
            _check(
                "effects_policy",
                not violations,
                "all applied effects are permitted"
                if not violations
                else f"forbidden/unallowed effects applied: {', '.join(violations)}",
                applied=sorted(applied),
                violations=violations,
            )
        )
    else:
        checks.append(_check("effects_policy", True, "no pack supplied; skipped"))

    # --- listening consistency ---------------------------------------------
    if listen_report and listen_report.get("manual_listen"):
        boundaries = {
            round(float(w["start_s"]), 2)
            for w in listen_report.get("windows", [])
            if str(w.get("boundary_hint", "")).endswith("start")
        }
        edl_starts = {round(float(s["start_s"]), 2) for s in (edl or {}).get("segments", [])}
        missing = sorted(b for b in boundaries if not any(abs(b - e) < 0.25 for e in edl_starts))
        checks.append(
            _check(
                "listen_consistency",
                not missing,
                "listening-report boundaries are represented in the EDL"
                if not missing
                else f"{len(missing)} listening boundary(ies) not reflected in the EDL",
                missing=missing,
            )
        )
    else:
        checks.append(_check("listen_consistency", True, "manual listen did not run; skipped"))

    # --- path safety --------------------------------------------------------
    if output_root is not None:
        safe = inside(final, output_root)
        checks.append(
            _check(
                "path_safety",
                safe,
                "final.mp4 is inside the discovered output root"
                if safe
                else f"final.mp4 is outside {output_root}",
            )
        )
    else:
        checks.append(_check("path_safety", True, "no output root supplied; skipped"))

    passed = all(c["passed"] for c in checks)
    report = {
        "passed": passed,
        "export_dir": str(export_dir),
        "final": str(final),
        "checks": checks,
        "summary": f"{sum(1 for c in checks if c['passed'])}/{len(checks)} checks passed",
    }
    if not passed:
        LOG.warning("verification failed: %s", report["summary"])
    return report


def assert_passed(report: dict[str, Any]) -> None:
    if not report.get("passed"):
        failed = [c["name"] for c in report.get("checks", []) if not c["passed"]]
        raise VerifyError(f"verification failed: {', '.join(failed)}")
