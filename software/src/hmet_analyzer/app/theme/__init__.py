"""Single-source design tokens (tokens.json) and their generated QML / Python / QSS forms.

Regenerate with ``python -m hmet_analyzer.app.theme.generate``.
"""

from hmet_analyzer.app.theme.loader import TOKENS_PATH, load_tokens

__all__ = ["TOKENS_PATH", "load_tokens"]
