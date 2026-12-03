"""Decode Claude conversations with uuid, chat_messages and content blocks."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from personal_vault.decoded import Conversation, DecodeError, Message, Node, active_branch, timestamp
from personal_vault.reader_content import MessageEvidence


_ROOT_UUIDS = frozenset({
    "00000000-0000-0000-0000-000000000000",
    "00000000-0000-4000-8000-000000000000",
})


def message_evidence(raw: dict[str, Any], pointer: str) -> list[MessageEvidence]:
    evidence: list[MessageEvidence] = []
    for index, block in enumerate(raw.get("content") or []):
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        location = f"{pointer}/content/{index}"
        if kind == "thinking":
            text = block.get("thinking") or ""
            summaries = [item["summary"] for item in block.get("summaries") or []
                         if isinstance(item, dict) and item.get("summary")]
            details = {}
            if summaries:
                details["摘要"] = summaries
            if block.get("truncated") or block.get("cut_off"):
                details["已截断"] = True
            if text or details:
                evidence.append({"kind": "reasoning", "title": "推理记录", "pointer": location,
                                 "text": text, "data": details})
        elif kind in {"tool_use", "tool_result"}:
            fields = {"input": "参数", "content": "结果", "structured_content": "结构化结果",
                      "id": "调用 ID", "tool_use_id": "调用 ID", "integration_name": "集成",
                      "message": "说明", "is_error": "出错"}
            title = "工具调用" if kind == "tool_use" else "工具结果"
            if block.get("name"):
                title += f" · {block['name']}"
            data = {label: block[key] for key, label in fields.items() if block.get(key) is not None}
            record: MessageEvidence = {"kind": "tool", "title": title, "pointer": location, "data": data}
            result = block.get("content")
            if kind == "tool_result" and result and all(
                isinstance(item, dict) and item.get("type") == "text"
                and isinstance(item.get("text"), str) and item.keys() <= {"type", "text", "uuid"}
                for item in result
            ):
                record["text"] = "\n\n".join(item["text"] for item in result)
                del data["结果"]
            evidence.append(record)
        elif kind == "text" and block.get("citations"):
            evidence.append({"kind": "citation", "title": "引用记录",
                             "pointer": f"{location}/citations",
                             "data": {"引用": block["citations"]}})

    for index, attachment in enumerate(raw.get("attachments") or []):
        text = attachment.get("extracted_content")
        if isinstance(text, str) and text:
            evidence.append({"kind": "file", "title": attachment.get("file_name") or "未命名附件",
                             "pointer": f"{pointer}/attachments/{index}/extracted_content",
                             "text": text})
    return evidence


def account(root: Path) -> tuple[str | None, dict[str, Any]]:
    for name in ("users.json", "user.json"):
        path = root / name
        if not path.is_file():
            continue
        raw = json.loads(path.read_bytes())
        if isinstance(raw, list):
            raw = raw[0] if len(raw) == 1 else {}
        if isinstance(raw, dict):
            return raw.get("uuid") or raw.get("id"), raw
    return None, {}


def _thread(raw: dict[str, Any], source_file: str, index: int) -> Conversation:
    pointer = f"/{index}"
    items = raw["chat_messages"]
    node_ids = {item["uuid"] for item in items}
    nodes = []
    previous = None
    notes = []
    has_edges = any("parent_message_uuid" in item for item in items)
    for position, item in enumerate(items):
        native_id = item["uuid"]
        message_pointer = f"{pointer}/chat_messages/{position}"
        text = [block["text"] for block in item.get("content", []) or []
                if block.get("type") == "text" and isinstance(block.get("text"), str)]
        if not text and isinstance(item.get("text"), str):
            text = [item["text"]]
        attachments = []
        for field in ("attachments", "files"):
            for attachment in item.get(field, []) or []:
                reference = (attachment.get("export_path") or attachment.get("file_uuid")
                             or attachment.get("file_name") or attachment.get("id"))
                if reference is not None:
                    attachments.append(("file", str(reference), attachment))
        role = item.get("sender")
        message = Message(
            native_id, message_pointer, item,
            role="user" if role == "human" else role, text="\n".join(text),
            content_type="text" if text else None,
            created=timestamp(item.get("created_at")), updated=timestamp(item.get("updated_at")),
            attachments=tuple(attachments),
        )
        parent = item.get("parent_message_uuid") if has_edges else previous
        if parent in _ROOT_UUIDS and parent not in node_ids:
            parent = None
        nodes.append(Node(native_id, message_pointer, item, parent_id=parent, message=message))
        previous = native_id
    active = raw.get("current_leaf_message_uuid")
    if not active and nodes:
        parents = {node.parent_id for node in nodes}
        leaves = [node.native_id for node in nodes if node.native_id not in parents]
        if len(leaves) == 1:
            active = leaves[0]
        elif leaves:
            notes.append(("missing_current_message", {"leaves": len(leaves)}))
    return Conversation(
        raw["uuid"], source_file, pointer, raw, tuple(nodes), active_branch(tuple(nodes), active),
        array_index=index, title=raw.get("name"), created=timestamp(raw.get("created_at")),
        updated=timestamp(raw.get("updated_at")), diagnostics=tuple(notes),
    )


def conversations(root: Path, input_file: str | None = None) -> Iterator[Conversation]:
    files = (root / input_file,) if input_file is not None else tuple(
        path for path in sorted(root.rglob("*.json"))
        if re.fullmatch(r"conversations(?:-\d+)?\.json", path.name)
    )
    if not files:
        raise DecodeError("Claude export needs the downloaded conversations ZIP or conversations.json")
    for path in files:
        data = json.loads(path.read_bytes())
        if isinstance(data, dict) and "data_files" in data:
            raise DecodeError("Claude manifest contains links; supply the downloaded conversations ZIP")
        if not isinstance(data, list):
            raise DecodeError(f"unsupported Claude conversations format: {path.name}")
        for index, raw in enumerate(data):
            yield _thread(raw, path.relative_to(root).as_posix(), index)
