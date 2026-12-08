"""Named local projects offered by an explicitly configured Workbench Host."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from atlasos.app.workspace import WorkspaceError, WorkspaceSeed, materialise, resolve_seed, run_git


def project_id(name: str) -> str:
    return "proj-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]


def valid_name(name: str) -> bool:
    return bool(
        re.fullmatch(r"[^\W_][\w -]{0,63}", name)
        and name == name.strip()
        and not re.fullmatch(r"(?i)con|prn|aux|nul|com[0-9]|lpt[0-9]", name)
    )


@dataclass(frozen=True)
class ProjectInput:
    seed: WorkspaceSeed
    commit: str

    @classmethod
    def freeze(cls, seed: WorkspaceSeed, run_dir: Path) -> ProjectInput:
        # Publish a complete private input before acknowledging the run.
        with TemporaryDirectory(dir=run_dir.parent, prefix=".project-input-") as temporary:
            staged_run = Path(temporary) / "run"
            receipt = materialise(seed, staged_run / "workspace")
            staged_run.rename(run_dir)
        return cls(seed, receipt["commit"])


class ProjectCatalog:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def names(self) -> dict[str, str]:
        return {
            project_id(path.name): path.name
            for path in sorted(self.root.iterdir())
            if valid_name(path.name)
            and not path.is_symlink()
            and not path.is_junction()
            and (path / ".git").is_dir()
        }

    def seed(self, name: str) -> WorkspaceSeed:
        return resolve_seed(name, roots=(self.root,), interactive=True)

    def create(self, name: str) -> None:
        if not valid_name(name):
            raise WorkspaceError("Invalid project name")
        destination = self.root / name
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(name)
        with TemporaryDirectory(dir=self.root, prefix=".new-") as stage:
            repo = Path(stage) / name
            repo.mkdir()
            (repo / "main.py").write_text('"""Project entry point."""\n', encoding="utf-8")
            for args in (
                ("init", "--quiet", "--initial-branch=main", "--template="),
                ("add", "--", "main.py"),
                ("commit", "--quiet", "--no-gpg-sign", "-m", "Initialize project"),
            ):
                if run_git(repo, *args).returncode:
                    raise WorkspaceError("Could not initialize project repository")
            resolve_seed(name, roots=(Path(stage),), interactive=True)
            repo.rename(destination)
