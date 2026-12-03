from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from personal_vault.memory_store import _connect_memory, decide_memory_candidate, edit_memory_candidate, scan_memory_candidates
from personal_vault.memory_lifecycle import (LifecycleError, current_profile, update_lifecycle, relate_memories,
                                            memory_history, undo_lifecycle)
from tests import test_memory_store


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        test_memory_store.MemoryStoreTests.setUp(self)
        result = scan_memory_candidates(vault_root=self.vault, snapshot_id=2)
        with closing(_connect_memory(result.memory_database_path)) as db, db:
            original = dict(db.execute('SELECT * FROM candidates LIMIT 1').fetchone())
            self.ids = [original['candidate_id']]
            for index in (1, 2):
                row = dict(original, candidate_id=f'memc_{index:032x}', statement=f'合成计划{index}')
                db.execute('INSERT INTO candidates(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
                self.ids.append(row['candidate_id'])
        for key in self.ids:
            decide_memory_candidate(vault_root=self.vault, candidate_id=key, status='confirmed')

    def tearDown(self):
        self.temporary.cleanup()

    def apply(self, key, **fields):
        return update_lifecycle(vault_root=self.vault, candidate_id=key, scope_type='project', scope_key='A',
                                valid_from='2026-09-01', applicability='active', **fields)

    def view(self, day='2026-10-01', key='A', **fields):
        return current_profile(vault_root=self.vault, as_of=day, scope_type='project', scope_key=key, **fields)

    def test_unknowns_do_not_become_current_and_scope_does_not_leak(self):
        self.assertEqual(len(self.view()['items']), 0)
        self.assertEqual(self.view()['review_count'], 3)
        self.apply(self.ids[0])
        self.assertEqual([item['candidate_id'] for item in self.view()['items']], self.ids[:1])
        self.assertEqual(self.view(key='B')['items'], [])
        update_lifecycle(vault_root=self.vault, candidate_id=self.ids[1], scope_type='global',
                         valid_from='2026-09-01', applicability='active')
        self.assertEqual(len(self.view(key='B')['items']), 1)

    def test_replacement_keeps_history_and_rejects_cycles(self):
        old, new = self.ids[:2]
        self.apply(old)
        update_lifecycle(vault_root=self.vault, candidate_id=new, scope_type='project', scope_key='A',
                         valid_from='2026-10-01', applicability='active')
        relate_memories(vault_root=self.vault, candidate_id=old, other_id=new,
                        relation='supersedes', effective_from='2026-10-01')
        self.assertEqual([item['candidate_id'] for item in self.view('2026-09-30')['items']], [old])
        self.assertEqual([item['candidate_id'] for item in self.view()['items']], [new])
        with self.assertRaisesRegex(LifecycleError, 'cycle'):
            relate_memories(vault_root=self.vault, candidate_id=new, other_id=old,
                            relation='supersedes', effective_from='2026-10-02')
        self.assertTrue(memory_history(vault_root=self.vault, candidate_id=old)['items'])

    def test_conflict_only_blocks_both_memories_where_they_overlap(self):
        global_id, project_id = self.ids[:2]
        update_lifecycle(
            vault_root=self.vault, candidate_id=global_id, scope_type='global',
            valid_from='2026-09-01', applicability='active',
        )
        update_lifecycle(
            vault_root=self.vault, candidate_id=project_id, scope_type='project', scope_key='A',
            valid_from='2026-09-15', valid_until='2026-10-02', applicability='active',
        )
        relate_memories(
            vault_root=self.vault, candidate_id=global_id, other_id=project_id, relation='conflict',
        )
        profile = self.view()
        self.assertEqual(profile['items'], [])
        self.assertEqual(
            {item['candidate_id'] for item in profile['needs_review']
             if 'unresolved_conflict' in item['review_reasons']},
            {global_id, project_id},
        )
        global_profile = current_profile(vault_root=self.vault, as_of='2026-10-01')
        for view in (self.view('2026-09-14'), self.view('2026-10-02'), self.view(key='B'), global_profile):
            self.assertEqual([item['candidate_id'] for item in view['items']], [global_id])

    def test_replacement_cannot_be_rewritten_and_can_continue_as_a_chain(self):
        old, first, second = self.ids
        self.apply(old)
        for candidate, start in ((first, '2026-09-20'), (second, '2026-10-20')):
            update_lifecycle(
                vault_root=self.vault, candidate_id=candidate, scope_type='project', scope_key='A',
                valid_from=start, applicability='active',
            )
        relate_memories(
            vault_root=self.vault, candidate_id=old, other_id=first,
            relation='supersedes', effective_from='2026-09-20',
        )
        history = memory_history(vault_root=self.vault)
        for target, effective in ((first, '2026-10-20'), (second, '2026-10-20')):
            with self.assertRaisesRegex(LifecycleError, 'already has a replacement'):
                relate_memories(
                    vault_root=self.vault, candidate_id=old, other_id=target,
                    relation='supersedes', effective_from=effective,
                )
        self.assertEqual(memory_history(vault_root=self.vault), history)
        relate_memories(
            vault_root=self.vault, candidate_id=first, other_id=second,
            relation='supersedes', effective_from='2026-10-20',
        )
        self.assertEqual([item['candidate_id'] for item in self.view()['items']], [first])
        self.assertEqual([item['candidate_id'] for item in self.view('2026-10-20')['items']], [second])

    def test_completed_plan_conflict_resolution_and_undo(self):
        old, new = self.ids[:2]
        event = self.apply(old, valid_until='2026-10-02')
        self.apply(new)
        conflict = relate_memories(vault_root=self.vault, candidate_id=old, other_id=new, relation='conflict')
        self.assertEqual(self.view()['items'], [])
        self.assertEqual(self.view()['review_count'], 3)
        undo_lifecycle(vault_root=self.vault, event_id=conflict['event_id'])
        self.assertEqual(len(self.view()['items']), 2)
        self.assertEqual([item['candidate_id'] for item in self.view('2026-10-02')['items']], [new])
        with self.assertRaises(LifecycleError):
            undo_lifecycle(vault_root=self.vault, event_id=conflict['event_id'])
        edit_memory_candidate(vault_root=self.vault, candidate_id=old, statement='变更后的陈述')
        with self.assertRaises(LifecycleError):
            undo_lifecycle(vault_root=self.vault, event_id=event['event_id'])

    def test_historical_knowledge_reconstructs_edits_and_decisions(self):
        key = self.ids[0]
        with patch('personal_vault.memory_lifecycle.now', return_value='2026-09-01T00:00:00Z'):
            self.apply(key)
        with patch('personal_vault.memory_lifecycle.now', return_value='2026-10-01T00:00:00Z'):
            edit_memory_candidate(vault_root=self.vault, candidate_id=key, statement='后来的表述')
        earlier = self.view(known_at='2026-09-15T00:00:00Z')['items'][0]
        later = self.view(known_at='2026-10-15T00:00:00Z')['items'][0]
        self.assertNotEqual(earlier['statement'], later['statement'])
        self.assertEqual(later['statement'], '后来的表述')

    def test_upgrade_preserves_v2_data_and_backup_is_readable(self):
        path = self.vault / 'memory/memory.sqlite'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DROP TABLE candidate_evidence')
            db.execute('DROP TABLE memory_events')
            db.execute('DROP TABLE candidate_lifecycles')
            db.execute('PRAGMA user_version=2')
        with closing(_connect_memory(path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 3)
        backups = list(path.parent.glob('*.backup'))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 3)
        self.assertEqual(self.view()['items'], [])

    def test_invalid_ranges_and_rejected_replacement_are_atomic(self):
        with self.assertRaises((LifecycleError, ValueError)):
            self.apply(self.ids[0], valid_until='2026-08-01')
        self.apply(self.ids[0]); self.apply(self.ids[1])
        decide_memory_candidate(vault_root=self.vault, candidate_id=self.ids[1], status='rejected')
        with self.assertRaisesRegex(LifecycleError, 'confirmed'):
            relate_memories(vault_root=self.vault, candidate_id=self.ids[0], other_id=self.ids[1], relation='supersedes', effective_from='2026-10-01')
        self.assertEqual(len(self.view()['items']), 1)

    def downgrade(self, version):
        path = self.vault / 'memory/memory.sqlite'
        with closing(sqlite3.connect(path)) as db, db:
            for table in ('candidate_evidence', 'memory_events', 'candidate_lifecycles'):
                db.execute('DROP TABLE ' + table)
            if version == 1:
                db.execute('DROP TABLE candidate_edits')
                db.execute('ALTER TABLE candidates DROP COLUMN reviewed_statement')
                db.execute('ALTER TABLE candidates DROP COLUMN reviewed_at')
            db.execute(f'PRAGMA user_version={version}')
        return path

    def test_v1_upgrade_retains_candidates_and_decisions(self):
        path = self.downgrade(1)
        with closing(_connect_memory(path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 3)
            self.assertEqual(db.execute('SELECT count(*) FROM decisions').fetchone()[0], 3)
            self.assertIsNone(db.execute('SELECT reviewed_statement FROM candidates LIMIT 1').fetchone()[0])

    def test_failed_upgrade_rolls_back_schema_and_can_retry(self):
        path = self.downgrade(2)
        with patch('personal_vault.memory_store.record', side_effect=RuntimeError('synthetic migration failure')):
            with self.assertRaises(RuntimeError):
                _connect_memory(path)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='memory_events'").fetchone())
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 3)
        with closing(_connect_memory(path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)

    def test_resolving_conflict_does_not_invent_a_replacement(self):
        for key in self.ids[:2]:
            self.apply(key)
        history = memory_history(vault_root=self.vault)
        with self.assertRaisesRegex(LifecycleError, 'no unresolved conflict'):
            relate_memories(vault_root=self.vault, candidate_id=self.ids[0], other_id=self.ids[1], relation='resolve_conflict')
        self.assertEqual(memory_history(vault_root=self.vault), history)
        relate_memories(vault_root=self.vault, candidate_id=self.ids[0], other_id=self.ids[1], relation='conflict')
        relate_memories(vault_root=self.vault, candidate_id=self.ids[0], other_id=self.ids[1], relation='resolve_conflict')
        self.assertEqual(len(self.view()['items']), 2)
        self.assertTrue(all(item['lifecycle']['replacement'] is None for item in self.view()['items']))

    def test_replaced_conflicting_memory_no_longer_blocks_other_current_memory(self):
        a, b, c = self.ids
        for key in self.ids:
            self.apply(key)
        relate_memories(vault_root=self.vault, candidate_id=a, other_id=b, relation='conflict')
        relate_memories(vault_root=self.vault, candidate_id=b, other_id=c, relation='supersedes', effective_from='2026-10-01')
        self.assertEqual({item['candidate_id'] for item in self.view()['items']}, {a, c})

    def test_excluded_source_is_not_exposed_in_profile_or_review_items(self):
        from personal_vault.annotations import AnnotationStore
        self.apply(self.ids[0])
        with closing(_connect_memory(self.vault / 'memory/memory.sqlite')) as db:
            source_id = db.execute('SELECT source_message_identity_key FROM candidates LIMIT 1').fetchone()[0]
        AnnotationStore(self.vault).feedback(source_id, 'excluded')
        view = self.view()
        self.assertEqual(view['items'], [])
        self.assertEqual(view['needs_review'], [])
