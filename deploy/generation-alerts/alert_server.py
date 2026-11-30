"""Read-only combined generation observation, streamed over SSH stdin.

All subprocesses are read commands. No provider, worker, application DB or
controller is imported, started, retried, approved, published or modified.
"""
import argparse
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from uuid import UUID

import artifact_readers as artifacts
import generation_observer as observer
import daily_limits

observer.daily_limits = lambda: daily_limits
require, digest, encoded = artifacts.require, artifacts.digest, artifacts.encoded
TABLES = ('menu_worker_schema', 'content_generation_job', 'content_generation_attempt',
    'content_generation_review', 'content_staging_selection',
    'content_rag_generation_job', 'content_rag_generation_attempt')
SAFE_STOPS = {'deadline_reached', 'insufficient_time_for_new_job',
    'daily_success_target_reached', 'daily_attempt_limit_reached'}


def run(args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=40)
    require(result.returncode == 0 and len(result.stdout) <= 128 * 1024 * 1024, 'read_only_query_failed')
    return result.stdout


def code(error):
    value = str(error)
    return value if isinstance(error, (RuntimeError, ValueError)) and re.fullmatch(r'[a-z0-9_]{1,100}', value) else 'source_read_failed'


def jobs_snapshot(runner=run):
    entries = ["'tables',(SELECT jsonb_agg(tablename ORDER BY tablename) FROM pg_tables WHERE schemaname='public')"]
    entries += ["'" + name + "',(SELECT COALESCE(jsonb_agg(to_jsonb(t)), '[]'::jsonb) FROM public."
        + name + " t)" for name in TABLES if name not in {'content_generation_review', 'content_staging_selection'}]
    query = ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL TIME ZONE 'UTC'; "
        "SET LOCAL statement_timeout='30s'; SELECT jsonb_build_object(" + ','.join(entries) + '); ROLLBACK;')
    rows = json.loads(runner([*observer.DOCKER, 'exec', '-i', observer.JOBS, 'psql', '-X', '-qAt',
        '-v', 'ON_ERROR_STOP=1', '-U', 'menu_jobs', '-d', 'menu_content_jobs'], query.encode()))
    require(set(rows.pop('tables')) == set(TABLES) and len(rows['menu_worker_schema']) == 1
        and rows['menu_worker_schema'][0]['version'] == 8, 'expected_v8_jobs_schema')
    return rows


def key(job):
    job_id, attempt = job['job_id'], job['generation_attempt_id']
    require(str(UUID(job_id)) == job_id and str(UUID(attempt)) == attempt, 'invalid_artifact_identity')
    return job_id + ':' + attempt


def candidates(rows, originals, rag_baseline):
    """Keep original article exclusions and the separately reviewed RAG baseline."""
    require(len(originals) == 8, 'expected_eight_original_jobs')
    output, seen = [], set()
    for producer, table, status in (('article', 'content_generation_job', 'ready_for_feed'),
            ('rag', 'content_rag_generation_job', 'ready_for_downstream')):
        for job in rows[table]:
            if producer == 'article' and (job['job_id'] in originals or job.get('job_kind') != 'anime_generate'):
                continue
            if (job.get('execution_status'), job.get('outcome'), job.get('producer_status')) != (
                    'succeeded', 'ready_for_staging', status):
                continue
            identity = key(job)
            if producer == 'rag' and identity in rag_baseline:
                continue
            require(identity not in seen, 'duplicate_job_attempt')
            seen.add(identity)
            output.append((producer, job))
    return sorted(output, key=lambda pair: (pair[1]['finished_at'], key(pair[1])))


def unit(name, runner):
    require(re.fullmatch(r'me-nu-[a-z0-9-]+\.(service|timer)', name), 'unsafe_unit_name')
    raw = runner(['systemctl', 'show', name,
        '--property=LoadState,ActiveState,SubState,Result,ExecMainStatus,UnitFileState,ActiveEnterTimestamp,InactiveEnterTimestamp,NextElapseUSecRealtime'])
    return dict(line.split('=', 1) for line in raw.decode().splitlines() if '=' in line)


def runtime_snapshot(runner=run, extra_units=()):
    listed = runner(['systemctl', 'list-units', '--all', '--plain', '--no-legend', '--no-pager',
        '--type=service', 'me-nu-*resume*.service']).decode().splitlines()
    names = {'me-nu-daily-schedule.service', 'me-nu-daily-schedule.timer', *extra_units}
    for line in listed:
        values = line.split()
        if values:
            names.add(values[0])
    require(len(names) <= 30, 'unexpected_generation_units')
    units = {name: unit(name, runner) for name in sorted(names)}
    ids = runner([*observer.DOCKER, 'ps', '-aq', '--filter',
        'label=com.docker.compose.project=menu-daily-generation']).decode().split()
    require(len(ids) <= 30 and all(re.fullmatch(r'[0-9a-f]{12,64}', value) for value in ids),
        'unexpected_generation_containers')
    # Docker format explicitly excludes environment/credentials and command text.
    fmt = '{"id":{{json .Id}},"name":{{json .Name}},"state":{{json .State.Status}},"service":{{json (index .Config.Labels "com.docker.compose.service")}}}'
    containers = [json.loads(line) for line in runner([*observer.DOCKER, 'inspect', '--format', fmt, *ids]).splitlines()] if ids else []
    return {'units': units, 'containers': containers}


