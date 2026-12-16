"""Host-owned lifetime for one Planner proposal and its admitted AnyCode execution."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from anycode.types import LLMAdapter

from atlasos.budget import RunBudgetState
from atlasos.planning.compiler import PlanCompilationError, PlanCompiler, PlanValidationRejection
from atlasos.planning.explorer import RepositoryExplorer
from atlasos.planning.ir import (
    FrozenExecutionPlan,
    FrozenPlanDriftError,
    PlanError,
    PlanRequest,
    RawPlanCandidate,
    ValidatedNodeInfo,
)
from atlasos.planning.planner import Planner, PlannerConfig, PlannerResult
from atlasos.planning.read_contract import ReadContract
from atlasos.planning.validator import catalog_identity, validate_plan
from atlasos.workers.catalog import WorkerCatalog


class PlanningRun:
    """The trusted Host constructs this envelope and owns its Planner, plan and budget.

    Proposal values and plan digests carry no authority outside the issuing envelope.
    """

    def __init__(
        self,
        request: PlanRequest,
        *,
        explorer: RepositoryExplorer,
        limit_tokens: int,
        catalog: WorkerCatalog | None = None,
        approved_evidence_ids: Iterable[str] | None = None,
        json_reply_hint: bool = False,
        read_contract: ReadContract | None = None,
    ) -> None:
        snapshot = explorer.snapshot
        if (
            request.repo_snapshot != snapshot.to_ref()
            or request.host_policy_snapshot.workspace_root != snapshot.workspace_root
            or explorer.principal.run_id != request.run_id
        ):
            raise PlanError(
                "Host request differs from its Explorer identity", reason_code="SNAPSHOT_DRIFT"
            )
        evidence = explorer.evidence_catalog()
        approved = set(evidence if approved_evidence_ids is None else approved_evidence_ids)
        if not approved <= evidence.keys():
            raise PlanError(
                "Host approved an unknown evidence reference", reason_code="EVIDENCE_DRIFT"
            )
        self._request = request
        self._snapshot = snapshot
        self._evidence = {key: evidence[key] for key in sorted(approved)}
        self._catalog = catalog or WorkerCatalog()
        self._json_reply_hint = json_reply_hint
        self._read_contract = read_contract
        self._catalog_digest = catalog_identity(self._catalog)
        self._budget = RunBudgetState(limit_tokens=limit_tokens)
        self._proposal: PlannerResult | None = None
        self._planned = False
        self._frozen: FrozenExecutionPlan | None = None
        self._started = False

    @property
    def read_contract(self) -> ReadContract | None:
        return self._read_contract

    def budget_snapshot(self) -> dict[str, Any]:
        """Expose accounting without exposing a replaceable budget object."""
        return self._budget.as_dict()

    def _check_host(self) -> None:
        if catalog_identity(self._catalog) != self._catalog_digest:
            raise FrozenPlanDriftError("Host Catalog content drifted", reason_code="CATALOG_DRIFT")
        if self._request.repo_snapshot != self._snapshot.to_ref():
            raise FrozenPlanDriftError(
                "Host snapshot identity drifted", reason_code="SNAPSHOT_DRIFT"
            )

    async def propose(
        self,
        *,
        adapter: LLMAdapter,
        config: PlannerConfig | None = None,
        _governed_coding: bool = False,
    ) -> PlannerResult:
        await asyncio.to_thread(self._snapshot.verify)
        if self._planned:
            raise PlanError(
                "this Run has already used its Planner", reason_code="PLANNER_ALREADY_RUN"
            )
        self._check_host()
        planner = Planner(adapter=adapter, config=config, catalog=self._catalog)
        self._planned = True
        self._proposal = await planner.propose(
            self._request,
            self._evidence,
            self._budget,
            governed_coding=_governed_coding,
            read_contract=self._read_contract,
        )
        return self._proposal

    def freeze(
        self,
        *,
        model: str,
        placement_policy: str = "bypass",
        providers: Mapping[str, str] | None = None,
        _host_tools: Callable[[ValidatedNodeInfo], tuple[str, ...]] | None = None,
    ) -> FrozenExecutionPlan:
        self._snapshot.verify()
        if self._frozen is not None:
            raise PlanCompilationError(
                "the Run already issued its plan", reason_code="PLAN_ALREADY_ISSUED"
            )
        self._check_host()
        proposal = self._proposal
        if proposal is None or not proposal.success or proposal.candidate is None:
            raise PlanCompilationError(
                "this Run has no successful Planner proposal",
                reason_code=(proposal.failure_code if proposal else None) or "UNVALIDATED_PLAN",
            )
        return self._freeze_candidate(
            proposal.candidate,
            model=model,
            placement_policy=placement_policy,
            providers=providers,
            repair_count=proposal.repair_count,
            host_tools=_host_tools,
        )

    def freeze_static(
        self,
        candidate: RawPlanCandidate,
        *,
        model: str,
        host_tools: Callable[[ValidatedNodeInfo], tuple[str, ...]] | None = None,
    ) -> FrozenExecutionPlan:
        """Validate a submitted graph against this run's Host-owned envelope."""
        self._snapshot.verify()
        self._check_host()
        return self._freeze_candidate(candidate, model=model, host_tools=host_tools)

    def _freeze_candidate(
        self,
        candidate: RawPlanCandidate,
        *,
        model: str,
        placement_policy: str = "bypass",
        providers: Mapping[str, str] | None = None,
        repair_count: int = 0,
        host_tools: Callable[[ValidatedNodeInfo], tuple[str, ...]] | None = None,
    ) -> FrozenExecutionPlan:
        if self._frozen is not None:
            raise PlanCompilationError(
                "the Run already issued its plan", reason_code="PLAN_ALREADY_ISSUED"
            )
        self._check_budget()
        if self._read_contract and (
            host_tools is None or not self._read_contract.accepts(candidate)
        ):
            raise PlanCompilationError(
                "remote read contract mismatch", reason_code="REMOTE_CONTRACT_INVALID"
            )
        admitted, report = validate_plan(
            candidate,
            request=self._request,
            evidence=self._evidence,
            catalog=self._catalog,
            available_budget_tokens=self._budget.remaining_tokens,
        )
        if admitted is None:
            raise PlanValidationRejection(report)
        self._frozen = PlanCompiler(catalog=self._catalog).freeze(
            admitted,
            request=self._request,
            evidence=self._evidence,
            repair_count=repair_count,
            _host_tools=host_tools,
            _read_contract=self._read_contract,
            json_reply_hint=self._json_reply_hint,
            model=model,
            placement_policy=placement_policy,
            providers=providers,
        )
        return self._frozen

    async def _admit_execution(self, plan: FrozenExecutionPlan) -> RunBudgetState:
        await asyncio.to_thread(self._snapshot.verify)
        if self._started:
            raise PlanError(
                "the Run already started execution", reason_code="EXECUTION_ALREADY_STARTED"
            )
        self._check_host()
        plan.verify_integrity(
            expected_request=self._request, expected_catalog_digest=self._catalog_digest
        )
        if plan is not self._frozen:
            raise FrozenPlanDriftError(
                "execution plan was not issued by this Host Run", reason_code="PLAN_NOT_ISSUED"
            )
        self._check_budget()
        self._started = True
        return self._budget

    def _check_budget(self) -> None:
        minimum = max(1, self._request.host_policy_snapshot.min_execution_reserve_tokens)
        if (
            self._budget.stop_reason
            or self._budget.remaining_tokens < minimum
            or self._budget.in_flight
        ):
            raise PlanError(
                "execution budget cannot admit the plan", reason_code="BUDGET_EXHAUSTED"
            )
