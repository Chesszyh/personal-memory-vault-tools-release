import tempfile
import sqlite3
import json
from datetime import datetime
from contextlib import closing
import unittest
from pathlib import Path

from personal_vault.reader import ReaderRepository
from tests.test_reader import ReaderFixture


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "vault"
        fixture = ReaderFixture(self.root)
        self.reader = ReaderRepository(fixture.database_path, self.root)

    def test_latest_versions_absent_conversations_and_pagination(self):
        data = self.reader.library()
        self.assertEqual(data["pagination"]["total"], 3)
        by_id = {item["native_id"]: item for item in data["items"]}
        self.assertEqual(by_id["c1"]["snapshot_id"], 2)
        self.assertEqual(by_id["c3"]["snapshot_id"], 1)
        latest = self.reader.library(provider="openai", latest_only=True)
        self.assertEqual({item["native_id"] for item in latest["items"]}, {"c1", "c2"})
        old = self.reader.library(provider="openai", latest_only=True, snapshot_id=1)
        self.assertIn("c3", {item["native_id"] for item in old["items"]})
        page = self.reader.library(limit=1)
        following = self.reader.library(limit=1, offset=page["pagination"]["next_offset"])
        self.assertNotEqual(page["items"][0]["identity_key"], following["items"][0]["identity_key"])

    def test_search_matches_title_or_body_once_per_conversation(self):
        self.assertEqual(len(self.reader.library(query="alpha")["items"]), 1)
        self.assertEqual(len(self.reader.library(query="中文")["items"]), 1)
        self.assertEqual(len(self.reader.library(query="%")["items"]), 1)
        self.assertEqual(self.reader.library(query="no-such-record")["items"], [])

    def project_fixture(self):
        with closing(sqlite3.connect(self.reader.database_path)) as db, db:
            for version,template in ((1,'g-p-retired'),(2,'g-p-current'),(3,'g-custom-gpt'),(4,'g-p-other')):
                db.execute("UPDATE conversation_versions SET raw_json=json_set(raw_json,'$.conversation_template_id',?) WHERE id=?",(template,version))
            for version,stamp in ((2,'2026-09-30T16:30:00+00:00'),(3,'2026-10-23T12:00:00+00:00'),(4,'2026-08-31T12:00:00+00:00')):
                db.execute('UPDATE conversation_versions SET update_time=? WHERE id=?',(datetime.fromisoformat(stamp).timestamp(),version))

    def test_month_and_inclusive_date_filters_use_requested_timezone(self):
        self.project_fixture()
        self.assertEqual(self.reader.library(month='2026-10',time_zone='Asia/Shanghai')['pagination']['total'],2)
        self.assertEqual(self.reader.library(month='2026-10',time_zone='UTC')['pagination']['total'],1)
        result=self.reader.library(date_from='2026-10-01',date_to='2026-10-01',time_zone='Asia/Shanghai')
        self.assertEqual([item['native_id'] for item in result['items']],['c1'])
        self.assertEqual(result['items'][0]['activity_date'],'2026-10-01')
        empty=self.reader.library(month='2026-10',date_from='2026-11-01')
        self.assertEqual(empty['items'],[])

    def test_native_project_filters_do_not_treat_custom_gpts_as_projects(self):
        self.project_fixture()
        projects=self.reader.library()['facets']['projects']
        self.assertEqual({item['id'] for item in projects},{'fixture:g-p-current','fixture:g-p-other'})
        result=self.reader.library(project='fixture:g-p-current',month='2026-10',time_zone='Asia/Shanghai')
        self.assertEqual([item['native_id'] for item in result['items']],['c1'])
        self.assertEqual([item['native_id'] for item in self.reader.library(project='__none__')['items']],['c2'])
        old=self.reader.library(snapshot_id=1,project='fixture:g-p-retired')
        self.assertEqual([item['native_id'] for item in old['items']],['c1'])

    def test_project_aliases_are_local_and_can_name_historical_projects(self):
        self.project_fixture()
        with closing(sqlite3.connect(self.reader.database_path)) as db:
            original=db.execute('SELECT raw_json FROM conversation_versions WHERE id=2').fetchone()[0]
        self.reader.label_project('fixture:g-p-current','My Project')
        self.assertEqual(self.reader.library(project='fixture:g-p-current')['items'][0]['project_name'],'My Project')
        self.reader.label_project('fixture:g-p-retired','Historical Project')
        self.assertEqual(self.reader.library(snapshot_id=1,project='fixture:g-p-retired')['items'][0]['project_name'],'Historical Project')
        self.reader.label_project('fixture:g-p-current','')
        self.assertNotEqual(self.reader.library(project='fixture:g-p-current')['items'][0]['project_name'],'My Project')
        with closing(sqlite3.connect(self.reader.database_path)) as db:
            self.assertEqual(db.execute('SELECT raw_json FROM conversation_versions WHERE id=2').fetchone()[0],original)

    def test_account_and_snapshot_filters_keep_missing_historical_conversations(self):
        self.assertEqual(self.reader.library(identity_scope='fixture')['pagination']['total'],3)
        self.assertEqual(self.reader.library(identity_scope='other-account')['items'],[])
        self.assertEqual(self.reader.library(snapshot_id=2)['pagination']['total'],2)
        self.assertEqual(self.reader.library(offset=500)['pagination']['total'],3)

    def test_rejects_invalid_calendar_ranges(self):
        from personal_vault.reader import ReaderError
        for filters in ({'month':'2026-13'},{'date_from':'2026-02-30'}, {'date_from':'2026-10-02','date_to':'2026-10-01'},{'time_zone':'Mars/Unknown'}):
            with self.subTest(filters=filters),self.assertRaises(ReaderError):
                self.reader.library(**filters)

    def test_presentation_removes_internal_citations_without_mutating_source(self):
        from personal_vault.decoders.chatgpt import message_presentation
        raw=dict(content=dict(content_type='text',parts=['Sentence citeturn310843search7 end']))
        before=json.dumps(raw,ensure_ascii=False)
        self.assertEqual(message_presentation(raw,raw['content']['parts'][0])['text'],'Sentence  end')
        self.assertEqual(before,json.dumps(raw,ensure_ascii=False))
        source='A fileciteturn0file1 B [valid](https://example.com)'
        self.assertEqual(message_presentation(raw,source)['text'],'A  B [valid](https://example.com)')
