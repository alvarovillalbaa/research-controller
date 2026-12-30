"""Local discovery observations only. No job dispatch, inference or provider access."""

import argparse
from datetime import datetime
import fcntl
import json
from pathlib import Path
import shlex
import sys

from . import local, recovery


_METERS = ("seconds", "tokens", "gpu_seconds", "labels", "cost_microusd")
_CONTROLS = ("baseline", "fixed", "hardware", "environment", "data_rights",
             "families", "evaluator", "metrics", "uncertainty", "stopping")
_COMMON = ("policy_sha256", "attempt_id", "state", "at", "operator", "profile", "model", "effort")
_OPEN = ("proposed", "running", "blocked", "unknown")
_TERMINAL = ("failed", "cancelled", "rejected", "equivalent", "inconclusive",
             "candidate", "replicated")


def _interpreter():
    # A launcher alias can change on restart. Keep venv paths even under -S.
    path = Path(sys.executable)
    if sys.prefix != sys.base_prefix or any((p / "pyvenv.cfg").is_file() for p in path.parents[:2]):
        return str(path)
    return str(path.resolve())


def _pin(value):
    if value is None:
        raise ValueError("missing digest")
    local._validate_pin(value, "artifact")


def _meters(values, *, limits=False):
    local._object(values, (*_METERS, "attempts") if limits else _METERS, "resource")
    for key, amount in values.items():
        local._integer(amount, 0, 2**63 - 1, key)


def _validate(policy):
    local._object(policy, ("schema", "track", "thread_id", "run_id", "requested_profile",
                           "controls", "seeds", "actions", "limits", "evaluator_owner"), "policy")
    if policy["schema"] != "research-controller.discovery-policy/v1" or policy["track"] not in ("A", "B"):
        raise ValueError("invalid discovery track or schema")
    for name in ("thread_id", "run_id", "evaluator_owner"):
        local._identifier(policy[name], name)
    if type(policy["requested_profile"]) is not str or not policy["requested_profile"].strip():
        raise ValueError("declare the operator-requested profile")
    local._object(policy["controls"], _CONTROLS, "control")
    for pin in policy["controls"].values():
        _pin(pin)
    _meters(policy["limits"], limits=True)
    for name in ("seeds", "actions"):
        values = policy[name]
        if type(values) is not list or not values:
            raise ValueError(f"missing {name}")
        for value in values:
            if name == "actions":
                local._identifier(value, "action")
            else:
                local._integer(value, 0, 2**32 - 1, "seed")
        if len(set(values)) != len(values):
            raise ValueError(f"duplicate {name}")
    return local._sha(policy)


