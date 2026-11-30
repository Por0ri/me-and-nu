"""List article/RAG passes and generator health, or export original sealed cards.

The remote reader performs no writes. The announcement ledger is only read.
Export writes a new LOCAL directory, then validates in an existing exact image
with no network, no keys, no mounted runtime, no daemon service or provider call.
"""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import sys
import tarfile
from uuid import UUID

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DOCKER = ['docker', '--context', 'default']
VALIDATE = '''import json
from pathlib import Path
from PIL import Image
root=Path('/snapshot')
job=json.loads((root/'job.json').read_bytes())
manifest=json.loads((root/'candidate.json').read_bytes())
assert job==manifest['job'] and manifest['new_since_resume_baseline'] is True
if manifest['producer']=='rag':
    from menu_worker.rag_tasks import read_sealed_result
    result=read_sealed_result(root/'artifacts',job)
    assert result['outcome']=='ready_for_staging' and result['review']['decision']=='pass'
    prefix=root/'artifacts/rag/jobs'/job['job_id']/'attempts'/job['generation_attempt_id']
else:
    from menu_worker.real_generation import read_sealed_staging_result
    result=read_sealed_staging_result(root/'artifacts',job)
    assert result['status']=='ready_for_feed' and result['editorial_decision']=='approved_for_feed'
    prefix=root/'artifacts/jobs'/job['job_id']/'attempts'/job['generation_attempt_id']
for card in manifest['cards']:
    path=prefix/card['path']
    with Image.open(path) as im:
        assert im.format=='PNG' and im.size==(1308,1632) and getattr(im,'n_frames',1)==1
        im.verify()
    with Image.open(path) as im: im.load()
print(json.dumps({'official_sealed_validation':True,'review_passed':True,
 'producer':manifest['producer'],'job_id':job['job_id'],'attempt_id':job['generation_attempt_id'],
 'card_count':len(manifest['cards']),'llm_calls':0,'writes':0}))
'''


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def run(args, *, data=None, timeout=180):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    if result.returncode:
        # Only the reader's fixed, machine-readable reason is safe to surface.
        # SSH/Docker stderr can contain host details; never echo it wholesale.
        import re
        try:
            reason = json.loads(result.stderr).get('reason')
        except (ValueError, AttributeError):
            reason = None
        require(False, reason if isinstance(reason, str) and re.fullmatch(r'[a-z0-9_]{1,100}', reason)
            else 'remote_read_or_offline_validation_failed')
    return result.stdout


def payload(config):
    sources = [
        ('rag_contract', REPO / 'worker/menu_worker/rag_contract.py'),
        ('daily_limits', REPO / 'worker/menu_worker/daily_limits.py'),
        ('generation_observer', HERE.parent / 'generation-observability/export_snapshot.py'),
        ('artifact_readers', HERE / 'artifact_readers.py'),
        ('alert_server', HERE / 'alert_server.py'),
    ]
    # Each source is loaded in memory; no module or bytecode is written remotely.
    chunks = ['import sys, types\nsys.dont_write_bytecode=True\n']
    for name, path in sources:
        source = path.read_text(encoding='utf-8')
        chunks.append(f"module=types.ModuleType({name!r}); module.__file__={str(path)!r}; sys.modules[{name!r}]=module\n")
        chunks.append(f"exec(compile({source!r}, {name!r}, 'exec'), module.__dict__)\n")
    chunks.append(f"sys.modules['alert_server'].entrypoint({config!r})\n")
    return ''.join(chunks).encode()


def server(config, *args):
    ssh = ['ssh', '-i', config['ssh_identity'], '-o', 'UserKnownHostsFile=' + config['ssh_known_hosts'],
        '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', config['ssh_target']]
    command = 'sudo -n python3 -B - ' + ' '.join(shlex.quote(str(value)) for value in args)
    return run([*ssh, command], data=payload(config))


