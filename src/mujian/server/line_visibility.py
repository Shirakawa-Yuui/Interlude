"""SQL fragment for excluding hidden lines from user-visible line queries."""

from __future__ import annotations


def not_hidden(alias: str = "lines") -> str:
    """Return a correlated anti-join predicate for a `lines` query alias."""
    return f"NOT EXISTS (SELECT 1 FROM hidden_lines h WHERE h.line_uid={alias}.line_uid)"
