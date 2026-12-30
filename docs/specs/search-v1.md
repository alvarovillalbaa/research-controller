# Resumable development search

Last updated: 2026-12-26

Use a trusted local POSIX workspace and a [discovery policy](discovery-journal-v1.md).
The [executable fixture](../../tests/test_search.py) includes the complete
policy, plan, callback and interruption cases.

```python
from research_controller import search

policy["controls"]["stopping"] = search.plan_digest(plan)
head = search.initialize(workspace, policy, plan)
result = search.run(workspace / policy["run_id"], plan, expected_head=head,
                    evaluate=local_trial, stop_after=1)
head = result["journal"]["head"]
```

Review the plan and pin before initialization. Supply a new run ID. The
plan schema is `research-controller.search/v1`. Freeze the operator, model,
effort, profile, development cohort digest and 1–128 distinct trials. Each
trial binds one allowed action, seed, parameter object and reservation.
Reserve positive elapsed seconds and zero GPU and paid use. Store the
returned head independently and pass it to the next call. Omit
`stop_after` for automatic continuation. The nested journal's
`dispatched` field describes journal replay. The outer `invoked` count
records actual local calls in this invocation.

The supplied `evaluate(trial, attempt_id)` runs under the journal lease.
It owns experimental work, scoring and durable evidence. Return `state`,
boolean `uncontaminated` and `complete`, `evidence_sha256`, nullable
`checkpoint_sha256`, and integer `tokens` and `labels`. The controller
measures whole seconds rounded up. Callbacks must enforce their own
execution deadlines and avoid side effects outside the approved scope.
This in-process interface supplies no sandbox or spending enforcement.

Rejected, equivalent and inconclusive results advance to the next trial.
Contamination forces rejection and incomplete evidence prevents candidacy.
A candidate stops for independent review. Failed or cancelled trials stop
until the owner explicitly resumes. Overruns prevent further dispatch.
An interruption or ambiguous callback leaves its reservation outstanding.
Inspect the original attempt, obtain trustworthy evidence and reconcile
through the journal before continuing. Never start a duplicate trial to
resolve missing evidence. Confirmation, replication and promotion require
separate decisions.
