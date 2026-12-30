"""Exercise an offline ledger of invented observations on temporary storage."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from research_controller import discovery, local


def meters(seconds=10):
    return {"seconds": seconds, "labels": 0, "tokens": 0, "gpu_seconds": 0, "cost_microusd": 0}


def policy(track="A"):
    return {
        "schema": "research-controller.discovery-policy/v1", "run_id": "fixture",
        "track": track, "thread_id": "thread-" + track, "requested_profile": "fixture profile",
        "controls": {name: local._sha(name) for name in discovery._CONTROLS},
        "seeds": [1, 2, 3], "evaluator_owner": "reviewer", "actions": ["arithmetic"],
        "limits": {**meters(30), "attempts": 4},
    }


class ObservationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.directory = self.root / "fixture"
        self.policy = policy()
        self.policy_file = self.root / "policy.json"
        self.event_file = self.root / "event.json"
        self.pin = self.head = None

    def cli(self, command, *args, error=None):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = discovery.main([command, "--workspace", str(self.root), *map(str, args)])
        if error:
            self.assertEqual(code, 2)
            self.assertIn(error, err.getvalue())
            self.assertFalse(out.getvalue())
            return
        self.assertEqual(code, 0, err.getvalue())
        result = json.loads(out.getvalue())
        self.assertFalse(result["dispatched"])
        return result

    def start(self):
        self.policy_file.write_text(json.dumps(self.policy))
        index = self.cli("init", self.policy_file)
        self.pin = self.head = index["head"]
        return index

    def record(self, state, attempt="one", *, error=None, check=False, **changes):
        event = {"policy_sha256": self.pin, "attempt_id": attempt, "state": state,
                 "at": "2026-01-01T00:00:00Z", "operator": "fixture-author",
                 "profile": "fixture profile", "model": None, "effort": None}
        if state == "proposed":
            event.update(parent_id=None, idempotency_key="key-" + attempt, action="arithmetic",
                         phase="development", proposal_sha256=local._sha(attempt),
                         cohort_sha256=local._sha("development"), reservation=meters())
        else:
            event.update(job_id="job-" + attempt, checkpoint_sha256=None, usage=meters(2),
                         evidence_sha256=local._sha(state), reason="example", next_action="inspect")
        self.event_file.write_text(json.dumps({**event, **changes}))
        row = self.cli("record", self.event_file, "--run-id", "fixture", "--head", self.head,
                       *(["--check"] if check else []), error=error)
        if row:
            self.head = row["head"]
        return row

    def test_validate_only_and_check_before_append(self):
        self.policy_file.write_text(json.dumps(self.policy))
        self.assertTrue(self.cli("validate", self.policy_file)["valid"])
        self.assertFalse(self.directory.exists())
        index = self.start()
        self.record("proposed", check=True)
        self.assertEqual(index, self.cli("resume", "--run-id", "fixture"))
        self.cli("init", self.policy_file, error="File exists")
        self.policy_file.write_text('{"run_id":"A","run_id":"B"}')
        self.cli("validate", self.policy_file, error="duplicate JSON")

    def test_interpreter_alias_is_stable_without_escaping_a_virtual_environment(self):
        executable = self.root / "python-real"
        executable.touch()
        launcher = self.root / "bin" / "python"
        launcher.parent.mkdir()
        launcher.symlink_to(executable)
        with patch.object(discovery.sys, "executable", str(launcher)), \
                patch.object(discovery.sys, "prefix", discovery.sys.base_prefix):
            self.assertEqual(discovery._interpreter(), str(executable.resolve()))
            (self.root / "pyvenv.cfg").touch()
            self.assertEqual(discovery._interpreter(), str(launcher))

    def test_blocked_unknown_and_independent_process_readback(self):
        self.policy = policy("B")
        self.start()
        self.record("proposed", profile=None)
        self.record("blocked", job_id=None, profile=None, usage=None, reason="unavailable")
        self.record("running", profile="different", error="profile")
        self.record("unknown", job_id=None, usage=None)
        self.record("proposed", "two", error="active attempt")
        self.record("running", checkpoint_sha256=local._sha("checkpoint"))
        self.record("unknown", job_id="other", error="changed job_id")
        self.record("unknown", usage=meters(1), error="decreased")
        self.record("rejected", usage=None, error="cumulative usage")
        final = self.record("rejected", usage=meters(4))
        self.assertEqual(final["attempts"][0]["checkpoint_sha256"], local._sha("checkpoint"))
        self.assertEqual(final["remaining"], {**meters(26), "attempts": 3})
        self.assertIsNone(final["active"])
        process = subprocess.run(shlex.split(final["resume_command"]), capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout), final)
        self.assertEqual(local._read(self.directory / "event-000000000002.json")["event"]["reason"],
                         "unavailable")

    def test_closed_attempt_duplicate_job_and_unchangeable_controls(self):
        self.start()
        self.record("proposed", action="other", error="allowance")
        self.record("proposed", controls={}, error="proposal fields")
        self.record("proposed", policy_sha256="b" * 64, error="controls")
        self.record("proposed")
        self.record("cancelled")
        self.record("cancelled", error="outstanding")
        self.record("proposed", error="duplicate")
        self.record("proposed", "two", idempotency_key="key-one", error="duplicate")
        self.record("proposed", "two", parent_id="one")
        self.record("running", "two", job_id="job-one", error="already observed")
        self.record("running", "two", at="2025-01-01T00:00:00Z", error="ordered")
        result = self.record("equivalent", "two")
        self.assertEqual([row["state"] for row in result["attempts"]], ["cancelled", "equivalent"])

    def test_reservation_remaining_and_overrun(self):
        self.start()
        self.record("proposed", reservation=meters(31), error="exceeds")
        self.record("proposed", reservation={**meters(), "labels": 1}, error="exceeds")
        self.record("proposed", reservation={**meters(), "seconds": True}, error="invalid")
        self.record("proposed")
        pending = self.record("unknown", usage=meters(3))
        self.assertEqual(pending["remaining"]["seconds"], 20)
        end = self.record("failed", usage=meters(12))
        self.assertEqual(end["overruns"], ["seconds"])
        self.assertEqual(end["remaining"]["seconds"], 18)
        self.record("proposed", "two", error="budget breach")

    def test_failed_attempts_still_count(self):
        self.policy["limits"]["attempts"] = 1
        self.start()
        self.record("proposed")
        self.record("inconclusive")
        self.record("proposed", "two", error="exceeds")

    def test_cohort_quarantine_and_replication_lineage(self):
        self.start()
        self.record("proposed")
        self.record("replicated", error="replication")
        self.record("candidate")
        options = {"phase": "confirmation", "parent_id": "one", "operator": "reviewer"}
        self.record("proposed", "two", error="evaluator owner",
                    **{**options, "operator": "fixture-author"})
        self.record("proposed", "two", error="cohorts", **options)
        self.record("proposed", "two", cohort_sha256=local._sha("holdout"), **options)
        self.record("candidate", "two", operator="reviewer")
        self.record("proposed", "three", cohort_sha256=local._sha("holdout"), error="cohorts")
        third = {"phase": "replication", "parent_id": "two", "cohort_sha256": local._sha("fresh")}
        self.record("proposed", "three", error="independent", **third)
        self.record("proposed", "three", operator="other", **third)
        final = self.record("replicated", "three", operator="other")
        self.assertEqual(final["attempts"][-1]["phase"], "replication")

    def test_conflicting_writer_and_sequence_gap(self):
        self.start()
        with discovery._locked(self.directory, write=True):
            self.record("proposed", error="busy")
        self.record("proposed")
        self.record("failed")
        (self.directory / "event-000000000001.json").rename(self.directory / "moved.json")
        self.cli("resume", "--run-id", "fixture", error="sequence gap")

    def test_stale_writers_and_changed_historical_evidence(self):
        self.start()
        self.record("proposed")
        current = self.head
        self.head = self.pin
        self.record("failed", error="stale")
        self.head = current
        self.record("rejected")
        self.cli("resume", "--run-id", "fixture", "--head", current, error="stale")
        path = self.directory / "event-000000000001.json"
        changed = local._read(path)
        changed["event"]["proposal_sha256"] = local._sha("changed")
        path.write_bytes(local._encode(changed))
        self.cli("resume", "--run-id", "fixture", error="broken")
