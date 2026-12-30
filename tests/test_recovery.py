"""T2 coordinated local journals, caller-verified receipts and interruption boundaries."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from research_controller import inspect_run, local, recovery
from test_local import artifact, completed, plan


class Interrupted(BaseException):
    pass


class CoordinatedTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.plan = plan()
        self.root = self.workspace / self.plan["run_id"]
        self.calls = []

    def adapter(self, request):
        self.calls.append(request["stage"])
        return completed(request)

    def leave_pending(self, stage="prepare"):
        def interrupted(request):
            self.calls.append(request["stage"])
            if request["stage"] == stage:
                raise Interrupted()
            return completed(request)

        with self.assertRaises(Interrupted):
            recovery.run(self.plan, dict.fromkeys(local.STAGES, interrupted), self.workspace)
        journal = inspect_run(self.root)
        self.assertEqual(journal["reasons"], ["stage_outcome_unrecorded"])
        request = journal["attempts"][-1]["request"]
        self.assertEqual(request["stage"], stage)
        return request

    def leave_unknown(self, stage="prepare", units=None):
        def adapter(request):
            if request["stage"] != stage:
                return self.adapter(request)
            self.calls.append(stage)
            if units is None:
                raise TimeoutError("fixture did not observe the job exit")
            return {**local._unknown(request, "observation_timed_out"), "observed_units": units}

        journal = recovery.run(self.plan, dict.fromkeys(local.STAGES, adapter), self.workspace)["journal"]
        attempt = journal["attempts"][-1]
        self.assertEqual(attempt["outcome"]["status"], "unknown")
        self.assertEqual(attempt["request"]["stage"], stage)
        return attempt

    def reconcile(self, request, **overrides):
        options = {"expected_request_sha256": local._sha(request), "outcome": completed(request),
                   "evidence": artifact("external-receipt")}
        return recovery.reconcile(self.root, request["stage"], **{**options, **overrides})

    def resume(self, stage_names, **overrides):
        options = {"expected_plan_sha256": local._sha(self.plan), "adapters": dict.fromkeys(stage_names, self.adapter)}
        return recovery.resume(self.root, **{**options, **overrides})

    def test_coordinated_run_uses_the_regular_contract_and_admission(self):
        state = recovery.run(self.plan, dict.fromkeys(local.STAGES, self.adapter), self.workspace)
        self.assertEqual(state["reconciliations"], [])
        self.assertEqual(state["journal"], inspect_run(self.root))
        self.assertEqual(state["journal"]["decision"], "propose_promotion")
        self.assertEqual(self.calls, list(local.STAGES))
        limited = dict(self.plan, run_id="limited", limits={"attempts": 3, "units": 7})
        state = recovery.run(limited, dict.fromkeys(local.STAGES, self.adapter), self.workspace)
        self.assertEqual(state["journal"]["reasons"], ["attempt_limit", "reservation_limit"])
        self.assertEqual(self.calls, list(local.STAGES))

    def test_coordinated_inspection_and_resume_share_early_plan_pin(self):
        request = self.leave_pending()
        state = self.reconcile(request)
        path = self.root / "plan.json"
        pin = local._sha(self.plan)
        self.assertEqual(state, recovery.inspect(self.root, expected_plan_sha256=pin))
        for operation in (
            lambda: recovery.inspect(self.root, expected_plan_sha256="0" * 64),
            lambda: self.resume(("verify", "train", "evaluate"), expected_plan_sha256="0" * 64),
        ):
            with patch.object(local, "_read", wraps=local._read) as read:
                with self.assertRaisesRegex(ValueError, "saved plan does not match the supplied pin"):
                    operation()
                read.assert_called_once_with(path)
        with self.assertRaisesRegex(ValueError, "supplied pin"):
            self.resume(("verify", "train", "evaluate"), expected_plan_sha256=None)
        self.assertEqual(recovery.inspect(self.root, expected_plan_sha256=pin), state)
        self.assertEqual(self.calls, ["prepare"])

    def test_report_pin_includes_reconciliation_provenance(self):
        request = self.leave_pending()
        accepted = self.reconcile(request)
        plan_pin = accepted["journal"]["plan_sha256"]
        report_pin = local._sha(accepted)
        self.assertEqual(recovery.inspect(self.root, expected_plan_sha256=plan_pin,
                                          expected_report_sha256=report_pin), accepted)
        path = local._reconciliation_path(self.root, "prepare")
        original = path.read_bytes()
        record = json.loads(original)
        record["evidence"] = artifact("different-external-receipt")
        path.write_bytes(local._encode(record))
        alternate = recovery.inspect(self.root, expected_plan_sha256=plan_pin)
        self.assertNotEqual(alternate, accepted)
        self.assertEqual(alternate["journal"], accepted["journal"])
        self.assertEqual(inspect_run(self.root, expected_record_sha256=local._sha(accepted["journal"])),
                         accepted["journal"])
        with self.assertRaisesRegex(ValueError, "replayed report does not match the supplied pin"):
            recovery.inspect(self.root, expected_plan_sha256=plan_pin, expected_report_sha256=report_pin)
        path.write_bytes(original)
        self.assertEqual(recovery.inspect(self.root, expected_report_sha256=report_pin), accepted)
        self.assertEqual(self.calls, ["prepare"])

    def test_report_pin_selects_one_prefix_and_validates_before_locking(self):
        request = self.leave_pending()
        prefix = recovery.inspect(self.root)
        prefix_pin = local._sha(prefix)
        self.assertEqual(recovery.inspect(self.root, expected_report_sha256=prefix_pin), prefix)
        with patch.object(recovery, "_lease") as lease:
            with self.assertRaisesRegex(ValueError, "expected report SHA-256"):
                recovery.inspect(self.root, expected_report_sha256=" " * 64)
            lease.assert_not_called()
        self.reconcile(request)
        with self.assertRaisesRegex(ValueError, "replayed report does not match the supplied pin"):
            recovery.inspect(self.root, expected_report_sha256=prefix_pin)
        self.assertEqual(self.calls, ["prepare"])

    def test_recovery_operations_cannot_lock_an_unpublished_journal(self):
        sync, publish = local._sync_directory, local._publish
        plan_sha256 = local._sha(self.plan)
        request = local._request(self.plan, plan_sha256, "prepare", self.plan["inputs"])
        operations = (lambda: recovery.inspect(self.root), lambda: self.reconcile(request),
                      lambda: self.resume(tuple(local.STAGES)))

        def check_provisional_directory():
            self.assertTrue(self.root.is_dir())
            self.assertFalse((self.root / "coordination.json").exists())
            with patch.object(recovery.fcntl, "flock", wraps=recovery.fcntl.flock) as lock:
                for operation in operations:
                    with self.assertRaises(ValueError):
                        operation()
                lock.assert_not_called()
            self.assertEqual(self.calls, [])

        def sync_directory(path):
            sync(path)
            if path == self.workspace:
                self.assertFalse((self.root / "plan.json").exists())
                check_provisional_directory()

        def publish_record(path, value):
            if path.name == "coordination.json":
                self.assertTrue((self.root / "plan.json").is_file())
                check_provisional_directory()
            publish(path, value)

        with patch.object(local, "_sync_directory", sync_directory), patch.object(local, "_publish", publish_record):
            state = recovery.run(self.plan, dict.fromkeys(local.STAGES, self.adapter), self.workspace)
        self.assertEqual(state["journal"]["decision"], "propose_promotion")
        self.assertEqual(state, recovery.inspect(self.root))
        self.assertEqual(self.calls, list(local.STAGES))

    def test_active_writer_blocks_reconciliation_and_continuation(self):
        arrived, release = Event(), Event()
        result = []

        def pause(request):
            if request["stage"] == "prepare":
                arrived.set()
                if not release.wait(5):
                    raise TimeoutError("authored gate did not release")
            return self.adapter(request)

        writer = Thread(target=lambda: result.append(
            recovery.run(self.plan, dict.fromkeys(local.STAGES, pause), self.workspace)))
        writer.start()
        try:
            self.assertTrue(arrived.wait(5))
            request = inspect_run(self.root)["attempts"][0]["request"]
            for operation in (lambda: self.reconcile(request), lambda: self.resume(tuple(local.STAGES)[1:]),
                              lambda: recovery.inspect(self.root)):
                with self.assertRaises(recovery.JournalBusy):
                    operation()
            self.assertFalse((self.root / "prepare-reconciliation.json").exists())
        finally:
            release.set()
            writer.join(5)
        self.assertFalse(writer.is_alive())
        self.assertEqual(result[0]["journal"]["decision"], "propose_promotion")

    def test_process_loss_reconciles_exactly_once_and_resumes_only_the_suffix(self):
        code = """import json, os, sys
