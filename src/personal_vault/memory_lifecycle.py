"""Dated applicability and audited changes to reviewed memories."""
from contextlib import closing
from datetime import date, datetime, UTC
import json
from pathlib import Path


class LifecycleError(ValueError):
    pass


SCHEMA = """
CREATE TABLE candidate_lifecycles (
 candidate_id TEXT PRIMARY KEY REFERENCES candidates(candidate_id), state_json TEXT NOT NULL);
CREATE TABLE memory_events (
 id INTEGER PRIMARY KEY, action TEXT NOT NULL, actor TEXT NOT NULL, occurred_at TEXT NOT NULL,
 before_json TEXT NOT NULL, after_json TEXT NOT NULL, undo_of INTEGER UNIQUE REFERENCES memory_events(id));
"""


def now():
    return datetime.now(UTC).isoformat().replace('+00:00', 'Z')


def initial_state():
    return dict(scope_type='unknown', scope_key=None, valid_from=None, valid_until=None,
                applicability='unknown', replacement=None, conflicts={})


def _open(vault_root):
    from .memory_store import _connect_memory
    return _connect_memory(Path(vault_root).expanduser().resolve(strict=True) / 'memory/memory.sqlite')


def _day(value):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except ValueError as error:
        raise LifecycleError('date must use YYYY-MM-DD') from error
    return value


def capture(db, ids):
    result = {}
    for candidate_id in ids:
        row = db.execute('SELECT * FROM candidates WHERE candidate_id=?', (candidate_id,)).fetchone()
        if row is None:
            raise LifecycleError('memory candidate was not found')
        state = db.execute('SELECT state_json FROM candidate_lifecycles WHERE candidate_id=?', (candidate_id,)).fetchone()
        result[candidate_id] = dict(candidate=dict(row), lifecycle=json.loads(state[0]) if state else initial_state())
    return result


def record(db, ids, action, before=None, actor='user', undo_of=None):
    after = capture(db, ids)
    for key, item in after.items():
        db.execute('INSERT OR REPLACE INTO candidate_lifecycles VALUES (?,?)',
                   (key, json.dumps(item['lifecycle'], ensure_ascii=False)))
    return db.execute('INSERT INTO memory_events(action,actor,occurred_at,before_json,after_json,undo_of) VALUES(?,?,?,?,?,?)',
                      (action, actor, now(), json.dumps(before or {}, ensure_ascii=False),
                       json.dumps(after, ensure_ascii=False), undo_of)).lastrowid


def _store(db, candidate_id, state):
    db.execute('INSERT OR REPLACE INTO candidate_lifecycles VALUES (?,?)', (candidate_id, json.dumps(state, ensure_ascii=False)))


def _validate_scope(scope_type, scope_key):
    if scope_type not in ('unknown', 'global', 'project', 'relationship', 'device', 'conversation'):
        raise LifecycleError('unknown memory scope type')
    if scope_type in ('global', 'unknown'):
        if scope_key not in (None, ''):
            raise LifecycleError('global and unknown scopes do not take a key')
    elif not isinstance(scope_key, str) or not scope_key.strip():
        raise LifecycleError('a scoped memory requires a scope key')


