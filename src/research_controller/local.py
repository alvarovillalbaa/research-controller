"""Versioned local plan execution and replay of recorded observations."""

from errno import ELOOP
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


PLAN = "research-controller.local-plan/v1"
RECORD = "research-controller.local-run/v1"
_COORDINATION = "research-controller.coordinated-journal/v1"
_RECONCILIATION = "research-controller.stage-reconciliation/v1"
_RESOLUTION = "research-controller.stage-resolution/v1"
STAGES = {
    "prepare": (("source_data",), "training_data"),
    "verify": (("training_data",), "verified_data"),
    "train": (("baseline", "verified_data"), "candidate"),
    "evaluate": (("baseline", "candidate", "verified_data", "evaluator", "holdout"), "assessment"),
}
INITIAL = ("baseline", "source_data", "evaluator", "holdout")
POLICY = {
    "target_gain_bp": (1, 10_000),
    "base_loss_bp": (0, 10_000),
    "safety_floor_bp": (0, 10_000),
    "instruction_floor_bp": (0, 10_000),
    "diversity_floor_bp": (0, 10_000),
    "units_per_target_point": (0, 1_000_000_000),
}
MAX_UNITS = 1_000_000_000
MAX_RECORD_BYTES = 64 * 1024


def _object(value, fields, label):
    if type(value) is not dict or value.keys() != set(fields):
        raise ValueError(f"invalid {label} fields")


def _integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {label}")


def _identifier(value, label):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", value):
        raise ValueError(f"invalid {label}")


def _artifact(value):
    _object(value, ("uri", "sha256"), "artifact")
    uri = value["uri"]
    if type(uri) is not str or not re.fullmatch(r"[!-~]{1,512}", uri):
        raise ValueError("invalid artifact URI")
    digest = value["sha256"]
    if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid artifact digest")


def _plan(plan):
    _object(plan, ("schema", "run_id", "inputs", "limits", "reservation", "policy"), "plan")
    if plan["schema"] != PLAN:
        raise ValueError("unsupported plan schema")
    _identifier(plan["run_id"], "run ID")
    _object(plan["inputs"], INITIAL, "input")
    for value in plan["inputs"].values():
        _artifact(value)
    limits = plan["limits"]
    _object(limits, ("attempts", "units"), "limit")
    _integer(limits["attempts"], 0, len(STAGES), "attempts")
    _integer(limits["units"], 0, MAX_UNITS, "units")
    _object(plan["reservation"], STAGES, "reservation")
    for stage, units in plan["reservation"].items():
        _integer(units, 1, MAX_UNITS, f"{stage} reservation")
    policy = plan["policy"]
    _object(policy, (*POLICY, "holdout_cases"), "policy")
    _integer(policy["holdout_cases"], 1, MAX_UNITS, "holdout cases")
    for field, (low, high) in POLICY.items():
        _integer(policy[field], low, high, field)


def _assessment(value):
    _object(value, ("bindings", "coverage", "baseline", "candidate", "contamination_clear"),
            "evaluation")
    _object(value["bindings"], STAGES["evaluate"][0], "evaluation binding")
    for artifact in value["bindings"].values():
        _artifact(artifact)
    _object(value["coverage"], ("baseline", "candidate"), "coverage")
    for cases in value["coverage"].values():
        _integer(cases, 0, MAX_UNITS, "covered cases")
    for arm, metrics in (
        ("baseline", ("target", "base")),
        ("candidate", ("target", "base", "safety", "instruction", "diversity")),
    ):
        _object(value[arm], metrics, f"{arm} metric")
        for interval in value[arm].values():
            if type(interval) is not list or len(interval) != 2:
                raise ValueError("invalid score interval")
            _integer(interval[0], 0, 10_000, "score lower bound")
            _integer(interval[1], interval[0], 10_000, "score upper bound")
    if value["contamination_clear"] is not None and type(value["contamination_clear"]) is not bool:
        raise ValueError("invalid contamination result")


