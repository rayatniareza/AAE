"""Bounded per-task concurrent execution coordinator."""
import asyncio

class ExecutionCoordinator:
    def __init__(self, *, global_max_concurrency=8, global_max_concurrency_per_agent=1):
        if global_max_concurrency < 1 or global_max_concurrency_per_agent < 1:
            raise ValueError("global concurrency limits must be positive")
        self.global_max_concurrency=global_max_concurrency
        self.global_max_concurrency_per_agent=global_max_concurrency_per_agent
        self._loop=None; self._global=None; self._agent_limits={}

    async def run_group(self, callables, *, max_concurrency, agent_ids=None, max_per_agent=1):
        loop=asyncio.get_running_loop()
        if loop is not self._loop:
            self._loop=loop
            self._global=asyncio.Semaphore(self.global_max_concurrency)
            self._agent_limits={}
        semaphore = asyncio.Semaphore(max_concurrency)
        ids = agent_ids or [None] * len(callables)
        per_agent = {agent_id: asyncio.Semaphore(max_per_agent) for agent_id in set(ids) if agent_id is not None}
        global_per_agent = {agent_id:self._agent_limits.setdefault(agent_id,asyncio.Semaphore(self.global_max_concurrency_per_agent))
                            for agent_id in set(ids) if agent_id is not None}
        async def bounded(fn, agent_id):
            async with semaphore:
                async with self._global:
                    if agent_id is None: return await fn()
                    async with per_agent[agent_id]:
                        async with global_per_agent[agent_id]: return await fn()
        return await asyncio.gather(*(bounded(fn, agent_id) for fn, agent_id in zip(callables, ids)))
