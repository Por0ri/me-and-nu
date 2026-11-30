"""RAG failure receipts use local fixtures only; no database or provider clients."""
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from menu_worker.rag_contract import digest, validate_request
from menu_worker.rag_diagnostics import failure_summary
from menu_worker.rag_native import RagNativeFailure
from menu_worker.rag_tasks import _directory, execute_delivery, read_sealed_result
from test_rag_contract import receipt, request


class MemoryStore:
    def __init__(self):
        raw = request()
        admission = receipt(raw)
        self.job = {"job_id": str(uuid4()), "generation_attempt_id": str(uuid4()),
            "claim_token": str(uuid4()), "input_sha256": validate_request(raw).input_sha256,
            "admission_sha256": digest(admission), "request": raw, "admission_receipt": admission,
            "execution_status": "queued"}

    @contextmanager
    def generation_guard(self, **_kwargs):
        yield lambda: None

    def claim(self, _job_id):
        if self.job["execution_status"] != "queued":
            return None
        self.job["execution_status"] = "running"
        return self.job.copy()

    def mark_generation_started(self, *_args):
        self.job["generation_started_at"] = "preserved-start-marker"
        return True

    def renew_lease(self, *_args):
        return True

    def complete(self, _job_id, _token, **values):
        self.job.update(values)
        return True

    def get(self, _job_id):
        return self.job


class RagFailureDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.store = MemoryStore()
        self.now = datetime.fromisoformat("2026-11-26T12:00:00+09:00").timestamp()

    def execute(self, native):
        return execute_delivery(self.store, self.root, self.store.job["job_id"],
            preflight=lambda _: None, run_native=native, enabled=True, now=lambda: self.now)

    def test_async_failure_retains_usage_and_safe_metadata_without_relaunch(self):
        usage = [{"stage": "query_embedding", "estimated_cost_usd": "0.001"},
                 {"stage": "generation", "estimated_cost_usd": None, "error": "RateLimitError"}]
        calls = []
        async def fail(_job, _pulse):
            calls.append(True)
            try:
                raise TypeError("sk-fixture-secret private response body")
            except TypeError as error:
                raise RagNativeFailure(error, "native_execution", usage) from error
        result = self.execute(fail)
        self.assertEqual(result["execution_status"], "needs_attention")
        self.assertEqual(self.store.job["error_code"], "rag_attempt_verification_required")
        self.assertEqual(self.store.job["usage_records"], usage)
        self.assertFalse(self.store.job["cost_complete"])
        directory = _directory(self.root, self.store.job)
        self.assertEqual({path.name for path in directory.iterdir()}, {"launch.json", "failure.json"})
        failure = json.loads((directory / "failure.json").read_text())
        self.assertEqual(failure["identity"]["generation_attempt_id"], self.store.job["generation_attempt_id"])
        self.assertEqual(failure["usage_records"], usage)
        self.assertTrue(failure["generation_started"])
        self.assertFalse(failure["cost_accounting"]["complete"])
        self.assertEqual(failure["diagnostic"]["exception_type"], "TypeError")
        self.assertNotIn("private", json.dumps(failure))
        self.assertNotIn("sk-fixture-secret", json.dumps(failure))
        original = {path.name: path.read_bytes() for path in directory.iterdir()}
        self.assertFalse(self.execute(fail)["processed"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(original, {path.name: path.read_bytes() for path in directory.iterdir()})

    def test_existing_attempt_directory_is_never_modified_for_diagnostics(self):
        directory = _directory(self.root, self.store.job)
        directory.mkdir(parents=True)
        (directory / "launch.json").write_bytes(b"original-launch")
        original = {path.name: path.read_bytes() for path in directory.iterdir()}
        native = Mock(side_effect=AssertionError("provider must not run"))
        self.execute(native)
        native.assert_not_called()
        self.assertEqual(original, {path.name: path.read_bytes() for path in directory.iterdir()})

    def test_failed_result_seals_partial_usage_once_and_total_remains_unknown(self):
        calls = []
        def native(job, _pulse):
            calls.append(True)
            raw = job["request"]
            return {"schema_version": 1, "producer": "ani_rag", "simulated": False, "review_mode": "llm",
                "job_id": job["job_id"], "generation_attempt_id": job["generation_attempt_id"],
                "namespace": raw["namespace"], "work_id": raw["work_id"],
                "request": {"work_id": raw["work_id"], "menu_work_ids": [raw["menu_work_id"]],
                    "content_type": raw["content_type"], "query": raw["query"],
                    "seed_evidence_ids": [row["document_id"] for row in raw["seed_evidence"]]},
                "source_ids": raw["allowed_source_ids"], "outcome": "failed", "producer_status": "failed",
                "reason": "generation_error:RateLimitError", "usage_records": [
                    {"stage": "query_embedding", "estimated_cost_usd": "0.001"},
                    {"stage": "generation", "estimated_cost_usd": None, "error": "RateLimitError"}],
                "cost_accounting": {"complete": False, "total_estimated_cost_usd": None}}
        self.assertEqual(self.execute(native)["execution_status"], "failed")
        result = read_sealed_result(self.root, self.store.job)
        self.assertEqual(result["reason"], "generation_error:RateLimitError")
        self.assertIsNone(result["usage_records"][-1]["estimated_cost_usd"])
        self.assertFalse(self.store.job["cost_complete"])
        directory = _directory(self.root, self.store.job)
        original = {path.name: path.read_bytes() for path in directory.iterdir()}
        self.assertFalse(self.execute(native)["processed"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(original, {path.name: path.read_bytes() for path in directory.iterdir()})

    def test_diagnostic_write_failure_does_not_discard_usage_or_replace_failure(self):
        usage = [{"stage": "generation", "estimated_cost_usd": "0.01"}]
        def fail(_job, _pulse):
            raise RagNativeFailure(RuntimeError("private"), "native_cleanup", usage)
        from menu_worker.rag_tasks import _write
        def write(path, value):
            if path.name == "failure.json":
                raise OSError("private filesystem path")
            return _write(path, value)
        with patch("menu_worker.rag_tasks._write", side_effect=write):
            self.execute(fail)
        self.assertEqual(self.store.job["usage_records"], usage)
        self.assertFalse(self.store.job["cost_complete"])
        self.assertEqual(self.store.job["error_code"], "rag_attempt_verification_required")

    def test_unknown_exception_names_and_messages_are_not_retained(self):
        error = type("PrivateSecretException", (Exception,), {})("private message")
        summary = failure_summary(error, "native_runtime")
        self.assertEqual(summary, {"stage": "native_runtime", "exception_type": "Exception", "frames": []})


if __name__ == "__main__":
    unittest.main()
