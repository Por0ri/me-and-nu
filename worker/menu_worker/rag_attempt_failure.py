"""Strict, read-only evidence for a RAG attempt that failed after generation started.

Closing the reservation never changes the failed DB job/attempt, refunds its daily
slot, exports a result, retries the candidate, or turns an unknown provider charge
into zero. An incomplete total keeps its known part, stays marked incomplete, and
is charged to the day as known cost plus an explicit unknown-cost reserve.
"""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import re
from uuid import UUID

from menu_worker.bounded_generation import StopRun, money
from menu_worker.bounded_resume import digest, require
from menu_worker.rag_contract import RagRequest, validate_admission_receipt


MARKER = "rag_attempt_failure"
ERROR = "rag_attempt_failure_not_closable"
CREDIT_ERRORS = frozenset({"insufficient_quota", "billing_hard_limit_reached", "billing_not_active"})
PROVIDER_ERRORS = CREDIT_ERRORS | {"rate_limit_exceeded"}
# (job status, ledger error code) pairs written only after generation started.
STARTED_FAILURES = frozenset({("needs_attention", "rag_attempt_verification_required"),
                              ("needs_attention", "RAG_GENERATION_INTERRUPTED"),
                              ("failed", "native_rag_failed")})
MIRRORED = ("execution_status", "error_code", "generation_started_at", "outcome", "producer_status",
            "result_sha256", "artifact_path", "usage_records", "cost_complete")
CLOSURE_FIELDS = ("execution_status", "outcome", "producer_status", "result_sha256", "generation_attempt_id")
COST_FIELDS = ("estimated_cost_usd", "rag_cost_incomplete", "rag_known_partial_usd")
UNIT = Decimal("0.00000001")


def usd(value):
    return format(money(value).quantize(UNIT), "f")


def _timestamp(value):
    require(isinstance(value, str), ERROR)
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None, ERROR)
    return parsed


def _usage(job):
    rows = job.get("usage_records")
    require(type(job.get("cost_complete")) is bool, ERROR)
    if rows is None:
        # An expired lease never wrote a ledger list: nothing is known, nothing is zero.
        require(job.get("error_code") == "RAG_GENERATION_INTERRUPTED" and job["cost_complete"] is False, ERROR)
        rows = []
    require(isinstance(rows, list) and len(rows) <= 1000, ERROR)
    known, codes, every_row_priced = Decimal(0), set(), True
    for row in rows:
        require(isinstance(row, dict), ERROR)
        if row.get("estimated_cost_usd") is None:
            every_row_priced = False
        else:
            require(not isinstance(row["estimated_cost_usd"], bool), ERROR)
            known += money(row["estimated_cost_usd"])
        code = row.get("error_code")
        require(code is None or code in PROVIDER_ERRORS, ERROR)
        if code is not None:
            codes.add(code)
        status = row.get("http_status")
        require(status is None or type(status) is int and 400 <= status <= 599, ERROR)
    # A complete ledger flag over an unpriced row is contradictory, never a total.
    require(not job["cost_complete"] or every_row_priced and not codes, ERROR)
    return known.quantize(UNIT), sorted(codes), job["cost_complete"]


def _owner_policy(state, record, index):
    policies = state["daily_policies"]
    require(isinstance(policies, list) and policies and state.get("daily_policy") == policies[-1], ERROR)
    owners = [(i, policy) for i, policy in enumerate(policies)
              if policy.get("policy_date") == record.get("policy_date")]
    require(len(owners) == 1, ERROR)
    number, policy = owners[0]
    rows = state["records"]
    start = policy["start_record_index"]
    end = policies[number + 1]["start_record_index"] if number + 1 < len(policies) else len(rows)
    require(type(start) is int and type(end) is int and 0 <= start <= index < end, ERROR)
    return policy, start


