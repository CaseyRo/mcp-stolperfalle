"""The guest identity: a second bearer key whose caller is another organisation.

The portal calls a server with one shared key, so the key is the only thing that tells
callers apart. A guest reads every KU except other orgs' KUs that name something in
`GUEST_BLOCKED_TERMS`, and writes as `GUEST_ORG`. Everything here is read from the request's
verified token, so a store method is scoped without its caller having to pass anything.
"""

from __future__ import annotations

import re

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token

from stolperfalle.config import settings

# No bare "$5": that is a shell argument far more often than a price.
_MONEY = re.compile(r"€\s?\d|\d\s?€|\b(?:EUR|USD|GBP)\s?\d|\d\s?(?:EUR|USD|GBP)\b", re.I)
_EMAIL = re.compile(r"(?<![\w.+-])(?!git@)[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.I)


def current_guest() -> str | None:
    """The guest's org when this request carries the guest key, else None."""
    # The marker is the scope, not the client_id: MultiAuth rewrites client_id.
    token = get_access_token()
    return settings.guest_org if token and settings.guest_org in token.scopes else None


def blocked_term(text: str) -> str | None:
    """The first blocked term named in `text`, case-insensitive."""
    low = text.lower()
    return next((t for t in settings.guest_blocked_terms_list if t in low), None)


def check_shareable(text: str) -> None:
    """Refuse a guest's KU that names a customer or person, an email address or a price."""
    found = blocked_term(text)
    what = (
        "a customer or person name" if found
        else "an email address" if _EMAIL.search(text)
        else "a price" if _MONEY.search(text)
        else None
    )
    if what:
        # The usage log keeps an error's first line, so the name itself goes on the second.
        raise ToolError(
            f"Not stored: the KU contains {what}. KUs are shared between organisations. "
            "Take it out or describe it generically, then propose again."
            + (f"\nName found: {found!r}" if found else "")
        )
