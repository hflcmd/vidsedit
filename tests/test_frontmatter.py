"""Frontmatter parsing, validation and asset resolution (README §4)."""

from __future__ import annotations

from pathlib import Path

from beatforge.frontmatter import (
    parse_pack_readme,
    resolve_assets,
    split_frontmatter,
    validate_pack,
)


def test_split_frontmatter_roundtrip():
    text = "---\npack_id: x\nlicense: CC0-1.0\n---\n\n# Body\n\nHello\n"
    fm, body = split_frontmatter(text)
    assert "pack_id: x" in fm
    assert body.strip() == "# Body\n\nHello"


def test_split_frontmatter_absent():
    fm, body = split_frontmatter("# Just a note\n")
    assert fm == ""
    assert body.startswith("# Just a note")


def test_split_frontmatter_unterminated():
    fm, body = split_frontmatter("---\npack_id: x\n")
    assert fm == ""
    assert "pack_id" in body


def test_validate_pack_flags_missing_fields(tmp_path: Path):
    readme = tmp_path / "README.md"
    readme.write_text("# no frontmatter\n", encoding="utf-8")
    spec = parse_pack_readme(readme)
    codes = {issue.code for issue in validate_pack(spec)}
    assert "PACK_LOCKED" in codes
    assert spec.pack_id is None
    assert spec.audio_master is None


def test_validate_pack_unknown_license(tmp_path: Path):
    readme = tmp_path / "README.md"
    readme.write_text(
        "---\npack_id: p\nlicense: unknown\naudio:\n  master: a.mp3\n---\n",
        encoding="utf-8",
    )
    spec = parse_pack_readme(readme)
    codes = {issue.code for issue in validate_pack(spec)}
    assert "LICENSE_UNKNOWN" in codes
    assert "PACK_LOCKED" not in codes


def test_validate_pack_rejects_bad_grid(tmp_path: Path):
    readme = tmp_path / "README.md"
    readme.write_text(
        "---\npack_id: p\nlicense: CC0-1.0\naudio:\n  master: a.mp3\nsync:\n  grid: fortnight\n---\n",
        encoding="utf-8",
    )
    spec = parse_pack_readme(readme)
    codes = {issue.code for issue in validate_pack(spec)}
    assert "SCHEMA_WARNING" in codes


def test_resolve_assets_glob_and_pack_root(tmp_path: Path):
    pack = tmp_path / "pack"
    (pack / "video").mkdir(parents=True)
    (pack / "audio").mkdir(parents=True)
    (pack / "audio" / "song.mp3").write_bytes(b"x")
    (pack / "video" / "a.mp4").write_bytes(b"x")
    (pack / "video" / "b.mp4").write_bytes(b"x")
    (pack / "README.md").write_text("---\npack_id: p\n---\n", encoding="utf-8")

    clips = resolve_assets(tmp_path, pack, "video/*.mp4")
    assert {c.path for c in clips} == {"pack/video/a.mp4", "pack/video/b.mp4"}
    assert all(c.resolved_via.startswith("pack_root") for c in clips)

    master = resolve_assets(tmp_path, pack, "audio/song.mp3")
    assert len(master) == 1
    assert master[0].resolved_via == "pack_root"


def test_resolve_assets_missing_returns_empty(tmp_path: Path):
    pack = tmp_path / "pack"
    pack.mkdir()
    assert resolve_assets(tmp_path, pack, "nope/*.mp4") == []


def test_resolve_assets_directory_expands_media(tmp_path: Path):
    pack = tmp_path / "pack"
    (pack / "clips").mkdir(parents=True)
    (pack / "clips" / "one.mp4").write_bytes(b"x")
    (pack / "clips" / "notes.txt").write_text("ignore me", encoding="utf-8")
    found = resolve_assets(tmp_path, pack, "clips")
    assert [c.path for c in found] == ["pack/clips/one.mp4"]
