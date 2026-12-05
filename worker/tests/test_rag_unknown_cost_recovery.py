"""No database or providers: the reviewed 11/27-style unknown-cost RAG recovery."""
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch

import test_rag_daily as daily
from test_rag_attempt_failure import fail_next
from menu_worker import failure_recovery
from menu_worker import rag_unknown_cost_recovery as recovery
from menu_worker.bounded_generation import StopRun, read_json
from menu_worker.bounded_resume import digest, totals
from menu_worker.daily_resume import resume_failure_recovery, timestamp, validate_failure_resume
from menu_worker.rag_attempt_failure import MARKER, closed_costs, verify_failed_attempt
from menu_worker.rag_daily_runtime import verify_rag_completion

REASON = "11/27 OpenAI credit exhaustion lost usage; close with reviewed unknown-cost reserve"


class SnapshotCursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class SnapshotJobs:
    """Serves RagStore.get's two read-only queries from a fixed table snapshot."""
    def __init__(self, snapshot):
        self.snapshot = snapshot

    @contextmanager
    def _connect(self):
        yield self

    def execute(self, sql, params=()):
        table = "content_rag_generation_attempt" if "content_rag_generation_attempt" in sql else "content_rag_generation_job"
        return SnapshotCursor([deepcopy(row) for row in self.snapshot[table] if row["job_id"] == str(params[0])])


class HistoryGuardStore:
    def __init__(self, snapshot):
        self.jobs = SnapshotJobs(snapshot)

    @contextmanager
    def generation_history_guard(self):
        yield lambda: None


class UnknownCostRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.base = daily.MixedDailyTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.controller = self.base.controller()
        self.controller.discover = lambda *_: {"articles": [], "discovered": 0}
        self.record, self.job = fail_next(self.base, self.controller, usage=[])
        # Pre-fix production behavior: the unguarded day stops with the lost ledger.
        with self.assertRaisesRegex(StopRun, "rag_usage_requires_reconciliation"):
            self.controller.finish_job(self.record)
        self.checkpoint = Path(self.controller.path)
        self.root = Path(self.controller.config["artifact_root"])
        self.snapshot = {"content_generation_job": [], "content_generation_attempt": [],
            "content_rag_generation_job": [{k: v for k, v in self.job.items() if k != "attempts"}],
            "content_rag_generation_attempt": deepcopy(self.job["attempts"])}

    def sha(self):
        return recovery._raw_sha(self.checkpoint)

    def plan(self, reserve="0.20", reason=REASON, snapshot=None):
        return recovery._make_plan(self.checkpoint, self.sha(), snapshot or self.snapshot, self.root,
                                   self.job["job_id"], reserve, reason)

    @contextmanager
    def database(self, snapshot=None):
        @contextmanager
        def view(_store, *, lock=False):
            yield deepcopy(snapshot or self.snapshot)

        @contextmanager
        def lock(_store, _run_id):
            yield lambda: None
        with patch.object(recovery, "_database_view", view), patch.object(recovery, "database_lock", lock):
            yield

    def apply(self, plan, snapshot=None):
        with self.database(snapshot):
            return recovery.apply_recovery(plan, expected_plan_sha256=digest(plan),
                                           store=HistoryGuardStore(snapshot or self.snapshot))

    def test_reviewed_recovery_closes_the_lost_usage_attempt_with_an_explicit_reserve(self):
        stopped = read_json(self.checkpoint)
        self.assertEqual((stopped["status"], stopped["stop_reason"]), ("stopped", "rag_usage_requires_reconciliation"))
        self.assertEqual((stopped["records"][-1]["rag_known_partial_usd"], stopped["records"][-1]["state"]), ("0", "reserved"))
        plan = self.plan()
        self.assertEqual((plan["operation"], plan["known_partial_estimated_usd"], plan["unknown_cost_reserve_usd"]),
                         ("reconcile_rag_attempt_unknown_cost", "0.00000000", "0.20000000"))
        self.assertIs(plan["unknown_total"], True)
        self.assertIs(plan["generation_enabled"], False)
        receipt = self.apply(plan)
        state = read_json(self.checkpoint)
        row = state["records"][plan["record_index"]]
        reference = {"receipt_path": str(recovery._paths(plan, digest(plan))[3]), "receipt_sha256": digest(receipt)}
        self.assertEqual((state["status"], state["stop_reason"]), ("stopped", "failure_reconciled_paused"))
        self.assertEqual(state["failure_recovery_audit"][-1], reference)
        self.assertEqual(row["failure_recovery_receipt"], reference)
        self.assertEqual((row["state"], row["execution_status"], row["counts_slot"]), ("complete", "needs_attention", True))
        self.assertEqual((row["rag_known_partial_usd"], row[MARKER]["charged_cost_usd"]), ("0.00000000", "0.20000000"))
        self.assertIsNone(row["estimated_cost_usd"])
        self.assertEqual(closed_costs(row), (Decimal(0), Decimal("0.20")))
        self.assertEqual(state["records"][:-1], stopped["records"][:-1])
        self.assertEqual(self.base.rag.rows[self.job["job_id"]], self.job)
        for path in recovery._paths(plan, digest(plan))[1:]:
            self.assertTrue(path.is_file())
        self.assertEqual(recovery.validate_recovery_record(row), receipt)
        self.assertEqual(failure_recovery.validate_recovery_record(row), receipt)
        self.assertEqual(failure_recovery.validate_recovery_history(state), [receipt])
        self.assertEqual(failure_recovery.validate_recovery_history(
            state, store=HistoryGuardStore(self.snapshot), artifact_root=self.root), [receipt])
        self.base.rag.jobs = SnapshotJobs(self.snapshot)
        verify_rag_completion(row, self.base.rag, lambda _: self.fail("No reviewed result exists"),
                              state=state, artifact_root=self.root)
        verify_failed_attempt(state, row, self.job)
        totals(state)
        self.assertEqual(self.apply(plan), receipt)
        self.assertEqual(read_json(self.checkpoint), state)

        # Host resume after its day: the explicit receipt ends it safely, no new work.
        self.assertEqual(validate_failure_resume(state, digest(receipt), store=None), receipt)
        after_day = timestamp(state["config"]["deadline"]) + 60
        resumed = resume_failure_recovery(deepcopy(state), digest(receipt), store=None, now=after_day)
        self.assertEqual((resumed["status"], resumed["stop_reason"]), ("stopped", "deadline_reached"))
        self.assertEqual(resumed["failure_recovery_resume_audit"][-1]["receipt_sha256"], digest(receipt))
        failure_recovery.validate_recovery_history(resumed)
        totals(resumed)

    def test_unsafe_or_unreviewed_inputs_are_refused_before_any_write(self):
        before = self.checkpoint.read_bytes()
        for reserve in ("0", "0.00", "0.19", "1.01", "abc"):
            with self.subTest(reserve=reserve), self.assertRaises(StopRun):
                self.plan(reserve=reserve)
        with self.assertRaises(StopRun):
            recovery._make_plan(self.checkpoint, self.sha(), self.snapshot, self.root, self.job["job_id"], 0.2, REASON)
        with self.assertRaisesRegex(StopRun, "recovery_operator_reason_required"):
            self.plan(reason="short")
        with self.assertRaisesRegex(StopRun, "recovery_checkpoint_changed"):
            recovery._make_plan(self.checkpoint, "0" * 64, self.snapshot, self.root, self.job["job_id"], "0.20", REASON)
        busy = deepcopy(self.snapshot)
        busy["content_generation_job"] = [{"execution_status": "running"}]
        with self.assertRaisesRegex(StopRun, "recovery_database_not_idle"):
            self.plan(snapshot=busy)
        conflicting = deepcopy(self.snapshot)
        conflicting["content_rag_generation_job"][0]["admission_sha256"] = "b" * 64
        with self.assertRaises(StopRun):
            self.plan(snapshot=conflicting)
        self.assertEqual(self.checkpoint.read_bytes(), before)
        plan = self.plan()
        with self.assertRaisesRegex(StopRun, "recovery_unknown_cost_reserve_required"):
            self.apply({**plan, "unknown_cost_reserve_usd": "0.01000000"})
        with self.assertRaisesRegex(StopRun, "recovery_plan_evidence_changed"):
            self.apply({**plan, "known_partial_estimated_usd": "0.50000000"})
        later = deepcopy(self.snapshot)
        later["content_rag_generation_job"][0]["finished_at"] = "2026-11-24T01:01:05+00:00"
        with self.assertRaisesRegex(StopRun, "recovery_database_changed"):
            self.apply(plan, snapshot=later)
        self.assertEqual(self.checkpoint.read_bytes(), before)

    def test_running_day_or_complete_cost_failure_is_not_this_recovery(self):
        state = read_json(self.checkpoint)
        state.update(status="running", stop_reason=None)
        with self.assertRaisesRegex(StopRun, "rag_recovery_checkpoint_not_stopped"):
            recovery._target(state, self.snapshot, self.job["job_id"], self.root, "0.20000000")
        base = daily.MixedDailyTests()
        base.setUp()
        self.addCleanup(base.doCleanups)
        controller = base.controller()
        controller.discover = lambda *_: {"articles": [], "discovered": 0}
        usage = [{"stage": "card_copy", "estimated_cost_usd": "0.04"}]
        record, job = fail_next(base, controller, status="failed", code="native_rag_failed", usage=usage, complete=True)
        with self.assertRaisesRegex(StopRun, "rag_generation_requires_attention"):
            controller.finish_job(record)
        snapshot = {"content_rag_generation_job": [{k: v for k, v in job.items() if k != "attempts"}],
                    "content_rag_generation_attempt": deepcopy(job["attempts"])}
        with self.assertRaises(StopRun):
            recovery._target(read_json(Path(controller.path)), snapshot, job["job_id"],
                             Path(controller.config["artifact_root"]), "0.20000000")

    def test_changed_receipt_backup_or_record_never_validates(self):
        plan = self.plan()
        receipt = self.apply(plan)
        state = read_json(self.checkpoint)
        row = state["records"][plan["record_index"]]
        for key, value in (("rag_known_partial_usd", "0.01000000"), ("execution_status", "failed"),
                           ("counts_slot", False), ("rag_cost_incomplete", None)):
            changed = {**deepcopy(row), key: value}
            with self.subTest(key=key), self.assertRaises(StopRun):
                recovery.validate_recovery_record(changed)
        changed = deepcopy(row)
        changed[MARKER]["unknown_cost_reserve_usd"] = "0.01000000"
        with self.assertRaises(StopRun):
            recovery.validate_recovery_record(changed)
        receipt_path = Path(row["failure_recovery_receipt"]["receipt_path"])
        original = receipt_path.read_bytes()
        receipt_path.write_bytes(original.replace(b"0.20000000", b"0.01000000"))
        with self.assertRaises(StopRun):
            recovery.validate_recovery_record(row)
        receipt_path.write_bytes(original)
        backup = Path(receipt["checkpoint_backup"])
        saved = backup.read_bytes()
        backup.write_bytes(saved + b" ")
        with self.assertRaisesRegex(StopRun, "failure_recovery_backup_changed"):
            recovery.validate_recovery_record(row)
        backup.write_bytes(saved)
        self.assertEqual(recovery.validate_recovery_record(row), receipt)


if __name__ == "__main__":
    unittest.main()
