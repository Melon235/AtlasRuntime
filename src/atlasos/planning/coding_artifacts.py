"""Collect and reconcile a Graph Coding patch before a downstream workspace read."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from anycode.sandbox import SandboxCommand

from atlasos.planning.explorer import RepoSnapshot, _read_git
from atlasos.planning.ir import PlanError
from atlasos.sandbox.export import export_patch
from atlasos.sandbox.tools import MAX_GOVERNED_FILE_BYTES, SandboxWorkspaceTools


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class WorkspaceSeal:
    base_commit: str
    base_tree: str
    binding_id: str
    patch_path: Path
    patch_digest: str
    changed_paths: tuple[str, ...]
    file_digests: tuple[tuple[str, str], ...]
    action_ids: tuple[str, ...]
    candidate_root: Path

    def evidence(self) -> dict[str, object]:
        return {
            "base_commit": self.base_commit,
            "base_tree": self.base_tree,
            "binding_id": self.binding_id,
            "patch_path": str(self.patch_path),
            "patch_digest": self.patch_digest,
            "changed_paths": self.changed_paths,
            "file_digests": dict(self.file_digests),
            "action_ids": self.action_ids,
        }


def _integrity_error(message: str) -> PlanError:
    return PlanError(message, reason_code="WORKSPACE_INTEGRITY")


async def _local_git(root: Path, *args: str) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "core.autocrlf=false",
        "-C",
        str(root),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=15)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    if process.returncode != 0:
        raise _integrity_error("could not verify patch against the pinned Git checkout")
    return stdout


def host_source_facts(snapshot: RepoSnapshot) -> str:
    """Fingerprint Host state without following aliases or inspecting unapproved file content."""
    observed = hashlib.sha256()
    status = _read_git(snapshot.root_dir, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    observed.update(_read_git(snapshot.root_dir, "rev-parse", "HEAD"))
    observed.update(status)
    for name in sorted(snapshot.tracked_files):
        path = snapshot.root_dir / name
        observed.update(name.encode("utf-8") + b"\x00")
        if (
            any(
                item.is_symlink() or item.is_junction()
                for item in (path, *path.parents)
                if item != snapshot.root_dir
            )
            or not path.is_file()
        ):
            observed.update(b"unavailable\x00")
        else:
            file_hash = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    file_hash.update(block)
            observed.update(file_hash.digest())
    return "sha256:" + observed.hexdigest()


async def seal_workspace(
    tools: SandboxWorkspaceTools,
    *,
    snapshot: RepoSnapshot,
    staging: Path,
    run_dir: Path,
    write_paths: Iterable[str],
    check_paths: Iterable[str],
    actions_by_path: dict[str, tuple[str, ...]],
) -> WorkspaceSeal | None:
    """Compare a transferred patch and file bytes with an independent pinned Git checkout."""
    allowed = set(write_paths)
    async with tools._provider_scope():
        binding = tools._binding()

        async def observe(command: str) -> str:
            result = await tools.provider.execute(
                binding.sandbox_handle,
                SandboxCommand(command=command, cwd=binding.workspace_root, timeout_seconds=30),
            )
            if not result.ok or result.exit_code != 0:
                raise _integrity_error("could not observe the Graph sandbox during seal")
            return result.stdout

        pin_command = 'git rev-parse HEAD "HEAD^{tree}"'
        expected_pin = [snapshot.commit_sha, snapshot.tree_sha]
        if (await observe(pin_command)).splitlines() != expected_pin:
            raise _integrity_error("sandbox pin changed before sealing")
        status = await observe(
            "git status --porcelain=v1 -z --untracked-files=all --ignored=matching"
        )
        entries = status.rstrip("\x00").split("\x00") if status else []
        if any(not entry.startswith(" M ") or entry[3:] not in allowed for entry in entries):
            raise _integrity_error("observed staging, mode or path outside the graph write scope")
        changed = {entry[3:] for entry in entries}
        if not changed:
            return None
        if len(changed) != len(entries) or not changed <= actions_by_path.keys():
            raise _integrity_error("observed file changes do not reconcile to completed actions")
        if await observe("git diff --no-ext-diff --no-renames --summary HEAD"):
            raise _integrity_error("mode, creation, or deletion is outside the graph patch scope")

        patch = await export_patch(
            tools.provider,
            binding.sandbox_handle,
            base_commit=snapshot.commit_sha,
            workspace_root=binding.workspace_root,
            reviewable=True,
        )
        if not patch.patch_text or patch.changed_file_count != len(changed):
            raise _integrity_error("patch changed-file count disagrees with the workspace")
        candidate = run_dir / "sealed-files"
        patch_path = run_dir / "workspace.patch"
        pending = run_dir / "workspace.pending"
        patch_bytes = patch.patch_text.encode("utf-8")
        if digest(patch_bytes) != patch.patch_digest:
            raise _integrity_error("patch transfer digest mismatch")

        pending.write_bytes(patch_bytes)  # noqa: ASYNC240 - bounded, no late thread write
        try:
            numstat = await _local_git(staging, "apply", "--numstat", "-z", "--", str(pending))
            actual_paths: set[str] = set()
            for entry in numstat.rstrip(b"\x00").split(b"\x00"):
                fields = entry.split(b"\t", 2)
                if len(fields) != 3 or not all(field.isdigit() for field in fields[:2]):
                    raise _integrity_error("binary, rename or malformed patch statistics")
                actual_paths.add(fields[2].decode("utf-8"))
            if actual_paths != changed:
                raise _integrity_error("patch paths disagree with the workspace")
            await _local_git(staging, "apply", "--check", "--", str(pending))
            await _local_git(staging, "apply", "--", str(pending))

            observations: list[tuple[str, str]] = []
            for name in sorted(set(check_paths) | changed):
                logical = f"{binding.workspace_root}/{name}"
                await tools._check_file(binding, logical)
                read = await tools.provider.read_file(binding.sandbox_handle, logical)
                expected = await asyncio.to_thread((staging / name).read_bytes)
                if (
                    not read.ok
                    or read.data is None
                    or len(read.data) > MAX_GOVERNED_FILE_BYTES
                    or expected != read.data
                ):
                    raise _integrity_error(
                        f"sandbox bytes disagree with the applied pinned patch at {name!r}"
                    )
                observations.append((name, digest(expected)))
                if name in changed:
                    target = candidate / name
                    target.parent.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
                    target.write_bytes(expected)  # noqa: ASYNC240
            if (await observe(pin_command)).splitlines() != expected_pin:
                raise _integrity_error("sandbox pin changed while sealing")
            pending.replace(patch_path)  # noqa: ASYNC240 - atomic publication before cancellation
        finally:
            pending.unlink(missing_ok=True)  # noqa: ASYNC240

    return WorkspaceSeal(
        snapshot.commit_sha,
        snapshot.tree_sha,
        binding.binding_id,
        patch_path,
        patch.patch_digest,
        tuple(sorted(changed)),
        tuple(observations),
        tuple(sorted({action for name in changed for action in actions_by_path[name]})),
        candidate,
    )
