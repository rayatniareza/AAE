"""Independent review of structured claims, with explicit host evidence attestations."""
from .models import MemoryContent, MemoryRecord, MemoryType, MemoryValidation, MemoryPolicy


class Extractor:
    def extract(self, episode: MemoryRecord, field: str) -> tuple[MemoryType, MemoryContent]:
        data = episode.content.data
        if field in {"procedure", "pattern"}:
            steps = data.get(field)
            if not isinstance(steps, list) or not steps or not all(type(v) is str and v.strip() for v in steps):
                raise ValueError("expected explicit procedure steps")
            return MemoryType.PROCEDURAL, MemoryContent(episode.content.title, {"steps": steps})
        if field in {"fact", "observation"}:
            claim = data.get(field)
            if not isinstance(claim, dict) or not claim.get("key") or "value" not in claim:
                raise ValueError("expected explicit key and value")
            return MemoryType.SEMANTIC, MemoryContent(episode.content.title, claim)
        if field in {"outcome", "success"} and field in data:
            key = field + "/" + episode.provenance.source.reference
            return MemoryType.SEMANTIC, MemoryContent(episode.content.title, {"key": key, "value": data[field]})
        raise ValueError("unsupported or missing extraction field")


def conflicts(record: MemoryRecord, active: list[MemoryRecord]) -> tuple[str, ...]:
    issues = set()
    for other in active:
        if other.memory_id == record.memory_id or other.category != record.category:
            continue
        if other.access != record.access or other.metadata.constraints != record.metadata.constraints:
            continue
        if record.access.scope == "private" and other.provenance.source.origin != record.provenance.source.origin:
            continue
        if MemoryContent("claim", other.content.data).to_json() == MemoryContent("claim", record.content.data).to_json():
            issues.add("duplicate")
        elif record.category == MemoryType.SEMANTIC and other.content.data["key"] == record.content.data.get("key"):
            issues.add("contradiction")
    return tuple(sorted(issues))


def assess(record: MemoryRecord, actor: str, evidence: list[str], policy: MemoryPolicy,
           active: list[MemoryRecord], current: bool) -> MemoryValidation:
    if type(evidence) not in (list, tuple) or any(type(e) is not str or not e.strip() for e in evidence):
        raise ValueError("expected evidence references")
    refs = tuple(dict.fromkeys(e.strip() for e in evidence))
    eligible = {f"memory:{r.memory_id}@{r.version}" for r in active if r.memory_id != record.memory_id}
    unsupported = [ref for ref in refs if (ref.startswith("memory:") and ref not in eligible)
                   or ref.casefold().startswith("confidence:")]
    needed = policy.minimum_evidence.get(record.category, 1)
    count = len(refs) - len(unsupported)
    missing = max(0, needed - count)
    warnings = []
    if unsupported:
        warnings.append("confidence or unavailable memory cannot establish evidence")
    data = record.content.data
    if not current:
        warnings.append("expired or superseded source")
    if record.category == MemoryType.PROCEDURAL:
        steps = data.get("steps")
        if not record.metadata.constraints or not isinstance(steps, list) or not steps or not all(
                type(step) is str and step.strip() for step in steps):
            warnings.append("steps and applicability constraints required")
    if record.category == MemoryType.SEMANTIC and (
            type(data.get("key")) is not str or not data["key"].strip() or "value" not in data):
        warnings.append("missing fact key or value")
    issues = conflicts(record, active)
    valid = not (warnings or issues or missing)
    return MemoryValidation(actor, valid, 0 if warnings or issues else min(1, count / needed),
                            refs, tuple(warnings), issues, missing, "seek approval" if valid else "revise")
