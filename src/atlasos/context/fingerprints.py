"""Deterministic fingerprinting for context layouts.

``context_layout_hash`` answers "did selected block ordering change?" independent of the full
prompt text. Hashes are metadata only and never rendered into prompts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict

from atlasos.context.models import (
    ContextEntry,
    ContextInvalid,
    ContextRef,
    ContextScope,
    ContextScopeMismatch,
    ScopedContextRef,
)
from atlasos.context.models import context_content_digest as context_content_digest


def context_layout_hash(refs: Sequence[ContextRef]) -> str:
    payload = [
        {"block_id": ref.block_id, "version": ref.version, "position": position}
        for position, ref in enumerate(refs)
    ]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def context_view_fingerprint(
    *,
    scope: ContextScope,
    consumer_id: str,
    policy_id: str,
    entries: Sequence[ContextEntry],
    missing_refs: Sequence[ScopedContextRef],
) -> str:
    """Fingerprint of the resolved view, including provenance and audited omissions."""

    if (
        type(scope) is not ContextScope
        or type(consumer_id) is not str
        or not consumer_id.strip()
        or type(policy_id) is not str
        or not policy_id.strip()
    ):
        raise ContextInvalid("context view requires a scope, consumer ID and policy ID")
    for entry in entries:
        if type(entry) is not ContextEntry:
            raise ContextInvalid("context view requires published entries")
        entry.validate_integrity()
    keys: set[tuple[str, int]] = set()
    for ref in (*(entry.ref for entry in entries), *missing_refs):
        if type(ref) is not ScopedContextRef:
            raise ContextInvalid("context view requires scoped references")
        if ref.scope != scope:
            raise ContextScopeMismatch("context view spans multiple runs")
        key = ref.block_id, ref.version
        if key in keys:
            raise ContextInvalid("context view contains a duplicate version binding")
        keys.add(key)

    schema = "context-view-v1"
    payload = {
        "schema": schema,
        "scope": asdict(scope),
        "consumer_id": consumer_id,
        "policy_id": policy_id,
        "entries": [
            {
                "ref": asdict(entry.ref),
                "kind": entry.block.kind.value,
                "producer_id": entry.producer_id,
                "source": entry.block.source,
                "task_id": entry.block.task_id,
                "owner_agent_id": entry.block.owner_agent_id,
            }
            for entry in entries
        ],
        "omissions": [{"ref": asdict(ref), "reason": "missing"} for ref in missing_refs],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"{schema}:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
