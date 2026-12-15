# Autonomous Agent Ecosystem (AAE)

A small, dependency-free research prototype for studying dynamic multi-agent organization. It now includes a shared asynchronous agent runtime, governed registry, lifecycle tracking, and deterministic simulated foundational agents. The prototype runs without API keys.

## Run

From this directory:

```powershell
./aae/.venv/Scripts/python.exe -m aae demo
./aae/.venv/Scripts/python.exe -m aae infra-demo
./aae/.venv/Scripts/python.exe -m aae factory-demo
./aae/.venv/Scripts/python.exe -m aae organization-demo
./aae/.venv/Scripts/python.exe -m aae orchestration-demo
./aae/.venv/Scripts/python.exe -m aae communication-demo
./aae/.venv/Scripts/python.exe -m aae memory-demo
./aae/.venv/Scripts/python.exe -m aae experiment --episodes 30 --seed 7 --output results.json
./aae/.venv/Scripts/python.exe -m unittest discover -s tests
```

The experiment compares a fixed team with a dynamically selected team on a seeded mix of research, coding, and evaluation missions. Results are descriptive prototype measurements, not evidence of general superiority.

## Local agent communication

The communication demo uses the existing Registry, Governance Manager and an approved active team. It shows a direct acknowledgment, team delivery, a correlated exchange and a rejected broadcast. Python 3.11 or later supports the request timeout implementation.

The trusted host can connect a service to an existing infrastructure instance as follows.

```python
from aae.communication import CommunicationService
from aae.organization.self_organization import SelfOrganizationEngine

bus = CommunicationService(SelfOrganizationEngine(infra.registry, infra.governance))
infra.runtime.communication = bus
for agent, grant in [("worker", "comm:send"), ("evaluator", "comm:receive")]:
    infra.registry.change_permission(agent, grant, governance=infra.governance,
                                     actor="admin", approved=True)

async def exchange():
    worker = bus.client("worker")
    evaluator = bus.client("evaluator")
    message = await worker.send_to_agent("evaluator", {"phase": "review"}, ttl=30)
    received, = await evaluator.receive_messages()
    evaluator.acknowledge(received.message_id)
    return worker.get_delivery_status(message.message_id)
```

Use the existing organization instance when working with established teams. Inside an agent's `run`, use `context.communication`. The client already identifies the caller. See [architecture](docs/architecture.md#inter-agent-communication) for policy, request timeouts, storage and delivery semantics.

## Governed collective memory

`memory-demo` runs two local orchestrated tasks. An independent reviewer checks the first outcome, governance approves a derived fact, and the second task receives the matching memory ID and version. The demo also exercises a denied approval. The deterministic mock demonstrates retrieval without making a claim about improved performance.

```python
from aae.memory import MemoryService, MemoryIntegration
from aae.orchestration import TaskOrchestrationEngine

memory = MemoryService(org)  # existing SelfOrganizationEngine
infra.runtime.memory = memory
engine = TaskOrchestrationEngine(infra.runtime, infra.registry, infra.governance,
                                 org, infra.agents, memory=MemoryIntegration(memory))
```

Grant `memory:read` and `memory:write` explicitly through Registry governance as needed. During production execution, agents can submit private experiences with `context.memory.submit`, propose procedures, search and retrieve authorized records. The default query returns active approved records only. Review [the memory architecture](docs/architecture.md#governed-collective-memory) for access rules, event adapters and storage limitations.

## Included

- Agent registry and weighted capability selector
- Greedy, budget-aware team optimizer
- Need-driven agent creation proposal with validation and policy checks
- Team health monitoring and hysteresis-based reorganization proposal
- Independent rubric evaluator
- Provenance-tagged episodic collective memory
- Reproducible static-versus-dynamic experiment runner
- CLI demo and JSON result export
- Framework-independent async runtime with bounded concurrent execution
- Central agent registry with lifecycle, version, evaluation, and audit history
- Central permission manager with explicit tool grants
- Five foundational agent profiles and an end-to-end infrastructure demo
- Governed Agent Factory with declarative templates, candidate validation, runtime evaluation, approval, and activation

No external actions, network tools, or unrestricted code execution are enabled. Agent creation only produces validated local profiles. The LLM integration and persistent database layers are deliberately left as extension points.

See [docs/architecture.md](docs/architecture.md) for module responsibilities, trust boundaries, and current limitations. Development conventions are in [AGENTS.md](AGENTS.md). Data contracts use the existing standard-library dataclass convention; no third-party dependencies are required.

The governed factory exposes `create_agent(request)`, `validate_agent(candidate_id)`, async `evaluate_agent(candidate_id)`, `approve_agent(candidate_id, approver_id)`, `reject_agent(candidate_id, approver_id, reason)`, `activate_agent(candidate_id)`, and `get_creation_status(candidate_id)`. `factory-demo` runs the full deterministic Research Agent creation and activation flow.

The self-organization engine exposes `analyze_task(task)`, `form_team(task, constraints=None)`, `evaluate_team(team, task)`, `reorganize_team(team_id, task, feedback=None)`, `add_member(team_id, agent_id, reason)`, `remove_member(team_id, agent_id, reason)`, `approve_team`, `activate_team`, `approve_reorganization`, and `apply_reorganization`. `organization-demo` exercises governed formation and an approved reconfiguration using the real registry, selector, and governance manager.

`aae/orchestration` exposes `submit_task`, `plan_task`, async `execute_task`, `approve_task`, `pause_task`, `resume_task`, `cancel_task`, and execution status/result/history accessors. Structured `input.steps` describe subtasks, dependencies, skill/capability needs, permissions, and output contracts. Planning is inspectable and separate from execution. The orchestrator uses the Self-Organization Engine for team formation, requires an ACTIVE governed team and separate task approval, and dispatches through the shared Runtime with bounded concurrency. `orchestration-demo` exercises the full local workflow. Execution state currently uses an in-memory repository and is not crash-safe.
