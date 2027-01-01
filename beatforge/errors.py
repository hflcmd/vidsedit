"""Exception hierarchy for Beatforge.

Every failure the agent can name is a subclass of :class:`BeatforgeError`, so
callers can catch the whole family. The CLI maps each subtype to a specific
exit code and message (README §14, Guardrails & Failure Modes).
"""

from __future__ import annotations


class BeatforgeError(Exception):
    """Base class for every named Beatforge failure."""


class RepoError(BeatforgeError):
    """The repository could not be read or is not a git repo."""


class DiscoveryError(BeatforgeError):
    """Discovery produced an ambiguous or inconsistent result.

    Raised for the ``Two packs share a pack_id`` case (README §14), which is a
    hard discovery error: neither pack may render until it is resolved.
    """


class PackLocked(BeatforgeError):
    """A pack is locked (``locked: true`` or missing required frontmatter)."""


class AssetMissing(BeatforgeError):
    """A frontmatter path could not be resolved to a real file."""


class PolicyError(BeatforgeError):
    """An operation would violate a hard constraint (license, forbidden effect)."""


class NoMediaError(BeatforgeError):
    """The pack has no media of the required kind (e.g. audio-only pack, video render)."""


class ToolchainError(BeatforgeError):
    """ffmpeg/ffprobe is missing, unusable, or a command failed/timed out."""


class RenderError(BeatforgeError):
    """The render stage failed."""


class VerifyError(BeatforgeError):
    """Verification failed; ``final.mp4`` must not be delivered (README §7.5)."""
