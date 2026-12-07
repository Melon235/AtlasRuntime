"""Unified task prompt adapter for the existing Workflow and Coding compositions."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import asdict
from typing import Any

from anycode.tasks.queue import TaskQueue
from anycode.types import (
    LLMAdapter,
    LLMChatOptions,
    LLMMessage,
    LLMResponse,
    LLMStreamOptions,
    StreamEvent,
    Task,
    TextBlock,
)

from atlasos.context.fingerprints import context_content_digest, context_layout_hash
from atlasos.context.models import (
    ContextBlock,
    ContextDenied,
    ContextKind,
    ContextMissing,
    ScopedContextRef,
)
from atlasos.context.resolve import ContextAuthorization, ContextRequest, ContextResolver
from atlasos.context.store import RunScopedContextStore
from atlasos.context.task_prompt import TaskPromptRender
from atlasos.context.view_renderer import render_context_view
from atlasos.metrics.fingerprint import full_prompt_hash, stable_prefix_hash
from atlasos.tools.conversation import CURRENT_TASK_ID
from atlasos.workflow import AtlasTaskSpec

POLICY_ID = "atlas-task-direct-dependencies-v1"


def publish_task_output(
    store: RunScopedContextStore, spec: AtlasTaskSpec, task: Task
) -> ScopedContextRef:
    """Project the same trusted task result on either the live or checkpoint path."""

    return store.append_exact(task_output_block(spec, task), producer_id=spec.assignee)


def task_output_block(spec: AtlasTaskSpec, task: Task) -> ContextBlock:
    """Project the Host-bound output for publication and checkpoint identity verification."""

    if task.title != spec.title or task.assignee != spec.assignee:
        raise ContextDenied(
            f"producer identity does not match the Host assignment for {spec.task_id!r}"
        )
    if task.status != "completed" or task.result is None:
        raise ContextMissing(f"required completed output is missing for {spec.task_id!r}")
    return ContextBlock(
        block_id=f"task-output:{spec.task_id}",
        kind=ContextKind.DEPENDENCY_OUTPUT,
        content=task.result,
        source=f"anycode_task:{spec.task_id}",
        task_id=spec.task_id,
        owner_agent_id=spec.assignee,
    )


class UnifiedTaskPromptBuilder:
    def __init__(
        self,
        *,
        store: RunScopedContextStore,
        specs_by_title: Mapping[str, AtlasTaskSpec],
        system_prompts: Mapping[str, str],
        recovered_task_ids: frozenset[str] = frozenset(),
        recovered_refs: Mapping[str, ScopedContextRef] | None = None,
    ) -> None:
        self._store = store
        self._specs = dict(specs_by_title)
        self._specs_by_id = {spec.task_id: spec for spec in self._specs.values()}
        self._system_prompts = dict(system_prompts)
        self._recovered_task_ids = recovered_task_ids
        self._output_refs = dict(recovered_refs or {})
        if self._output_refs.keys() != recovered_task_ids:
            raise ContextMissing("required checkpoint context was not rebuilt before execution")
        self._task_refs: dict[str, ScopedContextRef] = {}
        self._renders: dict[str, TaskPromptRender] = {}
        self._evidence: dict[str, dict[str, Any]] = {}

    def __call__(self, task: Task, queue: TaskQueue) -> str:
        spec = self._specs.get(task.title)
        if (
            spec is None
            or task.assignee != spec.assignee
            or spec.assignee not in self._system_prompts
        ):
            raise ContextDenied("consumer identity does not match a Host task and agent assignment")

        dependencies = self._dependency_refs(spec, queue)
        own_ref = self._store.append_exact(
            ContextBlock(
                block_id=f"task:{spec.task_id}",
                kind=ContextKind.TASK,
                content=spec.description,
                source="atlas_task",
                task_id=spec.task_id,
                owner_agent_id=spec.assignee,
            ),
            producer_id="host:task-spec",
        )
        self._task_refs[spec.task_id] = own_ref
        required = (own_ref, *dependencies)
        scope = self._store.scope
        consumer = json.dumps([spec.task_id, spec.assignee], separators=(",", ":"))
        authority = ContextAuthorization(
            scope=scope, consumer_id=consumer, policy_id=POLICY_ID, grants=frozenset(required)
        )
        request = ContextRequest(scope=scope, consumer_id=consumer, required=required)
        view = ContextResolver(self._store, authority=authority).resolve(request)
        rendered = render_context_view(view, task_title=spec.title)

        system = self._system_prompts[spec.assignee]
        prompt = rendered.user_text
        layout_hash = context_layout_hash(rendered.rendered_refs)
        self._renders[spec.task_id] = TaskPromptRender(
            prompt=prompt,
            context_layout_hash=layout_hash,
            stable_prefix_hash=stable_prefix_hash(system),
            full_prompt_hash=full_prompt_hash(
                system, [LLMMessage(role="user", content=[TextBlock(text=prompt)])]
            ),
            rendered_dependency_order=tuple(
                ref.block_id.removeprefix("task-output:")
                for ref in rendered.rendered_refs
                if ref.block_id.startswith("task-output:")
            ),
            dependency_completion_order=(),
            pre_transform_layout_hash=layout_hash,
            post_transform_layout_hash=layout_hash,
            transform_name="identity",
            deduplicated=False,
            system_prompt_sha256=context_content_digest(system),
        )
        self._evidence[spec.task_id] = {
            "protocol": "unified_v1",
            "task_id": spec.task_id,
            "agent_id": spec.assignee,
            "policy_id": view.policy_id,
            "requested_refs": [asdict(ref) for ref in required],
            "resolved_refs": [asdict(ref) for ref in view.resolved_refs],
            "rendered_refs": [asdict(ref) for ref in rendered.rendered_refs],
            "omissions": [asdict(item) for item in view.omissions],
            "view_fingerprint": view.fingerprint,
            "render_fingerprint": rendered.fingerprint,
        }
        return prompt

    def _dependency_refs(
        self, spec: AtlasTaskSpec, queue: TaskQueue
    ) -> tuple[ScopedContextRef, ...]:
        needed = sorted(set(spec.depends_on))
        titles = {
            self._specs_by_id[task_id].title: task_id
            for task_id in needed
            if task_id not in self._output_refs and task_id not in self._recovered_task_ids
        }
        if titles:
            for task in queue.list():
                if task.title not in titles:
                    continue
                task_id = titles[task.title]
                self._output_refs[task_id] = publish_task_output(
                    self._store, self._specs_by_id[task_id], task
                )
        refs = []
        for task_id in needed:
            ref = self._output_refs.get(task_id)
            if ref is None:
                raise ContextMissing(f"required context reference is missing for {task_id!r}")
            refs.append(ref)
        return tuple(refs)

    def last(self, task_id: str) -> TaskPromptRender | None:
        return self._renders.get(task_id)

    def evidence(self) -> dict[str, dict[str, Any]]:
        return self._evidence

    def context_blocks(self) -> list[ContextBlock]:
        refs = (*self._task_refs.values(), *self._output_refs.values())
        return [
            self._store.resolve_exact(ref).block
            for ref in sorted(refs, key=lambda ref: (ref.block_id, ref.version))
        ]

    def observe_request(self, messages: list[LLMMessage], options: LLMChatOptions) -> None:
        task_id = CURRENT_TASK_ID.get()
        if task_id is None or task_id not in self._renders:
            return
        evidence = self._evidence[task_id]
        if "first_adapter_request" in evidence:
            return
        render = self._renders[task_id]
        first_user = next((message for message in messages if message.role == "user"), None)
        user_digest = None
        if (
            first_user
            and len(first_user.content) == 1
            and isinstance(first_user.content[0], TextBlock)
        ):
            user_digest = context_content_digest(first_user.content[0].text)
        system_digest = context_content_digest(options.system_prompt or "")
        evidence["first_adapter_request"] = {
            "boundary": "registered_llm_adapter",
            "hash_covers": ["system_prompt", "messages", "tool_definitions"],
            "message_system_tools_sha256": full_prompt_hash(
                options.system_prompt, messages, options.tools
            ),
            "user_text_sha256": user_digest,
            "user_matches_render": user_digest == context_content_digest(render.prompt),
            "system_matches_host": system_digest == render.system_prompt_sha256,
        }


class ContextObservedAdapter:
    """Forward requests unchanged and hash selected fields at the adapter boundary."""

    def __init__(
        self, adapter: LLMAdapter, get_builder: Callable[[], UnifiedTaskPromptBuilder | None]
    ) -> None:
        self._adapter = adapter
        self._get_builder = get_builder

    @property
    def name(self) -> str:
        return self._adapter.name

    def _observe(self, messages: list[LLMMessage], options: LLMChatOptions) -> None:
        if (builder := self._get_builder()) is not None:
            builder.observe_request(messages, options)

    async def chat(self, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
        self._observe(messages, options)
        return await self._adapter.chat(messages, options)

    async def stream(
        self, messages: list[LLMMessage], options: LLMStreamOptions
    ) -> AsyncIterator[StreamEvent]:
        self._observe(messages, options)
        async for event in self._adapter.stream(messages, options):
            yield event
