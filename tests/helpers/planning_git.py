"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

import subprocess
from pathlib import Path


def git(repo: Path, *args: str, data: bytes | None = None) -> str:
    return (
        subprocess.run(
            [
                "git",
                "-c",
                "core.autocrlf=false",
                "-c",
                "user.name=Offline Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgSign=false",
                "-C",
                str(repo),
                *args,
            ],
            input=data,
            capture_output=True,
            check=True,
            timeout=10,
        )
        .stdout.decode("utf-8")
        .strip()
    )


def commit_files(repo: Path, *paths: str) -> str:
    if not (repo / ".git").exists():
        git(repo, "init", "-q")
    git(repo, "add", "--force", "--", *paths)
    git(repo, "commit", "-qm", "Offline Planner fixture")
    return git(repo, "rev-parse", "HEAD")
