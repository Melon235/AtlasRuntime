"""Deterministically rebuild Atlas logical context from durable task state.

Only tasks that upstream recorded as completed with an output produce blocks. Nothing is
inferred, no task is re-run, and no provider cache state is consulted.
"""

from __future__ import annotations

import json

from anycode import CheckpointData
from anycode.checkpoint.store import FilesystemCheckpointStore
from anycode.constants import CHECKPOINT_FORMAT_VERSION, CHECKPOINT_MIN_FORMAT_VERSION

from atlasos.context import ContextBlock, ContextKind, InMemoryContextStore, context_content_digest
from atlasos.context.models import ContextCorrupt, ContextInvalid, ContextScope, ScopedContextRef
from atlasos.context.store import RunScopedContextStore
from atlasos.context.unified_prompt import task_output_block
from atlasos.workflow import AtlasWorkflow

_CHECKPOINT_CONTEXT_IDENTITY = "atlas_context_identity_v1"


def completed_task_ids(
    checkpoint: CheckpointData,
    workflow: AtlasWorkflow,
) -> frozenset[str]:
    """Atlas task ids that upstream recorded as completed with durable output."""

    title_to_id = {task.title: task.task_id for task in workflow.tasks}
    return frozenset(
        task_id
        for completed in checkpoint.tasks
        if completed.status == "completed" and completed.result is not None
        for task_id in (title_to_id.get(completed.title),)
        if task_id is not None
    )


def task_ids_with_status(
    checkpoint: CheckpointData,
    workflow: AtlasWorkflow,
    status: str,
) -> frozenset[str]:
    """Atlas task ids in one upstream status, used only for recovery observations."""

    title_to_id = {task.title: task.task_id for task in workflow.tasks}
    return frozenset(
        task_id
        for state in checkpoint.tasks
        if state.status == status
        for task_id in (title_to_id.get(state.title),)
        if task_id is not None
    )


def rebuild_context_store(
    checkpoint: CheckpointData,
    workflow: AtlasWorkflow,
) -> InMemoryContextStore:
    title_to_id = {task.title: task.task_id for task in workflow.tasks}
    store = InMemoryContextStore()
    for completed in sorted(checkpoint.tasks, key=lambda task: task.title):
        if completed.status != "completed" or completed.result is None:
            continue
        task_id = title_to_id.get(completed.title)
        if task_id is None:
            continue
        store.put(
            ContextBlock(
                block_id=f"task-output:{task_id}",
                kind=ContextKind.DEPENDENCY_OUTPUT,
                content=completed.result,
                version=1,
                source=f"anycode_task:{task_id}",
                task_id=task_id,
                owner_agent_id=completed.assignee,
            )
        )
    return store


def _completed_outputs(
    checkpoint: CheckpointData, workflow: AtlasWorkflow
) -> dict[str, tuple[ContextBlock, str]]:
    specs = {task.title: task for task in workflow.tasks}
    if (
        len(checkpoint.tasks) != len(specs)
        or {task.title for task in checkpoint.tasks} != specs.keys()
    ):
        raise ContextInvalid("checkpoint does not contain the complete, unique Host task roster")
    return {
        specs[task.title].task_id: (
            task_output_block(specs[task.title], task),
            specs[task.title].assignee,
        )
        for task in sorted(checkpoint.tasks, key=lambda task: task.title)
        if task.status == "completed"
    }


def _checkpoint_context_identity(
    checkpoint: CheckpointData, scope: ContextScope, outputs: dict[str, tuple[ContextBlock, str]]
) -> str:
    try:
        entries = [
            {
                "block_id": block.block_id,
                "version": block.version,
                "digest": context_content_digest(block.content),
                "kind": block.kind.value,
                "source": block.source,
                "task_id": block.task_id,
                "owner_agent_id": block.owner_agent_id,
                "producer_id": producer_id,
            }
            for block, producer_id in outputs.values()
        ]
    except UnicodeEncodeError:
        raise ContextCorrupt("checkpoint context identity requires UTF-8 output") from None
    payload = {
        "schema": _CHECKPOINT_CONTEXT_IDENTITY,
        "run_id": scope.run_id,
        "checkpoint_id": checkpoint.id,
        "checkpoint_version": checkpoint.version,
        "workflow_id": checkpoint.workflow_id,
        "entries": entries,
    }
    return context_content_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))


class UnifiedCheckpointStore(FilesystemCheckpointStore):
    """Bind output identity to AnyCode's existing atomic, redacted checkpoint write."""

    def __init__(
        self,
        path: str,
        *,
        workflow: AtlasWorkflow,
        scope: ContextScope,
        resume_checkpoint: CheckpointData | None,
    ) -> None:
        super().__init__(path)
        self._workflow = workflow
        self._scope = scope
        self._resume_checkpoint = resume_checkpoint

    async def save(self, checkpoint: CheckpointData) -> None:
        outputs = _completed_outputs(checkpoint, self._workflow)
        identity = _checkpoint_context_identity(checkpoint, self._scope, outputs)
        metadata = {**(checkpoint.metadata or {}), _CHECKPOINT_CONTEXT_IDENTITY: identity}
        await super().save(checkpoint.model_copy(update={"metadata": metadata}))

    async def load(self, checkpoint_id: str) -> CheckpointData | None:
        verified = self._resume_checkpoint
        if verified is not None and verified.id == checkpoint_id:
            # AnyCode must use the same checkpoint snapshot as the verified context rebuild.
            return verified
        return await super().load(checkpoint_id)


def rebuild_unified_context_store(
    checkpoint: CheckpointData, workflow: AtlasWorkflow, *, scope: ContextScope
) -> tuple[RunScopedContextStore, dict[str, ScopedContextRef]]:
    """Verify original output identity before reconstructing any pinned version."""

    if not CHECKPOINT_MIN_FORMAT_VERSION <= checkpoint.version <= CHECKPOINT_FORMAT_VERSION:
        raise ContextCorrupt("checkpoint context identity uses an unsupported checkpoint format")
    outputs = _completed_outputs(checkpoint, workflow)
    expected = (checkpoint.metadata or {}).get(_CHECKPOINT_CONTEXT_IDENTITY)
    if expected is None:
        raise ContextCorrupt("checkpoint context identity is missing")
    if expected != _checkpoint_context_identity(checkpoint, scope, outputs):
        raise ContextCorrupt("checkpoint context identity does not match the original publication")
    store = RunScopedContextStore(scope)
    refs = {
        task_id: store.append_exact(block, producer_id=producer_id)
        for task_id, (block, producer_id) in outputs.items()
    }
    return store, refs
