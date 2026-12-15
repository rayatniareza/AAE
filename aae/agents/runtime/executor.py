"""Async-capable, framework-independent execution boundary for all agents."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.models import AgentContext, AgentResult, AgentStatus, AgentTask, utc_now
from .base import BaseAgent
from .exceptions import AgentDisabledError, AgentExecutionTimeout
from .lifecycle import LifecycleManager


class AgentRuntime:
    def __init__(self, registry: AgentRegistry, governance: GovernanceManager | None = None, lifecycle: LifecycleManager | None = None) -> None:
        self.registry = registry
        self.governance = governance or GovernanceManager()
        self.lifecycle = lifecycle or LifecycleManager()
        self.communication = None
        self.memory = None
        self.evaluation = None

    async def execute_many(self, assignments: list[tuple[BaseAgent, AgentTask, AgentContext | None]], *, max_concurrency: int = 4) -> list[AgentResult]:
        """Run independent assignments concurrently with an explicit concurrency cap."""
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least one")
        semaphore = asyncio.Semaphore(max_concurrency)

        async def run_one(assignment: tuple[BaseAgent, AgentTask, AgentContext | None]) -> AgentResult:
            async with semaphore:
                return await self.execute(*assignment)

        return await asyncio.gather(*(run_one(item) for item in assignments))

    async def execute(self, agent: BaseAgent, task: AgentTask, context: AgentContext | None = None) -> AgentResult:
        """Execute a production task; only ACTIVE profiles are accepted."""
        version = self.registry.get(agent.agent_id).version
        result = await self._execute(agent, task, context, expected_status=AgentStatus.ACTIVE, scope="production")
        result.metadata["agent_version"] = version
        if self.evaluation is not None and not (context and context.metadata.get("orchestration")):
            self.evaluation.observe(result, task)
        return result

    async def execute_validation(self, agent: BaseAgent, task: AgentTask, context: AgentContext | None = None) -> AgentResult:
        """Run a factory test task; TESTING profiles cannot use the production entry point."""
        return await self._execute(agent, task, context, expected_status=AgentStatus.TESTING, scope="validation")

    async def _execute(self, agent: BaseAgent, task: AgentTask, context: AgentContext | None, *, expected_status: AgentStatus, scope: str) -> AgentResult:
        profile = self.registry.get(agent.agent_id)
        if profile.status != expected_status:
            raise AgentDisabledError(f"agent is not operational: {profile.status.value}")
        if agent.status == AgentStatus.DISABLED:
            raise AgentDisabledError(f"agent is disabled: {agent.agent_id}")
        granted = self.governance.permissions_for(agent.agent_id)
        ctx = context or AgentContext(run_id=task.task_id, agent_id=agent.agent_id,
                                      permissions=granted, cost_per_second=profile.cost,
                                      metadata={"execution_scope": scope})
        if ctx.agent_id != agent.agent_id:
            raise ValueError("execution context agent_id does not match agent")
        # A caller may narrow a context's permissions, but may never widen governance grants.
        ctx = replace(ctx, permissions=ctx.permissions & granted, communication=None, memory=None, evaluation=None,
                      metadata={**ctx.metadata, "execution_scope": scope})
        live = True
        if self.evaluation is not None and scope == "production":
            ctx = replace(ctx, evaluation=self.evaluation.client(agent.agent_id, ctx.permissions,
                lambda: live and agent.status == AgentStatus.RUNNING))
        if self.communication is not None and scope == "production":
            client = self.communication.client(agent.agent_id, scope=ctx.permissions,
                active=lambda: live and agent.status == AgentStatus.RUNNING)
            ctx = replace(ctx, communication=client)
        if self.memory is not None and scope == "production":
            ctx = replace(ctx, memory=self.memory.client(agent.agent_id, ctx.permissions,
                lambda: live and agent.status == AgentStatus.RUNNING, task.task_id, ctx.communication))
        started = utc_now()
        start_tick = asyncio.get_running_loop().time()
        try:
            if agent.status == AgentStatus.CREATED:
                await agent.initialize(ctx)
                self.lifecycle.transition(agent, AgentStatus.INITIALIZED, reason="initialization_complete")
            if agent.status in (AgentStatus.INITIALIZED, AgentStatus.COMPLETED, AgentStatus.FAILED, AgentStatus.PAUSED):
                self.lifecycle.transition(agent, AgentStatus.READY, reason="ready_for_task")
            self.lifecycle.transition(agent, AgentStatus.RUNNING, reason=f"task:{task.task_id}")
            output = await asyncio.wait_for(agent.run(task, ctx), timeout=task.timeout_seconds)
            finished = utc_now()
            elapsed = asyncio.get_running_loop().time() - start_tick
            cost = elapsed * ctx.cost_per_second
            if task.max_cost is not None and cost > task.max_cost:
                raise RuntimeError(f"execution cost limit exceeded: {cost:.6f} > {task.max_cost:.6f}")
            result = AgentResult(task.task_id, agent.agent_id, True, output=output, status=AgentStatus.COMPLETED,
                                 started_at=started, finished_at=finished,
                                 resources={"elapsed_seconds": elapsed, "estimated_cost": cost})
            self.lifecycle.transition(agent, AgentStatus.COMPLETED, reason=f"task:{task.task_id}:complete")
            self.registry.record_activity(agent.agent_id, finished)
            return result
        except (TimeoutError, asyncio.TimeoutError) as exc:
            if agent.status != AgentStatus.DISABLED:
                self.lifecycle.transition(agent, AgentStatus.FAILED, reason=f"task:{task.task_id}:timeout")
            finished = utc_now()
            elapsed = asyncio.get_running_loop().time() - start_tick
            return AgentResult(task.task_id, agent.agent_id, False, error=f"task exceeded {task.timeout_seconds} seconds",
                               error_type=AgentExecutionTimeout.__name__, status=AgentStatus.FAILED,
                               started_at=started, finished_at=finished,
                               resources={"elapsed_seconds": elapsed, "estimated_cost": elapsed * ctx.cost_per_second})
        except Exception as exc:
            if agent.status != AgentStatus.DISABLED and agent.status != AgentStatus.FAILED:
                self.lifecycle.transition(agent, AgentStatus.FAILED, reason=f"task:{task.task_id}:exception")
            finished = utc_now()
            elapsed = asyncio.get_running_loop().time() - start_tick
            return AgentResult(task.task_id, agent.agent_id, False, error=str(exc), error_type=type(exc).__name__,
                               status=AgentStatus.FAILED, started_at=started, finished_at=finished,
                               resources={"elapsed_seconds": elapsed, "estimated_cost": elapsed * ctx.cost_per_second})
        finally:
            live = False

