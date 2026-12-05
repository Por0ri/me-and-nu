"""No providers: a sealed 40-attempt day also stops before its money limit."""
import contextlib
from copy import deepcopy
from decimal import Decimal
import hashlib
import io
import json
import unittest
from unittest.mock import Mock, patch

import test_daily_count_plan as count_plan
import test_daily_success_only as success_only
import test_rag_daily as daily
from test_rag_attempt_failure import GUARD, RATE_LIMITED, guard_policy, make_job
from menu_worker.bounded_generation import StopRun, read_json, write_json
from menu_worker.daily_limits import (DailyLimitError, build_limit_revision, effective_daily_attempt_limit,
    effective_total_attempt_limit)
from menu_worker.daily_resume import activate_plan, build_plan, main, validate_child, validate_policy_history
from menu_worker.rag_attempt_failure import MARKER

SMALL = {**GUARD, "daily_cost_limit_usd": "0.10", "attempt_cost_reserve_usd": "0.05",
         "unknown_cost_reserve_usd": "0.05"}


class GuardedPlanTests(unittest.TestCase):
    setUp = count_plan.DailyCountPlanTests.setUp
    plan = count_plan.DailyCountPlanTests.plan
    article = count_plan.DailyCountPlanTests.article
    read_result = count_plan.DailyCountPlanTests.read_result
    activate = count_plan.DailyCountPlanTests.activate
    append_rows = count_plan.DailyCountPlanTests.append_rows

    def test_guard_is_sealed_into_the_forty_attempt_day_policy(self):
        unguarded, plan = self.plan(), self.plan(daily_cost_guard=deepcopy(GUARD))
        policy = plan["daily_policy"]
        self.assertEqual(policy["cost_guard"], GUARD)
        self.assertEqual((policy["schema_version"], policy["max_attempts"], policy["success_target"]), (3, 40, 20))
        self.assertEqual(plan["config"]["max_new_jobs"], unguarded["config"]["max_new_jobs"])
        self.assertNotEqual(plan["day_policy_sha256"], unguarded["day_policy_sha256"])
        state, _ = self.activate(plan)
        self.assertEqual(state["daily_policy"]["cost_guard"], GUARD)
        validate_policy_history(state)
        changed = deepcopy(state)
        for policy in (changed["daily_policy"], changed["daily_policies"][-1]):
            policy["cost_guard"]["daily_cost_limit_usd"] = "2"
        with self.assertRaises((StopRun, DailyLimitError)):
            validate_policy_history(changed)

    def test_guard_never_widens_or_replaces_the_count_limits(self):
        with self.assertRaisesRegex(StopRun, "cost_guard_requires_forty_attempt_count_policy"):
            self.plan(daily_cost_guard=deepcopy(GUARD), success_target_only=True)
        with self.assertRaisesRegex(StopRun, "cost_guard_requires_forty_attempt_count_policy"):
            self.plan(daily_cost_guard=deepcopy(GUARD), daily_budget_usd="2.00", deadline="2026-11-24T23:00:00+09:00")
        for guard in ({**GUARD, "daily_cost_limit_usd": "2"}, {**GUARD, "paid_failure_limit": 0},
                      {**GUARD, "extra": True}):
            with self.subTest(guard=guard), self.assertRaises(DailyLimitError):
                self.plan(daily_cost_guard=guard)

    def test_cli_seals_all_four_limits_or_none(self):
        args = ["--source-checkpoint", str(self.source), "--source-sha256", self.sha,
                "--checkpoint", str(self.child), "--policy-date", "2026-11-24",
                "--delivery-root", str(self.inbox)]
        guard = ["--daily-cost-limit-usd", "2.00", "--attempt-cost-reserve-usd", "0.10",
                 "--unknown-cost-reserve-usd", "0.20", "--paid-failure-limit", "3"]
        with patch("menu_worker.daily_resume.time.time", return_value=self.now), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*args, *guard]), 0)
        self.assertEqual(json.loads(out.getvalue())["plan"]["daily_policy"]["cost_guard"], GUARD)
        with patch("menu_worker.daily_resume.time.time", return_value=self.now), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*args, *guard[:6]]), 2)
        self.assertEqual(json.loads(out.getvalue())["error"], "cost_guard_requires_all_limits")
        self.assertFalse(self.child.exists())


