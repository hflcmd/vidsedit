#!/usr/bin/env python3
"""Build an EDL from an existing analysis bundle (README §7.3).

Usage:
    python scripts/plan_edit.py --pack-id PACK --audio analysis/audio.json \
        --clips analysis/clips.json --job-id JOB [--listen analysis/listen.json] \
        --out edl.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from beatforge.discovery import discover, find_pack
from beatforge.effects import EffectLibrary
from beatforge.plan import build_edl
from beatforge.recipes import load_recipe
from beatforge.util import dump_json, load_json


def main() -> int:
    parser = argparse.ArgumentParser(description="Beatforge planning")
    parser.add_argument("--repo", default=None)
    parser.add_argument("--pack", dest="pack_id", default=None)
    parser.add_argument("--pack-path", default=None)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--clips", default=None)
    parser.add_argument("--listen", default=None)
    parser.add_argument("--recipe", default=None)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    disc = discover(args.repo)
    pack = find_pack(disc, args.pack_id, args.pack_path)
    if pack.locked:
        raise SystemExit(f"PACK_LOCKED: {pack.lock_reasons}")

    audio = load_json(args.audio) or {}
    listen = load_json(args.listen) or {"manual_listen": False}
    recipe = load_recipe(disc.repo_root, disc.recipe_files, args.recipe, pack.spec.pack_root)
    effects = EffectLibrary(disc.repo_root, disc.effect_files)

    edl = build_edl(
        pack,
        audio,
        listen_report=listen,
        recipe=recipe,
        effects=effects,
        job_id=args.job_id,
        seed=args.seed,
    )
    dump_json(args.out, edl)
    print(f"wrote {args.out} ({len(edl['segments'])} segments, grid={edl['grid']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
