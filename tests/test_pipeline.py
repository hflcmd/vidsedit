"""End-to-end pipeline: analyze → plan → render → verify → export (README §7).

The render is real ffmpeg work, so these tests are marked ``slow`` and skipped
automatically when no ffmpeg is available.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatforge import cli, config

ffmpeg_missing = config.ffmpeg_exe() is None
pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(ffmpeg_missing, reason="ffmpeg is not available"),
]


def test_full_run_delivers_a_verified_export(fixture_repo: Path, tmp_path: Path, capsys):
    out_dir = tmp_path / "exports"
    code = cli.main(
        [
            "--repo",
            str(fixture_repo),
            "run",
            "--pack",
            "fixture-pop",
            "--output-dir",
            str(out_dir),
            "--seed",
            "7",
        ]
    )
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK, captured.err + captured.out

    exports = list(out_dir.iterdir())
    assert len(exports) == 1
    bundle = exports[0]

    # Output contract (README §15).
    for name in ("final.mp4", "edl.json", "manifest.json", "contact_sheet.jpg", "listening_report.json"):
        assert (bundle / name).exists(), name

    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["verify_passed"] is True
    assert manifest["manual_listen"] == "ran"
    assert manifest["license"] == "CC-BY-4.0"
    assert isinstance(manifest["seed"], int)  # derived from job_id + --seed
    assert manifest["target_duration_s"] == pytest.approx(20.0, abs=0.5)
    assert manifest["actual_duration_s"] == pytest.approx(20.0, abs=0.5)
    assert manifest["checks"]
    assert all(check["passed"] for check in manifest["checks"])

    edl = json.loads((bundle / "edl.json").read_text(encoding="utf-8"))
    assert edl["segments"]
    assert edl["sources"]["frame_timing"] == "dsp"
    assert edl["attribution"]

    report = json.loads((bundle / "listening_report.json").read_text(encoding="utf-8"))
    assert report["manual_listen"] is True


def test_full_run_is_deterministic(fixture_repo: Path, tmp_path: Path, capsys):
    """Same seed + same inputs → the same EDL, byte-for-byte."""

    def run_once(tag: str) -> dict:
        out_dir = tmp_path / tag
        code = cli.main(
            [
                "--repo",
                str(fixture_repo),
                "run",
                "--pack",
                "fixture-pop",
                "--output-dir",
                str(out_dir),
                "--seed",
                "42",
            ]
        )
        capsys.readouterr()
        assert code == cli.EXIT_OK
        bundle = next(out_dir.iterdir())
        return json.loads((bundle / "edl.json").read_text(encoding="utf-8"))

    first = run_once("a")
    second = run_once("b")
    assert first["segments"] == second["segments"]


def test_preview_only_watermarks_unlicensed_export(fixture_repo: Path, tmp_path: Path, capsys):
    """A pack with an unknown license cannot be publicly exported (README §14)."""

    readme = fixture_repo / "fixture-pop" / "README.md"
    original = readme.read_text(encoding="utf-8")
    try:
        readme.write_text(original.replace("license: CC-BY-4.0", "license: unknown"), encoding="utf-8")
        out_dir = tmp_path / "exports"
        code = cli.main(
            [
                "--repo",
                str(fixture_repo),
                "run",
                "--pack",
                "fixture-pop",
                "--output-dir",
                str(out_dir),
            ]
        )
        captured = capsys.readouterr()
        assert code == cli.EXIT_POLICY
        assert "POLICY" in captured.err
        assert not out_dir.exists() or not any(out_dir.iterdir())
    finally:
        readme.write_text(original, encoding="utf-8")


def test_verify_command_passes_on_the_export(fixture_repo: Path, tmp_path: Path, capsys):
    out_dir = tmp_path / "exports"
    assert (
        cli.main(
            [
                "--repo",
                str(fixture_repo),
                "run",
                "--pack",
                "fixture-pop",
                "--output-dir",
                str(out_dir),
            ]
        )
        == cli.EXIT_OK
    )
    capsys.readouterr()
    bundle = next(out_dir.iterdir())
    code = cli.main(["verify", "--dir", str(bundle)])
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    assert "checks passed" in captured.out
