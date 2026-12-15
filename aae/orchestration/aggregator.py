from .models import TaskExecutionResult, TaskState

class ResultAggregator:
    def aggregate(self, task, steps):
        outputs, encoded, errors, missing, cost = {}, {}, [], [], 0.0
        for step in steps:
            rows = [r.to_dict() for r in step.results]
            encoded[step.node.node_id] = rows
            successful = next((r for r in reversed(step.results) if r.success), None)
            if successful is None:
                errors.append(f"step {step.node.node_id} {step.state.value.lower()}")
                continue
            out = successful.output
            cost += successful.resources.get("estimated_cost", 0.0)
            if step.node.expected_output and not self._matches(out, step.node.expected_output):
                errors.append(f"step {step.node.node_id} output does not match its contract")
            outputs[step.node.node_id] = out
        for key in task.expected_output:
            if key not in outputs and not any(isinstance(v, dict) and key in v for v in outputs.values()): missing.append(key)
        if missing: errors.append(f"missing final outputs: {', '.join(missing)}")
        failures = sum(not any(r.success for r in s.results) for s in steps)
        timed_out = any(s.state.value == "TIMED_OUT" for s in steps)
        state = (TaskState.COMPLETED if not errors else TaskState.PARTIAL if outputs and task.policy.allow_partial_results
                 else TaskState.TIMED_OUT if timed_out else TaskState.FAILED)
        return TaskExecutionResult(task.task.task_id, state, outputs, encoded, errors, missing, cost)

    @classmethod
    def _matches(cls, output, contract):
        if not isinstance(output, dict) or not set(contract).issubset(output): return False
        types={"string":str,"str":str,"integer":int,"int":int,"number":(int,float),"float":(int,float),"boolean":bool,"bool":bool,"object":dict,"array":list}
        for key, expected in contract.items():
            kind=types.get(expected.lower()) if isinstance(expected,str) else None
            if kind is not None and (isinstance(output[key],bool) and kind in (int,float) or not isinstance(output[key],kind)): return False
        return True