def classify_runtime(checkpoint, entry, runtime, *, today):
    units, containers = runtime['units'], runtime['containers']
    services = {name: value for name, value in units.items() if name.endswith('.service')}
    active = [name for name, value in services.items() if value.get('ActiveState') in {'active', 'activating'}]
    controllers = [row for row in containers if row['service'] == 'daily-controller' and row['state'] == 'running']
    workers = {name: any(row['service'] == name and row['state'] == 'running' for row in containers)
        for name in ('generation-worker', 'rag-worker')}
    timer = units['me-nu-daily-schedule.timer']
    timer_ready = timer.get('ActiveState') == 'active' and timer.get('UnitFileState') in {'enabled', 'enabled-runtime'}
    day = checkpoint.get('daily_policy', {}).get('policy_date')
    reason = checkpoint.get('stop_reason')
    failed = [name for name, value in services.items() if value.get('ActiveState') == 'failed']
    unsafe_stop = checkpoint.get('status') == 'stopped' and reason not in SAFE_STOPS
    if unsafe_stop:
        status, problem = 'stopped', reason or 'checkpoint_stopped'
    elif day != today:
        if checkpoint.get('status') == 'running' or entry.get('phase') not in {'complete'}:
            status, problem = 'stopped', 'previous_day_incomplete'
        elif not timer_ready:
            status, problem = 'stopped', 'next_day_timer_inactive'
        else:
            status, problem = 'unknown', 'current_day_checkpoint_missing'
    elif checkpoint.get('status') == 'complete' and reason == 'daily_success_target_reached':
        status, problem = 'target_reached', None if timer_ready or active else 'next_day_timer_inactive'
    elif checkpoint.get('status') == 'stopped' and reason in SAFE_STOPS:
        status, problem = 'day_window_closed', None if timer_ready else 'next_day_timer_inactive'
    elif active and controllers and all(workers.values()) and checkpoint.get('status') == 'running':
        status, problem = 'running', None
    elif not active and not controllers:
        status, problem = 'stopped', 'controller_inactive'
    else:
        status, problem = 'unknown', 'runtime_checkpoint_disagree'
    return {'status': status, 'reason': problem, 'alert_required': status in {'stopped', 'unknown'} or problem is not None,
        'policy_date': day, 'today_kst': today, 'checkpoint_status': checkpoint.get('status'),
        'checkpoint_stop_reason': reason, 'journal_phase': entry.get('phase'),
        'journal_blocked_reason': entry.get('blocked_reason'), 'active_controller_units': active,
        'failed_controller_units': failed, 'standing_timer_ready': timer_ready,
        'workers': workers, **runtime}


def observe_runtime(*, now, config, factory=observer.Sources, runner=run):
    # Retry consistent snapshots because the controller atomically replaces state.
    for _ in range(3):
        source = factory()
        try:
            checkpoint = source.checkpoint()
            journal = observer.parse(source.read(source.state / 'scheduled/journal.json'))
            entry = journal['days'][-1]
            day, daily, history, records = observer.account(checkpoint, now=now, load_receipt=source.receipt)
            # Preserve the last verified day's actual counts after KST rollover.
            last_day_now = datetime.fromisoformat(day + 'T12:00:00+09:00')
            _, last_daily, _, _ = observer.account(checkpoint, now=last_day_now, load_receipt=source.receipt)
            runtime = runtime_snapshot(runner, config.get('resume_units', []))
            broker = source.broker()
            if not source.unchanged():
                continue
            return {'availability': 'available',
                **classify_runtime(checkpoint, entry, runtime, today=now.astimezone(observer.KST).date().isoformat()),
                'daily': daily, 'last_verified_day': {'policy_date': day, 'daily': last_daily},
                'history': history, 'broker': broker,
                'count_note': None if daily is not None else 'current_day_unobserved_not_zero'}
        except Exception as error:
            last_error = code(error)
    return {'availability': 'unavailable', 'status': 'unknown', 'reason': locals().get('last_error', 'source_changed'),
        'alert_required': True, 'daily': None}


def verify_binding(config):
    artifacts.COMMIT = config['validation_source_commit']
    artifacts.ARTIFACTS = Path(config['artifact_root'])
    artifacts.BASELINE = Path(config['article_baseline'])
    release, data = artifacts.document(Path(config['release_root']) / 'release.json')
    require(digest(data) == config['release_manifest_sha256']
        and release['source_commit'] == config['validation_source_commit'], 'release_binding_changed')
    baseline, _ = artifacts.document(artifacts.BASELINE)
    originals = {row['job_id'] for row in baseline['jobs_rows']['content_generation_job']}
    require(len(originals) == 8, 'expected_eight_original_jobs')
    rag_baseline = config['rag_baseline']
    require(isinstance(rag_baseline, list) and len(rag_baseline) >= 1, 'rag_baseline_required')
    return originals, {key(row) for row in rag_baseline}


