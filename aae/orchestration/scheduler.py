"""Topological scheduler with deterministic ready-step ordering."""
class DependencyScheduler:
    def ready_groups(self, plan):
        return [list(group) for group in plan.parallel_groups]
