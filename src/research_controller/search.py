"""Run a frozen sequence of development trials against a supplied local adapter."""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic_ns

from . import discovery, local


def _validate(plan):
    local._object(plan, ("schema", "operator", "model", "effort", "profile", "cohort_sha256",
                         "trials"), "search")
    if plan["schema"] != "research-controller.search/v1":
        raise ValueError("invalid search schema")
    for key in ("operator", "model", "effort"):
        local._identifier(plan[key], key)
    discovery._pin(plan["cohort_sha256"])
    if type(plan["profile"]) is not str or not plan["profile"].strip():
        raise ValueError("declare a local profile")
    if type(plan["trials"]) is not list or not 1 <= len(plan["trials"]) <= 128:
        raise ValueError("expected 1 to 128 trials")
    seen = set()
    for trial in plan["trials"]:
        local._object(trial, ("action", "seed", "parameters", "reservation"), "trial")
        local._identifier(trial["action"], "action")
        local._integer(trial["seed"], 0, 2**32 - 1, "seed")
        discovery._meters(trial["reservation"])
        if (trial["reservation"]["seconds"] == 0 or trial["reservation"]["gpu_seconds"]
                or trial["reservation"]["cost_microusd"]):
            raise ValueError("reserve time for an offline CPU trial")
        if type(trial["parameters"]) is not dict:
            raise ValueError("expected trial parameters")
        identity = local._sha([trial["action"], trial["seed"], trial["parameters"]])
        if identity in seen:
            raise ValueError("duplicate trial")
        seen.add(identity)
    return local._sha(plan)


def plan_digest(plan):
    """Use this digest as the discovery policy's stopping control."""
    return _validate(plan)


def _check_policy(plan, policy):
    if (plan["profile"] != policy["requested_profile"] or any(
            t["action"] not in policy["actions"] or t["seed"] not in policy["seeds"] for t in plan["trials"])):
        raise ValueError("profile, action or seed outside policy")


def initialize(workspace, policy, plan):
    """Create one new search journal with its exact trial sequence retained."""
    plan, policy = deepcopy(plan), deepcopy(policy)
    index = discovery._Index(policy)
    if policy["controls"]["stopping"] != plan_digest(plan):
        raise ValueError("unapproved search plan")
    _check_policy(plan, policy)
    workspace = Path(workspace)
    directory = workspace / policy["run_id"]
    directory.mkdir(mode=0o700)
    local._sync_directory(workspace)
    with discovery._locked(directory, write=True):
        local._publish(directory / "search.json", plan)
        local._publish(directory / "policy.json", policy)
    return index.head


def _append(directory, index, **event):
    record = {"previous_sha256": index.head, "sequence": index.count + 1,
              "event": {**event, "at": datetime.now(timezone.utc).isoformat()}}
    index.advance(record)
    local._publish(directory / f"event-{index.count:012d}.json", record)


def _verdict(result, elapsed_ns):
    local._object(result, ("state", "uncontaminated", "complete", "evidence_sha256",
                           "checkpoint_sha256", "tokens", "labels"), "development result")
    if result["state"] not in ("failed", "cancelled", "rejected", "inconclusive", "equivalent", "candidate"):
        raise ValueError("expected a development verdict")
    for key in ("complete", "uncontaminated"):
        if type(result[key]) is not bool:
            raise ValueError("expected explicit coverage and contamination checks")
    discovery._pin(result["evidence_sha256"])
    local._validate_pin(result["checkpoint_sha256"], "checkpoint")
    usage = {"seconds": (elapsed_ns + 999999999) // 10**9, "cost_microusd": 0, "gpu_seconds": 0,
             "tokens": result["tokens"], "labels": result["labels"]}
    discovery._meters(usage)
    state = result["state"]
    reason = "adapter-verdict"
    if state not in ("failed", "cancelled"):
        if not result["uncontaminated"]:
            state, reason = "rejected", "contamination"
        elif not result["complete"]:
            state, reason = "inconclusive", "incomplete"
    return dict(state=state, usage=usage, reason=reason, evidence_sha256=result["evidence_sha256"],
                checkpoint_sha256=result["checkpoint_sha256"])


