"""CLI surface (README §12)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatforge import cli


def run(argv: list[str]) -> int:
    return cli.main(argv)


def test_discover_command(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "discover"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "fixture-pop" in out
    assert "output root" in out


def test_list_command(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "list"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "fixture-pop" in out
    assert "CC-BY-4.0" in out


def test_index_command(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "index"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert (fixture_repo / ".beatforge" / "manifest.json").exists()
    assert "wrote" in out


def test_effects_command(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "effects"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "pulse_zoom" in out
    assert "builtin" in out


def test_scaffold_dry_run_is_default(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "scaffold"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "dry run" in out
    # The fixture pack already has a README, so nothing should be written.
    assert not (fixture_repo / "recipes" / "README.md").exists()


def test_scaffold_finds_unanchored_media(fixture_repo: Path, capsys):
    (fixture_repo / "loose").mkdir(exist_ok=True)
    (fixture_repo / "loose" / "clip.mp4").write_bytes(b"x")
    try:
        code = run(["--repo", str(fixture_repo), "scaffold"])
        out = capsys.readouterr().out
        assert code == cli.EXIT_OK
        assert "loose" in out
        assert not (fixture_repo / "loose" / "README.md").exists()
    finally:
        (fixture_repo / "loose" / "clip.mp4").unlink()
        if (fixture_repo / "loose").exists():
            (fixture_repo / "loose").rmdir()


def test_locked_pack_returns_specific_exit_code(tmp_path: Path, capsys):
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "README.md").write_text("note\n", encoding="utf-8")
    (tmp_path / "bare" / "a.mp3").write_bytes(b"x")
    code = run(["--repo", str(tmp_path), "run", "--pack", "bare"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_PACK_LOCKED
    assert "PACK_LOCKED" in captured.err


def test_unknown_pack_is_an_error(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "run", "--pack", "nope"])
    assert code == cli.EXIT_ERROR
    assert "no discovered pack" in capsys.readouterr().err


def test_analyze_command(fixture_repo: Path, capsys):
    code = run(["--repo", str(fixture_repo), "analyze", "--pack", "fixture-pop"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    payload = json.loads(out[out.index("{") :])
    assert payload["audio"]["bpm"] > 0
    assert len(payload["clips"]) == 4


def test_verify_command_on_missing_dir(tmp_path: Path):
    code = run(["verify", "--dir", str(tmp_path / "nope")])
    assert code == cli.EXIT_VERIFY


def test_no_command_prints_help(capsys):
    assert run([]) == cli.EXIT_OK
    assert "usage" in capsys.readouterr().out.lower()
