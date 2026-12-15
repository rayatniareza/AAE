# AAE infrastructure architecture

## Runtime and trust boundaries

`AgentRuntime` is the shared async execution boundary. It initializes an agent, validates and records lifecycle transitions, applies task timeouts, captures structured results, and estimates cost from elapsed time and the profile's configured cost rate. `BaseAgent` contains only the implementation interface. Runtime does not depend on LangGraph, a model provider, or a tool SDK. `execute_many` provides bounded concurrency for independent assignments.

`AgentRegistry` owns agent identity and an in-memory profile catalog. It supports retrieval, skill/capability/status/role search, metadata updates, version increments, evaluations, lifecycle controls, archival, and audit events. It returns copies of profiles so callers cannot silently mutate the catalog. A storage adapter can replace its dictionary implementation later.

`GovernanceManager` is the central source for effective permissions. Registering a profile imports only its explicit permission set. Tool access requires the tool to be listed on the profile, an explicit `tool:<name>` permission, and an operational profile. Permission grants and revocations require an authorized governance actor and explicit approval; agents cannot self-authorize. Registry lifecycle operations audit security-sensitive changes. Testing profiles are excluded from selector pools and require explicit validation approval to activate.

The selector accepts either the existing iterable of `AgentProfile` values or `AgentRegistry`; this keeps the experiment code compatible while enabling direct registry integration.

## Governed Agent Factory

`AgentFactory.create_agent()` validates an `AgentCreationRequest` against a declarative template and governance allowlists, then builds a `ConfigurationDrivenAgent` mock without evaluating generated code. The resulting profile is registered only in `TESTING`. Its template-defined test tasks run through `AgentRuntime.execute_validation()`; production `execute()` accepts only ACTIVE profiles. Structured outputs, runtime compatibility, duration, and approximate cost are captured in evaluation history.

Successful candidates move to `PENDING_APPROVAL`. Only a governance-authorized approver distinct from the originating agent can approve or reject. Approval and registration are recorded before the registry activates the candidate. Rejection or failed evaluation archives the profile. A per-candidate factory event history and registry audit events capture every stage. The previous expected-value `AgentFactory.propose()` method remains available for the experiment runner.

## Dynamic Self-Organization Engine

`SelfOrganizationEngine` parses structured `AgentTask` metadata into inspectable `TaskRequirements` (skills, capabilities, complexity, subtasks, deliverables, tools, permissions, budget, and team-size constraints). `TeamBuilder` queries only active, locally executable, available registry profiles and uses the existing selector for ranking; it then performs marginal skill/capability/tool coverage selection using reliability, historical evaluation scores, cost, and preferred roles. `TeamEvaluator` reports weighted coverage, proficiency, role fit, composition, permission compatibility, cost, execution efficiency, redundancy, gaps, conflicts, warnings, and rationale.

Formation creates a `READY` or `REJECTED` team. A high score alone does not activate it: an authorized external governance actor must approve the team, after which the engine rechecks current eligibility before activation. Team data is stored behind a `TeamRepository` protocol; the initial implementation is in memory.

Reorganization is proposal-first. `reorganize_team`, `add_member`, and `remove_member` compute before/after evaluations and persist proposed membership without changing the team. A configured improvement threshold suppresses unnecessary churn. An authorized governance actor must approve a recommended proposal; application rechecks that the team composition and permissions have not changed, then records prior/proposed memberships, evaluations, approval, revision, and history. Membership changes never grant permissions.

When requirements have a large uncovered capability gap, the engine emits a factory recommendation. Factory submission is disabled by default; `SelfOrganizationPolicy(auto_submit_factory_requests=True)` allows at most one candidate submission per task and gap key. Submitted candidates follow the existing Factory TESTING/evaluation/approval/activation process and are considered only by a later formation after they become active.

The public demo is `python -m aae organization-demo`. It uses the actual Registry, Selector, Governance Manager, and Self-Organization Engine with deterministic local profiles; no orchestrator or LLM is required.

## Task Orchestration Engine

`aae/orchestration` consumes teams from `SelfOrganizationEngine` and executes assigned work through `AgentRuntime`; it does not create or modify teams itself. If no team is assigned, planning requests one through Self-Organization and blocks execution until an authorized actor approves and activates it. Task approval is a separate governance decision.

`TaskPlanner` converts structured `input.steps` into an inspectable DAG, rejects unresolved dependencies and cycles, and produces deterministic parallel groups. The engine matches steps to active members of the approved team by skill, capability, and explicit permission. `AgentDispatcher` rechecks Registry status and Governance grants before each call. `ExecutionCoordinator` bounds concurrent independent steps; failed prerequisites prevent dependent dispatch. Retry and timeout values come from the task policy. `ResultAggregator` validates declared output fields and reports complete, partial, or failed execution with results, costs, and errors.

Pause, resume, and cancellation require an authorized governance actor. The current Runtime has no cooperative cancellation API, so in-flight calls can finish while pause or cancellation prevents later dispatch. Orchestration uses a replaceable repository interface backed by process-local memory; state is inspectable in the process but not crash-safe. Inter-agent communication remains outside this package.

