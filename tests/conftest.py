"""Shared test fixtures.

The synthetic pack is built once per session (it shells out to ffmpeg) and
every test that needs a repo reuses it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixture_pack import build  # noqa: E402


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "slow: end-to-end render tests (ffmpeg)")


@pytest.fixture(scope="session")
def fixture_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("beatforge-fixture") / "repo"
    return build(root)


@pytest.fixture(scope="session")
def fixture_discovery(fixture_repo: Path):
    from beatforge.discovery import discover

    return discover(fixture_repo)
