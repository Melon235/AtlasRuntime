"""Explicit, typed context objects.

Stage 2 keeps the model deliberately small: no embeddings, TTL, residency, scores, or
transaction state. Blocks are logical context; they are not the durable task database.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum


class ContextKind(StrEnum):
    SYSTEM = "system"
    TASK = "task"
    DEPENDENCY_OUTPUT = "dependency_output"
    MESSAGE = "message"
    TOOL_RESULT = "tool_result"
    ARTIFACT = "artifact"
    MEMORY = "memory"
    SUMMARY = "summary"


@dataclass(frozen=True)
class ContextBlock:
    """One logical piece of context. ``version`` identifies immutable content revisions."""

    block_id: str
    kind: ContextKind
    content: str
    version: int = 1
    source: str | None = None
    task_id: str | None = None
    owner_agent_id: str | None = None


@dataclass(frozen=True)
class ContextRef:
    """A resolvable pointer to one version of a block."""

    block_id: str
    version: int


class ContextError(ValueError):
    """Base for failures of the unified context API."""


class ContextInvalid(ContextError):
    """A request or published value violates the core contract."""


class ContextMissing(ContextError):
    """The requested exact version is absent."""


class ContextScopeMismatch(ContextError):
    """A run-bound value was used outside its run."""


class ContextDenied(ContextError):
    """Host authority did not grant this read."""


class ContextConflict(ContextError):
    """An append would replace or backfill an immutable version."""


class ContextCorrupt(ContextError):
    """Stored data disagrees with the pinned reference or its digest."""


def context_content_digest(content: str) -> str:
    """Digest of the exact UTF-8 payload bytes."""

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ContextScope:
    run_id: str

    def __post_init__(self) -> None:
        if type(self.run_id) is not str or not self.run_id.strip():
            raise ContextInvalid("context scope requires a run ID")


@dataclass(frozen=True)
class ScopedContextRef(ContextRef):
    """An exact, run-bound address. Possession carries no read authority."""

    scope: ContextScope
    digest: str

    def __post_init__(self) -> None:
        if type(self.scope) is not ContextScope:
            raise ContextInvalid("context reference requires a run scope")
        if type(self.block_id) is not str or not self.block_id.strip():
            raise ContextInvalid("context reference requires a block ID")
        if type(self.version) is not int or self.version < 1:
            raise ContextInvalid("context reference version must be a positive integer")
        if (
            type(self.digest) is not str
            or len(self.digest) != 64
            or any(char not in "0123456789abcdef" for char in self.digest)
        ):
            raise ContextInvalid("context reference requires a lowercase SHA-256 digest")


@dataclass(frozen=True)
class ContextEntry:
    """Published version and Host-assigned producer identity."""

    ref: ScopedContextRef
    block: ContextBlock
    producer_id: str

    def __post_init__(self) -> None:
        self.validate_integrity()

    def validate_integrity(self) -> None:
        if type(self.ref) is not ScopedContextRef:
            raise ContextInvalid("context entry requires a scoped reference")
        digest = _publication_digest(self.block, self.producer_id)
        if (
            self.block.block_id != self.ref.block_id
            or self.block.version != self.ref.version
            or digest != self.ref.digest
        ):
            raise ContextCorrupt("context entry does not match the fixed reference")


def _publication_digest(block: ContextBlock, producer_id: str) -> str:
    if type(producer_id) is not str or not producer_id.strip():
        raise ContextInvalid("context publication requires a producer ID")
    if (
        type(block) is not ContextBlock
        or type(block.block_id) is not str
        or type(block.version) is not int
        or not isinstance(block.kind, ContextKind)
        or type(block.content) is not str
        or any(
            value is not None and type(value) is not str
            for value in (block.source, block.task_id, block.owner_agent_id)
        )
    ):
        raise ContextInvalid("context publication requires immutable text and metadata")
    try:
        return context_content_digest(block.content)
    except UnicodeEncodeError:
        raise ContextInvalid("context payload must be valid UTF-8 text") from None