def run(directory, plan, *, expected_head, evaluate, stop_after=None):
    """Continue an initialized discovery journal. The adapter owns scoring and evidence."""
    directory = Path(directory)
    plan = deepcopy(plan)
    pin = _validate(plan)
    if stop_after is not None:
        local._integer(stop_after, 1, 128, "stop_after")
    if not callable(evaluate):
        raise ValueError("supply a local evaluation adapter")
    with discovery._locked(directory, write=True):
        index = discovery._read(directory)
        policy = index.policy
        if expected_head != index.head or policy["controls"]["stopping"] != pin:
            raise ValueError("stale journal head or changed search")
        _check_policy(plan, policy)
        retained = local._read(directory / "search.json")
        if retained is not None and local._sha(retained) != pin:
            raise ValueError("retained search plan changed")
        if index.active:
            raise ValueError("reconcile the outstanding attempt before dispatch")

        def report(reason):
            return {"reason": reason, "invoked": invoked, "journal": index.summary(directory)}

        def trial_id(position):
            return local._sha([index.policy_pin, pin, position])

        invoked = 0
        for position, row in enumerate(index.attempts.values()):
            if (position >= len(plan["trials"]) or row["attempt_id"] != trial_id(position)
                    or row["proposal_sha256"] != local._sha(plan["trials"][position])
                    or row["phase"] != "development" or row["cohort_sha256"] != plan["cohort_sha256"]
                    or row["operator"] != plan["operator"]):
                raise ValueError("history is outside this search")
            if row["state"] == "candidate" and not index.overruns:
                return report("candidate")
        if index.overruns:
            return report("overrun")

        for position in range(len(index.attempts), len(plan["trials"])):
            trial = plan["trials"][position]
            identity = trial_id(position)
            debit = {**trial["reservation"], "attempts": 1}
            if any(value > index.remaining[key] for key, value in debit.items()):
                return report("budget")
            common = {key: plan[key] for key in ("operator", "model", "effort", "profile")}
            common.update(attempt_id=identity, policy_sha256=index.policy_pin)
            proposal = local._sha(trial)
            _append(directory, index, **common, state="proposed", phase="development",
                    proposal_sha256=proposal, cohort_sha256=plan["cohort_sha256"],
                    parent_id=None, idempotency_key=identity, action=trial["action"],
                    reservation=trial["reservation"])
            _append(directory, index, **common, state="running", job_id=identity,
                    evidence_sha256=proposal, checkpoint_sha256=None, usage=None,
                    reason="local-invocation", next_action="observe")
            invoked += 1
            start = monotonic_ns()
            try:
                result = evaluate(deepcopy(trial), identity)
                verdict = _verdict(result, monotonic_ns() - start)
            except Exception as error:
                # The adapter might have written a result. Its usage cannot be inferred.
                failure = {"attempt_id": identity, "exception": type(error).__name__}
                local._publish(directory / f"failure-{identity}.json", failure)
                _append(directory, index, **common, state="unknown", job_id=identity,
                        evidence_sha256=local._sha(failure), usage=None, checkpoint_sha256=None,
                        reason="adapter-error", next_action="reconcile")
                raise
            if any(value > trial["reservation"][key] for key, value in verdict["usage"].items()):
                verdict.update(state="failed", reason="reservation-overrun")
            state = verdict["state"]
            action = {"candidate": "independent-review", "cancelled": "review-cancellation",
                      "failed": "review-failure"}.get(state, "next-trial")
            _append(directory, index, **common, **verdict, job_id=identity, next_action=action)
            if index.overruns:
                return report("overrun")
            if state in ("candidate", "cancelled", "failed"):
                return report(state)
            if stop_after == invoked:
                return report("checkpoint")
        return report("exhausted")
