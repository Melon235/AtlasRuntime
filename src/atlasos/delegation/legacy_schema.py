"""The original delegate_tasks input schema for runs using Legacy context."""

from pydantic import BaseModel, ConfigDict, Field

from atlasos.delegation.models import _DelegatedTaskFields


class DelegatedTaskSpec(_DelegatedTaskFields):
    """One candidate subtask proposed by the Main. Untrusted; nothing here is a grant."""


class DelegateTasksInput(BaseModel):
    """Wire schema of the ``delegate_tasks`` tool."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tasks: tuple[DelegatedTaskSpec, ...] = Field(min_length=1, max_length=4)
    reason: str = Field(default="", max_length=500)
