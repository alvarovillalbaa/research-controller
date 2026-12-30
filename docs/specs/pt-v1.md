# Rehearse a post-training run

Use Python 3.11+ on a trusted local POSIX filesystem. The API has no package
dependencies. It exercises orchestration, admission and recovery with authored
observations and zero provider calls. No weights, labels or GPU time are used.

## Worked example

Run from the checkout with `PYTHONPATH=src python3 -B`.

```python
from tempfile import TemporaryDirectory
from research_controller import pt

recipe = {
    "schema": "research-controller.pt-recipe/v1",
    "run_id": "trial", "baseline": "reference", "tokenizer": "fixture-v1",
    "source": {
        "id": "set-v1", "approved": True, "train": ["red", "green"],
        "development": ["blue"], "final": ["yellow"],
    },
    "backend": "fixture", "method": "sft", "adapter": "lora",
    "samples": 5, "seed": 42, "max_usd": 0, "assessment": "missing",
}
frozen = pt.plan(recipe)
pin = frozen["plan_sha256"]
with TemporaryDirectory() as workspace:
    first = pt.run(frozen, workspace, until="train", expected_plan_sha256=pin)
    assert first["completed"] == ["prepare", "verify", "train"]
    result = pt.resume("trial", workspace, expected_plan_sha256=pin)
    assert result["decision"] == "hold"
    assert result["stage_reasons"] == ["missing_metrics"]
    assert result["incumbent"] == "reference"
    assert pt.compare("reference", "trial", "development", workspace) == result
```

In a persistent workspace, retain the plan digest independently. Supply
`expected_plan_sha256` to any execution or comparison call to check that
selection. A pin identifies a plan. It cannot grant data rights or spend.

## Frozen inputs and bounds

`plan` accepts a recipe object with the exact fields above. The only permitted
keyword overrides are `run_id`, `backend`, `method`, `adapter`, `samples`, `seed`
and `max_usd`. A value of `None` preserves the recipe field. IDs follow the
[local plan](local-v1.md) syntax. Samples range from 1 to 1,000,000, seed is
an unsigned 32-bit integer and the ceiling is an integer from 0 to 1 billion
USD. Only SFT with LoRA is accepted. Tinker and TRL can be named in a proposal.
Both return `executable=false` and fail before a workspace is created.

The fixture admits exactly four stages and reserves one unit per stage. A
unit represents one authored observation. `samples` does not generate any
rows. The plan binds the complete recipe and controller source digests into
the evaluator reference, so changing the seed, policy or code invalidates
replay. Retain the selected source version alongside long-lived evidence.

For the in-memory fixture, approval must be the boolean true. Every split
needs at least one family and each family identifier may appear only once.
The split names are visible synthetic metadata. Only the training reference
reaches preparation. Evaluation gets the development reference and no stage
receives a final set. Protect real evaluation data separately. Fixture
metadata checks cannot establish access isolation or discover related
families recorded under different names.

Alternatively, a caller can verify a release with Data Feedback's
`verify_receipt(directory, expected_sha256=pin)` and pass
`{"receipt": verified_receipt, "receipt_sha256": pin}` as `source`.
The controller checks the canonical UTF-8 digest, `data-feedback.training/v1`
schema, train approval, matching seed, sufficient SFT row count, distinct
partition hashes, nonempty train, development and test families, zero known
leaks and the view descriptors. It uses only hashes and counts. The caller
owns file readback, provenance, permission freshness and withdrawals.
An archived rehearsal remains historical evidence after a withdrawal.

## Failure and replay

`run` creates an exclusive directory named by the run ID. It writes the
frozen `pt-plan.json` before dispatching through the
[coordinated journal](recovery-v1.md). Choose `prepare`, `verify`, `train`
or `evaluation` as the inclusive stop point. The default runs all four.
Before handing back an observation the adapter syncs a separate
`STAGE-receipt.json` bound to the exact request. An interrupted writer has
three possible recovery paths.

| Retained state | Action on resume |
| --- | --- |
| A completed prefix | Run only the unrequested suffix |
| Outstanding request and matching receipt | Verify the receipt, reconcile it, then continue |
| Outstanding request without a receipt | Hold and preserve the attempt ID for investigation |

Duplicate starts fail. Terminal replay returns the recorded decision.
An inconsistent receipt, conflicting reconciliation or changed pin stops
continuation. A process stopped before the coordination record is durable
leaves an incomplete initialization. Preserve that directory and inspect it
before choosing a fresh run ID. There is no remote reconciliation service.

The `assessment` field selects one demonstration scenario. `pass` produces
a proposal, `regression` and `contaminated` reject it, and `missing`, `failed`
and `cancelled` hold. The successful fixture has a 500 basis point conservative
gain, meeting its 500 point threshold. The four observed units cost 0.8 units
per percentage point of gain, below the cap of one. These are invented inputs
to the [local decision rule](local-v1.md#evaluation-and-decisions). All
results keep the incumbent. Comparison is read-only and requires the exact
baseline and the development split. No result validates a research claim or
activates a model.

## Reproduce the checks

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests -p test_pt.py -v
```

The suite terminates a child process after a request and after a receipt,
checks that the first case holds and that the second resumes with evaluation
alone, and exercises failed, missing and contaminated observations.
