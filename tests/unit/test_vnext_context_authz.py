from __future__ import annotations

from dataclasses import replace

import pytest

from atlasos.context import (
    ContextAuthorization,
    ContextBlock,
    ContextCorrupt,
    ContextDenied,
    ContextEntry,
    ContextInvalid,
    ContextKind,
    ContextMissing,
    ContextRequest,
    ContextResolver,
    ContextScope,
    ContextScopeMismatch,
    RunScopedContextStore,
    ScopedContextRef,
)


class ReadSpy(RunScopedContextStore):
    def __init__(self) -> None:
        super().__init__(ContextScope("run"))
        self.reads: list[ScopedContextRef] = []

    def resolve_exact(self, ref: ScopedContextRef) -> ContextEntry:
        self.reads.append(ref)
        return super().resolve_exact(ref)


def _publish(store: RunScopedContextStore, key: str) -> ScopedContextRef:
    return store.append_exact(ContextBlock(key, ContextKind.TASK, key), producer_id="host")


def _resolver(store: RunScopedContextStore, *grants: ScopedContextRef) -> ContextResolver:
    return ContextResolver(
        store,
        authority=ContextAuthorization(
            scope=store.scope,
            consumer_id="consumer",
            policy_id="host-policy",
            grants=frozenset(grants),
        ),
    )


@pytest.mark.parametrize("optional", [False, True])
def test_ref_possession_never_grants_read_and_request_is_preflighted(optional: bool) -> None:
    store = ReadSpy()
    allowed = _publish(store, "a")
    ungranted = _publish(store, "z")
    resolver = _resolver(store, allowed)
    request = ContextRequest(
        scope=store.scope,
        consumer_id="consumer",
        required=(allowed,) if optional else (allowed, ungranted),
        optional=(ungranted,) if optional else (),
    )

    with pytest.raises(ContextDenied):
        resolver.resolve(request)

    assert store.reads == []


def test_claimed_consumer_id_cannot_override_trusted_authority() -> None:
    store = ReadSpy()
    ref = _publish(store, "output")
    with pytest.raises(ContextDenied):
        _resolver(store, ref).resolve(
            ContextRequest(scope=store.scope, consumer_id="other", required=(ref,))
        )
    assert store.reads == []


@pytest.mark.parametrize("request_scope", [False, True])
def test_cross_run_scope_fails_before_read_even_for_optional(request_scope: bool) -> None:
    store = ReadSpy()
    ref = _publish(store, "local")
    foreign = replace(ref, scope=ContextScope("foreign"))
    with pytest.raises(ContextScopeMismatch):
        _resolver(store, ref).resolve(
            ContextRequest(
                scope=foreign.scope if request_scope else store.scope,
                consumer_id="consumer",
                optional=(ref if request_scope else foreign,),
            )
        )
    assert store.reads == []


def test_optional_corrupt_is_not_a_missing_omission() -> None:
    store = ReadSpy()
    ref = _publish(store, "output")
    entry = store.resolve_exact(ref)
    store.reads.clear()
    # Fault injection at the storage boundary, without changing the pinned digest.
    object.__setattr__(entry, "block", replace(entry.block, content="damaged"))
    with pytest.raises(ContextCorrupt):
        _resolver(store, ref).resolve(
            ContextRequest(scope=store.scope, consumer_id="consumer", optional=(ref,))
        )
    assert store.reads == [ref]


def test_required_missing_does_not_read_existing_newer_version() -> None:
    store = ReadSpy()
    present = store.append_exact(
        ContextBlock("block", ContextKind.TASK, "newer", version=2), producer_id="host"
    )
    missing = replace(present, version=1)
    with pytest.raises(ContextMissing):
        _resolver(store, missing).resolve(
            ContextRequest(scope=store.scope, consumer_id="consumer", required=(missing,))
        )
    assert store.reads == [missing]


def test_duplicate_binding_is_invalid_before_read() -> None:
    store = ReadSpy()
    ref = _publish(store, "block")
    with pytest.raises(ContextInvalid):
        _resolver(store, ref).resolve(
            ContextRequest(
                scope=store.scope, consumer_id="consumer", required=(ref,), optional=(ref,)
            )
        )
    assert store.reads == []


def test_grant_matches_the_pinned_digest() -> None:
    store = ReadSpy()
    ref = _publish(store, "output")
    with pytest.raises(ContextDenied):
        _resolver(store, ref).resolve(
            ContextRequest(
                scope=store.scope, consumer_id="consumer", optional=(replace(ref, digest="0" * 64),)
            )
        )
    assert store.reads == []
