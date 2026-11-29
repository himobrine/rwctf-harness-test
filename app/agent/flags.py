from __future__ import annotations

import re

# Flag bodies that appear in statements, templates and handouts rather than in
# a solved challenge.  Keep this list narrow: real flags are often short, so
# only reject values that are unambiguously placeholders.
_PLACEHOLDER_INNER = re.compile(
    r"(?:"
    r"\.{2,}"          # ...
    r"|…+"             # unicode ellipsis
    r"|<[^>]*>"        # <flag>
    r"|\[[^\]]*\]"     # [flag]
    r"|\{[^{}]*\}"     # {flag}
    r"|x{4,}"          # xxxx
    r"|example|changeme|your[_ -]?flag|placeholder|redacted|test|demo|sample"
    r")",
    re.IGNORECASE,
)


def is_placeholder_flag(flag: str) -> bool:
    """Return True when a flag-shaped value is clearly a placeholder.

    Challenge statements frequently contain lines such as
    ``Flag format: rwctf{...}``.  Submitting that value burns a submission
    and, worse, makes the loop believe the challenge is solved.
    """
    text = flag.strip()
    if "{" not in text or not text.endswith("}"):
        return False
    inner = text[text.index("{") + 1 : -1].strip()
    if not inner:
        return True
    if not re.search(r"[A-Za-z0-9]", inner):
        return True
    if _PLACEHOLDER_INNER.fullmatch(inner):
        return True
    return False