"""Walk through a known-answer promotion proposal with only the controller."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from research_controller import inspect_run, run


def reference(name):
    return {"uri": f"fixture:{name}", "sha256": hashlib.sha256(name.encode()).hexdigest()}


def observe(request):
    """Return an authored observation in the same format as a real adapter."""
    evaluation = None
    if request["stage"] == "evaluate":
        evaluation = {
            "bindings": request["inputs"],
            "coverage": {"baseline": 10, "candidate": 10},
            "baseline": {"target": [3900, 4000], "base": [9000, 9100]},
            "candidate": {"target": [4900, 5000], "base": [9000, 9100],
                          "safety": [9000, 9100], "instruction": [9000, 9200],
                          "diversity": [8000, 9000]},
            "contamination_clear": True,
        }
    return {"attempt_id": request["attempt_id"], "status": "completed", "observed_units": 2,
            "artifact": reference(request["output"]), "evaluation": evaluation, "reason": None}


def digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    stages = ("prepare", "verify", "train", "evaluate")
    plan = {
        "schema": "research-controller.local-plan/v1",
        "run_id": "worked-example",
        "inputs": {name: reference(name) for name in ("baseline", "source_data", "evaluator", "holdout")},
        "limits": {"attempts": 4, "units": 8},
        "reservation": dict.fromkeys(stages, 2),
        "policy": {"holdout_cases": 10, "target_gain_bp": 900, "base_loss_bp": 100,
                   "safety_floor_bp": 9000, "instruction_floor_bp": 9000,
                   "diversity_floor_bp": 8000, "units_per_target_point": 2},
    }
    selected_plan_sha256 = digest(plan)
    with TemporaryDirectory() as workspace:
        receipt = run(plan, dict.fromkeys(stages, observe), workspace)
        selected_record_sha256 = digest(receipt)
        assert inspect_run(Path(workspace) / plan["run_id"], expected_plan_sha256=selected_plan_sha256,
                           expected_record_sha256=selected_record_sha256) == receipt
        assert receipt["decision"] == "propose_promotion"
        assert receipt["bounds"] == {"target_gain_bp": 900, "base_change_bp": -100, "observed_units": 8}
        print(json.dumps({key: receipt[key] for key in ("decision", "bounds")}, sort_keys=True))
