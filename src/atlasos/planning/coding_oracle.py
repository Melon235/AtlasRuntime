"""Trusted Host result contract for independent Graph Coding verification."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, NamedTuple
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict, Field

from atlasos.planning.coding_artifacts import WorkspaceSeal, digest

VerificationStatus = Literal["passed", "failed", "not_run", "inconclusive"]
GraphOracle = Callable[[WorkspaceSeal], Awaitable["GraphOracleResult"]]


class TestObservation(NamedTuple):
    status: VerificationStatus
    collected: int
    executed: int | None
    errors: tuple[str, ...] = ()


class GraphTestExecution(BaseModel):
    """Trusted runner observations and the JUnit bytes returned by pytest."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    runner_id: str = Field(min_length=1)
    command: tuple[str, ...] = Field(min_length=1)
    patch_digest: str
    exit_code: int | None
    fixture_unchanged: bool
    expected_cases: tuple[str, ...] = Field(min_length=1)
    junit: bytes | None = Field(default=None, exclude=True, max_length=1024 * 1024)

    def observe(self, seal: WorkspaceSeal) -> TestObservation:
        if self.patch_digest != seal.patch_digest or not self.fixture_unchanged:
            return TestObservation(
                "inconclusive", 0, None, ("test evidence does not match the seal or fixture",)
            )
        if not self.junit:
            return TestObservation("inconclusive", 0, None, ("missing pytest JUnit report",))
        try:
            root = ElementTree.fromstring(self.junit)
            suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
            if not suites or any(suite.tag != "testsuite" for suite in suites):
                return TestObservation("inconclusive", 0, None, ("invalid pytest JUnit structure",))
            cases = [case for suite in suites for case in suite.findall("testcase")]
            errors = [error for case in cases for error in case.findall("error")]
            failures = [failure for case in cases for failure in case.findall("failure")]
            skipped = sum(len(case.findall("skipped")) for case in cases)
            error_messages = tuple(
                error.get("message") or "pytest execution error" for error in errors
            )
            counts_match = (
                sum(int(suite.attrib["tests"]) for suite in suites) == len(cases)
                and sum(int(suite.attrib["skipped"]) for suite in suites) == skipped
                and sum(int(suite.attrib["errors"]) for suite in suites) == len(errors)
                and sum(int(suite.attrib["failures"]) for suite in suites) == len(failures)
            )
            actual = sorted(case.attrib["name"] for case in cases)
        except (ElementTree.ParseError, KeyError, ValueError):
            return TestObservation("inconclusive", 0, None, ("invalid pytest JUnit report",))
        if not counts_match:
            return TestObservation(
                "inconclusive", 0, None, (*error_messages, "pytest JUnit counts disagree")
            )
        collected = len(cases)
        expected = len(set(actual)) == collected and actual == sorted(self.expected_cases)
        if errors:
            # In standard pytest JUnit, a setup error prevents the test body from running.
            setup_only = (
                self.exit_code == 1
                and expected
                and not failures
                and not skipped
                and all(len(case.findall("error")) == 1 for case in cases)
                and all(message.startswith('failed on setup with "') for message in error_messages)
            )
            return TestObservation(
                "inconclusive", collected, 0 if setup_only else None, error_messages
            )
        if self.exit_code == 5 and not cases:
            return TestObservation("not_run", 0, 0, ("pytest collected no tests",))
        if self.exit_code not in (0, 1) or not expected:
            return TestObservation(
                "inconclusive", collected, None, ("missing or inconsistent pytest outcome",)
            )
        unexpected = tuple(
            message
            for failure in failures
            if (message := failure.get("message") or "unclassified pytest failure")
            != "AssertionError"
            and not message.startswith("AssertionError:")
        )
        if unexpected:
            return TestObservation("inconclusive", collected, None, unexpected)
        if any(
            child.tag not in {"skipped", "failure", "system-out", "system-err", "properties"}
            for case in cases
            for child in case
        ) or any(len(case.findall("failure") + case.findall("skipped")) > 1 for case in cases):
            return TestObservation(
                "inconclusive", collected, None, ("ambiguous pytest testcase outcome",)
            )
        if failures and self.exit_code == 1:
            return TestObservation("failed", collected, None if skipped else collected)
        if not failures and not skipped and self.exit_code == 0:
            return TestObservation("passed", collected, collected)
        return TestObservation(
            "inconclusive", collected, None, ("pytest did not confirm the expected tests passed",)
        )


class GraphOracleResult(BaseModel):
    """Observed verification results. The Worker has no access to this interface."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    tests: VerificationStatus = "not_run"
    oracle: VerificationStatus = "not_run"
    isolation: Literal["offline_fixture", "isolated_sandbox"] | None = None
    patch_digest: str | None = None
    test_exit_code: int | None = None
    tests_collected: int = Field(default=0, ge=0)
    tests_executed: int | None = Field(default=None, ge=0)
    test_errors: tuple[str, ...] = ()
    test_execution: GraphTestExecution | None = None
    runner_cleaned: bool | None = None
    test_evidence_digest: str | None = None
    oracle_evidence_digest: str | None = None

    def with_observed_tests(self, seal: WorkspaceSeal) -> GraphOracleResult:
        execution = self.test_execution
        if execution is None:
            not_run = self.tests == "not_run"
            return self.model_copy(
                update={
                    "tests": "not_run" if not_run else "inconclusive",
                    "test_exit_code": None,
                    "tests_collected": 0,
                    "tests_executed": 0 if not_run else None,
                    "test_errors": ()
                    if not_run
                    else ("missing trusted pytest execution evidence",),
                    "test_evidence_digest": None,
                }
            )
        status, collected, executed, errors = execution.observe(seal)
        return self.model_copy(
            update={
                "tests": status,
                "test_exit_code": execution.exit_code,
                "tests_collected": collected,
                "tests_executed": executed,
                "test_errors": errors,
                "test_evidence_digest": digest(execution.junit) if execution.junit else None,
            }
        )

    def passed_for(self, seal: WorkspaceSeal) -> bool:
        return bool(
            self.tests == self.oracle == "passed"
            and self.test_exit_code == 0
            and self.tests_executed is not None
            and self.tests_executed > 0
            and self.test_execution is not None
            and self.test_execution.observe(seal).status == "passed"
            and self.patch_digest == seal.patch_digest
            and self.isolation is not None
            and self.runner_cleaned is True
            and self.test_evidence_digest
            and self.oracle_evidence_digest
        )
