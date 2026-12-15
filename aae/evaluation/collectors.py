"""Collect observations without retaining task outputs, message bodies or memory content."""
from collections import Counter
from statistics import fmean

from aae.models import utc_now
from .models import EvaluationEvidence as Evidence, EvaluationScope as Scope, EvaluationTarget


def attempt(result) -> dict:
    resources = result.resources
    return dict(agent=result.agent_id, version=result.metadata.get("agent_version"),
                success=result.success, failures=int(not result.success), error=result.error_type,
                timeout=result.error_type == "AgentExecutionTimeout",
                violations=int(result.error_type == "InvalidTransitionError"),
                cost=resources.get("estimated_cost"), duration=resources.get("elapsed_seconds"))


def population(record) -> str:
    return str(record.provenance.get("category") or record.task.task_id)


class Collector:
    def __init__(self, engine, repo, memory, communication, factory, evaluator):
        self.engine, self.repo = engine, repo
        self.memory, self.bus, self.factory = memory, communication, factory
        self.evaluator = evaluator
        self.org = engine.organization
        self.registry = engine.registry

    def collect(self, scope, key, policy):
        rows, warnings, participants = [], [], set()
        now = utc_now()
        version, group = None, key
        tasks = self.engine.repository
        def add(source, ref, timestamp, **values):
            if timestamp and policy.includes(timestamp):
                rows.append(Evidence(source, ref, timestamp, values))

        if scope == Scope.AGENT:
            participants.add(key)
            profile = self.registry.get(key)
            version = profile.version
            add("registry", key, now, version=version, skills=profile.skills,
                capabilities=[c.name for c in profile.capabilities], evaluations=len(profile.evaluation_history))
            for i, event in enumerate(self.registry.audit_history(key)):
                add("registry", f"{key}/registry/{i}", event.occurred_at, action=event.action)
            for event in self.engine.runtime.lifecycle.history(key):
                add("lifecycle", event.event_id, event.occurred_at, state=event.to_status.value)
        if scope in (Scope.AGENT, Scope.ECOSYSTEM):
            for row in self.repo.all("runtime"):
                if policy.includes(row.timestamp) and (scope == Scope.ECOSYSTEM or
                        (row.values["agent"] == key and row.values["version"] == version)):
                    rows.append(row)
        if scope == Scope.TEAM:
            team = self.org.get_team(key)
            participants.update(team.agent_ids)
            version = team.revision
            group = str(sorted(team.requirements.required_skills.items())) + str(sorted(team.requirements.required_capabilities.items()))
            self._team(team, add)
        if scope == Scope.TASK:
            record = tasks.get(key)
            group = population(record)
            if tasks.plan(key):
                participants.update(a.agent_id for a in tasks.plan(key).assignments)
        teams = set()
        for tid in tasks.task_ids():
            record = tasks.get(tid)
            if scope == Scope.TASK and tid != key or scope == Scope.TEAM and record.team_id != key:
                continue
            result = tasks.result(tid)
            if not result:
                continue
            events = tasks.history(tid)
            stamp = result.finished_at or events[-1].occurred_at
            if not policy.includes(stamp):
                continue
            completed = result.state.value == "COMPLETED"
            if scope == Scope.MEMORY:
                for event in events:
                    if event.action == "memory_references":
                        for ref in event.details["references"]:
                            if ref["memory_id"] == key:
                                add("orchestration", event.event_id, event.occurred_at,
                                    reuse=1, reuse_completion=completed, memory_version=ref["version"])
                continue
            steps = tasks.steps_for(tid)
            if scope == Scope.ECOSYSTEM and record.team_id and record.team_id not in teams:
                teams.add(record.team_id)
                self._team(self.org.get_team(record.team_id), add)
            if scope != Scope.AGENT:
                wall = (stamp - result.started_at).total_seconds() if result.started_at else None
                durations = [a.resources.get("elapsed_seconds") for s in steps for a in s.results]
                sequential = all(len(g) == 1 for g in tasks.plan(tid).parallel_groups) if tasks.plan(tid) else False
                overhead = None
                if sequential and wall is not None and durations and None not in durations:
                    overhead = max(0, wall - sum(durations))
                counts = Counter(s.assignment.agent_id for s in steps if s.assignment and s.results)
                members = self.org.get_team(record.team_id).agent_ids if record.team_id else []
                add("orchestration", tid, stamp, completion=completed, partial=result.state.value == "PARTIAL",
                    state=result.state.value, wall_time=wall, overhead=overhead, contributions=dict(counts),
                    balance=len(set(counts) & set(members))/len(members) if members else None,
                    plan_completion=sum(s.state.value == "SUCCEEDED" for s in steps)/len(steps) if steps else None,
                    category=population(record), nodes=len(steps))
            states = {s.node.node_id: s.state.value for s in steps}
            for step in steps:
                if not step.assignment or scope == Scope.AGENT and step.assignment.agent_id != key:
                    continue
                aid = step.assignment.agent_id
                if scope == Scope.AGENT and (not step.results or step.results[-1].metadata.get("agent_version") != version):
                    continue
                node = step.node
                ok = step.state.value == "SUCCEEDED"
                blocked = any(states[d] != "SUCCEEDED" for d in node.dependencies)
                requirements = sorted(set(node.required_skills) | set(node.required_capabilities))
                contract = node.expected_output
                add("plan", f"{tid}/{node.node_id}", stamp, agent=aid, step_success=ok if step.results else None,
                    dependencies=not blocked if node.dependencies else None, dependency_failures=int(blocked),
                    capability=ok if requirements and step.results else None, requirements=requirements,
                    quality=ok if contract and step.results else None, category=population(record),
                    retry=step.attempts > 1 if step.results else None, attempts=step.attempts)
                for a in step.results:
                    if a.error_type == "PermissionError" and not a.started_at:
                        add("dispatch", a.task_id, stamp, permission_denial=True, agent=aid)
                    else:
                        add("runtime", a.task_id, a.finished_at or stamp, **attempt(a), permission_denial=False)
        if scope == Scope.AGENT:
            cohorts = {e.values["category"] for e in rows if e.source == "plan"}
            if len(cohorts) == 1:
                for e in rows:
                    if e.source == "plan":
                        e.values["consistency"] = e.values["step_success"]
            group = str(sorted(cohorts)) if cohorts else key
        if scope == Scope.ECOSYSTEM:
            active = {p.agent_id for p in self.registry.list_active()}
            used = {e.values.get("agent") for e in rows if e.source == "runtime"}
            if active and used:
                add("registry", "active", now, utilization=len(active & used)/len(active))
            if self.factory:
                for cid in self.factory.candidate_ids():
                    candidate = self.factory.get_creation_status(cid)
                    terminal = candidate.state.value in ("ACTIVE", "FAILED", "REJECTED")
                    for event in candidate.events:
                        add("factory", event.event_id, event.occurred_at, candidate=cid,
                            state=event.to_state.value, template=candidate.template_id,
                            valid=candidate.validation.valid if candidate.validation else None,
                            quality_score=candidate.evaluation.score if candidate.evaluation else None,
                            factory_success=candidate.state.value == "ACTIVE" if terminal and event == candidate.events[-1] else None)
            for p in self.repo.all("proposals"):
                if p.outcome and p.outcome.comparison.delta is not None:
                    add("evolution", p.proposal_id, p.outcome.timestamp,
                        evolution_success=p.outcome.comparison.delta > 0)
        if self.bus and scope != Scope.MEMORY:
            self._communication(scope, key, add)
        if self.memory:
            try:
                if scope in (Scope.MEMORY, Scope.ECOSYSTEM):
                    records = ([self.memory.repo.get(key)] if scope == Scope.MEMORY else self.memory.repo.current())
                    for r in records:
                        if scope == Scope.MEMORY:
                            version = r.version
                            participants.add(r.provenance.source.origin)
                            rows = [e for e in rows if e.values.get("memory_version", version) == version]
                        self._knowledge(r, now, add)
                elif scope == Scope.TASK:
                    for hit in self.memory.retrieve_for_task(tasks.get(key).task, self.evaluator):
                        add("knowledge", hit.record.memory_id, now, version=hit.record.version)
            except Exception:
                warnings.append("Memory lookup unavailable")
        elif scope == Scope.MEMORY:
            warnings.append("Memory integration unavailable")
        return EvaluationTarget(scope, key, version, group), rows, warnings, participants

    def _team(self, team, add):
        for event in team.lifecycle_history:
            add("organization", event.event_id, event.occurred_at, state=event.to_status.value,
                proposal=event.details.get("proposal_id"))
        last = team.evaluation_results[-1]
        levels = [*last.skill_coverage.values(), *last.capability_coverage.values()]
        add("team", team.team_id, team.last_reorganized_at or team.created_at,
            members=team.agent_ids, coverage=fmean(levels) if levels else None,
            gaps=len(last.missing_requirements), missing=last.missing_requirements,
            formation_score=last.overall_score, reorganizations=len(team.reorganization_history))

    def _communication(self, scope, key, add):
        terminal = {}
        for e in self.bus.store.history():
            try:
                h = self.bus.store.get(e.message_id).header
            except KeyError:
                continue
            if scope == Scope.AGENT and key not in (e.actor, h.sender_id):
                continue
            if scope == Scope.TEAM and key != h.team_id or scope == Scope.TASK and key != h.task_id:
                continue
            if e.action in ("queue_full", "delivered", "expired", "shutdown", "queued", "authorization_rejected"):
                terminal[e.message_id, e.actor] = e
            if e.action in ("request_timeout", "response_delivered"):
                add("communication", e.event_id, e.occurred_at, responses=e.action == "response_delivered")
            if e.action == "processing_failed":
                add("communication", e.event_id, e.occurred_at, processing_failures=1)
        for e in terminal.values():
            if e.action != "queued":
                add("communication", e.event_id, e.occurred_at, delivery=e.action == "delivered", action=e.action)

    def _knowledge(self, r, now, add):
        src = r.provenance.source
        review = r.validations[-1] if r.validations else None
        add("memory", r.memory_id, r.updated_at, provenance=bool(src.kind and src.reference and src.origin),
            active_trust=r.state == "active" and r.trust == "approved_for_use" and self.memory._fresh(r),
            category=r.category.value, trust=r.trust.value, scope=r.access.scope,
            age=(now-r.created_at).total_seconds(), validation=review.score if review else None,
            evidence_count=len(review.evidence) if review else None)
        for v in r.validations:
            add("validation", r.memory_id + "/" + v.occurred_at.isoformat(), v.occurred_at,
                contradiction="contradiction" in v.contradictions, duplicate="duplicate" in v.contradictions)
        for event in self.memory.repo.history(r.memory_id):
            if event.action in ("validated", "deprecated", "quarantined", "active", "archived"):
                add("memory_history", event.event_id, event.occurred_at, action=event.action)