The end-to-end command is `python -m aae orchestration-demo`.

## Inter-agent communication

The trusted composition root creates `CommunicationService(organization, policy, transport=..., repository=...)` and issues `client(agent_id)` only for authenticated principals. The host owns these privileged objects. This local Python API assumes trusted implementations and provides no process isolation or external authentication. Assigning the service to `runtime.communication` gives production agents a client through `AgentContext.communication` only during RUNNING. It respects the context's narrowed permission set and is excluded from serialization. Incoming messages never start an agent or invoke tools.

### Wire format and scope

`AgentMessage` contains a `MessageHeader`, `MessageRecipient` and `MessagePayload(data)`. Version `aae.message.v1` uses compact UTF-8 JSON with sorted object keys and timezone-aware ISO timestamps. Values can be null, booleans, finite numbers, strings, lists or string-keyed dictionaries of those values. The default 65,536-byte cap covers the whole encoded message. Header fields include message, conversation, correlation, sender, task, execution and team IDs, reply reference, type, priority, creation, expiration and provenance. Treat caller-provided metadata as claims. Use `to_json()` or `to_dict()` for export.

The client binds sender and inbox identity. Use async `send_message(message)`, `send_to_agent(recipient_id, payload)`, `send_to_team(team_id, payload)` or `broadcast(payload)`. Convenience methods accept header keywords and optional `ttl` in seconds. Registry profiles must be ACTIVE and available. Governance requires `comm:send` and `comm:receive` on the respective endpoints. Team messages and direct messages with a team ID also require `comm:team` and current membership of both endpoints in the same ACTIVE team. Broadcast requires `comm:broadcast` on the sender and can be narrowed with `CommunicationPolicy.broadcast_targets`. Group delivery excludes the sender and filters out ineligible members. Restricted types (default `control`) additionally require `comm:restricted` at both ends. No default profile receives these grants.

### Delivery and conversations

The service resolves recipients at send time. It checks grants and membership again on retries and inbox access. Each recipient has an independent receipt. Inspect `get_delivery_status(message_id)` after sending because fan-out can partially succeed. The in-memory transport holds 64 envelopes per inbox by default, highest priority first and FIFO among equal priorities. Queue-full attempts retry according to `retries` and `retry_delay` (defaults 0 retries and 0.01 seconds). Exhaustion leaves a `queue_full` receipt. Expiration and invalidation are lazy on inbox, enqueue and sender status checks. Expiration prevents new delivery and leaves history intact.

`get_agent_inbox()` peeks. Await `receive_messages(limit=1, timeout=0)` to consume once. A positive timeout waits for availability. `acknowledge(message_id)` confirms receipt explicitly. There is no automatic redelivery. IDs are unique within the retained repository. Use `get_message` and `get_conversation` to see your own sent and delivered records, subject to current scope. Conversation IDs alone confer no access.

Await `request(recipient_id, payload, timeout)` while a separate consumer receives and calls `await respond(request_message_id, payload)`. The first valid response completes the waiting future directly, preserving references and provenance without a second inbox copy. A timeout raises `TimeoutError`, an undeliverable request or shutdown raises `RuntimeError`, and unknown, late or duplicate replies raise `ValueError`. Shutdown wakes waiters, marks queued envelopes and stops new sends.

The optional orchestrator callback `async on_step_completed(task_id, *, agent_id, node_id, team_id, execution_id)` can send a notice through an authorized client. Callback failures are recorded separately. Team notices must be consumed while the team remains active. Direct coordination and requests can carry task and execution IDs. Scheduling and aggregation stay in orchestration.

Host-side `store.history()` and Governance audit events record decisions without payloads. Replace `MessageRepository` for message, receipt, acknowledgment, conversation and event history. Implement `Transport` for nonblocking offer, snapshot, removal, async waiting and shutdown. The current service runs on one asyncio loop. History has no retention limit. Queues, pending requests and records are process-local with no crash recovery, durable delivery or exactly-once guarantee.

## Governed collective memory

`aae.memory.MemoryService` uses the existing organization instance for the Registry, Governance Manager and live teams. The synthetic benchmark retains its original `store.CollectiveMemory` API. All new records use serializable dataclasses. `MemoryContent` holds a title and a nonempty object of string-keyed JSON values including arrays, finite numbers, booleans, strings and null. Capture checks the encoded record against a configurable 65,536-byte default. Payloads are data and confer no authority.

### Capture and review

The trusted host calls `capture_experience` with Runtime results, orchestration events or results, team lifecycle events, Factory evaluations or lifecycle events, or explicitly selected communication events. The aliases `ingest_execution_result`, `ingest_orchestration_event` and `ingest_communication_event` use the same adapters. Use `MemoryMetadata` for tags and applicability constraints. Summaries reference original events and omit message bodies and raw step outputs. The source kind, origin and reference identify retries. A conflicting replay fails. Use unique task IDs across executions. Team events and Factory evaluations are checked against existing histories. Configure the organization's Factory to cross-check its lifecycle events. Other typed events depend on authenticated host submission.

