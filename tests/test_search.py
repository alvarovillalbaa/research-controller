"""T2. Frozen trials with caller-supplied evidence, no remote access."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from research_controller import discovery, local, search


def meters(seconds):
    return dict(seconds=seconds, labels=0, tokens=0, cost_microusd=0, gpu_seconds=0)


class Search(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory())) / "fixture"
        self.plan = dict(schema="research-controller.search/v1", operator="local", model="fixture",
                         effort="cpu", profile="example", cohort_sha256="b" * 64,
                         trials=[dict(action="run", parameters={"x": i}, seed=1, reservation=meters(5))
                                 for i in range(4)])
        self.policy = dict(schema="research-controller.discovery-policy/v1", run_id="fixture", track="A",
                           thread_id="one", requested_profile="example", actions=["run"], seeds=[1],
                           evaluator_owner="independent", limits={**meters(20), "attempts": 4},
                           controls={key: "c" * 64 for key in discovery._CONTROLS})
        self.calls = []

    def init(self):
        self.policy["controls"]["stopping"] = search.plan_digest(self.plan)
        return search.initialize(self.directory.parent, self.policy, self.plan)

    def evaluate(self, trial, key):
        x = trial["parameters"]["x"]
        self.calls.append(x)
        return dict(state="candidate", uncontaminated=x != 0, complete=x != 1,
                    tokens=0, labels=0, checkpoint_sha256=None, evidence_sha256=local._sha([trial, key]))

    def resume(self, head, evaluate=None, **kw):
        return search.run(self.directory, self.plan, expected_head=head,
                          evaluate=evaluate or self.evaluate, **kw)

    def test_selects_first_eligible_candidate_across_restarts(self):
        start = self.init()
        partial = self.resume(start, stop_after=1)
        self.assertEqual(partial["reason"], "checkpoint")
        with self.assertRaises(ValueError):
            self.resume(start)
        finished = self.resume(partial["journal"]["head"])
        self.assertEqual(finished["reason"], "candidate")
        self.assertEqual([r["state"] for r in finished["journal"]["attempts"]],
                         ["rejected", "inconclusive", "candidate"])
        self.assertEqual(self.resume(finished["journal"]["head"])["invoked"], 0)
        self.assertEqual(self.calls, [0, 1, 2])

    def test_interrupt_and_ambiguous_results_prevent_repeat(self):
        def lost(*args):
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.resume(self.init(), lost)
        index = discovery._read(self.directory)
        self.assertEqual(index.attempts[index.active]["state"], "unknown")
        self.assertEqual(index.remaining["seconds"], 15)
        with self.assertRaises(ValueError):
            self.resume(index.head)
        self.assertFalse(self.calls)

    def test_cancellation_and_clean_continuation(self):
        def cancelled(*args):
            return {**self.evaluate(*args), "state": "cancelled"}

        stopped = self.resume(self.init(), cancelled)
        self.assertEqual(stopped["reason"], "cancelled")
        self.assertEqual(self.resume(stopped["journal"]["head"])["reason"], "candidate")
        self.assertEqual(self.calls, [0, 1, 2])

    def test_overrun_blocks_even_a_candidate(self):
        def expensive(*args):
            return {**self.evaluate(*args), "uncontaminated": True, "labels": 1}

        outcome = self.resume(self.init(), expensive)
        self.assertEqual(outcome["reason"], "overrun")
        self.assertEqual(outcome["journal"]["attempts"][0]["state"], "failed")
        self.assertEqual(self.resume(outcome["journal"]["head"])["reason"], "overrun")
        self.assertEqual(self.calls, [0])

    def test_preflight_no_dispatch_on_budget_or_changed_plan(self):
        self.policy["limits"]["seconds"] = 4
        head = self.init()
        self.assertEqual(self.resume(head)["reason"], "budget")
        self.plan["trials"][-1]["seed"] = 12
        with self.assertRaises(ValueError):
            self.resume(head)
        self.assertFalse(self.calls)
