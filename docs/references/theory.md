# Bounded search and promotion evidence

Last updated: 2026-11-21

The [local controller](../specs/local-v1.md) journals a fixed four-stage
dependency graph. The worked example uses authored observations to show
how its policy handles uncertain measurements.

## A research loop is a dependency graph

A candidate depends on its baseline weights, training inputs, transformation,
and observed outputs. An evaluation additionally depends on an evaluator/version,
holdout identity, measurement coverage, and metric policy. Controller sequencing
must preserve those edges, so an accepted result cannot silently be attached to
a different candidate, changed holdout, or new evaluator.

Stages supplied through adapters may be reused without adopting this ecosystem's
particular trainer or service. The controller owns identities, sequencing,
limits, and policy over evidence; external components own the transformations
and evaluation definitions. Lab owns the integrated research question/protocol.

## Improvement is a comparison under a fixed protocol

For a higher-is-better metric, a simple comparison is
`delta = candidate_metric - baseline_metric`. The subtraction is meaningful only
when the two metrics refer to compatible evaluation inputs, units, versions,
and observation coverage. Report uncertainty and the underlying observations.
A positive point estimate leaves room for incompatible or overlapping score
ranges.

If the evaluator supplies a baseline interval [39%, 40%] and a candidate
interval [49%, 50%], the smallest gain consistent with both intervals is
49% − 40% = 9 percentage points, or 900 basis points. This meets a
900-basis-point minimum exactly. If the candidate lower bound falls to
48.99%, the same policy rejects even when the candidate upper bound stays
at 50%. The controller assumes the declared intervals and their joint
interpretation are appropriate for the question. Subtracting endpoints
does not assign a sampling confidence level.

In the example, the base scores both range from 90% to 91%, so the
conservative base change is −1 percentage point. The allowed loss is
exactly 1 point. Four stages reserve and observe two work units each,
so the cost is 8 / 9 work units per point of conservative target gain. The
implementation checks the cap by cross multiplication. For a cap of two
units per point, it checks 8 × 100 ≤ 2 × 900.
[Runnable worked example](../../examples/fixture.py)

Choosing the best of many candidates also changes the statistical problem.
For illustration, if 20 independent null tests each falsely pass with probability
0.05, the chance that at least one passes is `1 - (1 - 0.05)^20`, about 0.642:

```python
false_pass = 1 - (1 - 0.05) ** 20
assert 0.641 < false_pass < 0.642
```

