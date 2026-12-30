"""Coordinate local controller writers and accept explicit external stage evidence."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path

from . import local


_REPORT = "research-controller.coordinated-run/v1"


class JournalBusy(RuntimeError):
    """Another coordinated reader or writer currently holds the required lock."""


@contextmanager
def _lease(directory, operation=fcntl.LOCK_EX, *, initializing=False):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # A new directory is visible before its creator takes the first lock.
        if not initializing and not (directory / "coordination.json").is_file():
            if (directory / "plan.json").is_file():
                # Preserve replay diagnostics for retained, damaged journals.
                local.inspect_run(directory)
            raise ValueError("journal lacks a matching coordinated-mode record")
        try:
            fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise JournalBusy("coordinated journal is busy") from error
        yield
    finally:
        os.close(descriptor)


def _snapshot(directory, *, expected_plan_sha256=None):
    journal, reconciliations = local._inspect_run(directory, expected_plan_sha256=expected_plan_sha256)
    if local._read(directory / "coordination.json") != local._coordination(journal["plan_sha256"]):
        raise ValueError("journal lacks a matching coordinated-mode record")
    return {"schema": _REPORT, "journal": journal, "reconciliations": reconciliations}


def inspect(directory, *, expected_plan_sha256=None, expected_report_sha256=None):
    """Replay a coordinated report, optionally requiring the selected plan and report."""
    local._validate_pin(expected_report_sha256, "report")
    directory = Path(directory)
    with _lease(directory, fcntl.LOCK_SH):
        report = _snapshot(directory, expected_plan_sha256=expected_plan_sha256)
        if expected_report_sha256 is not None and local._sha(report) != expected_report_sha256:
            raise ValueError("replayed report does not match the supplied pin")
        return report


def _adapters(adapters, stages):
    local._object(adapters, stages, "adapter")
    if any(not callable(adapter) for adapter in adapters.values()):
        raise ValueError("adapters must be callable")
    return dict(adapters)


def _drive(directory, plan, digest, inputs, adapters):
    for stage in local.STAGES:
        if stage not in adapters:
            continue
        request = local._request(plan, digest, stage, inputs)
        request_path, outcome_path = local._paths(directory, stage)
        local._publish(request_path, request)
        try:
            outcome = adapters[stage](json.loads(local._encode(request)))
        except Exception:
            outcome = local._unknown(request, "adapter_raised")
        try:
            local._outcome(outcome, request)
            outcome = json.loads(local._encode(outcome))
        except (TypeError, ValueError):
            outcome = local._unknown(request, "invalid_adapter_outcome")
        local._publish(outcome_path, outcome)
        if local._stage_block(request, outcome):
            break
        inputs[request["output"]] = outcome["artifact"]
    return _snapshot(directory)


def run(plan, adapters, workspace):
    """Start an exclusive coordinated run with the existing plan and stage protocol."""
    local._plan(plan)
    plan = json.loads(local._encode(plan))
    adapters = _adapters(adapters, local.STAGES)
    workspace = Path(workspace)
    directory = workspace / plan["run_id"]
    directory.mkdir(mode=0o700)
    local._sync_directory(workspace)
    with _lease(directory, initializing=True):
        digest = local._sha(plan)
        local._publish(directory / "plan.json", plan)
        local._publish(directory / "coordination.json", local._coordination(digest))
        if local._admission(plan):
            return _snapshot(directory)
        return _drive(directory, plan, digest, dict(plan["inputs"]), adapters)


def reconcile(directory, stage, *, expected_request_sha256, outcome, evidence):
    """Record caller-verified evidence for the exact outstanding stage; do not dispatch work."""
    directory = Path(directory)
    with _lease(directory):
        state = _snapshot(directory)
        attempts = state["journal"]["attempts"]
        attempt = next((entry for entry in attempts if entry["request"]["stage"] == stage), None)
        if attempt is None or local._sha(attempt["request"]) != expected_request_sha256:
            raise ValueError("saved stage request does not match the supplied pin")
        request = attempt["request"]
        initial = attempt.get("initial_outcome", attempt["outcome"])
        if initial is not None and initial["status"] == "unknown":
            path = local._resolution_path(directory, stage)
            record = json.loads(local._encode(local._resolution_record(request, initial, outcome, evidence)))
            saved = local._read(path)
            if saved is not None:
                if local._encode(saved) != local._encode(record):
                    raise ValueError("resolution conflicts with the recorded evidence or outcome")
                local._sync_directory(directory)
                return state
            if attempts[-1] != attempt:
                raise ValueError("stage is not the outstanding journal request")
            local._publish(path, record)
            return _snapshot(directory)
        record = json.loads(local._encode(local._reconciliation_record(request, outcome, evidence)))
        path = local._reconciliation_path(directory, stage)
        saved = local._read(path)
        if saved is not None:
            if local._encode(saved) != local._encode(record):
                raise ValueError("reconciliation conflicts with the recorded evidence or outcome")
            # An earlier publication can leave a visible record after its directory sync fails.
            local._sync_directory(directory)
        if attempt["outcome"] is not None:
            if saved is None:
                raise ValueError("stage already has a directly recorded outcome")
            return state
        if attempts[-1] != attempt or state["journal"]["reasons"] != ["stage_outcome_unrecorded"]:
            raise ValueError("stage is not the outstanding journal request")
        if saved is None:
            local._publish(path, record)
        _, outcome_path = local._paths(directory, stage)
        local._publish(outcome_path, record["outcome"])
        return _snapshot(directory)


def resume(directory, *, expected_plan_sha256, adapters):
    """Continue a completed prefix with explicitly supplied adapters for its unrequested stages."""
    if expected_plan_sha256 is None:
        raise ValueError("saved plan does not match the supplied pin")
    directory = Path(directory)
    with _lease(directory):
        journal = _snapshot(directory, expected_plan_sha256=expected_plan_sha256)["journal"]
        if journal["reasons"] != ["next_stage_unrecorded"]:
            raise ValueError("journal has no continuable completed prefix")
        attempts = journal["attempts"]
        if any(entry["outcome"]["observed_units"] is None for entry in attempts):
            raise ValueError("continuation requires observed units for every prior stage")
        stages = tuple(local.STAGES)[len(attempts):]
        adapters = _adapters(adapters, stages)
        plan = local._read(directory / "plan.json")
        inputs = dict(plan["inputs"])
        for entry in attempts:
            inputs[entry["request"]["output"]] = entry["outcome"]["artifact"]
        return _drive(directory, plan, expected_plan_sha256, inputs, adapters)
