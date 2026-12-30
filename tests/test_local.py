import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from research_controller import inspect_run, local, run


def artifact(name):
    return {"uri": f"fixture:{name}", "sha256": hashlib.sha256(name.encode()).hexdigest()}


def plan():
    return {
        "schema": "research-controller.local-plan/v1",
        "run_id": "candidate-1",
        "inputs": {name: artifact(name) for name in ("baseline", "source_data", "evaluator", "holdout")},
        "limits": {"attempts": 4, "units": 8},
        "reservation": {name: 2 for name in ("prepare", "verify", "train", "evaluate")},
        "policy": {"target_gain_bp": 900, "base_loss_bp": 100, "safety_floor_bp": 9000,
                   "instruction_floor_bp": 9000, "diversity_floor_bp": 8000,
                   "units_per_target_point": 2, "holdout_cases": 10},
    }


def completed(request):
    evaluation = None
    if request["stage"] == "evaluate":
        evaluation = {
            "bindings": request["inputs"],
            "coverage": {"baseline": 10, "candidate": 10},
            "baseline": {"target": [3900, 4000], "base": [9000, 9100]},
            "candidate": {"target": [4900, 5000], "base": [9000, 9100], "safety": [9000, 9100],
                          "instruction": [9000, 9200], "diversity": [8000, 9000]},
            "contamination_clear": True,
        }
    return {"attempt_id": request["attempt_id"], "status": "completed", "observed_units": 2,
            "artifact": artifact(request["output"]), "evaluation": evaluation, "reason": None}


class LocalControllerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.plan = plan()
        self.calls = []
        self.transforms = {}

        def adapter(request):
            stage = request["stage"]
            journal = self.root / self.plan["run_id"] / f"{stage}-request.json"
            self.assertEqual(json.loads(journal.read_text()), request)
            self.calls.append(stage)
            result = completed(request)
            transform = self.transforms.get(stage)
            return result if transform is None else transform(request, result)

        self.adapters = dict.fromkeys(self.plan["reservation"], adapter)

    def execute(self):
        receipt = run(self.plan, self.adapters, self.root)
        self.assertEqual(receipt, inspect_run(self.root / self.plan["run_id"]))
        return receipt

    def test_exact_boundary_promotion_and_replay_bind_each_stage(self):
        receipt = self.execute()
        self.assertEqual(receipt["decision"], "propose_promotion")
        self.assertEqual(receipt["bounds"], {"target_gain_bp": 900, "base_change_bp": -100,
                                             "observed_units": 8})
        self.assertEqual(receipt["reserved_units"], 8)
        self.assertEqual(self.calls, ["prepare", "verify", "train", "evaluate"])
        prepare, verify, train, evaluate = receipt["attempts"]
        self.assertEqual(verify["request"]["inputs"], {"training_data": prepare["outcome"]["artifact"]})
        self.assertEqual(train["request"]["inputs"]["verified_data"], verify["outcome"]["artifact"])
        self.assertEqual(evaluate["request"]["inputs"]["candidate"], train["outcome"]["artifact"])
        self.assertEqual(evaluate["request"]["inputs"]["holdout"], self.plan["inputs"]["holdout"])
        self.assertEqual(len({row["request"]["attempt_id"] for row in receipt["attempts"]}), 4)

    def test_plan_pin_is_checked_before_reading_stage_entries(self):
        receipt = self.execute()
        directory = self.root / self.plan["run_id"]
        path = directory / "plan.json"
        pin = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(inspect_run(directory, expected_plan_sha256=pin), receipt)
        with patch.object(local, "_read", wraps=local._read) as read:
            with self.assertRaisesRegex(ValueError, "saved plan does not match the supplied pin"):
                inspect_run(directory, expected_plan_sha256="0" * 64)
            read.assert_called_once_with(path)
        for malformed in ("A" * 64, "a" * 63, 1, b"a" * 64):
            with self.subTest(pin=malformed), patch.object(local, "_read") as read:
                with self.assertRaisesRegex(ValueError, "expected plan SHA-256"):
                    inspect_run(directory, expected_plan_sha256=malformed)
                read.assert_not_called()

    def test_record_pin_selects_the_observations_under_one_plan(self):
        receipt = self.execute()
        directory = self.root / self.plan["run_id"]
        plan_pin = receipt["plan_sha256"]
        record_pin = hashlib.sha256(local._encode(receipt)).hexdigest()
        self.assertEqual(inspect_run(directory, expected_plan_sha256=plan_pin,
                                     expected_record_sha256=record_pin), receipt)

        path = directory / "evaluate-outcome.json"
        saved = path.read_bytes()
        outcome = json.loads(saved)
        outcome["evaluation"]["candidate"]["target"][0] -= 1
        path.write_bytes(local._encode(outcome))
        alternate = inspect_run(directory, expected_plan_sha256=plan_pin)
        self.assertEqual(alternate["decision"], "reject")
        self.assertEqual(alternate["reasons"], ["target_gain"])
        self.assertEqual(alternate["attempts"][-1]["outcome"]["artifact"],
                         receipt["attempts"][-1]["outcome"]["artifact"])
        with self.assertRaisesRegex(ValueError, "replayed record does not match the supplied pin"):
            inspect_run(directory, expected_plan_sha256=plan_pin, expected_record_sha256=record_pin)
        self.assertEqual(inspect_run(directory, expected_record_sha256=local._sha(alternate)), alternate)
        path.write_bytes(saved)
        self.assertEqual(inspect_run(directory, expected_record_sha256=record_pin), receipt)
        self.assertEqual(self.calls, list(local.STAGES))

    def test_replay_requires_a_regular_journal_entry_at_the_record_name(self):
        receipt = self.execute()
        directory = self.root / self.plan["run_id"]
        path = directory / "evaluate-outcome.json"
        pinned_bytes = path.read_bytes()
        copy = self.root / "copied-outcome.json"
        copy.write_bytes(pinned_bytes)
        path.unlink()
        path.symlink_to(copy)
        pin = local._sha(receipt)
        for kind in ("symbolic link", "directory"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "regular journal record"):
                inspect_run(directory, expected_record_sha256=pin)
            if kind == "symbolic link":
                path.unlink()
                path.mkdir()
        path.rmdir()
        path.write_bytes(pinned_bytes)
        self.assertEqual(inspect_run(directory, expected_record_sha256=pin), receipt)

    def test_malformed_record_pin_fails_before_reading_and_valid_pin_keeps_structural_checks(self):
        self.execute()
        directory = self.root / self.plan["run_id"]
        for malformed in ("A" * 64, "a" * 63, True, b"a" * 64):
            with self.subTest(pin=malformed), patch.object(local, "_read") as read:
                with self.assertRaisesRegex(ValueError, "expected record SHA-256"):
                    inspect_run(directory, expected_record_sha256=malformed)
                read.assert_not_called()
        request_path = directory / "prepare-request.json"
        request = json.loads(request_path.read_bytes())
        request_path.write_bytes(local._encode(dict(request, reserved_units=1)))
        with self.assertRaisesRegex(ValueError, "journal request mismatch for prepare"):
            inspect_run(directory, expected_record_sha256="0" * 64)

    def test_admission_accounts_for_all_reservations_before_any_dispatch(self):
        self.plan["limits"] = {"attempts": 3, "units": 7}
        receipt = self.execute()
        self.assertEqual(receipt["reasons"], ["attempt_limit", "reservation_limit"])
        self.assertEqual(receipt["attempts"], [])
        self.assertEqual(receipt["reserved_units"], 0)
        self.assertEqual(self.calls, [])

    def test_failed_cancelled_unknown_preserve_receipt_and_stop(self):
        for status in ("failed", "cancelled", "unknown"):
            with self.subTest(status=status):
                self.plan["run_id"] = status
                self.calls.clear()
                self.transforms["verify"] = lambda _, row: dict(row, status=status, reason="runner",
                                                               observed_units=None)
                receipt = self.execute()
                self.assertEqual(receipt["decision"], "hold")
                self.assertEqual(receipt["reasons"], ["verify_" + status])
                self.assertEqual(receipt["attempts"][-1]["outcome"]["artifact"], artifact("verified_data"))
                self.assertEqual(receipt["reserved_units"], 4)
                self.assertEqual(self.calls, ["prepare", "verify"])

    def test_reservation_overrun_retains_observation_and_stops(self):
        self.transforms["train"] = lambda _, row: dict(row, observed_units=3)
        receipt = self.execute()
        self.assertEqual(receipt["decision"], "hold")
        self.assertEqual(receipt["reasons"], ["stage_reservation_exceeded"])
        self.assertEqual(receipt["attempts"][-1]["outcome"]["observed_units"], 3)
        self.assertEqual(self.calls, ["prepare", "verify", "train"])

    def test_mismatched_attempt_and_callback_exception_are_unknown(self):
        def fail(_request, _result):
            raise RuntimeError("failed to collect route status")

        for name, transform, reason in (
            ("mismatch", lambda _, row: dict(row, attempt_id="previous"), "invalid_adapter_outcome"),
            ("raised", fail, "adapter_raised"),
        ):
            with self.subTest(name=name):
                self.plan["run_id"] = name
                self.transforms["train"] = transform
                receipt = self.execute()
                self.assertEqual(receipt["reasons"], ["train_unknown"])
                self.assertEqual(receipt["attempts"][-1]["outcome"]["reason"], reason)

    def test_report_identity_on_every_boundary_and_both_coverage_counts(self):
        for field in ("baseline", "candidate", "evaluator", "holdout", "verified_data"):
            with self.subTest(field=field):
                self.plan["run_id"] = "mismatch-" + field

                def change_binding(_, row):
                    uri = row["evaluation"]["bindings"][field]["uri"]
                    row["evaluation"]["bindings"][field] = dict(artifact("new-bytes"), uri=uri)
                    return row

                self.transforms["evaluate"] = change_binding
                self.assertEqual(self.execute()["reasons"], ["evaluation_identity_mismatch"])
        for arm in ("baseline", "candidate"):
            for count in (9, 11):
                with self.subTest(arm=arm, count=count):
                    self.plan["run_id"] = f"missing-{arm}-{count}"

                    def change_count(_, row):
                        row["evaluation"]["coverage"][arm] = count
                        return row

                    self.transforms["evaluate"] = change_count
                    self.assertEqual(self.execute()["reasons"], ["holdout_coverage_mismatch"])

    def test_unknown_observation_and_unknown_contamination_cannot_pass(self):
        self.transforms["train"] = lambda _, row: dict(row, observed_units=None)

        def contamination_unknown(_, row):
            row["evaluation"]["contamination_clear"] = None
            return row

        self.transforms["evaluate"] = contamination_unknown
        self.assertEqual(self.execute()["reasons"], ["contamination_unknown", "resource_observation_missing"])

    def test_policy_reports_known_failures_independently(self):
        self.plan["policy"]["units_per_target_point"] = 0

        def below_gates(_, row):
            assessment = row["evaluation"]
            assessment["candidate"] = {"target": [4899, 9200], "base": [8999, 10000],
                                       "safety": [8999, 10000], "instruction": [8999, 10000],
                                       "diversity": [7999, 10000]}
            assessment["contamination_clear"] = False
            return row

        self.transforms["evaluate"] = below_gates
        receipt = self.execute()
        self.assertEqual(receipt["decision"], "reject")
        self.assertEqual(receipt["reasons"], ["target_gain", "base_retention", "safety", "instruction",
                                               "diversity", "contamination", "resource_per_target_gain"])
        self.assertEqual(receipt["bounds"]["target_gain_bp"], 899)

    def test_adapter_mutation_cannot_rewrite_saved_request(self):
        def mutate(request, result):
            request["inputs"]["verified_data"]["sha256"] = "f" * 64
            return result

        self.transforms["train"] = mutate
        receipt = self.execute()
        self.assertEqual(receipt["decision"], "propose_promotion")
        self.assertEqual(receipt["attempts"][2]["request"]["inputs"]["verified_data"], artifact("verified_data"))

    def test_invalid_plan_fields_never_reserve_directory_or_run(self):
        pristine = copy.deepcopy(self.plan)
        for field, bad_value in (("run_id", "../other"), ("schema", None), ("limits", {"units": True}),
                                 ("reservation", {"train": 0})):
            with self.subTest(field=field):
                self.plan = dict(pristine, **{field: bad_value})
                with self.assertRaises(ValueError):
                    run(self.plan, self.adapters, self.root)
                self.assertEqual(list(self.root.iterdir()), [])
                self.assertEqual(self.calls, [])

    def test_read_live_prefix_and_concurrent_duplicate_do_not_dispatch(self):
        arrived, release = Event(), Event()
        result = []

        def pause(_request, row):
            arrived.set()
            if not release.wait(5):
                raise RuntimeError("test synchronization expired")
            return row

        self.transforms["prepare"] = pause
        thread = Thread(target=lambda: result.append(run(self.plan, self.adapters, self.root)))
        thread.start()
        try:
            self.assertTrue(arrived.wait(5))
            receipt = inspect_run(self.root / self.plan["run_id"])
            self.assertEqual(receipt["reasons"], ["stage_outcome_unrecorded"])
            self.assertIsNone(receipt["attempts"][0]["outcome"])
            with self.assertRaises(FileExistsError):
                run(self.plan, self.adapters, self.root)
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result[0]["decision"], "propose_promotion")
        self.assertEqual(self.calls, ["prepare", "verify", "train", "evaluate"])

    def test_real_process_exit_leaves_attempt_identity_and_refuses_redispatch(self):
        code = """import json, os, sys
from research_controller import run
plan = json.loads(sys.argv[1])
def adapter(request):
    if request["stage"] == "train":
        os._exit(17)
    return {"attempt_id": request["attempt_id"], "status": "completed", "reason": None,
            "observed_units": 2, "evaluation": None,
            "artifact": {"uri": "fixture:" + request["output"], "sha256": "a" * 64}}
run(plan, dict.fromkeys(plan["reservation"], adapter), sys.argv[2])
"""
        process = subprocess.run([sys.executable, "-B", "-c", code, json.dumps(self.plan), str(self.root)],
                                 capture_output=True, timeout=5)
        self.assertEqual(process.returncode, 17, process.stderr)
        directory = self.root / self.plan["run_id"]
        receipt = inspect_run(directory)
        self.assertEqual(receipt["decision"], "hold")
        self.assertEqual(receipt["reasons"], ["stage_outcome_unrecorded"])
        self.assertEqual([item["request"]["stage"] for item in receipt["attempts"]], ["prepare", "verify", "train"])
        self.assertEqual([item["outcome"]["status"] for item in receipt["attempts"][:2]], ["completed", "completed"])
        self.assertEqual(len(receipt["attempts"][2]["request"]["attempt_id"]), 64)
        self.assertFalse((directory / "train-outcome.json").exists())
        with self.assertRaises(FileExistsError):
            run(self.plan, self.adapters, self.root)
        self.assertEqual(self.calls, [])

    def test_replay_rejects_missing_predecessor_and_conflicting_bytes(self):
        self.execute()
        directory = self.root / self.plan["run_id"]
        request_path = directory / "verify-request.json"
        raw = request_path.read_bytes()
        request_path.write_bytes(raw.replace(b'"reserved_units":2', b'"reserved_units":1'))
        with self.assertRaisesRegex(ValueError, "request mismatch"):
            inspect_run(directory)
        request_path.unlink()
        with self.assertRaisesRegex(ValueError, "unexpected journal entry"):
            inspect_run(directory)


if __name__ == "__main__":
    unittest.main()
