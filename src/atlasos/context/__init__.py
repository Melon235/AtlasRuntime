"""Context models, storage, and authorization with optional legacy prompt adapters."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from atlasos.context.fingerprints import (
    context_content_digest,
    context_layout_hash,
    context_view_fingerprint,
)
from atlasos.context.models import (
    ContextBlock,
    ContextConflict,
    ContextCorrupt,
    ContextDenied,
    ContextEntry,
    ContextError,
    ContextInvalid,
    ContextKind,
    ContextMissing,
    ContextRef,
    ContextScope,
    ContextScopeMismatch,
    ScopedContextRef,
)
from atlasos.context.resolve import (
    ContextAuthorization,
    ContextOmission,
    ContextRequest,
    ContextResolver,
    ContextView,
)
from atlasos.context.store import ContextStore, InMemoryContextStore, RunScopedContextStore
from atlasos.context.view_renderer import RenderedContextView, render_context_view

if TYPE_CHECKING:
    from atlasos.context.renderer import (
        NaiveExecutionOrderRenderer,
        PromptLayout,
        PromptRenderer,
        RenderedPrompt,
        StablePromptRenderer,
        stable_block_key,
    )
    from atlasos.context.selectors import ContextSelector, TaskScopedSelector

__all__ = [
    "ContextAuthorization",
    "ContextBlock",
    "ContextConflict",
    "ContextCorrupt",
    "ContextDenied",
    "ContextEntry",
    "ContextError",
    "ContextInvalid",
    "ContextKind",
    "ContextMissing",
    "ContextOmission",
    "ContextRef",
    "ContextRequest",
    "ContextResolver",
    "ContextScope",
    "ContextScopeMismatch",
    "ContextSelector",
    "ContextStore",
    "ContextView",
    "InMemoryContextStore",
    "NaiveExecutionOrderRenderer",
    "PromptLayout",
    "PromptRenderer",
    "RenderedContextView",
    "RenderedPrompt",
    "RunScopedContextStore",
    "ScopedContextRef",
    "StablePromptRenderer",
    "TaskScopedSelector",
    "context_content_digest",
    "context_layout_hash",
    "context_view_fingerprint",
    "render_context_view",
    "stable_block_key",
]

_LEGACY_RENDERER_EXPORTS = frozenset(
    {
        "NaiveExecutionOrderRenderer",
        "PromptLayout",
        "PromptRenderer",
        "RenderedPrompt",
        "StablePromptRenderer",
        "stable_block_key",
    }
)


def __getattr__(name: str) -> Any:
    # Existing package-level adapter imports stay available without loading execution
    # dependencies when a consumer imports only the unified context API.
    if name in _LEGACY_RENDERER_EXPORTS:
        module = import_module("atlasos.context.renderer")
    elif name in {"ContextSelector", "TaskScopedSelector"}:
        module = import_module("atlasos.context.selectors")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