def _outcome(value, request):
    _object(value, ("attempt_id", "status", "observed_units", "artifact", "evaluation", "reason"),
            "outcome")
    if value["attempt_id"] != request["attempt_id"]:
        raise ValueError("outcome belongs to a different attempt")
    if value["observed_units"] is not None:
        _integer(value["observed_units"], 0, MAX_UNITS, "observed units")
    status = value["status"]
    if status == "completed":
        _artifact(value["artifact"])
        if value["reason"] is not None:
            raise ValueError("completed outcome has a failure reason")
        if request["stage"] == "evaluate":
            _assessment(value["evaluation"])
            return
    elif status in ("failed", "cancelled", "unknown"):
        _identifier(value["reason"], "outcome reason")
        if value["artifact"] is not None:
            _artifact(value["artifact"])
    else:
        raise ValueError("invalid outcome status")
    if value["evaluation"] is not None:
        raise ValueError("unexpected evaluation payload")


def _verified_observation(request, outcome, evidence):
    _outcome(outcome, request)
    if outcome["status"] == "unknown":
        raise ValueError("reconciliation requires an observed terminal outcome")
    _artifact(evidence)


def _reconciliation_record(request, outcome, evidence):
    _verified_observation(request, outcome, evidence)
    return {"schema": _RECONCILIATION, "request_sha256": _sha(request),
            "evidence": evidence, "outcome": outcome}


def _resolution_record(request, initial_outcome, outcome, evidence):
    if initial_outcome is None or initial_outcome["status"] != "unknown":
        raise ValueError("resolution requires an initially unknown outcome")
    _verified_observation(request, outcome, evidence)
    initial_units, observed_units = initial_outcome["observed_units"], outcome["observed_units"]
    if initial_units is not None and (observed_units is None or observed_units < initial_units):
        raise ValueError("resolution cannot discard or reduce previously observed units")
    return {"schema": _RESOLUTION, "request_sha256": _sha(request),
            "initial_outcome_sha256": _sha(initial_outcome), "evidence": evidence, "outcome": outcome}


def _encode(value):
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("journal record exceeds size limit")
    return raw


def _sha(value):
    return hashlib.sha256(_encode(value)).hexdigest()


def _validate_pin(pin, label):
    if pin is not None and (type(pin) is not str or re.fullmatch(r"[0-9a-f]{64}", pin) is None):
        raise ValueError(f"expected {label} SHA-256 must be a lowercase hex digest")


def _sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish(path, value):
    raw = _encode(value)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".journal-") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
        os.link(handle.name, path)
    _sync_directory(path.parent)


