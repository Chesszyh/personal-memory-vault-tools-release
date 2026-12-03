"""Standalone decoding of a local provider export."""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any, TextIO

from personal_vault.decoded import Conversation, DecodeError, canonical_json
from personal_vault.decoders import chatgpt, claude, deepseek

DECODERS = {"chatgpt": chatgpt, "claude": claude, "deepseek": deepseek}
DECODE_SCHEMA = "pmv.decoded-conversation.v1"


def _materialize_zip(path: Path, root: Path, *, data_only: bool) -> None:
    with zipfile.ZipFile(path) as archive:
        seen = set()
        for member in archive.infolist():
            relative = PurePosixPath(member.filename)
            mode = member.external_attr >> 16
            if (relative.is_absolute() or ".." in relative.parts or "\\" in member.filename
                    or not relative.parts or stat.S_ISLNK(mode) or relative in seen):
                raise DecodeError("unsafe or duplicate ZIP entry")
            seen.add(relative)
            target = root.joinpath(*relative.parts)
            if member.is_dir():
                if not data_only:
                    target.mkdir(parents=True, exist_ok=True)
            elif not data_only or target.suffix.lower() in {".json", ".csv"}:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)


@contextmanager
def export_tree(path: Path, *, staging: Path | None = None) -> Iterator[tuple[Path, str | None]]:
    path = path.expanduser().resolve(strict=True)
    if path.is_dir() and staging is None:
        yield path, None
        return
    with tempfile.TemporaryDirectory(prefix="provider-", dir=staging) as directory:
        root = Path(directory) / "raw"
        if path.is_dir():
            shutil.copytree(path, root, symlinks=True)
            yield root, None
        elif zipfile.is_zipfile(path):
            root.mkdir()
            _materialize_zip(path, root, data_only=staging is None)
            yield root, None
        elif path.is_file() and path.suffix.lower() in {".json", ".csv"}:
            root.mkdir()
            shutil.copyfile(path, root / path.name)
            yield root, path.name
        else:
            raise DecodeError("supply a ZIP, JSON, CSV or an extracted export directory")


def identity(provider: str, root: Path, requested: str | None) -> tuple[str | None, dict[str, Any]]:
    try:
        native_id, raw = DECODERS[provider].account(root)
    except (AttributeError, TypeError, json.JSONDecodeError) as error:
        raise DecodeError(f"invalid {provider} account data") from error
    if requested is not None:
        if not requested or any(char.isspace() or ord(char) < 32 for char in requested):
            raise DecodeError("account scope must be non-empty and contain no whitespace")
        return requested, raw
    if native_id:
        return "account-" + hashlib.sha256(str(native_id).encode()).hexdigest()[:24], raw
    return None, raw


def decode_conversations(provider: str, root: Path, input_file: str | None) -> Iterator[Conversation]:
    seen = set()
    try:
        for conversation in DECODERS[provider].conversations(root, input_file):
            native_id = conversation.native_id
            if not isinstance(native_id, str) or not native_id or native_id in seen:
                raise DecodeError("missing or duplicate conversation ID")
            seen.add(native_id)
            yield conversation
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise DecodeError(f"invalid {provider} conversation data: {error}") from error


def conversation_record(conversation: Conversation) -> dict[str, Any]:
    return {"record_type": "conversation", **asdict(conversation)}


def write_record(stream: TextIO, record: dict[str, Any]) -> None:
    stream.write(canonical_json(record))
    stream.write("\n")


def write_header(stream: TextIO, *, provider: str, scope: str | None,
                 account_raw: dict[str, Any], captured_at: str | None, snapshot_key: str | None) -> None:
    write_record(stream, {
        "record_type": "export", "schema": DECODE_SCHEMA, "provider": provider,
        "identity_scope": scope, "account": account_raw,
        "captured_at": captured_at, "snapshot_key": snapshot_key,
        "diagnostics": [] if scope else [{"code": "missing_account_identity"}],
    })


def decode_export(provider: str, path: Path, stream: TextIO, *, scope: str | None = None) -> int:
    with export_tree(path) as (root, input_file):
        scope, raw = identity(provider, root, scope)
        write_header(stream, provider=provider, scope=scope, account_raw=raw,
                     captured_at=None, snapshot_key=None)
        conversations = 0
        for conversation in decode_conversations(provider, root, input_file):
            write_record(stream, conversation_record(conversation))
            conversations += 1
        return conversations
