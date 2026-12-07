"""Bind Main's explicit selections to one run's G1 Context Core."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from anycode.types import LLMChatOptions, LLMMessage, TextBlock
from pydantic import BaseModel, ConfigDict, Field, model_validator

from atlasos.context.fingerprints import context_content_digest
from atlasos.context.models import (
    ContextBlock,
    ContextCorrupt,
    ContextDenied,
    ContextError,
    ContextInvalid,
    ContextKind,
    ContextScope,
    ContextScopeMismatch,
    ScopedContextRef,
)
from atlasos.context.resolve import ContextAuthorization, ContextRequest, ContextResolver
from atlasos.context.store import RunScopedContextStore
from atlasos.context.view_renderer import RenderedContextView, render_context_view
from atlasos.delegation.models import DelegatedTaskSpec
from atlasos.handoff import HandoffError, HandoffRef, HandoffStore
from atlasos.metrics.fingerprint import full_prompt_hash
from atlasos.tools.conversation import CURRENT_TASK_ID

_POLICY_ID = "dynamic-disclosed-exact-v1"


class DynamicSharedBackground(BaseModel):
    """A Host-approved pinned background, optionally absent at runtime."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")
    version: int = Field(default=1, ge=1, strict=True)
    text: str | None = Field(default=None, max_length=8_000)
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    optional: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def _validate_pin(self) -> DynamicSharedBackground:
        if self.text is None and self.digest is None:
            raise ValueError("absent background requires its pinned digest")
        if self.text is not None:
            actual = context_content_digest(self.text)
            if self.digest is not None and self.digest != actual:
                raise ValueError("background text does not match its pinned digest")
        return self


class IndependentConsumption(BaseModel):
    """Host-declared child identity and eligible completed predecessor outputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    consumer_key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")
    producer_keys: tuple[str, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def _distinct_keys(self) -> IndependentConsumption:
        if self.consumer_key in self.producer_keys or len(set(self.producer_keys)) != len(
            self.producer_keys
        ):
            raise ValueError("independent consumption requires distinct predecessor keys")
        return self


class DynamicContextOptions(BaseModel):
    """Explicit Host opt-in and initial disclosures for a Main-driven Dynamic run."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    shared_background: tuple[DynamicSharedBackground, ...] = Field(default=(), max_length=16)
    independent_consumption: IndependentConsumption | None = None

    @model_validator(mode="after")
    def _unique_pins(self) -> DynamicContextOptions:
        keys = {(item.key, item.version) for item in self.shared_background}
        if len(keys) != len(self.shared_background):
            raise ValueError("background contains duplicate fixed versions")
        return self


@dataclass(frozen=True)
class _Disclosure:
    ref: ScopedContextRef
    kind: str
    optional: bool = False
    handoff_id: str | None = None
    producer_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {"ref": asdict(self.ref), "kind": self.kind, "optional": self.optional}
        if self.handoff_id is not None:
            payload["handoff_id"] = self.handoff_id
        return payload


class DynamicPreparationError(ValueError):
    def __init__(self, worker_id: str, error: ContextError) -> None:
        super().__init__(str(error))
        self.worker_id = worker_id
        self.code = type(error).__name__


