"""anvil_lang: the anvil study language (units, expressions, chemistry, materials), shared by the
anvil engine and anvil-motion."""

from __future__ import annotations

__version__ = "0.1.0"

from .cli import main
from .expr import StudyError
from .lint import Finding, LintError, lint

__all__ = [
    "Finding",
    "LintError",
    "StudyError",
    "__version__",
    "lint",
    "main",
]
