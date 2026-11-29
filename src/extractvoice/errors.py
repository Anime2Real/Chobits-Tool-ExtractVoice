"""Typed errors with contract exit codes."""

from __future__ import annotations


class ExtractVoiceError(Exception):
    """Base class for expected, user-facing failures (exit 1)."""

    exit_code = 1


class ExtractionError(ExtractVoiceError):
    """Runtime I/O or backend failure (exit 1)."""

    exit_code = 1


class DataError(ExtractionError):
    """On-disk data is missing or unreadable (exit 1)."""


class UsageError(ExtractVoiceError):
    """Invalid input or command arguments (exit 2)."""

    exit_code = 2


class MissingExtraError(ExtractVoiceError):
    """An optional dependency or local model is required (exit 3)."""

    exit_code = 3

    def __init__(self, extra: str, packages: str, stage: str):
        self.extra = extra
        self.packages = packages
        self.stage = stage
        super().__init__(
            f"{stage} needs the optional '{extra}' extra ({packages}). "
            f'install: python -m pip install -e ".[{extra}]" '
            f"(or pip install 'extractvoice[{extra}]')"
        )


class ValidationError(ExtractVoiceError):
    """Input, candidate, label, or export consistency failure (exit 4)."""

    exit_code = 4


class ServiceConflictError(ExtractVoiceError):
    """Review service lock/port conflict or user interruption (exit 5)."""

    exit_code = 5
