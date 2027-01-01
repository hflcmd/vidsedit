"""Command-line interface (README §12).

Every command is a thin wrapper over the pipeline modules; the CLI owns
argument parsing, exit codes and the run/export orchestration only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from . import __version__, config
from .discovery import Discovery, discover, find_pack, load_manifest, write_manifest
from .errors import BeatforgeError, PackLocked, PolicyError, VerifyError
from .util import LOG, dump_json, ensure_dir, load_json, sha256_file, today_str, truncate, utc_now_iso


# --- exit codes ----------------------------------------------------------

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PACK_LOCKED = 2
EXIT_POLICY = 3
EXIT_VERIFY = 4


# --- parser --------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="beatforge",
        description="Beatforge — AI video & music editor agent (see README.md)",
    )
    parser.add_argument("--version", action="version", version=f"beatforge {__version__}")
    parser.add_argument("--repo", default=None, help="repository root (default: auto-detect)")
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    parser.add_argument(
        "--manifest-path",
        default=None,
        help="override the manifest location (README §5)",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="override the output root (README §3.1 step 7)",
    )

    sub = parser.add_subparsers(dest="command")

    def common(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        """Repo/output options accepted both before and after the subcommand."""

        p.add_argument("--repo", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        p.add_argument("--output-dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        p.add_argument("--manifest-path", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        return p

    p = common(sub.add_parser("discover", help="walk the repo and report what was found"))
    p.add_argument("--verbose", action="store_true")

    common(sub.add_parser("index", help="rebuild the discovery manifest"))
    common(sub.add_parser("list", help="list discovered packs and their status"))

    p = common(sub.add_parser("analyze", help="run the ANALYZE stage only"))
    _add_pack_args(p)
    p.add_argument("--force", action="store_true", help="ignore cached analysis")
    p.add_argument("--out", default=None, help="write analysis JSON here")

    p = common(sub.add_parser("listen", help="run the auditory pass and print the report"))
    _add_pack_args(p)

    p = common(sub.add_parser("run", help="full pipeline: analyze → plan → render → verify → export"))
    _add_pack_args(p)
    p.add_argument("--recipe", default=None, help="recipe name or path (README §11)")
    p.add_argument("--dry-run", action="store_true", help="plan only, no render")
    p.add_argument("--no-listen", action="store_true", help="force the DSP-only path")
    p.add_argument("--seed", type=int, default=None, help="deterministic seed")
    p.add_argument("--crf", type=int, default=None)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--preview-only", action="store_true", help="allow an unlicensed watermarked preview")
    p.add_argument("--grid", default=None, choices=config.SYNC_GRIDS)

    p = common(sub.add_parser("render", help="re-render from an existing EDL"))
    p.add_argument("--edl", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--crf", type=int, default=None)
    p.add_argument("--seed", type=int, default=None)

    p = common(sub.add_parser("verify", help="verify an export directory"))
    p.add_argument("--dir", required=True)
    p.add_argument("--json", action="store_true", help="print the report as JSON")

    p = common(sub.add_parser("scaffold", help="propose READMEs for folders with media and no brief"))
    p.add_argument("--dry-run", action="store_true", help="show what would be written (default)")
    p.add_argument("--write", action="store_true", help="actually write the READMEs")

    common(sub.add_parser("effects", help="list the effect library"))

    return parser


def _add_pack_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pack", default=None, help="pack_id")
    parser.add_argument("--pack-path", default=None, help="relative path to a pack root")


# --- helpers -------------------------------------------------------------


def _repo(args: argparse.Namespace) -> Path:
    return Path(args.repo).resolve() if args.repo else config.find_repo_root()


def _discover(args: argparse.Namespace) -> Discovery:
    return discover(
        _repo(args),
        output_dir=args.output_dir,
        manifest_path=args.manifest_path,
        verbose=getattr(args, "verbose", False),
    )


def _audio_path(pack: Any) -> Path:
    assets = pack.audio_assets()
    if not assets:
        raise BeatforgeError(f"pack {pack.pack_id!r} has no resolvable audio")
    return Path(assets[0].abspath)


def _cache_key(path: Path) -> str:
    stat = path.stat()
    return sha256_file(path)[:16] + f"-{stat.st_size}-{int(stat.st_mtime)}"


def _cached(cache_dir: Path, key: str, force: bool, producer) -> Any:
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"{key}.json"
    if target.exists() and not force:
        data = load_json(target)
        if isinstance(data, dict):
            LOG.info("using cached analysis: %s", target)
            return data
    data = producer()
    dump_json(target, data)
    return data


def _tool_versions() -> dict[str, Optional[str]]:
    import platform

    versions: dict[str, Optional[str]] = {
        "python": platform.python_version(),
        "ffmpeg": None,
        "librosa": None,
        "numpy": None,
        "opencv": None,
    }
    exe = config.ffmpeg_exe()
    if exe:
        from .util import run

        proc = run([exe, "-version"])
        first = (proc.stdout or "").splitlines()
        versions["ffmpeg"] = first[0] if first else exe
    for module in ("librosa", "numpy", "cv2"):
        try:
            mod = __import__(module)
            key = {"cv2": "opencv"}.get(module, module)
            versions[key] = getattr(mod, "__version__", None)
        except Exception:
            pass
    return versions


def _revision(output_root: Path, pack_id: str, date: str) -> int:
    ensure_dir(output_root)
    prefix = f"{date}_{pack_id}_v"
    highest = 0
    for entry in output_root.iterdir():
        if not entry.is_dir() or not entry.name.startswith(prefix):
            continue
        suffix = entry.name[len(prefix) :]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return highest + 1


# --- commands ------------------------------------------------------------


def cmd_discover(args: argparse.Namespace) -> int:
    disc = _discover(args)
    print(disc.summary())
    print()
    for pack in disc.packs:
        status = "LOCKED" if pack.locked else "ok"
        print(f"[{status}] {pack.pack_id or '(no pack_id)'}  @ {pack.rel_path}")
        print(f"       license: {pack.spec.license or '-'}  signals: {', '.join(pack.signals) or '-'}")
        if pack.lock_reasons:
            for reason in pack.lock_reasons:
                print(f"       lock: {reason}")
        counts: dict[str, int] = {}
        for group, items in pack.assets.items():
            counts[group] = len(items)
        if counts:
            print(f"       assets: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if disc.unanchored_media:
        print()
        print(f"unanchored media ({len(disc.unanchored_media)}) — not packs until a README is added:")
        for rel in disc.unanchored_media[:20]:
            print(f"  {rel}")
        if len(disc.unanchored_media) > 20:
            print(f"  … and {len(disc.unanchored_media) - 20} more")
    print()
    print(f"effects: {disc.effect_files or 'none'}")
    print(f"recipes: {disc.recipe_files or 'none'}")
    return EXIT_OK


def cmd_index(args: argparse.Namespace) -> int:
    disc = _discover(args)
    path = write_manifest(disc)
    print(f"wrote {path}")
    print(disc.summary())
    return EXIT_OK


def cmd_list(args: argparse.Namespace) -> int:
    disc = _discover(args)
    if not disc.packs:
        print("no packs discovered")
        return EXIT_OK
    for pack in disc.packs:
        flags = []
        if pack.locked:
            flags.append("LOCKED")
        if pack.export_blocked:
            flags.append("LICENSE-UNKNOWN")
        print(
            f"{pack.pack_id or '-':<24} {pack.rel_path:<40} "
            f"{(pack.spec.license or '-'):<16} {' '.join(flags)}"
        )
    return EXIT_OK


def cmd_effects(args: argparse.Namespace) -> int:
    from .effects import EffectLibrary

    disc = _discover(args)
    lib = EffectLibrary(_repo(args), disc.effect_files)
    for entry in lib.describe():
        params = ", ".join(
            f"{name}={spec.get('default')}" for name, spec in entry.get("params", {}).items()
        )
        print(f"{entry['name']:<16} [{entry['source']}] {entry.get('description', '')}")
        if params:
            print(f"{'':<16} params: {params}")
    return EXIT_OK


def cmd_analyze(args: argparse.Namespace) -> int:
    from .audio_analysis import analyze_audio
    from .video_analysis import analyze_clips

    disc = _discover(args)
    pack = find_pack(disc, args.pack, args.pack_path)
    if pack.locked:
        for reason in pack.lock_reasons:
            print(f"locked: {reason}", file=sys.stderr)
        return EXIT_PACK_LOCKED

    audio_path = _audio_path(pack)
    cache_dir = _repo(args) / ".beatforge" / "cache" / "audio"
    audio = _cached(cache_dir, _cache_key(audio_path), args.force, lambda: analyze_audio(audio_path))
    clips = analyze_clips(pack.video_assets())

    payload = {"audio": audio, "clips": clips}
    if args.out:
        dump_json(args.out, payload)
        print(f"wrote {args.out}")
    else:
        print(json.dumps(payload, indent=2, default=str))
    return EXIT_OK


def cmd_listen(args: argparse.Namespace) -> int:
    from .audio_analysis import analyze_audio
    from .listen import run_listen

    disc = _discover(args)
    pack = find_pack(disc, args.pack, args.pack_path)
    audio_path = _audio_path(pack)
    audio = analyze_audio(audio_path)
    report = run_listen(audio_path, audio)
    print(json.dumps(report, indent=2, default=str))
    return EXIT_OK


def cmd_scaffold(args: argparse.Namespace) -> int:
    from .scaffold import scaffold

    disc = _discover(args)
    plans = scaffold(_repo(args), discovery=disc, write=args.write, verbose=True)
    if not plans:
        print("no scaffold candidates — every media folder already has a README")
        return EXIT_OK
    for plan in plans:
        action = "wrote" if plan["written"] else "would write"
        print(f"{action}: {plan['target']}")
    if not args.write:
        print("\n(dry run — pass --write to create these files)")
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    from .verify import assert_passed, verify_export

    export_dir = Path(args.dir).resolve()
    edl = load_json(export_dir / "edl.json")
    manifest = load_json(export_dir / "manifest.json") or {}
    report = verify_export(
        export_dir,
        edl=edl if isinstance(edl, dict) else None,
        output_root=manifest.get("output_root"),
    )
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(f"verify: {report['summary']}")
        for check in report["checks"]:
            mark = "PASS" if check["passed"] else "FAIL"
            print(f"  [{mark}] {check['name']:<18} {check['detail']}")
    if not report["passed"]:
        return EXIT_VERIFY
    return EXIT_OK


def cmd_render(args: argparse.Namespace) -> int:
    from .effects import EffectLibrary
    from .render import render

    edl = load_json(args.edl)
    if not isinstance(edl, dict):
        print(f"could not read EDL: {args.edl}", file=sys.stderr)
        return EXIT_ERROR
    repo = _repo(args)
    lib = EffectLibrary(repo, [])
    out = Path(args.out) if args.out else Path(args.edl).parent / "final.mp4"
    info = render(edl, repo_root=repo, effects=lib, out_path=out, crf=args.crf)
    print(json.dumps({k: v for k, v in info.items() if k != "command"}, indent=2, default=str))
    return EXIT_OK


# --- the full run --------------------------------------------------------


def cmd_run(args: argparse.Namespace) -> int:
    from .audio_analysis import analyze_audio
    from .video_analysis import analyze_clips
    from .contact_sheet import make_beat_overlay, make_contact_sheet
    from .effects import EffectLibrary
    from .listen import run_listen
    from .plan import build_edl
    from .recipes import load_recipe
    from .render import render
    from .verify import verify_export

    disc = _discover(args)
    repo = disc.repo_root
    pack = find_pack(disc, args.pack, args.pack_path)

    if pack.locked:
        for reason in pack.lock_reasons:
            print(f"PACK_LOCKED: {reason}", file=sys.stderr)
        return EXIT_PACK_LOCKED
    if pack.export_blocked and not args.preview_only:
        print(
            f"POLICY: pack {pack.pack_id!r} has license {pack.spec.license!r}; "
            "public export is refused. Re-run with --preview-only for a watermarked preview.",
            file=sys.stderr,
        )
        return EXIT_POLICY

    audio_path = _audio_path(pack)

    # --- ANALYZE -----------------------------------------------------------
    cache_dir = repo / ".beatforge" / "cache" / "audio"
    audio = _cached(cache_dir, _cache_key(audio_path), False, lambda: analyze_audio(audio_path))
    clips = analyze_clips(pack.video_assets()) if pack.video_assets() else []

    # --- auditory pass -----------------------------------------------------
    no_listen = bool(args.no_listen)
    if pack.spec.get("manual_listen") is False:
        no_listen = True
    listen_report: dict[str, Any] = {"manual_listen": False, "skipped_reason": "disabled"}
    if no_listen:
        listen_report = {
            "manual_listen": False,
            "skipped_reason": "disabled (--no-listen or manual_listen: false)",
            "model_version": "listen-v2.1",
        }
    else:
        listen_report = run_listen(audio_path, audio)

    # --- PLAN --------------------------------------------------------------
    recipe_spec = args.recipe or pack.spec.get("output.recipe")
    recipe = load_recipe(repo, disc.recipe_files, recipe_spec, pack.spec.pack_root)
    effects = EffectLibrary(repo, disc.effect_files)

    date = today_str()
    rev = _revision(disc.output_root, pack.pack_id or "pack", date)
    job_id = f"{date}_{pack.pack_id}_v{rev}"

    try:
        edl = build_edl(
            pack,
            audio,
            listen_report=listen_report,
            recipe=recipe,
            effects=effects,
            job_id=job_id,
            seed=args.seed,
            grid_override=args.grid,
        )
    except BeatforgeError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    edl["created_at"] = utc_now_iso()

    if args.dry_run:
        aligned, total, ratio = _alignment(edl, audio)
        print(f"job: {job_id}")
        print(f"pack: {pack.pack_id} @ {pack.rel_path}")
        print(f"grid: {edl['grid']}  density: {edl['cut_density']}  segments: {len(edl['segments'])}")
        print(f"target: {edl['target_duration_s']:.2f}s  beats aligned: {aligned}/{total} ({ratio * 100:.1f}%)")
        print(f"listen: {'ran' if listen_report.get('manual_listen') else listen_report.get('skipped_reason')}")
        print(f"effects library: {len(edl['effects_library'])} effect(s)")
        print("(dry run — nothing rendered)")
        print(json.dumps(edl, indent=2, default=str))
        return EXIT_OK

    # --- EXPORT ------------------------------------------------------------
    export_dir = disc.output_root / job_id
    ensure_dir(export_dir)
    analysis_dir = export_dir / "analysis"
    ensure_dir(analysis_dir)
    dump_json(analysis_dir / "audio.json", audio)
    dump_json(analysis_dir / "clips.json", clips)
    dump_json(export_dir / "edl.json", edl)
    if listen_report.get("manual_listen"):
        dump_json(export_dir / "listening_report.json", listen_report)

    final = export_dir / "final.mp4"
    watermark = "PREVIEW — NOT LICENSED FOR PUBLIC USE" if args.preview_only else None
    try:
        render_info = render(
            edl,
            repo_root=repo,
            audio_path=audio_path,
            out_path=final,
            effects=effects,
            crf=args.crf,
            timeout=recipe.get("render_timeout_s") if recipe.get("render_timeout_s") else None,
            work_dir=export_dir / "_work",
            watermark=watermark,
        )
    except BeatforgeError as exc:
        failed = export_dir / "_failed"
        ensure_dir(failed)
        dump_json(failed / "error.json", {"error": str(exc), "stage": "render", "job_id": job_id})
        print(f"RENDER FAILED: {exc}", file=sys.stderr)
        print(f"partial artifacts: {failed}")
        return EXIT_ERROR

    # --- review copies -----------------------------------------------------
    try:
        make_contact_sheet(final, export_dir / "contact_sheet.jpg")
    except BeatforgeError as exc:
        LOG.warning("contact sheet failed: %s", exc)
    try:
        make_beat_overlay(final, export_dir / "beat_overlay.mp4", audio.get("beats_s") or [], fps=edl["fps"])
    except BeatforgeError as exc:
        LOG.warning("beat overlay failed: %s", exc)

    # --- VERIFY ------------------------------------------------------------
    report = verify_export(
        export_dir,
        edl=edl,
        audio=audio,
        pack=pack,
        listen_report=listen_report,
        output_root=disc.output_root,
        loudness_target=recipe.get("loudness_lufs"),
    )
    if not report["passed"]:
        failed = export_dir / "_failed"
        ensure_dir(failed)
        dump_json(failed / "verify.json", report)
        # The output contract forbids delivering final.mp4 on failure.
        failed_final = failed / "final.mp4"
        try:
            final.replace(failed_final)
        except OSError as exc:
            LOG.warning("could not move failed render: %s", exc)
        print(f"VERIFY FAILED: {report['summary']}", file=sys.stderr)
        for check in report["checks"]:
            if not check["passed"]:
                print(f"  [FAIL] {check['name']}: {check['detail']}", file=sys.stderr)
        print(f"report: {failed / 'verify.json'}")
        return EXIT_VERIFY

    # --- MANIFEST ----------------------------------------------------------
    manifest = {
        "job_id": job_id,
        "generated_at": utc_now_iso(),
        "schema_version": config.schema_version(),
        "repo_commit": disc.repo_commit,
        "pack_id": pack.pack_id,
        "pack_root": pack.rel_path,
        "license": pack.spec.license,
        "attribution": pack.spec.attribution,
        "title": pack.spec.title,
        "recipe": recipe.get("name"),
        "seed": edl["seed"],
        "grid": edl["grid"],
        "cut_density": edl["cut_density"],
        "fps": edl["fps"],
        "resolution": edl["resolution"],
        "target_duration_s": edl["target_duration_s"],
        "actual_duration_s": render_info.get("duration_s"),
        "manual_listen": "ran" if listen_report.get("manual_listen") else "skipped",
        "manual_listen_reason": None if listen_report.get("manual_listen") else listen_report.get("skipped_reason"),
        "listen_model_version": listen_report.get("model_version"),
        "listen_method": listen_report.get("method"),
        "listen_gate": listen_report.get("gate"),
        "music_confidence": audio.get("music_confidence"),
        "bpm": audio.get("bpm"),
        "bpm_confidence": audio.get("bpm_confidence"),
        "bpm_discrepancy_pct": audio.get("bpm_discrepancy_pct"),
        "needs_review": edl.get("needs_review", False),
        "preview_only": bool(args.preview_only),
        "checks": report["checks"],
        "verify_passed": report["passed"],
        "output_root": str(disc.output_root),
        "output_dir": str(export_dir),
        "outputs": {
            "final": "final.mp4",
            "edl": "edl.json",
            "manifest": "manifest.json",
            "contact_sheet": "contact_sheet.jpg",
            "beat_overlay": "beat_overlay.mp4",
            "listening_report": "listening_report.json" if listen_report.get("manual_listen") else None,
        },
        "discovery": {
            "pack_signals": pack.signals,
            "effect_files": disc.effect_files,
            "recipe_files": disc.recipe_files,
            "output_root_source": disc.output_root_source,
            "signals_used": disc.signals_used,
        },
        "tool_versions": _tool_versions(),
        "render": {
            "loudness_filter": render_info.get("loudness_filter"),
            "loudness_measured_input": render_info.get("loudness_measured_input"),
            "bytes": render_info.get("bytes"),
        },
        "assets": [
            {"path": a.path, "sha256": None, "resolved_via": a.resolved_via}
            for a in pack.all_assets()
        ],
        "log_path": str(export_dir / "_work" / "render.log"),
    }
    dump_json(export_dir / "manifest.json", manifest)

    print(f"job: {job_id}")
    print(f"pack: {pack.pack_id} @ {pack.rel_path}")
    print(f"duration: {render_info.get('duration_s')}s (target {edl['target_duration_s']}s)")
    print(f"verify: {report['summary']}")
    print(f"manual listen: {'ran' if listen_report.get('manual_listen') else listen_report.get('skipped_reason')}")
    print(f"export: {export_dir}")
    return EXIT_OK


def _alignment(edl: dict[str, Any], audio: dict[str, Any]) -> tuple[int, int, float]:
    from .plan import beat_alignment

    return beat_alignment(edl, audio, int(edl.get("fps") or config.DEFAULTS["fps"]))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return EXIT_OK

    from .util import setup_logging

    setup_logging(verbose=getattr(args, "verbose", False))

    handlers = {
        "discover": cmd_discover,
        "index": cmd_index,
        "list": cmd_list,
        "effects": cmd_effects,
        "analyze": cmd_analyze,
        "listen": cmd_listen,
        "scaffold": cmd_scaffold,
        "verify": cmd_verify,
        "render": cmd_render,
        "run": cmd_run,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return EXIT_OK

    try:
        return handler(args)
    except PackLocked as exc:
        print(f"PACK_LOCKED: {exc}", file=sys.stderr)
        return EXIT_PACK_LOCKED
    except PolicyError as exc:
        print(f"POLICY: {exc}", file=sys.stderr)
        return EXIT_POLICY
    except VerifyError as exc:
        print(f"VERIFY: {exc}", file=sys.stderr)
        return EXIT_VERIFY
    except BeatforgeError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
