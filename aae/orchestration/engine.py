"""Governed task planning, dispatch, recovery, and result aggregation."""
from __future__ import annotations
import asyncio
from copy import deepcopy
from aae.models import AgentTask, AgentStatus, utc_now
from aae.organization.self_organization.models import TeamStatus
from .aggregator import ResultAggregator
from .coordinator import ExecutionCoordinator
from .dispatcher import AgentDispatcher
from .exceptions import InvalidTaskStateError, TaskNotFoundError, TeamNotReadyError
from .models import (ExecutionPlan, ExecutionStep, OrchestrationTask, StepState, TaskAssignment,
                     TaskExecutionEvent, TaskExecutionPolicy, TaskExecutionResult, TaskState)
from .planner import TaskPlanner
from .repository import InMemoryOrchestrationRepository
from .scheduler import DependencyScheduler

TRANSITIONS = {
 TaskState.SUBMITTED:{TaskState.ANALYZING,TaskState.CANCELLED}, TaskState.ANALYZING:{TaskState.PLANNED,TaskState.FAILED,TaskState.CANCELLED},
 TaskState.PLANNED:{TaskState.PENDING_APPROVAL,TaskState.APPROVED,TaskState.REJECTED,TaskState.CANCELLED},
 TaskState.PENDING_APPROVAL:{TaskState.APPROVED,TaskState.REJECTED,TaskState.CANCELLED}, TaskState.APPROVED:{TaskState.SCHEDULED,TaskState.CANCELLED,TaskState.TIMED_OUT},
 TaskState.SCHEDULED:{TaskState.RUNNING,TaskState.PAUSED,TaskState.CANCELLED,TaskState.FAILED}, TaskState.RUNNING:{TaskState.PAUSED,TaskState.AGGREGATING,TaskState.CANCELLED,TaskState.FAILED,TaskState.TIMED_OUT},
 TaskState.PAUSED:{TaskState.SCHEDULED,TaskState.CANCELLED}, TaskState.AGGREGATING:{TaskState.COMPLETED,TaskState.PARTIAL,TaskState.FAILED,TaskState.TIMED_OUT},
 TaskState.COMPLETED:set(),TaskState.PARTIAL:set(),TaskState.FAILED:set(),TaskState.TIMED_OUT:set(),TaskState.CANCELLED:set(),TaskState.REJECTED:set()}