`ingest_agent_experience` captures private episodes. `submit_system` accepts authorized system records. The default capture policy restricts host event summaries to system scope. `MemoryPolicy.capture_sources` and `communication_actions` select eligible kinds. Communication capture is explicit. To enable Runtime `submit_message(message_id)`, include `submission` in the latter allowlist and configure Runtime communication. The client checks message visibility and stores only a reference. A message may carry a memory ID, which must be resolved separately under the reader's grants.

Records progress through CAPTURED → NORMALIZED → PENDING_VALIDATION → VALIDATED → APPROVED → ACTIVE. A review can reject or quarantine unsafe records. Active records can be quarantined or deprecated. Archived records remain available for governance review. Replacing content with `update_memory` or `create_new_version` records a reason, preserves the prior version, resets trust and suspends normal retrieval. `get_history` returns version snapshots with reviews and lifecycle events for authorized reviewers. Audit entries carry IDs, actors, decisions, timestamps and reasons. Use non-sensitive reasons and evidence references.

`validate_memory` requires a governance reviewer independent of the origin and current editor. Evidence is deduplicated. Defaults require one external reference for an episode or fact and two for a procedure. A reference of the form `memory:<id>@<version>` must identify active knowledge at review time. External references are reviewer attestations. The service does not fetch or authenticate their contents. Confidence is excluded. The score measures evidence coverage. `approve_memory` and `activate_memory` are separate governance decisions and recheck freshness and conflicts. The validator and approver may be the same authorized reviewer. No score activates a record.

After review, `extract` turns explicit fact or observation key/value pairs and measured outcome or success fields into semantic candidates. Procedure and pattern lists become procedural candidates requiring steps and constraints. The injectable extractor preserves source ID and version and starts another review cycle. Retiring or replacing the source removes its derivatives from use. Duplicate and contradiction checks compare structured claims within matching scope and constraints. They cannot resolve natural-language equivalence.

### Access and retrieval

Only trusted host code supplies actor IDs and accesses repositories. Runtime exposes an identity-bound client for the current production run with narrowed grants. It supports `submit`, `propose_procedure`, `submit_message`, `search`, `retrieve` and `retrieve_for_task`. No client method approves, edits or changes visibility. This Python object boundary assumes trusted agent implementations. Registry eligibility, current grants and the Runtime grant ceiling are checked at use time. `memory:restricted` is additional to `memory:read` for restricted records. Private access requires ownership. Team access requires current ACTIVE membership. Role access checks the current profile. Ecosystem access still requires read permission and approval.

Host APIs include `retrieve`, `search`, `retrieve_for_agent`, `retrieve_for_task`, `link_memories` and `get_related_memories`. Links are directed, cycle checked and filtered for visibility. Filter by category, tags, source kind, agent, task, state and scope. The default requires ACTIVE and approved trust. Setting `trusted_only=False` additionally permits the origin's own pending, validated and approved records within scope. Queries scan current snapshots and rank lexical overlap with configurable title and tag weights. Ties follow insertion order. Results include provenance, validation, trust and matched terms.

`MemoryIntegration(service, lookup=True, capture=True)` is an optional orchestrator adapter. Before each dispatch it records authorized matches as ID/version pairs in context metadata under `memory_refs` and in task history. These references document supplied context, not proof of reasoning. Completion, failure and timeout summaries can be captured independently. Lookup and capture failures emit events and leave the task result intact.

`MemoryRepository` is a synchronous storage port for versioned snapshots and audit events. The default backend assumes a single writer on one event loop, retains versions and history for the process lifetime, and has no crash recovery. Optional retention age limits operational use without deleting history. A persistent adapter would need transactional writes, uniqueness checks and a recovery policy.

## Contracts

The existing project convention is Python dataclasses, so the infrastructure contracts extend `aae.models` rather than adding Pydantic. `AgentProfile`, `AgentContext`, `AgentTask`, `AgentResult`, `AgentStatus`, `AgentCapability`, `AgentPermission`, and `AgentLifecycleEvent` validate core invariants and expose JSON-friendly `to_dict()` methods where appropriate. Runtime contract exports are collected in `aae.agents.runtime.contracts`.

## Bootstrap demo

`build_infrastructure()` registers Meta, Builder, Worker, Memory, and Evaluator profiles with local-compute-only permissions and deterministic mock implementations. `python -m aae infra-demo` selects agents through the registry, runs a Worker task through the runtime, runs a separate Evaluator task, and prints structured results and lifecycle events. No LLM is called.

## Known boundaries

- Registry, lifecycle events, and governance audit events are process-local and are not persisted.
- Timeout and cost measurements are wall-clock estimates suitable for this prototype, not billing-grade accounting.
- Permissions are enforced at the runtime/tool boundary only when tools are requested through `GovernanceManager`; an agent implementation must not bypass that boundary.
- Mock role agents demonstrate infrastructure and do not perform research, memory retrieval, agent construction, or semantic evaluation.
