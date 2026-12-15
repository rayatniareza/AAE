"""Host evaluation service and a limited Runtime-facing request interface."""
from copy import deepcopy
from dataclasses import replace

from aae.agents.runtime import BaseAgent
from aae.memory import MemoryContent
from aae.models import AgentStatus, AgentTask, utc_now
from .collectors import Collector, attempt
from .evolution import Evolution
from .metrics import MetricRegistry
from .models import (Evaluation, EvaluationBaseline, EvaluationComparison, EvaluationError,
                     EvaluationEvidence, EvaluationPolicy, EvaluationReport, EvaluationScope as Scope,
                     EvaluationStatus, EvaluationTarget, uid)
from .repository import EvaluationRepository, InMemoryRepository


class IndependentEvaluator(BaseAgent):
    """Run the deterministic metric rubric under the registered evaluator identity."""
    def __init__(self, profile, calculate):
        super().__init__(profile.agent_id, profile.name)
        self.calculate = calculate

    async def run(self, task, context):
        self.result = self.calculate()
        return {"evaluation_id": task.task_id, "overall": self.result[1]}


class EvaluationService(Evolution):
    def __init__(self, orchestrator, *, memory=None, communication=None, factory=None,
                 evaluator_id="evaluator", repository: EvaluationRepository | None = None, metrics=None,
                 recorder="governance"):
        self.engine = orchestrator
        self.gov = orchestrator.governance
        self.registry = orchestrator.registry
        self.org = orchestrator.organization
        self.memory, self.factory = memory, factory or self.org.factory
        self.evaluator, self.recorder = evaluator_id, recorder
        self.repo = repository or InMemoryRepository()
        self.metrics = deepcopy(metrics or MetricRegistry.defaults())
        self.collector = Collector(self.engine, self.repo, memory, communication, self.factory, evaluator_id)

    def audit(self, action, actor, reference, **details):
        event = dict(action=action, actor=actor, reference=reference, at=utc_now().isoformat(), **details)
        self.repo.put("audit", uid(), event)
        self.gov.record_evaluation_event(actor, action, event)

    def observe(self, result, task):
        if result.agent_id == self.evaluator:
            return
        values = attempt(result)
        if task.required_skills:
            values.update(capability=result.success, requirements=sorted(task.required_skills))
        self.repo.put("runtime", uid(), EvaluationEvidence("runtime", result.task_id, result.finished_at, values))

    def _remember(self, reference, data):
        if self.memory:
            try:
                self.memory.submit_system(MemoryContent("Evaluation evidence", data), reference, self.recorder)
            except Exception as exc:
                self.audit("memory_unavailable", self.recorder, reference, error=type(exc).__name__)

    async def evaluate_agent(self, agent_id, policy=None):
        return await self._evaluate(Scope.AGENT, agent_id, policy)

    async def evaluate_task(self, task_id, policy=None):
        return await self._evaluate(Scope.TASK, task_id, policy)

    async def evaluate_team(self, team_id, policy=None):
        return await self._evaluate(Scope.TEAM, team_id, policy)

    async def evaluate_memory(self, memory_id, policy=None):
        return await self._evaluate(Scope.MEMORY, memory_id, policy)

    async def evaluate_ecosystem(self, scope=None, policy=None):
        if scope:
            policy = replace(policy or EvaluationPolicy(), **scope)
        return await self._evaluate(Scope.ECOSYSTEM, "ecosystem", policy)

    async def _evaluate(self, scope, key, policy):
        policy = deepcopy(policy or EvaluationPolicy())
        eid = uid()
        self.audit("requested", self.evaluator, eid, scope=scope, target=key)
        target, evidence, warnings, participants = self.collector.collect(scope, key, policy)
        self.audit("collected", self.evaluator, eid, count=len(evidence))
        profile = self.registry.get(self.evaluator)
        if (self.evaluator in participants or profile.role != "evaluator" or profile.status != AgentStatus.ACTIVE
                or "local_compute" not in self.gov.permissions_for(self.evaluator)):
            self.audit("independence_denied", self.evaluator, eid)
            raise PermissionError("independent active evaluator required")
        metrics = deepcopy(self.metrics)
        judge = IndependentEvaluator(profile, lambda: metrics.calculate(scope, evidence, policy))
        result = await self.engine.runtime.execute(judge, AgentTask(eid, "Assess structured evidence"))
        if not result.success:
            raise EvaluationError(result.error)
        values, score, confidence = judge.result
        baseline = self.get_baseline(target)
        missing = [k for k, v in values.items() if v.raw is None]
        if missing:
            warnings.append("Unavailable or undersampled: " + ", ".join(missing))
        warnings.append("Observed associations cannot establish causation or semantic correctness")
        if scope == Scope.MEMORY:
            warnings.append("Supplied references do not establish knowledge usefulness")
        evaluation = Evaluation(target, self.evaluator, policy, tuple(evidence), values, score, confidence,
            EvaluationStatus.COMPLETE if score is not None else EvaluationStatus.INSUFFICIENT,
            tuple(warnings), baseline.evaluation_id if baseline else None, eid)
        self.repo.put("definitions", eid, metrics.definitions)
        self.repo.put("evaluations", eid, evaluation)
        if not baseline and score is not None:
            self.create_baseline(target, evaluation)
        comparison = self.compare_evaluations(baseline.evaluation_id, eid) if baseline else None
        strengths = tuple(k for k, v in values.items() if v.score is not None and v.score >= .9)
        weaknesses = tuple(k for k, v in values.items() if v.score is not None and v.score < .7)
        gaps = tuple(sorted({g for e in evidence for g in e.values.get("missing", [])}))
        label = "insufficient" if score is None else "strong" if score >= .85 else "mixed" if score >= .6 else "weak"
        recommendations = tuple("Review " + k + " using " + ", ".join(values[k].references) for k in weaknesses)
        report = EvaluationReport(evaluation, label, strengths, weaknesses, gaps, recommendations, comparison)
        self.repo.put("reports", eid, report)
        self.audit("completed", self.evaluator, eid, status=evaluation.status)
        self._remember(eid, {"evaluation_id": eid, "target": key, "scope": scope.value,
                             "policy": policy.version, "score": score, "outcome": evaluation.status.value})
        return evaluation

    def get_evaluation(self, evaluation_id: str) -> Evaluation:
        return self.repo.get("evaluations", evaluation_id)

    def get_report(self, evaluation_id: str) -> EvaluationReport:
        return self.repo.get("reports", evaluation_id)

    def search_evaluations(self, filters=None, limit=None):
        found = [e for e in self.repo.all("evaluations") if all(
            getattr(e.target, key, getattr(e, key, None)) == value for key, value in (filters or {}).items())]
        return found[-limit:] if limit else found

    def _baseline_key(self, target, scope=None):
        if isinstance(target, EvaluationTarget):
            return (target.scope, target.population if target.scope == Scope.TASK else target.target_id)
        if scope == Scope.TASK:
            tasks = self.search_evaluations({"scope": scope, "target_id": target})
            if tasks:
                return self._baseline_key(tasks[-1].target)
        return (scope, target)

    def create_baseline(self, target, evaluation):
        e = self.get_evaluation(evaluation if isinstance(evaluation, str) else evaluation.evaluation_id)
        if target not in (e.target, e.target.target_id) or e.overall_score is None:
            raise EvaluationError("baseline needs matching sufficient evidence")
        baseline = EvaluationBaseline(e.target, e.evaluation_id)
        self.repo.put("baselines", self._baseline_key(e.target), baseline)
        self.audit("baseline", self.evaluator, e.evaluation_id)
        return baseline

    def get_baseline(self, target, scope=None):
        try:
            return self.repo.get("baselines", self._baseline_key(target, scope))
        except KeyError:
            return None

    def compare_evaluations(self, previous_id, current_id):
        a, b = map(self.get_evaluation, (previous_id, current_id))
        warnings = []
        compatible = (a.target.scope == b.target.scope and a.target.population == b.target.population
                      and (a.target.target_id == b.target.target_id or a.target.scope in (Scope.TASK, Scope.TEAM)))
        if not compatible:
            warnings.append("Incompatible evaluation populations")
        if (replace(a.policy, start=None, end=None) != replace(b.policy, start=None, end=None)
                or self.repo.get("definitions", previous_id) != self.repo.get("definitions", current_id)):
            warnings.append("Policy or metric definitions changed")
            compatible = False
        diffs = {}
        for k in a.metrics.keys() & b.metrics.keys():
            left, right = a.metrics[k], b.metrics[k]
            if left.samples != right.samples:
                warnings.append("Sample count changed: " + k)
            if (left.raw is None) != (right.raw is None):
                warnings.append("Availability changed: " + k)
                if (left.score is not None or right.score is not None) and a.policy.weights.get(
                        k, self.repo.get("definitions", previous_id)[k].weight):
                    compatible = False
            if left.raw is not None and right.raw is not None:
                diffs[k] = right.raw - left.raw
        if None in (a.overall_score, b.overall_score):
            warnings.append("Insufficient evidence")
            compatible = False
        delta = b.overall_score - a.overall_score if compatible else None
        comparison = EvaluationComparison(previous_id, current_id, delta, diffs, tuple(sorted(warnings)))
        self.repo.put("comparisons", uid(), comparison)
        self.audit("compared", self.evaluator, current_id, previous=previous_id)
        return comparison

    def get_performance_trend(self, target, scope, limit=None):
        key = self._baseline_key(target, scope)
        series = [e for e in self.repo.all("evaluations") if self._baseline_key(e.target) == key]
        if limit:
            series = series[-limit:]
        return [self.compare_evaluations(a.evaluation_id, b.evaluation_id) for a, b in zip(series, series[1:])]

    def client(self, actor, grants, active):
        return EvaluationClient(self, actor, grants, active)


