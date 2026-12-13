# Decisions and backends

## Choose who decides

Use ordinary Python when a rule is deterministic. Use Decider for a judgment
such as whether a report needs clarification. Python owns the mapping from
labels to actions. A decision alone never verifies a goal.

```python
from rangers import Decider, RangerProtocolError, ScriptedBackend

router = Decider("fixture", backend=ScriptedBackend(["review"]),
                 system="Escalate conflicting requirements.")
try:
    result = router.decide("How should we handle this request?",
                           ["repair", "review"],
                           evidence={"instructions": ["retain all rows", "drop empty rows"]})
except RangerProtocolError:
    route = "review"  # Explicit application policy for malformed replies.
else:
    route = result.choice
assert route == "review"
```

Supply at least two unambiguous single-line labels. Whitespace around the
reply is trimmed. Case changes, extra prose and unknown labels fail. No
automatic retry runs. A backend failure should surface to the caller.
Record `result.metrics` and account for `result.cost_usd` separately from
worker spending. Evidence must be JSON serializable. Redact private data.

## Move to a live backend

1. Use `discover_backends()` and check `available`. Unknown adapter fields
   are possible. `require_cost=True` filters adapters that can parse reported
   cost when supplied. It cannot guarantee that the next call has a price.
2. Use an actual configured model ID. Names like JEV, ASTRA and TERRA in
   offline examples are labels. Confirm the provider's ID before dispatch.
3. Decider sets `auto=False`. Codex requests read-only operation. Other
   adapters may still expose tools. A system prompt cannot enforce permissions.
4. Before a worker run, inspect `plan.preflight(worker, goal)`. Compare
   `system_delivery`, `effort_delivery`, `cost_priority`, `warnings` and
   `first_call_blocked_by`. A blocked worker can still pass a green initial gate.