def _evidence(state, record, job, reserve):
    require(isinstance(state, dict) and isinstance(record, dict) and isinstance(job, dict), ERROR)
    require(record.get("producer") == "ani_rag" and record.get("counts_slot") is True
            and record.get("state") in {"reserved", "complete"}
            and record.get("accounting_method") is None and not record.get("cost_unknown")
            and not record.get("rag_result_verification_failed") and record.get("rag_preflight_failure") is None
            and all(record.get(key) is None for key in (
                "rag_delivery", "bundle_path", "delivery_envelope_path", "delivery_envelope_sha256",
                "accounting_reservation", "reserved_cost_usd", "measured_cost")), ERROR)
    request = RagRequest.parse(record["request"]["rag_request"])
    receipt = validate_admission_receipt(record["rag_admission"], request)
    job_id, attempt_id = job["job_id"], job["generation_attempt_id"]
    require(isinstance(job_id, str) and str(UUID(job_id)) == job_id
            and isinstance(attempt_id, str) and str(UUID(attempt_id)) == attempt_id, ERROR)
    require(record.get("job_id") == job_id
            and record.get("rag_input_sha256") == request.input_sha256
            and record.get("canonical_url") == "urn:menu-rag:" + request.identity_key
            and record["request"].get("canonical_url") == record["canonical_url"]
            and record["request"].get("producer") == "ani_rag"
            and record["request"].get("source_id") == "rag_" + request.namespace
            and record["request"].get("content_type") == request.content_type
            and record["request"].get("menu_work_id") == request.menu_work_id
            and record["request"].get("idempotency_key") == state["config"]["run_id"] + ":rag:" + request.identity_key,
            ERROR)
    require(job.get("request") == request.as_dict()
            and job.get("namespace") == request.namespace and job.get("work_id") == request.work_id
            and job.get("identity_key") == request.identity_key
            and job.get("input_sha256") == request.input_sha256
            and job.get("admission_receipt") == receipt
            and job.get("admission_sha256") == digest(receipt)
            and job.get("reservation_id") == receipt["reservation_id"], ERROR)
    rows = state["records"]
    indices = [i for i, row in enumerate(rows) if row.get("job_id") == job_id]
    require(len(indices) == 1 and rows[indices[0]] == record and record["canonical_url"] in state["seen"], ERROR)
    index = indices[0]
    policy, start = _owner_policy(state, record, index)
    scope = state["rag_scope"]
    require(policy.get("limit_mode") == "daily_counts"
            and ((policy.get("schema_version") == 3 and policy.get("max_attempts") == 40)
                 or (policy.get("schema_version") == 4 and policy.get("max_attempts") is None))
            and policy.get("success_target") == 20
            and record.get("day_policy_sha256") == digest(policy)
            and digest(scope) == state.get("rag_scope_sha256")
            and receipt["policy_date"] == policy["policy_date"]
            and receipt["policy_sha256"] == digest({"daily": policy, "rag": scope})
            and receipt["attempt_ordinal"] == sum(row.get("counts_slot") is True for row in rows[start:index + 1]),
            ERROR)
    from menu_worker.daily_limits import validate_rag_limit_admission
    validate_rag_limit_admission(state, record, policy, index)
    require(any(request.namespace == route.get("namespace")
                and request.menu_work_id == route.get("menu_work_id")
                and request.content_type == route.get("content_type")
                and set(request.allowed_source_ids) <= set(route.get("allowed_source_ids", []))
                for route in scope["routes"]), ERROR)
    status, code = job.get("execution_status"), job.get("error_code")
    require((status, code) in STARTED_FAILURES and job.get("outcome") is None, ERROR)
    attempts = job.get("attempts")
    require(isinstance(attempts, list) and len(attempts) == 1 and isinstance(attempts[0], dict), ERROR)
    attempt = attempts[0]
    require(attempt.get("job_id") == job_id and attempt.get("attempt_id") == attempt_id
            and all(key in job and key in attempt and attempt[key] == job[key] for key in MIRRORED), ERROR)
    require(all(key in job and job[key] is None for key in ("claim_token", "lease_expires_at")), ERROR)
    _timestamp(job["generation_started_at"])
    require(_timestamp(job["created_at"]) <= _timestamp(attempt["claimed_at"])
            <= _timestamp(attempt["finished_at"]) <= _timestamp(job["finished_at"]), ERROR)
    if status == "failed":
        # The native producer sealed a failed result; its ledger fields are bound to it.
        require(isinstance(job.get("producer_status"), str) and job["producer_status"]
                and isinstance(job.get("result_sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", job["result_sha256"]) is not None
                and job.get("artifact_path") == f"rag/jobs/{job_id}/attempts/{attempt_id}/manifest.json", ERROR)
    else:
        require(job.get("result_sha256") is None and job.get("artifact_path") is None, ERROR)
    for key in CLOSURE_FIELDS:
        require(record.get(key) is None or record[key] == job.get(key), ERROR)
    known, codes, complete = _usage(job)
    marker = {"schema_version": 1, "kind": "started_attempt_failed", "job_sha256": digest(job),
              "error_code": code, "provider_error_codes": codes, "cost_complete": complete,
              "known_cost_usd": usd(known), "unknown_cost_reserve_usd": None if complete else usd(reserve),
              "charged_cost_usd": usd(known if complete else known + money(reserve))}
    return marker, policy


def _verified(state, record, job, reserve):
    try:
        return _evidence(state, record, job, reserve)
    except StopRun:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise StopRun(ERROR) from None


def _closed(record, job, marker):
    closed = deepcopy(record)
    closed.update({key: job[key] for key in CLOSURE_FIELDS}, state="complete",
                  rag_usage_records=deepcopy(job["usage_records"]), **{MARKER: marker})
    if marker["cost_complete"]:
        closed["estimated_cost_usd"] = marker["known_cost_usd"]
        closed.pop("rag_cost_incomplete", None)
        closed.pop("rag_known_partial_usd", None)
    else:
        closed.update(estimated_cost_usd=None, rag_cost_incomplete=True,
                      rag_known_partial_usd=marker["known_cost_usd"])
    return closed


def close_failed_attempt(state, record, job, *, unknown_cost_reserve_usd):
    """Return a completed copy; never modifies the checkpoint, files, or ledger."""
    reserve = money(unknown_cost_reserve_usd)
    require(reserve > 0, ERROR)
    marker, _ = _verified(state, record, job, reserve)
    require(record.get("state") == "reserved" and MARKER not in record
            and "failure_recovery_receipt" not in record, ERROR)
    # Cost evidence written by an earlier fail-closed stop must agree exactly;
    # a conflicting checkpoint value is preserved for an operator, never replaced.
    if "rag_usage_records" in record:
        require(record["rag_usage_records"] == job["usage_records"], ERROR)
    if "estimated_cost_usd" in record:
        require(record["estimated_cost_usd"] is None, ERROR)
    if "rag_cost_incomplete" in record:
        require(record["rag_cost_incomplete"] is True and not marker["cost_complete"], ERROR)
    if "rag_known_partial_usd" in record:
        require(not marker["cost_complete"]
                and money(record["rag_known_partial_usd"]) == money(marker["known_cost_usd"]), ERROR)
    return _closed(record, job, marker)


def verify_failed_attempt(state, record, job):
    """Recheck the unchanged failed DB evidence before restart or day rollover."""
    marker = record.get(MARKER)
    require(isinstance(marker, dict) and record.get("state") == "complete", ERROR)
    reserve = marker.get("unknown_cost_reserve_usd")
    expected, policy = _verified(state, record, job, "0.01" if reserve is None else reserve)
    require(marker == expected, ERROR)
    reference = record.get("failure_recovery_receipt")
    unguarded = {key: value for key, value in record.items() if key != "failure_recovery_receipt"}
    require(unguarded == _closed(unguarded, job, expected), ERROR)
    if reference is None and not expected["cost_complete"]:
        # Automatic closure is allowed only under a sealed guard with this reserve.
        # An operator receipt binds its own reviewed reserve instead.
        from menu_worker.daily_limits import cost_guard
        guard = cost_guard(policy)
        require(guard is not None and money(reserve) == guard["unknown_cost_reserve_usd"], ERROR)
    return expected


def closed_costs(record):
    """Pure consistency check: (known, charged) amounts of a closed failed attempt."""
    marker = record.get(MARKER)
    try:
        require(isinstance(marker, dict) and marker.get("schema_version") == 1
                and marker.get("kind") == "started_attempt_failed" and record.get("state") == "complete"
                and type(marker.get("cost_complete")) is bool, ERROR)
        known, charged = money(marker["known_cost_usd"]), money(marker["charged_cost_usd"])
        if marker["cost_complete"]:
            require(marker["unknown_cost_reserve_usd"] is None and charged == known
                    and record.get("estimated_cost_usd") is not None
                    and money(record["estimated_cost_usd"]) == known
                    and "rag_cost_incomplete" not in record and "rag_known_partial_usd" not in record, ERROR)
        else:
            reserve = money(marker["unknown_cost_reserve_usd"])
            require(reserve > 0 and charged == known + reserve and record.get("estimated_cost_usd") is None
                    and record.get("rag_cost_incomplete") is True
                    and money(record.get("rag_known_partial_usd")) == known, ERROR)
        return known, charged
    except StopRun:
        raise
    except (KeyError, TypeError, ValueError):
        raise StopRun(ERROR) from None


def credit_exhausted(record):
    marker = record.get(MARKER)
    return isinstance(marker, dict) and bool(CREDIT_ERRORS & set(marker.get("provider_error_codes", [])))
