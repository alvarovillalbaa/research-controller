# Compare two adapter proposals offline

The `research_controller.peft` module prepares a controlled LoRA and QLoRA
comparison for supervised fine-tuning. All proposals require a zero spending
limit and return `executable=false`. The [existing fixture](pt-v1.md)
retains its own schema, engine digest and execution rules.

## Reproduce the example

Run this example from the component root with Python 3.11 or later. It
uses synthetic references and invented scores from the test fixtures.

```sh
PYTHONPATH=src:tests python3 -B -S - <<'PY'
from research_controller import peft
from test_peft import recipe, nf4
from test_local import artifact

plain = peft.plan(recipe())
quant = peft.plan(recipe(run_id="quant", adapter="qlora", quantization=nf4()))
assert plain["pair_sha256"] == quant["pair_sha256"]
assert plain["plan_sha256"] != quant["plan_sha256"]
pin = quant["plan_sha256"]
rows = [
    dict(plan_sha256=pin, step=i, development_bp=score, loss=0.5,
         truncated=False, critical=False, cost_microusd=0,
         checkpoint=artifact(f"ckpt-{i}"))
    for i, score in enumerate([7800, 7700, 7800], 1)
]
report = peft.review(quant, rows, expected_plan_sha256=pin)
assert report["action"] == "stop" and report["reasons"] == ["patience"]
assert report["best_checkpoint"] == artifact("ckpt-1")
assert report["rollback"] == artifact("parent")
PY
PYTHONPATH=src python3 -B -S -m unittest discover -s tests -p 'test_p*.py'
```

## Plan before collecting observations

Use the [complete recipe](../../tests/test_peft.py) with the following
constraints. Extra fields fail validation. Keep the plan and pin separately
in a caller-owned evidence store.

| Input | Meaning |
| --- | --- |
| `schema`, `run_id`, `method` | `research-controller.peft-recipe/v1`, a [local ID](local-v1.md) and `sft` |
| `backend` | `tinker`, `trl` (Hugging Face) or `fireworks`. The provider must independently demonstrate the listed required capabilities before any future run. |
| `base`, `tokenizer`, `template`, `parent`, `evaluator` | Each has an opaque URI and SHA-256 per the local contract. Use a parent manifest for the complete rollback target. Use an evaluator manifest that fixes the development metric and cohort. |
| `target_modules`, `rank`, `precision` | Nonempty sorted unique local IDs, integer rank 1–256 and compute precision `bf16` or `fp16` |
| `adapter`, `quantization` | `lora` with null, or `qlora` with `format="nf4"`, original `base_sha256` and separate four-bit artifact `sha256` |
| `source`, `samples`, `seed` | Caller-verified [Data Feedback training receipt](pt-v1.md#frozen-inputs-and-bounds) with its pin, 1–1,000,000 SFT samples within the admitted view and matching unsigned 32-bit seed. Fixture family lists are rejected. |
| `baseline_bp`, `max_steps`, `max_usd` | Development baseline in 0–10,000 basis points, 1–10 steps, zero USD |

Use a distinct run ID for each arm. Compare one LoRA arm with one QLoRA
arm only when their `pair_sha256` values match. This digest excludes the
run ID, adapter choice and quantization descriptor. All remaining fields
and controller source versions are fixed. The full `plan_sha256` also
binds those three differences, required capabilities and stop policy.
The caller owns receipt authenticity, current permissions, exact sample
ordering, controlled hyperparameters and verification of artifact bytes.
An equal pair digest alone cannot establish equal training conditions.

## Replay and readback

Pass the complete observed prefix on each call. Every row must refer to the
selected plan, in step order starting at one. Use the external evaluator's
development score in basis points. A strict improvement over the best score
so far resets patience. The initial best is the baseline. A tie counts as
one check without improvement. Supply a checkpoint manifest reference for
each step, including the adapter, optimizer and sampler state needed by the
runner. The controller performs no scoring, training or checkpoint I/O.

| Action | Condition |
| --- | --- |
| `observe` | A valid prefix remains below the step limit. |
| `stop` | Two checks without improvement, no gain at the limit, critical incident, truncation, nonfinite or missing loss, missing checkpoint or score, unknown cost or any positive cost. |
| `review` | The full sequence reaches the limit with an improvement and no stop condition. This allows a reference check only. |

Malformed input and any suffix after a stop raise `ValueError`. Stop on
these errors too. Retain the original observations, report and its
`observations_sha256`. For this digest only, nonfinite float losses become
`"nan"`, `"inf"` or `"-inf"` before canonical JSON hashing. Preserve
unknown costs until reconciled by the execution owner.

For a completed review call
`peft.verify_reload(frozen, rows, readback, expected_plan_sha256=pin, expected_observations_sha256=history_pin)`.
Supply independently observed `base`, `tokenizer`, `template`, `quantization`,
`target_modules`, `rank`, `precision`, `plan_sha256`, selected `checkpoint`
and `restored_parent`. The function checks these references against replay
and returns the readback digest. A different base, wrong checkpoint or
failed parent restoration blocks acceptance. Always keep the incumbent.
Provider access, successful adapter loading, restored inference behavior,
quality, resource savings, deployment and promotion require separate evidence.
