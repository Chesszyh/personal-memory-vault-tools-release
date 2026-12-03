"""DeepSeek account exports (JSON v3 and the older chat/coder CSV export)."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from personal_vault.decoded import Conversation, DecodeError, Message, Node, active_branch, timestamp

from personal_vault.reader_content import MessageEvidence


_TOOLS = {
    "TOOL_SEARCH": "网页搜索",
    "TOOL_OPEN": "打开网页",
    "TOOL_IMAGE_SEARCH": "图片搜索",
}


def message_evidence(raw: dict[str, Any], pointer: str) -> list[MessageEvidence]:
    evidence: list[MessageEvidence] = []
    for index, fragment in enumerate(raw.get("fragments") or []):
        kind = fragment.get("type")
        location = f"{pointer}/fragments/{index}"
        if kind == "THINK" and fragment.get("content"):
            record: MessageEvidence = {"kind": "reasoning", "title": "推理记录",
                                       "pointer": location, "text": fragment["content"]}
            if fragment.get("elapsed_secs") is not None:
                record["data"] = {"耗时（秒）": fragment["elapsed_secs"]}
            evidence.append(record)
        elif kind in _TOOLS:
            fields = {"queries": "查询", "results": "结果", "url": "地址", "title": "标题",
                      "snippet": "摘录", "site_name": "网站", "published_at": "发布时间",
                      "status": "状态", "stage_id": "阶段"}
            evidence.append({
                "kind": "tool", "title": _TOOLS[kind], "pointer": location,
                "data": {label: fragment[key] for key, label in fields.items()
                         if fragment.get(key) is not None},
            })
        elif kind == "PARTIAL_FILE_READ" and fragment.get("ratio") is not None:
            evidence.append({"kind": "file", "title": "附件部分读取",
                             "pointer": location, "data": {"读取比例": fragment["ratio"]}})
    return evidence


def account(root: Path) -> tuple[str | None, dict[str, Any]]:
    path = root / "user.json"
    if path.is_file():
        raw = json.loads(path.read_bytes())
        return raw.get("user_id"), raw
    return None, {}


def _session(root: Path, path: Path) -> Conversation:
    raw = json.loads(path.read_bytes())
    source_file = path.relative_to(root).as_posix()
    native_id = str(raw["id"])
    nodes = []
    diagnostics = []
    for index, item in enumerate(raw["messages"]):
        native_message_id = str(item["id"])
        pointer = f"/messages/{index}"
        text = []
        attachments = []
        for fragment in item.get("fragments", []):
            kind = fragment["type"]
            if kind in {"REQUEST", "RESPONSE", "TEMPLATE_RESPONSE", "CONTENT_RISK"}:
                if isinstance(fragment.get("content"), str):
                    text.append(fragment["content"])
            for file in fragment.get("files", []):
                reference = file.get("export_path") or file.get("id") or file.get("file_name")
                if reference is not None:
                    attachments.append(("file", str(reference), file))
        parent = item.get("parent_id")
        message = Message(
            native_id=native_message_id, pointer=pointer, raw=item,
            role=item["role"].lower(), text="\n".join(text), content_type="text" if text else None,
            created=timestamp(item.get("inserted_at")), status=item.get("status"),
            attachments=tuple(attachments),
        )
        nodes.append(Node(native_message_id, pointer, item,
                          parent_id=str(parent) if parent is not None else None, message=message))
    current = raw.get("current_message_id")
    if current is None and nodes:
        diagnostics.append(("missing_current_message", {}))
    return Conversation(
        native_id, source_file, "", raw, tuple(nodes),
        active_branch(tuple(nodes), str(current) if current is not None else None),
        title=raw.get("title"), created=timestamp(raw.get("inserted_at")),
        updated=timestamp(raw.get("updated_at")), diagnostics=tuple(diagnostics),
    )


def _csv_conversation(source_file: str, rows: list[tuple[int, dict[str, str]]]) -> Conversation:
    start, first = rows[0]
    nodes = []
    previous = None
    for index, row in rows:
        native_id = row["id"]
        pointer = f"/rows/{index}"
        message = Message(native_id, pointer, row, role=row["role"], content_type="text",
                          text=row["content"], created=timestamp(row["time"]))
        nodes.append(Node(native_id, pointer, row, parent_id=previous, message=message))
        previous = native_id
    notes = [("inferred_legacy_thread", {"rows": len(rows)})]
    if first["time"] and timestamp(first["time"]) is None:
        notes.append(("missing_timestamp_timezone", {}))
    return Conversation(
        f"legacy:{source_file}:{first['id']}", source_file, f"/rows/{start}",
        {"rows": [row for _, row in rows]}, tuple(nodes),
        tuple(node.native_id for node in nodes), array_index=start,
        created=timestamp(first["time"]), updated=timestamp(rows[-1][1]["time"]),
        diagnostics=tuple(notes),
    )


def _csv_threads(path: Path) -> Iterator[Conversation]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["id", "time", "role", "content"]:
            raise DecodeError(f"unexpected CSV columns: {path.name}")
        pending = []
        for index, row in enumerate(reader):
            if not row["id"] or row["role"] not in {"user", "assistant"} or row["content"] is None:
                raise DecodeError(f"invalid CSV record: {path.name} row {index + 1}")
            if pending:
                earlier = pending[0][1]
                if earlier["role"] == "user" and row["role"] == "assistant" and earlier["time"] == row["time"]:
                    yield _csv_conversation(path.name, [*pending, (index, row)])
                    pending = []
                    continue
                yield _csv_conversation(path.name, pending)
            pending = [(index, row)]
        if pending:
            yield _csv_conversation(path.name, pending)


def conversations(root: Path, input_file: str | None = None) -> Iterator[Conversation]:
    if input_file is not None:
        path = root / input_file
        if path.suffix.lower() == ".csv":
            yield from _csv_threads(path)
        else:
            yield _session(root, path)
        return
    sessions = sorted((root / "chat_sessions").glob("*.json"))
    if sessions:
        manifest = root / "manifest.json"
        if manifest.is_file() and json.loads(manifest.read_bytes()).get("export_format_version") != 3:
            raise DecodeError("unsupported DeepSeek JSON export version")
        for path in sessions:
            yield _session(root, path)
        return
    csv_files = [path for name in ("chat.csv", "coder.csv") if (path := root / name).is_file()]
    if not csv_files:
        raise DecodeError("DeepSeek export needs chat_sessions/*.json or chat.csv/coder.csv")
    for path in csv_files:
        yield from _csv_threads(path)
