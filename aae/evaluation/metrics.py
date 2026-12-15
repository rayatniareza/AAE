"""Metric definitions and deterministic, missing-aware scoring."""
from math import isfinite
from statistics import fmean, pvariance

from .models import EvaluationError, MetricDefinition, MetricResult

PRIMARY = {"agent": "success", "team": "completion", "task": "completion",
           "memory": "validation", "ecosystem": "completion"}
SCOPES = dict(a="agent", t="team", j="task", m="memory", e="ecosystem")


class MetricRegistry:
    def __init__(self):
        self.definitions = {}

    def register(self, definition: MetricDefinition) -> None:
        if definition.metric_id in self.definitions:
            raise EvaluationError("duplicate metric")
        self.definitions[definition.metric_id] = definition

    @classmethod
    def defaults(cls):
        registry = cls()
        def add(key, scopes, description, *, direction="higher", unit="ratio", method="mean",
                origin="derived", weight=1, minimum=1, input_key=None):
            registry.register(MetricDefinition(key, key.replace("_", " "), description,
                tuple(SCOPES[c] for c in scopes), input_key or key, method, unit, direction,
                "none" if direction == "neutral" else "unit", weight, minimum, origin=origin))

        add("success", "atje", "Successful Runtime attempts", weight=3)
        add("completion", "tje", "Fully completed tasks", weight=3)
        add("step_success", "atje", "Successful final step outcomes")
        add("quality", "atje", "Declared output contracts satisfied")
        add("capability", "atje", "Success on steps with declared capability or skill requirements")
        add("consistency", "a", "Outcome stability in one task category", method="consistency",
            minimum=2, weight=0)
        add("coverage", "te", "Fraction of team requirements covered")
        add("balance", "te", "Share of members assigned work", weight=0)
        add("utilization", "e", "Fraction of active agents observed executing", weight=0)
        add("dependencies", "tje", "Dependent steps whose prerequisites succeeded")
        add("plan_completion", "tje", "Share of planned nodes successfully completed")
        add("delivery", "atje", "Delivered share of resolved delivery outcomes")
        add("responses", "atje", "Responses among completed or timed-out requests")
        add("factory_success", "e", "Activated share of terminal creation decisions")
        add("provenance", "me", "Presence of source identity and reference")
        add("validation", "me", "Latest independent evidence assessment", weight=2)
        add("active_trust", "me", "Current approved operational status", weight=0)
        add("reuse_completion", "m", "Completion when a reference was supplied", weight=0)
        add("evolution_success", "e", "Improved share of measured evolution outcomes", weight=0)
        for key, scopes in (("timeout","atje"), ("retry","atje"), ("partial","tje"),
                            ("permission_denial","atje"), ("contradiction","me"), ("duplicate","me")):
            add(key, scopes, "Observed frequency of " + key, direction="lower", weight=0)
        for key, scopes in (("failures","atje"), ("gaps","te"), ("reuse","me"),
                            ("violations","atje"), ("processing_failures","atje"),
                            ("dependency_failures","tje"), ("evidence_count","me")):
            add(key, scopes, "Observed " + key, direction="neutral", unit="count", method="sum")
        for key, scopes in (("duration","atje"), ("wall_time","tje"), ("overhead","tje"), ("age","me")):
            add(key, scopes, "Mean " + key, direction="neutral", unit="seconds",
                origin="measured" if key in ("duration", "wall_time") else "derived")
        add("cost", "atje", "Sum of attempt cost estimates including retries", direction="neutral",
            unit="cost", method="sum", origin="estimated")
        return registry

    def calculate(self, scope, evidence, policy):
        definitions = {k: d for k, d in self.definitions.items() if scope in d.scopes}
        required = {PRIMARY[scope], *policy.required}
        if not required <= definitions.keys() or not policy.weights.keys() <= self.definitions.keys():
            raise EvaluationError("unknown or inapplicable metric")
        results, weighted, weights = {}, [], []
        for key, d in definitions.items():
            rows = [e for e in evidence if e.values.get(d.input_key) is not None]
            values = [float(e.values[d.input_key]) for e in rows]
            if any(not isfinite(v) for v in values):
                raise EvaluationError("nonfinite metric observation")
            raw = score = None
            if len(rows) >= max(policy.min_samples, d.minimum):
                raw = {"mean": fmean, "count": len, "sum": sum,
                       "consistency": lambda v: 1 - 4 * pvariance(v)}[d.method](values)
                if d.normalization != "none" and d.direction != "neutral":
                    if raw < 0 or (d.normalization == "unit" and raw > 1):
                        raise EvaluationError("metric outside normalization range")
                    score = raw if d.normalization == "unit" else raw / (1 + raw)
                    if d.direction == "lower":
                        score = 1 - score
                    weight = policy.weights.get(key, d.weight)
                    weighted.append(weight * score)
                    weights.append(weight)
            results[key] = MetricResult(raw, score, len(rows), d.origin if raw is not None else "unavailable",
                                        tuple(r.reference for r in rows), d.unit)
        total = sum(weights)
        overall = sum(weighted) / total if total and all(results[k].raw is not None for k in required) else None
        confidence = min(1., min(results[k].samples for k in required) / max(3, policy.min_samples))
        return results, overall, confidence
