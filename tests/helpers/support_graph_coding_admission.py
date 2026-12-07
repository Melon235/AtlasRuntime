"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

import stat

from anycode.sandbox import SandboxActionResult, SandboxHandle

from tests.helpers.fake_sandbox_provider import FakeSandboxProvider


class GraphFakeSandboxProvider(FakeSandboxProvider):
    async def destroy(self, handle: SandboxHandle) -> SandboxActionResult:
        # Windows Git marks object files read-only; make this private Fake tree removable.
        for path in (self.workspaces[handle.id] / "workspace" / "project" / ".git").rglob("*"):
            if path.is_file() and not path.is_symlink():
                path.chmod(path.stat().st_mode | stat.S_IWRITE)
        return await super().destroy(handle)
