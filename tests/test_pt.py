"""Fixture post-training plans, detached receipts and public replay."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from research_controller import local, pt, recovery


def recipe(**changes):
    return {
        "schema": "research-controller.pt-recipe/v1", "run_id": "trial",
        "baseline": "reference", "tokenizer": "fixture-v1",
        "source": {"id": "set-v1", "approved": True, "train": ["red", "green"],
                   "development": ["blue"], "final": ["never-forward-this"]},
        "backend": "fixture", "method": "sft", "adapter": "lora", "samples": 5,
        "seed": 42, "max_usd": 0, "assessment": "pass", **changes,
    }


def materialization(**changes):
    counts = {"train": 2, "development": 1, "test": 1, "feedback": 0}
    receipt = {
        "schema": "data-feedback.training/v1", "dataset_sha256": local._sha("set"),
        "revision": "release-1", "seed": 42, "manifest_sha256": local._sha("manifest"),
        "train_approved": True, "known_family_leaks": 0, "family_counts": counts,
        "partition_sha256": {split: local._sha(split) for split in counts},
        "views": {name: {"count": 5, "sha256": local._sha(name)}
                  for name in ("sft", "pairs", "verifiable")}, **changes,
    }
    return {"receipt": receipt, "receipt_sha256": local._sha(receipt)}


class PostTrainingTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.root = self.workspace / "trial"

    def test_freeze_is_deterministic_and_only_approved_options_can_change(self):
        original = recipe()
        frozen = pt.plan(original, seed=None)
        self.assertEqual(frozen, pt.plan(recipe()))
        changed = pt.plan(original, seed=7, samples=4, run_id="new")
        self.assertEqual(changed["run_id"], "new")
        self.assertNotEqual(changed["plan_sha256"], frozen["plan_sha256"])
        original["source"]["approved"] = False
        self.assertTrue(frozen["recipe"]["source"]["approved"])
        for args in ({"assessment": "pass"}, {"source": {}}, {"run_id": "../x"},
                     {"backend": "remote"}, {"method": "dpo"}, {"adapter": "none"},
                     {"max_usd": -1}, {"seed": True}, {"samples": 0}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                pt.plan(recipe(), **args)
        with self.assertRaises(ValueError):
            pt.plan(recipe(extra="ignored"))
        with self.assertRaises(ValueError):
            pt.plan(recipe(assessment="fake"))

    def test_provider_proposals_do_not_create_journals(self):
        for backend in ("tinker", "trl"):
            proposed = pt.plan(recipe(), backend=backend, max_usd=20)
            self.assertFalse(proposed["executable"])
            with self.assertRaisesRegex(ValueError, "synthetic fixture"):
                pt.run(proposed, self.workspace)
        self.assertFalse(self.root.exists())

    def test_source_denials_precede_dispatch(self):
        source = recipe()["source"]
        for changes in ({"approved": False}, {"approved": 1}, {"approved": None},
                        {"development": ["green"]}, {"train": ["red", "red"]},
                        {"final": ["blue"]}, {"train": []}, {"development": {}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                pt.plan(recipe(source={**source, **changes}))
        self.assertFalse(self.root.exists())

    def test_checked_materialization_and_opaque_train_reference(self):
        source = materialization()
        frozen = pt.plan(recipe(source=source))
        result = pt.run(frozen, self.workspace)
        self.assertEqual(result["evidence"], "synthetic_fixture")
        request = local._read(self.root / "prepare-request.json")
        self.assertEqual(request["inputs"]["source_data"]["sha256"], local._sha("sft"))
        self.assertNotIn(local._sha("development"), json.dumps(request))
        self.assertNotIn(local._sha("test"), json.dumps(request))
        source["receipt"]["revision"] = "changed"
        with self.assertRaisesRegex(ValueError, "receipt hash"):
            pt.plan(recipe(source=source))
        with self.assertRaisesRegex(ValueError, "view size"):
            pt.plan(recipe(source=materialization()), samples=6)
        for changes in ({"train_approved": 1}, {"known_family_leaks": 1},
                        {"seed": 3}, {"dataset_sha256": None}, {"rows": ["protected"]},
                        {"partition_sha256": dict.fromkeys(source["receipt"]["family_counts"],
                                                          local._sha("same"))}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                pt.plan(recipe(source=materialization(**changes)))

    def test_pins_tampering_and_stop_stage(self):
        frozen = pt.plan(recipe())
        with self.assertRaisesRegex(ValueError, "stop stage"):
            pt.run(frozen, self.workspace, until="final")
        with self.assertRaisesRegex(ValueError, "supplied pin"):
            pt.run(frozen, self.workspace, expected_plan_sha256="0" * 64)
        frozen["recipe"]["samples"] += 1
        with self.assertRaisesRegex(ValueError, "changed"):
            pt.run(frozen, self.workspace)
        self.assertFalse(self.root.exists())

    def test_stopped_prefix_resumes_and_terminal_replay_is_read_only(self):
        frozen = pt.plan(recipe())
        result = pt.run(frozen, self.workspace, until="verify")
        self.assertEqual(result["completed"], ["prepare", "verify"])
        self.assertEqual(result["reasons"], ["next_stage_unrecorded"])
        with self.assertRaises(FileExistsError):
            pt.run(frozen, self.workspace)
        with self.assertRaisesRegex(ValueError, "supplied pin"):
            pt.resume("trial", self.workspace, expected_plan_sha256="0" * 64)
        self.assertFalse((self.root / "train-request.json").exists())
        prefix = {path: path.read_bytes() for path in self.root.iterdir()}
        done = pt.resume("trial", self.workspace, expected_plan_sha256=frozen["plan_sha256"])
        self.assertTrue(all(path.read_bytes() == raw for path, raw in prefix.items()))
        self.assertEqual(done["completed"], list(local.STAGES))
        self.assertEqual(done["decision"], "propose_promotion")
        self.assertEqual(done["incumbent"], "reference")
        self.assertEqual(done["spent_usd"], 0)
        for stage in local.STAGES:
            request = local._read(self.root / f"{stage}-request.json")
            self.assertNotIn("never-forward-this", json.dumps(request))
            self.assertEqual("holdout" in request["inputs"], stage == "evaluate")
        with patch.object(local, "_publish", side_effect=AssertionError):
            self.assertEqual(done, pt.resume("trial", self.workspace))
            self.assertEqual(done, pt.compare("reference", "trial", "development", self.workspace))
        for baseline, split in (("other", "development"), ("reference", "final")):
            with self.assertRaises(ValueError):
                pt.compare(baseline, "trial", split, self.workspace)

    def test_negative_outcomes_remain_terminal_and_keep_incumbent(self):
        cases = [
            ("missing", "hold", "evaluate_failed", ["missing_metrics"]),
            ("regression", "reject", "target_gain", []),
            ("contaminated", "reject", "contamination", []),
            ("failed", "hold", "train_failed", ["fixture_failed"]),
            ("cancelled", "hold", "train_cancelled", ["fixture_cancelled"]),
        ]
        for scenario, decision, reason, causes in cases:
            with self.subTest(scenario=scenario):
                frozen = pt.plan(recipe(assessment=scenario), run_id=scenario)
                result = pt.run(frozen, self.workspace)
                self.assertEqual(result["decision"], decision)
                self.assertIn(reason, result["reasons"])
                self.assertEqual(result["stage_reasons"], causes)
                self.assertEqual(result["incumbent"], "reference")
                self.assertEqual(result, pt.resume(scenario, self.workspace))

    def interrupt(self, boundary):
        script = """
