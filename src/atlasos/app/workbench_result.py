"""Private user-facing deliverables for the local Workbench, separate from replay evidence."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from atlasos.app import workbench_projection as project
from atlasos.app.workspace import run_git

_FILENAME = "workbench-result.json"


def save(run_dir: Path, answer: str | None, files: Iterable[Path] = ()) -> None:
    paths = []
    for candidate in files:
        path = candidate.resolve()
        if path.is_relative_to(run_dir.resolve()) and path.exists():
            paths.append(str(path))
    value = {"run_id": run_dir.name, "answer": answer or None, "files": list(dict.fromkeys(paths))}
    pending = run_dir / (_FILENAME + ".tmp")
    with pending.open("x", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False)
    pending.replace(run_dir / _FILENAME)


def main_files(run_dir: Path, session: dict[str, Any]) -> list[Path]:
    exported = project.obj(session.get("artifacts"))
    if exported.get("workspace_path"):
        return [Path(exported[k]) for k in ("patch_path", "workspace_path") if exported.get(k)]
    workspace = run_dir / "workspace"
    if not (workspace / ".git").is_dir():
        return []
    changes = run_git(workspace, "ls-files", "-z", "--modified", "--others", "--exclude-standard")
    if changes.returncode:
        return [workspace]
    return [workspace / name for name in changes.stdout.decode("utf-8").split("\0") if name]


def _decode(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise OSError("invalid saved result") from exc
    if not isinstance(value, dict):
        raise OSError("invalid saved result")
    return value


def load(run_dir: Path) -> dict[str, Any]:
    try:
        raw = project.bounded_file(run_dir, _FILENAME, project.MAX_JOURNAL)
    except FileNotFoundError:
        # Older Main runs also persisted their answer in the application result.
        try:
            raw = project.bounded_file(run_dir, "result.json", project.MAX_JOURNAL)
        except FileNotFoundError:
            return {"answer": None, "files": [], "recorded": False}
        legacy = _decode(raw)
        answer = legacy.get("final_output") if legacy.get("run_id") == run_dir.name else None
        return {
            "answer": answer if isinstance(answer, str) else None,
            "files": [],
            "recorded": isinstance(answer, str),
        }
    value = _decode(raw)
    if value.get("run_id") != run_dir.name:
        raise OSError("result identity mismatch")
    if (
        "answer" not in value
        or value["answer"] is not None
        and not isinstance(value["answer"], str)
        or not isinstance(value.get("files"), list)
        or any(not isinstance(item, str) for item in value["files"])
    ):
        raise OSError("invalid saved result fields")
    return {"answer": value["answer"], "files": value["files"], "recorded": True}