class GuardAfterSuccessOnlyTests(unittest.TestCase):
    fixture = success_only.SuccessOnlyTests.fixture

    def test_day_after_a_success_only_revision_is_planned_with_forty_and_the_guard(self):
        # Production shape: 11/27 was revised to success-only, then the
        # schedule policy is rebound to 40 attempts plus the money guard.
        f = self.fixture(unlimited=False)
        state = read_json(f.f.child)
        state.update(status="stopped", stop_reason="operator_paused")
        revision = build_limit_revision(state, reason="Approved unlimited attempt count",
                                        approved_at="2026-11-24T11:00:00+09:00")
        state["daily_limit_revisions"] = [revision]
        state.update(status="running", stop_reason=None)
        write_json(f.f.child, state)
        f.f.store.outcomes = ["skipped"] * 40 + ["ready_for_staging"] * 20
        f.controller().run()
        current = read_json(f.f.child)
        self.assertIsNone(effective_total_attempt_limit(current))
        sha = hashlib.sha256(f.f.child.read_bytes()).hexdigest()
        plan = build_plan(source=f.f.child, source_sha256=sha, checkpoint=f.f.root / "next.json",
            policy_date="2026-11-25", delivery_root=f.f.inbox, routes=f.routes,
            now=f.f.now + 86400, daily_cost_guard=deepcopy(GUARD))
        policy = plan["daily_policy"]
        self.assertEqual((policy["schema_version"], policy["max_attempts"], policy["cost_guard"]), (3, 40, GUARD))
        self.assertEqual((policy["prior_slots"], plan["config"]["max_new_jobs"]), (64, 104))
        next_state, _ = activate_plan(plan, store=f.f.store, read_result=f.f.read_result, now=f.f.now + 86400)
        self.assertEqual(next_state["daily_limit_revisions"], [revision])
        self.assertEqual((effective_daily_attempt_limit(next_state), effective_total_attempt_limit(next_state)), (40, 104))
        self.assertEqual(next_state["records"], current["records"])
        validate_policy_history(next_state)
        validate_child(next_state, current, plan)


class DailyMoneyLimitTests(unittest.TestCase):
    def setUp(self):
        self.base = daily.MixedDailyTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.costs = []

    def controller(self, guard=GUARD):
        if guard is not None:
            guard_policy(self.base.controller(), guard)
        self.base.rag.result = self.result
        controller = self.base.controller()
        controller.discover = lambda *_: {"articles": [], "discovered": 0}
        return controller

    def result(self, job):
        # Costs are assigned in job creation order; the last value repeats.
        order = list(self.base.rag.rows).index(job["job_id"])
        cost = self.costs[min(order, len(self.costs) - 1)]
        return {"producer": "ani_rag", "usage_records": [{"estimated_cost_usd": cost}],
                "cost_accounting": {"complete": True}}

    def today(self, controller):
        return controller.state["records"][controller.state["daily_policy"]["start_record_index"]:]

    def test_no_attempt_starts_once_the_limit_minus_its_reserve_is_spent(self):
        self.costs = ["0.02"]
        controller = self.controller(SMALL)
        with self.assertRaisesRegex(StopRun, "daily_budget_reached"):
            controller.run()
        self.assertEqual((controller.state["status"], controller.state["stop_reason"]), ("stopped", "daily_budget_reached"))
        self.assertEqual(len(self.today(controller)), 3)
        self.assertEqual(sum(Decimal(row["estimated_cost_usd"]) for row in self.today(controller)), Decimal("0.06"))
        report = controller.summary()
        self.assertEqual((report["daily_charged_usd"], report["daily_cost_limit_usd"]), ("0.06000000", "0.10"))
        self.assertEqual(len(self.base.rag.published), 3)
        resumed = self.base.controller()
        resumed.run()
        self.assertEqual(len(self.base.rag.published), 3)

    def test_one_measured_attempt_above_its_reserve_ends_the_day_at_once(self):
        self.costs = ["0.12"]
        controller = self.controller()
        with self.assertRaisesRegex(StopRun, "attempt_cost_exceeded_reserve"):
            controller.run()
        self.assertEqual(len(self.today(controller)), 1)
        self.assertEqual(controller.summary()["daily_charged_usd"], "0.12000000")

    def test_overshoot_is_bounded_by_the_single_last_attempt(self):
        self.costs = ["0.04", "0.09", "0.01"]
        controller = self.controller(SMALL)
        with self.assertRaisesRegex(StopRun, "attempt_cost_exceeded_reserve"):
            controller.run()
        spent = sum(Decimal(row["estimated_cost_usd"]) for row in self.today(controller))
        self.assertEqual((len(self.today(controller)), spent), (2, Decimal("0.13")))
        limit, reserve = Decimal(SMALL["daily_cost_limit_usd"]), Decimal(SMALL["attempt_cost_reserve_usd"])
        self.assertLessEqual(spent, limit - reserve + Decimal("0.09"))

    def test_unknown_failure_reserves_count_toward_the_limit_but_not_the_single_attempt_stop(self):
        def submit(request, receipt):
            created = make_job(request, receipt, usage=RATE_LIMITED)
            self.base.rag.rows[created["job_id"]] = created
            return deepcopy(created) | {"created": True}
        self.base.rag.submit = submit
        guard = {**GUARD, "daily_cost_limit_usd": "0.50"}
        controller = self.controller(guard)
        controller.rag_publish = lambda _job_id: None
        controller.rag_read_result = Mock(side_effect=AssertionError("Failed attempts have no reviewed result"))
        with self.assertRaisesRegex(StopRun, "daily_budget_reached"):
            controller.run()
        today = self.today(controller)
        self.assertEqual(len(today), 2)
        self.assertTrue(all(row.get(MARKER) for row in today))
        self.assertEqual(controller.summary()["daily_charged_usd"], "0.42462000")

    def test_unguarded_day_keeps_its_original_rules(self):
        self.costs = ["0.12"]
        controller = self.controller(None)
        record = controller.reserve_rag(controller.collect_rag()[0])
        controller.handle(record)
        self.assertEqual(record["estimated_cost_usd"], "0.12000000")
        self.assertIsNone(controller.daily_stop_reason())
        self.assertNotIn("daily_charged_usd", controller.summary())


if __name__ == "__main__":
    unittest.main()
