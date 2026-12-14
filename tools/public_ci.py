"""Portable product CI; no private run roots or formal experiment execution."""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import subprocess
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def offline_env() -> dict[str, str]:
    names = (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOME",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "OS",
        "LANG",
    )
    return {name: os.environ[name] for name in names if name in os.environ} | {
        "ATLASOS_RUN_LIVE_TESTS": "0",
        "ATLASOS_RUN_LIVE_SANDBOX": "0",
        "GIT_ALLOW_PROTOCOL": "file",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONUTF8": "1",
    }


def block_service_connections(log: Path) -> None:
    socketpair = getattr(socket.socketpair, "__code__", None)

    def audit(event: str, args: tuple) -> None:
        if event not in {
            "socket.connect",
            "socket.sendto",
            "socket.gethostbyname",
            "socket.getaddrinfo",
        }:
            return
        if (
            event == "socket.connect"
            and socketpair is not None
            and sys._getframe(1).f_code is socketpair
            and isinstance(args[1], tuple)
            and args[1][0] in ("127.0.0.1", "::1")
        ):
            return  # Windows asyncio uses a private socketpair for its event loop.
        with log.open("a", encoding="utf-8") as stream:
            stream.write(event + "\n")
        raise RuntimeError("Offline release check blocked a service connection")

    sys.addaudithook(audit)


def git(*args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", f"safe.directory={ROOT.as_posix()}", *args],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    ).strip()


SELECTORS = (
    "tests/unit/test_product_delivery.py",
    "tests/unit/test_app_cli.py",
    "tests/integration/test_tool_governance_workbench.py",
    "tests/integration/test_graph_read_recovery.py",
    "tests/integration/test_graph_json_reply.py",
    "tests/integration/test_graph_json_handoff.py",
    "tests/integration/test_graph_turns.py",
    "tests/integration/test_planner_binding_sources.py",
    "tests/integration/test_planner_coding_contract.py",
    "tests/integration/test_observability.py",
    "tests/integration/test_workbench_v1.py",
    "tests/unit/test_workbench_projection.py",
    "tests/unit/test_replay_sources.py",
    "tests/unit/test_mcp_governance.py",
    "tests/unit/test_remote_mcp.py",
    "tests/unit/test_remote_plan.py",
    "tests/unit/test_workflow.py",
    "tests/unit/test_vnext_context_authz.py",
    "tests/unit/test_delegation_routing.py",
    "tests/unit/test_app_approvals.py",
    "tests/unit/test_public_ci.py",
)


def write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_summary(ids: list[str], phases: list[dict], exit_code: int) -> dict:
    complete = bool(ids) and len(ids) == len(set(ids))
    for node in ids:
        reports = [row for row in phases if row["id"] == node]
        complete = complete and sorted(row["phase"] for row in reports) == [
            "call",
            "setup",
            "teardown",
        ]
    complete = complete and all(row["id"] in ids for row in phases)
    counts = Counter(row["outcome"] for row in phases if row["phase"] == "call")
    passed = (
        exit_code == 0
        and complete
        and all(row["outcome"] == "passed" and not row.get("xfail") for row in phases)
    )
    return {
        "status": "passed" if passed else "not_passed",
        "pytest_exit_code": exit_code,
        "collected": len(ids),
        "call_counts": dict(counts),
        "all_three_phases_present": complete,
        "nonpassing_phases": [
            row for row in phases if row["outcome"] != "passed" or row.get("xfail")
        ],
        "note": "A skipped Windows symlink check is unexecuted coverage, never a pass.",
    }


def pytest_child(out: Path) -> int:
    import pytest

    block_service_connections(out / "network-denials.log")
    ids: list[str] = []
    phases: list[dict] = []

    class Capture:
        def pytest_collection_finish(self, session: pytest.Session) -> None:
            ids.extend(item.nodeid for item in session.items)
            write(out / "collection.json", ids)

        def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
            row = {
                "id": report.nodeid,
                "phase": report.when,
                "outcome": report.outcome,
                "xfail": getattr(report, "wasxfail", None),
                "detail": report.longreprtext if not report.passed else "",
            }
            phases.append(row)
            with (out / "phases.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")

    code = int(
        pytest.main(
            [
                "-o",
                "addopts=",
                "-p",
                "pytest_asyncio.plugin",
                "-p",
                "no:cacheprovider",
                "-m",
                "not live",
                "--full-trace",
                "-ra",
                "-q",
                "--color=no",
                f"--junitxml={out / 'junit.xml'}",
                # The existing FakeSandbox maps literal /tmp/ paths into its workspace.
                # Keep the host scratch name distinct so it cannot be remapped twice.
                f"--basetemp={out / 'work'}",
                *SELECTORS,
            ],
            plugins=[Capture()],
        )
    )
    result = test_summary(ids, phases, code)
    write(out / "result.json", result)
    print(json.dumps(result))
    return 0 if result["status"] == "passed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("quality", "tests", "_tests"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    if args.stage == "_tests":
        return pytest_child(out)
    out.mkdir(parents=True, exist_ok=False)
    env = offline_env()
    write(
        out / "environment.json",
        {
            "python": sys.version,
            "platform": platform.platform(),
            "versions": {
                name: version(name) for name in ("anycode-py", "pytest", "mcp", "ruff", "pyright")
            },
            "git_head": git("rev-parse", "HEAD"),
            "production_tree": git("rev-parse", "HEAD:src"),
            "worktree": git("status", "--short"),
        },
    )
    if args.stage == "tests":
        commands = {
            "pytest": [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve()),
                "_tests",
                "--output",
                str(out),
            ]
        }
    else:
        commands = {
            "ruff": [sys.executable, "-m", "ruff", "check", "."],
            "format": [sys.executable, "-m", "ruff", "format", "--check", "."],
            "pyright": [sys.executable, "-m", "pyright", "--pythonpath", sys.executable],
        }
    results = []
    for name, command in commands.items():
        with (out / f"{name}.log").open("wb") as log:
            run = subprocess.run(
                command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=False
            )
        results.append({"name": name, "command": command, "exit_code": run.returncode})
        print(f"{name}: exit {run.returncode}", flush=True)
    write(out / "commands.json", results)
    return int(any(row["exit_code"] for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
