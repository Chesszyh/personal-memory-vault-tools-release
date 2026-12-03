"""Auxiliary export fixtures shared by repository and browser tests."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile


CURRENT_UPDATE = 'AQXa3tGfAgAEAQV0aXRsZRJTeW50aGV0aWMgZG9jdW1lbnQnAQpibG9ja3NCeUlkBWJsb2NrASgA2t7RnwISBGtpbmQBdwhtYXJrZG93bigA2t7RnwISCG1hcmtkb3duAXcuIyMgU2F2ZWQgaGVhZGluZwoKU3ludGhldGljICoqZG9jdW1lbnQgYm9keSoqLggBEHRvcExldmVsQmxvY2tJZHMBdwVibG9jawA='
OLDER_UPDATE = 'AQWeo5ezBwAEAQV0aXRsZQ5PbGRlciBkb2N1bWVudCcBCmJsb2Nrc0J5SWQFYmxvY2sBKACeo5ezBw4Ea2luZAF3CG1hcmtkb3duKACeo5ezBw4IbWFya2Rvd24BdxpPbGRlciAqKmNoZWNrcG9pbnQgYm9keSoqLggBEHRvcExldmVsQmxvY2tJZHMBdwVibG9jawA='


def add_collections(fixture):
    root = fixture.root if hasattr(fixture, 'root') else fixture.database_path.parent.parent
    evidence = root / 'evidence/zip/fixture-newer'
    evidence.mkdir(parents=True)
    (evidence / 'conversations.json').write_text('[]')
    with closing(sqlite3.connect(fixture.database_path)) as db, db:
        next_line = db.execute('SELECT coalesce(max(ndjson_line_number),0) FROM source_records WHERE snapshot_id=2').fetchone()[0]

        def record(path, data, kind='provider_json_file_root', provider='fixture', scope='file_root', index=None):
            nonlocal next_line
            next_line += 1
            raw = json.dumps(data, ensure_ascii=False)
            cursor = db.execute("""INSERT INTO source_records(snapshot_id,record_kind,provider_record_kind,
                record_scope,native_id,source_file_path,array_index,json_pointer,raw_sha256,raw_json,ndjson_line_number)
                VALUES(2,?,?,?,?,?,?,?,?,?,?)""", (kind, provider, scope, None, path, index,
                '' if index is None else '/' + str(index), hashlib.sha256(raw.encode()).hexdigest(), raw, next_line))
            if scope == 'file_root':
                file(path, raw.encode())
            return cursor.lastrowid

        def file(path, data):
            target = evidence / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            db.execute("""INSERT INTO source_file_coverage VALUES(2,?,'file',?,?,?,'preserved_opaque',0,0,'{}')""",
                (path, len(data), hashlib.sha256(data).hexdigest(), 'json' if path.endswith('.json') else 'other'))

        record('sites/projects/project-0001/project.json', {'corpus':'habitat_app_project', 'metadata':{
            'title':'Synthetic website', 'description':'Archived synthetic site', 'current_live_url':'https://example.com'}})
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            def git(*args):
                return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True).stdout
            git('init', '-b', 'main')
            (repo / 'README.md').write_text('Synthetic source\n')
            (repo / 'index.html').write_text('<script>globalThis.__sourceExecuted=true</script>')
            (repo / 'data.bin').write_bytes(b'\x00\x01\x02')
            git('add', '.')
            git('-c', 'user.name=Synthetic', '-c', 'user.email=fixture@example.invalid', 'commit', '-m', 'Synthetic site')
            commit = git('rev-parse', 'HEAD').decode().strip()
            git('bundle', 'create', str(repo / 'source.bundle'), '--all')
            file('sites/projects/project-0001/source/repositories/repository-0001.bundle', (repo / 'source.bundle').read_bytes())
        record('sites/projects/project-0001/versions/app-version-0001.json', {'metadata':{'version_number':'1', 'source_commit_sha':commit}})
        record('sites/projects/project-0001/deployments/app-deployment-0001.json', {'metadata':{'status':'succeeded', 'url':'https://example.com'}})
        file('sites/projects/project-0001/cloudflare/r2/data.bin', b'Archived object')
        record('pages/page-synthetic/metadata.json', {'page_id':'page-synthetic', 'document_type':'page'})
        record('pages/page-synthetic/content/current.json', {'projection':{'title':'Synthetic document',
            'preview':'Synthetic preview', 'materialized_search_text':'Flattened search projection'},
            'head':{'checkpoint_id':'current'}, 'through_sequence':1, 'deltas':[]})
        for sequence, name, update in [(0, 'older', OLDER_UPDATE), (1, 'current', CURRENT_UPDATE)]:
            record(f'pages/page-synthetic/content/checkpoints/{name}.json', {'checkpoint':{
                'checkpoint_id':name,'through_sequence':sequence,'created_at':f'2026-10-0{sequence + 1}T00:00:00Z'},
                'document':{'format':'openai.page.yjs', 'through_sequence':sequence, 'yjs_state_update':update}})
        record('pages/page-synthetic/content/history/000000.json', [{'sequence':1, 'kind':'edit'}])
        record('user.json', {'id':'synthetic-user','email':'fixture@example.invalid','birth_year':2000})
        record('user_settings.json', [{'user_id':'synthetic-user','settings':{'voice_name':'synthetic-voice',
            'training_allowed':False,'sidebar_customization':{'pinned':True},'unknown_setting':{'retained':True}},'beta_settings':{}}])
        share = record('shared_conversations.json', {'id':'share-1','conversation_id':'c1','title':'Synthetic share','is_anonymous':True},
                       'shared_conversation','shared_conversation','element',0)
        record('shared_conversations.json', {'id':'share-2','conversation_id':'missing','title':'Missing original share'},
               'shared_conversation','shared_conversation','element',1)
        files = []
        for i in range(3):
            raw = dict(file_id=f'file-synthetic-{i}', file_name=f'Synthetic file {i}.txt',
                mime_type='text/plain', file_size_bytes=12, file_upload_time='2026-10-01T16:30:00+00:00',
                origination_thread_id='c1' if i != 2 else 'missing', state='ready',
                is_project=i == 0, gizmo_id='g-p-synthetic' if i == 0 else None)
            record_id = record('library_files.json', raw, 'library_file','library_file','element',i)
            asset = db.execute('SELECT id FROM asset_observations WHERE snapshot_id=2 LIMIT 1').fetchone()[0]
            db.execute("""INSERT INTO library_asset_refs(snapshot_id,evidence_path,declared_name,asset_observation_id,
                resolution_status,candidate_count,candidates_json,raw_json) VALUES(2,?,?,?,?,0,'[]',?)""",
                (raw['file_id'],raw['file_name'],asset if i == 0 else None,'resolved' if i == 0 else 'unresolved',json.dumps(raw)))
            files.append(record_id)
        group = {'id':'g1','name':'dot','assistant_name':'','should_auto_respond':True,
                 'members':[{'id':'synthetic-user'}],'created_at':'2026-10-01T00:00:00Z'}
        db.execute('UPDATE group_thread_versions SET raw_json=?,name=? WHERE id=1', (json.dumps(group),'dot'))
    return {'evidence':evidence,'files':files,'share':share,'commit':commit}
