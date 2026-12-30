# research-controller

<!-- project-family:start -->
> **Project family:** [AI Research Lab](https://github.com/alvarovillalbaa#ai-research-lab) · **Area:** Research orchestration
<!-- project-family:end -->

Last updated: 2026-12-30

A reusable controller for bounded candidate-model research. It prepares and
verifies data, requests candidate training, reads a frozen comparison, and
decides whether the evidence supports a promotion proposal.

The local v1 candidate runs four caller-supplied adapters on Python 3.11+ and
POSIX. It checks the full reservation before dispatch, journals each attempt
around the adapter call, and derives a proposal, rejection, or hold from the
recorded observations. Read [the local API and journal contract](docs/specs/local-v1.md)
and [the package test guide](tests/README.md).

The [coordinated recovery API](docs/specs/recovery-v1.md) accepts evidence for
an interrupted stage, including one with a recorded unknown outcome. The
caller can then explicitly continue the remaining stages.

The [post-training rehearsal](docs/specs/pt-v1.md) freezes a recipe, checks
source admission and runs a CPU fixture through the same journal. It can stop
at a stage boundary, resume from a verified receipt and compare a candidate
against its development baseline. The fixtures use authored observations.

The [adapter comparison contract](docs/specs/peft-v1.md) pairs LoRA and
four-bit QLoRA plans, checks development stopping conditions and compares
supplied reload and rollback references. All provider plans stay offline.

The [offline discovery journal](docs/specs/discovery-journal-v1.md) tracks
separate A and B records, reservations, observed outcomes and the next
operator action. Its CLI never contacts a provider or dispatches a job.

The [local development search](docs/specs/search-v1.md) runs approved
trials through a supplied CPU callback, records observations and stops
for an eligible candidate, failure, cancellation or resource limit.

[Codex discovery goals and resumption](docs/specs/discovery-goals.md) · [AI Lab research program](https://github.com/alvarovillalbaa/ai-lab/blob/main/docs/research/training-factory/README.md)

[2027 plan for bounded runs, recovery and independent review](docs/roadmap/2027.md)

## Independent use

The consumer supplies the adapters, plan, artifact references, and evaluation
policy. The controller has zero Python runtime dependencies. Run the authored
example and behavioral suite from this checkout:

```sh
PYTHONPATH=src python3 -B examples/fixture.py
PYTHONPATH=src python3 -B -m unittest discover -s tests
```

[Component specification](docs/specs/README.md) defines the input/output seam,
ownership, failure cases, and first useful acceptance case.
[Original requirement provenance](docs/provenance/provenance.json) records the
bounded self-improvement design from Lab.

[Selection, evidence, and acceptance](docs/references/theory.md) works through
conservative score bounds, holdout reuse, reservations, and unknown outcomes.

## Ownership

The controller owns run/candidate identity, dependency sequencing, explicit
limits, attempt state, and model promotion policy. It consumes evaluator results;
[open-evals](https://github.com/alvarovillalbaa/open-evals) owns evaluation and
system-prompt improvement. Model-data, model-tokenizers, model-distillation,
model-pretraining, and model-posttraining own their respective transformations.
Compute economics, planning, and execution remain replaceable external layers.

The controller's promotion decision does not deploy an endpoint or publish
weights. Publication and production rollout remain explicit external actions.

MIT applies to this repository's authored material. No private evaluation-lab,
decision-runtime, or research-contracts code is redistributed here.

[References](REFERENCES.md) · [Sources](SOURCES.md) · [Evidence limits](GAPS.md)