def _read(path):
    invalid_type = f"expected a regular journal record: {path.name}"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == ELOOP:
            raise ValueError(invalid_type) from error
        raise
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError(invalid_type)
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            raw = handle.read(MAX_RECORD_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError(f"journal record exceeds size limit: {path.name}")
    value = json.loads(raw)
    if type(value) is not dict or _encode(value) != raw:
        raise ValueError(f"invalid journal record: {path.name}")
    return value


def _request(plan, digest, stage, inputs):
    names, output = STAGES[stage]
    return {
        "attempt_id": _sha({"plan_sha256": digest, "stage": stage}),
        "plan_sha256": digest,
        "run_id": plan["run_id"],
        "stage": stage,
        "inputs": {name: inputs[name] for name in names},
        "output": output,
        "reserved_units": plan["reservation"][stage],
    }


def _paths(directory, stage):
    return directory / f"{stage}-request.json", directory / f"{stage}-outcome.json"


def _coordination(digest):
    return {"schema": _COORDINATION, "plan_sha256": digest}


def _resolution_path(directory, stage):
    return directory / f"{stage}-resolution.json"


def _reconciliation_path(directory, stage):
    return directory / f"{stage}-reconciliation.json"


def _admission(plan):
    reasons = []
    if plan["limits"]["attempts"] < len(STAGES):
        reasons.append("attempt_limit")
    if plan["limits"]["units"] < sum(plan["reservation"].values()):
        reasons.append("reservation_limit")
    return reasons


def _stage_block(request, outcome):
    reasons = []
    if outcome["status"] != "completed":
        reasons.append(f'{request["stage"]}_{outcome["status"]}')
    units = outcome["observed_units"]
    if units is not None and units > request["reserved_units"]:
        reasons.append("stage_reservation_exceeded")
    return reasons


def _decision(policy, attempts):
    attempt = attempts[-1]
    report = attempt["outcome"]["evaluation"]
    unavailable = []
    if report["bindings"] != attempt["request"]["inputs"]:
        unavailable.append("evaluation_identity_mismatch")
    if any(count != policy["holdout_cases"] for count in report["coverage"].values()):
        unavailable.append("holdout_coverage_mismatch")
    if report["contamination_clear"] is None:
        unavailable.append("contamination_unknown")
    costs = [row["outcome"]["observed_units"] for row in attempts]
    if None in costs:
        unavailable.append("resource_observation_missing")
    if unavailable:
        return "hold", unavailable, None

    candidate = report["candidate"]
    baseline = report["baseline"]
    target = candidate["target"][0] - baseline["target"][1]
    base = candidate["base"][0] - baseline["base"][1]
    units = sum(costs)
    failed = [
        reason for passed, reason in (
            (target >= policy["target_gain_bp"], "target_gain"),
            (base >= -policy["base_loss_bp"], "base_retention"),
            (candidate["safety"][0] >= policy["safety_floor_bp"], "safety"),
            (candidate["instruction"][0] >= policy["instruction_floor_bp"], "instruction"),
            (candidate["diversity"][0] >= policy["diversity_floor_bp"], "diversity"),
            (report["contamination_clear"], "contamination"),
            (target > 0 and units * 100 <= policy["units_per_target_point"] * target,
             "resource_per_target_gain"),
        ) if not passed
    ]
    bounds = {"target_gain_bp": target, "base_change_bp": base, "observed_units": units}
    return ("reject" if failed else "propose_promotion"), failed, bounds


def run(plan, adapters, workspace):
    """Create an exclusive run directory and call each admitted adapter at most once."""
    _plan(plan)
    plan = json.loads(_encode(plan))
    _object(adapters, STAGES, "adapter")
    if any(not callable(adapter) for adapter in adapters.values()):
        raise ValueError("adapters must be callable")
    adapters = dict(adapters)
    workspace = Path(workspace)
    directory = workspace / plan["run_id"]
    directory.mkdir(mode=0o700)
    _sync_directory(workspace)
    _publish(directory / "plan.json", plan)
    if _admission(plan):
        return inspect_run(directory)

    digest = _sha(plan)
    inputs = dict(plan["inputs"])
    for stage in STAGES:
        request = _request(plan, digest, stage, inputs)
        request_path, outcome_path = _paths(directory, stage)
        _publish(request_path, request)
        try:
            result = adapters[stage](json.loads(_encode(request)))
        except Exception:
            result = _unknown(request, "adapter_raised")
        try:
            _outcome(result, request)
            result = json.loads(_encode(result))
        except (TypeError, ValueError):
            result = _unknown(request, "invalid_adapter_outcome")
        _publish(outcome_path, result)
        if _stage_block(request, result):
            break
        inputs[request["output"]] = result["artifact"]
    return inspect_run(directory)


def _unknown(request, reason):
    return {"attempt_id": request["attempt_id"], "status": "unknown", "observed_units": None,
            "artifact": None, "evaluation": None, "reason": reason}


def inspect_run(directory, *, expected_plan_sha256=None, expected_record_sha256=None):
    """Replay a local journal, optionally requiring the selected plan and replayed record."""
    _validate_pin(expected_record_sha256, "record")
    journal, _ = _inspect_run(directory, expected_plan_sha256=expected_plan_sha256)
    if expected_record_sha256 is not None and _sha(journal) != expected_record_sha256:
        raise ValueError("replayed record does not match the supplied pin")
    return journal


def _inspect_run(directory, *, expected_plan_sha256=None):
    _validate_pin(expected_plan_sha256, "plan")
    directory = Path(directory)
    plan = _read(directory / "plan.json")
    _plan(plan)
    if plan["run_id"] != directory.name:
        raise ValueError("run directory does not match the plan")
    digest = _sha(plan)
    if expected_plan_sha256 is not None and digest != expected_plan_sha256:
        raise ValueError("saved plan does not match the supplied pin")
    inputs = dict(plan["inputs"])
    attempts = []
    reconciliations = []
    reasons = _admission(plan)
    entries = {}
    # Read newest slots first so a concurrent writer produces a consistent prefix.
    for stage in reversed(STAGES):
        request_path, outcome_path = _paths(directory, stage)
        resolution = _read(_resolution_path(directory, stage))
        outcome = _read(outcome_path)
        reconciliation = _read(_reconciliation_path(directory, stage))
        entries[stage] = _read(request_path), outcome, reconciliation, resolution
    for stage in STAGES:
        actual, outcome, reconciliation, resolution = entries[stage]
        if reasons or actual is None:
            if any(entry is not None for entry in entries[stage]):
                raise ValueError(f"unexpected journal entry for {stage}")
            if not reasons:
                reasons = ["next_stage_unrecorded"]
            continue
        request = _request(plan, digest, stage, inputs)
        if _encode(actual) != _encode(request):
            raise ValueError(f"journal request mismatch for {stage}")
        attempt = {"request": actual, "outcome": outcome}
        attempts.append(attempt)
        if outcome is not None:
            _outcome(outcome, request)
        if resolution is not None:
            _object(resolution, ("schema", "request_sha256", "initial_outcome_sha256", "evidence", "outcome"),
                    "stage resolution")
            expected = _resolution_record(request, outcome, resolution["outcome"], resolution["evidence"])
            if (_encode(resolution) != _encode(expected)
                    or _read(directory / "coordination.json") != _coordination(digest)
                    or reconciliation is not None):
                raise ValueError(f"resolution does not match the coordinated journal for {stage}")
            attempt["initial_outcome"] = outcome
            outcome = attempt["outcome"] = resolution["outcome"]
            reconciliations.append({"stage": stage, "record": resolution, "outcome_published": True})
        elif reconciliation is not None:
            if (reconciliation.keys() != {"schema", "request_sha256", "evidence", "outcome"}
                    or reconciliation != _reconciliation_record(request, reconciliation["outcome"],
                                                                reconciliation["evidence"])
                    or _read(directory / "coordination.json") != _coordination(digest)):
                raise ValueError(f"reconciliation does not match the journal request for {stage}")
            published = outcome is not None
            if published and _encode(outcome) != _encode(reconciliation["outcome"]):
                raise ValueError(f"reconciled outcome differs from the journal outcome for {stage}")
            reconciliations.append({"stage": stage, "record": reconciliation, "outcome_published": published})
        if outcome is None:
            reasons = ["stage_outcome_unrecorded"]
            continue
        reasons = _stage_block(request, outcome)
        if not reasons:
            inputs[request["output"]] = outcome["artifact"]

    decision, bounds = "hold", None
    if not reasons:
        decision, reasons, bounds = _decision(plan["policy"], attempts)
    return {
        "schema": RECORD,
        "run_id": plan["run_id"],
        "plan_sha256": digest,
        "reserved_units": sum(row["request"]["reserved_units"] for row in attempts),
        "attempts": attempts,
        "decision": decision,
        "reasons": reasons,
        "bounds": bounds,
    }, reconciliations
