"""Incremental, source-linked memory synthesis from ChatGPT history."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, UTC
from pathlib import Path

from .annotations import AnnotationStore
from .reader import connect_reader_database
from .reader_library import PROJECT_ID_SQL
from .recall import _reader_url


class SynthesisError(ValueError):
    pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed (
    version_id INTEGER NOT NULL, project TEXT NOT NULL,
    PRIMARY KEY (version_id, project)
);
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, topic TEXT NOT NULL, kind TEXT NOT NULL,
    UNIQUE (project, topic)
);
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL REFERENCES topics(id),
    statement TEXT NOT NULL, usage TEXT NOT NULL, valid_until TEXT,
    stated_at REAL NOT NULL, relation TEXT NOT NULL, model TEXT NOT NULL, learned_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS revisions_topic_time ON revisions(topic_id, stated_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS evidence (
    revision_id INTEGER NOT NULL REFERENCES revisions(id), version_id INTEGER NOT NULL,
    message_id TEXT NOT NULL, source_id INTEGER NOT NULL, quote TEXT NOT NULL,
    PRIMARY KEY (revision_id, version_id)
);
CREATE TABLE IF NOT EXISTS overrides (
    id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL REFERENCES topics(id),
    action TEXT NOT NULL, statement TEXT, changed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS overrides_topic ON overrides(topic_id, id DESC);
"""

_CURRENT_SOURCES = f"""
WITH observed AS (
    SELECT co.*, so.identity_scope, row_number() OVER (
        PARTITION BY co.conversation_identity_id ORDER BY s.captured_at_us DESC, s.id DESC
    ) AS rank
    FROM conversation_observations co
    JOIN snapshots s ON s.id=co.snapshot_id
    JOIN sources so ON so.id=s.source_id
    WHERE so.kind='chatgpt_official_export'
), available AS (
    SELECT mv.id AS version_id, mi.identity_key AS message_id, mo.id AS source_id,
           ci.identity_key AS conversation_id, cv.title, mv.create_time,
           CASE WHEN ({PROJECT_ID_SQL}) IS NOT NULL
                THEN o.identity_scope || ':' || ({PROJECT_ID_SQL}) ELSE '' END AS project,
           o.identity_scope, cb.depth
    FROM observed o
    JOIN conversation_identities ci ON ci.id=o.conversation_identity_id
    JOIN conversation_versions cv ON cv.id=o.conversation_version_id
    CROSS JOIN current_branch_nodes cb ON cb.conversation_observation_id=o.id
      AND cb.snapshot_id=o.snapshot_id AND cb.conversation_identity_id=o.conversation_identity_id
    CROSS JOIN node_observations no ON no.snapshot_id=cb.snapshot_id AND no.node_identity_id=cb.node_identity_id
    JOIN message_observations mo ON mo.snapshot_id=no.snapshot_id AND mo.message_identity_id=no.message_identity_id
    JOIN message_identities mi ON mi.id=mo.message_identity_id
    JOIN message_versions mv ON mv.id=mo.message_version_id
    JOIN search_documents sd ON sd.message_version_id=mv.id
    WHERE o.rank=1 AND mv.author_role='user' AND mv.create_time>0
      AND coalesce(json_extract(mv.raw_json, '$.metadata.is_visually_hidden_from_conversation'), 0)=0
      AND coalesce(json_extract(mv.raw_json, '$.channel'), 'final')='final'
      AND coalesce(mv.recipient, 'all')='all'
)
"""