from research_controller import recovery
plan = json.loads(sys.argv[1])
def adapter(stage):
    if stage["stage"] == "verify":
        os._exit(17)
    return {"attempt_id": stage["attempt_id"], "status": "completed", "reason": None,
            "observed_units": 2, "evaluation": None,
            "artifact": {"uri": "fixture:prepared", "sha256": "a" * 64}}
recovery.run(plan, dict.fromkeys(plan["reservation"], adapter), sys.argv[2])
"""
        proc = subprocess.run([sys.executable, "-B", "-c", code, json.dumps(self.plan), str(self.workspace)],
                              capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 17, proc.stderr)
        request = inspect_run(self.root)["attempts"][-1]["request"]
        request_path = self.root / "verify-request.json"
        original = request_path.read_bytes()
        decision = self.reconcile(request)
        self.assertEqual(decision["journal"]["reasons"], ["next_stage_unrecorded"])
        self.assertEqual(self.calls, [])
        self.assertEqual(original, request_path.read_bytes())
        self.assertFalse((self.root / "train-request.json").exists())
        self.assertEqual(self.reconcile(request), decision)
        self.assertTrue(decision["reconciliations"][0]["outcome_published"])
        final = self.resume(("train", "evaluate"))
        self.assertEqual(self.calls, ["train", "evaluate"])
        self.assertEqual(final["journal"]["decision"], "propose_promotion")
        self.assertEqual(final["journal"]["bounds"]["observed_units"], 8)
        train = final["journal"]["attempts"][2]["request"]
        self.assertEqual(train["inputs"]["verified_data"], completed(request)["artifact"])
        self.assertEqual(self.reconcile(request), final)
        with self.assertRaisesRegex(ValueError, "no continuable"):
            self.resume(())

    def test_retry_repairs_interruption_between_receipt_and_outcome(self):
        request = self.leave_pending()
        publish = local._publish

        def lose_projection(path, value):
            if path.name == "prepare-outcome.json":
                raise OSError("authored interruption before outcome publication")
            publish(path, value)

        with patch.object(local, "_publish", side_effect=lose_projection):
            with self.assertRaisesRegex(OSError, "authored interruption"):
                self.reconcile(request)
        evidence_file = self.root / "prepare-reconciliation.json"
        saved = evidence_file.read_bytes()
        snapshot = recovery.inspect(self.root)
        self.assertFalse(snapshot["reconciliations"][0]["outcome_published"])
        self.assertIsNone(snapshot["journal"]["attempts"][0]["outcome"])
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.reconcile(request, evidence=artifact("another-evidence-file"))
        with self.assertRaisesRegex(ValueError, "no continuable"):
            self.resume(tuple(local.STAGES)[1:])
        repaired = self.reconcile(request)
        self.assertTrue(repaired["reconciliations"][0]["outcome_published"])
        self.assertEqual(evidence_file.read_bytes(), saved)
        self.assertEqual(self.calls, ["prepare"])

    def test_retry_syncs_retained_evidence_before_linking_the_outcome(self):
        request = self.leave_pending()
        evidence_path = self.root / "prepare-reconciliation.json"
        outcome_path = self.root / "prepare-outcome.json"

        def fail_evidence_sync(path):
            self.assertEqual(path, self.root)
            self.assertTrue(evidence_path.is_file())
            self.assertFalse(outcome_path.exists())
            raise OSError("evidence directory sync failed")

        with patch.object(local, "_sync_directory", fail_evidence_sync):
            with self.assertRaisesRegex(OSError, "evidence directory sync failed"):
                self.reconcile(request)
            saved = evidence_path.read_bytes()
            with self.assertRaisesRegex(OSError, "evidence directory sync failed"):
                self.reconcile(request)

        state = recovery.inspect(self.root)
        self.assertFalse(state["reconciliations"][0]["outcome_published"])
        self.assertIsNone(state["journal"]["attempts"][0]["outcome"])
        self.assertTrue(self.reconcile(request)["reconciliations"][0]["outcome_published"])
        self.assertEqual(evidence_path.read_bytes(), saved)
        self.assertEqual(self.calls, ["prepare"])

    def test_retry_syncs_the_visible_outcome_before_returning_success(self):
        request = self.leave_pending()
        outcome_path = self.root / "prepare-outcome.json"
        evidence_path = self.root / "prepare-reconciliation.json"
        sync_directory = local._sync_directory

        def fail_outcome_sync(path):
            self.assertEqual(path, self.root)
            if outcome_path.exists():
                raise OSError("outcome directory sync failed")
            sync_directory(path)

        with patch.object(local, "_sync_directory", fail_outcome_sync):
            with self.assertRaisesRegex(OSError, "outcome directory sync failed"):
                self.reconcile(request)
            saved = [path.read_bytes() for path in (evidence_path, outcome_path)]
            with self.assertRaisesRegex(OSError, "outcome directory sync failed"):
                self.reconcile(request)

        with patch.object(local, "_sync_directory", wraps=sync_directory) as sync:
            state = self.reconcile(request)
            sync.assert_called_once_with(self.root)
        self.assertEqual(state, recovery.inspect(self.root))
        self.assertEqual([path.read_bytes() for path in (evidence_path, outcome_path)], saved)
        self.assertEqual(self.calls, ["prepare"])

    def test_competing_reconciler_can_neither_publish_nor_overwrite(self):
        request = self.leave_pending()
        arrived, release = Event(), Event()
        publish = local._publish

        def gated(path, value):
            if path.name == "prepare-outcome.json":
                arrived.set()
                if not release.wait(5):
                    raise TimeoutError("authored gate did not release")
            publish(path, value)

        result = []
        with patch.object(local, "_publish", side_effect=gated):
            writer = Thread(target=lambda: result.append(self.reconcile(request)))
            writer.start()
            try:
                self.assertTrue(arrived.wait(5))
                with self.assertRaises(recovery.JournalBusy):
                    self.reconcile(request, evidence=artifact("conflicting-receipt"))
            finally:
                release.set()
                writer.join(5)
        self.assertFalse(writer.is_alive())
        self.assertEqual(len(result), 1)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.reconcile(request, evidence=artifact("conflicting-receipt"))

    def test_wrong_pins_unknown_observations_and_bad_evidence_are_read_only(self):
        request = self.leave_pending()
        checks = (
            ({"expected_request_sha256": "f" * 64}, "supplied pin"),
            ({"outcome": dict(completed(request), attempt_id="wrong")}, "different attempt"),
            ({"outcome": dict(completed(request), status="unknown", reason="incomplete")}, "terminal"),
            ({"evidence": dict(artifact("bad"), sha256="changed")}, "digest"),
        )
        for options, error in checks:
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, error):
                self.reconcile(request, **options)
        self.assertEqual(recovery.inspect(self.root)["reconciliations"], [])
        self.reconcile(request)
        with self.assertRaisesRegex(ValueError, "supplied pin"):
            self.resume(tuple(local.STAGES)[1:], expected_plan_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "invalid adapter"):
            self.resume(tuple(local.STAGES))
        self.assertEqual(self.calls, ["prepare"])
        self.assertFalse((self.root / "verify-request.json").exists())

    def test_reconciled_failed_cancelled_overrun_and_unknown_units_block_resume(self):
        cases = (
            ("failed", 1, "prepare_failed", "no continuable"),
            ("cancelled", 1, "prepare_cancelled", "no continuable"),
            ("completed", 3, "stage_reservation_exceeded", "no continuable"),
            ("completed", None, "next_stage_unrecorded", "observed units"),
        )
        for index, (status, units, reason, error) in enumerate(cases):
            self.plan["run_id"] = f"run-{index}"
            self.root = self.workspace / self.plan["run_id"]
            self.calls.clear()
            request = self.leave_pending()
            outcome = dict(completed(request), status=status, observed_units=units,
                           reason=None if status == "completed" else "external-terminal")
            view = self.reconcile(request, outcome=outcome)
            self.assertEqual(view["journal"]["reasons"], [reason])
            with self.assertRaisesRegex(ValueError, error):
                self.resume(tuple(local.STAGES)[1:])
            self.assertEqual(self.calls, ["prepare"])

    def test_interrupted_resumed_adapter_requires_its_own_reconciliation(self):
        first = self.leave_pending()
        self.reconcile(first)
        adapter = self.adapter

        def again(request):
            if request["stage"] == "verify":
                raise Interrupted()
            return adapter(request)

        with self.assertRaises(Interrupted):
            self.resume((), adapters=dict.fromkeys(tuple(local.STAGES)[1:], again))
        with self.assertRaisesRegex(ValueError, "no continuable"):
            self.resume(("train", "evaluate"))
        current = recovery.inspect(self.root)["journal"]["attempts"][-1]["request"]
        self.assertEqual(current["stage"], "verify")
        self.reconcile(current)
        result = self.resume(("train", "evaluate"))
        self.assertEqual(self.calls, ["prepare", "train", "evaluate"])
        self.assertEqual([row["stage"] for row in result["reconciliations"]], ["prepare", "verify"])

    def test_v1_and_direct_outcomes_cannot_be_replaced(self):
        legacy = dict(self.plan, run_id="legacy")
        local.run(legacy, dict.fromkeys(local.STAGES, self.adapter), self.workspace)
        with self.assertRaisesRegex(ValueError, "coordinated-mode"):
            recovery.resume(self.workspace / "legacy", expected_plan_sha256=local._sha(legacy), adapters={})
        state = recovery.run(self.plan, dict.fromkeys(local.STAGES, self.adapter), self.workspace)
        request = state["journal"]["attempts"][0]["request"]
        with self.assertRaisesRegex(ValueError, "directly recorded"):
            self.reconcile(request)
        self.assertEqual(recovery.inspect(self.root), state)

    def test_replay_rejects_projection_that_disagrees_with_retained_evidence(self):
        request = self.leave_pending()
        self.reconcile(request)
        (self.root / "prepare-outcome.json").write_bytes(local._encode(
            dict(completed(request), artifact=artifact("different-artifact"))))
        with self.assertRaisesRegex(ValueError, "differs from the journal outcome"):
            inspect_run(self.root, expected_plan_sha256=local._sha(self.plan))
        with self.assertRaisesRegex(ValueError, "differs from the journal outcome"):
            recovery.inspect(self.root)
        with self.assertRaisesRegex(ValueError, "differs from the journal outcome"):
            self.resume(tuple(local.STAGES)[1:])

    def test_nonlocking_replay_checks_receipt_before_the_outcome_is_linked(self):
        request = self.leave_pending()
        publish = local._publish
        receipt_path = self.root / "prepare-reconciliation.json"
        outcome_path = self.root / "prepare-outcome.json"
        pin = local._sha(self.plan)
        pending = inspect_run(self.root, expected_plan_sha256=pin)

        def observe_pending_projection(path, value):
            if path == outcome_path:
                self.assertTrue(receipt_path.is_file())
                self.assertFalse(outcome_path.exists())
                self.assertEqual(inspect_run(self.root, expected_plan_sha256=pin), pending)
                with self.assertRaises(recovery.JournalBusy):
                    recovery.inspect(self.root, expected_plan_sha256=pin)
                raise OSError("injected interruption before projection")
            publish(path, value)

        with patch.object(local, "_publish", observe_pending_projection):
            with self.assertRaisesRegex(OSError, "interruption before projection"):
                self.reconcile(request)
        original = receipt_path.read_bytes()
        receipt = json.loads(original)
        receipt["request_sha256"] = "0" * 64
        receipt_path.write_bytes(local._encode(receipt))
        with self.assertRaisesRegex(ValueError, "reconciliation does not match the journal request"):
            inspect_run(self.root, expected_plan_sha256=pin)

        receipt_path.write_bytes(original)
        settled = self.reconcile(request)
        self.assertEqual(settled["journal"], inspect_run(self.root, expected_plan_sha256=pin))
        self.assertEqual(settled["journal"]["reasons"], ["next_stage_unrecorded"])
        self.assertEqual(self.calls, ["prepare"])

    def test_nonlocking_reader_keeps_the_prefix_during_publication(self):
        request = self.leave_pending()
        read = local._read
        pending = inspect_run(self.root)
        receipt_path = self.root / "prepare-reconciliation.json"
        accepted = []

        def read_while_accepting(path):
            record = read(path)
            if path == receipt_path and not accepted:
                with patch.object(local, "_read", read):
                    accepted.append(self.reconcile(request))
            return record

        with patch.object(local, "_read", read_while_accepting):
            self.assertEqual(inspect_run(self.root), pending)
        settled, = accepted
        self.assertEqual(settled["journal"]["reasons"], ["next_stage_unrecorded"])
        self.assertEqual(inspect_run(self.root), settled["journal"])
        self.assertEqual(self.calls, ["prepare"])

    def test_late_receipt_preserves_the_initial_outcome_and_resumes_only_the_suffix(self):
        before = self.leave_unknown("verify", units=1)
        request = before["request"]
        initial_file = self.root / "verify-outcome.json"
        initial_bytes = initial_file.read_bytes()
        with self.assertRaisesRegex(ValueError, "no continuable"):
            self.resume(("train", "evaluate"))

        settled = self.reconcile(request)
        resolution, = settled["reconciliations"]
        self.assertEqual(resolution["record"]["schema"], "research-controller.stage-resolution/v1")
        self.assertEqual(resolution["record"]["initial_outcome_sha256"], local._sha(before["outcome"]))
        self.assertTrue(resolution["outcome_published"])
        self.assertEqual(settled["journal"]["attempts"][-1], {
            "initial_outcome": before["outcome"], "outcome": completed(request), "request": request,
        })
        self.assertEqual(settled["journal"], inspect_run(self.root))
        self.assertEqual(settled["journal"]["reasons"], ["next_stage_unrecorded"])
        self.assertFalse((self.root / "train-request.json").exists())
        self.assertEqual(self.reconcile(request), settled)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.reconcile(request, evidence=artifact("another-receipt"))

        final = self.resume(("train", "evaluate"))
        self.assertEqual(self.calls, list(local.STAGES))
        self.assertEqual(initial_file.read_bytes(), initial_bytes)
        self.assertEqual(final["journal"]["decision"], "propose_promotion")
        self.assertEqual(final["journal"]["bounds"]["observed_units"], 8)
        self.assertEqual(final["journal"]["attempts"][2]["request"]["inputs"]["verified_data"],
                         completed(request)["artifact"])
        self.assertEqual(self.reconcile(request), final)

    def test_late_observation_cannot_reduce_committed_usage_or_hide_overrun(self):
        request = self.leave_unknown(units=3)["request"]
        for units in (None, 0, 2):
            with self.subTest(units=units), self.assertRaisesRegex(ValueError, "previously observed units"):
                self.reconcile(request, outcome={**completed(request), "observed_units": units})
            self.assertFalse((self.root / "prepare-resolution.json").exists())
        resolution = self.reconcile(request, outcome={**completed(request), "observed_units": 3})
        self.assertEqual(resolution["journal"]["reasons"], ["stage_reservation_exceeded"])
        with self.assertRaisesRegex(ValueError, "no continuable"):
            self.resume(tuple(local.STAGES)[1:])
        self.assertEqual(self.calls, ["prepare"])

    def test_late_terminal_failure_or_cancellation_never_advances(self):
        for status in ("failed", "cancelled"):
            with self.subTest(status=status):
                self.plan["run_id"] = f"late-{status}"
                self.root = self.workspace / self.plan["run_id"]
                self.calls.clear()
                request = self.leave_unknown()["request"]
                outcome = {**completed(request), "status": status, "artifact": None, "reason": "external-terminal"}
                final = self.reconcile(request, outcome=outcome)["journal"]
                self.assertEqual((final["decision"], final["reasons"]), ("hold", [f"prepare_{status}"]))
                self.assertEqual(final["attempts"][0]["initial_outcome"]["reason"], "adapter_raised")
                with self.assertRaisesRegex(ValueError, "no continuable"):
                    self.resume(tuple(local.STAGES)[1:])
                self.assertEqual(self.calls, ["prepare"])

    def test_late_receipt_uses_one_publication_and_idempotent_retry(self):
        request = self.leave_unknown()["request"]

        def before_link(path, _value):
            raise OSError(f"authored loss before {path.name}")

        with patch.object(local, "_publish", before_link):
            with self.assertRaisesRegex(OSError, "before prepare-resolution"):
                self.reconcile(request)
        self.assertEqual(recovery.inspect(self.root)["journal"]["reasons"], ["prepare_unknown"])

        with patch.object(local, "_sync_directory", side_effect=OSError("authored loss after link")):
            with self.assertRaisesRegex(OSError, "after link"):
                self.reconcile(request)
        resolved = recovery.inspect(self.root)
        self.assertEqual(resolved["journal"]["reasons"], ["next_stage_unrecorded"])
        with patch.object(local, "_sync_directory", wraps=local._sync_directory) as sync:
            self.assertEqual(self.reconcile(request), resolved)
        sync.assert_called_once_with(self.root)
        self.assertFalse((self.root / "verify-request.json").exists())

    def test_replay_requires_exact_first_observation_and_coordinated_mode(self):
        request = self.leave_unknown()["request"]
        self.reconcile(request)
        initial_path = self.root / "prepare-outcome.json"
        initial_bytes = initial_path.read_bytes()
        initial_path.write_bytes(local._encode({**json.loads(initial_bytes), "reason": "changed"}))
        with self.assertRaisesRegex(ValueError, "resolution does not match"):
            inspect_run(self.root)
        initial_path.write_bytes(initial_bytes)
        (self.root / "coordination.json").unlink()
        with self.assertRaisesRegex(ValueError, "resolution does not match"):
            recovery.inspect(self.root)

    def test_concurrent_reader_sees_unknown_until_resolution_is_linked(self):
        request = self.leave_unknown()["request"]
        arrived, release = Event(), Event()
        write = local._publish
        result = []

        def wait_to_link(path, value):
            arrived.set()
            if not release.wait(5):
                raise TimeoutError("fixture did not release resolution writer")
            write(path, value)

        with patch.object(local, "_publish", wait_to_link):
            writer = Thread(target=lambda: result.append(self.reconcile(request)))
            writer.start()
            try:
                self.assertTrue(arrived.wait(5))
                self.assertEqual(inspect_run(self.root)["reasons"], ["prepare_unknown"])
                with self.assertRaises(recovery.JournalBusy):
                    self.reconcile(request, evidence=artifact("different-evidence"))
                with self.assertRaises(recovery.JournalBusy):
                    self.resume(tuple(local.STAGES)[1:])
            finally:
                release.set()
                writer.join(5)
        self.assertFalse(writer.is_alive())
        self.assertEqual(len(result), 1)
        self.assertEqual(recovery.inspect(self.root), result[0])
        self.assertEqual(self.calls, ["prepare"])

    def test_late_evaluation_still_uses_the_original_assessment_gates(self):
        request = self.leave_unknown("evaluate")["request"]
        frozen = completed(request)
        valid = {**frozen["evaluation"], "contamination_clear": None}
        after = self.reconcile(request, outcome={**frozen, "evaluation": valid})["journal"]
        self.assertEqual((after["decision"], after["reasons"]), ("hold", ["contamination_unknown"]))
        self.assertEqual(after["attempts"][-1]["initial_outcome"]["status"], "unknown")
        self.assertEqual(self.calls, list(local.STAGES))

    def test_second_late_resolution_preserves_the_already_reconciled_prefix(self):
        prepare = self.leave_unknown()["request"]
        self.reconcile(prepare)

        def lost_verify(stage):
            self.calls.append(stage["stage"])
            raise TimeoutError("fixture lost a second receipt")

        resumed = self.resume((), adapters={"verify": lost_verify, "train": self.adapter, "evaluate": self.adapter})
        verify = resumed["journal"]["attempts"][-1]["request"]
        self.assertEqual(self.reconcile(prepare), resumed)
        self.assertEqual(resumed["journal"]["reasons"], ["verify_unknown"])
        self.reconcile(verify)
        final = self.resume(("train", "evaluate"))
        self.assertEqual([row["stage"] for row in final["reconciliations"]], ["prepare", "verify"])
        self.assertEqual(self.calls, list(local.STAGES))
        self.assertEqual(final["journal"]["bounds"]["observed_units"], 8)
        (self.root / "verify-resolution.json").unlink()
        with self.assertRaisesRegex(ValueError, "unexpected journal entry for train"):
            inspect_run(self.root)

    def test_new_evidence_cannot_replace_a_direct_failure(self):
        def failed(stage):
            return {**completed(stage), "status": "failed", "artifact": None, "reason": "fixture-failure"}

        direct = recovery.run(self.plan, dict.fromkeys(local.STAGES, failed), self.workspace)
        request = direct["journal"]["attempts"][0]["request"]
        with self.assertRaisesRegex(ValueError, "directly recorded outcome"):
            self.reconcile(request)
        self.assertEqual(recovery.inspect(self.root), direct)
        self.assertFalse((self.root / "prepare-resolution.json").exists())
