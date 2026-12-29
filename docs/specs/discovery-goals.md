# Codex research goals and persistent experiment state

[Controller specification](README.md) · [Lab program](https://github.com/alvarovillalbaa/ai-lab/blob/main/docs/research/training-factory/README.md) · [Goal A protocol](https://github.com/alvarovillalbaa/model-architectures/blob/main/docs/specs/decision-model.md) · [Goal B protocol](https://github.com/alvarovillalbaa/model-posttraining/blob/main/docs/specs/method-discovery.md)

**Operating plan.** Use two independent Codex threads, one goal per scientific claim. Requested execution profile for both is **Astra Ultra**. Select and verify the actual Codex profile in the client before starting, then record the displayed name, model identifier and effort when exposed. The [API model card](https://developers.openai.com/api/docs/models/gpt-6.3-astra) identifies `gpt-6.3-astra`, which does not establish a Codex preset called Ultra. Do not silently substitute another profile. A prompt cannot provision a model, resources or access.

[Codex Goals](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex) gives an objective and completion checks. The research record must survive session and budget boundaries. These prompts are launch templates. No autonomous process or experiment has been started by storing them. A discovery remains the open scientific objective across bounded sessions. No success is guaranteed.

## Paste into separate Codex threads

### A · model discovery

```text
/goal Discover and independently replicate a model mechanism that improves unseen structured-decision accuracy, end-to-end p95 and amortized cost per correct decision simultaneously. Use the Astra Ultra profile selected by the operator. Read https://github.com/alvarovillalbaa/research-controller/blob/main/docs/specs/discovery-goals.md and https://github.com/alvarovillalbaa/model-architectures/blob/main/docs/specs/decision-model.md plus its linked workload. Pin revisions and resume the last valid run. Own the literature search, proposal, implementation, controlled trials, falsification and redesign. Start with the strongest legal controls and the 300M minimum. Keep the training method fixed. Never call or learn from proprietary reference services. Continue after rejected ideas within authorized resources. Completion requires an identifiable mechanism beyond the closest prior work, passing frozen joint gates, mechanism ablations, independent replication on fresh families, verified provenance and a reproducibility package. A faster kernel, a proposal, a paper summary, a trade-off or a single favorable run is insufficient. Preserve negative results. If blocked, record the exact constraint and next resumable experiment, leaving the discovery unresolved.
```

### B · post-training method discovery

```text
/goal Discover and independently replicate a post-training rule that improves external reward and held-out reference likelihood, transfers to unseen families and reaches the reference target with fewer labels while resisting inherited and later regressions. Use the Astra Ultra profile selected by the operator. Read https://github.com/alvarovillalbaa/research-controller/blob/main/docs/specs/discovery-goals.md and https://github.com/alvarovillalbaa/model-posttraining/blob/main/docs/specs/method-discovery.md. Pin revisions and resume the last valid run. Keep architecture fixed. Generate and falsify mathematical updates, check equivalence against closest prior work, implement the necessary baselines, run permitted paired trials and iterate after failures. Completion requires all frozen gates, stress tests across histories, ablations, independent replication and a reproducible update with a defensible novelty argument. Never infer universal immunity or success from training curves. Keep the objective open across budget boundaries and record the precise next experiment when blocked.
```

## State machine for either thread

1. **Resume.** Read repository instructions and the latest immutable run index, including negative results. Resolve exact commit, dataset, model, evaluator, resource allocation, remaining attempts and allowed operations. Verify the selected profile before dependent research. A fresh thread must reconstruct the next action without relying on chat memory.
2. **Form a claim.** Search primary literature and implementations again. Record citations and the nearest alternative, one mathematical difference, a discriminating example, predicted direction and cheapest falsifier. Close equivalent ideas as reproductions. Iterate on ideas, never on a disclosed confirmation set.
3. **Preregister.** Freeze labels and data families, matched baselines, metric direction, thresholds, stopping rule, test multiplicity, seed list, compute and label limits. Reserve an independent evaluation owner and data boundary. Candidate-generation code and Codex optimization threads must not read hidden labels, individual sealed results, evaluator credentials or change the gates. Revisions create a new prospective plan.
4. **Build and falsify.** Implement missing baseline or adapter checks in the owning component. Start with algebraic counterexamples, parameter counts, fixtures and no-charge validation. Then use only approved data and resources. Record prediction, observed result and strongest alternative explanation. Advance to larger runs only if low-cost tests survive.
5. **Compare.** Use training and development evidence for search. Keep both unsuccessful and successful trials, non-finite outcomes, missing outputs and total resources. With sufficient allowance, move immediately to the next justified hypothesis after a rejection. A lack of improvement does not complete the goal.
6. **Confirm.** Freeze one finalist per track. An independent evaluator returns aggregate outcomes under the preregistered policy. After a failed confirmation, quarantine the spent holdout. Continue with new families and a preallocated error budget. An independent clean-environment run must recreate the improvement and document uncertainty. If a necessary control is unavailable, narrow or withhold the claim.
7. **Review.** Check provenance, novelty, ablations, mechanism, limitations and reproducibility. Only a supported discovery with independent replication satisfies the goal. Completion proposes review of the evidence. It does not publish an artifact, supersede production, deploy, purchase compute or grant usage rights.

| State | Durable evidence | Next action |
|---|---|---|
| Proposed | Literature delta, hypothesis, a falsifier and resource forecast | Check duplicates, controls and permissions |
| Running | Unique attempt key, parent, budget reservation, heartbeat and checkpoint | Query the same job. Never blindly resubmit an unknown remote outcome |
| Rejected or equivalent | Failed condition or equivalent prior, cost and negative result | Change the mechanism or retire the branch |
| Inconclusive | Missing evidence, uncertainty or contamination | Acquire independent evidence if permitted. Replace contaminated splits |
| Blocked | Concrete unmet dependency, latest safe state and restart instruction | Continue independent work. Resume dependent work when the requirement is met |
| Candidate | Verified matched gains on development and frozen protocol | Independent confirmation and replication |
| Replicated | Clean rerun, independent holdout, supported scope and novelty review | Propose discovery report with limits |

### Run controls

Each authorized execution batch needs explicit ceilings for elapsed time, number of attempts, tokens, GPU-hours, labels and costs. Include failed jobs. Check expected cost before dispatch, checkpoint before exhaustion, and respect the smallest remaining cap. A new allowance can continue the same scientific objective. Session limits cannot be bypassed. Planning grants **zero paid execution**, no private data processing, no automatic weight downloads, no public release and no production writes. Until an executable backend exists, keep the same record manually. Do not invent a successful controller run.

Record each attempt using [the evidence template](../../reports/templates/discovery-attempt.md). Keep full artifacts in an approved store outside Git, retaining immutable references, checksums and safe summaries. A controller implementation must demonstrate deterministic restart, duplicate submission protection, retention of failures, a rejected contaminated evaluation, cancellation and clean resumption before managing paid work.