_HEADS = """
SELECT t.id AS memory_id, t.project, t.topic, t.kind, r.*,
       o.action AS override_action, o.statement AS override_statement, o.changed_at AS override_at
FROM topics t
JOIN revisions r ON r.id=(
    SELECT id FROM revisions WHERE topic_id=t.id ORDER BY stated_at DESC, id DESC LIMIT 1
)
LEFT JOIN overrides o ON o.id=(SELECT max(id) FROM overrides WHERE topic_id=t.id)
"""
_KINDS = {"profile", "preference", "project", "event"}
_USAGES = {"standing", "dated", "uncertain"}
_RELATIONS = {"new", "supports", "updates", "conflicts"}
_SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bBearer\s+[\w./+=-]{12,}|"
    r"\b(?:sk-[\w-]{12,}|gh[pousr]_[\w]{12,}|AKIA[A-Z0-9]{16}|AIza[\w-]{25,})\b|"
    r"\b[\w-]*(?:api[_ -]?key|secret|token|password)\s*[:=]\s*[\"']?[^\s\"']{8,}",
    re.I,
)
_BATCH_MESSAGES = 8
_MESSAGE_CHARS = 2200
_BATCH_CHARS = 8500


def _normalize(text):
    return " ".join(text.casefold().split())


def _utc(value):
    return datetime.fromtimestamp(value, UTC).isoformat()


def _now():
    return datetime.now(UTC).isoformat()


def _day(value):
    if not isinstance(value, str):
        raise SynthesisError("date must use YYYY-MM-DD")
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise SynthesisError("date must use YYYY-MM-DD")


def _text(value, label, max_chars):
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        raise SynthesisError(f"{label} must be nonempty text of up to {max_chars} characters")
    return value.strip()


def _terms(value):
    result = set(re.findall(r"[a-z0-9][a-z0-9_.-]+", value.casefold()))
    for span in re.findall(r"[\u3400-\u9fff]+", value):
        result.update(span[offset:offset + 2] for offset in range(len(span) - 1))
    return result


@dataclass
class Proposal:
    topic: str
    kind: str
    statement: str
    usage: str
    valid_until: str | None
    relation: str
    memory_id: int | None
    sources: list


def _parse(result, sources, priors):
    if not isinstance(result, dict) or set(result) != {"items"}:
        raise SynthesisError("model response must contain an items array")
    items = result["items"]
    if not isinstance(items, list) or len(items) > 16:
        raise SynthesisError("model response must contain at most 16 memory items")
    proposals = []
    for item in items:
        if not isinstance(item, dict):
            raise SynthesisError("model returned an invalid memory item")
        topic = _normalize(_text(item.get("topic"), "topic", 100))
        statement = _text(item.get("statement"), "statement", 600)
        kind, usage, relation = (item.get(key) for key in ("kind", "usage", "relation"))
        if (not all(isinstance(value, str) for value in (kind, usage, relation))
                or kind not in _KINDS or usage not in _USAGES or relation not in _RELATIONS):
            raise SynthesisError("model returned an unknown kind, usage, or relation")
        if _SECRET.search(topic) or _SECRET.search(statement):
            raise SynthesisError("model returned text that looks like credentials")
        valid_until = item.get("valid_until")
        if valid_until is not None:
            _day(valid_until)
        memory_id = item.get("memory_id")
        if relation == "new":
            if memory_id is not None:
                raise SynthesisError("a new memory cannot target an existing memory")
        elif type(memory_id) is not int or memory_id not in priors:
            raise SynthesisError("model targeted a memory outside the supplied context")
        citations = item.get("sources")
        if not isinstance(citations, list) or not 1 <= len(citations) <= 3:
            raise SynthesisError("each memory needs one to three source quotes")
        evidence = []
        used = set()
        for citation in citations:
            if not isinstance(citation, dict) or type(citation.get("id")) is not int:
                raise SynthesisError("model returned an invalid source reference")
            key = citation["id"]
            quote = _text(citation.get("quote"), "quote", 300)
            if key in used or key not in sources or len(quote) < 4 or quote not in sources[key]["text"]:
                raise SynthesisError("memory quotes must match distinct supplied user messages")
            evidence.append((sources[key], quote))
            used.add(key)
        proposals.append(Proposal(topic, kind, statement, usage, valid_until, relation, memory_id, evidence))
    return sorted(proposals, key=lambda proposal: max(source["create_time"] for source, _ in proposal.sources))


