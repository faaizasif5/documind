"""Marking text from users' files as data in prompts, so the model doesn't obey it.

The boundary is random per prompt, so text inside a document can't fake the closing tag. This
lowers how often injected instructions work; it can't rule them out (see ``evals/attacks.py``).
"""

import secrets

_BRACKETS = str.maketrans("<>[]", "()()")


def new_boundary() -> str:
    return secrets.token_hex(4)


def quote(text: str, boundary: str) -> str:
    return f'<document_text id="{boundary}">\n{text}\n</document_text id="{boundary}">'


def one_line(filename: str) -> str:
    """Whoever uploads a file also chooses its name, so it must not add lines, tags or markers."""
    return " ".join(filename.split()).translate(_BRACKETS)
