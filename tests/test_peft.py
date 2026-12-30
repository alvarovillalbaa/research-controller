"""T2 synthetic adapter contracts. No provider, data release or weights."""

import unittest

from research_controller import local, peft, pt
from test_local import artifact
from test_pt import materialization


def recipe(**changes):
    refs = {name: artifact(name) for name in ("base", "tokenizer", "template", "parent", "evaluator")}
    return {
        "schema": "research-controller.peft-recipe/v1", "run_id": "trial",
        "backend": "tinker", "method": "sft", "adapter": "lora", **refs,
        "target_modules": ["k_proj", "q_proj"], "rank": 8, "precision": "bf16",
        "quantization": None, "source": materialization(), "samples": 5, "seed": 42,
        "max_steps": 3, "max_usd": 0, "baseline_bp": 7500, **changes,
    }


def nf4(**changes):
    return {"format": "nf4", "base_sha256": artifact("base")["sha256"],
            "sha256": artifact("four-bit")["sha256"], **changes}


class AdapterPlans(unittest.TestCase):
    def test_matched_proposals_cannot_execute_through_v1(self):
        for backend in ("tinker", "trl", "fireworks"):
            plain = peft.plan(recipe(backend=backend))
            quant = peft.plan(recipe(run_id="other", backend=backend,
                                     adapter="qlora", quantization=nf4()))
            self.assertEqual(plain["pair_sha256"], quant["pair_sha256"])
            self.assertNotEqual(plain["plan_sha256"], quant["plan_sha256"])
            self.assertIn("nf4_training", quant["required_capabilities"])
            self.assertNotIn("nf4_training", plain["required_capabilities"])
            for frozen in (plain, quant):
                self.assertIs(frozen["executable"], False)
                with self.assertRaises(ValueError):
                    pt.run(frozen, None)

    def test_pair_identity_and_detached_inputs(self):
        source = recipe()
        frozen = peft.plan(source)
        source["target_modules"].append("v_proj")
        self.assertEqual(frozen, peft.plan(recipe()))
        for key in ("base", "tokenizer", "template", "parent", "evaluator"):
            changed = peft.plan(recipe(**{key: artifact("other")}))
            self.assertNotEqual(changed["pair_sha256"], frozen["pair_sha256"])
        for changes in ({"backend": "trl"}, {"target_modules": ["v_proj"]}, {"rank": 16},
                        {"precision": "fp16"}, {"samples": 4}, {"baseline_bp": 7200},
                        {"source": materialization(revision="release-2")}):
            self.assertNotEqual(peft.plan(recipe(**changes))["pair_sha256"], frozen["pair_sha256"])

    def test_deny_unapproved_or_mismatched_training_view(self):
        altered = materialization()
        altered["receipt"]["revision"] = "changed"
        for changes in ({"source": {"approved": True}}, {"source": altered}, {"seed": 7},
                        {"samples": 6}, {"source": materialization(train_approved=False)},
                        {"source": materialization(known_family_leaks=1)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                peft.plan(recipe(**changes))

    def test_reject_incomplete_or_incompatible_configuration(self):
        for changes in ({"schema": "old"}, {"adapter": "full"}, {"method": "dpo"},
                        {"extra": True}, {"backend": "fixture"}, {"rank": True}, {"rank": 0},
                        {"precision": "nf4"}, {"max_usd": 1}, {"max_steps": 11},
                        {"target_modules": []}, {"target_modules": ["v", "k"]},
                        {"target_modules": ["k", "k"]}, {"target_modules": ["*"]},
                        {"template": {"uri": "mutable"}}, {"quantization": nf4()}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                peft.plan(recipe(**changes))
        for quant in (None, nf4(format="fp4"), nf4(base_sha256="b" * 64),
                      nf4(sha256=artifact("base")["sha256"]), nf4(sha256=None)):
            with self.subTest(quant=quant), self.assertRaises(ValueError):
                peft.plan(recipe(adapter="qlora", quantization=quant))


class AdapterReview(unittest.TestCase):
    def setUp(self):
        self.frozen = peft.plan(recipe(adapter="qlora", quantization=nf4()))
        self.pin = self.frozen["plan_sha256"]

    def row(self, step, score, **changes):
        return {"plan_sha256": self.pin, "step": step, "loss": 0.6, "development_bp": score,
                "truncated": False, "critical": False, "cost_microusd": 0,
                "checkpoint": artifact(f"step-{step}"), **changes}

    def review(self, *rows):
        return peft.review(self.frozen, list(rows), expected_plan_sha256=self.pin)

    def test_plan_and_observation_pins(self):
        with self.assertRaises(ValueError):
            peft.review(self.frozen, [], expected_plan_sha256="1" * 64)
        with self.assertRaises(ValueError):
            self.review(self.row(1, 7700, plan_sha256="0" * 64))
        self.frozen["recipe"]["rank"] += 1
        with self.assertRaises(ValueError):
            self.review()

    def test_stop_after_two_checks_without_new_best(self):
        rows = [self.row(1, 7800), self.row(2, 7700), self.row(3, 7800)]
        result = self.review(*rows)
        self.assertEqual(result["action"], "stop")
        self.assertEqual(result["reasons"], ["patience"])
        self.assertEqual(result["best_checkpoint"], rows[0]["checkpoint"])
        self.assertEqual(result["rollback"], artifact("parent"))
        with self.assertRaisesRegex(ValueError, "after stop"):
            self.review(self.row(1, 7500), self.row(2, 7400), self.row(3, 9200))

    def test_incidents_block_even_apparent_improvements(self):
        for field, value, reason in (
            ("loss", float("inf"), "nonfinite_loss"), ("loss", float("nan"), "nonfinite_loss"),
            ("loss", None, "missing_loss"), ("critical", True, "critical"),
            ("truncated", True, "truncated"), ("cost_microusd", None, "unknown_cost"),
            ("cost_microusd", 1, "cost_overrun"), ("checkpoint", None, "missing_checkpoint"),
            ("development_bp", None, "missing_score"),
        ):
            with self.subTest(reason=reason):
                row = {**self.row(1, 9900), field: value}
                result = self.review(row)
                self.assertEqual(result["action"], "stop")
                self.assertEqual(result["reasons"], [reason])
                self.assertIsNone(result["best_checkpoint"])
                self.assertEqual(result["rollback"], artifact("parent"))
                with self.assertRaises(ValueError):
                    self.review(row, self.row(2, 9999))

    def test_invalid_steps_and_values(self):
        for changes in ({"step": 2}, {"loss": True}, {"loss": -0.5}, {"critical": None},
                        {"cost_microusd": False}, {"checkpoint": artifact("parent")},
                        {"development_bp": 10001}, {"final": 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.review({**self.row(1, 7500), **changes})
        with self.assertRaises(ValueError):
            self.review(*(self.row(i, 7600 + i) for i in range(1, 5)))

    def test_readback_requires_selected_history_best_checkpoint_and_restored_parent(self):
        rows = [self.row(1, 7400), self.row(2, 7700), self.row(3, 7600)]
        self.assertEqual(self.review(*rows[:2])["action"], "observe")
        result = self.review(*rows)
        self.assertEqual(result["action"], "review")
        self.assertIs(result["executable"], False)
        pins = dict(expected_plan_sha256=self.pin,
                    expected_observations_sha256=result["observations_sha256"])
        fields = ("base", "tokenizer", "template", "quantization", "target_modules", "rank", "precision")
        actual = {key: self.frozen["recipe"][key] for key in fields}
        actual.update(checkpoint=artifact("step-2"), restored_parent=artifact("parent"),
                      plan_sha256=self.pin)
        self.assertEqual(peft.verify_reload(self.frozen, rows, actual, **pins), local._sha(actual))
        for key in (*fields, "checkpoint", "restored_parent", "plan_sha256"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                peft.verify_reload(self.frozen, rows, {**actual, key: artifact("wrong")}, **pins)
        rows[0]["loss"] = 0.4
        with self.assertRaisesRegex(ValueError, "selected development"):
            peft.verify_reload(self.frozen, rows, actual, **pins)
