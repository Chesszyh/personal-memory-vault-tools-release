"""Presentation of exported content without changing canonical search projections."""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict
import re


class MessageEvidence(TypedDict):
    kind: str
    title: str
    pointer: str
    text: NotRequired[str]
    data: NotRequired[dict[str, Any]]


def clean_citations(text: str) -> str:
    return re.sub(r"\ue200(?:cite|filecite)\ue202[^\ue201]*\ue201", "", text)


def document_title(path: str, raw: dict[str, Any]) -> str:
    projection = raw.get("projection") or {}
    return str(projection.get("title") or path)


def document_text(raw: dict[str, Any]) -> str:
    projection = raw.get("projection") or {}
    return str(projection.get("materialized_search_text") or projection.get("preview") or "")
