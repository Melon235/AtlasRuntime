"""Same six logical workspace tools backed by one trusted sandbox binding."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import posixpath
import shlex
from collections.abc import Awaitable, Callable

from anycode.constants import (
    BASH_MAX_OUTPUT_BYTES,
    BASH_TIMEOUT_LIMIT_S,
    DEFAULT_ENCODING,
)
from anycode.sandbox import SandboxCommand, SandboxProvider
from anycode.security.redaction import safe_exception_message
from anycode.tools.built_in import BUILT_IN_TOOLS
from anycode.types import ToolDefinition, ToolResult, ToolUseContext

from atlasos.sandbox.binding import ProjectSandboxManager
from atlasos.sandbox.models import ProjectSandboxBinding, SandboxLostError
from atlasos.sandbox.ownership import SandboxOwnershipError
from atlasos.tool_outcomes import KnownToolError

_WORKSPACE_TOOLS = frozenset({"bash", "file_read", "file_write", "file_edit", "grep", "list_files"})


class _WorkspacePathError(ValueError):
    """A local path validation failure before entering a provider scope."""


#: Stage G3-1 tool error semantics.
#: ``legacy`` leaves ``retry_safe`` unset, so AnyCode's ``_normalize_result`` infers
#: ``False`` for any error of a side-effecting tool and the runner stops the worker with
#: ``side_effect_unknown``.
TOOL_ERROR_MODE_LEGACY = "legacy"
#: ``corrected`` marks a *completed* command (exit code observed) as ``retry_safe=True`` even
#: when the exit code is non-zero. That only tells the runner "the outcome is known, keep going";
#: it never re-executes the command (see the audit in docs/stage-g3-1-report.md).
TOOL_ERROR_MODE_CORRECTED = "corrected"
TOOL_ERROR_MODES = (TOOL_ERROR_MODE_LEGACY, TOOL_ERROR_MODE_CORRECTED)

_GREP_HELPER = r"""
import base64, json, os, re, sys
pattern = base64.b64decode(sys.argv[1]).decode()
root = base64.b64decode(sys.argv[2]).decode()
glob = base64.b64decode(sys.argv[3]).decode() if sys.argv[3] != "-" else ""
limit = int(sys.argv[4])
regex = re.compile(pattern)
ignore = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
hits = []
if os.path.isfile(root):
    files = [root]
else:
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ignore]
        for name in filenames:
            if glob and not __import__("fnmatch").fnmatch(name, glob):
                continue
            files.append(os.path.join(dirpath, name))
for file in files:
    if len(hits) >= limit:
        break
    try:
        text = open(file, encoding="utf-8", errors="replace").read()
    except Exception:
        continue
    for number, line in enumerate(text.split("\n"), 1):
        if regex.search(line):
            hits.append(f"{os.path.relpath(file, root)}:{number}:{line}")
            if len(hits) >= limit:
                break
print("\n".join(hits) if hits else "No matches.")
""".strip()

_LIST_HELPER = r"""
import base64, os, sys
root = base64.b64decode(sys.argv[1]).decode()
glob = base64.b64decode(sys.argv[2]).decode() if sys.argv[2] != "-" else ""
limit = int(sys.argv[3])
ignore = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
paths = []
for dirpath, dirnames, filenames in os.walk(root):
    dirnames[:] = [d for d in dirnames if d not in ignore]
    for name in filenames:
        if glob and not __import__("fnmatch").fnmatch(name, glob):
            continue
        paths.append(os.path.relpath(os.path.join(dirpath, name), root))
