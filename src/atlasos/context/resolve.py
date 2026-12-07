"""Resolve scoped context through an explicit, Host-owned authorization snapshot."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from atlasos.context.fingerprints import context_view_fingerprint
from atlasos.context.models import (
    ContextCorrupt,
    ContextDenied,
    ContextEntry,
    ContextInvalid,
    ContextMissing,
    ContextScope,
    ContextScopeMismatch,
    ScopedContextRef,
)
from atlasos.context.store import RunScopedContextStore


@dataclass(frozen=True, kw_only=True)
class ContextAuthorization:
    """Exact read grants issued by the Host for one run and one consumer.

    The caller constructing this object is the trust boundary. Adapters must derive
    the subject and grants from the Runtime, and keep this object out of model input.
    """

    scope: ContextScope
    consumer_id: str
    policy_id: str
    grants: frozenset[ScopedContextRef] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.consumer_id, str) or not self.consumer_id.strip():
            raise ContextInvalid("context authority requires a consumer ID")
        if not isinstance(self.policy_id, str) or not self.policy_id.strip():
            raise ContextInvalid("context authority requires a policy ID")
        if not isinstance(self.scope, ContextScope):
            raise ContextInvalid("context authority requires a run scope")
        grants = frozenset(self.grants)
        for ref in grants:
            if not isinstance(ref, ScopedContextRef):
                raise ContextInvalid("context grants require scoped references")
            if ref.scope != self.scope:
                raise ContextScopeMismatch("grant belongs to another run")
        object.__setattr__(self, "grants", grants)


@dataclass(frozen=True, kw_only=True)
class ContextRequest:
    """Requested refs for a consumer. The resolver checks the subject against Host authority."""

    scope: ContextScope
    consumer_id: str
    required: tuple[ScopedContextRef, ...] = ()
    optional: tuple[ScopedContextRef, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "required", tuple(self.required))
        object.__setattr__(self, "optional", tuple(self.optional))


@dataclass(frozen=True)
class ContextOmission:
    ref: ScopedContextRef
    reason: Literal["missing"] = field(default="missing", init=False)


@dataclass(frozen=True, kw_only=True)
class ContextView:
    """A snapshot of resolved context, with its read decision and omissions."""

    scope: ContextScope
    consumer_id: str
    policy_id: str
    entries: tuple[ContextEntry, ...]
    omissions: tuple[ContextOmission, ...]
    fingerprint: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", tuple(self.entries))
        object.__setattr__(self, "omissions", tuple(self.omissions))
        object.__setattr__(self, "fingerprint", self._validated_fingerprint())

    def _validated_fingerprint(self) -> str:
        if any(
            type(item) is not ContextOmission or item.reason != "missing" for item in self.omissions
        ):
            raise ContextInvalid("context view can omit only missing references")
        return context_view_fingerprint(
            scope=self.scope,
            consumer_id=self.consumer_id,
            policy_id=self.policy_id,
            entries=self.entries,
            missing_refs=tuple(item.ref for item in self.omissions),
        )

    def validate_integrity(self) -> None:
        if type(self.entries) is not tuple or type(self.omissions) is not tuple:
            raise ContextCorrupt("context view requires immutable collections")
        if self.fingerprint != self._validated_fingerprint():
            raise ContextCorrupt("context view fingerprint does not match its contents")

    @property
    def resolved_refs(self) -> tuple[ScopedContextRef, ...]:
        return tuple(entry.ref for entry in self.entries)


class ContextResolver:
    """Authorize the entire request before opening any payload."""

    def __init__(self, store: RunScopedContextStore, *, authority: ContextAuthorization) -> None:
        if store.scope != authority.scope:
            raise ContextScopeMismatch("context store and authority belong to different runs")
        self._store = store
        self._authority = authority

    def resolve(self, request: ContextRequest) -> ContextView:
        bindings = self._authorize(request)
        entries: list[ContextEntry] = []
        omissions: list[ContextOmission] = []
        for ref, required in bindings:
            try:
                entries.append(self._store.resolve_exact(ref))
            except ContextMissing:
                if required:
                    raise
                omissions.append(ContextOmission(ref))

        entries.sort(key=lambda entry: (entry.block.kind.value, *_ref_key(entry.ref)))
        return ContextView(
            scope=self._authority.scope,
            consumer_id=self._authority.consumer_id,
            policy_id=self._authority.policy_id,
            entries=tuple(entries),
            omissions=tuple(omissions),
        )

    def _authorize(self, request: ContextRequest) -> list[tuple[ScopedContextRef, bool]]:
        if not isinstance(request.scope, ContextScope):
            raise ContextInvalid("context request requires a run scope")
        if not isinstance(request.consumer_id, str) or not request.consumer_id.strip():
            raise ContextInvalid("context request requires a consumer ID")
        refs = request.required + request.optional
        keys: set[tuple[str, int]] = set()
        for ref in refs:
            if not isinstance(ref, ScopedContextRef):
                raise ContextInvalid("context request requires scoped references")
            key = (ref.block_id, ref.version)
            if key in keys:
                raise ContextInvalid("context request contains a duplicate version binding")
            keys.add(key)

        if request.scope != self._authority.scope or any(
            ref.scope != request.scope for ref in refs
        ):
            raise ContextScopeMismatch("context request spans multiple runs")
        if request.consumer_id != self._authority.consumer_id or any(
            ref not in self._authority.grants for ref in refs
        ):
            raise ContextDenied("context request is outside the Host read grants")
        bindings = [(ref, True) for ref in request.required]
        bindings.extend((ref, False) for ref in request.optional)
        return sorted(bindings, key=lambda binding: _ref_key(binding[0]))


def _ref_key(ref: ScopedContextRef) -> tuple[str, int, str]:
    return ref.block_id, ref.version, ref.digest