def history_pairs(history):
    require(history.get('schema_version') == 1 and isinstance(history.get('announced'), dict)
        and isinstance(history.get('reported_errors'), dict), 'announcement_history_changed')
    pairs = set()
    for stored_key, row in history['announced'].items():
        require(isinstance(row, dict), 'invalid_announcement_record')
        job = row.get('job_id', stored_key.split(':')[0])
        attempt = row.get('attempt_id', row.get('generation_attempt_id'))
        # Old records already carry attempt_id. Fail closed if identity is absent;
        # silently suppressing every future attempt of that job loses real passes.
        require(isinstance(attempt, str) and str(UUID(job)) == job and str(UUID(attempt)) == attempt,
            'announcement_attempt_identity_required')
        pairs.add(job + ':' + attempt)
    return pairs


def apply_history(report, history, history_bytes):
    announced = history_pairs(history)
    jobs = report.get('jobs', [])
    remaining = [row for row in jobs if row['dedupe_key'] not in announced]
    report.update(jobs=remaining, announcement_history_sha256=digest(history_bytes),
        all_review_passed_since_baseline_count=report.get('review_passed_count'),
        already_announced_count=len(jobs) - len(remaining),
        verified_unannounced_count=len(remaining),
        new_review_passed_count=len(remaining) if report.get('query_status') == 'ok' and report.get('seal_status') == 'ok' else None)
    report['absence_verified'] = report['new_review_passed_count'] == 0
    runtime = report.get('runtime', {})
    # This stable key lets the notification owner preserve reported_errors and
    # avoid reporting the identical stop every 30 minutes. This reader never marks it.
    if runtime.get('alert_required'):
        identity = {key: runtime.get(key) for key in ('status', 'reason', 'policy_date',
            'checkpoint_status', 'checkpoint_stop_reason', 'journal_phase', 'standing_timer_ready')}
        report['runtime_error_key'] = 'generation_runtime:' + digest(encoded(identity))
        report['runtime_error_already_reported'] = report['runtime_error_key'] in history['reported_errors']
    report['notification_required'] = bool(remaining or report.get('candidate_errors')
        or report.get('query_status') != 'ok' or runtime.get('alert_required', True)
        and not report.get('runtime_error_already_reported', False))
    return report


def validate_archive(data, manifest, manifest_sha):
    require(digest(encoded(manifest)) == manifest_sha, 'candidate_manifest_changed')
    producer, job = manifest['producer'], manifest['job']
    require(producer in {'article', 'rag'}, 'unknown_producer')
    job_id, attempt = job['job_id'], job['generation_attempt_id']
    require(str(UUID(job_id)) == job_id and str(UUID(attempt)) == attempt, 'invalid_artifact_identity')
    prefix = 'artifacts/' + ('rag/' if producer == 'rag' else '') + f'jobs/{job_id}/attempts/{attempt}/'
    expected = {'candidate.json': {'sha256': manifest_sha, 'bytes': len(encoded(manifest))},
        'job.json': {'sha256': digest(encoded(job)), 'bytes': len(encoded(job))},
        **{prefix + name: item for name, item in manifest['files'].items()}}
    files = {}
    with tarfile.open(fileobj=BytesIO(data), mode='r:') as archive:
        for entry in archive:
            relative = PurePosixPath(entry.name)
            require(entry.isfile() and not entry.issym() and not entry.islnk() and not relative.is_absolute()
                and '..' not in relative.parts and '\\' not in entry.name and ':' not in entry.name
                and entry.name in expected and entry.name not in files, 'unexpected_download_member')
            require(entry.size == expected[entry.name]['bytes'] and entry.size <= 96 * 1024 * 1024,
                'unexpected_download_size')
            content = archive.extractfile(entry).read()
            require(digest(content) == expected[entry.name]['sha256'], 'downloaded_file_hash_changed')
            files[entry.name] = content
    require(set(files) == set(expected), 'downloaded_files_missing')
    return files, prefix