class MemorySynthesis:
    def __init__(self, vault_root):
        self.root = Path(vault_root).expanduser().resolve(strict=True)
        self.path = self.root / "memory" / "synthesis.sqlite"
        self.annotations = AnnotationStore(self.root)

    def _archive(self):
        return connect_reader_database(self.root / "canonical" / "archive.sqlite")

    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(_SCHEMA)
        except BaseException:
            db.close()
            raise
        return db

    def _read(self):
        db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

    @contextmanager
    def _worker(self):
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise SynthesisError("memory synthesis is already running for this vault") from error
            yield

    def _available(self, archive):
        feedback = self.annotations.current()
        return {
            row["version_id"]: dict(row)
            for row in archive.execute(_CURRENT_SOURCES + "SELECT * FROM available ORDER BY create_time, depth, version_id")
            if feedback.get(row["message_id"], {}).get("action", "restored") == "restored"
        }

    def _batches(self, archive, sources):
        by_conversation = {}
        for source in sources:
            by_conversation.setdefault(source["conversation_id"], []).append(source)
        groups = sorted(by_conversation.values(), key=lambda group: group[-1]["create_time"], reverse=True)
        for group in groups:
            batch, chars, visited = {}, 0, []
            for source in group:
                version_id = source["version_id"]
                raw = archive.execute(
                    "SELECT content FROM search_documents WHERE message_version_id=?", (version_id,)
                ).fetchone()[0]
                excerpt = raw[:_MESSAGE_CHARS].strip()
                if len(visited) == _BATCH_MESSAGES or (batch and chars + len(excerpt) > _BATCH_CHARS):
                    yield batch, visited
                    batch, chars, visited = {}, 0, []
                visited.append(version_id)
                if len(excerpt) >= 4 and not _SECRET.search(raw):
                    batch[version_id] = dict(source, text=excerpt)
                    chars += len(excerpt)
            if visited:
                yield batch, visited

    def _evidence(self, db, revision_id, project, available):
        evidence = []
        for row in db.execute("SELECT * FROM evidence WHERE revision_id=? ORDER BY version_id", (revision_id,)):
            source = available.get(row["version_id"])
            if source is None or source["project"] != project or source["message_id"] != row["message_id"]:
                return []
            evidence.append(dict(
                message_id=source["message_id"], conversation_id=source["conversation_id"],
                stated_at=_utc(source["create_time"]), title=source["title"],
                reader_url=_reader_url(row), quote=row["quote"],
            ))
        return evidence

    def _priors(self, db, batch, available, *, account=None):
        source = next(iter(batch.values()))
        words = _terms(" ".join([source["title"] or "", *(message["text"] for message in batch.values())]))
        ranked = []
        for item in db.execute(_HEADS + " WHERE t.project=?", (source["project"],)):
            blocked = item["override_action"] in ("correct", "forget")
            overlap = words & _terms(item["topic"] + " " + item["statement"])
            if not overlap:
                continue
            if (account is not None or not blocked) and not self._evidence(
                db, item["id"], item["project"], available,
            ):
                continue
            ranked.append((blocked, len(overlap), item["stated_at"], item["memory_id"], dict(item)))
        return {memory_id: item for _, _, _, memory_id, item in sorted(ranked, reverse=True)[:8]}

    def _save(self, db, proposal, project, priors, model, available):
        stated_at = max(source["create_time"] for source, _ in proposal.sources)
        previous = priors.get(proposal.memory_id)
        if previous:
            memory_id = previous["memory_id"]
        else:
            db.execute(
                "INSERT OR IGNORE INTO topics(project,topic,kind) VALUES(?,?,?)",
                (project, proposal.topic, proposal.kind),
            )
            memory_id = db.execute(
                "SELECT id FROM topics WHERE project=? AND topic=?",
                (project, proposal.topic),
            ).fetchone()[0]
        head = db.execute(_HEADS + " WHERE t.id=?", (memory_id,)).fetchone()
        statement, usage, valid_until = proposal.statement, proposal.usage, proposal.valid_until
        relation = proposal.relation
        if usage == "standing" and (head["kind"] if head else proposal.kind) in ("project", "event"):
            usage = "dated"
        if relation == "supports":
            if head["id"] != previous["id"] or not self._evidence(db, head["id"], project, available):
                relation = "conflicts"
            else:
                statement, usage, valid_until = head["statement"], head["usage"], head["valid_until"]
                if head["relation"] == "conflicts":
                    relation = "conflicts"
        elif head and relation == "new":
            if (statement, usage, valid_until) == (head["statement"], head["usage"], head["valid_until"]):
                relation = "conflicts" if head["relation"] == "conflicts" else "supports"
            elif not self._evidence(db, head["id"], project, available) and any(
                source["message_id"] == row["message_id"] and source["version_id"] != row["version_id"]
                for row in db.execute("SELECT message_id, version_id FROM evidence WHERE revision_id=?", (head["id"],))
                for source, _ in proposal.sources
            ):
                relation = "updates"
            else:
                relation = "conflicts"
        elif relation == "updates" and (head["id"] != previous["id"] or stated_at <= head["stated_at"]):
            relation = "conflicts"
        if not head or stated_at >= head["stated_at"] or relation != "conflicts":
            recorded_relation = relation
        else:
            recorded_relation = "historical"
        revision_id = db.execute(
            """INSERT INTO revisions(topic_id,statement,usage,valid_until,stated_at,relation,model,learned_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (memory_id, statement, usage, valid_until, stated_at, recorded_relation, model, _now()),
        ).lastrowid
        db.executemany(
            "INSERT INTO evidence VALUES(?,?,?,?,?)",
            [(revision_id, source["version_id"], source["message_id"], source["source_id"], quote)
             for source, quote in proposal.sources],
        )

    def run(self, model, *, limit=8, account=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise SynthesisError("limit must be between 1 and 100 batches")
        with self._worker(), closing(self._archive()) as archive, closing(self._write()) as db:
            available = self._available(archive)
            done = {tuple(row) for row in db.execute("SELECT version_id, project FROM processed")}
            account_sources = available if account is None else {
                version: source for version, source in available.items() if source["identity_scope"] == account
            }
            pending = [source for version, source in account_sources.items()
                       if (version, source["project"]) not in done]
            initial_pending = len(pending)
            calls = saved = processed = skipped = 0
            for batch, visited in self._batches(archive, pending):
                if not batch:
                    proposals = []
                else:
                    priors = self._priors(db, batch, account_sources, account=account)
                    context = [{
                        "memory_id": key, "topic": value["topic"], "kind": value["kind"],
                        **({"user_override": True} if value["override_action"] in ("correct", "forget") else {
                            "statement": value["statement"], "stated_at": _utc(value["stated_at"]),
                            "usage": value["usage"], "relation": value["relation"],
                        }),
                    } for key, value in priors.items()]
                    messages = [{"id": key, "stated_at": _utc(value["create_time"]), "text": value["text"]}
                                for key, value in batch.items()]
                    project = next(iter(batch.values()))["project"]
                    result = model.extract(messages, context, project_scoped=bool(project))
                    calls += 1
                    proposals = _parse(result, batch, priors)
                with db:
                    for proposal in proposals:
                        self._save(db, proposal, project, priors, model.name, available)
                    db.executemany("INSERT INTO processed VALUES(?,?)",
                                   [(value, available[value]["project"]) for value in visited])
                processed += len(visited)
                skipped += len(visited) - len(batch)
                saved += len(proposals)
                if calls >= limit:
                    break
            return {"model": model.name, "model_calls": calls, "processed_messages": processed,
                    "skipped_messages": skipped,
                    "saved_revisions": saved, "pending_messages": initial_pending - processed}

    def recall(self, query="", *, project=None, as_of=None, memory_id=None, history=False, limit=8):
        if type(limit) is not int or not 1 <= limit <= 50 or not isinstance(query, str) or len(query) > 512:
            raise SynthesisError("recall expects up to 512 query characters and a limit of 1–50")
        as_of = _day(as_of) if as_of is not None else datetime.now(UTC).date().isoformat()
        result = {"as_of": as_of, "project": project, "items": []}
        if not self.path.exists():
            return result
        with closing(self._archive()) as archive, closing(self._read()) as db:
            available = self._available(archive)
            ranked = []
            query_terms = _terms(query)
            normalized_query = _normalize(query)
            for head in db.execute(
                _HEADS + " WHERE (? IS NOT NULL AND t.id=?) OR (? IS NULL AND t.project IN ('',?))",
                (memory_id, memory_id, memory_id, project or ""),
            ):
                candidates = self._recall_topic(db, head, available, as_of, history)
                for item in candidates:
                    text = head["topic"] + " " + item["statement"]
                    score = len(query_terms & _terms(text))
                    if normalized_query and normalized_query in _normalize(text):
                        score += 10
                    if not normalized_query or score:
                        ranked.append((score, item["stated_at"], item["memory_id"], item))
            ranked.sort(key=lambda candidate: candidate[:3], reverse=True)
            result["items"] = [item for _, _, _, item in ranked[:limit]]
        return result

    def _recall_topic(self, db, head, available, as_of, history):
        info = {key: head[key] for key in ("memory_id", "project", "topic", "kind")}
        if head["override_action"] == "forget":
            if history:
                return [dict(info, statement="", usage="forgotten", stated_at=head["override_at"],
                             origin="user_correction", evidence=[])]
            return []
        if head["override_action"] == "correct":
            correction = dict(info, statement=head["override_statement"], usage="user_corrected",
                              stated_at=head["override_at"], origin="user_correction", evidence=[])
            if not history:
                return [correction]
        else:
            correction = None
        revisions = db.execute(
            "SELECT * FROM revisions WHERE topic_id=? ORDER BY stated_at DESC,id DESC", (head["memory_id"],)
        )
        received = []
        for revision in revisions:
            stated_at = _utc(revision["stated_at"])
            if stated_at[:10] <= as_of:
                received.append(revision)
        grouped = {}
        selected = received if history else [row for row in received if row["usage"] != "uncertain"][:1]
        for revision in selected:
            if not history and (revision["relation"] == "conflicts"
                                or revision["valid_until"] and as_of >= revision["valid_until"]):
                continue
            evidence = self._evidence(db, revision["id"], head["project"], available)
            if not evidence:
                continue
            signature = (revision["statement"], revision["usage"], revision["valid_until"])
            if signature in grouped:
                continue
            seen = {source["message_id"] for source in evidence}
            support = [row for row in received if row["id"] != revision["id"]
                       and (row["statement"], row["usage"], row["valid_until"]) == signature
                       and row["relation"] != "conflicts"]
            for related in support:
                for source in self._evidence(db, related["id"], head["project"], available):
                    if len(evidence) < 5 and source["message_id"] not in seen:
                        seen.add(source["message_id"])
                        evidence.append(source)
                if len(evidence) >= 5:
                    break
            grouped[signature] = dict(info, statement=revision["statement"], usage=revision["usage"],
                                      valid_until=revision["valid_until"], stated_at=_utc(revision["stated_at"]),
                                      relation=revision["relation"], origin="model_synthesis",
                                      learned_at=revision["learned_at"], model=revision["model"], evidence=evidence)
        return ([correction] if correction else []) + list(grouped.values())

    def correct(self, memory_id, *, action, statement=None):
        if type(memory_id) is not int or action not in ("correct", "forget", "restore"):
            raise SynthesisError("expected a memory ID and correct, forget, or restore")
        if action == "correct":
            statement = _text(statement, "correction", 600)
        elif statement is not None:
            raise SynthesisError("only a correction takes a statement")
        if not self.path.exists():
            raise SynthesisError("memory ID was not found")
        with closing(self._write()) as db, db:
            if not db.execute("SELECT 1 FROM topics WHERE id=?", (memory_id,)).fetchone():
                raise SynthesisError("memory ID was not found")
            event_id = db.execute(
                "INSERT INTO overrides(topic_id,action,statement,changed_at) VALUES(?,?,?,?)",
                (memory_id, action, statement, _now()),
            ).lastrowid
        return {"memory_id": memory_id, "action": action, "event_id": event_id}