This is an authored independence example, not a bound for an adaptive loop using
the same holdout repeatedly. Candidate changes chosen after seeing holdout scores
can overfit that holdout. Dwork et al. discuss that issue in
[Generalization in Adaptive Data Analysis and Holdout Reuse](https://arxiv.org/abs/1506.02629).
Freeze the declared evaluator/holdout policy and record every attempted candidate,
including failures; a simple attempt cap alone does not repair statistical bias.

## Target gain and base retention can disagree

Suppose the same baseline and candidate are scored on two target prompts
and two base prompts. The baseline gets both base prompts right and both
target prompts wrong. The candidate reverses those results. The pooled
pass rate across the four prompts stays at 50%, while the target gain is
100 percentage points and the base change is −100 percentage points.
A zero-loss retention gate rejects this candidate even at the maximum
target gain. Raising the allowed base loss to 100 points reaches the
retention threshold exactly. Such a policy change can alter the decision
with identical weights, answers, and case scores.

Those exact finite-set rates describe the four selected prompts. Even when
represented by identical lower and upper bounds, they provide no sampling
interval for unseen prompts. A real retention study needs representative
held-out cases and explicit treatment of variation across related cases.

### Count the selected cases once

Suppose the baseline answers `B` and the candidate answers `A` on two
target prompts. When the first expects `A` and the second expects `B`,
each model passes one of two and the gain is zero. Copying the first row
over the second leaves the count at two. It changes the apparent score
to zero of two for the baseline and two of two for the candidate, a gain
of 10,000 basis points. The copied case now carries both votes.

The controller checks that each arm reports the declared case count.
The evaluator identifies the cases that supplied that count. In Lab's
deterministic one-token comparison, it checks case IDs, exact prompts and
the required groups before scoring. A repeated experiment with multiple
observations per case would need an explicit rule for combining those
observations into a case score.
Lab holdout regressions · `docs/results/2026/11-21/controller-holdout-coverage.md`

### Rebuild an interval from case verdicts

For an exact finite panel with `p` passes out of `n` cases, the evaluator
can enclose the rate in integer basis points with
`[floor(10,000 × p / n), ceil(10,000 × p / n)]`. If a baseline passes
one of three cases, its interval is `[3333, 3334]`. A candidate that
passes two has interval `[6666, 6667]`. The controller's conservative
gain is `6666 − 3334 = 3332` basis points. These intervals express the
precision of the integer representation for this finite panel.

A consumer with the same frozen case groups and verified verdicts can
rebuild both intervals and their conservative difference. It can also
add the observed stage units before accepting the recorded decision
bounds. The independently selected controller record still identifies
the policy and decision.
Lab arithmetic replay · `docs/results/2026/11-25/sliced-controller-aggregates.md`

The controller replays the recorded decision from the local journal. An
adapter or downstream reader still verifies the actual artifact bytes. For
example, a model can have the expected format and valid weights while its
optimizer checkpoint names a different training layout. A comparison
can stop before proposing promotion by rebuilding the layout from verified
rows and checking the digest in that checkpoint.
Lab model comparison · `docs/results/2026/11-20/controller-model-comparison.md`

### Pin the policy that interprets the evidence

The model digest identifies the weights and the assessment digest
identifies the observations. The plan digest also binds the policy
that turns those observations into a decision. In the example above,
the run ID, candidate and assessment can all match while the allowed
base loss changes from 0 to 10,000 basis points.

Retain the approved plan digest with the experiment selection and
supply it to inspection. Recomputing the expected digest from the
journal being inspected would accept the policy already found there.
The worked example hashes its authored plan before dispatch, then
checks the resulting journal against that digest.
[Runnable controller example](../../examples/fixture.py) · Lab record at `docs/results/2026/11-20/controller-plan-pin.md`

### Pin the observed decision record

A plan specifies the question and policy before any adapter runs. A receipt
captures what the adapters reported, including measured usage and the result
of applying the policy. The same plan can yield different records because
the observations occur later.

In the fixture, the evaluator reports a candidate lower bound of 4,900 basis
points. With the baseline upper bound at 4,000, the 900-basis-point difference
passes. A saved evaluation claiming 4,899 instead passes the journal's
structure checks and yields an 899-basis-point gain and a rejection. The plan and
assessment artifact reference can still match. The digest of the original
replayed record includes the observation that changed, so a reader requiring
that digest detects the difference.

The coordinated report extends this idea to provenance. Two reports can
agree on the decision and observed units while naming different external
receipts for recovery. Pin the full report to select that evidence reference.
Artifact readers still verify the referenced bytes against their own digests.
[Local inspection](../specs/local-v1.md#write-ordering-and-inspection) · [Coordinated inspection](../specs/recovery-v1.md#explicit-continuation)

## Bound dispatch and preserve unknown outcomes

An attempt limit bounds requested work when dispatch and attempt identity are
coordinated. The controller records the request before dispatch and uses an
exclusive directory per run. Resource enforcement belongs to the adapter. A
saved train request with a missing outcome could correspond to a running job,
a job that never started, or a finished job whose outcome was lost. Replaying
the journal holds the proposal and preserves the request ID for reconciliation.

An external runner can later verify the outcome of that exact attempt.
For example, the journal records the prepare attempt ID before handing it
to a local runner as the job ID. If the controller exits before its adapter
returns, a later reader can tie the runner's receipt back to the saved ID
and verify any expected artifact. The coordinated controller can then
accept those findings and preserve their evidence reference.

Suppose the prepare adapter exits successfully after squaring 7. Acceptance
first records the verified evidence for the request that produced 49. If
the process stops after that write, it leaves evidence with the stage outcome
still absent. A second caller submitting the same evidence can publish the
outcome. A new evidence hash would conflict with the first record. A
separate continuation call starts verification, which checks whether the
bytes still match the accepted artifact hash.
[Coordinated recovery contract](../specs/recovery-v1.md)

## Recheck the directory after a failed sync

The controller syncs the record's contents before linking its filename.
The link makes the name visible to other processes. A directory sync is
the next step. If that sync reports an error, a reader may already see the
new name. The next writer needs to handle those two facts separately.

In the square-of-seven example, the first attempt can leave
`prepare-reconciliation.json` visible after its sync fails. The same
receipt and outcome can be submitted again. That retry syncs the existing
evidence name before linking `prepare-outcome.json`. If the outcome's
sync also fails after its link, the next identical retry syncs both names
before returning the snapshot. The worker still has one invocation.
An explicit continuation uses the retained output and begins with
verification.
Lab fault injection and replay · `docs/results/2026/11-20/reconciliation-sync-retry.md`

## Check reconciliation before using a stage outcome

A reconciliation has two roles. The evidence record binds an external
observation to an exact stage request. The ordinary outcome lets the next
stage consume the result. When both records survive, replay must check that
they describe the same outcome before summing usage or following dependencies.

In the detached square-of-seven fixture, prepare contributes one observed
unit and the three downstream stages contribute one each. The proposal reports
four. Change only the accepted record to say that prepare used zero units and
the ordinary outcome still says one. Both values pass the field-level checks.
Their disagreement makes the journal unable to establish its four-unit result,
so both readers reject it. Restoring the exact accepted record restores the
original proposal.

The writer publishes the request, then reconciliation, then ordinary outcome.
The plain reader samples those slots in reverse order. Seeing the ordinary
outcome of a reconciled stage means the evidence was already linked. A reader
can see the evidence while the outcome slot it sampled earlier was empty. The
returned prefix still holds at `stage_outcome_unrecorded`. A later inspection
can observe the published outcome. The coordinated reader takes a shared lock
and uses the same checks. Replay checks retained journal records. The caller
verifies the external evidence bytes and keeps the journal complete.
Lab integration checks · `docs/results/2026/11-20/reconciliation-readback-consistency.md`

### Validate the opened journal record before reading

A byte limit controls how much a reader takes from a file. A named pipe
can stop the reader earlier, at `open`, while it waits for another process.
A journal reader opens the final path without waiting for a pipe writer,
then checks that the descriptor refers to a regular file. It reads and
validates JSON only after that check. The type check applies to the opened
object, so replacing a path between a separate type check and `open`
cannot change the type of a verified descriptor.

For example, prepare can have an accepted runner receipt and a published
outcome. If the outcome name later holds a named pipe, the controller
cannot replay the observed terminal result. Both readers report the
invalid record, and resume leaves verify unrequested. Restoring the
original outcome bytes as a regular file reestablishes the prefix.
Lab continuation regression · `docs/results/2026/11-25/controller-regular-journal-records.md`

## A directory can appear before its journal is usable

Imagine a creator makes a run directory at time 1, acquires its exclusive
lock at time 2, and publishes the plan and coordination record at time 3.
An observer arriving between 1 and 2 used to be able to take a shared
lock. Even an observer that later fails to read the plan can make the
creator's nonblocking lock attempt fail, leaving the directory empty.

The directory name reserves the run ID. The coordination record tells
other operations when they can attempt to lock it. Between 2 and 3, the
creator can already have written the plan while the coordinated journal
still has no published coordination record. After publication, readers
and writers take their usual locks and verify the coordination record's
plan digest. This uses the same distinction as writing an outcome after
a request. Each publication makes a different fact available to readers.
[Coordinated recovery contract](../specs/recovery-v1.md)

## A late receipt can resolve an unknown

A wait timeout ends the observer's wait. The job can finish independently.
The first observation is still accurate at the time it was recorded. A
resolution is a later observation bound to the same request and the original
outcome. Treat the evidence history as append-only and recompute the effective
stage result from that history.

Suppose an adapter records unknown after observing one unit of usage. The
stage reservation is two units. A later verified receipt reports a total of
two units and a complete output. The effective stage contribution is two
units. Adding the earlier unit would double count part of the same attempt.
A reported total below one would discard observed usage. A total of three
can be preserved as evidence and blocks continuation under the original
reservation.

In the Lab example at `experiments/late_stage_receipt/README.md`,
the controller exits cleanly after recording a timeout. The runner continues.
Reading the exit and checking the expected artifact yields three distinct
conclusions for a verified, missing, or changed output.

Promotion consumes observed results under the declared gates. Missing coverage,
contamination, changed evaluator identity, or unknown cost cannot silently become
passing evidence. A promotion proposal is separate from publishing weights,
deploying an endpoint, or claiming general scientific progress.

## Acceptance for the first authored local workflow

The [owner suite](../../tests/README.md) exercises these cases with supplied
local adapters. Lab also runs a fixture worker in a separate process and uses
Verification Runtime for actual comparison rows.

| Case | Observable proof required |
| --- | --- |
| Baseline and candidate workflow | Exact stage dependencies, input/output identities and adapter outcomes |
| Accepted or rejected candidate | Declared gates applied to the identified observations; decision rationale retained |
| Failed or cancelled attempt | Failure stays in the run record and does not disappear from attempt accounting |
| Unknown external outcome | Identity and uncertainty retained; no silent duplicate dispatch or promotion |
| Evaluator/version drift or missing holdout coverage | No passing promotion proposal from incompatible or absent evidence |
| Attempt/resource limit | Check before dispatch; record enforcement and observation limits honestly |
| Replay of stored observations | Same identified inputs/policy yield the same proposal without rerunning external jobs |

Fixture outcomes establish control-flow behavior on the tested cases. Claims
about model improvement need their own frozen study inputs, observed model
outcomes, appropriate uncertainty, and review.
