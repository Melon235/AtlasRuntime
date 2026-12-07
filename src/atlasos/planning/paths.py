"""Portable Planning paths shared by Explorer, Validator, and the Host compiler."""

from __future__ import annotations

import re
import unicodedata

from atlasos.ownership.paths import OwnershipPathError

MAX_PATH_LENGTH = 512
_RESERVED = re.compile(
    r"(?i)^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9\u00b9\u00b2\u00b3])$"
)
_SHORT_NAME = re.compile(r"~[0-9]+$", re.IGNORECASE)
_WINDOWS_INVALID = frozenset('<>:"\\|?*')


def portable_path(raw: str, *, allow_directory: bool = False) -> str:
    """Require one exact, workspace-relative POSIX spelling usable across supported Hosts."""
    if not raw or len(raw) > MAX_PATH_LENGTH or raw != raw.strip():
        raise OwnershipPathError("path must be nonempty and have no surrounding whitespace")
    path = raw.removesuffix("/") if allow_directory else raw
    for part in path.split("/"):
        if (
            not part
            or part in (".", "..")
            or part.endswith((".", " "))
            or _RESERVED.fullmatch(part.split(".", 1)[0].rstrip(" "))
            or _SHORT_NAME.search(part.split(".", 1)[0])
            or any(
                char in _WINDOWS_INVALID
                or unicodedata.category(char) in {"Zl", "Zp"}
                or unicodedata.category(char).startswith("C")
                for char in part
            )
        ):
            raise OwnershipPathError("path contains an unsafe or ambiguous component")
    return raw