def update_lifecycle(*, vault_root, candidate_id, scope_type='unknown', scope_key=None,
                     valid_from=None, valid_until=None, applicability='unknown', actor='user'):
    _validate_scope(scope_type, scope_key)
    if applicability not in ('unknown', 'active', 'ended'):
        raise LifecycleError('unknown applicability')
    for value in (valid_from, valid_until):
        if value is not None:
            _day(value)
    if valid_from and valid_until and valid_from >= valid_until:
        raise LifecycleError('valid_until must follow valid_from (exclusive end)')
    if applicability == 'active' and valid_from is None:
        raise LifecycleError('an applicable memory requires a known start date')
    if applicability == 'ended' and valid_until is None:
        raise LifecycleError('an ended memory requires an end date')
    with closing(_open(vault_root)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        before = capture(db, [candidate_id])
        state = dict(before[candidate_id]['lifecycle'])
        state.update(scope_type=scope_type, scope_key=scope_key or None, valid_from=valid_from,
                     valid_until=valid_until, applicability=applicability)
        _store(db, candidate_id, state)
        event_id = record(db, [candidate_id], 'lifecycle', before, actor)
        return dict(event_id=event_id, **capture(db, [candidate_id])[candidate_id])


def relate_memories(*, vault_root, candidate_id, other_id, relation, effective_from=None, actor='user'):
    if candidate_id == other_id:
        raise LifecycleError('a memory cannot relate to itself')
    if relation not in ('supersedes', 'conflict', 'resolve_conflict'):
        raise LifecycleError('unknown memory relation')
    if relation == 'supersedes':
        _day(effective_from)
    with closing(_open(vault_root)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        before = capture(db, [candidate_id, other_id])
        old, new = (json.loads(json.dumps(before[key]['lifecycle'])) for key in (candidate_id, other_id))
        if relation == 'supersedes':
            requested_replacement = dict(candidate_id=other_id, effective_from=effective_from)
            if old['replacement'] is not None and old['replacement'] != requested_replacement:
                raise LifecycleError('memory already has a replacement; undo that relation before changing it')
            if any(item['candidate']['status'] != 'confirmed' for item in before.values()):
                raise LifecycleError('both memories must be confirmed before replacement')
            if old['scope_type'] == 'unknown' or (old['scope_type'], old['scope_key']) != (new['scope_type'], new['scope_key']):
                raise LifecycleError('replacement requires the same known scope')
            if new['valid_from'] is None or new['valid_from'] > effective_from or (new['valid_until'] and new['valid_until'] <= effective_from):
                raise LifecycleError('replacement must be applicable on its effective date')
            if new['applicability'] == 'unknown':
                raise LifecycleError('replacement applicability is unknown')
            cursor = other_id
            seen = {candidate_id}
            while cursor:
                if cursor in seen:
                    raise LifecycleError('replacement would create a cycle')
                seen.add(cursor)
                replacement = capture(db, [cursor])[cursor]['lifecycle']['replacement']
                cursor = replacement['candidate_id'] if replacement else None
            old['replacement'] = requested_replacement
        else:
            active = relation == 'conflict'
            if not active and not old['conflicts'].get(other_id):
                raise LifecycleError('these memories have no unresolved conflict')
            old['conflicts'][other_id] = active
            new['conflicts'][candidate_id] = active
        _store(db, candidate_id, old)
        _store(db, other_id, new)
        event_id = record(db, [candidate_id, other_id], relation, before, actor)
        return dict(event_id=event_id)


def undo_lifecycle(*, vault_root, event_id, actor='user'):
    with closing(_open(vault_root)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        event = db.execute('SELECT * FROM memory_events WHERE id=?', (event_id,)).fetchone()
        if event is None or event['action'] not in ('lifecycle', 'supersedes', 'conflict', 'resolve_conflict'):
            raise LifecycleError('only lifecycle and relation events can be undone')
        before, after = json.loads(event['before_json']), json.loads(event['after_json'])
        current = capture(db, after)
        if current != after or db.execute('SELECT 1 FROM memory_events WHERE undo_of=?', (event_id,)).fetchone():
            raise LifecycleError('event has been undone or affected memories changed; review their latest state')
        for key, item in before.items():
            _store(db, key, item['lifecycle'])
        return dict(event_id=record(db, before, 'undo', current, actor, event_id))


def memory_history(*, vault_root, candidate_id=None):
    with closing(_open(vault_root)) as db:
        rows = db.execute('SELECT * FROM memory_events ORDER BY id DESC').fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item['before'] = json.loads(item.pop('before_json'))
        item['after'] = json.loads(item.pop('after_json'))
        if candidate_id is None or candidate_id in item['after']:
            result.append(item)
    return dict(items=result)


def current_profile(*, vault_root, as_of=None, scope_type='global', scope_key=None, known_at=None):
    as_of = _day(as_of or date.today().isoformat())
    _validate_scope(scope_type, scope_key)
    if known_at is not None:
        try:
            instant = datetime.fromisoformat(known_at.replace('Z', '+00:00'))
            if instant.tzinfo is None:
                raise ValueError()
            known_at = instant.astimezone(UTC).isoformat().replace('+00:00', 'Z')
        except (ValueError, AttributeError) as error:
            raise LifecycleError('known_at must be a timestamp with timezone') from error
    with closing(_open(vault_root)) as db:
        if known_at is None:
            states = capture(db, [row[0] for row in db.execute('SELECT candidate_id FROM candidates')])
        else:
            states = {}
            for event in db.execute('SELECT after_json FROM memory_events WHERE occurred_at<=? ORDER BY id', (known_at,)):
                states.update(json.loads(event[0]))
        evidence = {row['candidate_id']: dict(source_kind=row['source_kind'], references=json.loads(row['references_json'])) for row in db.execute('SELECT * FROM candidate_evidence')}
    from .annotations import AnnotationStore
    feedback = AnnotationStore(Path(vault_root).expanduser().resolve()).current()
    states = {key: item for key, item in states.items()
              if feedback.get(item['candidate']['source_message_identity_key'], {}).get('action') != 'excluded'}

    def superseded(state):
        replacement = state['replacement']
        return bool(replacement and as_of >= replacement['effective_from']
                    and replacement['candidate_id'] in states
                    and states[replacement['candidate_id']]['candidate']['status'] == 'confirmed')

    def visible_in_view(state):
        return (
            (state['scope_type'] in ('unknown', 'global')
             or (state['scope_type'], state['scope_key']) == (scope_type, scope_key))
            and (not state['valid_from'] or state['valid_from'] <= as_of)
            and (not state['valid_until'] or as_of < state['valid_until'])
        )

    included, review = [], []
    for candidate_id, item in states.items():
        candidate, state = item['candidate'], item['lifecycle']
        if candidate['status'] != 'confirmed':
            continue
        if not visible_in_view(state):
            continue
        reasons = []
        correction = feedback.get(candidate['source_message_identity_key'])
        if correction and correction['action'] != 'restored':
            reasons.append('source_feedback')
        if state['scope_type'] == 'unknown':
            reasons.append('unknown_scope')
        if state['applicability'] == 'unknown' or state['valid_from'] is None:
            reasons.append('unknown_validity')
        replacement = state['replacement']
        if replacement and as_of >= replacement['effective_from']:
            target = states.get(replacement['candidate_id'])
            if target and target['candidate']['status'] == 'confirmed':
                continue
            reasons.append('replacement_requires_review')
        if any(active and other in states and states[other]['candidate']['status'] == 'confirmed'
               and not superseded(states[other]['lifecycle'])
               and visible_in_view(states[other]['lifecycle'])
               for other, active in state['conflicts'].items()):
            reasons.append('unresolved_conflict')
        result = dict(candidate, statement=candidate['reviewed_statement'] or candidate['statement'],
                      lifecycle=state, evidence=evidence.get(candidate_id, {}).get('references', []),
                      source_kind=evidence.get(candidate_id, {}).get('source_kind', 'direct_statement'))
        if reasons:
            review.append(dict(result, review_reasons=reasons))
        else:
            included.append(result)
    return dict(as_of=as_of, scope_type=scope_type, scope_key=scope_key, known_at=known_at,
                items=included, needs_review=review, review_count=len(review), interpretation='current_applicable_memories')
