#!/usr/bin/env python3
"""Run the auditory pass on one track and print ``analysis/listen.json``.

Thin wrapper over :func:`beatforge.listen.run_listen` (README §8, §16).

Usage:
    python scripts/listen.py PATH
"""

from __future__ import annotations

import argparse
import json
import sys

from beatforge.audio_analysis import analyze_audio
from beatforge.listen import run_listen
from beatforge.util import dump_json


def main() -> int:
    parser = argparse.ArgumentParser(description="Beatforge auditory pass")
    parser.add_argument("path")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    audio = analyze_audio(args.path)
    report = run_listen(args.path, audio)
    if args.out:
        dump_json(args.out, report)
        print(f"wrote {args.out}")
    else:
        print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
