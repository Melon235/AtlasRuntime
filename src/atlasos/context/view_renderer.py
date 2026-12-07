"""Deterministic user-turn rendering for the execution-independent ContextView."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

from atlasos.context.models import (
    ContextBlock,
    ContextInvalid,
    ContextKind,
    ScopedContextRef,
    context_content_digest,
)
from atlasos.context.resolve import ContextView

_KIND_PRIORITY: dict[ContextKind, int] = {
    ContextKind.SYSTEM: 0,
    ContextKind.TASK: 1,
    ContextKind.DEPENDENCY_OUTPUT: 2,
    ContextKind.MESSAGE: 3,
    ContextKind.TOOL_RESULT: 4,
    ContextKind.ARTIFACT: 5,
    ContextKind.MEMORY: 6,
    ContextKind.SUMMARY: 7,
}


def render_dependency_block(*, task_id: str, version: int, content: str) -> str:
    """The dependency delimiters shared by the renderers and the request-evidence probe."""

    return f'<dependency task_id="{task_id}" version="{version}">\n{content}\n</dependency>'


def stable_block_key(block: ContextBlock) -> tuple[int, str, int, str]:
    """Total order independent of completion timing, insertion order, or random ids."""

    return (_KIND_PRIORITY[block.kind], block.task_id or "", block.version, block.block_id)


@dataclass(frozen=True)
class RenderedContextView:
    user_text: str
    rendered_refs: tuple[ScopedContextRef, ...]

    @property
    def fingerprint(self) -> str:
        return f"context-render-v1:{context_content_digest(self.user_text)}"


def render_context_view(view: ContextView, *, task_title: str) -> RenderedContextView:
    """Serialize authorized task data into the user turn. The Host supplies the system prompt."""

    if type(view) is not ContextView:
        raise ContextInvalid("unified rendering requires a context view")
    view.validate_integrity()
    parts = [f"Task: {escape(task_title, quote=False)}"]
    refs: list[ScopedContextRef] = []
    for entry in sorted(view.entries, key=lambda entry: stable_block_key(entry.block)):
        block = entry.block
        content = escape(block.content, quote=False)
        if block.kind is ContextKind.TASK:
            parts.append(content)
        elif block.kind is ContextKind.DEPENDENCY_OUTPUT and block.task_id:
            parts.append(
                render_dependency_block(
                    task_id=escape(block.task_id, quote=True),
                    version=block.version,
                    content=content,
                )
            )
        else:
            raise ContextInvalid(f"unified_v1 cannot render context kind {block.kind.value!r}")
        refs.append(entry.ref)
    return RenderedContextView("\n\n".join(parts), tuple(refs))
