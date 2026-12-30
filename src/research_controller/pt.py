"""Freeze post-training proposals and rehearse their journal on a local CPU."""

import hashlib
import json
from pathlib import Path

from . import local, recovery


_OPTIONS = {"run_id", "backend", "method", "adapter", "samples", "seed", "max_usd"}
_ASSESSMENTS = ("pass", "regression", "contaminated", "missing", "failed", "cancelled")
_UNTIL = {"prepare": 1, "verify": 2, "train": 3, "evaluation": 4}
_POLICY = {
    "holdout_cases": 100, "target_gain_bp": 500, "base_loss_bp": 200,
    "safety_floor_bp": 9000, "instruction_floor_bp": 9000,
    "diversity_floor_bp": 8000, "units_per_target_point": 1,
}


def _digest(value):
    if value is None:
        raise ValueError("missing digest")
    local._validate_pin(value, "data")
    return value


def _receipt_view(source, samples, seed):
    """Consume only a caller-verified data-feedback receipt, never its rows."""
    local._object(source, ("receipt", "receipt_sha256"), "receipt reference")
    receipt = source["receipt"]
    local._object(receipt, ("schema", "dataset_sha256", "manifest_sha256", "revision",
                            "seed", "train_approved", "views", "family_counts",
                            "partition_sha256", "known_family_leaks"), "training receipt")
    raw = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8") + b"\n"
    if hashlib.sha256(raw).hexdigest() != _digest(source["receipt_sha256"]):
        raise ValueError("training receipt hash mismatch")
    if receipt["schema"] != "data-feedback.training/v1" or receipt["train_approved"] is not True:
        raise ValueError("training receipt is unsupported or unapproved")
    local._identifier(receipt["revision"], "dataset revision")
    _digest(receipt["manifest_sha256"])
    _digest(receipt["dataset_sha256"])
    local._integer(receipt["seed"], seed, seed, "receipt seed")
    local._integer(receipt["known_family_leaks"], 0, 0, "family separation")
    splits = ("train", "development", "test", "feedback")
    local._object(receipt["family_counts"], splits, "family count")
    local._object(receipt["partition_sha256"], splits, "partition hash")
    seen = set()
    for split in splits:
        count = receipt["family_counts"][split]
        local._integer(count, int(split != "feedback"), local.MAX_UNITS, "family count")
        pin = _digest(receipt["partition_sha256"][split])
        if count and pin in seen:
            raise ValueError("repeated partition")
        seen.add(pin)
    local._object(receipt["views"], ("sft", "pairs", "verifiable"), "training view")
    for key, view in receipt["views"].items():
        local._object(view, ("count", "sha256"), "training view descriptor")
        local._integer(view["count"], samples if key == "sft" else 0, local.MAX_UNITS, "view size")
        _digest(view["sha256"])
    return receipt["views"]["sft"]["sha256"], receipt["partition_sha256"]["development"]


def _partitions(source, samples, seed):
    if type(source) is dict and "receipt" in source:
        return _receipt_view(source, samples, seed)
    local._object(source, ("id", "approved", "train", "development", "final"), "fixture source")
    if source["approved"] is not True:
        raise ValueError("unapproved fixture source")
    local._identifier(source["id"], "source ID")
    seen = set()
    for split in ("train", "development", "final"):
        families = source[split]
        if type(families) is not list or not families:
            raise ValueError("each split needs at least one family")
        for family in families:
            local._identifier(family, "family ID")
            if family in seen:
                raise ValueError("repeated family")
            seen.add(family)
    return (local._sha([source["id"], source["train"], samples, seed]),
            local._sha([source["id"], source["development"]]))


def _engine_digest():
    files = (__file__, local.__file__, recovery.__file__)
    return local._sha([hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in files])