class _Index:
    """Rebuild the current state from receipts. Only the receipts are persisted."""

    def __init__(self, policy):
        self.policy = policy
        self.policy_pin = self.head = _validate(policy)
        self.remaining = dict(policy["limits"])
        self.attempts = {}
        self.active = None
        self.last = None
        self.count = 0
        self.overruns = set()

    def _propose(self, event):
        local._object(event, (*_COMMON, "parent_id", "idempotency_key", "proposal_sha256", "action",
                              "cohort_sha256", "phase", "reservation"), "proposal")
        if self.active or self.overruns:
            raise ValueError("resolve the active attempt or budget breach first")
        if event["action"] not in self.policy["actions"]:
            raise ValueError("action outside frozen allowance")
        for name in ("proposal_sha256", "cohort_sha256"):
            _pin(event[name])
        local._identifier(event["idempotency_key"], "idempotency key")
        if event["attempt_id"] in self.attempts or any(
                row["idempotency_key"] == event["idempotency_key"] for row in self.attempts.values()):
            raise ValueError("duplicate attempt or idempotency key")
        parent = None
        if event["parent_id"] is not None:
            local._identifier(event["parent_id"], "parent")
            parent = self.attempts.get(event["parent_id"])
            if not parent:
                raise ValueError("unknown parent")
        phase = event["phase"]
        if phase not in ("development", "confirmation", "replication"):
            raise ValueError("unsupported phase")
        if phase != "development":
            prior = "development" if phase == "confirmation" else "confirmation"
            if not parent or parent["state"] != "candidate" or parent["phase"] != prior:
                raise ValueError("missing eligible parent")
            if phase == "confirmation" and (event["operator"] != self.policy["evaluator_owner"]
                                            or event["operator"] == parent["operator"]):
                raise ValueError("confirmation needs the independent evaluator owner")
            if phase == "replication" and event["operator"] in (
                    parent["operator"], self.attempts[parent["parent_id"]]["operator"]):
                raise ValueError("replication needs an independent operator")
        for row in self.attempts.values():
            if (row["cohort_sha256"] == event["cohort_sha256"]
                    and (phase != "development" or row["phase"] != "development")):
                raise ValueError("confirmation and replication cohorts cannot be reused")
        _meters(event["reservation"])
        debit = {**event["reservation"], "attempts": 1}
        if any(debit[key] > value for key, value in self.remaining.items()):
            raise ValueError("reservation exceeds remaining budget")
        self.remaining = {key: value - debit[key] for key, value in self.remaining.items()}
        self.active = event["attempt_id"]
        self.attempts[self.active] = {**event, "usage": None, "job_id": None,
                                      "checkpoint_sha256": None}

    def _observe(self, event):
        local._object(event, (*_COMMON, "job_id", "checkpoint_sha256",
                              "evidence_sha256", "usage", "reason", "next_action"), "observation")
        if event["attempt_id"] != self.active:
            raise ValueError("observation does not belong to the outstanding attempt")
        row = self.attempts[self.active]
        state = event["state"]
        if state not in (*_OPEN[1:], *_TERMINAL) or event["operator"] != row["operator"]:
            raise ValueError("unknown state or changed operator")
        _pin(event["evidence_sha256"])
        for key in ("reason", "next_action"):
            local._identifier(event[key], key)
        if event["job_id"] is not None:
            local._identifier(event["job_id"], "job ID")
        for key in ("model", "effort", "job_id", "profile"):
            value = event[key]
            if row.get(key) is not None and row[key] != value:
                raise ValueError(f"changed {key} on the same attempt")
        if event["job_id"] and any(other["job_id"] == event["job_id"]
                                   for other in self.attempts.values() if other is not row):
            raise ValueError("job ID already observed")
        if state in ("running", "candidate", "replicated") and event["profile"] != self.policy["requested_profile"]:
            raise ValueError("requested profile has not been verified")
        if state == "running" and not event["job_id"]:
            raise ValueError("running observations require the job ID")
        if state in ("candidate", "replicated") and (state == "replicated") != (row["phase"] == "replication"):
            raise ValueError("replication requires its independent phase")
        if event["checkpoint_sha256"] is not None:
            _pin(event["checkpoint_sha256"])
        terminal = state in _TERMINAL
        usage = event["usage"]
        if usage is None:
            if terminal or row["usage"] is not None:
                raise ValueError("preserve cumulative usage before settlement")
        else:
            _meters(usage)
            for name, actual in usage.items():
                previous = (row["usage"] or {}).get(name, 0)
                if actual < previous:
                    raise ValueError("cumulative usage decreased")
                reserved = row["reservation"][name]
                if actual > reserved:
                    self.overruns.add(name)
                # Unknown and blocked attempts keep their unspent reservation.
                new_charge = actual if terminal else max(reserved, actual)
                self.remaining[name] += max(reserved, previous) - new_charge
        row.update(event, checkpoint_sha256=event["checkpoint_sha256"] or row["checkpoint_sha256"])
        if terminal:
            self.active = None

    def advance(self, record):
        local._object(record, ("sequence", "previous_sha256", "event"), "record")
        local._integer(record["sequence"], self.count + 1, self.count + 1, "sequence")
        if record["previous_sha256"] != self.head:
            raise ValueError("stale or broken journal head")
        event = record["event"]
        if type(event) is not dict or event.get("policy_sha256") != self.policy_pin:
            raise ValueError("changed controls or run identity")
        local._identifier(event.get("attempt_id"), "attempt ID")
        local._identifier(event.get("operator"), "operator")
        for key in ("model", "effort"):
            if event.get(key) is not None:
                local._identifier(event[key], key)
        if event.get("profile") is not None and (type(event["profile"]) is not str or not event["profile"].strip()):
            raise ValueError("invalid actual profile")
        timestamp = datetime.fromisoformat(event["at"])
        if timestamp.tzinfo is None or self.last and timestamp < self.last:
            raise ValueError("expected ordered timezone-aware observation times")
        if event.get("state") == "proposed":
            self._propose(event)
        else:
            self._observe(event)
        self.head = local._sha(record)
        self.count += 1
        self.last = timestamp

    def summary(self, directory):
        command = [_interpreter(), "-B", "-m", "research_controller.discovery", "resume",
                   "--workspace", str(directory.parent.absolute()), "--run-id", directory.name, "--head", self.head]
        return {"schema": "research-controller.discovery-index/v1", "policy": self.policy,
                "policy_sha256": self.policy_pin, "head": self.head, "records": self.count,
                "remaining": self.remaining, "overruns": sorted(self.overruns), "active": self.active,
                "attempts": list(self.attempts.values()), "resume_command": shlex.join(command),
                "dispatched": False}


