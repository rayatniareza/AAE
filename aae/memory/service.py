"""Collective memory host API. Runtime receives only a bound MemoryClient."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

from aae.models import AgentStatus, AgentTask, utc_now
from aae.organization.self_organization.models import TeamStatus
from .ingestion import normalize
from .models import (MemoryRecord, MemoryType, MemoryState as State, MemoryTrust as Trust,
                     MemoryPolicy, MemoryContent, MemoryProvenance, MemorySource,
                     MemoryAccessPolicy, MemoryMetadata, MemoryQuery, MemoryRelationship,
                     MemoryLifecycleEvent, MemoryValidation, MemorySearchResult, validate_json)
from .repository import MemoryRepository, InMemoryRepository
from .retriever import rank
from .validator import Extractor, assess, conflicts


TRANSITIONS = {
    State.CAPTURED: {State.NORMALIZED},
    State.NORMALIZED: {State.PENDING_VALIDATION},
    State.PENDING_VALIDATION: {State.VALIDATED, State.REJECTED, State.QUARANTINED},
    State.VALIDATED: {State.APPROVED, State.REJECTED, State.QUARANTINED},
    State.APPROVED: {State.ACTIVE, State.QUARANTINED, State.REJECTED},
    State.ACTIVE: {State.DEPRECATED, State.QUARANTINED},
    State.DEPRECATED: {State.ARCHIVED},
    State.REJECTED: {State.ARCHIVED},
    State.QUARANTINED: {State.ARCHIVED},
}


class MemoryService:
    def __init__(self, organization, *, policy: MemoryPolicy | None = None,
                 repository: MemoryRepository | None = None, extractor=None, clock=utc_now):
        self.org = organization
        self.gov = organization.governance
        self.policy = deepcopy(policy or MemoryPolicy())
        self.repo = repository or InMemoryRepository()
        self.extractor = extractor or Extractor()
        self.clock = clock

    def _audit(self, actor, action, record=None, reason="", decision="allowed", mid=""):
        p = record.provenance if record else None
        event = MemoryLifecycleEvent(record.memory_id if record else mid, record.version if record else 0,
            actor, action, decision, reason, p.task_id if p else None, p.correlation_id if p else None)
        self.repo.append(event)
        self.gov.record_memory_event(actor, action, event.to_dict())

    @contextmanager
    def _attempt(self, actor, action, mid=""):
        try:
            yield
        except Exception as exc:
            self._audit(actor, action, reason=type(exc).__name__, decision="denied", mid=mid)
            raise

    def _agent(self, actor: str, operation: str, scope=None):
        try:
            profile = self.org.registry.get(actor)
        except KeyError as exc:
            raise PermissionError("unknown agent") from exc
        if profile.status != AgentStatus.ACTIVE:
            raise PermissionError("inactive agent")
        self.gov.require_memory(actor, operation, scope)
        return profile

    def _move(self, r: MemoryRecord, state: State, actor: str, reason=""):
        if state not in TRANSITIONS.get(r.state, set()):
            raise ValueError(f"invalid memory transition {r.state} -> {state}")
        r.state = state
        r.updated_at = self.clock()
        self.repo.save(r)
        self._audit(actor, state.value, r, reason)

    def _check(self, r: MemoryRecord):
        validate_json(r.content.data)
        if len(r.to_json().encode()) > self.policy.max_bytes:
            raise ValueError("memory exceeds size limit")

    def _capture(self, r: MemoryRecord, actor: str) -> MemoryRecord:
        self._check(r)
        self.repo.save(r)
        self._audit(actor, "captured", r)
        r.content = MemoryContent(r.content.title.strip(), r.content.data)
        self._move(r, State.NORMALIZED, actor)
        self._move(r, State.PENDING_VALIDATION, actor)
        return deepcopy(r)

    def _episode(self, content, provenance, metadata, access):
        src = provenance.source
        if type(content) is not MemoryContent or type(metadata) is not MemoryMetadata:
            raise ValueError("invalid episode data")
        content = MemoryContent(content.title.strip(), content.data)
        if src.kind not in self.policy.capture_sources:
            raise ValueError("source disabled")
        for r in self.repo.current():
            if r.category == MemoryType.EPISODIC and r.provenance.source == src:
                original = self.repo.get(r.memory_id, 1)
                if (original.content != content or original.access != access or original.metadata != metadata
                        or original.provenance != provenance):
                    raise ValueError("conflicting source reference")
                self._audit(src.origin, "duplicate", r)
                return r
        return self._capture(MemoryRecord(MemoryType.EPISODIC, content, provenance, metadata, access,
                                         created_at=self.clock()), src.origin)

    def capture_experience(self, source, metadata: MemoryMetadata | None = None) -> MemoryRecord:
        with self._attempt("ingestion", "ingestion"):
            content, p = normalize(source, self.policy)
            if p.source.kind in ("runtime", "communication"):
                self._agent(p.source.origin, "write")
            if p.source.kind == "evaluation":
                if source.to_dict() not in self.org.registry.get(source.candidate_id).evaluation_history:
                    raise ValueError("unknown evaluation")
            if p.source.kind == "factory" and self.org.factory is not None:
                if source not in self.org.factory.get_creation_status(source.candidate_id).events:
                    raise ValueError("unknown factory event")
            if p.source.kind == "team":
                team = self.org.get_team(content.data["team"])
                if source not in team.lifecycle_history:
                    raise ValueError("unknown team event")
            return self._episode(content, p, metadata or MemoryMetadata(), MemoryAccessPolicy("restricted"))

    ingest_orchestration_event = capture_experience
    ingest_communication_event = capture_experience
    ingest_execution_result = capture_experience

    def ingest_agent_experience(self, agent_id: str, content: MemoryContent, metadata=None,
                                *, reference=None, task_id=None) -> MemoryRecord:
        with self._attempt(agent_id, "ingestion"):
            self._agent(agent_id, "write")
            src = MemorySource("agent", str(uuid4()) if reference is None else reference, agent_id)
            return self._episode(content, MemoryProvenance(src, task_id), metadata or MemoryMetadata(),
                                 MemoryAccessPolicy())

    def submit_system(self, content: MemoryContent, reference: str, actor_id: str,
                      metadata=None) -> MemoryRecord:
        with self._attempt(actor_id, "ingestion"):
            self.gov.require_memory_review(actor_id)
            src = MemorySource("system", reference, actor_id)
            return self._episode(content, MemoryProvenance(src), metadata or MemoryMetadata(),
                                 MemoryAccessPolicy("restricted"))

    def extract(self, memory_id: str, field: str, actor_id: str, access=None) -> MemoryRecord:
        with self._attempt(actor_id, "extraction", memory_id):
            self.gov.require_memory_review(actor_id)
            r = self.repo.get(memory_id)
            if r.category != MemoryType.EPISODIC or r.state not in (State.VALIDATED, State.APPROVED, State.ACTIVE) or not self._fresh(r):
                raise ValueError("validated current experience required")
            if access and access.scope == "team":
                team = self.org.get_team(access.target)
                if team.status != TeamStatus.ACTIVE:
                    raise ValueError("active team required")
            category, content = self.extractor.extract(r, field)
            p = replace(r.provenance, derived_from=memory_id, source_version=r.version)
            candidate = MemoryRecord(category, content, p, r.metadata, access or r.access,
                                     created_at=self.clock(), trust=Trust.SUPPORTED)
            self._audit(actor_id, "extraction", r)
            return self._capture(candidate, actor_id)

    def _fresh(self, r: MemoryRecord) -> bool:
        age = self.policy.retention.max_age_seconds
        if r.provenance.source_time and r.provenance.source_time > self.clock():
            return False
        if age is not None and (self.clock() - (r.provenance.source_time or r.created_at)).total_seconds() >= age:
            return False
        if r.provenance.derived_from:
            source = self.repo.get(r.provenance.derived_from)
            return (source.version == r.provenance.source_version and source.state in
                    (State.VALIDATED, State.APPROVED, State.ACTIVE) and self._fresh(source))
        return True

    def _active(self):
        return [r for r in self.repo.current() if r.state == State.ACTIVE and self._fresh(r)]

    def validate_memory(self, memory_id: str, validator_id: str, evidence=()) -> MemoryValidation:
        with self._attempt(validator_id, "validation", memory_id):
            r = self.repo.get(memory_id)
            self.gov.require_memory_review(validator_id, (r.provenance.source.origin, r.editor))
            if r.state != State.PENDING_VALIDATION:
                raise ValueError("review requires pending record")
            review = assess(r, validator_id, evidence, self.policy, self._active(), self._fresh(r))
            if len(review.to_json().encode()) > self.policy.max_bytes:
                raise ValueError("review exceeds size limit")
            r.validations.append(review)
            r.updated_at = self.clock()
            self._audit(validator_id, "validation", r, review.next_action)
            if review.valid:
                r.trust = Trust.VALIDATED
                self._move(r, State.VALIDATED, validator_id)
            else:
                self.repo.save(r)
            return review

    def _decision(self, mid, actor, target, reason=""):
        with self._attempt(actor, target.value, mid):
            r = self.repo.get(mid)
            exclusions = (r.provenance.source.origin, r.editor) if target == State.APPROVED else ()
            self.gov.require_memory_review(actor, exclusions)
            if target in (State.APPROVED, State.ACTIVE):
                if not self._fresh(r) or conflicts(r, self._active()):
                    raise ValueError("stale or conflicting memory")
                if target == State.APPROVED:
                    r.approved_by = actor
                    r.trust = Trust.APPROVED
            elif not reason.strip():
                raise ValueError("reason required")
            self._move(r, target, actor, reason)
            return r

    def approve_memory(self, memory_id: str, actor_id: str):
        return self._decision(memory_id, actor_id, State.APPROVED)

    def activate_memory(self, memory_id: str, actor_id: str):
        return self._decision(memory_id, actor_id, State.ACTIVE)

    def reject_memory(self, memory_id: str, actor_id: str, reason: str):
        return self._decision(memory_id, actor_id, State.REJECTED, reason)

    def quarantine_memory(self, memory_id: str, actor_id: str, reason: str):
        return self._decision(memory_id, actor_id, State.QUARANTINED, reason)

    def deprecate_memory(self, memory_id: str, actor_id: str, reason: str):
        return self._decision(memory_id, actor_id, State.DEPRECATED, reason)

    def archive_memory(self, memory_id: str, actor_id: str, reason: str):
        return self._decision(memory_id, actor_id, State.ARCHIVED, reason)

    def _visible(self, r, profile, trusted, scope=None):
        if not self._fresh(r):
            return False
        owner = r.provenance.source.origin == profile.agent_id
        if r.state != State.ACTIVE or r.trust != Trust.APPROVED:
            if trusted or not owner or r.state not in (State.PENDING_VALIDATION, State.VALIDATED, State.APPROVED):
                return False
        access = r.access
        if access.scope == "private":
            return owner
        if access.scope == "team":
            team = self.org.get_team(access.target)
            return team.status == TeamStatus.ACTIVE and profile.agent_id in team.agent_ids
        if access.scope == "role":
            return access.target == profile.role
        if access.scope == "restricted":
            try:
                self.gov.require_memory(profile.agent_id, "restricted", scope)
            except PermissionError:
                return False
        return True

    def _project(self, record, profile, trusted, scope):
        record.relationships = [edge for edge in record.relationships if
            self._visible(self.repo.get(edge.target_id), profile, trusted, scope)]
        return record

    def retrieve(self, memory_id: str, requester_id: str, context=None, *, scope=None) -> MemoryRecord:
        with self._attempt(requester_id, "retrieval", memory_id):
            profile = self._agent(requester_id, "read", scope)
            trusted = (context or {}).get("trusted_only", True)
            try:
                r = self.repo.get(memory_id)
            except KeyError:
                raise PermissionError("memory unavailable") from None
            if not self._visible(r, profile, trusted, scope):
                raise PermissionError("memory unavailable")
            self._audit(requester_id, "retrieval", r)
            return self._project(r, profile, trusted, scope)

    def search(self, query: str | MemoryQuery, requester_id: str, filters=None, limit=10,
               *, scope=None) -> list[MemorySearchResult]:
        with self._attempt(requester_id, "search"):
            profile = self._agent(requester_id, "read", scope)
            q = replace(MemoryQuery(query) if isinstance(query, str) else query, **(filters or {}))
            if type(limit) is not int or limit < 1:
                raise ValueError("positive limit required")
            hits = []
            for r in self.repo.current():
                if self._visible(r, profile, q.trusted_only, scope):
                    hit = rank(self._project(r, profile, q.trusted_only, scope), q, self.policy)
                    if hit:
                        hits.append(hit)
            hits.sort(key=lambda hit: -hit.score)
            self._audit(requester_id, "search")
            for hit in hits[:limit]:
                self._audit(requester_id, "retrieval", hit.record)
            return hits[:limit]

    def retrieve_for_task(self, task: AgentTask, requester_id: str, limit=5, *, scope=None):
        return self.search(" ".join([task.description, *task.required_skills]), requester_id,
                           limit=limit, scope=scope)

    def retrieve_for_agent(self, agent_id: str, context=None, limit=5):
        return self.search("", agent_id, context, limit)

    def get_related_memories(self, memory_id: str, requester_id: str):
        r = self.retrieve(memory_id, requester_id)
        return [self.retrieve(edge.target_id, requester_id) for edge in r.relationships]

    def link_memories(self, source_id: str, target_id: str, relationship_type: str, actor_id: str):
        with self._attempt(actor_id, "link", source_id):
            self.gov.require_memory_review(actor_id)
            r = self.repo.get(source_id)
            if relationship_type not in ("supports", "depends_on", "related"):
                raise ValueError("invalid relationship")
            seen, stack = set(), [target_id]
            while stack:
                mid = stack.pop()
                if mid == source_id:
                    raise ValueError("circular relationship")
                if mid not in seen:
                    seen.add(mid)
                    current = self.repo.get(mid)
                    stack.extend(edge.target_id for edge in current.relationships)
                    if current.provenance.derived_from:
                        stack.append(current.provenance.derived_from)
            edge = MemoryRelationship(source_id, target_id, relationship_type)
            if edge in r.relationships or r.state == State.ARCHIVED:
                raise ValueError("duplicate or archived relationship")
            r.relationships.append(edge)
            r.updated_at = self.clock()
            self.repo.save(r)
            self._audit(actor_id, "link", r, target_id)
            return edge

    def update_memory(self, memory_id: str, changes: dict, actor_id: str):
        with self._attempt(actor_id, "version", memory_id):
            r = self.repo.get(memory_id)
            self.gov.require_memory_review(actor_id, (r.provenance.source.origin,))
            if set(changes) != {"content", "reason"} or not changes["reason"].strip():
                raise ValueError("only content and a required change reason are accepted")
            if r.state in (State.ARCHIVED, State.REJECTED, State.QUARANTINED):
                raise ValueError("record closed")
            content = changes["content"]
            if type(content) is not MemoryContent:
                raise ValueError("expected MemoryContent")
            new = replace(r, content=content, version=r.version + 1, editor=actor_id,
                          state=State.CAPTURED, trust=Trust.UNVERIFIED, validations=[],
                          approved_by=None, updated_at=self.clock())
            self._check(new)
            self._audit(actor_id, "version", new, changes["reason"])
            return self._capture(new, actor_id)

    def create_new_version(self, memory_id: str, content: MemoryContent, actor_id: str, reason: str):
        return self.update_memory(memory_id, {"content": content, "reason": reason}, actor_id)

    def get_history(self, memory_id: str, actor_id: str):
        with self._attempt(actor_id, "history", memory_id):
            self.gov.require_memory_review(actor_id)
            r = self.repo.get(memory_id)
            self._audit(actor_id, "history", r)
            return [self.repo.get(memory_id, n) for n in range(1, r.version + 1)], self.repo.history(memory_id)

    def client(self, agent_id, permissions, active, execution_id, communication=None):
        return MemoryClient(self, agent_id, permissions, active, execution_id, communication)


class MemoryClient:
    """The host binds a single Runtime invocation to its original grant ceiling."""
    def __init__(self, service, agent_id, permissions, active, execution_id, communication):
        self.__service = service
        self.__actor = agent_id
        self.__scope = frozenset(permissions)
        self.__active = active
        self.__execution = execution_id
        self.__communication = communication

    def submit_message(self, message_id: str) -> MemoryRecord:
        """Explicitly retain a reference to an accessible message, excluding its body."""
        self._check("write")
        service = self.__service
        with service._attempt(self.__actor, "ingestion"):
            if self.__communication is None or "submission" not in service.policy.communication_actions:
                raise PermissionError("message submission disabled")
            msg = self.__communication.get_message(message_id)
            h = msg.header
            src = MemorySource("communication", message_id, self.__actor)
            p = MemoryProvenance(src, h.task_id, h.execution_id, h.correlation_id, h.created_at)
            content = MemoryContent("Message reference", {"sender": h.sender_id, "message_id": message_id})
            return service._episode(content, p, MemoryMetadata(), MemoryAccessPolicy())

    def _check(self, operation):
        with self.__service._attempt(self.__actor, operation):
            if not self.__active():
                raise PermissionError("memory client expired")
            self.__service._agent(self.__actor, operation, self.__scope)

    def submit(self, content: MemoryContent, metadata=None):
        self._check("write")
        return self.__service.ingest_agent_experience(self.__actor, content, metadata,
                                                      task_id=self.__execution)

    def propose_procedure(self, title: str, steps: list[str], constraints: list[str]):
        return self.submit(MemoryContent(title, {"procedure": steps}), MemoryMetadata(constraints=constraints))

    def search(self, query, filters=None, limit=10):
        self._check("read")
        return self.__service.search(query, self.__actor, filters, limit, scope=self.__scope)

    def retrieve(self, memory_id: str):
        self._check("read")
        return self.__service.retrieve(memory_id, self.__actor, scope=self.__scope)

    def retrieve_for_task(self, task: AgentTask, limit=5):
        self._check("read")
        return self.__service.retrieve_for_task(task, self.__actor, limit, scope=self.__scope)
