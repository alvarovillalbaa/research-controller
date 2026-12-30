# Bounded research controller specification

Last updated: 2026-12-30

The [local v1 controller](local-v1.md) is a first usable candidate with
supplied stage adapters, independent of Lab and managed services. The
broader capability described here includes later orchestration and policy.

[Codex discovery goals and resumption](discovery-goals.md) · [AI Lab research program](https://github.com/alvarovillalbaa/ai-lab/blob/main/docs/research/training-factory/README.md)

## Public capability

Accept an explicit experiment plan: baseline model/artifact identity, ordered
stages and their input/output references, frozen evaluator/holdout identity,
resource/attempt limits, and promotion criteria. Produce an inspectable run
record linking candidate artifacts, attempts, measurements, failures, and the
final promotion/rejection/rollback proposal.

The local v1 API and journal have their own [versioned contract](local-v1.md).
The [coordinated recovery contract](recovery-v1.md) adds explicit acceptance
of external evidence and continuation from a completed stage prefix.
The [post-training fixture API](pt-v1.md) uses those contracts to preserve
detached runner observations and bind decisions to a frozen recipe.
The [adapter comparison contract](peft-v1.md) pins matched training inputs,
checks a bounded development sequence and verifies reload references offline.
For long-running research, use the [discovery journal](discovery-journal-v1.md)
to retain the operator's observations and cumulative resource usage.
The [development search](search-v1.md) advances the journal through
predeclared local trials with restart and contamination checks.

## Component boundaries

- Generation/curation adapters produce permitted, provenance-bearing training data.
- Attempt/verification adapters retain actual student responses and objective scores before accepted traces become training inputs.
- Training adapters consume explicit model/data/tokenizer artifacts and return candidate artifacts.
- Evaluation adapters return frozen evaluator identity, coverage, metrics, uncertainty, and gate results.
- Execution adapters own actual job submission/cancellation and observed lifecycle.
- The controller sequences these stages and applies the declared model policy.
- Lab owns integrated recipes and comparisons; Open Evals owns its evaluation engine.

No mandatory dependency on a particular trainer, scheduler, service, or Lab is
needed. Artifact references should preserve URI, exact revision/format, and
content hashes rather than copy all payloads into the controller.

## Required failure behavior

Record failed/cancelled attempts and unknown external outcomes. Retry policy
must preserve execution identity and avoid silently dispatching uncertain work
again. Missing holdout coverage, contamination, changed evaluator versions, or
unknown cost coverage cannot silently become passing promotion evidence.
Bound attempts/resources before dispatch, and expose which limits the selected
backend can actually enforce.

The original gates include base capability, target-domain improvement, safety,
instruction following, contamination, data diversity, and cost per improvement.
A policy can propose promotion only from observed evidence under those frozen
gates. A synthetic fixture never establishes real-model progress.

## First implementation and acceptance

- The local plan, request and replay record use declared stage dependencies,
  attempt identities, and hash-bearing artifacts.
- The owner suite covers promotion, rejection, cancellation, unknown outcome,
  evaluator drift, missing coverage, and process interruption.
- The [worked example](../../examples/fixture.py) runs directly from source.
  The Lab workspace recipe at `experiments/local_research_controller/` exercises
  the same API with a subprocess and exact-match verification. Repeat the
  installation check for this revision before distributing a wheel.
- Coordinated local reconciliation retains caller-verified evidence for the
  exact outstanding stage and serializes publication and continuation.
- A richer stage graph, multi-host recovery and explicit rollback need their
  own contracts and tests.

## Existing projects

The existing autoresearch fork can supply a deliberately selected research
workload; it does not become an implicit controller dependency.
The separate private decision-runtime and research-contracts projects have
their own scientific contracts and no redistribution license. Their existence
does not authorize copying them into this MIT repository.