class DynamicContextAdapter:
    """Own the disclosure catalog and assemble exact requests for admitted workers."""

    def __init__(
        self,
        *,
        parent_task_id: str,
        goal: str,
        options: DynamicContextOptions,
        handoffs: HandoffStore,
    ) -> None:
        self._handoffs = handoffs
        self.independent_consumption = options.independent_consumption
        self.scope = ContextScope(handoffs.run_id)
        self.parent_task_id = parent_task_id
        self._store = RunScopedContextStore(self.scope)
        self._catalog: dict[ScopedContextRef, _Disclosure] = {}
        self._outputs: dict[str, _Disclosure] = {}
        self._renders: dict[str, dict[str, Any]] = {}
        self._observed: set[str] = set()
        goal_ref = self._store.append_exact(
            ContextBlock("host:goal", ContextKind.DEPENDENCY_OUTPUT, goal, task_id=parent_task_id),
            producer_id=parent_task_id,
        )
        self._catalog[goal_ref] = _Disclosure(goal_ref, "goal")
        for item in sorted(options.shared_background, key=lambda item: (item.key, item.version)):
            block_id = f"host:background:{item.key}"
            if item.text is None:
                assert item.digest is not None
                ref = ScopedContextRef(block_id, item.version, self.scope, item.digest)
            else:
                ref = self._store.append_exact(
                    ContextBlock(
                        block_id,
                        ContextKind.DEPENDENCY_OUTPUT,
                        item.text,
                        version=item.version,
                        task_id=block_id,
                    ),
                    producer_id=parent_task_id,
                )
            self._catalog[ref] = _Disclosure(ref, "background", optional=item.optional)

    def main_disclosure(self) -> str:
        catalog = [item.as_dict() for item in self._catalog.values()]
        text = "Host context catalog for delegate_tasks (exact refs):\n" + json.dumps(
            catalog, sort_keys=True
        )
        contract = self.independent_consumption
        if contract is not None:
            text += (
                f"\nHost independent consumption contract: delegate {contract.consumer_key} "
                f"after a selected predecessor from {', '.join(contract.producer_keys)} has "
                "completed. Supply the exact disclosed ref for the selected artifact. An empty "
                "background is allowed for that ref-only assignment."
            )
        return text

    def preflight_consumption(self, spec: DelegatedTaskSpec) -> tuple[tuple[str, str], ...]:
        """Return disclosed same-run output identities only; no body read or grant."""
        requirement = self.independent_consumption
        if requirement is None or spec.key != requirement.consumer_key or not spec.context_refs:
            return ()
        selected = self._select(spec.context_refs)
        return (
            tuple(
                (item.producer_id, item.handoff_id)
                for item in selected
                if item.producer_id is not None and item.handoff_id is not None
            )
            if all(item.kind == "worker_output" for item in selected)
            else ()
        )

    def prepare_wave(
        self, assignments: list[tuple[str, DelegatedTaskSpec]]
    ) -> dict[str, RenderedContextView]:
        plans = []
        evidence = {}
        renders = {}
        worker_id = ""
        try:
            # Close the metadata admission of the entire wave before opening any body.
            for worker_id, spec in assignments:
                selected = self._select(spec.context_refs)
                required = tuple(item.ref for item in selected if not item.optional)
                optional = tuple(item.ref for item in selected if item.optional)
                assignment = self._store.append_exact(
                    ContextBlock(
                        f"assignment:{worker_id}",
                        ContextKind.TASK,
                        f"Objective:\n{spec.objective}\n\nBackground:\n{spec.background or ''}",
                        task_id=worker_id,
                    ),
                    producer_id=self.parent_task_id,
                )
                authority = ContextAuthorization(
                    scope=self.scope,
                    consumer_id=worker_id,
                    policy_id=_POLICY_ID,
                    grants=frozenset((assignment, *required, *optional)),
                )
                request = ContextRequest(
                    scope=self.scope,
                    consumer_id=worker_id,
                    required=(assignment, *required),
                    optional=optional,
                )
                plans.append((worker_id, spec.key, selected, authority, request))
            for worker_id, key, selected, authority, request in plans:
                view = ContextResolver(self._store, authority=authority).resolve(request)
                for item in selected:
                    if item.handoff_id is not None:
                        self.verify_handoff(
                            item.handoff_id,
                            digest=item.ref.digest,
                            expected_producer_key=f"delegate:{item.producer_id}",
                        )
                rendered = render_context_view(view, task_title=key)
                renders[worker_id] = rendered
                evidence[worker_id] = {
                    "parent_task_id": self.parent_task_id,
                    "policy_id": view.policy_id,
                    "grant_basis": "admitted_child_assignment_and_disclosed_selection",
                    "main_selection": [item.as_dict() for item in selected],
                    "granted_refs": [asdict(ref) for ref in (*request.required, *request.optional)],
                    "requested_refs": {
                        "required": [asdict(ref) for ref in request.required],
                        "optional": [asdict(ref) for ref in request.optional],
                    },
                    "resolved_refs": [asdict(ref) for ref in view.resolved_refs],
                    "rendered_refs": [asdict(ref) for ref in rendered.rendered_refs],
                    "omissions": [
                        {"ref": asdict(item.ref), "reason": item.reason} for item in view.omissions
                    ],
                    "view_fingerprint": view.fingerprint,
                    "render_fingerprint": rendered.fingerprint,
                    "rendered_user_sha256": context_content_digest(rendered.user_text),
                }
        except ContextError as error:
            raise DynamicPreparationError(worker_id, error) from error
        self._renders.update(evidence)
        return renders

    def _select(self, refs: tuple[ScopedContextRef, ...]) -> tuple[_Disclosure, ...]:
        if any(ref.scope != self.scope for ref in refs):
            raise ContextScopeMismatch("selected context belongs to another run")
        if len({(ref.block_id, ref.version) for ref in refs}) != len(refs):
            raise ContextInvalid("duplicate fixed version in context_refs")
        selected = []
        for ref in refs:
            item = self._catalog.get(ref)
            if item is None:
                raise ContextDenied("selected fixed context ref was not disclosed for sharing")
            selected.append(item)
        return tuple(selected)

    def verify_handoff(
        self, ref_id: str, *, digest: str, expected_producer_key: str | None = None
    ) -> str:
        try:
            stored_ref, text = self._handoffs.load(
                ref_id, expected_producer_key=expected_producer_key
            )
        except (HandoffError, OSError) as error:
            raise ContextCorrupt("published handoff could not be verified") from error
        if stored_ref.digest != digest:
            raise ContextCorrupt("handoff content does not match the fixed context ref")
        return text

    def stage_output(self, worker_id: str, handoff: HandoffRef) -> ScopedContextRef:
        content = self.verify_handoff(
            handoff.ref_id, digest=handoff.digest, expected_producer_key=f"delegate:{worker_id}"
        )
        return self._store.append_exact(
            ContextBlock(
                f"output:{worker_id}",
                ContextKind.DEPENDENCY_OUTPUT,
                content,
                source=handoff.ref_id,
                task_id=worker_id,
            ),
            producer_id=worker_id,
        )

    def disclose_output(self, worker_id: str, ref: ScopedContextRef, handoff_id: str) -> None:
        item = _Disclosure(ref, "worker_output", handoff_id=handoff_id, producer_id=worker_id)
        self._catalog[ref] = item
        self._outputs[worker_id] = item

    def output_disclosure(self, worker_id: str) -> dict[str, Any] | None:
        item = self._outputs.get(worker_id)
        return item.as_dict() if item is not None else None

    def record_system_prompt(self, worker_id: str, text: str) -> None:
        self._renders[worker_id]["system_prompt_sha256"] = context_content_digest(text)

    def measure_request(
        self, messages: list[LLMMessage], options: LLMChatOptions
    ) -> dict[str, Any]:
        worker_id = CURRENT_TASK_ID.get()
        if worker_id is None or worker_id not in self._renders or worker_id in self._observed:
            return {}
        self._observed.add(worker_id)
        expected = self._renders[worker_id]
        first_user = next((message for message in messages if message.role == "user"), None)
        user_digest = None
        if (
            first_user is not None
            and len(first_user.content) == 1
            and isinstance(first_user.content[0], TextBlock)
        ):
            user_digest = context_content_digest(first_user.content[0].text)
        system_digest = context_content_digest(options.system_prompt or "")
        return {
            "boundary": "registered_llm_adapter",
            "worker_id": worker_id,
            "message_system_tools_sha256": full_prompt_hash(
                options.system_prompt, messages, options.tools
            ),
            "user_text_sha256": user_digest,
            "system_prompt_sha256": system_digest,
            "user_matches_render": user_digest == expected["rendered_user_sha256"],
            "system_matches_profile": system_digest == expected["system_prompt_sha256"],
        }

    def evidence(self) -> dict[str, Any]:
        return {
            "policy_id": _POLICY_ID,
            "catalog": [item.as_dict() for item in self._catalog.values()],
            "renders": self._renders,
            "handoff_bindings": {
                worker_id: item.as_dict() for worker_id, item in self._outputs.items()
            },
        }
