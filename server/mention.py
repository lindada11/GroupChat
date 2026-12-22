"""@mention parsing.

Extracts ``@member`` references from chat text and strips the sigil so the
agent receives clean text.  Member names may contain letters, digits, hyphens
and underscores (matches the roster's naming rules).
"""

from __future__ import annotations

import re

# @name where name = [A-Za-z0-9_-]+ ; non-greedy on word boundary.
_MENTION = re.compile(r"@([A-Za-z0-9][A-Za-z0-9_-]*)")


def parse_mentions(text: str, known_names: set[str]) -> list[str]:
    """Return the ordered, de-duplicated list of member names @-mentioned."""
    found: list[str] = []
    seen: set[str] = set()
    for m in _MENTION.finditer(text):
        name = m.group(1)
        if name in known_names and name not in seen:
            found.append(name)
            seen.add(name)
    return found


def strip_mentions(text: str) -> str:
    """Remove @-sigils, leaving plain text for the agent prompt."""
    return _MENTION.sub(lambda m: m.group(1), text).strip()
