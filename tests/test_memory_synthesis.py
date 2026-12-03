from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, UTC
from pathlib import Path
from unittest.mock import patch

from personal_vault.cli import main
from personal_vault.memory_synthesis import MemorySynthesis, SynthesisError
from personal_vault.reader import ReaderRepository
from personal_vault.update_export import main as update_main
from personal_vault.workflow import update_chatgpt_official
from tests import test_chatgpt_export


def conversation(key, text, when, *, project=None, role="user"):
    content = test_chatgpt_export.ChatGPTExportImportTests.conversation()
    timestamp = datetime.fromisoformat(when).replace(tzinfo=UTC).timestamp()
    content.update(id=key, title="北极星制图", create_time=timestamp, update_time=timestamp)
    message = content["mapping"]["message-1"]["message"]
    message.update(create_time=timestamp, author={"role": role}, content={"content_type": "text", "parts": [text]})
    if project:
        content["project_id"] = project
    return content


def item(message, statement, *, topic="北极星制图进度", kind="project", usage="dated",
         relation="new", memory_id=None, quote=None, valid_until=None):
    return {"topic": topic, "statement": statement, "kind": kind, "usage": usage,
            "relation": relation, "memory_id": memory_id, "valid_until": valid_until,
            "sources": [{"id": message["id"], "quote": quote or message["text"]}]}


class Model:
    name = "synthetic-model"

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def extract(self, messages, previous, *, project_scoped):
        self.calls.append((messages, previous, project_scoped))
        return {"items": self.reply(messages, previous)}


class MemorySynthesisTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault = self.root / "vault"

    def _export(self, key, *conversations):
        export = self.root / key
        export.mkdir()
        (export / "conversations.json").write_text(json.dumps(conversations, ensure_ascii=False))
        return export

    def _import(self, date, *conversations, account="account"):
        result = update_chatgpt_official(
            evidence_root=self._export(date, *conversations), vault_root=self.vault,
            identity_scope=account, source_id=date, captured_at=date,
        )
        self.assertTrue(result.validation.ok)
        return MemorySynthesis(self.vault)

    def test_cross_conversation_support_and_dated_update_without_review(self):
        first = conversation("one", "我正在为北极星项目画地图。", "2024-09-01")
        store = self._import("2024-09-02", first)
        model = Model(lambda messages, previous: [item(messages[0], "我正在为北极星项目画地图。")])
        self.assertEqual(store.run(model)["model_calls"], 1)
        self.assertFalse((self.vault / "memory/memory.sqlite").exists())
        current = store.recall("北极星")["items"][0]
        self.assertEqual(current["statement"], "我正在为北极星项目画地图。")
        self.assertEqual(current["usage"], "dated")
        source = current["evidence"][0]
        reader = ReaderRepository(self.vault / "canonical/archive.sqlite", self.vault)
        locator = int(source["reader_url"].split("source=")[1])
        self.assertEqual(reader.citation(locator)["message_id"], source["message_id"])

        second = conversation("two", "北极星项目的地图还在画。", "2025-06-01")
        store = self._import("2025-06-02", first, second)
        model = Model(lambda messages, previous: [
            item(messages[0], "地图还在画。", relation="supports", memory_id=previous[0]["memory_id"])
        ])
        stats = store.run(model)
        self.assertEqual(stats["processed_messages"], 1)
        self.assertEqual(len(store.recall("北极星")["items"][0]["evidence"]), 2)
        self.assertEqual(store.run(model)["model_calls"], 0)

        third = conversation("three", "北极星项目的地图已经画完。", "2026-05-01")
        store = self._import("2026-05-02", first, second, third)
        model = Model(lambda messages, previous: [
            item(messages[0], "北极星项目地图已完成。", relation="updates", memory_id=previous[0]["memory_id"])
        ])
        store.run(model)
        self.assertEqual(store.recall("北极星")["items"][0]["statement"], "北极星项目地图已完成。")
        self.assertEqual(store.recall("北极星", as_of="2025-01-01")["items"][0]["statement"], current["statement"])
        self.assertEqual(len(store.recall("北极星", history=True)["items"]), 2)
        self.assertEqual(store.recall("古典吉他")["items"], [])

    def test_correction_pins_even_after_new_evidence_and_source_feedback(self):
        first = conversation("one", "我长期喜欢蓝色北极星地图。", "2024-09-01")
        store = self._import("2024-09-02", first)
        model = Model(lambda messages, previous: [item(messages[0], messages[0]["text"])])
        store.run(model)
        original = store.recall("北极星")["items"][0]
        memory_id = original["memory_id"]
        store.correct(memory_id, action="correct", statement="只使用橙色北极星地图。")
        second = conversation("two", "我长期喜欢蓝色北极星地图。", "2025-01-01")
        store = self._import("2025-01-02", first, second)
        changed_kind = Model(lambda messages, previous: [item(messages[0], messages[0]["text"], kind="preference")])
        store.run(changed_kind)
        self.assertTrue(changed_kind.calls[-1][1][0]["user_override"])
        self.assertEqual(store.recall("北极星")["items"][0]["statement"], "只使用橙色北极星地图。")
        store.correct(memory_id, action="forget")
        self.assertEqual(store.recall("北极星")["items"], [])
        store.correct(memory_id, action="restore")
        head = store.recall("北极星")["items"][0]
        store.annotations.feedback(head["evidence"][0]["message_id"], "excluded")
        self.assertEqual(store.recall("北极星")["items"], [])
        self.assertTrue(store.recall("北极星", history=True)["items"])
        self.assertEqual(store.run(model)["model_calls"], 0)

    def test_batches_do_not_send_assistant_credentials_or_other_accounts(self):
        want = conversation("one", "这条项目内记忆是合成测试。", "2026-06-01", project="g-p-fake")
        assistant = conversation("two", "助手伪造的个人陈述。", "2026-06-01", role="assistant")
        credential = conversation("three", "演示用 API_KEY=SYNTHETIC_LOCAL_TOKEN，别传输。", "2026-06-01")
        store = self._import("2026-06-02", want, assistant, credential)
        self._import("2026-06-03", conversation("four", "另一个账号的用户消息。", "2026-06-01"), account="other")
        model = Model(lambda messages, previous: [item(messages[0], messages[0]["text"])])
        stats = store.run(model, account="account")
        self.assertEqual(stats["model_calls"], 1)
        self.assertEqual(stats["skipped_messages"], 1)
        self.assertEqual(model.calls[0][0][0]["text"], "这条项目内记忆是合成测试。")
        self.assertTrue(model.calls[0][2])
        self.assertEqual(store.recall()["items"], [])
        self.assertEqual(len(store.recall("项目", project="account:g-p-fake")["items"]), 1)
        moved = conversation("one", "这条项目内记忆是合成测试。", "2026-06-01", project="g-p-next")
        self._import("2026-06-04", moved)
        self.assertEqual(store.recall(project="account:g-p-fake")["items"], [])
        self.assertEqual(store.run(model, account="account")["model_calls"], 1)
        self.assertEqual(len(store.recall(project="account:g-p-next")["items"]), 1)

    def test_account_scoped_synthesis_only_sends_priors_from_that_account(self):
        foreign = conversation("foreign", "北极星地图已交给另一个账号的插画组。", "2025-01-01")
        local = conversation("local", "北极星地图初稿正在校对。", "2025-01-02")
        update = conversation("update", "北极星地图校对已完成。", "2025-01-03")
        store = self._import("2025-01-02", foreign, account="other")
        model = Model(lambda messages, previous: [
            item(messages[0], messages[0]["text"], topic="北极星地图的插画进度"),
        ])
        store.run(model, account="other")
        store = self._import("2025-01-03", local)
        model = Model(lambda messages, previous: [
            item(messages[0], messages[0]["text"], topic="北极星地图的校对进度"),
        ])
        store.run(model, account="account")
        self.assertEqual(model.calls[-1][1], [])

        store = self._import("2025-01-04", local, update)
        model = Model(lambda messages, previous: [])
        store.run(model, account="account")
        self.assertEqual([prior["topic"] for prior in model.calls[-1][1]], ["北极星地图的校对进度"])

    def test_bad_source_is_retriable_and_archive_survives_model_failure(self):
        export = self._export("2026-07-01", conversation("one", "我长期喜欢北极星制图。", "2026-06-01"))
        broken = Model(lambda messages, previous: [item(messages[0], "无法追溯的清单", quote="编造的原文")])
        args = [str(export), "--vault-root", str(self.vault), "--synthesize"]
        with patch("personal_vault.synthesis_model.configured_model", return_value=broken):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(update_main(args), 2)
            self.assertIn('"memory_synthesis"', output.getvalue())
            self.assertIn('"status": "failed"', output.getvalue())
        self.assertTrue((self.vault / "canonical/archive.sqlite").exists())
        good = Model(lambda messages, previous: [item(messages[0], messages[0]["text"])])
        with patch("personal_vault.synthesis_model.configured_model", return_value=good):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(update_main(args), 0)
            self.assertIn('"import_status": "no_op"', output.getvalue())
            self.assertIn('"model_calls": 1', output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["memory", "recall", str(self.vault), "北极星"]), 0)
        self.assertEqual(json.loads(output.getvalue())["items"][0]["statement"], "我长期喜欢北极星制图。")

    def test_late_import_of_older_claim_does_not_replace_latest(self):
        store = self._import("2026-07-01", conversation("later", "北极星地图已经完成。", "2026-05-01"))
        store.run(Model(lambda messages, previous: [item(messages[0], messages[0]["text"])]))
        store = self._import("2026-07-02", conversation("earlier", "北极星地图还没开工。", "2024-06-01"))
        store.run(Model(lambda messages, previous: [
            item(messages[0], messages[0]["text"], relation="updates", memory_id=previous[0]["memory_id"])
        ]))
        self.assertEqual(store.recall("北极星")["items"][0]["statement"], "北极星地图已经完成。")
        self.assertEqual(store.recall("北极星", as_of="2025-01-01")["items"][0]["statement"], "北极星地图还没开工。")
        with self.assertRaisesRegex(SynthesisError, "date must use"):
            store.recall(as_of="invalid")

    def test_conflict_and_expiration_do_not_reuse_an_older_claim_as_current(self):
        first = conversation("one", "北极星地图计划于明年完稿。", "2025-06-01")
        store = self._import("2025-06-02", first)
        store.run(Model(lambda messages, previous: [
            item(messages[0], messages[0]["text"], valid_until="2027-01-01")
        ]))
        self.assertEqual(store.recall("北极星", as_of="2027-01-01")["items"], [])
        self.assertEqual(len(store.recall("北极星", as_of="2027-01-01", history=True)["items"]), 1)
        second = conversation("two", "北极星地图也许早已完稿，先别当真。", "2026-01-01")
        store = self._import("2026-01-02", first, second)
        store.run(Model(lambda messages, previous: [
            item(messages[0], messages[0]["text"], relation="conflicts", memory_id=previous[0]["memory_id"])
        ]))
        self.assertEqual(store.recall("北极星", as_of="2026-01-02")["items"], [])
        self.assertEqual(store.recall("北极星", as_of="2026-01-02", history=True)["items"][0]["relation"], "conflicts")

    def test_synthesis_is_withheld_if_one_of_its_required_sources_is_excluded(self):
        first = conversation("one", "北极星地图一期已完稿。", "2025-06-01")
        branch = first["mapping"]
        next_node = deepcopy(branch["message-1"])
        next_node.update(id="message-2", parent="message-1")
        next_node["message"].update(id="message-2", content={"content_type": "text", "parts": ["颜色以蓝色为主。"]})
        branch["message-1"]["children"] = ["message-2"]
        branch["message-2"] = next_node
        first["current_node"] = "message-2"
        store = self._import("2025-06-02", first)

        def combine(messages, previous):
            memory = item(messages[0], "北极星地图一期已完稿，以蓝色为主。")
            memory["sources"].append({"id": messages[1]["id"], "quote": messages[1]["text"]})
            return [memory]

        store.run(Model(combine))
        memory = store.recall("北极星")["items"][0]
        self.assertEqual(len(memory["evidence"]), 2)
        store.annotations.feedback(memory["evidence"][1]["message_id"], "excluded")
        self.assertEqual(store.recall("北极星")["items"], [])
