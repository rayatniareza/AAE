"""Deterministic lexical scoring, applied only to accessible records."""
import re
from .models import MemoryPolicy, MemoryQuery, MemoryRecord, MemorySearchResult


def tokens(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def rank(r: MemoryRecord, q: MemoryQuery, policy: MemoryPolicy) -> MemorySearchResult | None:
    src = r.provenance.source
    if any(wanted is not None and wanted != actual for wanted, actual in (
            (q.category, r.category), (q.source, src.kind), (q.agent_id, src.origin),
            (q.task_id, r.provenance.task_id), (q.state, r.state), (q.scope, r.access.scope))):
        return None
    if not set(q.tags).issubset(r.metadata.tags):
        return None
    terms = tokens(q.text)
    matches = terms & tokens(r.content.to_json())
    tags = terms & tokens(" ".join(r.metadata.tags))
    if terms and not (matches or tags):
        return None
    score = len(matches) + policy.tag_weight * len(tags) + policy.title_weight * len(terms & tokens(r.content.title))
    return MemorySearchResult(r, score, "matched " + ", ".join(sorted(matches | tags)) if terms else "metadata match")
