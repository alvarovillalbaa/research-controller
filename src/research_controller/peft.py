"""Freeze paired adapter proposals and inspect supplied development evidence offline."""

import hashlib
import json
import math
from pathlib import Path

from . import local, pt


_ARTIFACTS = ("base", "tokenizer", "template", "parent", "evaluator")
_RECIPE = (*_ARTIFACTS, "schema", "run_id", "backend", "method", "adapter", "target_modules",
           "rank", "precision", "quantization", "source", "samples", "seed", "max_steps",
           "max_usd", "baseline_bp")
_OBSERVATION = ("plan_sha256", "step", "loss", "development_bp", "truncated", "critical",
                "cost_microusd", "checkpoint")


def plan(recipe):
    """Validate an SFT proposal. No backend has dispatch authority in this contract."""
    local._object(recipe, _RECIPE, "adapter recipe")
    if recipe["schema"] != "research-controller.peft-recipe/v1" or recipe["method"] != "sft":
        raise ValueError("expected an SFT adapter recipe")
    local._identifier(recipe["run_id"], "run ID")
    if recipe["backend"] not in ("tinker", "trl", "fireworks"):
        raise ValueError("unknown backend")
    if recipe["precision"] not in ("bf16", "fp16"):
        raise ValueError("unsupported compute precision")
    for key in _ARTIFACTS:
        local._artifact(recipe[key])
    modules = recipe["target_modules"]
    if type(modules) is not list or not modules:
        raise ValueError("missing target modules")
    for module in modules:
        local._identifier(module, "target module")
    if modules != sorted(set(modules)):
        raise ValueError("target modules must be sorted and unique")
    local._integer(recipe["rank"], 1, 256, "rank")
    local._integer(recipe["seed"], 0, 2**32 - 1, "seed")
    local._integer(recipe["samples"], 1, 1_000_000, "sample limit")
    local._integer(recipe["max_steps"], 1, 10, "step limit")
    local._integer(recipe["max_usd"], 0, 0, "offline USD limit")
    local._integer(recipe["baseline_bp"], 0, 10_000, "baseline score")
    pt._receipt_view(recipe["source"], recipe["samples"], recipe["seed"])

    capabilities = ["sft", "lora", "adapter_export", "local_reload", "parent_restore"]
    quant = recipe["quantization"]
    if recipe["adapter"] == "qlora":
        local._object(quant, ("format", "base_sha256", "sha256"), "quantized base")
        if (quant["format"] != "nf4" or quant["base_sha256"] != recipe["base"]["sha256"]
                or pt._digest(quant["sha256"]) == quant["base_sha256"]):
            raise ValueError("expected a separate NF4 artifact from the selected base")
        capabilities.append("nf4_training")
    elif recipe["adapter"] != "lora" or quant is not None:
        raise ValueError("expected LoRA without quantization or QLoRA with NF4")

    engine = local._sha([pt._engine_digest(), hashlib.sha256(Path(__file__).read_bytes()).hexdigest()])
    shared = {k: v for k, v in recipe.items() if k not in ("run_id", "adapter", "quantization")}
    frozen = {
        "schema": "research-controller.peft-plan/v1", "recipe": recipe, "executable": False,
        "engine_sha256": engine, "pair_sha256": local._sha([engine, shared]),
        "required_capabilities": capabilities, "patience": 2,
    }
    return json.loads(local._encode({**frozen, "plan_sha256": local._sha(frozen)}))


def _failures(row):
    reasons = []
    loss = row["loss"]
    if loss is None:
        reasons.append("missing_loss")
    elif type(loss) not in (int, float):
        raise ValueError("expected a numeric loss")
    elif type(loss) is float and not math.isfinite(loss):
        reasons.append("nonfinite_loss")
    elif loss < 0:
        raise ValueError("invalid SFT loss")
    for key in ("truncated", "critical"):
        if type(row[key]) is not bool:
            raise ValueError("expected explicit incident flags")
        if row[key]:
            reasons.append(key)
    if row["cost_microusd"] is None:
        reasons.append("unknown_cost")
    else:
        local._integer(row["cost_microusd"], 0, local.MAX_UNITS, "cost")
        if row["cost_microusd"]:
            reasons.append("cost_overrun")
    if row["development_bp"] is None:
        reasons.append("missing_score")
    else:
        local._integer(row["development_bp"], 0, 10_000, "development score")
    if row["checkpoint"] is None:
        reasons.append("missing_checkpoint")
    else:
        local._artifact(row["checkpoint"])
    return reasons


def review(frozen, observations, *, expected_plan_sha256):
    """Replay a contiguous development prefix. All actions describe evidence only."""
    if type(frozen) is not dict:
        raise ValueError("expected a frozen adapter plan")
    resolved = plan(frozen.get("recipe"))
    if local._encode(frozen) != local._encode(resolved) or resolved["plan_sha256"] != expected_plan_sha256:
        raise ValueError("adapter plan or selected pin changed")
    recipe = resolved["recipe"]
    if type(observations) is not list or len(observations) > recipe["max_steps"]:
        raise ValueError("expected a bounded observation list")
    best, checkpoint, stale = recipe["baseline_bp"], None, 0
    reasons, history = [], []
    for step, row in enumerate(observations, 1):
        if reasons:
            raise ValueError("observation after stop")
        local._object(row, _OBSERVATION, "development observation")
        if row["plan_sha256"] != expected_plan_sha256:
            raise ValueError("observation belongs to another plan")
        local._integer(row["step"], step, step, "observation sequence")
        reasons = _failures(row)
        # JSON has no non-finite numbers. Preserve the failure class in the evidence pin.
        history.append({**row, "loss": str(row["loss"])} if "nonfinite_loss" in reasons else row)
        if reasons:
            continue
        if row["checkpoint"]["sha256"] == recipe["parent"]["sha256"]:
            raise ValueError("candidate checkpoint repeats the parent")
        if row["development_bp"] > best:
            best, checkpoint, stale = row["development_bp"], row["checkpoint"], 0
        else:
            stale += 1
            if stale >= resolved["patience"]:
                reasons.append("patience")
    action = "observe"
    if reasons:
        action = "stop"
    elif len(history) == recipe["max_steps"]:
        action = "review" if checkpoint else "stop"
        reasons.append("step_limit" if checkpoint else "no_gain")
    report = {
        "schema": "research-controller.peft-review/v1", "plan_sha256": expected_plan_sha256,
        "observations_sha256": local._sha(history), "steps": len(history), "action": action,
        "reasons": reasons, "best_bp": best, "best_checkpoint": checkpoint,
        "rollback": recipe["parent"], "executable": False,
    }
    return json.loads(local._encode(report))


def verify_reload(frozen, observations, readback, *, expected_plan_sha256, expected_observations_sha256):
    """Compare caller-observed references, including the parent after rollback."""
    result = review(frozen, observations, expected_plan_sha256=expected_plan_sha256)
    if result["action"] != "review" or result["observations_sha256"] != expected_observations_sha256:
        raise ValueError("expected a completed, selected development comparison")
    fields = ("base", "tokenizer", "template", "quantization", "target_modules", "rank", "precision")
    expected = {key: frozen["recipe"][key] for key in fields}
    expected.update(plan_sha256=expected_plan_sha256, checkpoint=result["best_checkpoint"],
                    restored_parent=result["rollback"])
    if local._encode(readback) != local._encode(expected):
        raise ValueError("reload or rollback mismatch")
    return local._sha(readback)
