"""Bounded RAG failure metadata; never format exception messages or locals."""
from pathlib import Path

from menu_worker.real_generation import DIAGNOSTIC_EXCEPTIONS

STAGES = frozenset({"admission", "preflight", "launch_artifact", "generation_start", "native_execution",
    "native_runtime", "native_cleanup", "result_verification", "result_artifact", "manifest_artifact",
    "ledger_completion"})
FILES = frozenset({"rag_tasks.py", "rag_native.py", "rag_store.py", "rag_contract.py", "celery_bridge.py",
    "sqlite_core.py", "sqlite_workflow.py", "postgres_vector.py", "model_services.py", "workers.py",
    "retrieval.py", "encoder.py", "_client.py", "_base_client.py"})
EXCEPTIONS = DIAGNOSTIC_EXCEPTIONS | {"RagContractError", "BridgeError", "JobStoreError"}


def failure_summary(error, stage):
    stage = getattr(error, "failure_stage", stage)
    original = getattr(error, "original_error", error)
    name = type(original).__name__
    summary = {"stage": stage if stage in STAGES else "native_execution",
               "exception_type": name if name in EXCEPTIONS else "Exception", "frames": []}
    frame = original.__traceback__
    while frame is not None:
        name = Path(frame.tb_frame.f_code.co_filename).name
        if name in FILES:
            summary["frames"].append({"file": name, "line": frame.tb_lineno})
            summary["frames"] = summary["frames"][-12:]
        frame = frame.tb_next
    return summary
