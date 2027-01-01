#!/usr/bin/env python3
"""Analyze a single audio file and print ``analysis/audio.json``.

Thin wrapper over :func:`beatforge.audio_analysis.analyze_audio`
(README §16, "New detector → implement in scripts/analyze_audio.py").

Usage:
    python scripts/analyze_audio.py PATH [--out analysis/audio.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from beatforge.audio_analysis import analyze_audio
from beatforge.util import dump_json


def main() -> int:
    parser = argparse.ArgumentParser(description="Beatforge audio analysis")
    parser.add_argument("path")
    parser.add_argument("--out", default=None)
    parser.add_argument("--bpm", type=float, default=None, help="declared BPM to verify")
    args = parser.parse_args()

    result = analyze_audio(args.path, declared_bpm=args.bpm)
    if args.out:
        dump_json(args.out, result)
        print(f"wrote {args.out}")
    else:
        print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
