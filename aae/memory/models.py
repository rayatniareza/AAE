"""JSON contracts shared by capture, review and retrieval."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from aae.communication.models import Wire, validate_json
from aae.models import utc_now


class MemoryType(StrEnum):
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"


class MemoryState(StrEnum):
    CAPTURED = "captured"
    NORMALIZED = "normalized"
    PENDING_VALIDATION = "pending_validation"
    VALIDATED = "validated"
    APPROVED = "approved"
    ACTIVE = "active"
    REJECTED = "rejected"
    QUARANTINED = "quarantined"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


class MemoryTrust(StrEnum):
    UNVERIFIED = "unverified"
    SUPPORTED = "evidence_supported"
    VALIDATED = "independently_validated"
    APPROVED = "approved_for_use"


@dataclass(frozen=True)
class MemoryContent(Wire):
    title: str
    data: dict

    def __post_init__(self):
        if type(self.title) is not str or not self.title.strip() or type(self.data) is not dict or not self.data:
            raise ValueError("title and nonempty structured data required")
        validate_json(self.data)


@dataclass(frozen=True)
class MemorySource(Wire):
    kind: str
    reference: str
    origin: str

    def __post_init__(self):
        if any(type(s) is not str or not s.strip() for s in (self.kind, self.reference, self.origin)):
            raise ValueError("source kind, reference and origin required")


@dataclass(frozen=True)
class MemoryProvenance(Wire):
    source: MemorySource
    task_id: str | None = None
    execution_id: str | None = None
    correlation_id: str | None = None
    source_time: datetime | None = None
    derived_from: str | None = None
    source_version: int | None = None

    def __post_init__(self):
        if type(self.source) is not MemorySource:
            raise ValueError("verified source fields required")
        for value in (self.task_id, self.execution_id, self.correlation_id, self.derived_from):
            if value is not None and (type(value) is not str or not value.strip()):
                raise ValueError("invalid provenance reference")
        if self.source_time is not None and self.source_time.utcoffset() is None:
            raise ValueError("source timestamp requires timezone")


@dataclass(frozen=True)
class MemoryMetadata(Wire):
    tags: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()

    def __post_init__(self):
        for values in (self.tags, self.constraints):
            if not isinstance(values, (tuple, list)) or any(type(v) is not str or not v.strip() for v in values):
                raise ValueError("metadata requires lists of nonempty strings")


@dataclass(frozen=True)
class MemoryAccessPolicy(Wire):
    scope: str = "private"
    target: str | None = None

    def __post_init__(self):
        if self.scope not in {"private", "team", "role", "ecosystem", "restricted"}:
            raise ValueError("invalid scope")
        if self.scope in {"team", "role"}:
            if type(self.target) is not str or not self.target.strip():
                raise ValueError("team or role required")
        elif self.target is not None:
            raise ValueError("unexpected target")


@dataclass(frozen=True)
class MemoryRetentionPolicy(Wire):
    max_age_seconds: float | None = None

    def __post_init__(self):
        if self.max_age_seconds is not None and not 0 < self.max_age_seconds < float("inf"):
            raise ValueError("invalid retention interval")


@dataclass(frozen=True)
class MemoryPolicy(Wire):
    max_bytes: int = 65536
    capture_sources: tuple[str, ...] = ("agent", "runtime", "orchestration", "task_event",
                                       "team", "factory", "evaluation", "communication", "system")
    communication_actions: tuple[str, ...] = ("acknowledged", "response_delivered")
    minimum_evidence: dict = field(default_factory=lambda: {"episodic": 1, "semantic": 1, "procedural": 2})
    retention: MemoryRetentionPolicy = field(default_factory=MemoryRetentionPolicy)
    tag_weight: float = 2.0
    title_weight: float = 1.5

    def __post_init__(self):
        if self.max_bytes < 1 or any(type(n) is not int or n < 1 for n in self.minimum_evidence.values()):
            raise ValueError("invalid memory policy")


@dataclass(frozen=True)
class MemoryValidation(Wire):
    validator: str
    valid: bool
    score: float
    evidence: tuple[str, ...]
    warnings: tuple[str, ...]
    contradictions: tuple[str, ...]
    missing_evidence: int
    next_action: str
    occurred_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class MemoryRelationship(Wire):
    source_id: str
    target_id: str
    relationship_type: str


@dataclass
class MemoryRecord(Wire):
    category: MemoryType
    content: MemoryContent
    provenance: MemoryProvenance
    metadata: MemoryMetadata
    access: MemoryAccessPolicy
    memory_id: str = field(default_factory=lambda: str(uuid4()))
    version: int = 1
    state: MemoryState = MemoryState.CAPTURED
    trust: MemoryTrust = MemoryTrust.UNVERIFIED
    validations: list[MemoryValidation] = field(default_factory=list)
    relationships: list[MemoryRelationship] = field(default_factory=list)
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    editor: str | None = None
    approved_by: str | None = None

    def __post_init__(self):
        if (type(self.category) is not MemoryType or type(self.content) is not MemoryContent
                or type(self.provenance) is not MemoryProvenance or type(self.metadata) is not MemoryMetadata
                or type(self.access) is not MemoryAccessPolicy or self.version < 1 or not self.memory_id):
            raise ValueError("invalid memory contract")


@dataclass(frozen=True)
class MemoryQuery(Wire):
    text: str = ""
    tags: tuple[str, ...] = ()
    category: str | None = None
    source: str | None = None
    agent_id: str | None = None
    task_id: str | None = None
    state: str | None = None
    scope: str | None = None
    trusted_only: bool = True


@dataclass(frozen=True)
class MemorySearchResult(Wire):
    record: MemoryRecord
    score: float
    explanation: str


@dataclass(frozen=True)
class MemoryLifecycleEvent(Wire):
    memory_id: str
    version: int
    actor: str
    action: str
    decision: str
    reason: str
    task_id: str | None
    correlation_id: str | None
    occurred_at: datetime = field(default_factory=utc_now)
    event_id: str = field(default_factory=lambda: str(uuid4()))