def summarize(producer, job, manifest):
    return {'producer': producer, 'job_id': job['job_id'], 'generation_attempt_id': job['generation_attempt_id'],
        'dedupe_key': key(job), 'finished_at': job['finished_at'], 'result_sha256': job['result_sha256'],
        'menu_work_id': manifest.get('menu_work_id', job.get('menu_work_id')),
        'content_type': manifest.get('content_type', job.get('content_type')),
        'sealed_manifest_sha256': manifest['files']['manifest.json']['sha256'],
        'card_count': len(manifest['cards']), 'review': manifest['review'], 'sealed_review_passed': True,
        'publication_state': 'not_queried'}


def collect(config, *, snapshot=jobs_snapshot, binding=verify_binding, runtime=observe_runtime, now=None):
    now = now or datetime.now(timezone.utc)
    report = {'schema_version': 2, 'checked_at': now.isoformat(), 'server_writes': 0, 'llm_calls': 0,
        'validation_source_commit': config['validation_source_commit'], 'generation_source_commit_not_inferred': True,
        'original_eight_excluded': True, 'rag_baseline_excluded': True, 'jobs': [], 'candidate_errors': [],
        'review_passed_count': None, 'absence_verified': False}
    try:
        originals, rag_baseline = binding(config)
        rows = snapshot()
        selected = candidates(rows, originals, rag_baseline)
        for producer, job in selected:
            try:
                manifest, _ = (artifacts.build_manifest if producer == 'article' else artifacts.build_rag_manifest)(job)
                report['jobs'].append(summarize(producer, job, manifest))
            except Exception as error:
                report['candidate_errors'].append({'producer': producer, 'job_id': job['job_id'],
                    'generation_attempt_id': job['generation_attempt_id'], 'reason': code(error)})
        report['query_status'] = 'ok'
        report['seal_status'] = 'failed' if report['candidate_errors'] else 'ok'
        report['verified_review_passed_count'] = len(report['jobs'])
        if not report['candidate_errors']:
            report['review_passed_count'] = len(report['jobs'])
            report['absence_verified'] = not report['jobs']
        report['active_jobs'] = {kind: sum(row['execution_status'] in {'queued', 'running'} for row in rows[table])
            for kind, table in (('article', 'content_generation_job'), ('rag', 'content_rag_generation_job'))}
    except Exception as error:
        report.update(query_status='failed', seal_status='not_checked', query_error=code(error))
    # A successful zero-candidate query never substitutes for runtime health.
    report['runtime'] = runtime(now=now, config=config)
    report['status'] = ('partial' if report['query_status'] != 'ok' or report['candidate_errors']
        or report['runtime'].get('availability') == 'unavailable' else
        'attention_required' if report['runtime'].get('alert_required') else 'ok')
    return report


def main(config):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('list', 'manifest', 'tar'))
    parser.add_argument('--job')
    parser.add_argument('--attempt')
    parser.add_argument('--manifest-sha256')
    args = parser.parse_args()
    if args.mode == 'list':
        require(not any((args.job, args.attempt, args.manifest_sha256)), 'invalid_list_arguments')
        print(json.dumps(collect(config), ensure_ascii=False))
        return
    originals, rag_baseline = verify_binding(config)
    selected = [(producer, job) for producer, job in candidates(jobs_snapshot(), originals, rag_baseline)
        if job['job_id'] == args.job and job['generation_attempt_id'] == args.attempt]
    require(len(selected) == 1, 'new_review_passed_job_attempt_required')
    producer, job = selected[0]
    manifest, blobs = (artifacts.build_manifest if producer == 'article' else artifacts.build_rag_manifest)(job)
    manifest_bytes = encoded(manifest)
    if args.mode == 'manifest':
        print(json.dumps({'manifest': manifest, 'manifest_sha256': digest(manifest_bytes)}))
        return
    require(args.manifest_sha256 == digest(manifest_bytes), 'reviewed_manifest_changed')
    prefix = 'artifacts/' + ('rag/' if producer == 'rag' else '') + 'jobs/' + args.job + '/attempts/' + args.attempt + '/'
    files = {'candidate.json': manifest_bytes, 'job.json': encoded(manifest['job']),
        **{prefix + name: data for name, data in blobs.items()}}
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
        for name, data in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode, entry.mtime = len(data), 0o444, 0
            archive.addfile(entry, BytesIO(data))


def entrypoint(config):
    try:
        main(config)
    except Exception as error:
        print(json.dumps({'status': 'blocked', 'reason': code(error), 'server_writes': 0, 'llm_calls': 0}), file=sys.stderr)
        raise SystemExit(2)
