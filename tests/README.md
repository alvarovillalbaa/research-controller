# Research controller behavioral checks

Last updated: 2026-11-21

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
PYTHONPATH=src python3 -B examples/fixture.py
```

The suite tests chained input hashes and immutable request snapshots,
exact policy boundaries, pre-dispatch resource admission, overrun,
incomparable or missing evidence, and the distinction between known
failures, cancellations, and unknown outcomes. A synchronized live
inspection checks concurrent duplicate dispatch. A fresh process exits
inside training after upstream stages finish. A reader checks the
same saved attempt and verifies that the retained directory prevents a
second dispatch.

The plan-pin tests verify the correct journal and reject a different
plan before reading stage entries. Coordinated inspection and resume both
exercise that ordering. The Lab comparison uses identical trained weights
and assessment bytes under two different retention policies.
Lab replay record · `docs/results/2026/11-20/controller-plan-pin.md`

The record-pin tests alter a valid evaluation under the same plan and check
that selected replay rejects it. Coordinated inspection also catches a changed
reconciliation evidence reference when the effective outcome and decision
agree. A pinned earlier prefix fails after the journal legitimately advances.
[Record selection theory](../docs/references/theory.md#pin-the-observed-decision-record)

The coordinated tests exercise competing writers, real process loss, retry
between evidence and outcome publication, rejected pins and evidence
conflicts, and suffix-only continuation. The sync fault tests cover the
visible evidence and outcome names separately, including repeated failures
on an identical retry. They also verify that a failed,
cancelled, over-budget or unmeasured stage prevents further dispatch.
The startup test checks that recovery operations leave the first lock to the
creator both before `plan.json` exists and before `coordination.json` appears.

Both readers reject a retained reconciliation that disagrees with the
ordinary outcome. The non-locking tests also interrupt publication, corrupt
the saved request digest, and publish while a reader is sampling the journal.
The Lab fixture starts with a detached runner receipt and checks that
restoring the original evidence restores the exact four-unit proposal.
Lab readback checks · `docs/results/2026/11-20/reconciliation-readback-consistency.md`

Readback rejects a directory and a final symbolic link even when the
link points to the exact accepted outcome bytes. The Lab continuation
test supplies a named pipe in a copy of a real reconciled journal and
checks that both readers and resume return promptly. Restoring the
outcome as a regular file recovers the original decision.
Lab file checks · `docs/results/2026/11-25/controller-regular-journal-records.md`

The late-resolution tests retain the exact original unknown outcome, check
publication before and after the exclusive link, and verify readback during a
competing write. They cover idempotent retry, cumulative usage, multiple
resolved stages, conflicts, and late evaluation through the existing gates.

The example is independent of Lab and uses authored adapter observations.
In the Lab workspace the recipe at `experiments/local_research_controller/README.md`
verifies the controller against actual runner and verification outputs.
