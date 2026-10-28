from contextlib import closing
from datetime import date
import hashlib
import gzip
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.request

from personal_vault.activities import (ActivityError, export_cuh, import_cuh, list_activities, activity_evidence,
                                       scan_activity_candidates, validate_bundle, verify_activities)
from personal_vault.memory_lifecycle import current_profile, update_lifecycle
from personal_vault.memory_review import MemoryReviewRepository, create_memory_review_server
from personal_vault.memory_store import decide_memory_candidate
from personal_vault.reader import create_reader_server


def native_fixture(root, day='2026-10-01', model=True):
    root.mkdir(parents=True, exist_ok=True)
    events = root / 'segments/segment-1/events.jsonl'
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text('{"kind":"synthetic_event"}\n')
    name = day + '-abcd-10min-memory-summary.md'
    memory = root / 'memories' / name
    memory.parent.mkdir(exist_ok=True)
    memory.write_text(f'## Recording summary\n\n### 本次活动\n\n开发合成项目 X。\n\n## Citations\n\n- {events}\n')
    report = dict(kind='daily', key=day, title=day + ' 日报', timeZone='Asia/Shanghai',
                  generatedAt=day + 'T23:59:59+08:00', preview=False, usedModel=model,
                  material=f'来源：{name}\n状态：completed\n\n开发合成项目 X。', body='正在开发合成项目 X。')
    path = root / 'reports/daily' / (day + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False))
    return path


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.native = self.root / 'cuh'
        self.vault = self.root / 'vault'
        self.report_path = native_fixture(self.native)

    def export(self, name='one', **fields):
        destination = self.root / name
        export_cuh(cuh_root=self.native, destination=destination, identity_scope='synthetic-user',
                   device_id='synthetic-device', snapshot_id=name, **fields)
        return destination

    def test_import_search_review_profile_and_repeat_keep_provenance(self):
        bundle = self.export()
        result = import_cuh(bundle=bundle, vault_root=self.vault)
        self.assertEqual(result['status'], 'imported')
        self.assertEqual(import_cuh(bundle=bundle, vault_root=self.vault)['status'], 'no_op')
        hit = list_activities(vault_root=self.vault, query='合成项目')['items'][0]
        self.assertEqual(hit['source_kind'], 'model_summary')
        self.assertFalse(hit['offline_complete'])
        self.assertTrue(activity_evidence(vault_root=self.vault, document_id=hit['id'], version_id=hit['version_id'], reference_index=0)['available'])
        scan = scan_activity_candidates(vault_root=self.vault, snapshot_id=result['snapshot_id'])
        self.assertEqual(scan['inserted_candidates'], 1)
        self.assertEqual(scan_activity_candidates(vault_root=self.vault, snapshot_id=result['snapshot_id'])['inserted_candidates'], 0)
        with closing(sqlite3.connect(self.vault / 'memory/memory.sqlite')) as db:
            candidate_id = db.execute('SELECT candidate_id FROM candidates').fetchone()[0]
        review = MemoryReviewRepository(self.vault).get_candidate(candidate_id)
        self.assertEqual(review['candidate']['source_kind'], 'model_summary')
        self.assertEqual(review['context']['messages'][0]['role'], 'model_summary')
        self.assertEqual(len(review['context']['evidence']), 2)
        decide_memory_candidate(vault_root=self.vault, candidate_id=candidate_id, status='confirmed')
        self.assertEqual(current_profile(vault_root=self.vault)['items'], [])
        update_lifecycle(vault_root=self.vault, candidate_id=candidate_id, scope_type='project', scope_key='X',
                         valid_from='2026-10-01', valid_until='2026-10-02', applicability='ended')
        view = current_profile(vault_root=self.vault, as_of='2026-10-01', scope_type='project', scope_key='X')
        self.assertEqual(view['items'][0]['source_kind'], 'model_summary')
        self.assertEqual(current_profile(vault_root=self.vault, as_of='2026-10-02', scope_type='project', scope_key='X')['items'], [])
        self.assertTrue(verify_activities(vault_root=self.vault)['ok'])

    def test_new_versions_and_absence_keep_old_activity_and_candidate_decision(self):
        first = import_cuh(bundle=self.export(), vault_root=self.vault)
        scan_activity_candidates(vault_root=self.vault, snapshot_id=first['snapshot_id'])
        with closing(sqlite3.connect(self.vault / 'memory/memory.sqlite')) as db:
            original_candidate = db.execute('SELECT candidate_id FROM candidates').fetchone()[0]
        decide_memory_candidate(vault_root=self.vault, candidate_id=original_candidate, status='confirmed')
        initial = list_activities(vault_root=self.vault)['items'][0]
        report = json.loads(self.report_path.read_text()); report['body'] = '合成项目 X 已完成。'
        self.report_path.write_text(json.dumps(report))
        import_cuh(bundle=self.export('two'), vault_root=self.vault)
        latest = list_activities(vault_root=self.vault)['items'][0]
        self.assertEqual(latest['id'], initial['id'])
        self.assertNotEqual(latest['version_id'], initial['version_id'])
        old = list_activities(vault_root=self.vault, document_id=initial['id'], version_id=initial['version_id'])['items'][0]
        self.assertIn('正在开发', old['report']['body'])
        native_fixture(self.native, day='2026-10-02', model=False)
        import_cuh(bundle=self.export('three', days=['2026-10-02']), vault_root=self.vault)
        self.assertEqual(len(list_activities(vault_root=self.vault)['items']), 2)
        with closing(sqlite3.connect(self.vault / 'memory/memory.sqlite')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT status FROM candidates').fetchone()[0], 'confirmed')
        self.assertTrue(verify_activities(vault_root=self.vault)['ok'])

    def test_integrity_paths_and_snapshot_identity(self):
        bundle = self.export(include_events=True)
        import_cuh(bundle=bundle, vault_root=self.vault)
        self.assertTrue(list_activities(vault_root=self.vault)['items'][0]['offline_complete'])
        manifest = json.loads((bundle / 'manifest.json').read_text())
        manifest['files']['../outside'] = 'a' * 64
        (bundle / 'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaises(ActivityError):
            import_cuh(bundle=bundle, vault_root=self.vault)
        (bundle / 'manifest.json').write_text(json.dumps({key: value for key, value in manifest.items() if key != 'files'} | {'files': {key: value for key, value in manifest['files'].items() if key != '../outside'}}))
        manifest = json.loads((bundle / 'manifest.json').read_text())
        manifest['captured_at'] = '2026-10-02T00:00:00Z'
        (bundle / 'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ActivityError, 'snapshot identity'):
            import_cuh(bundle=bundle, vault_root=self.vault)
        with closing(sqlite3.connect(self.vault / 'canonical/activities.sqlite')) as db, db:
            db.execute("UPDATE activity_fts SET body='corrupted'")
        with self.assertRaisesRegex(ActivityError, 'search index'):
            verify_activities(vault_root=self.vault)

    def test_source_revision_mismatch_and_preview_are_not_published(self):
        memory = next((self.native / 'memories').glob('*.md'))
        memory.write_text(memory.read_text().replace('开发合成项目 X。', '发生了其他活动。'))
        with self.assertRaisesRegex(ActivityError, 'revision'):
            self.export()
        self.assertFalse((self.root / 'one').exists())
        native_fixture(self.native)
        report = json.loads(self.report_path.read_text()); report['preview'] = True
        self.report_path.write_text(json.dumps(report))
        with self.assertRaisesRegex(ActivityError, 'no completed'):
            self.export()


    def test_cli_and_pi_activity_retrieval_use_typed_bounded_results(self):
        from personal_vault.cli import main
        from personal_vault.recall import RecallRepository
        def invoke(args):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args), 0)
            return json.loads(output.getvalue())
        bundle = self.root / 'cli-bundle'
        invoke(['cuh', 'export', str(self.native), str(bundle), '--identity-scope', 'user', '--device-id', 'device', '--snapshot-id', 'cli'])
        imported = invoke(['cuh', 'import', str(bundle), str(self.vault)])
        invoke(['cuh', 'scan', str(self.vault), '--snapshot-id', str(imported['snapshot_id'])])
        self.assertTrue(invoke(['cuh', 'verify', str(self.vault)])['ok'])
        self.assertEqual(len(invoke(['cuh', 'search', str(self.vault), '合成'])['items']), 1)
        recall = RecallRepository(self.vault)
        hit = recall.activity_search('合成', budget_chars=500)['items'][0]
        self.assertEqual(hit['source_kind'], 'model_summary')
        self.assertTrue(hit['reader_url'].startswith('http://127.0.0.1:8767/activities?'))
        evidence = recall.activity_context(hit['document_id'], hit['version_id'], reference_index=0, budget_chars=500)
        self.assertLessEqual(len(evidence['text']), 500)
        with closing(sqlite3.connect(self.vault / 'memory/memory.sqlite')) as db:
            candidate_id = db.execute('SELECT candidate_id FROM candidates').fetchone()[0]
        invoke(['memory', 'decide', str(self.vault), candidate_id, '--status', 'confirmed'])
        self.assertEqual(invoke(['memory', 'profile', str(self.vault)])['review_count'], 1)
        event = invoke(['memory', 'lifecycle', str(self.vault), candidate_id, '--scope-type', 'global', '--valid-from', '2026-01-01', '--applicability', 'active'])
        self.assertEqual(invoke(['memory', 'profile', str(self.vault)])['confirmed_count'], 1)
        self.assertEqual(recall.profile()['items'][0]['source_kind'], 'model_summary')
        invoke(['memory', 'undo', str(self.vault), str(event['event_id'])])
        self.assertGreater(len(invoke(['memory', 'history', str(self.vault), '--candidate-id', candidate_id])['items']), 0)

    def test_reader_and_review_http_expose_typed_evidence_and_lifecycle(self):
        result = import_cuh(bundle=self.export(), vault_root=self.vault)
        scan_activity_candidates(vault_root=self.vault, snapshot_id=result['snapshot_id'])
        with closing(sqlite3.connect(self.vault / 'memory/memory.sqlite')) as db:
            candidate_id = db.execute('SELECT candidate_id FROM candidates').fetchone()[0]
        for server in (create_reader_server(self.vault / 'canonical/archive.sqlite', self.vault), create_memory_review_server(self.vault)):
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                is_reader = hasattr(server.RequestHandlerClass, 'reader_repository')
                path = '/api/activities?q=synthetic' if is_reader else '/api/candidates/' + candidate_id
                with urllib.request.urlopen(base + path, timeout=5) as response:
                    payload = json.loads(response.read())
                if not is_reader:
                    self.assertEqual(payload['candidate']['source_kind'], 'model_summary')
                    body = dict(candidate_id=candidate_id, scope_type='global', valid_from='2026-10-01', applicability='active')
                    request = urllib.request.Request(base + '/api/lifecycle', data=json.dumps(body).encode(), headers={'Content-Type':'application/json'})
                    with urllib.request.urlopen(request, timeout=5) as response:
                        self.assertGreater(json.loads(response.read())['event_id'], 0)
                else:
                    self.assertEqual(payload['items'], [])
                    with urllib.request.urlopen(base + '/activities', timeout=5) as response:
                        self.assertIn('活动日报', response.read().decode())
            finally:
                server.shutdown(); server.server_close(); thread.join(5)

    def test_noop_rejects_changed_evidence_and_corrupt_projection(self):
        bundle = self.export()
        import_cuh(bundle=bundle, vault_root=self.vault)
        with closing(sqlite3.connect(self.vault / 'canonical/activities.sqlite')) as db, db:
            db.execute("UPDATE versions SET body='corrupted'")
        with self.assertRaisesRegex(ActivityError, 'projection'):
            import_cuh(bundle=bundle, vault_root=self.vault)

    def test_gzip_event_references_can_be_archived_without_loading_the_stream(self):
        events = self.native / 'segments/segment-1/events.jsonl'
        compressed = events.with_suffix('.jsonl.gz')
        compressed.write_bytes(gzip.compress(events.read_bytes()))
        memory = next((self.native / 'memories').glob('*.md'))
        memory.write_text(memory.read_text().replace(str(events), str(compressed)))
        import_cuh(bundle=self.export(include_events=True), vault_root=self.vault)
        hit = list_activities(vault_root=self.vault)['items'][0]
        self.assertTrue(hit['offline_complete'])
        reference = activity_evidence(vault_root=self.vault, document_id=hit['id'], version_id=hit['version_id'], reference_index=1)
        self.assertTrue(reference['available'])
        self.assertNotIn('content', reference)

    def test_export_matches_native_memory_summary_and_factual_recording_sections(self):
        memory = next((self.native / 'memories').glob('*.md'))
        events = self.native / 'segments/segment-1/events.jsonl'
        memory.write_text('---\ngeneration: model\n---\n\n## Memory summary\n\n### 本次活动\n\n开发合成项目 X。\n\n## Recording summary\n\n### Editor\n\n窗口活动。\n\n## Citations\n\n- ' + str(events) + '\n')
        imported = import_cuh(bundle=self.export(), vault_root=self.vault)
        self.assertEqual(list_activities(vault_root=self.vault)['items'][0]['evidence'][0]['kind'], 'model_summary')
        memory.write_text('---\ngeneration: factual\n---\n\n## Recording summary\n\n### Editor\n\n窗口活动。\n\n### 时序证据\n\n原始步骤。\n\n## Citations\n\n- ' + str(events) + '\n')
        report = json.loads(self.report_path.read_text())
        report['material'] = '来源：' + memory.name + '\n状态：completed\n\nEditor\n窗口活动。'
        self.report_path.write_text(json.dumps(report))
        import_cuh(bundle=self.export('factual'), vault_root=self.vault)
        self.assertEqual(list_activities(vault_root=self.vault)['items'][0]['evidence'][0]['kind'], 'activity_observation')
