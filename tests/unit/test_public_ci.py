"""Partial, skipped or failed execution must not become a green product gate."""

import pytest
from tools.public_ci import test_summary as summarize


@pytest.mark.parametrize("problem", [None, "skip", "xfail", "teardown", "missing", "exit", "empty"])
def test_public_gate_requires_complete_real_passes(problem):
    phases = [
        {"id": "case", "phase": phase, "outcome": "passed", "xfail": None}
        for phase in ("setup", "call", "teardown")
    ]
    if problem == "skip":
        phases[1]["outcome"] = "skipped"
    elif problem == "xfail":
        phases[1]["xfail"] = "expected"
    elif problem == "teardown":
        phases[2]["outcome"] = "failed"
    elif problem == "missing":
        phases.pop()
    result = summarize([] if problem == "empty" else ["case"], phases, int(problem == "exit"))
    assert (result["status"] == "passed") is (problem is None)
