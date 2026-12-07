"""Bounded, unambiguous JSON at the Planner and typed Context boundaries."""

from __future__ import annotations

import json
import math
from typing import Any

MAX_JSON_BYTES = 256 * 1024
MAX_JSON_DEPTH = 32
MAX_INTEGER_DIGITS = 64


class StrictJSONError(ValueError):
    """Invalid or unsupported JSON."""


class DuplicateJSONKey(StrictJSONError):
    """Two spellings decoded to the same object member."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise DuplicateJSONKey("duplicate object member")
        obj[key] = value
    return obj


def _integer(raw: str) -> int:
    if len(raw.lstrip("-")) > MAX_INTEGER_DIGITS:
        raise StrictJSONError("integer literal exceeds the digit limit")
    return int(raw)


def _float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise StrictJSONError("non-finite JSON number")
    return value


def _invalid_constant(_: str) -> None:
    raise StrictJSONError("non-standard JSON number")


def strict_json_loads(raw: str) -> Any:
    """Check resource limits before parsing and reject duplicate keys and non-finite numbers."""
    try:
        if len(raw) > MAX_JSON_BYTES or len(raw.encode("utf-8")) > MAX_JSON_BYTES:
            raise StrictJSONError("JSON input exceeds the byte limit")
    except UnicodeEncodeError as error:
        raise StrictJSONError("JSON input is not valid UTF-8") from error

    depth = 0
    in_string = escaped = False
    for char in raw:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise StrictJSONError("JSON input exceeds the nesting limit")
        elif char in "]}":
            depth -= 1

    try:
        value = json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_int=_integer,
            parse_float=_float,
            parse_constant=_invalid_constant,
        )
        # Python's decoder accepts escaped lone surrogates. They cannot enter UTF-8 evidence.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (json.JSONDecodeError, RecursionError, UnicodeError) as error:
        raise StrictJSONError("invalid JSON input") from error
    return value
