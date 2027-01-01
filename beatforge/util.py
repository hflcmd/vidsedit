"""Small, dependency-free helpers shared across the pipeline."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from .errors import ToolchainError

LOG = logging.getLogger("beatforge")

_TRUE = {"1", "true", "yes", "y", "on"}
_FALSE = {"0", "false", "no", "n", "off"}


# --- logging -------------------------------------------------------------


def setup_logging(verbose: bool = False, log_file: Optional[os.PathLike[str] | str] = None) -> logging.Logger:
    """Configure the ``beatforge`` logger once.

    Every shell command the agent runs is logged (README §6, sandbox contract);
    *log_file* is the per-job ``job.log``.
    """

    logger = logging.getLogger("beatforge")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    ch = logging.StreamHandler(sys.stderr)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    if log_file:
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)

    return logger


# --- files ---------------------------------------------------------------


def read_text(path: os.PathLike[str] | str, encoding: str = "utf-8") -> str:
    return Path(path).read_text(encoding=encoding, errors="replace")


def write_text(path: os.PathLike[str] | str, text: str, encoding: str = "utf-8") -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding=encoding)
    return p


def ensure_dir(path: os.PathLike[str] | str) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def sha256_file(path: os.PathLike[str] | str, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def dump_json(path: os.PathLike[str] | str, obj: Any, indent: int = 2) -> Path:
    """Write JSON deterministically (sorted keys, trailing newline)."""

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(
        json.dumps(obj, indent=indent, sort_keys=True, default=str, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, p)
    return p


def load_json(path: os.PathLike[str] | str, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


# --- time ----------------------------------------------------------------


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def today_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def human_time(seconds: Optional[float]) -> str:
    if seconds is None:
        return "?"
    seconds = float(seconds)
    m, s = divmod(seconds, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h:d}:{m:02d}:{s:04.1f}"
    return f"{int(m):d}:{s:04.1f}"


def human_bytes(n: Optional[float]) -> str:
    if n is None:
        return "?"
    x = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if x < 1024 or unit == "TB":
            return f"{x:.0f} {unit}" if unit == "B" else f"{x:.1f} {unit}"
        x /= 1024
    return f"{x:.1f} TB"


# --- running commands ----------------------------------------------------


def run(
    args: Sequence[Any],
    timeout: Optional[float] = None,
    cwd: Optional[os.PathLike[str] | str] = None,
    env: Optional[dict[str, str]] = None,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command, capturing output, and log it.

    Raises :class:`ToolchainError` on a missing executable or a timeout, so the
    caller never has to inspect return codes for infrastructure failures.
    """

    cmd = [str(a) for a in args]
    LOG.debug("run: %s", " ".join(cmd))
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise ToolchainError(f"executable not found: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolchainError(
            f"command timed out after {timeout}s: {' '.join(cmd)}"
        ) from exc
    if check and proc.returncode != 0:
        raise ToolchainError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-2000:]}"
        )
    return proc


# --- misc ----------------------------------------------------------------


def parse_resolution(value: str | Sequence[int]) -> tuple[int, int]:
    """Parse ``"1920x1080"`` (or a ``(w, h)`` pair) into integers."""

    if isinstance(value, (tuple, list)) and len(value) == 2:
        return int(value[0]), int(value[1])
    text = str(value).strip().lower().replace(" ", "")
    if "x" not in text:
        raise ValueError(f"resolution must look like 'WIDTHxHEIGHT', got {value!r}")
    w, h = text.split("x", 1)
    return int(w), int(h)


def format_resolution(w: int, h: int) -> str:
    return f"{w}x{h}"


def frame_period(fps: float) -> float:
    return 1.0 / float(fps)


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def to_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def truncate(text: str, limit: int = 4000) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def inside(path: os.PathLike[str] | str, root: os.PathLike[str] | str) -> bool:
    """True when *path* is *root* or lives underneath it (path-safety check)."""

    try:
        p = Path(path).resolve()
        r = Path(root).resolve()
        return p == r or r in p.parents
    except (OSError, ValueError):
        return False


def unique_names(names: Iterable[str]) -> list[str]:
    """Order-preserving de-duplication."""

    seen: set[str] = set()
    out: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out