import json, os, sys
from research_controller import local, pt
publish = local._publish
def stop(path, value):
    publish(path, value)
    if path.name == sys.argv[2]:
        os._exit(73)
local._publish = stop
pt.run(json.loads(sys.stdin.read()), sys.argv[1])
"""
        child = subprocess.run([sys.executable, "-B", "-c", script, str(self.workspace), boundary],
                               input=json.dumps(pt.plan(recipe())), text=True, timeout=10)
        self.assertEqual(child.returncode, 73)

    def test_process_loss_without_receipt_never_resubmits(self):
        self.interrupt("train-request.json")
        result = pt.resume("trial", self.workspace)
        self.assertEqual(result["reasons"], ["stage_outcome_unrecorded"])
        self.assertEqual(result, pt.resume("trial", self.workspace))
        self.assertFalse((self.root / "train-receipt.json").exists())
        self.assertFalse((self.root / "evaluate-request.json").exists())

    def test_process_loss_with_receipt_reconciles_then_runs_only_evaluation(self):
        self.interrupt("train-receipt.json")
        expected = local._read(self.root / "train-receipt.json")
        with patch.object(pt, "_adapters", wraps=pt._adapters) as adapters:
            end = pt.resume("trial", self.workspace)
            self.assertEqual(adapters.call_args.args[-1], ("evaluate",))
        self.assertEqual(end["completed"], list(local.STAGES))
        proofs = recovery.inspect(self.root)["reconciliations"]
        self.assertEqual([item["stage"] for item in proofs], ["train"])
        self.assertEqual(proofs[0]["record"]["evidence"]["sha256"], local._sha(expected))
        self.assertEqual(end, pt.resume("trial", self.workspace))
        proof = self.root / "train-reconciliation.json"
        record = local._read(proof)
        record["evidence"]["sha256"] = "0" * 64
        proof.write_bytes(local._encode(record))
        with self.assertRaisesRegex(ValueError, "fixture evidence"):
            pt.resume("trial", self.workspace)

    def test_invalid_receipt_stops_continuation(self):
        pt.run(pt.plan(recipe()), self.workspace, until="train")
        path = self.root / "train-receipt.json"
        record = local._read(path)
        record["request_sha256"] = "f" * 64
        path.write_bytes(local._encode(record))
        with self.assertRaisesRegex(ValueError, "fixture receipt"):
            pt.resume("trial", self.workspace)
        self.assertFalse((self.root / "evaluate-request.json").exists())

    def test_lost_acknowledgement_preserves_initial_unknown(self):
        publish = local._publish

        def drop_ack(path, value):
            publish(path, value)
            if path.name == "train-receipt.json":
                raise TimeoutError("receipt persisted but response was lost")

        with patch.object(local, "_publish", drop_ack):
            pending = pt.run(pt.plan(recipe()), self.workspace)
        self.assertEqual(pending["reasons"], ["train_unknown"])
        original = (self.root / "train-outcome.json").read_bytes()
        done = pt.resume("trial", self.workspace)
        self.assertEqual(done["completed"], list(local.STAGES))
        self.assertEqual((self.root / "train-outcome.json").read_bytes(), original)
        train = recovery.inspect(self.root)["journal"]["attempts"][2]
        self.assertEqual(train["initial_outcome"]["status"], "unknown")
        self.assertEqual(train["outcome"]["status"], "completed")

    def test_changed_evaluation_does_not_override_retained_receipt(self):
        pt.run(pt.plan(recipe()), self.workspace)
        path = self.root / "evaluate-outcome.json"
        outcome = local._read(path)
        outcome["evaluation"]["candidate"]["base"] = [0, 1000]
        path.write_bytes(local._encode(outcome))
        with self.assertRaisesRegex(ValueError, "journal outcome"):
            pt.compare("reference", "trial", "development", self.workspace)