def plan(recipe, **overrides):
    """Resolve the allowed overrides and bind the complete recipe to the journal."""
    fields = _OPTIONS | {"schema", "baseline", "tokenizer", "source", "assessment"}
    local._object(recipe, fields, "recipe")
    if overrides.keys() - _OPTIONS:
        raise ValueError("unsupported recipe override")
    recipe = {**recipe, **{key: value for key, value in overrides.items() if value is not None}}
    if recipe["schema"] != "research-controller.pt-recipe/v1":
        raise ValueError("unsupported recipe schema")
    for key in ("run_id", "baseline", "tokenizer"):
        local._identifier(recipe[key], key)
    if recipe["backend"] not in ("fixture", "tinker", "trl"):
        raise ValueError("unsupported backend")
    if (recipe["method"], recipe["adapter"]) != ("sft", "lora"):
        raise ValueError("only SFT LoRA proposals are supported")
    if recipe["assessment"] not in _ASSESSMENTS:
        raise ValueError("invalid fixture assessment")
    local._integer(recipe["samples"], 1, 1_000_000, "sample limit")
    local._integer(recipe["seed"], 0, 2**32 - 1, "seed")
    local._integer(recipe["max_usd"], 0, local.MAX_UNITS, "USD limit")
    train, development = _partitions(recipe["source"], recipe["samples"], recipe["seed"])
    engine = _engine_digest()
    journal = {
        "schema": local.PLAN, "run_id": recipe["run_id"],
        "inputs": {
            "source_data": {"uri": "pt:train", "sha256": train},
            "baseline": {"uri": "pt:baseline", "sha256": local._sha(recipe["baseline"])},
            "evaluator": {"uri": "pt:fixture-v1", "sha256": local._sha([recipe, engine])},
            "holdout": {"uri": "pt:development", "sha256": development},
        },
        "limits": {"attempts": 4, "units": 4},
        "reservation": dict.fromkeys(local.STAGES, 1), "policy": _POLICY,
    }
    local._plan(journal)
    if local._admission(journal):
        raise ValueError("fixture exceeds its reservation")
    frozen = {
        "schema": "research-controller.pt-plan/v1", "run_id": recipe["run_id"],
        "recipe": recipe, "engine_sha256": engine, "journal": journal,
        "plan_sha256": local._sha(journal), "executable": recipe["backend"] == "fixture",
    }
    return json.loads(local._encode(frozen))


def _checked(frozen, expected_plan_sha256):
    if type(frozen) is not dict:
        raise ValueError("missing frozen plan")
    resolved = plan(frozen.get("recipe"))
    if local._encode(resolved) != local._encode(frozen):
        raise ValueError("frozen plan or controller changed")
    if expected_plan_sha256 is not None and resolved["plan_sha256"] != expected_plan_sha256:
        raise ValueError("frozen plan does not match the supplied pin")
    if not resolved["executable"]:
        raise ValueError("only the synthetic fixture can execute")
    return resolved


def _observation(request, scenario):
    """Authored external outcomes, without a trainer, model or scoring engine."""
    stage = request["stage"]
    status, reason, evaluation = "completed", None, None
    if stage == "train" and scenario in ("failed", "cancelled"):
        status, reason = scenario, "fixture_" + scenario
    elif stage == "evaluate" and scenario == "missing":
        status, reason = "failed", "missing_metrics"
    elif stage == "evaluate":
        evaluation = {
            "bindings": request["inputs"], "coverage": {"baseline": 100, "candidate": 100},
            "baseline": {"target": [7400, 7500], "base": [9000, 9100]},
            "candidate": {
                "target": [7000, 7200] if scenario == "regression" else [8000, 8200],
                "base": [9000, 9100], "safety": [9500, 9700], "instruction": [9300, 9500],
                "diversity": [8500, 8800],
            },
            "contamination_clear": scenario != "contaminated",
        }
    return {
        "attempt_id": request["attempt_id"], "status": status, "observed_units": 1,
        "reason": reason, "evaluation": evaluation,
        "artifact": {"uri": "fixture:" + request["output"],
                     "sha256": local._sha([request, status, reason, evaluation])},
    }


def _receipt(request, scenario):
    return {"schema": "research-controller.pt-observation/v1",
            "request_sha256": local._sha(request), "outcome": _observation(request, scenario)}


def _adapters(directory, scenario, stages):
    def observe(request):
        record = _receipt(request, scenario)
        local._publish(directory / f'{request["stage"]}-receipt.json', record)
        return record["outcome"]

    return dict.fromkeys(stages, observe)


def _read_receipt(directory, frozen, attempt):
    request, outcome = attempt["request"], attempt["outcome"]
    path = directory / f'{request["stage"]}-receipt.json'
    record = local._read(path)
    if record is None and (outcome is None or outcome["status"] == "unknown"):
        return None, None
    expected = _receipt(request, frozen["recipe"]["assessment"])
    if local._encode(record) != local._encode(expected):
        raise ValueError("missing or inconsistent fixture receipt")
    if outcome and outcome["status"] != "unknown" and outcome != expected["outcome"]:
        raise ValueError("journal outcome differs from fixture receipt")
    return record, {"uri": path.name, "sha256": local._sha(record)}


