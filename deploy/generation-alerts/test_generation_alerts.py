"""Offline regression coverage: fake subprocesses, temporary artifacts, no network."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zlib

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


contract = module('rag_contract', REPO / 'worker/menu_worker/rag_contract.py')
limits = module('daily_limits', REPO / 'worker/menu_worker/daily_limits.py')
observer = module('generation_observer', HERE.parent / 'generation-observability/export_snapshot.py')
artifacts = module('artifact_readers', HERE / 'artifact_readers.py')
server = module('alert_server', HERE / 'alert_server.py')
fetch = module('fetch_alerts', HERE / 'fetch_verified_cards.py')
fixtures = module('observer_fixtures', HERE.parent / 'generation-observability/test_export_snapshot.py')
NOW = datetime(2026, 11, 28, 5, tzinfo=timezone.utc)


def png():
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1308, 1632, 8, 2, 0, 0, 0)) + chunk(
        b'IDAT', zlib.compress((b'\0' + bytes([40, 100, 170]) * 1308) * 1632)) + chunk(b'IEND', b'')


def job(producer='rag', **extra):
    return {'job_id': str(uuid4()), 'generation_attempt_id': str(uuid4()), 'job_kind': 'anime_generate',
        'execution_status': 'succeeded', 'outcome': 'ready_for_staging', 'finished_at': '2026-11-27T09:40:00Z',
        'producer_status': 'ready_for_downstream' if producer == 'rag' else 'ready_for_feed', **extra}


def rag_fixture(root):
    request = {'namespace': 'fixture', 'work_id': 'work-7', 'menu_work_id': 7, 'content_type': 'guide',
        'query': 'fixture guide', 'seed_evidence': [{'document_id': 'evidence-1', 'content_sha256': 'a' * 64}],
        'allowed_source_ids': ['official']}
    admission = {'schema_version': 2, 'reservation_id': str(uuid4()), 'policy_date': '2026-11-27',
        'policy_sha256': 'b' * 64, 'input_sha256': contract.validate_request(request).input_sha256,
        'counts_slot': True, 'attempt_ordinal': 42, 'limit_revision_sha256': 'c' * 64}
    row = job(request=request, admission_receipt=admission, input_sha256=admission['input_sha256'],
        admission_sha256=contract.digest(admission))
    identity = {key: row[key] for key in ('job_id', 'generation_attempt_id', 'input_sha256', 'admission_sha256')}
    image = png()
    usage = [{'stage': 'review', 'simulated': False, 'estimated_cost_usd': '0.01'}]
    result = {'schema_version': 1, 'producer': 'ani_rag', 'job_id': row['job_id'],
        'generation_attempt_id': row['generation_attempt_id'], 'namespace': 'fixture', 'work_id': 'work-7',
        'request': {'work_id': 'work-7', 'menu_work_ids': [7], 'content_type': 'guide', 'query': 'fixture guide',
            'seed_evidence_ids': ['evidence-1']}, 'source_ids': ['official'], 'simulated': False, 'review_mode': 'llm',
        'review': {'decision': 'pass', 'issues': []}, 'outcome': 'ready_for_staging',
        'producer_status': 'ready_for_downstream', 'usage_records': usage, 'cost_accounting': {'complete': True},
        'rendered_cards': [{'page': page, 'sha256': artifacts.digest(image), 'width': 1308, 'height': 1632,
            'png_base64': base64.b64encode(image).decode()} for page in (1, 2)]}
    launch = {'identity': identity, 'request': request, 'admission_receipt': admission}
    directory = root / 'rag/jobs' / row['job_id'] / 'attempts' / row['generation_attempt_id']
    directory.mkdir(parents=True)
    for name, data in (('launch.json', launch), ('result.json', result)):
        (directory / name).write_bytes(artifacts.encoded(data))
    manifest = {'schema_version': 1, 'identity': identity, 'files': {
        name: artifacts.digest((directory / name).read_bytes()) for name in ('launch.json', 'result.json')}}
    (directory / 'manifest.json').write_bytes(artifacts.encoded(manifest))
    row.update(artifact_path=(directory / 'manifest.json').relative_to(root).as_posix(),
        result_sha256=manifest['files']['result.json'], usage_records=usage, cost_complete=True)
    return row, result, directory, image


def runtime(active=False, timer=False, failed=False):
    return {'units': {'me-nu-daily-schedule.service': {'ActiveState': 'inactive'},
        'me-nu-success-only-resume-20261127.service': {'ActiveState': 'failed' if failed else 'activating' if active else 'inactive'},
        'me-nu-daily-schedule.timer': {'ActiveState': 'active' if timer else 'inactive',
            'UnitFileState': 'enabled' if timer else 'disabled'}},
        'containers': [{'service': name, 'state': 'running' if active else 'exited'}
            for name in ('daily-controller', 'generation-worker', 'rag-worker')]}


class CombinedQueryTests(unittest.TestCase):
    def test_query_is_repeatable_read_only_and_includes_both_ledgers(self):
        rows = {name: [] for name in server.TABLES}
        rows.update(tables=list(server.TABLES), menu_worker_schema=[{'version': 8}])
        calls = []
        def run(args, data):
            calls.append((args, data.decode()))
            return json.dumps(rows).encode()
        server.jobs_snapshot(run)
        sql = calls[0][1]
        self.assertIn('REPEATABLE READ READ ONLY', sql)
        self.assertIn('FROM public.content_rag_generation_job', sql)
        self.assertIn('FROM public.content_generation_job', sql)
        self.assertTrue(sql.endswith('ROLLBACK;'))
        for statement in ('INSERT ', 'UPDATE ', 'DELETE ', 'CREATE ', 'ALTER '):
            self.assertNotIn(statement, sql)
        rows['tables'].append('unexpected')
        with self.assertRaisesRegex(RuntimeError, 'expected_v8_jobs_schema'): server.jobs_snapshot(run)

    def test_original_eight_and_public_rag_baseline_preserved(self):
        originals = [job('article') for _ in range(8)]
        article, old_rag, new_rag = job('article'), job(), job()
        rows = {'content_generation_job': [*originals, article], 'content_rag_generation_job': [old_rag, new_rag]}
        before = deepcopy(rows)
        found = server.candidates(rows, {row['job_id'] for row in originals}, {server.key(old_rag)})
        self.assertEqual({server.key(row) for _, row in found}, {server.key(article), server.key(new_rag)})
        self.assertEqual(rows, before)

    def test_duplicate_attempt_rejected_not_double_announced(self):
        row = job()
        with self.assertRaisesRegex(RuntimeError, 'duplicate_job_attempt'):
            server.candidates({'content_generation_job': [], 'content_rag_generation_job': [row, row]}, set(range(8)), set())

    def test_failed_query_cannot_report_zero_or_hide_stopped_runtime(self):
        report = server.collect({'validation_source_commit': 'fixture'}, binding=lambda _: (set(range(8)), set()),
            snapshot=lambda: (_ for _ in ()).throw(RuntimeError('read_only_query_failed')),
            runtime=lambda **_: {'status': 'stopped', 'alert_required': True})
        self.assertIsNone(report['review_passed_count'])
        self.assertFalse(report['absence_verified'])
        self.assertEqual(report['query_status'], 'failed')
        self.assertEqual(report['runtime']['status'], 'stopped')

    def test_seal_failure_is_partial_not_zero(self):
        with patch.object(artifacts, 'build_rag_manifest', side_effect=RuntimeError('rag_artifact_seal_changed')):
            report = server.collect({'validation_source_commit': 'fixture'}, binding=lambda _: (set(range(8)), set()),
                snapshot=lambda: {'content_generation_job': [], 'content_rag_generation_job': [job()]},
                runtime=lambda **_: {'status': 'running', 'alert_required': False})
        self.assertIsNone(report['review_passed_count'])
        self.assertFalse(report['absence_verified'])
        self.assertEqual(report['seal_status'], 'failed')
        self.assertEqual(len(report['candidate_errors']), 1)


class RagArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.row, self.result, self.directory, self.image = rag_fixture(self.root)
        self.patches = [patch.object(artifacts, 'ARTIFACTS', self.root), patch.object(artifacts, 'COMMIT', 'fixture')]
        for item in self.patches: item.start()
    def tearDown(self):
        for item in self.patches: item.stop()
        self.temporary.cleanup()
    def reseal(self):
        raw = artifacts.encoded(self.result)
        (self.directory / 'result.json').write_bytes(raw)
        manifest = json.loads((self.directory / 'manifest.json').read_bytes())
        manifest['files']['result.json'] = artifacts.digest(raw)
        (self.directory / 'manifest.json').write_bytes(artifacts.encoded(manifest))
        self.row['result_sha256'] = artifacts.digest(raw)
    def test_valid_rag_pass_decodes_exact_original_png_and_retains_seals(self):
        before = {path.name: path.read_bytes() for path in self.directory.iterdir()}
        manifest, files = artifacts.build_rag_manifest(self.row)
        self.assertEqual(files['cards/card_01.png'], self.image)
        self.assertEqual(manifest['review']['decision'], 'pass')
        self.assertIsNone(manifest['generation_source_commit'])
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.directory.iterdir()})
    def test_result_tamper_rejected(self):
        (self.directory / 'result.json').write_bytes(b'{}')
        with self.assertRaisesRegex(RuntimeError, 'rag_artifact_seal_changed'):
            artifacts.build_rag_manifest(self.row)
    def test_resealed_scope_change_rejected(self):
        self.result['request']['menu_work_ids'] = [999]
        self.reseal()
        with self.assertRaisesRegex(RuntimeError, 'rag_native_scope_changed'): artifacts.build_rag_manifest(self.row)
    def test_resealed_blocker_rejected(self):
        self.result['review']['issues'] = [{'blocking': True}]
        self.reseal()
        with self.assertRaisesRegex(RuntimeError, 'rag_review_not_passed'): artifacts.build_rag_manifest(self.row)
    def test_resealed_simulated_review_rejected(self):
        self.result['simulated'] = True
        self.reseal()
        with self.assertRaisesRegex(RuntimeError, 'rag_review_not_passed'): artifacts.build_rag_manifest(self.row)
    def test_resealed_wrong_card_hash_rejected(self):
        self.result['rendered_cards'][0]['sha256'] = '0' * 64
        self.reseal()
        with self.assertRaisesRegex(RuntimeError, 'rag_original_card_changed'): artifacts.build_rag_manifest(self.row)
    def test_wrong_attempt_ledger_and_accounting_rejected(self):
        self.row['cost_complete'] = False
        with self.assertRaisesRegex(RuntimeError, 'rag_ledger_accounting_changed'): artifacts.build_rag_manifest(self.row)
    def test_launch_admission_changed_rejected(self):
        self.row['admission_receipt']['attempt_ordinal'] += 1
        with self.assertRaisesRegex(RuntimeError, 'rag_request_admission_changed'): artifacts.build_rag_manifest(self.row)
    def test_tar_export_revalidates_every_member_and_rejects_traversal(self):
        manifest, blobs = artifacts.build_rag_manifest(self.row)
        prefix = f"artifacts/rag/jobs/{self.row['job_id']}/attempts/{self.row['generation_attempt_id']}/"
        files = {'candidate.json': artifacts.encoded(manifest), 'job.json': artifacts.encoded(self.row),
            **{prefix + name: value for name, value in blobs.items()}}
        def archive(extra=None):
            stream = BytesIO()
            with tarfile.open(fileobj=stream, mode='w') as tar:
                for name, content in {**files, **(extra or {})}.items():
                    info = tarfile.TarInfo(name); info.size = len(content)
                    tar.addfile(info, BytesIO(content))
            return stream.getvalue()
        actual, actual_prefix = fetch.validate_archive(archive(), manifest, artifacts.digest(files['candidate.json']))
        self.assertEqual(actual, files); self.assertEqual(actual_prefix, prefix)
        with self.assertRaisesRegex(RuntimeError, 'unexpected_download_member'):
            fetch.validate_archive(archive({'../outside': b'bad'}), manifest, artifacts.digest(files['candidate.json']))


class HistoryTests(unittest.TestCase):
    def test_dedupe_uses_job_and_attempt_and_preserves_both_history_maps(self):
        old = job(); retry = {**old, 'generation_attempt_id': str(uuid4())}
        history = {'schema_version': 1, 'announced': {old['job_id']: {'job_id': old['job_id'],
            'attempt_id': old['generation_attempt_id'], 'title': 'original'}}, 'reported_errors': {'old-error': {'keep': True}}}
        before = deepcopy(history)
        report = {'jobs': [{**row, 'dedupe_key': server.key(row)} for row in (old, retry)],
            'query_status': 'ok', 'seal_status': 'ok', 'review_passed_count': 2,
            'runtime': {'status': 'running', 'alert_required': False}}
        output = fetch.apply_history(report, history, fetch.encoded(history))
        self.assertEqual(output['new_review_passed_count'], 1)
        self.assertEqual(output['jobs'][0]['generation_attempt_id'], retry['generation_attempt_id'])
        self.assertEqual(history, before)
    def test_missing_attempt_identity_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, 'announcement_attempt_identity_required'):
            fetch.history_pairs({'schema_version': 1, 'announced': {str(uuid4()): {}}, 'reported_errors': {}})
    def test_zero_passes_does_not_hide_runtime_stop(self):
        history = {'schema_version': 1, 'announced': {}, 'reported_errors': {}}
        report = {'jobs': [], 'query_status': 'ok', 'seal_status': 'ok', 'review_passed_count': 0,
            'runtime': {'status': 'stopped', 'reason': 'rag_usage_requires_reconciliation', 'alert_required': True}}
        output = fetch.apply_history(report, history, fetch.encoded(history))
        self.assertEqual(output['new_review_passed_count'], 0)
        self.assertTrue(output['notification_required'])
        self.assertTrue(output['runtime_error_key'].startswith('generation_runtime:'))
    def test_partial_pass_list_does_not_claim_absence(self):
        report = {'jobs': [], 'query_status': 'ok', 'seal_status': 'failed', 'review_passed_count': None,
            'candidate_errors': [{'reason': 'seal_changed'}], 'runtime': {'alert_required': False}}
        output = fetch.apply_history(report, {'schema_version': 1, 'announced': {}, 'reported_errors': {}}, b'fixture')
        self.assertIsNone(output['new_review_passed_count']); self.assertFalse(output['absence_verified'])
    def test_reported_runtime_stop_does_not_repeat_notification(self):
        history = {'schema_version': 1, 'announced': {}, 'reported_errors': {}}
        report = {'jobs': [], 'query_status': 'ok', 'seal_status': 'ok', 'review_passed_count': 0,
            'runtime': {'status': 'stopped', 'reason': 'rag_usage_requires_reconciliation', 'alert_required': True}}
        first = fetch.apply_history(deepcopy(report), history, fetch.encoded(history))
        history['reported_errors'][first['runtime_error_key']] = {'reported_at': '2026-11-28'}
        second = fetch.apply_history(deepcopy(report), history, fetch.encoded(history))
        self.assertTrue(second['runtime_error_already_reported'])
        self.assertFalse(second['notification_required'])
        self.assertEqual(second['runtime']['status'], 'stopped')
        new = job(); report['jobs'] = [{**new, 'dedupe_key': server.key(new)}]
        self.assertTrue(fetch.apply_history(report, history, fetch.encoded(history))['notification_required'])


class RuntimeTests(unittest.TestCase):
    def classify(self, state, env, today='2026-11-27', phase='generating'):
        return server.classify_runtime(state, {'phase': phase}, env, today=today)
    def test_transient_resume_running_with_standing_timer_inactive(self):
        state = {'daily_policy': {'policy_date': '2026-11-27'}, 'status': 'running', 'stop_reason': None}
        result = self.classify(state, runtime(active=True))
        self.assertEqual(result['status'], 'running'); self.assertFalse(result['alert_required'])
        self.assertIn('me-nu-success-only-resume-20261127.service', result['active_controller_units'])
    def test_failed_resume_checkpoint_requires_alert_even_next_day(self):
        state = {'daily_policy': {'policy_date': '2026-11-27'}, 'status': 'stopped',
            'stop_reason': 'rag_usage_requires_reconciliation'}
        result = self.classify(state, runtime(failed=True), today='2026-11-28', phase='blocked')
        self.assertEqual((result['status'], result['reason']), ('stopped', 'rag_usage_requires_reconciliation'))
        self.assertTrue(result['alert_required']); self.assertFalse(result['standing_timer_ready'])
    def test_previous_day_running_is_never_healthy_today(self):
        state = {'daily_policy': {'policy_date': '2026-11-27'}, 'status': 'running'}
        result = self.classify(state, runtime(active=True, timer=True), today='2026-11-28')
        self.assertEqual(result['reason'], 'previous_day_incomplete'); self.assertTrue(result['alert_required'])
    def test_complete_day_without_enabled_timer_warns(self):
        state = {'daily_policy': {'policy_date': '2026-11-27'}, 'status': 'complete',
            'stop_reason': 'daily_success_target_reached'}
        result = self.classify(state, runtime(), phase='complete')
        self.assertEqual(result['status'], 'target_reached'); self.assertTrue(result['alert_required'])
        result = self.classify(state, runtime(timer=True), today='2026-11-28', phase='complete')
        self.assertEqual(result['status'], 'unknown'); self.assertEqual(result['reason'], 'current_day_checkpoint_missing')
    def test_observation_rollover_keeps_last_actual_counts_and_current_null(self):
        value = fixtures.state([fixtures.record(), fixtures.record(rag=True)])
        value.update(status='stopped', stop_reason='rag_usage_requires_reconciliation')
        class FakeSources(fixtures.FakeSources):
            state = Path('/fake/state')
            def read(self, path): return json.dumps({'days': [{'date': '2026-11-27', 'phase': 'blocked'}]}).encode()
        with patch.object(server, 'runtime_snapshot', return_value=runtime(failed=True)):
            output = server.observe_runtime(now=NOW, config={}, factory=lambda: FakeSources(value))
        self.assertEqual(output['availability'], 'available')
        self.assertIsNone(output['daily'])
        self.assertEqual(output['last_verified_day']['daily']['passes'], 2)
        self.assertEqual(output['count_note'], 'current_day_unobserved_not_zero')
        self.assertEqual(output['status'], 'stopped')
    def test_runtime_query_failure_reports_unknown(self):
        class Broken:
            def checkpoint(self): raise OSError('private details')
        result = server.observe_runtime(now=NOW, config={}, factory=Broken)
        self.assertEqual(result['status'], 'unknown'); self.assertIsNone(result['daily'])
        self.assertEqual(result['reason'], 'source_read_failed')
    def test_runtime_commands_are_read_only_and_redact_docker_environment(self):
        calls = []
        def run(args, data=None):
            calls.append(args)
            if 'list-units' in args: return b'me-nu-other-resume.service loaded activating start Resume\n'
            if 'show' in args: return b'LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled\n'
            if 'ps' in args: return b'aabbccddeeff\n'
            return b'{"id":"aabbccddeeff","name":"/worker","state":"exited","service":"rag-worker"}\n'
        result = server.runtime_snapshot(run)
        self.assertIn('me-nu-other-resume.service', result['units'])
        inspect = next(row for row in calls if 'inspect' in row)
        self.assertNotIn('.Config.Env', ' '.join(inspect))
        self.assertFalse(any(action in row for row in calls for action in ('start', 'restart', 'stop', 'run', 'enable')))


class PayloadTests(unittest.TestCase):
    def test_payload_only_loads_stdlib_readers_in_memory(self):
        payload = fetch.payload(json.loads((HERE / 'production-binding.json').read_bytes()))
        compile(payload, '<ssh-stdin>', 'exec')
        self.assertIn(b'sys.dont_write_bytecode=True', payload)
        self.assertNotIn(b'import menu_worker.rag_tasks', payload)


if __name__ == '__main__':
    unittest.main()
