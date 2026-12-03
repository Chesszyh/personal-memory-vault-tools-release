"""Provider-neutral conversation data passed to the canonical archive writer."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


class DecodeError(RuntimeError):
    """The input could not be interpreted as a supported export."""


@dataclass(frozen=True, slots=True)
class Message:
    native_id: str
    pointer: str
    raw: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)
    role: str | None = None
    author: str | None = None
    content_type: str | None = None
    text: str = ""
    created: float | None = None
    updated: float | None = None
    status: str | None = None
    recipient: str | None = None
    attachments: tuple[tuple[str, str, dict[str, Any]], ...] = ()


@dataclass(frozen=True, slots=True)
class Node:
    native_id: str
    pointer: str
    raw: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)
    parent_id: str | None = None
    children: list[str] | None = None
    message: Message | None = None


@dataclass(frozen=True, slots=True)
class Conversation:
    native_id: str
    source_file: str
    pointer: str
    raw: dict[str, Any]
    nodes: tuple[Node, ...]
    branch: tuple[str, ...]
    array_index: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    created: float | None = None
    updated: float | None = None
    diagnostics: tuple[tuple[str, dict[str, Any]], ...] = ()


def timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    parsed = datetime.fromisoformat(value)
    return parsed.timestamp() if parsed.utcoffset() is not None else None


def active_branch(nodes: tuple[Node, ...], leaf: str | None) -> tuple[str, ...]:
    parents = {node.native_id: node.parent_id for node in nodes}
    if len(parents) != len(nodes):
        raise DecodeError("duplicate node ID")
    checked: set[str] = set()
    for native_id in parents:
        seen: set[str] = set()
        cursor = native_id
        while cursor is not None and cursor not in checked:
            if cursor not in parents or cursor in seen:
                raise DecodeError("unresolved parent or cycle in conversation graph")
            seen.add(cursor)
            cursor = parents[cursor]
        checked.update(seen)
    branch = []
    while leaf is not None:
        if leaf not in parents:
            raise DecodeError("current message does not resolve")
        branch.append(leaf)
        leaf = parents[leaf]
    return tuple(reversed(branch))


def conversation_from_record(record: dict[str, Any]) -> Conversation:
    fields = dict(record)
    del fields["record_type"]
    nodes = []
    for node in fields.pop("nodes"):
        message = node["message"]
        nodes.append(Node(**{**node, "message": Message(**message) if message is not None else None}))
    return Conversation(nodes=tuple(nodes), **fields)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def json_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