def _locked(directory, *, write):
    # This independent journal has no stage-controller coordination record.
    mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
    return recovery._lease(directory, mode, initializing=True)


def _read(directory):
    policy = local._read(directory / "policy.json")
    index = _Index(policy)
    if policy["run_id"] != directory.name:
        raise ValueError("journal path differs from policy")
    for path in sorted(p for p in directory.iterdir() if p.name.startswith("event-")):
        if path.name != f"event-{index.count + 1:012d}.json":
            raise ValueError("journal sequence gap")
        index.advance(local._read(path))
    return index


def _load(path):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate JSON field")
        return value

    with path.open("rb") as stream:
        raw = stream.read(local.MAX_RECORD_BYTES + 1)
    if len(raw) > local.MAX_RECORD_BYTES:
        raise ValueError("input exceeds journal limit")
    return json.loads(raw, object_pairs_hook=unique)


def _dispatch(args):
    if args.command in ("init", "validate"):
        policy = _load(args.policy)
        index = _Index(policy)
        directory = args.workspace / policy["run_id"]
        if args.command == "init":
            directory.mkdir(mode=0o700, parents=True)
            local._sync_directory(args.workspace)
            with _locked(directory, write=True):
                local._publish(directory / "policy.json", policy)
        if args.command == "validate":
            return {"policy_sha256": index.policy_pin, "valid": True, "dispatched": False}
        return index.summary(directory)
    local._identifier(args.run_id, "run ID")
    directory = args.workspace / args.run_id
    event = _load(args.event) if args.command == "record" else None
    with _locked(directory, write=args.command == "record"):
        index = _read(directory)
        if args.head is not None and index.head != args.head:
            raise ValueError("stale or broken journal head")
        if args.command == "record":
            record = {"event": event, "sequence": index.count + 1, "previous_sha256": args.head}
            index.advance(record)
            if not args.check:
                local._publish(directory / f"event-{index.count:012d}.json", record)
            else:
                return {"valid": True, "head": args.head, "dispatched": False}
        return index.summary(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "init", "record", "resume"):
        sub = commands.add_parser(name)
        sub.add_argument("--workspace", type=Path, default=Path("runs"))
        if name in ("validate", "init"):
            sub.add_argument("policy", type=Path)
        else:
            sub.add_argument("--run-id", required=True)
            sub.add_argument("--head", required=name == "record")
        if name == "record":
            sub.add_argument("event", type=Path)
            sub.add_argument("--check", action="store_true", help="Validate without publishing")
    args = parser.parse_args(argv)
    try:
        result = _dispatch(args)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, recovery.JournalBusy) as exc:
        print(f"discovery: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
