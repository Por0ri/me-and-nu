"""No providers: a started RAG failure closes one guarded slot and stops only its day."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock
from uuid import uuid4

import test_rag_daily as daily
from menu_worker.bounded_generation import StopRun
from menu_worker.bounded_resume import digest, totals
from menu_worker.daily_limits import DailyLimitError, build_limit_revision, cost_guard
from menu_worker.rag_attempt_failure import (
    MARKER, close_failed_attempt, closed_costs, credit_exhausted, verify_failed_attempt,
)
from menu_worker.rag_contract import RagRequest
from menu_worker.rag_daily_runtime import verify_rag_completion

GUARD = {"schema_version": 1, "daily_cost_limit_usd": "2.00", "attempt_cost_reserve_usd": "0.10",
         "unknown_cost_reserve_usd": "0.20", "paid_failure_limit": 3}
RATE_LIMITED = [
    {"stage": "query_embedding", "model": "text-embedding-3-small", "tokens": {"input_tokens": 20},
     "estimated_cost_usd": "0.00001", "simulated": False, "usage_complete": False, "error": None},
    {"stage": "card_copy", "model": "gpt-6-luna", "tokens": {"input_tokens": 9000, "output_tokens": 700},
     "estimated_cost_usd": "0.0123", "simulated": False, "usage_complete": True, "error": None},
    {"stage": "detail", "model": "gpt-6-luna", "tokens": None, "estimated_cost_usd": None, "simulated": False,
     "usage_complete": False, "error": "RateLimitError", "error_code": "rate_limit_exceeded", "http_status": 429}]
NO_CREDIT = [{**RATE_LIMITED[2], "error_code": "insufficient_quota"}]
SEALED_FAILURE = [
    {"stage": "card_copy", "model": "gpt-6-luna", "tokens": {"input_tokens": 437089, "output_tokens": 1000},
     "estimated_cost_usd": "0.0447", "simulated": False, "usage_complete": True, "error": None},
    {"stage": "review", "model": "gpt-6-luna", "tokens": {"input_tokens": 100000, "output_tokens": 1000},
     "estimated_cost_usd": "0.015", "simulated": False, "usage_complete": True, "error": None}]


def guard_policy(controller, guard=GUARD):
    """Seal the guard before any of today's reservations, as a new plan would."""
    policy = {**deepcopy(controller.state["daily_policy"]), "cost_guard": deepcopy(guard)}
    controller.state["daily_policy"] = policy
    controller.state["daily_policies"][-1] = deepcopy(policy)
    controller.save()


def make_job(request, receipt, *, status="needs_attention", code="rag_attempt_verification_required",
             usage=RATE_LIMITED, complete=False):
    job_id, attempt_id = str(uuid4()), str(uuid4())
    sealed = status == "failed"
    finished = {"execution_status": status, "error_code": code,
                "generation_started_at": "2026-11-24T01:00:02+00:00", "outcome": None,
                "producer_status": "generation_failed" if sealed else None,
                "result_sha256": "e" * 64 if sealed else None,
                "artifact_path": f"rag/jobs/{job_id}/attempts/{attempt_id}/manifest.json" if sealed else None,
                "usage_records": deepcopy(usage), "cost_complete": complete,
                "finished_at": "2026-11-24T01:01:00+00:00"}
    attempt = {**deepcopy(finished), "attempt_id": attempt_id, "job_id": job_id,
               "claimed_at": "2026-11-24T01:00:01+00:00"}
    return {**deepcopy(finished), "job_id": job_id, "generation_attempt_id": attempt_id,
            "namespace": request.namespace, "work_id": request.work_id, "identity_key": request.identity_key,
            "request": request.as_dict(), "input_sha256": request.input_sha256,
            "reservation_id": receipt["reservation_id"], "admission_receipt": deepcopy(receipt),
            "admission_sha256": digest(receipt), "claim_token": None, "lease_expires_at": None,
            "created_at": "2026-11-24T01:00:00+00:00", "attempts": [attempt]}


