"""Read-only seals for article and RAG artifacts; no generation imports or writes."""
import base64
import hashlib
import json
from pathlib import Path
import re
import stat
from uuid import UUID
from types import SimpleNamespace
import rag_contract

COMMIT = None
ARTIFACTS = None
BASELINE = None


def safe(path):
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink()
        and all(not parent.is_symlink() for parent in path.parents), 'unsafe_private_path')
    return path


audit = SimpleNamespace(safe=safe, sha=lambda path: digest(raw(path)))

def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def raw(path, maximum=16 * 1024 * 1024):
    audit.safe(path)
    before = path.stat()
    require(stat.S_ISREG(before.st_mode) and before.st_size <= maximum, 'invalid_artifact_file')
    data = path.read_bytes()
    after = path.stat()
    require((before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        == (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'artifact_changed_during_read')
    return data


def document(path, maximum=16 * 1024 * 1024):
    def unique(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs), 'duplicate_json_key')
        return value
    data = raw(path, maximum)
    return json.loads(data, object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(RuntimeError('invalid_json_number'))), data


def build_manifest(job):
    job_id, attempt_id = job['job_id'], job['generation_attempt_id']
    require(str(UUID(job_id)) == job_id and str(UUID(attempt_id)) == attempt_id, 'invalid_artifact_identity')
    directory = audit.safe(ARTIFACTS / 'jobs' / job_id / 'attempts' / attempt_id)
    manifest, manifest_raw = document(directory / 'manifest.json', 32768)
    launch, launch_raw = document(directory / 'launch.json', 8192)
    finished, exit_raw = document(directory / 'exit.json', 2048)
    result, result_raw = document(directory / 'result.json')
    require(finished['returncode'] == 0 and digest(result_raw) == job['result_sha256'], 'result_not_successfully_sealed')
    request = {'source_id': job['source_id'], 'source_url': job['canonical_url'],
        'content_type': job['content_type'], 'menu_work_id': job['menu_work_id']}
    identity = {'producer': 'ani_menu_agent', 'simulated': False, 'job_id': job_id,
        'generation_attempt_id': attempt_id, 'input_sha256': job['input_sha256'], 'request': request}
    if 'cover_history_sha256' in launch:
        identity['cover_history_sha256'] = launch['cover_history_sha256']
    require(launch == identity and result['expected_work_request'] == request
        and all(manifest.get(key) == value for key, value in identity.items())
        and manifest['outcome'] == 'ready_for_staging' and manifest['producer_status'] == 'ready_for_feed'
        and job['artifact_path'] == (directory / 'manifest.json').relative_to(ARTIFACTS).as_posix(), 'sealed_identity_changed')
    quality, qa = result.get('quality_report'), result.get('qa_report')
    require(result.get('status') == 'ready_for_feed' and result.get('review_mode') == 'llm'
        and result.get('editorial_decision') == 'approved_for_feed'
        and isinstance(quality, dict) and quality.get('decision') == 'pass_candidate' and quality.get('hard_blockers') == []
        and isinstance(qa, list) and all(isinstance(row, dict) and isinstance(row.get('severity'), str)
            and row['severity'] not in {'blocker', 'critical', 'error'} for row in qa)
        and isinstance(result.get('language_review'), dict) and result['language_review']
        and isinstance(result.get('usage_records'), list)
        and any(isinstance(row, dict) and row.get('stage') == 'review' for row in result['usage_records']),
        'review_not_passed')
    package = result['package']
    request_id = package['request_id']
    require(re.fullmatch(r'[A-Za-z0-9_-]{1,300}', request_id) and package['menu_work_ids'] == [job['menu_work_id']]
        and package['content_type'] == job['content_type'], 'package_identity_changed')
    cards = package['cards']
    require(isinstance(cards, list) and 2 <= len(cards) <= 10, 'unexpected_card_count')
    blobs = {'manifest.json': manifest_raw, 'launch.json': launch_raw, 'exit.json': exit_raw, 'result.json': result_raw}
    images = []
    for page, card in enumerate(cards, 1):
        require(card['page'] == page, 'card_order_changed')
        name = f'cards/{request_id}/card_{page:02d}.png'
        data = raw(directory / name, 20 * 1024 * 1024)
        require(len(data) >= 24 and data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR'
            and int.from_bytes(data[16:20], 'big') == 1308 and int.from_bytes(data[20:24], 'big') == 1632
            and digest(data) == card['rendered_image_key'], 'original_card_hash_or_dimensions_changed')
        blobs[name] = data
        images.append({'page': page, 'path': name, 'sha256': digest(data), 'bytes': len(data),
            'width': 1308, 'height': 1632, 'title_lines': card.get('title_lines', [])})
    if 'cover_history_sha256' in launch:
        blobs['cover-history.json'] = raw(directory / 'cover-history.json')
        require(digest(blobs['cover-history.json']) == launch['cover_history_sha256'], 'cover_history_changed')
    expected_files = {name: {'bytes': len(data), 'sha256': digest(data)} for name, data in blobs.items()
        if name not in {'manifest.json', 'launch.json', 'exit.json'}}
    require(manifest['files'] == expected_files, 'sealed_file_inventory_changed')
    actual_cards = {path.relative_to(directory).as_posix() for path in (directory / 'cards').rglob('*')
        if path.is_file() or path.is_symlink()}
    require(actual_cards == {row['path'] for row in images}, 'unexpected_card_files')
    keys = {'job_id', 'generation_attempt_id', 'job_kind', 'input_sha256', 'source_id', 'content_type',
        'menu_work_id', 'canonical_url', 'execution_status', 'outcome', 'producer_status', 'artifact_path', 'result_sha256'}
    selected_job = {key: job[key] for key in keys}
    output = {'schema_version': 1, 'validation_source_commit': COMMIT, 'generation_source_commit': None,
        'generation_provenance': 'original_launch_does_not_record_source_commit',
        'baseline_source_commit': 'e4cf3e9751c1e99dd04af5c9d88bae6f7c5c4097', 'new_since_resume_baseline': True,
        'baseline_sha256': audit.sha(BASELINE), 'job': selected_job,
        'request_id': request_id, 'finished_at': job['finished_at'], 'cards': images,
        'review': {'mode': 'llm', 'editorial_decision': 'approved_for_feed', 'quality_decision': 'pass_candidate',
            'hard_blockers': [], 'nonblocking_qa_issues': len(qa), 'language_review_present': True},
        'publication': 'not_approved_or_published_by_this_read_only_tool',
        'producer': 'article', 'local_official_validation_required': True,
        'files': {name: {'bytes': len(data), 'sha256': digest(data)} for name, data in blobs.items()}}
    return output, blobs


def build_rag_manifest(job):
    """Validate the native RAG ledger/launch/result seal; decode unchanged PNGs."""
    job_id, attempt = job['job_id'], job['generation_attempt_id']
    require(str(UUID(job_id)) == job_id and str(UUID(attempt)) == attempt, 'invalid_artifact_identity')
    directory = safe(ARTIFACTS / 'rag/jobs' / job_id / 'attempts' / attempt)
    manifest, manifest_raw = document(directory / 'manifest.json', 16384)
    launch, launch_raw = document(directory / 'launch.json', 128 * 1024)
    result, result_raw = document(directory / 'result.json', 96 * 1024 * 1024)
    identity = {key: job[key] for key in ('job_id', 'generation_attempt_id', 'input_sha256', 'admission_sha256')}
    request = rag_contract.validate_request(job['request'])
    admission = rag_contract.validate_admission_receipt(job['admission_receipt'], request)
    require(request.input_sha256 == job['input_sha256'] and digest(encoded(admission)) == job['admission_sha256'],
            'rag_request_admission_changed')
    require(manifest.get('schema_version') == 1 and manifest.get('identity') == identity
        and manifest.get('files') == {'launch.json': digest(launch_raw), 'result.json': digest(result_raw)}
        and digest(result_raw) == job['result_sha256']
        and launch == {'identity': identity, 'request': job['request'], 'admission_receipt': admission}
        and job['artifact_path'] == (directory / 'manifest.json').relative_to(ARTIFACTS).as_posix(),
        'rag_artifact_seal_changed')
    native = result.get('request', {})
    require(result.get('producer') == 'ani_rag' and result.get('schema_version') == 1
        and result.get('job_id') == job_id and result.get('generation_attempt_id') == attempt
        and result.get('namespace') == request.namespace and result.get('work_id') == request.work_id
        and native.get('work_id') == request.work_id and native.get('menu_work_ids') == [request.menu_work_id]
        and native.get('content_type') == request.content_type and native.get('query') == request.query
        and sorted(native.get('seed_evidence_ids', [])) == [row[0] for row in request.seed_evidence]
        and result.get('source_ids') == list(request.allowed_source_ids), 'rag_native_scope_changed')
    review, usage = result.get('review'), result.get('usage_records')
    require(result.get('simulated') is False and result.get('review_mode') == 'llm'
        and result.get('outcome') == job.get('outcome') == 'ready_for_staging'
        and result.get('producer_status') == job.get('producer_status') == 'ready_for_downstream'
        and job.get('execution_status') == 'succeeded'
        and isinstance(review, dict) and review.get('decision') == 'pass'
        and isinstance(review.get('issues'), list)
        and all(isinstance(row, dict) and row.get('blocking') is False for row in review['issues'])
        and isinstance(usage, list) and all(isinstance(row, dict) for row in usage)
        and any(row.get('stage') == 'review' and row.get('simulated') is False for row in usage)
        and usage == job.get('usage_records'), 'rag_review_not_passed')
    accounting = result.get('cost_accounting')
    require(isinstance(accounting, dict) and type(accounting.get('complete')) is bool,
        'rag_accounting_missing')
    complete = accounting['complete'] and all(row.get('estimated_cost_usd') is not None for row in usage)
    require(job.get('cost_complete') is complete, 'rag_ledger_accounting_changed')
    cards = result.get('rendered_cards')
    require(isinstance(cards, list) and 2 <= len(cards) <= 10, 'rag_cards_missing')
    blobs = {'manifest.json': manifest_raw, 'launch.json': launch_raw, 'result.json': result_raw}
    images = []
    for page, card in enumerate(cards, 1):
        require(type(card.get('page')) is int and card['page'] == page, 'rag_card_order_changed')
        data = base64.b64decode(card['png_base64'], validate=True)
        require(24 <= len(data) <= 20 * 1024 * 1024 and data[:8] == b'\x89PNG\r\n\x1a\n'
            and data[12:16] == b'IHDR' and int.from_bytes(data[16:20], 'big') == 1308
            and int.from_bytes(data[20:24], 'big') == 1632
            and (card.get('width'), card.get('height')) == (1308, 1632)
            and digest(data) == card.get('sha256'), 'rag_original_card_changed')
        name = f'cards/card_{page:02d}.png'
        blobs[name] = data
        images.append({'page': page, 'path': name, 'sha256': digest(data), 'bytes': len(data),
            'width': 1308, 'height': 1632, 'decoded_from': 'result.json/rendered_cards/png_base64'})
    output = {'schema_version': 1, 'producer': 'rag', 'validation_source_commit': COMMIT,
        'generation_source_commit': None, 'generation_provenance': 'original_launch_does_not_record_source_commit',
        'new_since_resume_baseline': True, 'job': job, 'finished_at': job['finished_at'],
        'menu_work_id': request.menu_work_id, 'content_type': request.content_type,
        'review': {'mode': 'llm', 'decision': 'pass', 'blocking_issues': [],
            'nonblocking_issues': len(review['issues'])}, 'cards': images,
        'publication': 'not_approved_or_published_by_this_read_only_tool',
        'local_official_validation_required': True,
        'files': {name: {'bytes': len(data), 'sha256': digest(data)} for name, data in blobs.items()}}
    return output, blobs
