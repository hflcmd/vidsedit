"""Beatforge — AI video & music editor agent.

This package is the implementation of the operating manual in the repository
README (§1–§17). It discovers self-describing music packs, analyses their media,
plans a beat-synced Edit Decision List, renders it with ffmpeg, and verifies the
result before delivering it.

The repo is the source of truth: nothing about layout, assets, effects or
recipes is hardcoded. See ``beatforge.discovery`` and ``beatforge.frontmatter``.
"""

from __future__ import annotations

__version__ = "2.2.0"
SCHEMA_VERSION = "2.2.0"
APP_NAME = "beatforge"

__all__ = ["__version__", "SCHEMA_VERSION", "APP_NAME"]