def fail_next(base, controller, **job):
    record = controller.reserve_rag(controller.collect_rag()[0])
    request = RagRequest.parse(record["request"]["rag_request"])
    created = make_job(request, record["rag_admission"], **job)
    record.update(job_id=created["job_id"], publish_intent=True, published=True, published_at=controller.now())
    base.rag.rows[created["job_id"]] = created
    controller.save()
    return record, created


def load_observer():
    path = Path(__file__).resolve().parents[2] / "deploy/generation-observability/export_snapshot.py"
    spec = importlib.util.spec_from_file_location("observer_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StartedFailureTests(unittest.TestCase):
    def setUp(self):
        self.base = daily.MixedDailyTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        guard_policy(self.base.controller())
        self.controller = self.isolated(self.base.controller())
        self.root = Path(self.controller.config["artifact_root"])
        self.start = self.controller.state["daily_policy"]["start_record_index"]

    def isolated(self, controller):
        controller.rag_read_result = Mock(side_effect=AssertionError("A failed attempt has no reviewed result"))
        controller.rag_export = Mock(side_effect=AssertionError("A failed attempt cannot export"))
        controller.discover = lambda *_: {"articles": [], "discovered": 0}
        self.published = getattr(self, "published", [])
        controller.rag_publish = self.published.append
        return controller

    def failing_submit(self, **job):
        def submit(request, receipt):
            created = make_job(request, receipt, **job)
            self.base.rag.rows[created["job_id"]] = created
            return deepcopy(created) | {"created": True}
        self.base.rag.submit = submit

    def verify(self, record, state=None):
        verify_rag_completion(record, self.base.rag, self.controller.rag_read_result,
                              state=state or self.controller.state, artifact_root=self.root)

    def test_unknown_cost_failure_closes_one_slot_and_the_next_topic_continues(self):
        record, job = fail_next(self.base, self.controller)
        history, job_before = deepcopy(self.controller.state["records"][:-1]), deepcopy(job)
        self.controller.finish_job(record)
        self.assertEqual(self.base.rag.rows[job["job_id"]], job_before)
        self.assertEqual(self.controller.state["records"][:-1], history)
        self.assertEqual((record["state"], record["execution_status"], record["counts_slot"]),
                         ("complete", "needs_attention", True))
        self.assertIsNone(record["estimated_cost_usd"])
        self.assertIs(record["rag_cost_incomplete"], True)
        self.assertEqual(record["rag_known_partial_usd"], "0.01231000")
        self.assertEqual(record["rag_usage_records"], job["usage_records"])
        marker = record[MARKER]
        self.assertEqual((marker["known_cost_usd"], marker["unknown_cost_reserve_usd"], marker["charged_cost_usd"]),
                         ("0.01231000", "0.20000000", "0.21231000"))
        self.assertEqual(marker["provider_error_codes"], ["rate_limit_exceeded"])
        self.assertEqual(closed_costs(record), (Decimal("0.01231000"), Decimal("0.21231000")))
        self.assertFalse(credit_exhausted(record))
        self.assertEqual((self.controller.state["status"], self.controller.daily_stop_reason()), ("running", None))
        summary = self.controller.summary()
        self.assertEqual((summary["daily_attempts"], summary["daily_successes"]), (1, 0))
        self.assertIn(record["job_id"], summary["daily_unknown_cost_jobs"])
        self.assertIsNone(summary["daily_spent_usd"])
        self.verify(record)
        self.assertTrue(self.controller.validate_run_history())
        totals(self.controller.state)
        self.controller.rag_read_result.assert_not_called()
        self.controller.rag_export.assert_not_called()
        finished = deepcopy(record)
        self.controller.finish_job(record)
        self.assertEqual(record, finished)
        self.assertNotIn(record["canonical_url"], [row["canonical_url"] for row in self.controller.collect_rag()])
        second, _ = fail_next(self.base, self.controller)
        self.assertNotEqual(second["canonical_url"], record["canonical_url"])
        self.assertEqual(second["rag_admission"]["attempt_ordinal"], 2)

    def test_sealed_native_failure_with_complete_usage_keeps_its_measured_cost(self):
        record, job = fail_next(self.base, self.controller, status="failed", code="native_rag_failed",
                                usage=SEALED_FAILURE, complete=True)
        self.controller.finish_job(record)
        self.assertEqual((record["state"], record["execution_status"]), ("complete", "failed"))
        self.assertEqual(record["estimated_cost_usd"], "0.05970000")
        self.assertNotIn("rag_cost_incomplete", record)
        self.assertNotIn("rag_known_partial_usd", record)
        self.assertEqual((record["result_sha256"], record["producer_status"]), (job["result_sha256"], "generation_failed"))
        self.assertIsNone(record[MARKER]["unknown_cost_reserve_usd"])
        self.assertEqual(closed_costs(record), (Decimal("0.05970000"), Decimal("0.05970000")))
        self.assertNotIn(record["job_id"], self.controller.summary()["daily_unknown_cost_jobs"])
        self.verify(record)
        self.controller.rag_read_result.assert_not_called()

    def test_an_unguarded_day_keeps_the_original_fail_closed_stop(self):
        base = daily.MixedDailyTests()
        base.setUp()
        self.addCleanup(base.doCleanups)
        controller = self.isolated(base.controller())
        record, job = fail_next(base, controller)
        with self.assertRaisesRegex(StopRun, "rag_usage_requires_reconciliation"):
            controller.finish_job(record)
        self.assertEqual(record["state"], "reserved")
        self.assertNotIn(MARKER, record)
        self.assertEqual(controller.state["stop_reason"], "rag_usage_requires_reconciliation")
        self.assertEqual(base.rag.rows[job["job_id"]], job)

    def test_third_started_failure_ends_only_the_day_before_new_work(self):
        self.failing_submit()
        with self.assertRaisesRegex(StopRun, "daily_failure_limit_reached"):
            self.controller.run()
        state = self.controller.state
        today = state["records"][self.start:]
        self.assertEqual((state["status"], state["stop_reason"]), ("stopped", "daily_failure_limit_reached"))
        self.assertEqual([row["state"] for row in today], ["complete"] * 3)
        self.assertTrue(all(row.get(MARKER) for row in today))
        self.assertEqual(len(self.published), 3)
        self.assertEqual(sorted(self.published), sorted(row["job_id"] for row in today))
        resumed = self.isolated(self.base.controller())
        report = resumed.run()
        self.assertEqual((report["daily_attempts"], report["daily_successes"]), (3, 0))
        self.assertEqual(len(self.published), 3)

    def test_provider_credit_exhaustion_ends_the_day_after_the_first_failure(self):
        self.failing_submit(usage=NO_CREDIT)
        with self.assertRaisesRegex(StopRun, "provider_credit_exhausted"):
            self.controller.run()
        today = self.controller.state["records"][self.start:]
        self.assertEqual(len(today), 1)
        self.assertTrue(credit_exhausted(today[0]))
        self.assertEqual(today[0][MARKER]["charged_cost_usd"], "0.20000000")
        self.assertEqual(len(self.published), 1)

    def test_contradictory_or_unstarted_evidence_is_never_closed(self):
        record, job = fail_next(self.base, self.controller)
        cases = [("generation_started_at", None), ("execution_status", "failed"),
                 ("error_code", "rag_preflight_failed"), ("error_code", "RAG_LEASE_EXPIRED_BEFORE_GENERATION"),
                 ("cost_complete", None), ("cost_complete", True), ("usage_records", "invalid"),
                 ("usage_records", [{"estimated_cost_usd": "0.01", "error_code": "server_error"}]),
                 ("usage_records", [{"estimated_cost_usd": "0.01", "http_status": 200}]),
                 ("outcome", "held"), ("result_sha256", "a" * 64), ("artifact_path", "unexpected.json"),
                 ("finished_at", None)]
        for at_attempt in (False, True):
            for key, value in cases:
                changed = deepcopy(job)
                (changed["attempts"][0] if at_attempt else changed)[key] = value
                with self.subTest(at_attempt=at_attempt, key=key, value=value), self.assertRaises(StopRun):
                    close_failed_attempt(self.controller.state, record, changed, unknown_cost_reserve_usd="0.20")
        for key, value in (("claim_token", str(uuid4())), ("lease_expires_at", "2026-11-24T01:02:00+00:00"),
                           ("attempts", []), ("attempts", job["attempts"] * 2), ("admission_sha256", "b" * 64),
                           ("reservation_id", str(uuid4())), ("input_sha256", "b" * 64)):
            with self.subTest(key=key), self.assertRaises(StopRun):
                close_failed_attempt(self.controller.state, record, {**job, key: value}, unknown_cost_reserve_usd="0.20")
        # The same ledger change on both rows: the usage itself must be well formed.
        for usage, complete in (([{"estimated_cost_usd": "0.01", "error_code": "server_error"}], False),
                                ([{"estimated_cost_usd": "0.01", "http_status": 200}], False),
                                ([{"estimated_cost_usd": None}], True), (RATE_LIMITED, True),
                                ([{"estimated_cost_usd": True}], False), ([{"estimated_cost_usd": "-1"}], False),
                                (None, False), ([[]], False)):
            changed = deepcopy(job)
            for row in (changed, changed["attempts"][0]):
                row.update(usage_records=deepcopy(usage), cost_complete=complete)
            with self.subTest(usage=usage, complete=complete), self.assertRaises(StopRun):
                close_failed_attempt(self.controller.state, record, changed, unknown_cost_reserve_usd="0.20")
        with self.assertRaises(StopRun):
            close_failed_attempt(self.controller.state, record, job, unknown_cost_reserve_usd="0")
        for key, value in (("rag_delivery", {"job_id": job["job_id"]}), ("rag_known_partial_usd", "0.5"),
                           ("rag_usage_records", []), ("estimated_cost_usd", "0.01"),
                           ("generation_attempt_id", str(uuid4())), ("cost_unknown", True)):
            state = deepcopy(self.controller.state)
            changed = state["records"][-1]
            changed[key] = value
            before = deepcopy(changed)
            with self.subTest(record_key=key), self.assertRaises(StopRun):
                close_failed_attempt(state, changed, job, unknown_cost_reserve_usd="0.20")
            self.assertEqual(changed, before)
        record["rag_known_partial_usd"] = "0.5"
        self.controller.save()
        with self.assertRaises(StopRun):
            self.controller.finish_job(record)
        self.assertEqual(record["state"], "reserved")
        self.assertNotIn(MARKER, record)

    def test_closed_failure_is_rechecked_on_restart_and_after_rollover(self):
        record, job = fail_next(self.base, self.controller)
        self.controller.finish_job(record)
        changed = deepcopy(job)
        changed["finished_at"] = "2026-11-24T01:01:01+00:00"
        self.base.rag.rows[job["job_id"]] = changed
        with self.assertRaises(StopRun):
            self.controller.validate_run_history()
        self.base.rag.rows[job["job_id"]] = job
        for key, value in (("rag_known_partial_usd", "0.00000000"), ("estimated_cost_usd", "0.01231000"),
                           ("rag_cost_incomplete", None), ("rag_usage_records", []), ("counts_slot", False),
                           ("execution_status", "failed")):
            state = deepcopy(self.controller.state)
            state["records"][-1][key] = value
            with self.subTest(key=key), self.assertRaises(StopRun):
                verify_failed_attempt(state, state["records"][-1], job)
        for key, value in (("charged_cost_usd", "0.01231000"), ("unknown_cost_reserve_usd", "0.01000000"),
                           ("provider_error_codes", []), ("job_sha256", "f" * 64)):
            state = deepcopy(self.controller.state)
            state["records"][-1][MARKER][key] = value
            with self.subTest(marker=key), self.assertRaises(StopRun):
                verify_failed_attempt(state, state["records"][-1], job)
        tampered = deepcopy(record)
        tampered[MARKER]["charged_cost_usd"] = "0.01231000"
        with self.assertRaises(StopRun):
            closed_costs(tampered)
        state = deepcopy(self.controller.state)
        tomorrow = {**deepcopy(state["daily_policy"]), "policy_date": "2026-11-25",
                    "start_record_index": len(state["records"])}
        tomorrow.pop("cost_guard")
        state["daily_policies"].append(tomorrow)
        state["daily_policy"] = tomorrow
        verify_failed_attempt(state, state["records"][-1], job)
        totals(state)

    def test_observer_counts_known_part_and_one_unknown_job_without_contract_changes(self):
        record, _ = fail_next(self.base, self.controller)
        self.controller.finish_job(record)
        observer = load_observer()
        today = self.controller.state["records"][self.start:]
        current = observer.costs(today, lambda _: self.fail("No operator receipt exists"))
        self.assertEqual((current["known"], current["reserved"], current["unknown"], current["pending"]),
                         (Decimal("0.01231000"), Decimal(0), 1, 0))
        policy_date = self.controller.state["daily_policy"]["policy_date"]
        now = datetime.fromisoformat(policy_date + "T12:00:00+09:00").astimezone(timezone.utc)
        day, report, history, _ = observer.account(self.controller.state, now=now,
                                                   load_receipt=lambda _: self.fail("Unexpected receipt"))
        self.assertEqual((day, report["attempts"], report["max_attempts"], report["unknown_cost_jobs"]),
                         (policy_date, 1, 40, 1))
        self.assertIsNone(report["total_estimated_cost_usd"])
        self.assertIsNone(history["total_estimated_cost_usd"])


class CostGuardPolicyTests(unittest.TestCase):
    def policy(self, **changes):
        return {"schema_version": 3, "limit_mode": "daily_counts", "max_attempts": 40, "success_target": 20,
                "cost_guard": deepcopy(GUARD), **changes}

    def test_valid_guard_is_returned_as_exact_amounts(self):
        policy = self.policy()
        self.assertEqual(cost_guard(policy), {"daily_cost_limit_usd": Decimal("2.00"),
            "attempt_cost_reserve_usd": Decimal("0.10"), "unknown_cost_reserve_usd": Decimal("0.20"),
            "paid_failure_limit": 3})
        unguarded = self.policy()
        unguarded.pop("cost_guard")
        self.assertIsNone(cost_guard(unguarded))

    def test_malformed_or_uncapped_guards_fail_closed(self):
        bad = [{**GUARD, "daily_cost_limit_usd": value} for value in ("2", "-1.00", "abc", 2.0, "02.00", "0.0")]
        bad += [{**GUARD, "attempt_cost_reserve_usd": "2.01"}, {**GUARD, "unknown_cost_reserve_usd": "0.00"}]
        bad += [{**GUARD, "paid_failure_limit": value} for value in (0, 41, True, "3")]
        bad += [{**GUARD, "extra": 1}, {key: value for key, value in GUARD.items() if key != "paid_failure_limit"},
                {**GUARD, "schema_version": 2}, None, []]
        for guard in bad:
            with self.subTest(guard=guard), self.assertRaises(DailyLimitError):
                cost_guard(self.policy(cost_guard=guard))
        for changes in ({"schema_version": 4, "max_attempts": None}, {"limit_mode": "daily_budget_and_counts"}):
            with self.subTest(changes=changes), self.assertRaises(DailyLimitError):
                cost_guard(self.policy(**changes))

    def test_guarded_day_cannot_be_revised_to_unlimited_attempts(self):
        state = {"daily_policy": self.policy(policy_date="2026-12-03", start_record_index=0),
                 "status": "stopped", "config": {"limit_mode": "daily_counts", "total_budget_usd": None},
                 "records": [], "seen": []}
        state["daily_policies"] = [deepcopy(state["daily_policy"])]
        with self.assertRaises(DailyLimitError):
            build_limit_revision(state, reason="Must not lift a guarded cap", approved_at="2026-12-03T10:00:00+09:00")


if __name__ == "__main__":
    unittest.main()
