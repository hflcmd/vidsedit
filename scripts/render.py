#!/usr/bin/env python3
"""Render an EDL (README §7.4).

Usage:
    python scripts/render.py --edl edl.json [--out final.mp4] [--crf 18]
"""

from __future__ import annotations

import argparse
import json
import sys

from beatforge.effects import EffectLibrary
from beatforge.render import render
from beatforge.util import load_json


def main() -> int:
    parser = argparse.ArgumentParser(description="Beatforge renderer")
    parser.add_argument("--edl", required=True)
    parser.add_argument("--out", default=None)
    parser.add_argument("--crf", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args()

    edl = load_json(args.edl)
    if not isinstance(edl, dict):
        raise SystemExit(f"could not read EDL: {args.edl}")

    info = render(edl, effects=EffectLibrary('.', []), out_path=args.out, crf=args.crf)
    print(json.dumps({k: v for k, v in info.items() if k != "command"}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