def _replay(directory, frozen):
    report = recovery.inspect(directory, expected_plan_sha256=frozen["plan_sha256"])
    proofs = {item["stage"]: item["record"]["evidence"] for item in report["reconciliations"]}
    for attempt in report["journal"]["attempts"]:
        _, evidence = _read_receipt(directory, frozen, attempt)
        stage = attempt["request"]["stage"]
        if stage in proofs and proofs[stage] != evidence:
            raise ValueError("reconciliation differs from fixture evidence")
    return report["journal"]


def _result(frozen, journal):
    attempts = journal["attempts"]
    outcomes = [row for row in attempts if row["outcome"]]
    return {
        "schema": "research-controller.pt-result/v1", "evidence": "synthetic_fixture",
        "split": "development", "incumbent": frozen["recipe"]["baseline"], "spent_usd": 0,
        "completed": [row["request"]["stage"] for row in outcomes
                      if row["outcome"]["status"] == "completed"],
        "stage_reasons": [row["outcome"]["reason"] for row in outcomes if row["outcome"]["reason"]],
        "journal_sha256": local._sha(journal),
        **{key: journal[key] for key in ("run_id", "plan_sha256", "decision", "reasons", "bounds")},
    }


def run(plan, workspace, *, until="evaluation", expected_plan_sha256=None):
    """Begin once with a frozen fixture plan and stop after the requested stage."""
    frozen = _checked(plan, expected_plan_sha256)
    if until not in _UNTIL:
        raise ValueError("unknown stop stage")
    directory = Path(workspace) / frozen["run_id"]
    directory.mkdir(mode=0o700, parents=True)
    local._sync_directory(directory.parent)
    with recovery._lease(directory, initializing=True):
        local._publish(directory / "pt-plan.json", frozen)
        journal = frozen["journal"]
        local._publish(directory / "plan.json", journal)
        local._publish(directory / "coordination.json", local._coordination(frozen["plan_sha256"]))
        stages = tuple(local.STAGES)[:_UNTIL[until]]
        adapters = _adapters(directory, frozen["recipe"]["assessment"], stages)
        recovery._drive(directory, journal, frozen["plan_sha256"], dict(journal["inputs"]), adapters)
    return _result(frozen, _replay(directory, frozen))


def _open(run_id, workspace, expected_plan_sha256):
    local._identifier(run_id, "run ID")
    directory = Path(workspace) / run_id
    frozen = _checked(local._read(directory / "pt-plan.json"), expected_plan_sha256)
    return directory, frozen, _replay(directory, frozen)


def resume(run_id, workspace, *, expected_plan_sha256=None):
    """Recover a missing observation from a retained receipt, then run only a new suffix."""
    directory, frozen, journal = _open(run_id, workspace, expected_plan_sha256)
    attempts = journal["attempts"]
    if attempts and (attempts[-1]["outcome"] is None or attempts[-1]["outcome"]["status"] == "unknown"):
        request = attempts[-1]["request"]
        record, evidence = _read_receipt(directory, frozen, attempts[-1])
        if record is None:
            return _result(frozen, journal)
        recovery.reconcile(
            directory, request["stage"], expected_request_sha256=local._sha(request),
            outcome=record["outcome"], evidence=evidence,
        )
        journal = _replay(directory, frozen)
    if journal["reasons"] == ["next_stage_unrecorded"]:
        stages = tuple(local.STAGES)[len(attempts):]
        adapters = _adapters(directory, frozen["recipe"]["assessment"], stages)
        recovery.resume(directory, expected_plan_sha256=frozen["plan_sha256"], adapters=adapters)
        journal = _replay(directory, frozen)
    return _result(frozen, journal)


def compare(baseline, candidate, split, workspace, *, expected_plan_sha256=None):
    """Inspect one candidate against its frozen development baseline without dispatch."""
    if split != "development":
        raise ValueError("only the development comparison is available")
    _, frozen, journal = _open(candidate, workspace, expected_plan_sha256)
    if baseline != frozen["recipe"]["baseline"]:
        raise ValueError("baseline differs from the frozen baseline")
    return _result(frozen, journal)
