"""Bounded, read-only repository explorer for Phase 2B planning.

The explorer operates solely over a Host-pinned ``RepoSnapshot`` using an explicit read-only
``ExplorerPrincipal``. It performs no shell execution, no file writes, and no network access.
Repository bytes are treated as untrusted data and returned as SHA-256-pinned ``EvidenceRef``
records bounded by request count, byte count, file count, path depth, and elapsed time.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import subprocess
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal

from atlasos.ownership.paths import OwnershipPathError
from atlasos.planning.ir import EvidenceRef, PlanError, RepoSnapshotRef, canonical_sha256
from atlasos.planning.paths import portable_path

_SECRET_BASENAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "id_rsa*",
    "id_ed25519*",
    "*secret*",
    "*credential*",
)

_SECRET_DIR_SEGMENTS: frozenset[str] = frozenset({".git", ".aws", ".ssh", ".gnupg"})


class ExplorerError(PlanError):
    """Base error for bounded repository exploration failures."""


class ExplorerDenied(ExplorerError):
    """Raised when principal, snapshot, secret, tracked-file, or symlink policy forbids access."""


class ExplorerLimitExceeded(ExplorerError):
    """Raised when exploration exceeds request, byte, file, depth, or time limits."""


class ExplorerRejected(ExplorerError):
    """Raised when a target file is binary, invalid UTF-8, or malformed."""


@dataclass(frozen=True)
class ExplorerPrincipal:
    """Read-only principal issued by the Host for one run and pinned snapshot."""

    principal_id: str
    run_id: str
    snapshot_id: str
    read_only: Literal[True] = True

    def __post_init__(self) -> None:
        if self.read_only is not True:
            raise ExplorerDenied(
                "explorer principal must be read_only=True",
                reason_code="EXPLORER_WRITE_FORBIDDEN",
            )
        if not self.principal_id.strip() or not self.run_id.strip() or not self.snapshot_id.strip():
            raise ExplorerDenied(
                "explorer principal requires principal_id, run_id, and snapshot_id",
                reason_code="EXPLORER_INVALID_PRINCIPAL",
            )


@dataclass(frozen=True)
class ExplorerLimits:
    """Hard bounds enforced by ``RepositoryExplorer`` on every operation."""

    max_requests: int = 32
    max_total_bytes: int = 64 * 1024
    max_files: int = 24
    max_depth: int = 8
    max_seconds: float = 10.0
    max_single_read_bytes: int = 16 * 1024
    max_returned_bytes: int = 64 * 1024
    max_list_entries: int = 200
    max_search_matches: int = 50
    max_line_span: int = 200

    def __post_init__(self) -> None:
        for field_name in (
            "max_requests",
            "max_total_bytes",
            "max_files",
            "max_depth",
            "max_single_read_bytes",
            "max_returned_bytes",
            "max_list_entries",
            "max_search_matches",
            "max_line_span",
        ):
            if getattr(self, field_name) <= 0:
                raise ValueError(f"{field_name} must be positive")
        if not 0 < self.max_seconds <= 300:
            raise ValueError("max_seconds must be in (0, 300]")


_OBJECT_ID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
_REGULAR_BLOB_MODES = frozenset({"100644", "100755"})
_MAX_SNAPSHOT_PATHS = 256
_GIT_METADATA_TIMEOUT = 10.0


def _read_git(root: Path, *args: str, timeout: float = _GIT_METADATA_TIMEOUT) -> bytes:
    # Resolve only local Git objects. Ignore environment overrides for repository selection.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
    )
    try:
        proc = subprocess.run(
            ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(root), *args],
            env=env,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ExplorerLimitExceeded(
            "explorer time limit exceeded while reading a Git object",
            reason_code="TIME_LIMIT_EXCEEDED",
        ) from error
    except OSError as error:
        raise ExplorerError("local Git is unavailable", reason_code="GIT_UNAVAILABLE") from error
    if proc.returncode:
        raise ExplorerError(
            "the pinned object is unavailable in the local Git repository",
            reason_code="SNAPSHOT_OBJECT_UNAVAILABLE",
        )
    return proc.stdout


@dataclass(frozen=True)
class _SnapshotFile:
    path: str
    object_id: str
    mode: str
    size: int


@dataclass(frozen=True)
class RepoSnapshot:
    """Approved paths from a real local Git commit, independent of checkout state."""

    snapshot_id: str
    root_dir: Path
    commit_sha: str
    tree_sha: str
    files: tuple[_SnapshotFile, ...]
    workspace_root: str = "/workspace/project"

    @classmethod
    def from_directory(
        cls,
        root_dir: str | Path,
        *,
        snapshot_id: str,
        commit_sha: str,
        tracked_files: Iterable[str],
        workspace_root: str = "/workspace/project",
    ) -> RepoSnapshot:
        root = Path(root_dir).resolve()
        if not root.is_dir() or not _OBJECT_ID.fullmatch(commit_sha) or not snapshot_id.strip():
            raise ExplorerError(
                "snapshot requires a repository root, ID and complete commit object ID",
                reason_code="INVALID_SNAPSHOT",
            )

        approved: set[str] = set()
        folded: set[str] = set()
        for raw in tracked_files:
            try:
                path = portable_path(raw)
            except OwnershipPathError as error:
                raise ExplorerDenied(
                    "snapshot contains an unsafe tracked path", reason_code="INVALID_TRACKED_PATH"
                ) from error
            if path in approved:
                continue
            if path.casefold() in folded:
                raise ExplorerDenied(
                    "snapshot contains equivalent Windows paths", reason_code="INVALID_TRACKED_PATH"
                )
            approved.add(path)
            folded.add(path.casefold())
            if len(approved) > _MAX_SNAPSHOT_PATHS:
                raise ExplorerError(
                    "too many approved snapshot paths", reason_code="INVALID_SNAPSHOT"
                )

        top = _read_git(root, "rev-parse", "--show-toplevel").decode("utf-8").rstrip("\r\n")
        if Path(top).resolve() != root:
            raise ExplorerError(
                "snapshot root is not the Git repository root", reason_code="INVALID_SNAPSHOT"
            )
        actual = (
            _read_git(root, "rev-parse", "--verify", f"{commit_sha}^{{commit}}")
            .decode("ascii")
            .strip()
        )
        if actual != commit_sha:
            raise ExplorerError(
                "snapshot identity must name a commit", reason_code="INVALID_SNAPSHOT"
            )
        tree = (
            _read_git(root, "rev-parse", "--verify", f"{commit_sha}^{{tree}}")
            .decode("ascii")
            .strip()
        )
        files: dict[str, _SnapshotFile] = {}
        paths = sorted(approved)
        # Keep each command within the Windows argument limit, including long approved paths.
        for offset in range(0, len(paths), 12):
            group = paths[offset : offset + 12]
            entries = _read_git(root, "ls-tree", "-z", "-l", "--full-tree", tree, "--", *group)
            for entry in entries.split(b"\x00"):
                if not entry:
                    continue
                metadata, name = entry.split(b"\t", 1)
                mode, _, object_id, size = metadata.decode("ascii").split()
                path = name.decode("utf-8")
                if path in approved:
                    if not _OBJECT_ID.fullmatch(object_id) or (
                        mode in _REGULAR_BLOB_MODES and not size.isdecimal()
                    ):
                        raise ExplorerError(
                            "the pinned commit has unreadable blob metadata",
                            reason_code="SNAPSHOT_OBJECT_UNAVAILABLE",
                        )
                    blob_size = int(size) if size.isdecimal() else -1
                    files[path] = _SnapshotFile(path, object_id, mode, blob_size)
        if files.keys() != approved:
            raise ExplorerError(
                "an approved path is absent from the pinned commit tree",
                reason_code="SNAPSHOT_PATH_MISSING",
            )
        return cls(
            snapshot_id,
            root,
            commit_sha,
            tree,
            tuple(files[path] for path in paths),
            workspace_root,
        )

    @property
    def tracked_files(self) -> frozenset[str]:
        return frozenset(item.path for item in self.files)

    @property
    def manifest_digest(self) -> str:
        return canonical_sha256(
            {
                "snapshot_id": self.snapshot_id,
                "commit_sha": self.commit_sha,
                "tree_sha": self.tree_sha,
                "workspace_root": self.workspace_root,
                "approved_files": [(f.path, f.object_id, f.mode, f.size) for f in self.files],
            }
        )

    def to_ref(self) -> RepoSnapshotRef:
        return RepoSnapshotRef(
            snapshot_id=self.snapshot_id,
            commit_sha=self.commit_sha,
            manifest_digest=self.manifest_digest,
            workspace_root=self.workspace_root,
        )

    def verify(self) -> None:
        current = self.from_directory(
            self.root_dir,
            snapshot_id=self.snapshot_id,
            commit_sha=self.commit_sha,
            tracked_files=self.tracked_files,
            workspace_root=self.workspace_root,
        )
        if self != current:
            raise ExplorerDenied("pinned commit tree has changed", reason_code="SNAPSHOT_DRIFT")

    def _read_blob(self, file: _SnapshotFile, timeout: float) -> bytes:
        raw = _read_git(self.root_dir, "cat-file", "blob", file.object_id, timeout=timeout)
        header = f"blob {len(raw)}\x00".encode("ascii")
        if len(file.object_id) == 40:
            digest = hashlib.sha1(header + raw, usedforsecurity=False).hexdigest()
        else:
            digest = hashlib.sha256(header + raw).hexdigest()
        if len(raw) != file.size or digest != file.object_id:
            raise ExplorerDenied("pinned blob identity has changed", reason_code="SNAPSHOT_DRIFT")
        return raw


@dataclass(frozen=True)
class ExplorerCounters:
    """Observed resource consumption for one exploration session."""

    requests: int
    bytes_read: int
    bytes_returned: int
    files_read: int
    elapsed_seconds: float


class RepositoryExplorer:
    """Deterministic, read-only, bounded repository explorer."""

    def __init__(
        self,
        *,
        snapshot: RepoSnapshot,
        principal: ExplorerPrincipal,
        limits: ExplorerLimits | None = None,
        clock: Callable[[], float] | None = None,
        extra_denied_patterns: Iterable[str] = (),
    ) -> None:
        if principal.snapshot_id != snapshot.snapshot_id:
            raise ExplorerDenied(
                "explorer principal snapshot_id does not match snapshot",
                reason_code="SNAPSHOT_PRINCIPAL_MISMATCH",
            )
        self._snapshot = snapshot
        self._principal = principal
        self._limits = limits or ExplorerLimits()
        self._clock = clock or time.monotonic
        self._started_at = self._clock()
        self._extra_denied = tuple(extra_denied_patterns)

        self._files = {file.path: file for file in snapshot.files}
        self._snapshot_digest = snapshot.manifest_digest
        self._requests = 0
        self._bytes_read = 0
        self._bytes_returned = 0
        self._files_seen: set[str] = set()
        self._evidence: dict[str, EvidenceRef] = {}

    @property
    def principal(self) -> ExplorerPrincipal:
        return self._principal

    @property
    def snapshot(self) -> RepoSnapshot:
        return self._snapshot

    @property
    def limits(self) -> ExplorerLimits:
        return self._limits

    def counters(self) -> ExplorerCounters:
        return ExplorerCounters(
            requests=self._requests,
            bytes_read=self._bytes_read,
            bytes_returned=self._bytes_returned,
            files_read=len(self._files_seen),
            elapsed_seconds=max(0.0, self._clock() - self._started_at),
        )

    def evidence_catalog(self) -> dict[str, EvidenceRef]:
        """All pinned evidence refs emitted by this explorer, keyed by deterministic ID."""

        return {key: self._evidence[key] for key in sorted(self._evidence)}

    def list_files(self, *, prefix: str = "") -> EvidenceRef:
        """List approved non-secret tracked files under an optional relative prefix."""

        self._consume_request()
        normalized_prefix = ""
        if prefix:
            normalized_prefix = self._normalize_rel_path(prefix, allow_dir=True)
            self._check_depth(normalized_prefix)

        matches: list[str] = []
        for rel in sorted(self._files):
            if normalized_prefix and not (
                rel == normalized_prefix or rel.startswith(normalized_prefix + "/")
            ):
                continue
            if self._is_secret_path(rel) or self._files[rel].mode not in _REGULAR_BLOB_MODES:
                continue
            if self._path_depth(rel) > self._limits.max_depth:
                continue
            matches.append(rel)
            if len(matches) >= self._limits.max_list_entries:
                break

        excerpt = "\n".join(matches)
        encoded = excerpt.encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        target_path = normalized_prefix or "."
        evidence_id = self._make_evidence_id(
            kind="directory_listing",
            path=target_path,
            start_line=1,
            end_line=max(1, len(matches)),
            digest=digest,
        )
        ref = EvidenceRef(
            evidence_id=evidence_id,
            snapshot_id=self._snapshot.snapshot_id,
            snapshot_digest=self._snapshot_digest,
            path=target_path,
            start_line=1,
            end_line=max(1, len(matches)),
            content_sha256=digest,
            excerpt=excerpt,
            byte_length=len(encoded),
            kind="directory_listing",
        )
        self._consume_returned(len(encoded))
        self._evidence[evidence_id] = ref
        return ref

    def read_file(
        self,
        path: str,
        *,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> EvidenceRef:
        """Read a bounded UTF-8 slice from an approved tracked file."""

        self._consume_request()
        if start_line < 1:
            raise ExplorerRejected("start_line must be >= 1", reason_code="INVALID_LINE_RANGE")
        if end_line is not None and end_line < start_line:
            raise ExplorerRejected(
                "end_line must be >= start_line", reason_code="INVALID_LINE_RANGE"
            )

        rel = self._normalize_rel_path(path, allow_dir=False)
        self._check_depth(rel)
        self._check_allowed_file(rel)
        text = self._read_utf8_text(rel)

        lines = text.splitlines()
        total_lines = max(1, len(lines))
        effective_end = (
            min(total_lines, end_line)
            if end_line is not None
            else min(total_lines, start_line + self._limits.max_line_span - 1)
        )
        if effective_end - start_line + 1 > self._limits.max_line_span:
            effective_end = start_line + self._limits.max_line_span - 1
        if start_line > total_lines:
            raise ExplorerRejected(
                f"start_line {start_line} exceeds file length {total_lines} for {rel!r}",
                reason_code="INVALID_LINE_RANGE",
            )

        slice_lines = lines[start_line - 1 : effective_end] if lines else []
        excerpt = "\n".join(slice_lines)
        encoded = excerpt.encode("utf-8")
        if len(encoded) > self._limits.max_single_read_bytes:
            raise ExplorerLimitExceeded(
                f"file slice exceeds max_single_read_bytes ({len(encoded)} > "
                f"{self._limits.max_single_read_bytes})",
                reason_code="SINGLE_READ_LIMIT_EXCEEDED",
            )

        digest = hashlib.sha256(encoded).hexdigest()
        actual_end = max(start_line, effective_end)
        evidence_id = self._make_evidence_id(
            kind="file_slice",
            path=rel,
            start_line=start_line,
            end_line=actual_end,
            digest=digest,
        )
        ref = EvidenceRef(
            evidence_id=evidence_id,
            snapshot_id=self._snapshot.snapshot_id,
            snapshot_digest=self._snapshot_digest,
            path=rel,
            start_line=start_line,
            end_line=actual_end,
            content_sha256=digest,
            excerpt=excerpt,
            byte_length=len(encoded),
            kind="file_slice",
        )
        self._consume_returned(len(encoded))
        self._evidence[evidence_id] = ref
        return ref

    def search(
        self,
        pattern: str,
        *,
        path_prefix: str = "",
        regex: bool = False,
    ) -> list[EvidenceRef]:
        """Search approved tracked text files and return bounded line-pinned evidence refs."""

        self._consume_request()
        if not pattern:
            raise ExplorerRejected("search pattern must not be empty", reason_code="EMPTY_QUERY")
        if regex:
            raise ExplorerRejected(
                "regex is unavailable with bounded search", reason_code="REGEX_UNSUPPORTED"
            )
        if len(pattern) > 512:
            raise ExplorerRejected("search query exceeds its bound", reason_code="QUERY_TOO_LONG")
        normalized_prefix = ""
        if path_prefix:
            normalized_prefix = self._normalize_rel_path(path_prefix, allow_dir=True)
            self._check_depth(normalized_prefix)

        results: list[EvidenceRef] = []
        result_bytes = 0
        for rel in sorted(self._files):
            if normalized_prefix and not (
                rel == normalized_prefix or rel.startswith(normalized_prefix + "/")
            ):
                continue
            if self._is_secret_path(rel) or self._files[rel].mode not in _REGULAR_BLOB_MODES:
                continue
            if self._path_depth(rel) > self._limits.max_depth:
                continue
            self._check_time()
            try:
                text = self._read_utf8_text(rel)
            except ExplorerRejected:
                # Skip binary files during repo-wide search.
                continue

            for line_no, line in enumerate(text.splitlines(), 1):
                if pattern not in line:
                    continue
                encoded = line.encode("utf-8")
                if len(encoded) > self._limits.max_single_read_bytes:
                    raise ExplorerLimitExceeded(
                        "search match exceeds max_single_read_bytes",
                        reason_code="SINGLE_READ_LIMIT_EXCEEDED",
                    )
                result_bytes += len(encoded)
                self._check_returned_budget(result_bytes)
                digest = hashlib.sha256(encoded).hexdigest()
                evidence_id = self._make_evidence_id(
                    kind="search_match",
                    path=rel,
                    start_line=line_no,
                    end_line=line_no,
                    digest=digest,
                )
                ref = EvidenceRef(
                    evidence_id=evidence_id,
                    snapshot_id=self._snapshot.snapshot_id,
                    snapshot_digest=self._snapshot_digest,
                    path=rel,
                    start_line=line_no,
                    end_line=line_no,
                    content_sha256=digest,
                    excerpt=line,
                    byte_length=len(encoded),
                    kind="search_match",
                )
                results.append(ref)
                if len(results) >= self._limits.max_search_matches:
                    break
            if len(results) >= self._limits.max_search_matches:
                break
        self._consume_returned(result_bytes)
        self._evidence.update((ref.evidence_id, ref) for ref in results)
        return results

    def _check_time(self) -> float:
        remaining = self._limits.max_seconds - (self._clock() - self._started_at)
        if remaining <= 0:
            raise ExplorerLimitExceeded(
                "explorer time limit exceeded", reason_code="TIME_LIMIT_EXCEEDED"
            )
        return remaining

    def _consume_request(self) -> None:
        self._check_time()
        if self._requests >= self._limits.max_requests:
            raise ExplorerLimitExceeded(
                f"explorer request limit exceeded ({self._limits.max_requests})",
                reason_code="REQUEST_LIMIT_EXCEEDED",
            )
        self._requests += 1

    def _consume_returned(self, byte_count: int) -> None:
        self._check_time()
        self._check_returned_budget(byte_count)
        self._bytes_returned += byte_count

    def _check_returned_budget(self, byte_count: int) -> None:
        if self._bytes_returned + byte_count > self._limits.max_returned_bytes:
            raise ExplorerLimitExceeded(
                "explorer evidence byte limit exceeded", reason_code="EVIDENCE_BYTE_LIMIT_EXCEEDED"
            )

    def _consume_file(self, rel_path: str) -> None:
        if rel_path in self._files_seen:
            return
        if len(self._files_seen) >= self._limits.max_files:
            raise ExplorerLimitExceeded(
                f"explorer file limit exceeded ({self._limits.max_files})",
                reason_code="FILE_LIMIT_EXCEEDED",
            )
        self._files_seen.add(rel_path)

    def _normalize_rel_path(self, raw: str, *, allow_dir: bool) -> str:
        try:
            return portable_path(raw, allow_directory=allow_dir).removesuffix("/")
        except OwnershipPathError as error:
            raise ExplorerDenied(
                f"rejected path {raw!r}: {error}", reason_code="PATH_ESCAPE_DENIED"
            ) from error

    @staticmethod
    def _path_depth(rel_path: str) -> int:
        if not rel_path:
            return 0
        return len(posixpath.normpath(rel_path).split("/"))

    def _check_depth(self, rel_path: str) -> None:
        if self._path_depth(rel_path) > self._limits.max_depth:
            raise ExplorerLimitExceeded(
                f"path {rel_path!r} exceeds max_depth={self._limits.max_depth}",
                reason_code="DEPTH_LIMIT_EXCEEDED",
            )

    def _is_secret_path(self, rel_path: str) -> bool:
        parts = rel_path.casefold().split("/")
        if any(part in _SECRET_DIR_SEGMENTS for part in parts):
            return True
        name = parts[-1].lower()
        lowered_rel = rel_path.lower()
        for pattern in (*_SECRET_BASENAME_PATTERNS, *self._extra_denied):
            if fnmatch(name, pattern.lower()) or fnmatch(lowered_rel, pattern.lower()):
                return True
        return False

    def _check_allowed_file(self, rel_path: str) -> None:
        if self._is_secret_path(rel_path):
            raise ExplorerDenied(
                f"access to secret path {rel_path!r} is forbidden",
                reason_code="SECRET_PATH_DENIED",
            )
        if rel_path not in self._files:
            raise ExplorerDenied(
                f"untracked path {rel_path!r} is outside the pinned snapshot manifest",
                reason_code="UNTRACKED_PATH_DENIED",
            )

    def _read_utf8_text(self, rel_path: str) -> str:
        file = self._files[rel_path]
        if file.mode not in _REGULAR_BLOB_MODES:
            raise ExplorerDenied(
                f"symlink or non-regular Git entry rejected at {rel_path!r}",
                reason_code="NON_REGULAR_GIT_ENTRY",
            )
        if file.size > self._limits.max_single_read_bytes:
            raise ExplorerLimitExceeded(
                "explorer single-read byte limit exceeded", reason_code="SINGLE_READ_LIMIT_EXCEEDED"
            )
        if self._bytes_read + file.size > self._limits.max_total_bytes:
            raise ExplorerLimitExceeded(
                "explorer total byte limit exceeded", reason_code="BYTE_LIMIT_EXCEEDED"
            )
        remaining = self._check_time()
        self._consume_file(rel_path)
        # Reserve the entire immutable blob before opening. Failed/timed-out reads
        # are charged conservatively. Git's declared blob length is verified on return.
        self._bytes_read += file.size
        raw = self._snapshot._read_blob(file, remaining)
        self._check_time()
        if b"\x00" in raw:
            raise ExplorerRejected(
                f"binary file {rel_path!r} is rejected",
                reason_code="BINARY_FILE_REJECTED",
            )
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ExplorerRejected(
                f"non-UTF-8 file {rel_path!r} is rejected",
                reason_code="BINARY_FILE_REJECTED",
            ) from error

    def _make_evidence_id(
        self,
        *,
        kind: str,
        path: str,
        start_line: int,
        end_line: int,
        digest: str,
    ) -> str:
        short = hashlib.sha256(
            f"{self._snapshot_digest}|{kind}|{path}|{start_line}|{end_line}|{digest}".encode()
        ).hexdigest()[:12]
        return f"ev-{short}"
