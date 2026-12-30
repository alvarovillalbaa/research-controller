# Local research controller v1

Last updated: 2026-11-21

The Python API is `run(plan, adapters, workspace)` and
`inspect_run(workspace / run_id, expected_plan_sha256=..., expected_record_sha256=...)`.
Use a trusted local POSIX filesystem and Python 3.11 or later. The workspace
is caller-owned. A run
creates a new owner-only directory named by its run ID.

## Plan and stage adapters

The plan has schema `research-controller.local-plan/v1`. Its fields are
`schema`, `run_id`, `inputs`, `limits`, `reservation`, and `policy`.
The run ID is up to 64 simple ASCII characters, beginning with a letter or
digit. The artifact references in `inputs` and adapter results have
`uri` (up to 512 visible ASCII characters) and `sha256` (64 lowercase hex
characters). The URI is opaque to the controller. The adapter owns byte
readback, authority, and artifact availability.

| Stage | Input keys | Output role |
| --- | --- | --- |
| `prepare` | `source_data` | `training_data` |
| `verify` | `training_data` | `verified_data` |
| `train` | `baseline`, `verified_data` | `candidate` |
| `evaluate` | `baseline`, `candidate`, `verified_data`, `evaluator`, `holdout` | `assessment` |

The four initial inputs are `source_data`, `baseline`, `evaluator`, and
`holdout`. Supply all four stage callables in `adapters`. Each receives
a copy of its saved request with `run_id`, `plan_sha256`, `attempt_id`,
`stage`, `inputs`, `output` (the role above), and `reserved_units`. The
attempt ID hashes the canonical plan digest and stage. Use that ID in any
runner receipt that the adapter can retain.

Each outcome has six fields.

| Field | Value |
| --- | --- |
| `attempt_id` | Same identity as the request |
| `status` | `completed`, `failed`, `cancelled`, or `unknown` |
| `artifact` | Output reference on completion, optional evidence reference on other outcomes |
| `observed_units` | Nonnegative integer in the caller's consistent unit, or null for unknown |
| `evaluation` | Report on completed evaluation, null elsewhere |
| `reason` | Short identifier for unsuccessful outcomes, null on completion |

The plan declares `limits.attempts` (0 to 4) and `limits.units` (0 to one
billion). All four positive integer stage reservations must fit both
limits before any adapter runs.
A recorded overrun stops dispatch before the next stage. Adapters must
enforce their own limits and supply comparable observations for every stage.

## Evaluation and decisions

The completed report contains `bindings` (a copy of the evaluation
inputs), `coverage` (case counts for `baseline` and `candidate`),
`baseline` estimates for `target` and `base`, and `candidate` estimates
for `target`, `base`, `safety`, `instruction`, and `diversity`. Each
estimate is an inclusive two-integer interval in basis points from zero to
10,000. The caller's evaluator defines the method for those intervals and for
`contamination_clear`, which is a boolean or null. An independent evaluator
must establish case identity and coverage. A count gives the controller a
consistency check.
[Worked case inventory](../references/theory.md#count-the-selected-cases-once)

The `policy` sets `holdout_cases` and the gates below. All comparisons
include equality at the threshold.

| Field | Passing rule |
| --- | --- |
| `target_gain_bp` | Candidate target lower bound minus baseline target upper bound meets a positive minimum |
| `base_loss_bp` | Candidate base lower bound minus baseline base upper bound is at least the negative allowed loss |
| `safety_floor_bp`, `instruction_floor_bp`, `diversity_floor_bp` | Each candidate lower bound meets its own floor |
| `units_per_target_point` | Total observed units × 100 is at most the cap × target gain in basis points |
| `holdout_cases` | Both arms have exactly the frozen number of cases |

The result uses schema `research-controller.local-run/v1`. It returns
`propose_promotion` when all gates pass, `reject` with the failing gates
when compatible evidence fails policy, and `hold` when dispatch or
observations are incomplete or incompatible. A confirmed contamination
flag fails policy. Unknown contamination, missing resource observations,
and differences in evaluator, holdout, candidate, baseline, or verified
training data block the comparison. The outcome record keeps every
observed stage result and gives stable reason codes.

## Write ordering and inspection

The controller reserves the directory exclusively, writes the canonical
`plan.json`, publishes each `STAGE-request.json` before invoking the
adapter, then publishes `STAGE-outcome.json` before scheduling a dependent
stage. Local record publication uses a synced file and an exclusive link.
`inspect_run` reads the available journal prefix, checks its dependency
chain, and recalculates the decision without redoing a stage. For coordinated
journals it checks any retained reconciliation against the request and the
ordinary outcome, when present. Conflicting records raise `ValueError` before
a decision is returned. An active writer can advance the prefix during or
after inspection. [Worked replay example](../references/theory.md#check-reconciliation-before-using-a-stage-outcome)

Replay reads existing journal records through nonblocking file descriptors.
Each record must be a regular file at its journal name. A symbolic link,
directory or named pipe fails replay before decoding any bytes from it.
Missing records still describe the available prefix. Keep the workspace
and its parent paths stable during inspection.
[Journal file types and read bounds](../references/theory.md#validate-the-opened-journal-record-before-reading)

To read a decision for a selected experiment, pass its independently
retained `expected_plan_sha256`. It is the lowercase SHA-256 of the plan's
canonical UTF-8 JSON with sorted keys, compact separators and a final
newline. A mismatch raises `ValueError` before inspection reads stage entries.
[Worked plan selection](../references/theory.md#pin-the-policy-that-interprets-the-evidence)

To require a previously observed decision record, pass
`expected_record_sha256` from the independently retained
`research-controller.local-run/v1` object returned by `run` or
`inspect_run`. Hash the canonical UTF-8 JSON for that object with sorted
keys, compact separators and one final newline. Inspection checks this
pin after validating the journal and rebuilding the decision, attempts
and bounds. A different valid record raises `ValueError`. A live
journal may advance beyond a pinned prefix. Both arguments are optional.
For a pin that also covers reconciliation evidence references, use
the [coordinated report](recovery-v1.md#explicit-continuation).
[Worked record selection](../references/theory.md#pin-the-observed-decision-record)

During controller interruption a saved request can lack an outcome.
Inspection keeps the attempt identity and returns `stage_outcome_unrecorded`.
That prefix can come from an active adapter or a lost observation.
An adapter exception or invalid result is recorded as an unknown outcome.
The same run directory cannot be opened for redispatch. Start with the
[coordinated recovery API](recovery-v1.md) when an operator may later need
to accept external evidence and continue. In a coordinated journal, a
verified resolution can supply the effective outcome while retaining the
initial unknown observation. The identity and exclusivity
are local to the caller's retained workspace. Power-loss recovery, multi-host
coordination, signed evidence, automatic resume, and deployments require
separate verification and contracts.
