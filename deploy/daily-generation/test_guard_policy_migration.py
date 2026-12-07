"""Offline cost-guard policy rebind: completed history, CAS/replay and next-day limits."""
import contextlib
import copy
from datetime import timedelta
import importlib
import io
import json
import sys
import unittest
from unittest.mock import patch

import test_scheduled_run as fixtures

s = fixtures.scheduler
sys.modules["scheduled_run"] = s
m = importlib.import_module("guard_policy_migration")

GUARD = {"schema_version": 1, "daily_cost_limit_usd": "2.00", "attempt_cost_reserve_usd": "0.10",
         "unknown_cost_reserve_usd": "0.20", "paid_failure_limit": 3}
JOURNAL = "scheduled/journal.json"


class GuardPolicyMigrationTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.MixedScheduleTests("runTest")
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.mixed(enabled=True, feed_valid_days=None)
        self.assertEqual(f.supervisor().run(apply=True)["status"], "complete")
        # Server shape: an earlier reviewed success-only migration bound the
        # journal to the uncapped schema-3 policy; the last day is complete.
        f.policy = {**copy.deepcopy(f.policy), "schema_version": 3, "max_attempts": None}
        journal = s.read_json(f.state / JOURNAL)
        journal["policy_sha256"] = s.digest(f.policy)
        s.save_json(f.state / JOURNAL, journal)
        self.old_policy = f.release / "success-target-policy.json"
        s.save_json(self.old_policy, f.policy)
        self.old = f.supervisor()
        (f.root / "policies").mkdir()
        self.new_policy = f.root / "policies" / "cost-guard-policy.json"
        self.backup = f.root / "guard-backup"
        self.probes = []
        self.migration = self.make()
        self.plan = self.migration.plan()
        self.plan_sha = s.digest(self.plan)

    def quiet(self):
        self.probes.append("read-only")

    def make(self, **changes):
        options = {"old_policy_path": self.old_policy, "cost_guard": copy.deepcopy(GUARD),
                   "reason": "Approved 40 attempts and a USD 2.00 daily guard",
                   "approved_at": "2026-11-26T09:00:00+09:00", "quiescent": self.quiet, **changes}
        return m.Migration(self.old, self.new_policy, self.backup, **options)

    def snapshot(self):
        return {p.relative_to(self.f.state).as_posix(): p.read_bytes() for p in self.f.state.rglob("*") if p.is_file()}

    def test_plan_is_read_only_and_shows_only_the_limit_change(self):
        before, calls = self.snapshot(), len(self.f.calls)
        self.assertEqual(self.migration.plan(), self.plan)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.f.calls), calls)
        self.assertEqual(self.probes, [])
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.new_policy.exists())
        self.assertEqual(self.plan["new_policy"],
                         {**self.old.policy, "schema_version": 2, "max_attempts": 40, "cost_guard": GUARD})
        self.assertEqual(set(self.plan["before_files"]), {JOURNAL})
        raw = json.dumps(self.plan)
        self.assertNotIn("synthetic", raw)
        self.assertNotIn("https://example.invalid", raw)

    def test_apply_rebinds_only_the_journal_and_next_day_seals_forty_and_guard(self):
        before, calls = self.snapshot(), len(self.f.calls)
        report = self.migration.apply(self.plan, self.plan_sha)
        self.assertEqual((report["status"], report["max_attempts"], report["cost_guard"]),
                         ("cost_guard_migrated_inactive", 40, GUARD))
        self.assertEqual((report["generation_enabled"], report["llm_calls"], report["service_db_writes"]), (False, 0, 0))
        self.assertEqual(len(self.f.calls), calls)
        after = self.snapshot()
        self.assertEqual(set(after), set(before))
        self.assertEqual({name for name in before if before[name] != after[name]}, {JOURNAL})
        self.assertEqual(s.read_json(self.old_policy), self.old.policy)
        self.assertEqual(s.read_json(self.new_policy), self.plan["new_policy"])
        self.assertEqual(s.file_sha(self.new_policy), report["new_policy_file_sha256"])
        journal = self.migration.new.load_journal()
        self.assertEqual(journal["days"], self.plan["source_journal"]["days"])
        self.assertEqual(len(journal["cost_guard_binding_history"]), 1)
        with self.assertRaisesRegex(s.ScheduleError, "schedule_configuration_changed"):
            self.old.load_journal()
        self.assertEqual((self.backup / "before-0.bin").read_bytes(), before[JOURNAL])
        # The same reviewed plan replays exactly, without a second history entry.
        receipt = (self.backup / "receipt.json").read_bytes()
        self.assertEqual(self.make().apply(self.plan, self.plan_sha), report)
        self.assertEqual(self.snapshot(), after)
        self.assertEqual((self.backup / "receipt.json").read_bytes(), receipt)
        # The next scheduled day is planned with 40 new slots and the sealed guard.
        self.f.policy = s.read_json(self.new_policy)
        self.f.now += timedelta(days=1)
        self.assertEqual(self.f.supervisor().run(apply=True)["status"], "complete")
        plan_args = [args for stage, args in self.f.calls if stage == "plan"][-1]
        self.assertNotIn("--success-target-only", plan_args)
        self.assertEqual([plan_args[plan_args.index(flag) + 1] for _, flag in s.GUARD_ARGUMENTS],
                         ["2.00", "0.10", "0.20", "3"])
        entry = self.f.entry()
        day = s.read_json(self.f.state / entry["directory"] / "plan.json")
        self.assertEqual((day["daily_policy"]["max_attempts"], day["daily_policy"]["cost_guard"]), (40, GUARD))
        parent = s.read_json(self.f.state / entry["source"])
        self.assertEqual(day["config"]["max_new_jobs"], sum(row["counts_slot"] for row in parent["records"]) + 40)

    def test_crash_before_journal_rebind_finishes_from_the_same_reviewed_plan(self):
        before = self.snapshot()
        actual = s.atomic_bytes
        def crash(path, raw, **kwargs):
            if path == self.old.journal_path:
                raise fixtures.SimulatedCrash("journal")
            return actual(path, raw, **kwargs)
        with patch.object(s, "atomic_bytes", crash), self.assertRaises(fixtures.SimulatedCrash):
            self.migration.apply(self.plan, self.plan_sha)
        self.assertTrue(self.new_policy.exists())
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.old.load_journal(), self.plan["source_journal"])
        with self.assertRaisesRegex(s.ScheduleError, "schedule_configuration_changed"):
            self.migration.new.load_journal()
        self.assertEqual(self.make().apply(self.plan, self.plan_sha)["status"], "cost_guard_migrated_inactive")
        self.assertEqual((self.backup / "before-0.bin").read_bytes(), before[JOURNAL])
        self.assertEqual(len(self.migration.new.load_journal()["cost_guard_binding_history"]), 1)

    def test_empty_schedule_rebinds_with_null_last_completed_date(self):
        # 과거 완료 날을 모두 건너뛴 '새 출발'(days=[]) 상태에서도 상한 정책으로 재바인딩된다.
        journal = s.read_json(self.f.state / JOURNAL)
        journal["days"] = []
        s.save_json(self.f.state / JOURNAL, journal)
        migration = self.make()
        plan = migration.plan()
        self.assertEqual(plan["source_journal"]["days"], [])
        report = migration.apply(plan, s.digest(plan))
        self.assertEqual((report["status"], report["max_attempts"]), ("cost_guard_migrated_inactive", 40))
        self.assertIsNone(report["last_completed_date"])
        new_journal = migration.new.load_journal()
        self.assertEqual(new_journal["days"], [])
        self.assertEqual(new_journal["policy_sha256"], migration.new.policy_sha)
        self.assertIsNone(new_journal["cost_guard_binding_history"][-1]["last_completed_date"])

    def guarded_after_one_day(self):
        """Server shape on 12/7: guarded 0.10 schedule whose last guarded day is complete."""
        self.migration.apply(self.plan, self.plan_sha)
        self.f.policy = s.read_json(self.new_policy)
        self.f.now += timedelta(days=1)
        self.assertEqual(self.f.supervisor().run(apply=True)["status"], "complete")
        return self.f.supervisor()

    def update(self, guarded, guard, **changes):
        options = {"old_policy_path": self.new_policy, "cost_guard": copy.deepcopy(guard),
                   "reason": "Raise the per-attempt reserve to USD 0.20",
                   "approved_at": "2026-11-27T09:00:00+09:00", "quiescent": self.quiet,
                   "replace_guard": True, **changes}
        return m.Migration(guarded, self.f.root / "policies" / "cost-guard-policy-update.json",
                           self.f.root / "guard-update-backup", **options)

    def test_existing_guard_amounts_change_only_from_the_next_day(self):
        guarded = self.guarded_after_one_day()
        sealed_entry = self.f.entry()
        raised = {**GUARD, "attempt_cost_reserve_usd": "0.20"}
        migration = self.update(guarded, raised)
        plan = migration.plan()
        self.assertEqual(plan["purpose"], "inactive_schedule_cost_guard_update")
        self.assertEqual(plan["new_policy"], {**guarded.policy, "cost_guard": raised})
        before = self.snapshot()
        report = migration.apply(plan, s.digest(plan))
        self.assertEqual((report["status"], report["max_attempts"], report["cost_guard"]),
                         ("cost_guard_updated_inactive", 40, raised))
        after = self.snapshot()
        self.assertEqual({name for name in before if before[name] != after[name]}, {JOURNAL})
        journal = migration.new.load_journal()
        self.assertEqual(journal["days"], plan["source_journal"]["days"])
        self.assertEqual(len(journal["cost_guard_binding_history"]), 2)
        with self.assertRaisesRegex(s.ScheduleError, "schedule_configuration_changed"):
            guarded.load_journal()
        # The completed day keeps its sealed 0.10 plan; only the next day seals 0.20.
        sealed = s.read_json(self.f.state / sealed_entry["directory"] / "plan.json")
        self.assertEqual(sealed["daily_policy"]["cost_guard"], GUARD)
        self.f.policy = s.read_json(migration.new_policy_path)
        self.f.now += timedelta(days=1)
        self.assertEqual(self.f.supervisor().run(apply=True)["status"], "complete")
        plan_args = [args for stage, args in self.f.calls if stage == "plan"][-1]
        self.assertEqual([plan_args[plan_args.index(flag) + 1] for _, flag in s.GUARD_ARGUMENTS],
                         ["2.00", "0.20", "0.20", "3"])
        entry = self.f.entry()
        day = s.read_json(self.f.state / entry["directory"] / "plan.json")
        self.assertEqual((day["daily_policy"]["max_attempts"], day["daily_policy"]["cost_guard"]), (40, raised))
        parent = s.read_json(self.f.state / entry["source"])
        self.assertEqual(day["config"]["max_new_jobs"], sum(row["counts_slot"] for row in parent["records"]) + 40)

    def test_guard_update_requires_a_guarded_forty_attempt_policy_and_a_real_change(self):
        with self.assertRaisesRegex(s.ScheduleError, "guard_update_requires_guarded_policy"):
            self.make(replace_guard=True)
        guarded = self.guarded_after_one_day()
        with self.assertRaisesRegex(s.ScheduleError, "guard_update_requires_changed_guard"):
            self.update(guarded, GUARD)
        with self.assertRaisesRegex(s.ScheduleError, "invalid_schedule_cost_guard"):
            self.update(guarded, {**GUARD, "attempt_cost_reserve_usd": "2.10"})
        with self.assertRaisesRegex(s.ScheduleError, "guard_migration_requires_unguarded_policy"):
            self.update(guarded, {**GUARD, "attempt_cost_reserve_usd": "0.20"}, replace_guard=False)
        journal = s.read_json(self.f.state / JOURNAL)
        journal["days"][-1]["phase"] = "generating"
        s.save_json(self.f.state / JOURNAL, journal)
        with self.assertRaisesRegex(s.ScheduleError, "guard_migration_requires_completed_schedule"):
            self.update(guarded, {**GUARD, "attempt_cost_reserve_usd": "0.20"}).plan()

    def test_cli_replace_flag_plans_a_guard_amount_update(self):
        guarded = self.guarded_after_one_day()
        update_policy, update_backup = self.f.root / "policies" / "update.json", self.f.root / "update-backup"
        argv = ["--policy", str(self.new_policy), "--policy-sha256", s.digest(guarded.policy),
                "--runtime-env", str(self.f.env), "--release-dir", str(self.f.release),
                "--state-root", str(self.f.state), "--new-policy", str(update_policy),
                "--backup-dir", str(update_backup), "--daily-cost-limit-usd", "2.00",
                "--attempt-cost-reserve-usd", "0.20", "--unknown-cost-reserve-usd", "0.20",
                "--paid-failure-limit", "3", "--reason", "Raise the per-attempt reserve to USD 0.20",
                "--approved-at", "2026-11-27T09:00:00+09:00"]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(m.main(argv), 2)
        self.assertEqual(json.loads(output.getvalue())["error"], "guard_migration_requires_unguarded_policy")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(m.main(argv + ["--replace-existing-guard"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["plan"]["purpose"], "inactive_schedule_cost_guard_update")
        self.assertEqual(report["plan"]["new_policy"], {**guarded.policy, "cost_guard": {
            **GUARD, "attempt_cost_reserve_usd": "0.20"}})
        self.assertFalse(update_backup.exists())
        self.assertFalse(update_policy.exists())

    def test_unfinished_day_changed_inputs_or_active_schedule_block_before_any_write(self):
        before = self.snapshot()
        for case in ("digest", "quiescence", "old_policy", "checkpoint", "journal"):
            with self.subTest(case=case):
                migration, target = self.make(), None
                if case == "quiescence":
                    def active():
                        raise s.ScheduleError("schedule_must_be_stopped")
                    migration.quiescent = active
                elif case == "old_policy":
                    target = self.old_policy
                elif case == "checkpoint":
                    target = self.f.state / self.plan["source_journal"]["days"][-1]["checkpoint"]
                elif case == "journal":
                    target = self.f.state / JOURNAL
                original = target.read_bytes() if target else None
                if target:
                    target.write_bytes(original + b" ")
                with self.assertRaises(s.ScheduleError):
                    migration.apply(self.plan, "0" * 64 if case == "digest" else self.plan_sha)
                if target:
                    target.write_bytes(original)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(self.backup.exists())
                self.assertFalse(self.new_policy.exists())
        for phase in ("blocked", "reconciled_paused", "generating", "importing"):
            with self.subTest(phase=phase):
                journal = s.read_json(self.f.state / JOURNAL)
                journal["days"][-1]["phase"] = phase
                journal["days"][-1].setdefault("failure_recoveries", [{"receipt": "r.json", "receipt_sha256": "0" * 64}])
                s.save_json(self.f.state / JOURNAL, journal)
                with self.assertRaisesRegex(s.ScheduleError, "guard_migration_requires_completed_schedule"):
                    self.make().plan()
                s.atomic_bytes(self.f.state / JOURNAL, before[JOURNAL])

    def test_only_unguarded_policies_valid_guards_and_safe_paths_are_accepted(self):
        for guard in ({**GUARD, "daily_cost_limit_usd": "2"}, {**GUARD, "paid_failure_limit": 0},
                      {**GUARD, "attempt_cost_reserve_usd": "2.10"}, {**GUARD, "extra": 1}):
            with self.subTest(guard=guard), self.assertRaisesRegex(s.ScheduleError, "invalid_schedule_cost_guard"):
                self.make(cost_guard=guard)
        for changes, code in (({"approved_at": "2026-11-26T09:00:00"}, "guard_migration_approval_time_required"),
                              ({"approved_at": "2026-11-27T09:00:00+09:00"}, "guard_migration_approval_time_required"),
                              ({"reason": ""}, "guard_migration_reason_required"),
                              ({"reason": "two\nlines"}, "guard_migration_reason_required")):
            with self.subTest(changes=changes), self.assertRaisesRegex(s.ScheduleError, code):
                self.make(**changes)
        for policy, backup in ((self.f.state / "cost-guard-policy.json", self.backup),
                               (self.backup / "cost-guard-policy.json", self.backup),
                               (self.old_policy, self.backup),
                               (self.new_policy, self.f.state / "guard-backup")):
            with self.subTest(policy=policy, backup=backup), \
                    self.assertRaisesRegex(s.ScheduleError, "unsafe_guard_migration_paths"):
                m.Migration(self.old, policy, backup, old_policy_path=self.old_policy, cost_guard=GUARD,
                            reason="Approved", approved_at="2026-11-26T09:00:00+09:00", quiescent=self.quiet)
        guarded = self.migration.new
        with self.assertRaisesRegex(s.ScheduleError, "guard_migration_requires_unguarded_policy"):
            m.Migration(guarded, self.f.root / "policies" / "again.json", self.f.root / "again-backup",
                        old_policy_path=self.old_policy, cost_guard=GUARD, reason="Approved",
                        approved_at="2026-11-26T09:00:00+09:00", quiescent=self.quiet)
        # A capped unguarded schedule keeps its schema and only gains the guard.
        capped = s.Supervisor(policy={**self.old.policy, "schema_version": 2, "max_attempts": 40},
            reviewed_sha256=s.digest({**self.old.policy, "schema_version": 2, "max_attempts": 40}),
            state_root=self.f.state, runtime_env=self.f.env, release_dir=self.f.release,
            now=lambda: self.f.now, runner=self.f.runner, owner=None)
        capped_file = self.f.release / "capped-policy.json"
        s.save_json(capped_file, capped.policy)
        migration = m.Migration(capped, self.new_policy, self.backup, old_policy_path=capped_file,
                                cost_guard=GUARD, reason="Approved", approved_at="2026-11-26T09:00:00+09:00",
                                quiescent=self.quiet)
        self.assertEqual(migration.new_policy, {**capped.policy, "cost_guard": GUARD})

    def test_changed_backup_or_new_policy_cannot_be_replayed(self):
        self.migration.apply(self.plan, self.plan_sha)
        for path in (self.backup / "before-0.bin", self.new_policy):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.chmod(0o600)
                path.write_bytes(original + b" ")
                after = self.snapshot()
                with self.assertRaises(s.ScheduleError):
                    self.make().apply(self.plan, self.plan_sha)
                self.assertEqual(self.snapshot(), after)
                path.write_bytes(original)

    def test_cli_plan_matches_and_reviewed_plan_requires_apply(self):
        policy_sha = s.digest(self.old.policy)
        argv = ["--policy", str(self.old_policy), "--policy-sha256", policy_sha, "--runtime-env", str(self.f.env),
                "--release-dir", str(self.f.release), "--state-root", str(self.f.state),
                "--new-policy", str(self.new_policy), "--backup-dir", str(self.backup),
                "--daily-cost-limit-usd", "2.00", "--attempt-cost-reserve-usd", "0.10",
                "--unknown-cost-reserve-usd", "0.20", "--paid-failure-limit", "3",
                "--reason", "Approved 40 attempts and a USD 2.00 daily guard",
                "--approved-at", "2026-11-26T09:00:00+09:00"]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(m.main(argv), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["plan"], self.plan)
        self.assertEqual(report["plan_sha256"], self.plan_sha)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(m.main(argv + ["--reviewed-plan-sha256", self.plan_sha]), 2)
        self.assertEqual(json.loads(output.getvalue())["error"], "apply_required_for_reviewed_plan")
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.new_policy.exists())


if __name__ == "__main__":
    unittest.main()
