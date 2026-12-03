from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from personal_vault.memory_review import MemoryReviewError, create_memory_review_server
from personal_vault.memory_store import scan_memory_candidates
from personal_vault.memory_synthesis import MemorySynthesis
from tests.test_memory_synthesis import Model, item
from tests.test_reader import ReaderFixture


class MemoryReviewHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.vault = self.root / "vault"
        self.fixture = ReaderFixture(self.vault)
        canonical = sqlite3.connect(self.fixture.database_path)
        canonical.execute(
            "UPDATE search_documents SET content='我希望回答直接一些，这是合成审核候选。' "
            "WHERE message_version_id=1"
        )
        canonical.execute("INSERT INTO message_fts(message_fts) VALUES('rebuild')")
        canonical.commit()
        canonical.close()
        scan_memory_candidates(vault_root=self.vault, snapshot_id=2)
        self.server = create_memory_review_server(self.vault, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temporary.cleanup()

    def _get(self, path: str) -> tuple[dict[str, object], urllib.response.addinfourl]:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=5) as response:
            return json.loads(response.read()), response

    def _post(self, path: str, payload: dict[str, object]) -> dict[str, object]:
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read())

    def test_automatic_memory_http_uses_correction_without_confirming_candidates(self):
        response, _ = self._get("/api/memories")
        self.assertEqual(response["items"], [])
        model = Model(lambda messages, previous: [
            item(messages[0], "回答风格偏好为直接简明。", topic="回答风格", kind="preference", usage="standing")
        ] if "直接" in messages[0]["text"] else [])
        MemorySynthesis(self.vault).run(model)
        response, _ = self._get("/api/memories?q=" + urllib.parse.quote("回答风格"))
        memory_id = response["items"][0]["memory_id"]
        self.assertEqual(response["items"][0]["usage"], "standing")
        self._post("/api/memories/corrections", {
            "memory_id": memory_id, "action": "correct", "statement": "回答风格偏好为举例说明。",
        })
        response, _ = self._get(f"/api/memories?memory_id={memory_id}")
        self.assertEqual(response["items"][0]["statement"], "回答风格偏好为举例说明。")
        self.assertEqual(response["items"][0]["origin"], "user_correction")
        candidates, _ = self._get("/api/candidates?status=pending")
        self.assertEqual(candidates["pagination"]["total"], 1)
        self._post("/api/memories/corrections", {"memory_id": memory_id, "action": "forget"})
        response, _ = self._get(f"/api/memories?memory_id={memory_id}")
        self.assertEqual(response["items"], [])

    def test_interactive_review_filters_context_edits_and_batch_decides(self) -> None:
        candidates, response = self._get("/api/candidates?status=pending&limit=50")
        self.assertEqual(candidates["pagination"]["total"], 1)
        self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        candidate = candidates["items"][0]
        candidate_id = candidate["candidate_id"]

        detail, _response = self._get(
            f"/api/candidates/{urllib.parse.quote(candidate_id, safe='')}"
        )
        self.assertTrue(detail["context"]["source_available"])
        self.assertTrue(any(item["is_source"] for item in detail["context"]["messages"]))

        edited = self._post(
            f"/api/candidates/{urllib.parse.quote(candidate_id, safe='')}/edit",
            {"statement": "我希望回答更直接。"},
        )
        self.assertTrue(edited["edited"])
        decision = self._post(
            "/api/decisions",
            {"candidate_ids": [candidate_id], "status": "confirmed", "note": "fixture"},
        )
        self.assertEqual(decision["updated_count"], 1)
        confirmed, _response = self._get("/api/candidates?status=confirmed&limit=50")
        self.assertEqual(confirmed["items"][0]["statement"], "我希望回答更直接。")

        confidence, _response = self._get(
            "/api/candidates?status=confirmed&min_confidence=0.5&after_time=0&before_time=4102444800"
        )
        self.assertEqual(confidence["pagination"]["total"], 1)
        filtered, _response = self._get(
            "/api/candidates?status=confirmed&min_confidence=0.7"
        )
        self.assertEqual(filtered["pagination"]["total"], 0)
        with self.assertRaises(urllib.error.HTTPError) as response_error:
            self._get("/api/candidates?min_confidence=1.1")
        self.assertEqual(response_error.exception.code, 400)
        response_error.exception.close()

    def test_static_assets_are_local_and_network_binding_is_explicit(self) -> None:
        with urllib.request.urlopen(f"{self.base_url}/", timeout=5) as response:
            html = response.read()
        self.assertIn(b"memory review", html.lower())
        self.assertNotIn(b"https://", html)
        with urllib.request.urlopen(f"{self.base_url}/static/app.js", timeout=5) as response:
            app = response.read()
        self.assertNotIn(b"innerHTML", app)
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        network = create_memory_review_server(self.vault, host="0.0.0.0", port=0)
        self.addCleanup(network.server_close)
        self.assertEqual(network.server_address[0], "0.0.0.0")
        with self.assertRaises(MemoryReviewError):
            create_memory_review_server(self.vault, host="untrusted.invalid", port=0)

    def _add_older_candidate(self) -> str:
        candidate_id = "memc_11111111111111111111111111111111"
        memory = sqlite3.connect(self.vault / "memory" / "memory.sqlite")
        try:
            memory.execute(
                """INSERT INTO candidates
                 SELECT ?, extractor_version,
                        kind, '我希望保留旧批次。', '我希望保留旧批次。', status,
                        confidence, sensitivity, 1, 'fixture-older',
                        source_conversation_identity_key, source_message_identity_key,
                        source_message_raw_sha256, message_create_time,
                        first_seen_at, last_seen_at, reviewed_statement, reviewed_at
                   FROM candidates LIMIT 1""",
                (candidate_id,),
            )
            memory.commit()
        finally:
            memory.close()
        return candidate_id

    def test_lifecycle_relation_and_undo_update_the_live_profile(self) -> None:
        candidates, _ = self._get("/api/candidates")
        global_id = candidates["items"][0]["candidate_id"]
        project_id = self._add_older_candidate()
        self._post("/api/decisions", {"candidate_ids": [global_id, project_id], "status": "confirmed"})
        for candidate_id, scope in ((global_id, {"scope_type": "global"}),
                                    (project_id, {"scope_type": "project", "scope_key": "A"})):
            self._post("/api/lifecycle", {
                "candidate_id": candidate_id, "valid_from": "2026-09-01",
                "applicability": "active", **scope,
            })
        profile_url = "/api/profile?scope_type=project&scope_key=A&as_of=2026-10-01"
        profile, _ = self._get(profile_url)
        self.assertEqual({item["candidate_id"] for item in profile["items"]}, {global_id, project_id})
        relation = self._post("/api/relations", {
            "candidate_id": global_id, "other_id": project_id, "relation": "conflict",
        })
        profile, _ = self._get(profile_url)
        self.assertEqual(profile["items"], [])
        self.assertEqual({item["candidate_id"] for item in profile["needs_review"]}, {global_id, project_id})

        self._post("/api/undo", {"event_id": relation["event_id"]})
        profile, _ = self._get(profile_url)
        self.assertEqual({item["candidate_id"] for item in profile["items"]}, {global_id, project_id})
        detail, _ = self._get(f"/api/candidates/{global_id}")
        history = detail["lifecycle_history"][:3]
        self.assertEqual([item["action"] for item in history], ["undo", "conflict", "lifecycle"])
        self.assertEqual([item["actor"] for item in history], ["user"] * 3)

    def test_lifecycle_write_routes_reject_unknown_fields(self) -> None:
        for path, payload in (
            ("/api/lifecycle", {"candidate_id": "synthetic"}),
            ("/api/relations", {"candidate_id": "synthetic", "other_id": "other", "relation": "conflict"}),
            ("/api/undo", {"event_id": 1}),
        ):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    self._post(path, {**payload, "unknown_field": "synthetic"})
                with error.exception as response:
                    self.assertEqual(response.code, 400)
                    self.assertEqual(json.load(response)["error"]["code"], "invalid_request")

    def test_candidate_batches_are_listed_and_filter_progress_counts(self) -> None:
        self._add_older_candidate()

        batches, _response = self._get("/api/batches")
        self.assertEqual(
            [(item["snapshot_key"], item["total"]) for item in batches["items"]],
            [("fixture-older", 1), ("fixture-newer", 1)],
        )

        older, _response = self._get(
            "/api/candidates?status=pending&snapshot=fixture-older&limit=50"
        )
        self.assertEqual(older["pagination"]["total"], 1)
        self.assertEqual(older["counts"]["total"], 1)
        self.assertEqual(older["items"][0]["source_snapshot_key"], "fixture-older")

        newer, _response = self._get(
            "/api/candidates?status=pending&snapshot=fixture-newer&limit=50"
        )
        self.assertEqual(newer["pagination"]["total"], 1)
        self.assertEqual(newer["counts"]["total"], 1)
        self.assertEqual(newer["items"][0]["source_snapshot_key"], "fixture-newer")


if __name__ == "__main__":
    unittest.main()
