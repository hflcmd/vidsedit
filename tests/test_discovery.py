"""Discovery: pack signals, manifest, edge cases (README §3, §5, §14)."""

from __future__ import annotations

from pathlib import Path

import pytest

from beatforge.discovery import DiscoveryError, discover, find_pack, load_manifest, write_manifest
from beatforge.errors import BeatforgeError
from beatforge.util import dump_json


def test_fixture_pack_discovered(fixture_discovery):
    assert len(fixture_discovery.packs) == 1
    pack = fixture_discovery.packs[0]
    assert pack.pack_id == "fixture-pop"
    assert pack.rel_path == "fixture-pop"
    assert "pack_id" in pack.signals
    assert pack.locked is False
    assert len(pack.video_assets()) == 4
    assert len(pack.audio_assets()) == 1


def test_repo_readme_is_not_a_pack(fixture_discovery):
    assert all(p.rel_path != "." for p in fixture_discovery.packs)


def test_manifest_roundtrip(fixture_discovery, tmp_path: Path):
    import json

    path = tmp_path / "manifest.json"
    write_manifest(fixture_discovery, path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"]
    assert payload["packs"][0]["pack_id"] == "fixture-pop"
    assert payload["discovery"]["signals_used"]["pack_id_frontmatter"] == 1
    assert payload["packs"][0]["assets"]


def test_manifest_default_path(fixture_repo: Path, fixture_discovery):
    path = write_manifest(fixture_discovery)
    assert path == fixture_repo / ".beatforge" / "manifest.json"
    assert path.exists()
    assert load_manifest(fixture_repo)["packs"][0]["pack_id"] == "fixture-pop"


def test_duplicate_pack_id_is_a_discovery_error(fixture_repo: Path, tmp_path: Path):
    import shutil

    shutil.copytree(fixture_repo / "fixture-pop", tmp_path / "copy-a")
    shutil.copytree(fixture_repo / "fixture-pop", tmp_path / "copy-b")
    with pytest.raises(DiscoveryError):
        discover(tmp_path)


def test_unanchored_media_is_reported(tmp_path: Path):
    (tmp_path / "loose").mkdir()
    (tmp_path / "loose" / "clip.mp4").write_bytes(b"x")
    disc = discover(tmp_path)
    assert disc.packs == []
    assert "loose/clip.mp4" in disc.unanchored_media


def test_beatforgeignore_excludes_paths(tmp_path: Path):
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "README.md").write_text("---\npack_id: p\n---\n", encoding="utf-8")
    (tmp_path / "pack" / "a.mp3").write_bytes(b"x")
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "b.mp3").write_bytes(b"x")
    (tmp_path / ".beatforgeignore").write_text("secret/\n", encoding="utf-8")

    disc = discover(tmp_path)
    assert [p.pack_id for p in disc.packs] == ["p"]
    assert disc.unanchored_media == []
    assert disc.ignore_globs == ["secret/"]


def test_find_pack_selectors(fixture_discovery):
    assert find_pack(fixture_discovery, pack="fixture-pop").pack_id == "fixture-pop"
    assert find_pack(fixture_discovery, pack_path="fixture-pop").pack_id == "fixture-pop"
    with pytest.raises(BeatforgeError):
        find_pack(fixture_discovery, pack="does-not-exist")


def test_locked_pack_missing_frontmatter(tmp_path: Path):
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "README.md").write_text("just a note\n", encoding="utf-8")
    (tmp_path / "bare" / "song.mp3").write_bytes(b"x")
    disc = discover(tmp_path)
    assert len(disc.packs) == 1
    pack = disc.packs[0]
    assert pack.locked
    assert pack.signals == ["media_plus_readme"]
    assert any("pack_id" in reason for reason in pack.lock_reasons)


def test_manifest_records_asset_hashes(fixture_repo: Path, fixture_discovery):
    entry = fixture_discovery.to_manifest()["packs"][0]
    audio = [a for a in entry["assets"] if a["group"] == "audio.master"][0]
    assert audio["sha256"] and len(audio["sha256"]) == 64
    assert audio["duration_s"] > 20