def export(config, job_id, attempt):
    require(str(UUID(job_id)) == job_id and str(UUID(attempt)) == attempt, 'canonical_job_attempt_required')
    envelope = json.loads(server(config, 'manifest', '--job', job_id, '--attempt', attempt))
    manifest = envelope['manifest']
    require(manifest['validation_source_commit'] == config['validation_source_commit']
        and manifest['new_since_resume_baseline'] is True and manifest['job']['job_id'] == job_id
        and manifest['job']['generation_attempt_id'] == attempt, 'candidate_identity_changed')
    release_path = REPO / config['local_release_manifest']
    release_bytes = release_path.read_bytes()
    release = json.loads(release_bytes)
    require(digest(release_bytes) == config['release_manifest_sha256']
        and release['source_commit'] == config['validation_source_commit'], 'reviewed_local_image_required')
    image_key = 'RAG_WORKER_IMAGE' if manifest['producer'] == 'rag' else 'DAILY_GENERATION_IMAGE_ID'
    image_rows = [row for row in release['images'] if row.get('key') == image_key]
    require(len(image_rows) == 1, 'exact_local_image_missing')
    image_id = image_rows[0]['id']
    inspected = json.loads(run([*DOCKER, 'image', 'inspect', image_id]))[0]
    require(inspected['Id'] == image_id and inspected['Architecture'] == 'amd64', 'local_image_changed')
    data = server(config, 'tar', '--job', job_id, '--attempt', attempt, '--manifest-sha256', envelope['manifest_sha256'])
    files, prefix = validate_archive(data, manifest, envelope['manifest_sha256'])
    destination = REPO / config['download_directory'] / job_id / attempt
    require(destination.resolve().is_relative_to(REPO.resolve()) and not destination.exists(), 'new_local_destination_required')
    destination.mkdir(parents=True)
    for name, content in files.items():
        path = destination.joinpath(*PurePosixPath(name).parts)
        require(path.resolve().is_relative_to(destination.resolve()), 'unsafe_download_path')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(content)
    verification = json.loads(run([*DOCKER, 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
        '--user', '10001:10001', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--env', 'OPENAI_API_KEY=', '--env', 'LLM_KEY=', '--env', 'PYTHONDONTWRITEBYTECODE=1',
        '--mount', 'type=bind,source=' + str(destination.resolve()) + ',target=/snapshot,readonly',
        '--entrypoint', 'python', image_id, '-B', '-c', VALIDATE]))
    require(verification.get('official_sealed_validation') is True and verification.get('review_passed') is True
        and verification['job_id'] == job_id and verification['attempt_id'] == attempt
        and verification['card_count'] == len(manifest['cards']), 'official_validation_not_passed')
    report = {'verified': True, 'producer': manifest['producer'], 'job_id': job_id, 'attempt_id': attempt,
        'dedupe_key': job_id + ':' + attempt, 'result_sha256': manifest['job']['result_sha256'],
        'sealed_manifest_sha256': manifest['files']['manifest.json']['sha256'],
        'cards': [{**row, 'local_path': str(destination.joinpath(*PurePosixPath(prefix + row['path']).parts))}
            for row in manifest['cards']], 'review': manifest['review'], 'official_validation': verification,
        'original_png_bytes_unchanged': True, 'rendering_performed': False,
        'publication_state': 'not_queried', 'approval_or_publication_performed': False,
        'validation_source_commit': config['validation_source_commit'], 'generation_source_commit': None,
        'server_writes': 0, 'llm_calls': 0}
    (destination / 'view-evidence.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', type=Path, default=HERE / 'production-binding.json')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--list', action='store_true')
    mode.add_argument('--job')
    parser.add_argument('--attempt')
    args = parser.parse_args()
    require(bool(args.job) == bool(args.attempt), 'job_and_attempt_required_together')
    config = json.loads(args.binding.read_bytes())
    history_path = REPO / config['announcement_history']
    history_bytes = history_path.read_bytes()
    history = json.loads(history_bytes)
    history_pairs(history)
    report = apply_history(json.loads(server(config, 'list')), history, history_bytes) if args.list else export(config, args.job, args.attempt)
    require(history_path.read_bytes() == history_bytes, 'announcement_history_changed_during_read')
    report['announcement_history_sha256'] = digest(history_bytes)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Neither transport failure nor validation failure may be called zero passes.
        import re
        reason = str(error) if isinstance(error, RuntimeError) and re.fullmatch(r'[a-z0-9_]{1,100}', str(error)) else 'monitor_read_failed'
        print(json.dumps({'status': 'blocked', 'reason': reason, 'new_review_passed_count': None,
            'absence_verified': False, 'notification_required': True, 'server_writes': 0, 'llm_calls': 0}))
        raise SystemExit(2)
