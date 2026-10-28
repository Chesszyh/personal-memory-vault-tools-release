"""Presentation of exported content without changing canonical search projections."""

from __future__ import annotations

from typing import Any
import re


def clean_citations(text: str) -> str:
    return re.sub(r"\ue200(?:cite|filecite)\ue202[^\ue201]*\ue201", "", text)


def message_presentation(raw: dict[str, Any], text: str) -> dict[str, Any]:
    content = raw.get("content") or {}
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
    metadata = raw.get("metadata") or {}
    return {
        "text": clean_citations("\n\n".join(sections) if sections else text),
        "collapsed": kind in {"thoughts", "reasoning_recap"}
            or bool(metadata.get("is_visually_hidden_from_conversation")),
        "content_label": {"thoughts": "思考记录", "reasoning_recap": "思考摘要"}.get(kind, "附加记录")
    }


def document_title(path: str, raw: dict[str, Any]) -> str:
    projection = raw.get("projection") or {}
    return str(projection.get("title") or path)


def document_text(raw: dict[str, Any]) -> str:
    projection = raw.get("projection") or {}
    return str(projection.get("materialized_search_text") or projection.get("preview") or "")
