# Combined generation alerts

This local reader covers both article and RAG review passes and independently
reports generator health. It replaces the article-only alert command; it does
not change a running service, automation, announcement history or server file.

From the repository root:

```powershell
python -B deploy/generation-alerts/fetch_verified_cards.py --list
python -B deploy/generation-alerts/fetch_verified_cards.py --job JOB_UUID --attempt ATTEMPT_UUID
python -B -m unittest discover -s deploy/generation-alerts -p 'test_*.py' -v
```

The production binding pins the deployed `b9f26b9` release and its exact manifest.
SSH uses the existing identity and pinned known-hosts file. The small reader and
its stdlib-only contracts are sent over stdin and loaded in memory. PostgreSQL
uses one `REPEATABLE READ READ ONLY` transaction and `ROLLBACK`. Runtime reads use
only systemd show/list, Docker ps/inspect and existing read-only Redis counters.
There are no service-DB queries, provider calls, queue writes, worker controls,
generation/retry actions, staging exports, approvals or publication actions.

## Results and failures

- `jobs` contains sealed, review-passed, unannounced article and RAG attempts.
  RAG validation checks the request/admission/launch/result/manifest binding,
  `ready_for_downstream`, the nonsimulated LLM review pass, nonblocking issues,
  recorded review usage, and every original base64 PNG's hash/order/dimensions.
  Article validation retains the original seal and card checks.
- `new_review_passed_count=0` and `absence_verified=true` are emitted only after
  a successful combined query and successful candidate seal checks. A query or
  seal failure produces a null count, a reason, and a notification requirement.
  Verified candidates remain available beside individual seal errors.
- `publication_state=not_queried` is deliberate: a review pass is not evidence
  that content is unpublished, operator approved, imported or public.
- `validation_source_commit` names the validator release. Original generation
  commits remain unknown when the sealed launch did not record them.

## Preserved baselines and history

The unchanged original eight article jobs are excluded using the original
server baseline. The previously published RAG job
`a5867253-81b1-42be-9bb3-57865540ec67`, attempt
`5b682a62-c760-4cd5-ad5c-0894503a79ce`, is a separate explicit baseline exclusion.
It must not be announced as a newly discovered pass. New RAG passes after this
baseline remain eligible; taking a fresh all-jobs baseline would lose them.

The existing single ledger remains
`out/held-recovery-watch-20261126/announced-review-passes.json`. Both `announced`
and `reported_errors` are read unchanged. Legacy job-keyed entries with
`attempt_id` and new pair-keyed entries are supported. Deduplication uses the
exact `job_id:generation_attempt_id`, so retry attempts do not erase history.
Missing attempt identities fail closed rather than suppressing future results.

Only the notification owner should append a history entry, after the original
cards were actually shown. Downloading or listing does not mark a pass announced.
Preserve the existing job-keyed record; use a pair key if the same job obtains a
different attempt. `runtime_error_key` is stable across repeated observations of
the same stop; append to `reported_errors` only after that stop was reported.
The reader never resets or writes either map.
An identical runtime stop already present in `reported_errors` is still visible
in the report, but does not set `notification_required` by itself. New passes or
unresolved query/seal failures still request notification.

## Runtime and KST rollover

The runtime section reads the per-day journal/checkpoint, shared daily accounting,
both workers, generation controller container, standing timer/service, and known
or discovered transient resume units. An active transient recovery can correctly
run with the standing timer inactive. A stopped checkpoint or inactive controller
remains an alert even when there are no new passes.

After KST midnight, `daily=null` means the current day's checkpoint is unobserved,
not zero attempts or passes. `last_verified_day` retains the prior date and actual
counts. An incomplete previous day, disabled next-day timer, missing current day,
or failed read is never reported healthy. Historical unknown costs remain unknown
through the existing observer accounting; they are not replaced with zero.

## Card export

Exports stream exact sealed artifact bytes from the server into a new local
`verified-candidates-v2/JOB/ATTEMPT` directory. RAG PNGs are decoded from sealed
`rendered_cards[].png_base64`; they are not regenerated or rerendered. Archive
membership, paths, lengths and hashes are checked before writing. Existing local
directories are never overwritten.

The existing exact local release image then runs the official article or RAG
sealed-result validator and full PNG decoding. That short-lived local container
has no network, a read-only filesystem and mount, no provider keys and no runtime
state mount. `verified=true` is returned only after it passes. A failed local
validation leaves the download for diagnosis but does not create view evidence.

Changing an automation to this command is a separate caller action. Preserve its
current enabled/paused state unless the user explicitly authorizes changing it.