class TaskOrchestrationEngine:
    def __init__(self, runtime, registry, governance, organization, agents, *, factory=None, repository=None,
                 planner=None, scheduler=None, dispatcher=None, coordinator=None, aggregator=None,
                 on_step_completed=None, memory=None):
        self.memory = memory
        self.on_step_completed = on_step_completed
        self.runtime, self.registry, self.governance, self.organization = runtime, registry, governance, organization
        self.repository = repository or InMemoryOrchestrationRepository()
        self.planner = planner or TaskPlanner(); self.scheduler = scheduler or DependencyScheduler()
        self.dispatcher = dispatcher or AgentDispatcher(runtime, registry, governance, agents, factory)
        self.coordinator = coordinator or ExecutionCoordinator(); self.aggregator = aggregator or ResultAggregator()
        self._blocking: dict[str, list[str]] = {}
        self._retry_defaults: dict[str, int] = {}

    def retry_default(self, category: str) -> int:
        return self._retry_defaults.get(category, TaskExecutionPolicy().max_retries)

    def set_retry_default(self, category: str, retries: int, actor: str) -> None:
        self.governance.authorize_evolution(actor)
        if not category or type(retries) is not int or not 0 <= retries <= 3:
            raise ValueError("invalid bounded retry default")
        self._retry_defaults[category] = retries
        self.governance.record_evaluation_event(actor, "retry_default", {"category": category, "retries": retries})

    def submit_task(self, task, constraints=None):
        if isinstance(task, OrchestrationTask): record = deepcopy(task)
        elif isinstance(task, AgentTask):
            supplied = dict(constraints or {})
            category = supplied.get("provenance", {}).get("category")
            policy = supplied.get("policy", TaskExecutionPolicy(max_retries=self.retry_default(category)
                                  if isinstance(category, str) else 0))
            if isinstance(policy, dict): policy = TaskExecutionPolicy(**policy)
            stored_constraints = {k:v for k,v in supplied.items() if k not in {"expected_output","priority","requested_by","team_id","deadline","policy","provenance"}}
            record = OrchestrationTask(task, dict(supplied.get("expected_output", {})),
            supplied.get("priority", 0), supplied.get("requested_by", "user"),
            supplied.get("team_id"), supplied.get("deadline"), policy, stored_constraints,
            dict(supplied.get("provenance", {})))
        else: raise TypeError("task must be AgentTask or OrchestrationTask")
        if self._exists(record.task.task_id): raise ValueError(f"task already submitted: {record.task.task_id}")
        self.repository.save(record); self._event(record.task.task_id,"task_submitted",record.requested_by,{})
        return self.get_task_status(record.task.task_id)

    def plan_task(self, task_id):
        record=self._get(task_id)
        self._transition(record,TaskState.ANALYZING,"orchestrator",{})
        team_id=record.team_id
        if team_id is None:
            planning_task = self._team_requirements_task(record.task)
            formed=self.organization.form_team(planning_task)
            team_id=formed.team.team_id; record.team_id=team_id
            if not formed.suitable: self._blocking[task_id]=["self-organization could not form a suitable team",*formed.evaluation.missing_requirements]
            else: self._blocking[task_id]=["formed team requires governance approval and activation"]
        try: plan=self.planner.plan(record,team_id)
        except Exception as exc:
            self._transition(record,TaskState.FAILED,"planner",{"error":str(exc)}); self.repository.save(record); raise
        self._transition(record,TaskState.PLANNED,"planner",{"team_id":team_id,"node_count":len(plan.nodes)})
        try: team=self.organization.get_team(team_id)
        except Exception: team=None
        if team is None:
            self._blocking.setdefault(task_id,[]).append("assigned team does not exist")
        elif team.status not in (TeamStatus.READY, TeamStatus.APPROVED, TeamStatus.ACTIVE):
            self._blocking.setdefault(task_id,[]).append("assigned team is not eligible for task planning")
        elif team.status != TeamStatus.ACTIVE and not self._blocking.get(task_id):
            self._blocking[task_id]=["assigned team is not ACTIVE"]
        # Match team members while the team is READY so planning can be inspected before approval.
        # Only ACTIVE teams can pass approve_task and receive production dispatch.
        if team is not None and team.status in (TeamStatus.READY, TeamStatus.APPROVED, TeamStatus.ACTIVE) and not any(
                reason.startswith("self-organization could not") for reason in self._blocking.get(task_id, [])):
            profiles={p.agent_id:self.registry.get(p.agent_id) for p in team.members}
            for node in plan.nodes:
                candidates=[]
                for aid,p in profiles.items():
                    if p.status != AgentStatus.ACTIVE or "local_compute" not in p.permissions: continue
                    perms=self.governance.permissions_for(aid)
                    if not set(node.required_permissions).issubset(perms): continue
                    if any(p.skills.get(k,0)<v for k,v in node.required_skills.items()): continue
                    caps={c.name:c.proficiency for c in p.capabilities}
                    if any(caps.get(k,0)<v for k,v in node.required_capabilities.items()): continue
                    score=sum(p.skills.get(k,0) for k in node.required_skills)+sum(caps.get(k,0) for k in node.required_capabilities)+p.reliability
                    candidates.append((score,aid,p))
                candidates.sort(key=lambda x:(-x[0],x[1]))
                if node.preferred_agent_id: candidates.sort(key=lambda x:(x[1]!=node.preferred_agent_id,-x[0],x[1]))
                if not candidates: self._blocking.setdefault(task_id,[]).append(f"no eligible team member satisfies step {node.node_id}"); continue
                score,aid,p=candidates[0]
                a=TaskAssignment(node.node_id,aid,f"matched required skills/capabilities and explicit permissions; reliability={p.reliability:.2f}",score)
                node_assignment=a; plan.assignments.append(a)
        self.repository.save(record,plan,[ExecutionStep(n,next((a for a in plan.assignments if a.node_id==n.node_id),None)) for n in plan.nodes])
        if record.state == TaskState.PLANNED:
            self._transition(record,TaskState.PENDING_APPROVAL,"orchestrator",{"blocking_reasons":self._blocking.get(task_id,[])})
        self.repository.save(record,plan)
        return plan

    def approve_task(self, task_id, actor_id):
        record=self._get(task_id)
        if record.state != TaskState.PENDING_APPROVAL: raise InvalidTaskStateError("task is not pending approval")
        # A team formed during planning may be authorized through the separate organization API
        # after inspection. Recheck that decision here; the orchestrator never approves it itself.
        team=self.organization.get_team(record.team_id) if record.team_id else None
        if team is not None and team.status == TeamStatus.ACTIVE:
            reasons=self._blocking.get(task_id,[])
            reasons=[r for r in reasons if r != "formed team requires governance approval and activation"]
            if reasons: self._blocking[task_id]=reasons
            else: self._blocking.pop(task_id,None)
        if self._blocking.get(task_id): raise TeamNotReadyError("task is blocked: "+"; ".join(self._blocking[task_id]))
        self.governance.authorize_organization_decision(task_id,actor_id=actor_id,decision="approve_task",initiator_id=record.requested_by,
            details={"team_id":record.team_id})
        team=self.organization.get_team(record.team_id)
        if team.status != TeamStatus.ACTIVE: raise TeamNotReadyError("task team must be approved and ACTIVE")
        self._transition(record,TaskState.APPROVED,actor_id,{"team_id":record.team_id}); self.repository.save(record)
        return self.get_task_status(task_id)

    def reject_task(self, task_id, actor_id, reason):
        record=self._get(task_id)
        if record.state not in (TaskState.PLANNED,TaskState.PENDING_APPROVAL):
            raise InvalidTaskStateError("only planned or pending tasks can be rejected")
        if not reason or not reason.strip(): raise ValueError("a rejection reason is required")
        self.governance.authorize_organization_decision(task_id,actor_id=actor_id,decision="reject_task",
            initiator_id=record.requested_by,details={"reason":reason})
        self._transition(record,TaskState.REJECTED,actor_id,{"reason":reason})
        self.repository.save(record)
        return self.get_task_status(task_id)

    def _capture_memory(self, result: TaskExecutionResult) -> None:
        if self.memory is None:
            return
        try:
            episode = self.memory.completed(result)
            if episode:
                self._event(result.task_id, "memory_captured", "orchestrator", {"memory_id": episode.memory_id})
        except Exception as exc:
            self._event(result.task_id, "memory_capture_failed", "orchestrator", {"error_type": type(exc).__name__})

    async def execute_task(self, task_id):
        record=self._get(task_id)
        if record.state not in (TaskState.APPROVED,TaskState.PAUSED,TaskState.SCHEDULED): raise InvalidTaskStateError("task must be approved before execution")
        if record.deadline is not None and record.deadline <= utc_now():
            self._transition(record,TaskState.TIMED_OUT,"scheduler",{"reason":"deadline_elapsed_before_execution"})
            result = TaskExecutionResult(task_id,TaskState.TIMED_OUT,{}, {},["task deadline elapsed before execution"])
            self.repository.save_result(task_id, result)
            self._capture_memory(result)
            return result
        if record.state in (TaskState.APPROVED,TaskState.PAUSED): self._transition(record,TaskState.SCHEDULED,"orchestrator",{"resumed":record.state==TaskState.PAUSED})
        self._transition(record,TaskState.RUNNING,"orchestrator",{})
        start=utc_now(); self.repository.save(record)
        plan=self.repository.plan(task_id); steps=self.repository.steps_for(task_id); byid={s.node.node_id:s for s in steps}
        try:
            deadline_hit=False
            for group in self.scheduler.ready_groups(plan):
                record=self._get(task_id)
                if record.state==TaskState.CANCELLED: break
                if record.state==TaskState.PAUSED: break
                if record.deadline is not None and record.deadline <= utc_now():
                    deadline_hit=True
                    for step in steps:
                        if step.state in (StepState.PENDING,StepState.READY): step.state=StepState.TIMED_OUT
                    self._event(task_id,"deadline_elapsed","scheduler",{})
                    break
                # Dependency failure propagates as a skip and is never dispatched.
                runnable=[]
                for nid in group:
                    step=byid[nid]
                    if step.state == StepState.SUCCEEDED: continue
                    if step.state in (StepState.FAILED, StepState.TIMED_OUT, StepState.SKIPPED, StepState.CANCELLED): continue
                    if any(byid[d].state != StepState.SUCCEEDED for d in step.node.dependencies):
                        step.state=StepState.SKIPPED; continue
                    runnable.append(step)
                async def run_step(step): return await self._execute_step(record,step,byid)
                await self.coordinator.run_group([lambda s=s:run_step(s) for s in runnable],
                    max_concurrency=record.policy.max_concurrency,
                    agent_ids=[s.assignment.agent_id if s.assignment else None for s in runnable],
                    max_per_agent=record.policy.max_concurrency_per_agent)
                self.repository.save(record,plan,steps)
            record=self._get(task_id)
            if record.state in (TaskState.CANCELLED,TaskState.PAUSED): return self.repository.result(task_id)
            self._transition(record,TaskState.AGGREGATING,"aggregator",{})
            result=self.aggregator.aggregate(record,steps)
            if deadline_hit: result.state=TaskState.TIMED_OUT
            result.started_at=start; result.finished_at=utc_now()
            self._transition(record,result.state,"aggregator",{"errors":result.errors,"total_cost":result.total_cost})
            self.repository.save(record,plan,steps); self.repository.save_result(task_id,result)
            self._capture_memory(result)
            self._event(task_id,"result_aggregated","aggregator",{"state":result.state.value})
            self.organization.complete_team(record.team_id)
            return result
        except asyncio.CancelledError:
            self.cancel_task(task_id,"admin"); raise

    async def _execute_step(self, record,step,byid):
        step.state=StepState.RUNNING; step.started_at=utc_now()
        assignment=step.assignment
        for attempt in range(record.policy.max_retries+1):
            current=self._get(record.task.task_id)
            if current.state in (TaskState.PAUSED,TaskState.CANCELLED): step.state=StepState.CANCELLED; return
            team=self.organization.get_team(current.team_id)
            if team.status != TeamStatus.ACTIVE: raise TeamNotReadyError("team became inactive before dispatch")
            prior={dep:byid[dep].results[-1].output for dep in step.node.dependencies if byid[dep].results and byid[dep].results[-1].success}
            input_data={**step.node.input,"dependency_outputs":prior,"orchestration_task_id":record.task.task_id}
            task=AgentTask(f"{record.task.task_id}:{step.node.node_id}:attempt-{attempt+1}",step.node.description,input_data,
                step.node.required_skills,min(record.policy.step_timeout_seconds,record.task.timeout_seconds),record.task.max_cost)
            step.attempts=attempt+1
            self._event(record.task.task_id,"agent_dispatched","orchestrator",{"node_id":step.node.node_id,"agent_id":assignment.agent_id,"attempt":attempt+1})
            metadata = {"orchestration_task_id": record.task.task_id, "node_id": step.node.node_id,
                        "attempt": attempt+1}
            if self.memory is not None:
                try:
                    refs = self.memory.references(task, assignment.agent_id)
                    if refs:
                        metadata["memory_refs"] = refs
                        self._event(record.task.task_id, "memory_references", assignment.agent_id,
                                    {"execution_id": task.task_id, "references": refs})
                except Exception as exc:
                    self._event(record.task.task_id, "memory_lookup_failed", "orchestrator",
                                {"error_type": type(exc).__name__})
            try: result=await self.dispatcher.dispatch(assignment,task,required_permissions=step.node.required_permissions,
                metadata=metadata)
            except PermissionError as exc:
                from aae.models import AgentResult,AgentStatus
                result=AgentResult(task.task_id,assignment.agent_id,False,error=str(exc),error_type="PermissionError",status=AgentStatus.FAILED)
            except Exception as exc:
                from aae.models import AgentResult,AgentStatus
                result=AgentResult(task.task_id,assignment.agent_id,False,error=str(exc),error_type=type(exc).__name__,status=AgentStatus.FAILED)
            step.results.append(result)
            if result.success and self._output_valid(result.output,step.node.expected_output):
                step.state = StepState.SUCCEEDED
                step.finished_at = utc_now()
                details = {"node_id": step.node.node_id, "execution_id": task.task_id,
                           "team_id": record.team_id, "agent_id": assignment.agent_id}
                self._event(record.task.task_id, "step_completed", "runtime", details)
                if self.on_step_completed:
                    try:
                        await self.on_step_completed(record.task.task_id, **details)
                    except Exception as exc:
                        self._event(record.task.task_id, "notification_failed", "orchestrator",
                                    {"error_type": type(exc).__name__})
                return
            if result.success:
                result.success=False; result.error="output contract validation failed"; result.error_type="OutputValidationError"
            if attempt < record.policy.max_retries:
                step.state=StepState.RETRYING; self._event(record.task.task_id,"retry_scheduled","orchestrator",{"node_id":step.node.node_id,"attempt":attempt+1})
                if record.policy.retry_delay_seconds: await asyncio.sleep(record.policy.retry_delay_seconds)
        step.state=StepState.TIMED_OUT if step.results and step.results[-1].error_type=="AgentExecutionTimeout" else StepState.FAILED
        step.finished_at=utc_now(); self._event(record.task.task_id,"step_failed","orchestrator",{"node_id":step.node.node_id,"state":step.state.value})

    @staticmethod
    def _output_valid(output,contract): return not contract or (isinstance(output,dict) and set(contract).issubset(output))

    @staticmethod
    def _team_requirements_task(task):
        steps=task.input.get("steps")
        if not isinstance(steps,list): return task
        skills=dict(task.required_skills); capabilities={}
        for step in steps:
            if not isinstance(step,dict): continue
            for name,level in step.get("required_skills",{}).items(): skills[name]=max(skills.get(name,0),level)
            for name,level in step.get("required_capabilities",{}).items(): capabilities[name]=max(capabilities.get(name,0),level)
        task_input=dict(task.input); task_input["required_capabilities"]=capabilities
        return AgentTask(task.task_id,task.description,task_input,skills,task.timeout_seconds,task.max_cost)

    def pause_task(self,task_id,actor_id):
        record=self._get(task_id)
        if record.state not in (TaskState.SCHEDULED,TaskState.RUNNING): raise InvalidTaskStateError("only scheduled or running tasks can be paused")
        self._authorize_control(record,actor_id,"pause_task"); self._transition(record,TaskState.PAUSED,actor_id,{})
        self.repository.save(record); return self.get_task_status(task_id)
    def resume_task(self,task_id,actor_id):
        record=self._get(task_id)
        if record.state != TaskState.PAUSED: raise InvalidTaskStateError("task is not paused")
        self._authorize_control(record,actor_id,"resume_task"); self._transition(record,TaskState.SCHEDULED,actor_id,{"resumed":True}); self.repository.save(record)
        return self.get_task_status(task_id)
    def cancel_task(self,task_id,actor_id):
        record=self._get(task_id)
        if record.state in (TaskState.COMPLETED,TaskState.PARTIAL,TaskState.FAILED,TaskState.CANCELLED,TaskState.TIMED_OUT): raise InvalidTaskStateError("terminal task cannot be cancelled")
        self._authorize_control(record,actor_id,"cancel_task"); self._transition(record,TaskState.CANCELLED,actor_id,{})
        self.repository.save(record); return self.get_task_status(task_id)
    def get_task_status(self,task_id): return self._get(task_id)
    def get_execution_result(self,task_id): self._ensure(task_id); return self.repository.result(task_id)
    def get_execution_history(self,task_id): self._ensure(task_id); return [e.to_dict() for e in self.repository.history(task_id)]
    def get_blocking_reasons(self,task_id): self._ensure(task_id); return list(self._blocking.get(task_id,[]))
    def _authorize_control(self,record,actor,decision):
        self.governance.authorize_organization_decision(record.task.task_id,actor_id=actor,decision=decision,initiator_id=record.requested_by)
    def _get(self,task_id):
        try:return self.repository.get(task_id)
        except KeyError as exc:raise TaskNotFoundError(task_id) from exc
    def _ensure(self,task_id): self._get(task_id)
    def _exists(self,task_id):
        try:self.repository.get(task_id);return True
        except KeyError:return False
    def _transition(self,record,target,actor,details):
        if target not in TRANSITIONS[record.state]: raise InvalidTaskStateError(f"invalid task transition: {record.state.value} -> {target.value}")
        previous=record.state;record.state=target;self.repository.save(record)
        self._event(record.task.task_id,"state_changed",actor,{"from":previous.value,"to":target.value,**details})
    def _event(self,task_id,action,actor,details):
        event=TaskExecutionEvent(task_id,action,actor,details=details);self.repository.append_event(event)
        self.governance.record_organization_event(task_id,f"orchestration_{action}",actor_id=actor,details=details)