paths.sort()
print("\n".join(paths[:limit]) if paths else "(no files)")
""".strip()


MAX_GOVERNED_FILE_BYTES = 1024 * 1024
_RECOVERY_MAX_LINES = 64
_RECOVERY_MAX_BYTES = 4096


class RecoveredFileRead(ToolResult):
    """Trusted indication that a graph read returned the first page after EOF."""


def _first_page(lines: list[str], offset: int, limit: int | None) -> RecoveredFileRead | None:
    """Bound the numbered response, including metadata. Never split a line."""
    if limit is not None and limit <= 0:
        return None
    end = min(len(lines), limit or _RECOVERY_MAX_LINES, _RECOVERY_MAX_LINES)
    page = "\n".join(f"{i}\t{line}" for i, line in enumerate(lines[:end], 1))
    data = (
        f"Requested offset {offset} is past EOF. Restarted at line 1, "
        f"showing lines 1–{end} of {len(lines)}.\n{page}"
    )
    if len(data.encode(DEFAULT_ENCODING)) > _RECOVERY_MAX_BYTES:
        return None
    return RecoveredFileRead(data=data, is_error=False)


class SandboxWorkspaceTools:
    """Copy the six logical tool definitions; replace only their physical backend."""

    def __init__(
        self,
        manager: ProjectSandboxManager,
        task_id: str,
        provider: SandboxProvider,
        *,
        tool_error_mode: str = TOOL_ERROR_MODE_LEGACY,
    ) -> None:
        if tool_error_mode not in TOOL_ERROR_MODES:
            raise ValueError(f"unknown tool error mode {tool_error_mode!r}")
        self.manager = manager
        self.task_id = task_id
        self.provider = provider
        self.tool_error_mode = tool_error_mode
        self._file_guard: Callable[[ProjectSandboxBinding, str], Awaitable[bool]] | None = None
        self._claim_read_recovery: Callable[[str], bool] | None = None
        self.lock = asyncio.Lock()
        self.operation_count = 0
        self.command_count = 0
        self.file_read_count = 0
        self.file_write_count = 0
        self.file_edit_count = 0
        self.grep_count = 0
        self.list_files_count = 0
        self.used_handle_ids: set[str] = set()

    def configure_governed_files(
        self,
        guard: Callable[[ProjectSandboxBinding, str], Awaitable[bool]],
        *,
        claim_read_recovery: Callable[[str], bool] | None = None,
    ) -> None:
        self._file_guard = guard
        self._claim_read_recovery = claim_read_recovery

    async def _check_file(self, binding: ProjectSandboxBinding, logical: str) -> None:
        if self._file_guard is not None and not await self._file_guard(binding, logical):
            raise _WorkspacePathError("target is not an authorized existing regular file")

    def _binding(self):
        try:
            binding = self.manager.require_ready(self.task_id)
        except (SandboxLostError, SandboxOwnershipError):
            raise
        except Exception as error:
            raise SandboxLostError(str(error)) from error
        self.used_handle_ids.add(binding.sandbox_handle.id)
        return binding

    def _logical(self, raw: str | None, *, default_workspace: bool = False) -> str:
        workspace = self._binding().workspace_root
        if raw is None:
            if not default_workspace:
                raise _WorkspacePathError("a workspace path is required")
            raw = workspace
        if not raw.startswith("/"):
            raw = posixpath.join(workspace, raw)
        normalized = posixpath.normpath(raw)
        if normalized != workspace and not normalized.startswith(workspace + "/"):
            raise _WorkspacePathError(f'path "{raw}" escapes sandbox workspace {workspace}')
        return normalized

    def _path_error(self, error: _WorkspacePathError, *, bash: bool = False) -> ToolResult:
        if self.tool_error_mode == TOOL_ERROR_MODE_LEGACY:
            return ToolResult(data=str(error), is_error=True, retry_safe=False if bash else None)
        return KnownToolError(
            data=f"Workspace parameters rejected before execution: {error}",
            phase="REJECTED_BEFORE_EXECUTION",
        )

    def _observed_no_mutation(self, message: str) -> ToolResult:
        if self.tool_error_mode == TOOL_ERROR_MODE_LEGACY:
            return ToolResult(data=message, is_error=True)
        return KnownToolError(data=message, phase="OBSERVED_NO_MUTATION")

    def _unknown_result(self, message: str) -> ToolResult:
        return ToolResult(
            data=message,
            is_error=True,
            retry_safe=False if self.tool_error_mode == TOOL_ERROR_MODE_CORRECTED else None,
        )

    def _backend_exception(self, error: Exception) -> ToolResult:
        if self.tool_error_mode == TOOL_ERROR_MODE_LEGACY:
            raise error
        return self._unknown_result(safe_exception_message(error))

    def _relative(self, logical: str) -> str:
        workspace = self._binding().workspace_root
        return posixpath.relpath(logical, workspace)

    @contextlib.asynccontextmanager
    async def _provider_scope(self):
        """Hold the manager-wide gate and the per-tools lock for a provider operation."""

        # Tools lock is outer so existing stale-binding race tests can hold it while a lifecycle
        # transition takes the manager gate; the provider call itself still holds both.
        async with self.lock, self.manager.operation_gate(self.task_id):
            try:
                yield
            except asyncio.CancelledError:
                self.manager.mark_provider_uncertain(self.task_id)
                raise

    async def _execute(self, command: str, *, cwd: str, timeout_seconds: int = 60):
        self.command_count += 1
        try:
            async with self._provider_scope():
                binding = self._binding()
                result = await self.provider.execute(
                    binding.sandbox_handle,
                    SandboxCommand(command=command, cwd=cwd, timeout_seconds=timeout_seconds),
                )
        except SandboxLostError:
            await self.manager.mark_lost(self.task_id)
            raise
        return result

    async def file_read(self, validated, context: ToolUseContext) -> ToolResult:
        del context
        self.operation_count += 1
        self.file_read_count += 1
        try:
            logical = self._logical(validated.path)
            async with self._provider_scope():
                binding = self._binding()
                await self._check_file(binding, logical)
                result = await self.provider.read_file(binding.sandbox_handle, logical)
            if not result.ok or result.data is None:
                return self._unknown_result(f'Unable to read "{validated.path}": {result.error}')
            raw = result.data.decode(DEFAULT_ENCODING, errors="replace")
        except _WorkspacePathError as error:
            return self._path_error(error)
        except ValueError as error:
            return self._unknown_result(str(error))
        except SandboxLostError as error:
            await self.manager.mark_lost(self.task_id)
            return self._unknown_result(str(error))
        except SandboxOwnershipError as error:
            return ToolResult(data=str(error), is_error=True)
        except Exception as error:
            return self._backend_exception(error)

        lines = raw.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        total = len(lines)
        start = max(0, (validated.offset or 1) - 1)
        if start >= total > 0:
            # Use only the bytes just read under the file guard. No second dispatch.
            if self._claim_read_recovery is not None:
                page = _first_page(lines, validated.offset, validated.limit)
                if page is not None and self._claim_read_recovery(validated.path):
                    return page
            return self._observed_no_mutation(
                f'File "{validated.path}" contains {total} line{"s" if total != 1 else ""} '
                f"but offset {validated.offset} exceeds the range."
            )
        end = min(start + validated.limit, total) if validated.limit else total
        numbered = "\n".join(f"{start + i + 1}\t{line}" for i, line in enumerate(lines[start:end]))
        meta = f"\n\n(showing lines {start + 1}\u2013{end} of {total})" if end < total else ""
        return ToolResult(data=numbered + meta, is_error=False)

    async def file_write(self, validated, context: ToolUseContext) -> ToolResult:
        del context
        self.operation_count += 1
        self.file_write_count += 1
        try:
            logical = self._logical(validated.path)
            async with self._provider_scope():
                binding = self._binding()
                await self._check_file(binding, logical)
                # The existence probe served only to choose a verb. A failed read cannot
                # distinguish a new file from a lost connection in the provider contract.
                action = "Wrote"
                if self.tool_error_mode == TOOL_ERROR_MODE_LEGACY:
                    probe = await self.provider.read_file(binding.sandbox_handle, logical)
                    action = "Overwrote" if probe.ok else "Created"
                logical_parent = posixpath.dirname(logical)
                if self._file_guard is None and logical_parent != binding.workspace_root:
                    result = await self.provider.execute(
                        binding.sandbox_handle,
                        SandboxCommand(
                            command=f"mkdir -p -- {shlex.quote(logical_parent)}",
                            cwd=binding.workspace_root,
                            timeout_seconds=30,
                        ),
                    )
                    missing_exit = (
                        result.exit_code is None
                        and self.tool_error_mode == TOOL_ERROR_MODE_CORRECTED
                    )
                    if not result.ok or missing_exit or (result.exit_code or 0) != 0:
                        return self._unknown_result(
                            f'Could not create parent directory for "{validated.path}": '
                            f"{result.stderr or result.error}"
                        )
                data = validated.content.encode(DEFAULT_ENCODING)
                if self._file_guard is not None and len(data) > MAX_GOVERNED_FILE_BYTES:
                    raise _WorkspacePathError("target content exceeds the graph file limit")
                result = await self.provider.write_file(binding.sandbox_handle, logical, data)
            if not result.ok:
                return self._unknown_result(
                    f'Could not write file "{validated.path}": {result.error}'
                )
        except _WorkspacePathError as error:
            return self._path_error(error)
        except ValueError as error:
            return self._unknown_result(str(error))
        except SandboxLostError as error:
            await self.manager.mark_lost(self.task_id)
            return self._unknown_result(str(error))
        except SandboxOwnershipError as error:
            return ToolResult(data=str(error), is_error=True)
        line_count = validated.content.count("\n") + (
            1 if validated.content and not validated.content.endswith("\n") else 0
        )
        byte_count = len(validated.content.encode(DEFAULT_ENCODING))
        return ToolResult(
            data=f'{action} "{validated.path}" ({line_count} line{"s" if line_count != 1 else ""}, '
            f"{byte_count} bytes).",
            is_error=False,
        )

    async def file_edit(self, validated, context: ToolUseContext) -> ToolResult:
        del context
        self.operation_count += 1
        self.file_edit_count += 1
        try:
            logical = self._logical(validated.path)
            async with self._provider_scope():
                binding = self._binding()
                await self._check_file(binding, logical)
                read = await self.provider.read_file(binding.sandbox_handle, logical)
                if not read.ok or read.data is None:
                    return self._unknown_result(f'Unable to read "{validated.path}": {read.error}')
                original = read.data.decode(
                    DEFAULT_ENCODING, errors="strict" if self._file_guard is not None else "replace"
                )
                hits = _tally(original, validated.old_string)
                if hits == 0:
                    return self._observed_no_mutation(
                        f'The target string was not found in "{validated.path}".\n'
                        "Verify that old_string matches the file content exactly."
                    )
                if hits > 1 and not validated.replace_all:
                    return self._observed_no_mutation(
                        f'old_string appears {hits} times in "{validated.path}". '
                        "Use a more specific string or set replace_all=True."
                    )
                updated = (
                    original.replace(validated.old_string, validated.new_string)
                    if validated.replace_all
                    else original.replace(validated.old_string, validated.new_string, 1)
                )
                data = updated.encode(DEFAULT_ENCODING)
                if self._file_guard is not None and len(data) > MAX_GOVERNED_FILE_BYTES:
                    raise _WorkspacePathError("target content exceeds the graph file limit")
                write = await self.provider.write_file(binding.sandbox_handle, logical, data)
                if not write.ok:
                    return self._unknown_result(
                        f'Unable to write "{validated.path}": {write.error}'
                    )
        except _WorkspacePathError as error:
            return self._path_error(error)
        except ValueError as error:
            return self._unknown_result(str(error))
        except SandboxLostError as error:
            await self.manager.mark_lost(self.task_id)
            return self._unknown_result(str(error))
        except SandboxOwnershipError as error:
            return ToolResult(data=str(error), is_error=True)
        replaced = hits if validated.replace_all else 1
        return ToolResult(
            data=(
                f"Replaced {replaced} occurrence{'s' if replaced != 1 else ''} "
                f'in "{validated.path}".'
            ),
            is_error=False,
        )

    async def grep(self, validated, context: ToolUseContext) -> ToolResult:
        del context
        self.operation_count += 1
        self.grep_count += 1
        try:
            logical = self._logical(validated.path, default_workspace=True)
            relative = self._relative(logical) or "."
            pattern = base64.b64encode(validated.pattern.encode()).decode()
            root = base64.b64encode(relative.encode()).decode()
            glob = base64.b64encode(validated.glob.encode()).decode() if validated.glob else "-"
            encoded = base64.b64encode(_GREP_HELPER.encode()).decode()
            command = (
                "python3 -c \"import base64;exec(base64.b64decode('"
                + encoded
                + "'))\" "
                + f"{pattern} {root} {glob} {validated.max_results}"
            )
            result = await self._execute(command, cwd=self._binding().workspace_root)
            if not result.ok or result.exit_code is None:
                return self._unknown_result(f"grep helper failed: {result.stderr or result.error}")
            if result.exit_code != 0:
                return self._observed_no_mutation(
                    f"grep helper failed: {result.stderr or result.error}"
                )
            output = result.stdout.strip()
            if output == "No matches.":
                return ToolResult(data="No matches.", is_error=False)
            return ToolResult(data=output, is_error=False)
        except _WorkspacePathError as error:
            return self._path_error(error)
        except (ValueError, SandboxLostError) as error:
            return self._unknown_result(str(error))
        except SandboxOwnershipError as error:
            return ToolResult(data=str(error), is_error=True)
        except Exception as error:
            return self._backend_exception(error)

    async def list_files(self, validated, context: ToolUseContext) -> ToolResult:
        del context
        self.operation_count += 1
        self.list_files_count += 1
        try:
            logical = self._logical(validated.path, default_workspace=True)
            relative = self._relative(logical) or "."
            root = base64.b64encode(relative.encode()).decode()
            glob = base64.b64encode(validated.glob.encode()).decode() if validated.glob else "-"
            encoded = base64.b64encode(_LIST_HELPER.encode()).decode()
            command = (
                "python3 -c \"import base64;exec(base64.b64decode('"
                + encoded
                + "'))\" "
                + f"{root} {glob} {validated.max_results}"
            )
            result = await self._execute(command, cwd=self._binding().workspace_root)
            if not result.ok or result.exit_code is None:
                return self._unknown_result(
                    f"list_files helper failed: {result.stderr or result.error}"
                )
            if result.exit_code != 0:
                return self._observed_no_mutation(
                    f"list_files helper failed: {result.stderr or result.error}"
                )
            output = result.stdout.strip()
            if output == "(no files)":
                return ToolResult(data="No files found (backend: sandbox).", is_error=False)
            count = len(output.splitlines())
            note = f"\n\n({count} file{'s' if count != 1 else ''}, backend: sandbox)"
            return ToolResult(data=output + note, is_error=False)
        except _WorkspacePathError as error:
            return self._path_error(error)
        except (ValueError, SandboxLostError) as error:
            return self._unknown_result(str(error))
        except SandboxOwnershipError as error:
            return ToolResult(data=str(error), is_error=True)
        except Exception as error:
            return self._backend_exception(error)

    async def bash(self, validated, context: ToolUseContext) -> ToolResult:
        del context
        self.operation_count += 1
        try:
            cwd = self._logical(validated.cwd, default_workspace=True)
            timeout = int(validated.timeout or BASH_TIMEOUT_LIMIT_S)
            cap = (
                validated.max_output_bytes
                if validated.max_output_bytes is not None
                else BASH_MAX_OUTPUT_BYTES
            )
            result = await self._execute(validated.command, cwd=cwd, timeout_seconds=timeout)
            if not result.ok:
                # The command was not observed to run (transport/SDK failure): its side effects
                # are genuinely unknown, so this stays unsafe to retry in every mode.
                return ToolResult(
                    data=f"sandbox execution failed: {result.error}",
                    is_error=True,
                    retry_safe=False,
                )
            if result.exit_code is None and self.tool_error_mode == TOOL_ERROR_MODE_CORRECTED:
                return self._unknown_result("Sandbox command exit code was not observed.")
            stdout = _decode_capped(result.stdout.encode(), result.stdout, cap)
            stderr = _decode_capped(result.stderr.encode(), result.stderr, cap)
            parts: list[str] = []
            if stdout:
                parts.append(stdout)
            if stderr:
                parts.append(f"-- stderr --\n{stderr}" if stdout else stderr)
            code = result.exit_code or 0
            retry_safe = self._completed_error_retry_safe(code)
            if not parts:
                return ToolResult(
                    data="(completed silently \u2014 no output)"
                    if code == 0
                    else f"(exited with code {code} \u2014 no output produced)",
                    is_error=code != 0,
                    retry_safe=retry_safe,
                )
            if code != 0:
                parts.append(f"\n(exit code {code})")
            return ToolResult(data="\n".join(parts), is_error=code != 0, retry_safe=retry_safe)
        except _WorkspacePathError as error:
            return self._path_error(error, bash=True)
        except (ValueError, SandboxLostError) as error:
            return ToolResult(data=str(error), is_error=True, retry_safe=False)
        except SandboxOwnershipError as error:
            return ToolResult(data=str(error), is_error=True, retry_safe=False)

    def _completed_error_retry_safe(self, exit_code: int) -> bool | None:
        """Error-state mapping for a command whose exit status was observed.

        ``retry_safe`` here means "the runner may keep this worker alive and show the error to
        the model". It is not a licence to replay the command: no consumer in AnyCode re-executes
        a tool because of this flag (see the G3-1 audit).

        ``legacy`` returns ``None`` so AnyCode's inference is byte-identical to the pre-G3-1
        behaviour; ``corrected`` states the value explicitly for both outcomes.
        """

        if self.tool_error_mode == TOOL_ERROR_MODE_LEGACY:
            return None
        del exit_code
        return True

    def tool_definitions(self) -> tuple[ToolDefinition, ...]:
        builders = {
            "bash": self.bash,
            "file_read": self.file_read,
            "file_write": self.file_write,
            "file_edit": self.file_edit,
            "grep": self.grep,
            "list_files": self.list_files,
        }
        return tuple(
            definition.model_copy(update={"execute": builders[definition.name]})
            for definition in BUILT_IN_TOOLS
            if definition.name in _WORKSPACE_TOOLS
        )


def _tally(source: str, search: str) -> int:
    if not search:
        return 0
    count = 0
    position = 0
    while True:
        position = source.find(search, position)
        if position == -1:
            return count
        count += 1
        position += len(search)


def _decode_capped(stored: bytes, text: str, cap: int) -> str:
    del stored
    encoded = text.encode(DEFAULT_ENCODING, errors="replace")
    if len(encoded) <= cap:
        return text
    return (
        encoded[:cap].decode(DEFAULT_ENCODING, errors="replace")
        + f"\n[output truncated: showing first {cap} of {len(encoded)} bytes]"
    )


def sandbox_tool_names() -> frozenset[str]:
    return _WORKSPACE_TOOLS
