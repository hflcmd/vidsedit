"""``python -m beatforge`` entry point (README §12, §17)."""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