class EvaluationClient:
    """Only self-scoped requests, references and proposals cross this boundary."""
    def __init__(self, service, actor, grants, active):
        self.__service, self.__actor = service, actor
        self.__grants, self.__active = grants, active

    def _require(self, permission):
        s = self.__service
        if (not self.__active() or s.registry.get(self.__actor).status != AgentStatus.ACTIVE
                or permission not in self.__grants & s.gov.permissions_for(self.__actor)):
            s.audit("access_denied", self.__actor, permission)
            raise PermissionError("evaluation access denied")

    async def request(self):
        self._require("evaluation:request")
        return (await self.__service.evaluate_agent(self.__actor)).evaluation_id

    def submit_evidence(self, reference: str):
        self._require("evaluation:submit")
        if not isinstance(reference, str) or not 0 < len(reference) <= 256:
            raise EvaluationError("evidence reference required")
        self.__service.audit("unverified_reference", self.__actor, reference)

    def history(self):
        self._require("evaluation:read")
        return [e.evaluation_id for e in self.__service.search_evaluations(
            {"scope": Scope.AGENT, "target_id": self.__actor})]

    def report(self, evaluation_id):
        if evaluation_id not in self.history():
            raise PermissionError("not own report")
        return self.__service.get_report(evaluation_id)

    def propose(self, opportunity_id, actions):
        self._require("evolution:propose")
        item = self.__service.repo.get("opportunities", opportunity_id)
        if item.target.scope != Scope.AGENT or item.target.target_id != self.__actor:
            raise PermissionError("not own opportunity")
        return self.__service.create_proposal(item, actions, self.__actor).proposal_id
