"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from anycode.types import LLMMessage, TextBlock

from atlasos.app.goal_sandbox import GoalSandboxOptions

Response = Callable[[list[LLMMessage]], list[Any]]


PROJECT_FILES: dict[str, str] = {
    "README.md": (
        "# Arithmetic project\n\n"
        "`app/calc.py` provides arithmetic helpers. `app/text.py` provides text helpers.\n"
        "The public contract requires `add` and `subtract` in `app/calc.py`.\n"
    ),
    "app/__init__.py": "",
    "app/calc.py": ('def add(a, b):\n    """Return the sum of two numbers."""\n    return a + b\n'),
    "app/text.py": (
        'def normalize(value):\n    """Collapse whitespace."""\n    return value.strip()\n'
    ),
    "tests/test_public.py": (
        "from app.calc import add, subtract\n"
        "from app.text import normalize\n"
        "\n"
        "\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n"
        "\n"
        "\n"
        "def test_subtract():\n"
        "    assert subtract(9, 4) == 5\n"
        "\n"
        "\n"
        "def test_normalize():\n"
        "    assert normalize('  x  ') == 'x'\n"
    ),
}


def git_repo(root: Path, files: dict[str, str] | None = None) -> Path:
    """Create a committed git repository; provisioning refuses a dirty worktree."""

    root.mkdir(parents=True, exist_ok=True)
    for name, text in (files or PROJECT_FILES).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    commands = (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        [
            "git",
            "-c",
            "user.email=stage-p@example.invalid",
            "-c",
            "user.name=Stage P",
            "commit",
            "-q",
            "-m",
            "initial",
        ],
    )
    for command in commands:
        subprocess.run(command, cwd=root, check=True, capture_output=True)
    return root


def text(value: str) -> Response:
    return lambda _: [TextBlock(text=value)]


def sandbox_options(source_repo: Path, factory: Callable[[Path], Any], **kwargs: Any):
    return GoalSandboxOptions(
        provider="fake",
        source_repo=source_repo,
        require_real=False,
        provider_factory=factory,
        **kwargs,
    )
