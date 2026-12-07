"""Logical context storage.

The legacy store retains the projection semantics used by existing entry points.
The run-scoped store enforces immutable versions for the unified context API.
"""

from __future__ import annotations

from collections.abc import Sequence
from threading import Lock
from typing import Protocol

from atlasos.context.models import (
    ContextBlock,
    ContextConflict,
    ContextCorrupt,
    ContextEntry,
    ContextInvalid,
    ContextMissing,
    ContextRef,
    ContextScope,
    ContextScopeMismatch,
    ScopedContextRef,
    _publication_digest,
)


class ContextStore(Protocol):
    def put(self, block: ContextBlock) -> None: ...

    def get(self, block_id: str) -> ContextBlock: ...

    def get_many(self, refs: Sequence[ContextRef]) -> list[ContextBlock]: ...

    def find_by_task(self, task_id: str) -> list[ContextBlock]: ...


class InMemoryContextStore:
    """Smallest store that preserves version and insertion semantics."""

    def __init__(self) -> None:
        self._blocks: dict[str, dict[int, ContextBlock]] = {}

    def put(self, block: ContextBlock) -> None:
        if block.version < 1:
            raise ValueError(f"context block version must be >= 1: {block.block_id!r}")
        self._blocks.setdefault(block.block_id, {})[block.version] = block

    def get(self, block_id: str) -> ContextBlock:
        versions = self._blocks.get(block_id)
        if not versions:
            raise KeyError(f"unknown context block: {block_id!r}")
        return versions[max(versions)]

    def get_many(self, refs: Sequence[ContextRef]) -> list[ContextBlock]:
        resolved: list[ContextBlock] = []
        for ref in refs:
            versions = self._blocks.get(ref.block_id)
            if versions is None or ref.version not in versions:
                raise KeyError(f"unknown context block version: {ref.block_id!r}@{ref.version}")
            resolved.append(versions[ref.version])
        return resolved

    def find_by_task(self, task_id: str) -> list[ContextBlock]:
        matches: list[ContextBlock] = []
        for versions in self._blocks.values():
            for version in sorted(versions):
                block = versions[version]
                if block.task_id == task_id:
                    matches.append(block)
        return matches

    def contains(self, block_id: str) -> bool:
        return block_id in self._blocks

    def all_blocks(self) -> list[ContextBlock]:
        """Every stored block version, deterministically ordered."""

        return [
            self._blocks[block_id][version]
            for block_id in sorted(self._blocks)
            for version in sorted(self._blocks[block_id])
        ]


class RunScopedContextStore:
    """Append-only in-memory store for one trusted run in a single process.

    Direct store access belongs to the Host. Consumers use ContextResolver.
    """

    def __init__(self, scope: ContextScope) -> None:
        if type(scope) is not ContextScope:
            raise ContextInvalid("context store requires a run scope")
        self._scope = scope
        self._entries: dict[str, dict[int, ContextEntry]] = {}
        self._lock = Lock()

    @property
    def scope(self) -> ContextScope:
        return self._scope

    def append_exact(self, block: ContextBlock, *, producer_id: str) -> ScopedContextRef:
        """Publish a version or return its existing reference for an identical write."""

        digest = _publication_digest(block, producer_id)
        ref = ScopedContextRef(block.block_id, block.version, self.scope, digest)
        entry = ContextEntry(ref, block, producer_id)
        with self._lock:
            versions = self._entries.setdefault(ref.block_id, {})
            existing = versions.get(ref.version)
            if existing is not None:
                if existing != entry:
                    raise ContextConflict("context version already has a different publication")
                return existing.ref
            if versions and ref.version <= max(versions):
                raise ContextConflict("new context version must advance the published version")
            versions[ref.version] = entry
        return ref

    def resolve_exact(self, ref: ScopedContextRef) -> ContextEntry:
        """Read one verified version. Authorization is required before calling this method."""

        if not isinstance(ref, ScopedContextRef):
            raise ContextInvalid("exact context read requires a scoped reference")
        if ref.scope != self.scope:
            raise ContextScopeMismatch("reference belongs to another run")
        with self._lock:
            entry = self._entries.get(ref.block_id, {}).get(ref.version)
        if entry is None:
            raise ContextMissing("exact context version is missing")
        if entry.ref != ref:
            raise ContextCorrupt("exact context version failed integrity verification")
        try:
            entry.validate_integrity()
        except ContextInvalid:
            raise ContextCorrupt("stored context entry has invalid fields") from None
        return entry
