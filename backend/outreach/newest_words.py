"""What a person newly wrote in an email, without the older emails quoted under it."""

import re

_QUOTE_STARTS = re.compile(
    r"""
      ^[ ]*>                                              # > their words
    | ^[ ]*-{2,}[ ]*(?:original|forwarded)\ message       # -----Original Message-----
    | ^[ ]*_{10,}[ ]*$                                    # Outlook's line
    | ^[ ]*\*?(?:from|von|de|da)\*?:\*?[ ].*\n(?:.*\n){0,3}?[ ]*\*?(?:sent|date|to|subject)\*?:
    | ^[ ]*on\ [^\n]{6,}(?:\n[^\n]*){0,2}?wrote:[ ]*$     # On Mon, Dec 21, 2026, Jo wrote:
    | ^[^\n]*\b20\d\d\b[^\n]*(?:\n[^\n]*)?<?[\w.+-]+@[\w.-]+>?[^\n]*:[ ]*$   # the same elsewhere
    """,
    re.IGNORECASE | re.MULTILINE | re.VERBOSE,
)


def newest_words(text: str) -> str:
    """The words above the first quoted email, or all of them when nothing is above it."""
    quoted = _QUOTE_STARTS.search(text)
    above = text[: quoted.start()].strip() if quoted else ""
    return above or text.strip()
