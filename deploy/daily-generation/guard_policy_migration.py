"""Bind the next scheduled day to a reviewed 40-attempt policy with a daily USD guard.

With --replace-existing-guard, an already guarded 40-attempt policy changes only
its guard amounts; completed days keep the amounts sealed in their own plans.

File-only and inactive: no worker, provider, database or queue is called, and
quiescence uses the same read-only systemd/Docker checks as the release
migration. It runs only after every scheduled day is complete, so no sealed day
plan, checkpoint, receipt or recovery record is rewritten. Default mode is a
read-only local plan. Apply writes the new immutable policy file outside the
state root, then replaces only the journal's policy digest and appends one
history entry, with private backups and compare-and-swap checks. The same
reviewed plan is replayable after a partial write. The operator changes the
systemd policy binding only after verifying the receipt.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import json
import os
from pathlib import Path

import scheduled_run as schedule
from release_migration import encoded, hash_file, raw_sha, verify_quiescent

JOURNAL = "scheduled/journal.json"


class Migration:
    def __init__(self, old, new_policy_path, backup_dir, *, old_policy_path, cost_guard,
                 reason, approved_at, quiescent=verify_quiescent, replace_guard=False):
        self.old, self.quiescent = old, quiescent
        self.replace_guard = replace_guard is True
        self.old_policy_path = schedule.checked_path(old_policy_path)
        self.new_policy_path = schedule.checked_path(new_policy_path, exists=False)
        self.backup = schedule.checked_path(backup_dir, exists=False)
        schedule.require(callable(quiescent), "quiescence_callback_required")
        schedule.require(isinstance(reason, str) and 0 < len(reason) <= 500 and reason == reason.strip()
                         and reason.isprintable(), "guard_migration_reason_required")
        try:
            approved = datetime.fromisoformat(approved_at)
        except (TypeError, ValueError):
            approved = None
        schedule.require(approved is not None and approved.tzinfo is not None and approved <= old.now(),
                         "guard_migration_approval_time_required")
        self.reason, self.approved_at = reason, approved_at
        if self.replace_guard:
            # Amount update only: the schedule must already be capped and guarded,
            # so schema, attempt limit and every other field stay byte-equal.
            schedule.require("cost_guard" in old.policy and old.policy.get("max_attempts") == 40
                             and old.policy.get("schema_version") == (2 if "rag" in old.policy else 1),
                             "guard_update_requires_guarded_policy")
            schedule.require(cost_guard != old.policy["cost_guard"], "guard_update_requires_changed_guard")
        else:
            schedule.require("cost_guard" not in old.policy, "guard_migration_requires_unguarded_policy")
        schedule.require(self.new_policy_path.suffix == ".json"
                         and self.new_policy_path.parent.is_dir()
                         and self.new_policy_path != self.old_policy_path
                         and not self.new_policy_path.is_relative_to(old.root)
                         and not self.new_policy_path.is_relative_to(self.backup)
                         and not self.backup.is_relative_to(old.root)
                         and self.backup.parent.is_dir(), "unsafe_guard_migration_paths")
        # Only the limits change. Routes, target, seed, release and RAG stay
        # equal; the scheduler re-validates the guard like any other policy.
        self.new_policy = {**copy.deepcopy(old.policy), "schema_version": 2 if "rag" in old.policy else 1,
                           "max_attempts": 40, "cost_guard": copy.deepcopy(cost_guard)}
        self.new = schedule.Supervisor(policy=self.new_policy, reviewed_sha256=schedule.digest(self.new_policy),
            state_root=old.root, runtime_env=old.env_path, release_dir=old.release,
            now=old.now, runner=old.runner, owner=old.owner)
        self.old_policy_sha = schedule.file_sha(self.old_policy_path)
        self.inputs()

    def inputs(self):
        schedule.require(schedule.file_sha(self.old_policy_path) == self.old_policy_sha
                         and schedule.read_json(self.old_policy_path) == self.old.policy
                         and schedule.validate_policy(self.old.policy) == self.old.policy_sha
                         and schedule.validate_policy(self.new.policy) == self.new.policy_sha
                         and schedule.read_bytes(self.old.env_path) == self.old.base_env
                         and self.old.compose_hashes == self.new.compose_hashes
                         and all(schedule.file_sha(self.old.release / name) == sha
                                 for name, sha in self.old.compose_hashes.items()), "guard_migration_input_changed")
        self.old.rag_inputs()

    def names(self, journal):
        days = journal.get("days")
        schedule.require(isinstance(days, list) and all(day.get("phase") == "complete" for day in days),
                         "guard_migration_requires_completed_schedule")
        return [JOURNAL]

    def inventory(self, excluded):
        result = {}
        for path in sorted(self.old.root.rglob("*")):
            schedule.checked_path(path)
            name = path.relative_to(self.old.root).as_posix()
            if path.is_file() and name not in excluded | {"daily-schedule.lock"}:
                result[name] = hash_file(path)
        return result

    def base_plan(self):
        return {"schema_version": 1, "purpose": "inactive_schedule_cost_guard_update" if self.replace_guard
                else "inactive_schedule_cost_guard_migration",
            "state_root": str(self.old.root), "backup_directory": str(self.backup),
            "old_policy_path": str(self.old_policy_path), "old_policy_file_sha256": self.old_policy_sha,
            "new_policy_path": str(self.new_policy_path), "old_policy": self.old.policy,
            "new_policy": self.new_policy, "old_policy_sha256": self.old.policy_sha,
            "new_policy_sha256": self.new.policy_sha, "runtime_environment_sha256": raw_sha(self.old.base_env),
            "compose_sha256": self.old.compose_hashes, "reason": self.reason, "approved_at": self.approved_at,
            "effective": "next_scheduled_day", "generation_enabled": False, "llm_calls": 0,
            "queue_writes": 0, "service_db_writes": 0, "checkpoint_writes": 0}

    def plan(self):
        self.inputs()
        journal = self.old.load_journal()
        names = self.names(journal)
        schedule.require(not self.new_policy_path.exists(), "guard_migration_new_policy_exists")
        return {**self.base_plan(), "source_journal": journal,
                "before_files": {name: schedule.file_sha(self.old.host(name)) for name in names},
                "preserved_files": self.inventory(set(names))}

    def outputs(self, plan):
        journal = copy.deepcopy(plan["source_journal"])
        journal["policy_sha256"] = self.new.policy_sha
        journal.setdefault("cost_guard_binding_history", []).append({
            "plan_sha256": schedule.digest(plan), "backup_directory": str(self.backup),
            "before_policy_sha256": self.old.policy_sha, "after_policy_sha256": self.new.policy_sha,
            "before_journal_sha256": plan["before_files"][JOURNAL],
            "last_completed_date": journal["days"][-1]["date"] if journal["days"] else None,
            "approved_at": self.approved_at, "reason": self.reason})
        return {JOURNAL: encoded(journal)}

    def apply(self, plan, reviewed_sha256):
        schedule.require(schedule.digest(plan) == reviewed_sha256, "reviewed_guard_migration_digest_required")
        schedule.require(set(plan) == set(self.base_plan()) | {"source_journal", "before_files", "preserved_files"}
                         and all(plan.get(key) == value for key, value in self.base_plan().items()),
                         "guard_migration_plan_changed")
        names = self.names(plan["source_journal"])
        schedule.require(set(plan["before_files"]) == set(names), "guard_migration_file_scope_changed")
        outputs = self.outputs(plan)
        new_policy_raw = encoded(self.new_policy)
        manifest = {"plan_sha256": reviewed_sha256, "before_files": plan["before_files"],
                    "after_files": {name: raw_sha(raw) for name, raw in outputs.items()},
                    "new_policy_file_sha256": raw_sha(new_policy_raw),
                    "preserved_files_sha256": schedule.digest(plan["preserved_files"])}
        with schedule.exclusive_lock(self.old.root / "daily-schedule.lock"):
            def check():
                self.inputs()
                self.quiescent()
                schedule.require(self.inventory(set(names)) == plan["preserved_files"],
                                 "guard_migration_preserved_state_changed")
                current = {name: schedule.file_sha(self.old.host(name)) for name in names}
                schedule.require(all(sha in {plan["before_files"][name], manifest["after_files"][name]}
                                     for name, sha in current.items()), "guard_migration_compare_and_swap_failed")
                schedule.checked_path(self.new_policy_path, exists=False)
                schedule.require(not self.new_policy_path.exists()
                                 or schedule.read_bytes(self.new_policy_path) == new_policy_raw,
                                 "guard_migration_new_policy_changed")
                return current

            current = check()
            schedule.checked_path(self.backup, exists=False)
            if not self.backup.exists():
                schedule.require(current == plan["before_files"] and not self.new_policy_path.exists(),
                                 "guard_migration_backup_missing")
                self.backup.mkdir(mode=0o700)
            schedule.require(self.backup.is_dir(), "invalid_guard_migration_backup")
            os.chmod(self.backup, 0o700)
            for number, name in enumerate(names):
                backup = self.backup / f"before-{number}.bin"
                if backup.exists():
                    schedule.require(schedule.file_sha(backup) == plan["before_files"][name],
                                     "guard_migration_backup_changed")
                else:
                    schedule.require(current[name] == plan["before_files"][name], "guard_migration_backup_missing")
                    schedule.atomic_bytes(backup, schedule.read_bytes(self.old.host(name)), immutable=True)
            schedule.save_json(self.backup / "plan.json", plan, immutable=True)
            schedule.atomic_bytes(self.backup / "old-policy.bin", schedule.read_bytes(self.old_policy_path),
                                  immutable=True)
            schedule.save_json(self.backup / "manifest.json", manifest, immutable=True)
            check()
            # Policy file first and journal last. Until the journal is rebound
            # only the old binding validates; afterwards only the new one does.
            # Neither state starts generation, and the new file keeps the old
            # file's owner and readers (read-only), so observers can read it.
            stat = self.old_policy_path.stat()
            schedule.require(os.name == "nt" or stat.st_uid == stat.st_gid, "guard_migration_owner_requires_review")
            schedule.atomic_bytes(self.new_policy_path, new_policy_raw, mode=stat.st_mode & 0o444,
                                  owner=stat.st_uid, immutable=True)
            for name, raw in outputs.items():
                if check()[name] != manifest["after_files"][name]:
                    schedule.atomic_bytes(self.old.host(name), raw)
            check()
            journal = self.new.load_journal()
            schedule.require(journal["days"] == plan["source_journal"]["days"], "guard_migration_history_changed")
            receipt = {"status": "cost_guard_updated_inactive" if self.replace_guard else "cost_guard_migrated_inactive",
                "plan_sha256": reviewed_sha256,
                "new_policy_path": str(self.new_policy_path), "new_policy_sha256": self.new.policy_sha,
                "new_policy_file_sha256": manifest["new_policy_file_sha256"], "max_attempts": 40,
                "cost_guard": self.new_policy["cost_guard"], "last_completed_date": journal["days"][-1]["date"] if journal["days"] else None,
                "effective": "next_scheduled_day", "generation_enabled": False, "llm_calls": 0,
                "queue_writes": 0, "service_db_writes": 0, "checkpoint_writes": 0}
            schedule.save_json(self.backup / "receipt.json", receipt, immutable=True)
            return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--runtime-env", type=Path, required=True)
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--new-policy", type=Path, required=True)
    parser.add_argument("--backup-dir", type=Path, required=True)
    for key, flag in schedule.GUARD_ARGUMENTS:
        parser.add_argument(flag, required=True, type=int if key == "paid_failure_limit" else str)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--approved-at", required=True)
    parser.add_argument("--replace-existing-guard", action="store_true",
                        help="Change only the amounts of an already guarded 40-attempt policy")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-file", type=Path)
    parser.add_argument("--reviewed-plan-sha256")
    args = parser.parse_args(argv)
    try:
        old = schedule.Supervisor(policy=schedule.read_json(args.policy), reviewed_sha256=args.policy_sha256,
            state_root=args.state_root, runtime_env=args.runtime_env, release_dir=args.release_dir)
        guard = {"schema_version": 1, **{key: getattr(args, key) for key, _ in schedule.GUARD_ARGUMENTS}}
        migration = Migration(old, args.new_policy, args.backup_dir, old_policy_path=args.policy,
                              cost_guard=guard, reason=args.reason, approved_at=args.approved_at,
                              replace_guard=args.replace_existing_guard)
        if args.apply:
            schedule.require(os.name == "posix" and os.geteuid() == 0, "migration_requires_server_root")
            schedule.require(args.plan_file is not None, "reviewed_migration_plan_required")
            report = migration.apply(schedule.read_json(args.plan_file), args.reviewed_plan_sha256)
        else:
            schedule.require(args.plan_file is None and args.reviewed_plan_sha256 is None,
                             "apply_required_for_reviewed_plan")
            plan = migration.plan()
            report = {"plan": plan, "plan_sha256": schedule.digest(plan), "generation_enabled": False,
                      "service_db_writes": 0, "checkpoint_writes": 0}
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except Exception as error:
        print(json.dumps({"error": str(error) if isinstance(error, schedule.ScheduleError) else "guard_migration_failed",
                          "generation_enabled": False, "service_db_writes": 0}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
