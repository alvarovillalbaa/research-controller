# Offline discovery journal

The [track protocol](discovery-goals.md)
and [attempt template](../../reports/discovery-attempt.md)
define what the operator must retain. Use one run directory and thread per
track and allowance. The journal stores identifiers, limits and SHA-256 pins.
Keep the referenced records in approved storage. Never include credentials,
private examples or hidden answers in CLI input.

## CLI

Run on a trusted local POSIX filesystem with Python 3.11+. From the checkout
set `PYTHONPATH=src` or use an environment containing this source version.
The [test fixture](../../tests/test_discovery.py) provides complete JSON
objects using invented values.

```sh
export PYTHONPATH=src
python3 -B -m research_controller.discovery validate policy.json
python3 -B -m research_controller.discovery init policy.json --workspace runs
python3 -B -m research_controller.discovery record proposal.json --run-id "$RUN" --head "$HEAD" --workspace runs --check
python3 -B -m research_controller.discovery record proposal.json --run-id "$RUN" --head "$HEAD" --workspace runs
python3 -B -m research_controller.discovery resume --run-id "$RUN" --head "$NEW_HEAD" --workspace runs
```

`validate` and `record --check` leave the filesystem unchanged. Set `RUN` to
the policy's run ID. Initialization returns the policy digest as the first
`head`. Supply the last independently retained head on every write. Use
the returned head for the next command. A stale writer fails. After an
uncertain write, inspect the existing journal before taking another action.

`resume` performs a read-only replay. Its output includes the policy,
each attempt's latest observation, checkpoint and evidence pins, remaining
allowances, any overrun, the active attempt and a pinned `resume_command`.
All earlier observations remain in the numbered files. A read without
`--head` can discover the current tip but cannot detect a missing suffix.
Use an independent pin for verified readback.

## Input records

Use compact identifiers as defined by the [local API](local-v1.md). Every
digest is 64 lowercase hexadecimal characters. All resource fields are
nonnegative integers in the named units.

| Policy field | Meaning |
| --- | --- |
| `schema`, `track`, `run_id`, `thread_id` | `research-controller.discovery-policy/v1`, A or B and the two identifiers |
| `requested_profile`, `evaluator_owner` | Requested display name and independent reviewer ID |
| `actions`, `seeds` | Nonempty, unique action IDs and unsigned 32-bit seeds |
| `limits` | `attempts`, `seconds`, `tokens`, `gpu_seconds`, `labels`, `cost_microusd` |
| `controls` | Immutable digests for `baseline`, `fixed`, `hardware`, `environment`, `data_rights`, `families`, `evaluator`, `metrics`, `uncertainty`, `stopping` |

Bind exact code and dependency revisions, model and tokenizer identities,
the fixed training recipe for A or architecture for B, split assignments,
contamination checks, thresholds, multiplicity and action authorization
in these records. A changed policy requires a new run. An allowance in a
file cannot grant permission.

Every event supplies the original `policy_sha256`, `attempt_id`, `state`,
timezone-aware ISO timestamp `at`, `operator`, actual `profile`, `model` and
`effort`. Use JSON null for unknown profile details. Verify the selected
profile in the client before any dependent work. Once supplied, these
identities remain fixed on that attempt.

* **Proposed.** Set `state` to `proposed`. Supply `parent_id` or null,
  `idempotency_key`, `action`, `phase`, `cohort_sha256`, `proposal_sha256`
  and `reservation`. Use all limit fields except `attempts` in the reservation.
  The proposal pin covers the dated hypothesis, prior references, difference,
  changed variable, expected direction, falsifier and resource forecast.
* **Observed.** Supply `job_id`, `checkpoint_sha256`, `evidence_sha256`,
  `usage`, `reason` and `next_action`. The latter two are short identifiers.
  A job or checkpoint can be unknown. Pin the full observed record including
  job reconciliation, resource receipts, energy, missing data, per-group
  bounds, first failed gate, counterexample, ablations, alternative
  explanations, claim limits and replication evidence where applicable.

## State and limits

Only one proposal can remain open in a run. Repeated `running` observations
record progress on the same job. `unknown` and `blocked` keep the attempt
and its reservation open. Query the original job through its authorized
owner when its status is uncertain. An unknown job may later gain its first
ID. A different ID cannot replace it.

Use cumulative `usage` with the same keys as `reservation`. Until usage
is first available, an open observation may supply null. Later observations
cannot discard or reduce counts. Terminal states require settled usage.
Failed or cancelled jobs still consume their observed resources and one
attempt. An overrun remains visible and blocks new proposals in that run.
For example, reserving 10 of 30 seconds leaves 20 available. An unresolved
job observed at 3 seconds still leaves 20. A terminal rejection at 4 seconds
returns the unused 6 and leaves 26.

Terminal states are `failed`, `cancelled`, `rejected`, `equivalent`,
`inconclusive`, `candidate` and `replicated`. A `confirmation` needs a
`development` candidate and the independent evaluator. A `replication`
needs a confirmation candidate and another operator. Both require fresh
cohort pins. A spent holdout stays excluded from later development.
These checks use declared identities. The caller must verify actual
independence, artifact contents, novelty and scientific validity.

The CLI never dispatches, monitors or cancels external work. It checks
reservations and caller observations within one local journal. It cannot
enforce remote limits, deduplicate across workspaces or certify a discovery.

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -p test_discovery.py -v
```
