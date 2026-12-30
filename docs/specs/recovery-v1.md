# Coordinated local stage reconciliation v1

Last updated: 2026-11-21

Use `research_controller.recovery.run(plan, adapters, workspace)` when a
local controller may need to accept a stage outcome after interruption.
It uses the [v1 plan, stages, and outcome fields](local-v1.md) and creates
an exclusive run directory. The additional `coordination.json` record
binds this mode to the plan digest. Existing v1 journals remain readable
through the original interface.

The run directory becomes visible before initialization finishes. The
creating call takes the initial lock, publishes `plan.json`, then publishes
`coordination.json`. Coordinated inspection, reconciliation, and continuation
report a missing coordinated-mode record until `coordination.json` appears.
Once it appears, these operations take the appropriate lock and validate
the record against the plan before using the journal.

## Accept an external observation

```python
from research_controller import recovery

accepted = recovery.reconcile(
    directory, "prepare",
    expected_request_sha256=selected_request_digest,
    outcome=verified_stage_outcome,
    evidence={"uri": "external-observation.json", "sha256": verified_evidence_digest},
)
```

Supply the SHA-256 of the selected stage request's canonical JSON bytes,
including the final newline. The caller verifies that external evidence
belongs to the exact attempt and checks any artifact the outcome claims.
The controller validates the request digest, attempt ID, terminal fields,
and evidence reference. Allowed terminal statuses are completed, failed
and cancelled. Directly recorded terminal outcomes remain authoritative.

### When no outcome was recorded

The method appends two records under one exclusive directory lock. First
it saves `STAGE-reconciliation.json` with the request SHA-256, evidence
reference and outcome. Then it publishes the ordinary `STAGE-outcome.json`
projection. If the process stops between these writes, the stage still has
a missing outcome. An exact retry can finish publication from the saved
evidence. The method syncs the journal directory after linking each record.
On an exact retry it syncs the directory again before publishing a missing
outcome or returning an already visible outcome. A sync failure propagates
to the caller even when a record is visible. A retry with different evidence
or outcome fails before that sync. [Worked retry example](../references/theory.md#recheck-the-directory-after-a-failed-sync)

Both `inspect_run` and coordinated `inspect` replay the retained
reconciliation. The record must match the coordinated plan and exact stage
request. If the ordinary outcome exists, its canonical bytes must match the
outcome in the reconciliation. A disagreement fails inspection. If only the
reconciliation exists, the stage remains `stage_outcome_unrecorded` until an
exact retry publishes the ordinary outcome. The caller retains responsibility
for verifying the external evidence bytes. [Worked replay example](../references/theory.md#check-reconciliation-before-using-a-stage-outcome)

### When the adapter recorded unknown

An observation timeout can leave `STAGE-outcome.json` with status `unknown`.
Later terminal evidence for the same attempt is published in a single
`STAGE-resolution.json` record under the same lock. Its schema is
`research-controller.stage-resolution/v1`. It binds the stage request digest,
the original outcome digest, the external evidence reference and the full
terminal outcome. The original outcome bytes remain available for audit.

Observed units describe cumulative usage for that attempt. If the original
outcome carried a usage observation, the resolution must carry at least that
number of units. The usual per-stage reservation check applies to the
resolved outcome. Replay counts the resolved total once.

A successful read exposes the original record as `initial_outcome` and the
resolved record as `outcome` in the attempt row. Until publication, the
attempt still reads as unknown. An exact retry after publication returns the
current snapshot. A different outcome or evidence reference is a conflict.
Readers must support resolution records to replay a suffix that begins
after a resolved unknown.

The lock serializes cooperating processes using the same retained directory
on a trusted local POSIX filesystem. A live coordinated writer causes
`JournalBusy`. If the writer exits, the lock only establishes that another
coordinated writer can proceed. An already dispatched external job may
still be live or unresolved. The caller must verify that job's evidence
before accepting its outstanding stage.

## Explicit continuation

`reconcile` records evidence and returns the journal. To dispatch the rest
of an admitted run, call `recovery.resume(directory, expected_plan_sha256=...,
adapters=...)` separately. It accepts a completed prefix with observed units
for every prior stage and exact callables for the still-unrequested stages.
It reconstructs inputs from the recorded chain. An outstanding request,
failure, cancellation, or reservation overrun blocks continuation. If a
later adapter is interrupted, its request remains outstanding and requires
its own evidence check.

`recovery.inspect(directory, expected_plan_sha256=..., expected_report_sha256=...)`
gives a consistent
snapshot with the journal, reconciliation records and resolutions. On an
initialized coordinated journal, inspection and continuation compare the
selected plan digest before reading stage entries. The inspection pin is
optional. Continuation requires it. Each accepted record includes
`outcome_published` so a reader can distinguish accepted evidence from
an outcome file visible in the two-step path. An inspection can see that
file after an earlier sync error. An exact reconciliation retry rechecks
directory sync before returning success. A mismatch between either
recovery record and the original journal blocks readback and continuation.
The [regular-file journal rule](local-v1.md#write-ordering-and-inspection)
also applies before dispatch. A present nonregular record fails the read
and keeps the dependent stage unrequested.
`inspect_run` remains available to replay the visible journal prefix
while a coordinated writer is active.

The optional `expected_report_sha256` selects the complete
`research-controller.coordinated-run/v1` snapshot, including the journal,
reconciliation and resolution evidence references, and publication status.
Hash the report with the same canonical JSON encoding as the plan. Retain
the expected digest from a prior observation independently of the journal
being replayed. A different report, including a valid later prefix, raises
`ValueError` while inspection holds its shared lock.

The lock and hashes provide local serialization and integrity bindings.
Evidence authority, external liveness, host failure recovery and multi-host
control belong to their respective owners. A proposal is a local policy result.

The Lab study at `docs/results/2026/11-19/execution-owner-loss.md`
shows both branches. A stopped job without a receipt leaves the original stage
unresolved. A recovered runner receipt and verified output can be reconciled
before the caller explicitly continues the suffix.
