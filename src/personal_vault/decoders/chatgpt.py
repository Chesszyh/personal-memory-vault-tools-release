"""Decode the native ChatGPT official conversation graph."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Iterable

from personal_vault.decoded import (
    Conversation, DecodeError, Message, Node,
    canonical_json as _canonical_json, json_hash as _json_hash,
)
from personal_vault.reader_content import clean_citations


class ChatGPTImportError(DecodeError):
    """Raised when an official ChatGPT export cannot be imported safely."""


@dataclass(frozen=True, slots=True)
class _ValidatedConversation:
    native_id: str
    current_node: str
    current_branch: tuple[str, ...]
    node_count: int
    message_count: int
    warnings: tuple[tuple[str, dict[str, Any]], ...]


CONVERSATION_KNOWN_FIELDS = frozenset(
    {
        "id",
        "conversation_id",
        "title",
        "create_time",
        "update_time",
        "mapping",
        "current_node",
        "conversation_template_id",
        "gizmo_id",
        "gizmo_type",
        "is_archived",
        "is_starred",
        "is_read_only",
        "is_study_mode",
        "default_model_slug",
        "safe_urls",
        "blocked_urls",
        "moderation_results",
        "plugin_ids",
        "async_status",
        "disabled_tool_ids",
        "is_do_not_remember",
        "memory_scope",
        "context_scopes",
        "sugar_item_id",
        "sugar_item_visible",
        "pinned_time",
        "voice",
    }
)
NODE_KNOWN_FIELDS = frozenset({"id", "message", "parent", "children"})
MESSAGE_KNOWN_FIELDS = frozenset(
    {
        "id",
        "author",
        "create_time",
        "update_time",
        "content",
        "status",
        "end_turn",
        "weight",
        "metadata",
        "recipient",
        "channel",
    }
)
CONVERSATION_SHARD = re.compile(r"^conversations(?:-(\d+))?\.json$")


def _extra(value: dict[str, Any], known: frozenset[str]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if key not in known}


def _load_shards(evidence_root: Path, manifest: dict[str, Any]) -> tuple[str, ...]:
    export_manifest = evidence_root / "export_manifest.json"
    shard_names: list[str] = []
    if export_manifest.is_file():
        try:
            exported = json.loads(export_manifest.read_text(encoding="utf-8"))
            logical = exported.get("logical_files", {}).get("conversations.json", {})
            files = logical.get("files")
        except (OSError, json.JSONDecodeError, AttributeError) as error:
            raise ChatGPTImportError(f"cannot read export_manifest.json: {error}") from error
        if isinstance(files, list) and all(isinstance(item, str) for item in files):
            shard_names = list(files)
    if not shard_names:
        for entry in manifest["entries"]:
            path = entry.get("path")
            if (
                entry.get("kind") == "file"
                and isinstance(path, str)
                and CONVERSATION_SHARD.fullmatch(path)
            ):
                shard_names.append(path)

        def shard_order(name: str) -> tuple[int, int, str]:
            match = CONVERSATION_SHARD.fullmatch(name)
            assert match is not None
            suffix = match.group(1)
            return (0 if suffix is None else 1, -1 if suffix is None else int(suffix), name)

        shard_names.sort(key=shard_order)
    if not shard_names:
        raise ChatGPTImportError("no conversations JSON shards found in verified evidence")

    manifest_files = {
        entry["path"]
        for entry in manifest["entries"]
        if entry.get("kind") == "file" and isinstance(entry.get("path"), str)
    }
    for name in shard_names:
        if name not in manifest_files:
            raise ChatGPTImportError(f"conversation shard is not in evidence manifest: {name}")
        if not CONVERSATION_SHARD.fullmatch(name):
            raise ChatGPTImportError(f"invalid conversation shard path: {name}")
    if len(shard_names) != len(set(shard_names)):
        raise ChatGPTImportError("export manifest contains duplicate conversation shards")
    return tuple(shard_names)


def _validate_provider_export_manifest(
    evidence_root: Path, evidence_manifest: dict[str, Any]
) -> None:
    path = evidence_root / "export_manifest.json"
    if not path.is_file():
        return
    try:
        provider_manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ChatGPTImportError(f"cannot read export_manifest.json: {error}") from error
    if not isinstance(provider_manifest, dict):
        raise ChatGPTImportError("export_manifest.json must be an object")
    export_files = provider_manifest.get("export_files")
    logical_files = provider_manifest.get("logical_files")
    if not isinstance(export_files, list) or not isinstance(logical_files, dict):
        raise ChatGPTImportError("export_manifest.json has invalid file inventories")
    evidence_files = {
        entry["path"]: entry["size"]
        for entry in evidence_manifest["entries"]
        if entry.get("kind") == "file" and isinstance(entry.get("path"), str)
    }
    provider_files: dict[str, int] = {}
    for item in export_files:
        if not isinstance(item, dict):
            raise ChatGPTImportError("provider export file entry is invalid")
        relative = item.get("path")
        size = item.get("size_bytes")
        if not isinstance(relative, str) or not isinstance(size, int):
            raise ChatGPTImportError("provider export file entry is incomplete")
        pure = PurePosixPath(relative)
        if pure.is_absolute() or ".." in pure.parts or not pure.parts:
            raise ChatGPTImportError(f"unsafe provider export path: {relative}")
        if relative in provider_files:
            raise ChatGPTImportError(f"duplicate provider export path: {relative}")
        provider_files[relative] = size
    expected_provider_files = {
        relative: size
        for relative, size in evidence_files.items()
        if relative != "export_manifest.json"
    }
    if provider_files != expected_provider_files:
        raise ChatGPTImportError("provider export file inventory does not match evidence")
    for logical_name, logical in logical_files.items():
        if not isinstance(logical_name, str) or not isinstance(logical, dict):
            raise ChatGPTImportError("provider logical file entry is invalid")
        files = logical.get("files")
        if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
            raise ChatGPTImportError(f"provider logical file list is invalid: {logical_name}")
        if len(files) != len(set(files)) or any(item not in provider_files for item in files):
            raise ChatGPTImportError(f"provider logical file does not resolve: {logical_name}")


def _validate_conversation(raw: Any, source_file: str, array_index: int) -> _ValidatedConversation:
    location = f"{source_file}[{array_index}]"
    if not isinstance(raw, dict):
        raise ChatGPTImportError(f"conversation is not an object: {location}")
    conversation_id = raw.get("id")
    if not isinstance(conversation_id, str) or not conversation_id:
        raise ChatGPTImportError(f"conversation has no native id: {location}")
    alternate_id = raw.get("conversation_id")
    if alternate_id is not None and alternate_id != conversation_id:
        raise ChatGPTImportError(f"conversation id mismatch: {conversation_id}")
    mapping = raw.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise ChatGPTImportError(f"conversation mapping is empty or invalid: {conversation_id}")
    current_node = raw.get("current_node")
    if not isinstance(current_node, str) or current_node not in mapping:
        raise ChatGPTImportError(f"current_node does not resolve: {conversation_id}")

    parents: dict[str, str | None] = {}
    messages = 0
    warnings: list[tuple[str, dict[str, Any]]] = []
    for mapping_key, node in mapping.items():
        if not isinstance(mapping_key, str) or not isinstance(node, dict):
            raise ChatGPTImportError(f"invalid mapping entry: {conversation_id}")
        if node.get("id") != mapping_key:
            raise ChatGPTImportError(f"node id mismatch: {conversation_id}/{mapping_key}")
        parent = node.get("parent")
        if parent is not None and (not isinstance(parent, str) or parent not in mapping):
            raise ChatGPTImportError(f"parent does not resolve: {conversation_id}/{mapping_key}")
        parents[mapping_key] = parent
        message = node.get("message")
        if message is not None:
            if not isinstance(message, dict) or message.get("id") != mapping_key:
                raise ChatGPTImportError(f"message id mismatch: {conversation_id}/{mapping_key}")
            messages += 1
        if "children" in node:
            children = node["children"]
            if not isinstance(children, list):
                raise ChatGPTImportError(
                    f"node children are invalid: {conversation_id}/{mapping_key}"
                )
            for child in children:
                if not isinstance(child, str) or child not in mapping:
                    warnings.append(("child_does_not_resolve", {"node_id": mapping_key}))
                elif mapping[child].get("parent") != mapping_key:
                    warnings.append(("child_parent_disagreement", {"node_id": mapping_key}))

    checked: set[str] = set()
    for node_id in mapping:
        ancestry: set[str] = set()
        ancestor: str | None = node_id
        while ancestor is not None and ancestor not in checked:
            if ancestor in ancestry:
                raise ChatGPTImportError(f"cycle in conversation graph: {conversation_id}")
            ancestry.add(ancestor)
            ancestor = parents[ancestor]
        checked.update(ancestry)

    roots = tuple(node_id for node_id, parent in parents.items() if parent is None)
    if len(roots) != 1:
        warnings.append(("root_count_anomaly", {"root_count": len(roots)}))
    current_children = sum(parent == current_node for parent in parents.values())
    if current_children:
        warnings.append(
            ("current_node_not_leaf", {"derived_child_count": current_children})
        )

    branch_reversed: list[str] = []
    cursor: str | None = current_node
    while cursor is not None:
        branch_reversed.append(cursor)
        cursor = parents[cursor]
    return _ValidatedConversation(
        native_id=conversation_id,
        current_node=current_node,
        current_branch=tuple(reversed(branch_reversed)),
        node_count=len(mapping),
        message_count=messages,
        warnings=tuple(warnings),
    )


def _write_staging_ndjson(
    *,
    evidence_root: Path,
    shard_names: Iterable[str],
    temporary_file: BinaryIO | None,
    source_context: dict[str, str] | None = None,
) -> tuple[int, int, int, int]:
    seen_conversations: dict[str, str] = {}
    conversations = nodes = messages = warnings = 0
    for shard_name in shard_names:
        try:
            with (evidence_root / shard_name).open("r", encoding="utf-8") as handle:
                shard = json.load(handle)
        except (OSError, json.JSONDecodeError) as error:
            raise ChatGPTImportError(f"cannot read conversation shard {shard_name}: {error}") from error
        if not isinstance(shard, list):
            raise ChatGPTImportError(f"conversation shard is not an array: {shard_name}")
        for array_index, raw in enumerate(shard):
            validated = _validate_conversation(raw, shard_name, array_index)
            raw_sha256 = _json_hash(raw)
            prior = seen_conversations.get(validated.native_id)
            if prior is not None:
                detail = "different payload" if prior != raw_sha256 else "duplicate payload"
                raise ChatGPTImportError(
                    f"duplicate conversation native id ({detail}): {validated.native_id}"
                )
            seen_conversations[validated.native_id] = raw_sha256
            envelope = {
                "schema_version": 2,
                "record_type": "chatgpt_official_conversation",
                "native_id": validated.native_id,
                "raw_sha256": raw_sha256,
                "provenance": {
                    **(source_context or {}),
                    "source_file": shard_name,
                    "array_index": array_index,
                },
                "raw": raw,
            }
            if temporary_file is not None:
                temporary_file.write(_canonical_json(envelope).encode("utf-8"))
                temporary_file.write(b"\n")
            conversations += 1
            nodes += validated.node_count
            messages += validated.message_count
            warnings += len(validated.warnings)
    if temporary_file is not None:
        temporary_file.flush()
        os.fsync(temporary_file.fileno())
    return conversations, nodes, messages, warnings


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if not isinstance(content, dict):
        return ""
    fragments: list[str] = []
    text = content.get("text")
    if isinstance(text, str):
        fragments.append(text)
    parts = content.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, str):
                fragments.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                fragments.append(part["text"])
    return "\n".join(fragments)


def _extract_message_asset_references(
    message: dict[str, Any],
) -> tuple[tuple[str, str, dict[str, Any]], ...]:
    references: list[tuple[str, str, dict[str, Any]]] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                item_path = f"{path}.{key}"
                if key.endswith("asset_pointer"):
                    if isinstance(item, str):
                        references.append((key, item, {"path": item_path, "value": item}))
                        continue
                    if isinstance(item, dict) and isinstance(item.get("asset_pointer"), str):
                        references.append(
                            (key, item["asset_pointer"], {"path": item_path, "value": item})
                        )
                        continue
                if key == "frames_asset_pointers" and isinstance(item, list):
                    for index, pointer in enumerate(item):
                        if isinstance(pointer, str):
                            references.append(
                                (
                                    "frames_asset_pointer",
                                    pointer,
                                    {"path": f"{item_path}[{index}]", "value": pointer},
                                )
                            )
                    continue
                if key == "asset_pointer_links" and isinstance(item, list):
                    for index, pointer in enumerate(item):
                        if isinstance(pointer, str):
                            references.append(
                                (
                                    "asset_pointer_link",
                                    pointer,
                                    {"path": f"{item_path}[{index}]", "value": pointer},
                                )
                            )
                    continue
                walk(item, item_path)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")

    walk(message.get("content"), "content")
    metadata = message.get("metadata")
    if isinstance(metadata, dict):
        walk(metadata.get("content_references"), "metadata.content_references")
    attachments = metadata.get("attachments") if isinstance(metadata, dict) else None
    if isinstance(attachments, list):
        for index, attachment in enumerate(attachments):
            if not isinstance(attachment, dict):
                continue
            key = "file_id" if isinstance(attachment.get("file_id"), str) else "id"
            reference = attachment.get(key)
            if isinstance(reference, str):
                references.append(
                    (
                        f"attachment_{key}",
                        reference,
                        {"path": f"metadata.attachments[{index}]", "value": attachment},
                    )
                )
    return tuple(references)


def _json_pointer_component(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def message_columns(message: dict[str, Any]) -> tuple:
    author = message.get("author") if isinstance(message.get("author"), dict) else {}
    content = message.get("content") if isinstance(message.get("content"), dict) else {}
    return (author.get("role"), author.get("name"), content.get("content_type"),
            message.get("create_time"), message.get("update_time"), message.get("status"),
            message.get("recipient"))


def decode_chatgpt_conversation(raw: Any, source_file: str, index: int) -> Conversation:
    graph = _validate_conversation(raw, source_file, index)
    pointer = f"/{index}"
    nodes = []
    for native_id, node in raw["mapping"].items():
        node_pointer = f"{pointer}/mapping/{_json_pointer_component(native_id)}"
        message = node.get("message")
        decoded_message = None
        if message is not None:
            role, name, kind, created, updated, status, recipient = message_columns(message)
            decoded_message = Message(
                native_id=message["id"], pointer=f"{node_pointer}/message",
                raw=message, extra=_extra(message, MESSAGE_KNOWN_FIELDS),
                role=role, author=name, content_type=kind, text=_message_text(message),
                created=created, updated=updated, status=status, recipient=recipient,
                attachments=tuple(_extract_message_asset_references(message)),
            )
        nodes.append(Node(
            native_id=native_id, pointer=node_pointer, raw=node,
            extra=_extra(node, NODE_KNOWN_FIELDS),
            parent_id=node.get("parent"), children=node.get("children"),
            message=decoded_message,
        ))
    return Conversation(
        native_id=graph.native_id, source_file=source_file, pointer=pointer,
        array_index=index, raw=raw, extra=_extra(raw, CONVERSATION_KNOWN_FIELDS),
        title=raw.get("title"), created=raw.get("create_time"), updated=raw.get("update_time"),
        nodes=tuple(nodes), branch=graph.current_branch, diagnostics=graph.warnings,
    )


def account(root: Path) -> tuple[str | None, dict[str, Any]]:
    path = root / "user.json"
    if path.is_file():
        raw = json.loads(path.read_bytes())
        return raw.get("id"), raw
    return None, {}


def conversations(root: Path, input_file: str | None = None) -> Iterator[Conversation]:
    if input_file is not None:
        names = (input_file,)
    else:
        entries = [{"path": item.name, "kind": "file"} for item in root.iterdir()
                   if item.is_file() and not item.is_symlink()]
        names = _load_shards(root, {"entries": entries})
    for name in names:
        shard = json.loads((root / name).read_bytes())
        if not isinstance(shard, list):
            raise ChatGPTImportError(f"conversation shard is not an array: {name}")
        for index, raw in enumerate(shard):
            yield decode_chatgpt_conversation(raw, name, index)


def message_presentation(raw: dict[str, Any], text: str) -> dict[str, Any]:
    content = raw.get("content")
    if not isinstance(content, dict):
        content = {}
    kind = content.get("content_type")
    sections = []
    if kind == "thoughts":
        for thought in content.get("thoughts", []):
            if isinstance(thought, dict):
                summary = thought.get("summary")
                body = thought.get("content")
                sections.append("\n\n".join(value for value in (summary, body)
                    if isinstance(value, str) and value))
    elif kind == "reasoning_recap" and isinstance(content.get("content"), str):
        sections.append(content["content"])
    metadata = raw.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    return {
        "text": clean_citations("\n\n".join(sections) if sections else text),
        "collapsed": kind in {"thoughts", "reasoning_recap"}
            or bool(metadata.get("is_visually_hidden_from_conversation")),
        "content_label": {"thoughts": "思考记录", "reasoning_recap": "思考摘要"}.get(kind, "附加记录")
    }


def message_model(raw: Any) -> str | None:
    if not isinstance(raw, dict):
        return None
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    for value in (
        metadata.get("model_slug"),
        metadata.get("model_name"),
        raw.get("model_slug"),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None




PROJECT_ID_SQL = """coalesce(json_extract(cv.raw_json,'$.project_id'),json_extract(cv.raw_json,'$.project.id'),
            CASE WHEN json_extract(cv.raw_json,'$.conversation_template_id') LIKE 'g-p-%'
                 THEN json_extract(cv.raw_json,'$.conversation_template_id') END,
            CASE WHEN json_extract(cv.raw_json,'$.gizmo_type')='project' THEN json_extract(cv.raw_json,'$.gizmo_id') END)"""
PROJECT_NAME_SQL = "coalesce(json_extract(cv.raw_json,'$.project_name'),json_extract(cv.raw_json,'$.project.name'))"
SHARED_CONVERSATION_ID_SQL = "json_extract(share.raw_json,'$.conversation_id')"
