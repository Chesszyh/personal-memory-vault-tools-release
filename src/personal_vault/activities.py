"""Read-only CUH export adapter and source-preserving activity archive."""
from contextlib import closing
from datetime import datetime, date, UTC
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from zoneinfo import ZoneInfo


class ActivityError(ValueError):
    pass


FORMAT = 'pmv.cuh-export.v1'
_SCHEMA = """
CREATE TABLE sources(id INTEGER PRIMARY KEY, identity_scope TEXT NOT NULL, device_id TEXT NOT NULL,
 UNIQUE(identity_scope,device_id));
CREATE TABLE snapshots(id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
 snapshot_key TEXT NOT NULL, captured_at TEXT NOT NULL, digest TEXT NOT NULL, bundle_path TEXT NOT NULL,
 UNIQUE(source_id,snapshot_key));
CREATE TABLE documents(id TEXT PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
 local_date TEXT NOT NULL, time_zone TEXT NOT NULL, UNIQUE(source_id,local_date,time_zone));
CREATE TABLE versions(id INTEGER PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
 raw_sha256 TEXT NOT NULL, report_json TEXT NOT NULL, body TEXT NOT NULL, source_kind TEXT NOT NULL,
 references_json TEXT NOT NULL, UNIQUE(document_id,raw_sha256));
CREATE TABLE observations(snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
 document_id TEXT NOT NULL REFERENCES documents(id), version_id INTEGER NOT NULL REFERENCES versions(id),
 PRIMARY KEY(snapshot_id,document_id));
CREATE VIRTUAL TABLE activity_fts USING fts5(body, tokenize='trigram');
PRAGMA user_version=1;
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _path(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute() or '..' in Path(name).parts:
        raise ActivityError('bundle paths must be relative and stay inside the bundle')
    path = root / name
    if any(parent.is_symlink() for parent in [path, *path.parents] if parent != root.parent):
        raise ActivityError('bundle files must not use symlinks')
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ActivityError('referenced bundle file is unavailable')
    return path


def _connect(vault_root, writable=False):
    path = Path(vault_root).expanduser().resolve() / 'canonical/activities.sqlite'
    if writable:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
    else:
        db = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if writable and version == 0 and not db.execute("SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchone():
            db.executescript(_SCHEMA)
        elif version != 1:
            raise ActivityError('activity archive schema is unsupported')
        if not writable:
            db.execute('PRAGMA query_only=ON')
        return db
    except BaseException:
        db.close()
        raise


def _timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(UTC).isoformat(timespec='microseconds')


def _report(value):
    if not isinstance(value, dict) or value.get('kind') != 'daily' or value.get('preview') is not False:
        raise ActivityError('only completed daily CUH reports can be imported')
    if not isinstance(value.get('usedModel'), bool):
        raise ActivityError('report must identify whether a model was used')
    try:
        if date.fromisoformat(value['key']).isoformat() != value['key']:
            raise ValueError()
        ZoneInfo(value['timeZone'])
        stamp = datetime.fromisoformat(value['generatedAt'].replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            raise ValueError()
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise ActivityError('report date, timezone or generatedAt is invalid') from error
    if any(not isinstance(value.get(key), str) or not value[key].strip() for key in ('title', 'material', 'body')):
        raise ActivityError('report requires title, material and body')
    return value


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ActivityError('activity input is not valid UTF-8 JSON') from error


def validate_bundle(bundle):
    bundle = Path(bundle).expanduser().resolve(strict=True)
    manifest = _read_json(_path(bundle, 'manifest.json'))
    if not isinstance(manifest, dict) or manifest.get('schema') != FORMAT:
        raise ActivityError('unsupported CUH export format')
    source = manifest.get('source', {})
    if not isinstance(source, dict) or set(source) != {'identity_scope', 'device_id'}:
        raise ActivityError('source must contain identity_scope and device_id')
    for value in (source.get('identity_scope'), source.get('device_id'), manifest.get('snapshot_id'), manifest.get('captured_at')):
        if not isinstance(value, str) or not value.strip():
            raise ActivityError('source identity and snapshot metadata are required')
    try:
        stamp = datetime.fromisoformat(manifest['captured_at'].replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            raise ValueError()
    except ValueError as error:
        raise ActivityError('captured_at must include a timezone') from error
    if not isinstance(manifest.get('reports'), list) or not manifest['reports']:
        raise ActivityError('bundle contains no completed reports')
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        raise ActivityError('bundle file inventory is required')
    for name, digest in files.items():
        if name == 'manifest.json' or not isinstance(digest, str) or _file_hash(_path(bundle, name)) != digest:
            raise ActivityError('bundle file inventory does not match its contents')
    reports = []
    keys = set()
    for item in manifest.get('reports', []):
        if not isinstance(item, dict) or not isinstance(item.get('path'), str) or item['path'] not in files:
            raise ActivityError('report must be in the verified inventory')
        report = _report(_read_json(_path(bundle, item['path'])))
        key = (report['key'], report['timeZone'])
        if key in keys:
            raise ActivityError('a snapshot may contain only one report version per day and timezone')
        keys.add(key)
        refs = item.get('references')
        if not isinstance(refs, list) or not refs:
            raise ActivityError('report requires explicit evidence references')
        for ref in refs:
            if not isinstance(ref, dict) or ref.get('kind') not in ('model_summary', 'activity_observation', 'user_edit', 'unknown_summary'):
                raise ActivityError('unknown evidence formation type')
            if ref.get('artifact_type') not in ('ten_minute_summary', 'event_stream'):
                raise ActivityError('evidence requires a typed source artifact')
            if not isinstance(ref.get('source_id'), str) or not ref['source_id']:
                raise ActivityError('evidence requires a source identity')
            if ref.get('path') is not None:
                if not isinstance(ref['path'], str) or ref['path'] not in files:
                    raise ActivityError('evidence must be in the verified inventory')
            elif not isinstance(ref.get('external_ref'), str) or not ref['external_ref']:
                raise ActivityError('unbundled evidence requires an external reference')
        reports.append((report, refs))
    if not reports:
        raise ActivityError('bundle contains no completed reports')
    return manifest, reports, _digest(manifest)


def _memory_sections(text):
    result, heading, lines = [], None, []
    for line in text.split('\n'):
        if line.startswith(('### ', '## ')):
            if heading is not None:
                result.append((heading, '\n'.join(lines).strip()))
            heading = line[4:] if line.startswith('### ') else None
            lines = []
        elif heading is not None:
            lines.append(line)
    if heading is not None:
        result.append((heading, '\n'.join(lines).strip()))
    return result


def _memory_material(text):
    preferred = [content for heading, content in _memory_sections(text)
                 if heading in ('本次活动', '整体走向', '延续的工作线')]
    if preferred:
        return '\n\n'.join(preferred)
    recording = text.partition('## Recording summary')[2].partition('## Citations')[0]
    sections = [heading + '\n' + content for heading, content in _memory_sections(recording) if heading != '时序证据']
    if sections:
        return '\n\n'.join(sections)
    description = re.search(r'^description: (.+)$', text, re.M)
    return description[1] if description else None


def export_cuh(*, cuh_root, destination, identity_scope, device_id, snapshot_id, days=None, include_events=False):
    root = Path(cuh_root).expanduser().resolve(strict=True)
    destination = Path(destination).expanduser().resolve()
    if destination.exists():
        raise ActivityError('export destination already exists')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='cuh-export-', dir=destination.parent)).resolve()
    manifest = dict(schema=FORMAT, source=dict(identity_scope=identity_scope, device_id=device_id),
                    snapshot_id=snapshot_id, captured_at=datetime.now(UTC).isoformat(), files={}, reports=[])
    def include(path, name):
        source = _path(root, str(path.relative_to(root)))
        target = temporary / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        manifest['files'][name] = _file_hash(target)
    try:
        for path in sorted((root / 'reports/daily').glob('*.json')):
            value = _read_json(_path(root, str(path.relative_to(root))))
            if not isinstance(value, dict):
                raise ActivityError('CUH daily report must be a JSON object')
            if days and value.get('key') not in days:
                continue
            if value.get('preview'):
                continue
            report = _report(value)
            report_path = 'reports/' + path.name
            include(path, report_path)
            refs = []
            for name in dict.fromkeys(re.findall(r'^来源：(.+)$', report['material'], re.M)):
                source = _path(root, 'memories/' + name)
                text = source.read_text()
                material = _memory_material(text)
                if not material or material not in report['material']:
                    raise ActivityError('daily material does not match the source memory revision; regenerate the report before exporting')
                include(source, 'memories/' + name)
                generation = re.search(r'^generation: (.+)$', text.partition('\n---')[0], re.M)
                formation = {'model': 'model_summary', 'factual': 'activity_observation'}.get(generation[1] if generation else '', 'unknown_summary')
                refs.append(dict(kind=formation, artifact_type='ten_minute_summary', source_id=name, path='memories/' + name))
                citations = text.partition('## Citations')[2]
                for reference in re.findall(r'^- (.+events\.jsonl(?:\.gz)?)$', citations, re.M):
                    events = Path(reference).expanduser()
                    if not events.is_absolute():
                        events = root / events
                    if include_events and events.resolve().is_relative_to(root):
                        relative = str(events.resolve().relative_to(root))
                        include(events.resolve(), relative)
                        refs.append(dict(kind='activity_observation', artifact_type='event_stream', source_id=relative, path=relative))
                    else:
                        refs.append(dict(kind='activity_observation', artifact_type='event_stream', source_id=reference, external_ref=reference))
            if not refs:
                raise ActivityError('daily report contains no traceable source memories')
            manifest['reports'].append(dict(path=report_path, references=refs))
        (temporary / 'manifest.json').write_text(_json(manifest))
        validate_bundle(temporary)
        temporary.rename(destination)
        return dict(path=str(destination), reports=len(manifest['reports']))
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def _version_digest(manifest, report, refs):
    return _digest(dict(report=report, references=refs, evidence_files={
        ref['path']: manifest['files'][ref['path']] for ref in refs if ref.get('path')}))


def import_cuh(*, bundle, vault_root):
    bundle = Path(bundle).expanduser().resolve(strict=True)
    manifest, reports, digest = validate_bundle(bundle)
    vault = Path(vault_root).expanduser().resolve()
    source = manifest['source']
    archive_path = vault / 'canonical/activities.sqlite'
    if archive_path.exists():
        with closing(_connect(vault)) as existing:
            prior = existing.execute('''SELECT s.digest FROM snapshots s JOIN sources so ON so.id=s.source_id
                 WHERE so.identity_scope=? AND so.device_id=? AND s.snapshot_key=?''',
                 (source['identity_scope'], source['device_id'], manifest['snapshot_id'])).fetchone()
            if prior and prior['digest'] != digest:
                raise ActivityError('snapshot identity already contains different evidence; use a new snapshot_id')
    target = vault / 'evidence/cuh' / digest
    target.parent.mkdir(parents=True, exist_ok=True)
    # Publish an independent copy so later edits to the export do not rewrite evidence.
    if not target.exists():
        temporary = Path(tempfile.mkdtemp(prefix='cuh-import-', dir=target.parent)).resolve()
        try:
            for name in ['manifest.json', *manifest['files']]:
                output = temporary / name
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(_path(bundle, name), output)
            if validate_bundle(temporary)[2] != digest:
                raise ActivityError('bundle changed during import')
            temporary.rename(target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    else:
        validate_bundle(target)
    from .database import connect_database
    if not (vault / 'canonical/archive.sqlite').exists():
        connect_database(vault / 'canonical/archive.sqlite').close()
    with closing(_connect(vault, writable=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT OR IGNORE INTO sources(identity_scope,device_id) VALUES (?,?)', (source['identity_scope'], source['device_id']))
        source_id = db.execute('SELECT id FROM sources WHERE identity_scope=? AND device_id=?', (source['identity_scope'], source['device_id'])).fetchone()[0]
        prior = db.execute('SELECT id,digest FROM snapshots WHERE source_id=? AND snapshot_key=?', (source_id, manifest['snapshot_id'])).fetchone()
        if prior:
            if prior['digest'] != digest:
                raise ActivityError('snapshot identity already contains different evidence; use a new snapshot_id')
            _verify_snapshot(db, vault, prior['id'])
            return dict(status='no_op', snapshot_id=prior['id'], reports=len(reports))
        snapshot_id = db.execute('INSERT INTO snapshots(source_id,snapshot_key,captured_at,digest,bundle_path) VALUES(?,?,?,?,?)',
                                 (source_id, manifest['snapshot_id'], _timestamp(manifest['captured_at']), digest, str(target.relative_to(vault)))).lastrowid
        for report, refs in reports:
            document_id = 'cuh_' + _digest([source, report['key'], report['timeZone']])[:32]
            db.execute('INSERT OR IGNORE INTO documents VALUES(?,?,?,?)', (document_id, source_id, report['key'], report['timeZone']))
            raw_sha = _version_digest(manifest, report, refs)
            kind = 'model_summary' if report['usedModel'] else 'activity_observation'
            cursor = db.execute('INSERT OR IGNORE INTO versions(document_id,raw_sha256,report_json,body,source_kind,references_json) VALUES(?,?,?,?,?,?)',
                                (document_id, raw_sha, _json(report), report['body'], kind, _json(refs)))
            version_id = db.execute('SELECT id FROM versions WHERE document_id=? AND raw_sha256=?', (document_id, raw_sha)).fetchone()[0]
            if cursor.rowcount:
                db.execute('INSERT INTO activity_fts(rowid,body) VALUES(?,?)', (version_id, report['body']))
            db.execute('INSERT INTO observations VALUES(?,?,?)', (snapshot_id, document_id, version_id))
        return dict(status='imported', snapshot_id=snapshot_id, reports=len(reports))


def _offline_complete(refs):
    return any(ref['artifact_type'] == 'event_stream' for ref in refs) and all(ref.get('path') for ref in refs)


def list_activities(*, vault_root, query='', limit=50, document_id=None, version_id=None):
    if not 1 <= limit <= 200 or not isinstance(query, str) or len(query) > 512:
        raise ActivityError('invalid activity query or limit')
    path = Path(vault_root).expanduser().resolve() / 'canonical/activities.sqlite'
    if not path.exists():
        return dict(items=[])
    sql = '''WITH ranked AS (SELECT o.*, row_number() OVER(PARTITION BY o.document_id ORDER BY s.captured_at DESC,s.id DESC) AS rank,
             s.snapshot_key,s.bundle_path FROM observations o JOIN snapshots s ON s.id=o.snapshot_id)
             SELECT d.*,v.id AS version_id,v.raw_sha256,v.report_json,v.source_kind,v.references_json,r.snapshot_id,r.snapshot_key,r.bundle_path
             FROM ranked r JOIN documents d ON d.id=r.document_id JOIN versions v ON v.id=r.version_id WHERE 1=1'''
    params = []
    if version_id is None:
        sql += ' AND r.rank=1'
    else:
        sql += ' AND v.id=?'
        params.append(version_id)
    if document_id:
        sql += ' AND d.id=?'
        params.append(document_id)
    if query:
        if len(query) >= 3:
            sql += ' AND v.id IN (SELECT rowid FROM activity_fts WHERE activity_fts MATCH ?)'
            params.append('"' + query.replace('"', '""') + '"')
        else:
            sql += " AND v.body LIKE ? ESCAPE '\\'"
            params.append('%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
    sql += ' ORDER BY d.local_date DESC,r.snapshot_id DESC LIMIT ?'
    params.append(limit)
    with closing(_connect(vault_root)) as db:
        rows = db.execute(sql, params).fetchall()
    items = []
    seen = set()
    for row in rows:
        if row['version_id'] in seen:
            continue
        seen.add(row['version_id'])
        item = dict(row)
        item['report'] = json.loads(item.pop('report_json'))
        item['evidence'] = json.loads(item.pop('references_json'))
        item['offline_complete'] = _offline_complete(item['evidence'])
        item['reader_url'] = '/activities?document=' + item['id'] + '&version=' + str(item['version_id'])
        items.append(item)
    return dict(items=items)


def activity_evidence(*, vault_root, document_id, version_id, reference_index):
    items = list_activities(vault_root=vault_root, document_id=document_id, version_id=version_id)['items']
    if not items or not 0 <= reference_index < len(items[0]['evidence']):
        raise ActivityError('activity evidence was not found')
    item = items[0]
    ref = dict(item['evidence'][reference_index])
    ref['available'] = False
    if ref.get('path'):
        bundle = Path(vault_root).expanduser().resolve() / item['bundle_path']
        if ref['artifact_type'] == 'event_stream':
            ref['available'] = True
            ref['note'] = '原始事件保留在快照包中；不在网页加载完整事件流。'
        else:
            ref['content'] = _path(bundle, ref['path']).read_text()
            ref['available'] = True
    return ref


def scan_activity_candidates(*, vault_root, snapshot_id):
    from .memory_store import _connect_memory, _normalize
    from .memory_lifecycle import record
    with closing(_connect(vault_root)) as source:
        rows = source.execute('''SELECT d.id AS activity_id,d.local_date,v.*,s.snapshot_key FROM observations o
             JOIN snapshots s ON s.id=o.snapshot_id JOIN documents d ON d.id=o.document_id JOIN versions v ON v.id=o.version_id
             WHERE o.snapshot_id=?''', (snapshot_id,)).fetchall()
    if not rows:
        raise ActivityError('activity snapshot was not found')
    inserted = 0
    with closing(_connect_memory(Path(vault_root).expanduser().resolve() / 'memory/memory.sqlite')) as memory, memory:
        for row in rows:
            report = json.loads(row['report_json'])
            # Activity observations propose dated activity plans, never inferred preferences or identities.
            candidate_id = 'memc_' + _digest(['cuh-daily-v1', row['document_id'], row['raw_sha256']])[:32]
            stamp = datetime.now(UTC).isoformat()
            statement = _normalize(report['body'])[:4000]
            cursor = memory.execute('''INSERT OR IGNORE INTO candidates(candidate_id,extractor_version,kind,statement,normalized_statement,
                status,confidence,sensitivity,source_snapshot_id,source_snapshot_key,source_conversation_identity_key,
                source_message_identity_key,source_message_raw_sha256,message_create_time,first_seen_at,last_seen_at)
                VALUES(?, 'cuh-daily-v1','plan',?,?,'pending',0.4,'private',?,?,?,?,?,NULL,?,?)''',
                (candidate_id, statement, statement.casefold(), -snapshot_id, row['snapshot_key'], row['document_id'],
                 f"activity/{row['document_id']}/{row['raw_sha256']}", row['raw_sha256'], stamp, stamp))
            if cursor.rowcount:
                inserted += 1
                memory.execute('INSERT INTO candidate_evidence VALUES(?,?,?,?)', (candidate_id, row['source_kind'], row['document_id'],
                    _json(dict(document_id=row['document_id'], version_id=row['id'], references=json.loads(row['references_json'])))))
                record(memory, [candidate_id], 'extract_activity', actor='system')
    return dict(inserted_candidates=inserted, snapshot_id=snapshot_id)


def _verify_snapshot(db, vault_root, snapshot_id):
    snapshot = db.execute('SELECT s.*,so.identity_scope,so.device_id FROM snapshots s JOIN sources so ON so.id=s.source_id WHERE s.id=?', (snapshot_id,)).fetchone()
    if snapshot is None:
        raise ActivityError('activity snapshot was not found')
    manifest, reports, digest = validate_bundle(Path(vault_root).expanduser().resolve() / snapshot['bundle_path'])
    if (digest != snapshot['digest'] or manifest['snapshot_id'] != snapshot['snapshot_key'] or _timestamp(manifest['captured_at']) != snapshot['captured_at'] or
            manifest['source'] != dict(identity_scope=snapshot['identity_scope'], device_id=snapshot['device_id'])):
        raise ActivityError('stored activity snapshot provenance does not match evidence')
    rows = db.execute('SELECT d.id AS activity_id,d.source_id,d.local_date,d.time_zone,v.* FROM observations o JOIN documents d ON d.id=o.document_id JOIN versions v ON v.id=o.version_id WHERE o.snapshot_id=?', (snapshot_id,)).fetchall()
    if len(rows) != len(reports):
        raise ActivityError('activity observation count does not match evidence')
    for report, refs in reports:
        expected = _version_digest(manifest, report, refs)
        expected_id = 'cuh_' + _digest([manifest['source'], report['key'], report['timeZone']])[:32]
        matches = [row for row in rows if row['activity_id'] == expected_id and row['source_id'] == snapshot['source_id'] and row['raw_sha256'] == expected and row['local_date'] == report['key'] and row['time_zone'] == report['timeZone']]
        if len(matches) != 1 or matches[0]['source_kind'] != ('model_summary' if report['usedModel'] else 'activity_observation') or matches[0]['body'] != report['body'] or json.loads(matches[0]['report_json']) != report or json.loads(matches[0]['references_json']) != refs:
            raise ActivityError('activity projection does not match source evidence')
        indexed = db.execute('SELECT body FROM activity_fts WHERE rowid=?', (matches[0]['id'],)).fetchall()
        if len(indexed) != 1 or indexed[0][0] != report['body']:
            raise ActivityError('activity search index does not match stored versions')
    return len(reports)


def verify_activities(*, vault_root):
    with closing(_connect(vault_root)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ActivityError('activity database integrity check failed')
        if db.execute('''SELECT 1 FROM versions v LEFT JOIN activity_fts f ON f.rowid=v.id
                          WHERE f.rowid IS NULL OR f.body<>v.body UNION ALL
                          SELECT 1 FROM activity_fts f LEFT JOIN versions v ON v.id=f.rowid WHERE v.id IS NULL''').fetchone():
            raise ActivityError('activity search index does not match stored versions')
        count = sum(_verify_snapshot(db, vault_root, row[0]) for row in db.execute('SELECT id FROM snapshots'))
        references = [json.loads(row[0]) for row in db.execute('SELECT references_json FROM versions')]
        offline_complete = all(_offline_complete(refs) for refs in references)
        return dict(ok=True, report_observations=count, offline_complete=offline_complete)
