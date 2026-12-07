"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from atlasos.planning.coding_artifacts import WorkspaceSeal, digest
from atlasos.planning.coding_oracle import GraphOracleResult, GraphTestExecution, VerificationStatus

_RUNNER = """import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("candidate", "csv_parser.py")
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)
print(json.dumps([parser.parse_csv(value) for value in json.load(sys.stdin)]))
"""


_CASES = (
    ("name,age\nAlice,27\n", [["name", "age"], ["Alice", "27"]]),
    ('city,site\n"Chicago, IL","North"\n', [["city", "site"], ["Chicago, IL", "North"]]),
    ('a,b\n"100","He said ""Hello"""\n', [["a", "b"], ["100", 'He said "Hello"']]),
    ('x\n"first, second","r""s"\n', [["x"], ["first, second", 'r"s']]),
)


_PUBLIC = "tests/test_csv_parser.py"


_PUBLIC_CASES = ("test_plain_rows", "test_blank_lines_are_ignored")


_PUBLIC_ARGS = ("-m", "pytest", "-q", "-p", "no:cacheprovider", _PUBLIC, "--junitxml=report.xml")


async def _run(root: Path, *args: str, input_data: bytes | None = None) -> tuple[int, bytes]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"}
    }
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        *args,
        cwd=root,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(input_data), timeout=15)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    assert process.returncode is not None
    return process.returncode, stdout if process.returncode == 0 else stdout + stderr


async def verify_csv(seal: WorkspaceSeal, root: Path, trusted_test: bytes) -> GraphOracleResult:
    if seal.changed_paths != ("csv_parser.py",):
        return GraphOracleResult(tests="inconclusive", oracle="inconclusive")
    candidate = await asyncio.to_thread((seal.candidate_root / "csv_parser.py").read_bytes)
    expected_digests = dict(seal.file_digests)
    if expected_digests.get(_PUBLIC) != digest(trusted_test) or expected_digests.get(
        "csv_parser.py"
    ) != digest(candidate):
        return GraphOracleResult(tests="inconclusive", oracle="inconclusive")
    with TemporaryDirectory(prefix="oracle-", dir=root) as directory:
        public = Path(directory) / "public"
        private = Path(directory) / "independent"

        def setup() -> None:
            (public / "tests").mkdir(parents=True)
            private.mkdir()
            (public / "csv_parser.py").write_bytes(candidate)
            (private / "csv_parser.py").write_bytes(candidate)
            (public / _PUBLIC).write_bytes(trusted_test)

        await asyncio.to_thread(setup)
        code, _ = await _run(public, *_PUBLIC_ARGS)
        safe = await asyncio.to_thread((public / _PUBLIC).read_bytes) == trusted_test
        report = public / "report.xml"
        junit = (
            await asyncio.to_thread(report.read_bytes)
            if await asyncio.to_thread(report.is_file)
            else None
        )
        test_execution = GraphTestExecution(
            runner_id=f"offline-csv:{Path(directory).name}",
            command=(sys.executable, "-B", *_PUBLIC_ARGS),
            patch_digest=seal.patch_digest,
            exit_code=code,
            expected_cases=_PUBLIC_CASES,
            fixture_unchanged=safe,
            junit=junit,
        )

        behavior_exit, received = await _run(
            private,
            "-I",
            "-c",
            _RUNNER,
            input_data=json.dumps([case[0] for case in _CASES]).encode("utf-8"),
        )
        try:
            behavior = json.loads(received) if behavior_exit == 0 else None
        except ValueError:
            behavior = None
        oracle: VerificationStatus = (
            "passed" if behavior == [case[1] for case in _CASES] else "failed"
        )

    return GraphOracleResult(
        oracle=oracle,
        isolation="offline_fixture",
        patch_digest=seal.patch_digest,
        test_execution=test_execution,
        runner_cleaned=True,
        oracle_evidence_digest=digest(received),
    )
