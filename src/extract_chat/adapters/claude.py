"""Normalize LogGPT's single-conversation Claude captures without replaying tools."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from extract_chat.adapters.base import ParsedSource
from extract_chat.processors.schema_diagnostics import analyze_raw_conversation


class ClaudeMessage(BaseModel):
    uuid: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    parent_message_uuid: str | None
    sender: Literal["human", "assistant"]
    created_at: datetime
    updated_at: datetime | None = None
    text: str | None = None
    content: list[dict[str, Any]] = Field(default_factory=list)
    files: list[dict[str, Any]] = Field(default_factory=list)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    index: int | None = None


class ClaudeExport(BaseModel):
    uuid: str = Field(min_length=1)
    name: str | None = None
    model: str | None = None
    created_at: datetime
    updated_at: datetime
    current_leaf_message_uuid: str
    chat_messages: list[ClaudeMessage] = Field(min_length=1)


def _epoch(value: datetime) -> float:
    return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()


def _active_path(export: ClaudeExport) -> list[ClaudeMessage]:
    """The shared processor visits every node; do not interleave regenerated replies."""
    messages = {msg.uuid: msg for msg in export.chat_messages}
    if len(messages) != len(export.chat_messages):
        raise ValueError("Duplicate Claude message ID.")
    if export.current_leaf_message_uuid not in messages:
        raise ValueError("Missing Claude conversation leaf.")
    path = []
    seen: set[str] = set()
    current = messages[export.current_leaf_message_uuid]
    while True:
        if current.uuid in seen:
            raise ValueError("Cycle in Claude message history.")
        seen.add(current.uuid)
        path.append(current)
        if current.parent_message_uuid in (None, "00000000-0000-0000-0000-000000000000"):
            break
        parent = messages.get(current.parent_message_uuid)
        if parent is None:
            # Some captures use a non-zero external root sentinel.
            if current.index == 0:
                break
            raise ValueError("Missing parent in Claude message history.")
        current = parent
    if current.index not in (None, 0):
        raise ValueError("Incomplete Claude message history.")
    return list(reversed(path))


def _attachments(msg: ClaudeMessage) -> list[dict[str, str]]:
    """Mirror the Plus v2 IDs. Paths are opaque manifest keys, never filesystem reads."""
    files: dict[str, dict[str, str]] = {}

    def file(path: Any, directory: str) -> None:
        prefix = f"/mnt/user-data/{directory}/"
        if isinstance(path, str) and path.startswith(prefix):
            name = path[len(prefix):]
            if name and "/" not in name and "\\" not in name and name.strip("."):
                files[f"claude:{path}"] = {"name": name}

    if msg.sender == "human":
        for item in msg.files:
            if item.get("path"):
                file(item["path"], "uploads")
            elif item.get("file_kind") in ("image", "document"):
                file_id = item.get("file_uuid") or item.get("uuid")
                if isinstance(file_id, str) and file_id:
                    files[f"claude:file:{file_id}"] = {"name": item.get("file_name") or file_id}
        for index, item in enumerate(msg.attachments):
            key = item.get("id") or f"{msg.uuid}:{index}"
            files[f"claude:attachment:{key}"] = {"name": item.get("file_name") or "attachment.txt"}
    else:
        for index, block in enumerate(msg.content):
            if block.get("type") == "tool_result" and block.get("name") == "present_files":
                for item in block.get("content") or []:
                    if isinstance(item, dict) and item.get("type") == "local_resource":
                        file(item.get("file_path"), "outputs")
            if block.get("type") == "tool_use" and block.get("name") == "visualize:show_widget":
                data = block.get("input")
                if isinstance(data, dict) and data.get("widget_code"):
                    title = str(data.get("title") or "widget")[:150]
                    files[f"claude:widget:{msg.uuid}:{index}"] = {"name": f"{title}.html.txt"}
    return [{"file_id": key, **item} for key, item in files.items()]


class ClaudeAdapter:
    name = "claude"

    def matches(self, raw: Any) -> bool:
        return isinstance(raw, dict) and "format" not in raw and {
            "uuid", "chat_messages", "current_leaf_message_uuid",
        }.issubset(raw)

    def parse(self, raw: Any) -> ParsedSource:
        bodies = raw.get("body_load") or {}
        pagination = raw.get("pagination") or {}
        if (bodies.get("has_older") or bodies.get("has_newer") or bodies.get("omitted_message_uuids")
                or raw.get("has_more") or raw.get("next_cursor") or pagination.get("has_more") or pagination.get("next_cursor")):
            raise ValueError("Incomplete Claude export. Download the full conversation with LogGPT and try again.")
        export = ClaudeExport.model_validate(raw)
        native = {item["uuid"]: item for item in raw["chat_messages"]}
        mapping: dict[str, Any] = {}
        previous: str | None = None
        for msg in _active_path(export):
            timestamp = _epoch(msg.created_at)
            role = "user" if msg.sender == "human" else "assistant"
            text = "\n\n".join(block["text"] for block in msg.content
                                if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip())
            text = text or msg.text or ""
            attachments = _attachments(msg)
            if msg.truncated or not (text.strip() or msg.content or attachments):
                raise ValueError("Incomplete Claude message. Download the full conversation with LogGPT and try again.")

            # Link recorded activity to this same reply using the shared native tool pipeline.
            offset = 0
            for index, block in enumerate(msg.content):
                kind = block.get("type")
                if kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                    offset += (2 if offset else 0) + len(block["text"])
                if role != "assistant" or kind not in ("tool_use", "tool_result"):
                    continue
                call = kind == "tool_use"
                uid = f"{msg.uuid}:block:{index:08d}"
                name = block.get("name") or "Claude tool"
                payload = block.get("input" if call else "content")
                body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
                mapping[uid] = {
                    "id": uid, "parent": previous, "children": [],
                    "message": {
                        "id": uid, "create_time": timestamp,
                        "author": {"role": "assistant"} if call else {"role": "tool", "name": name},
                        "recipient": name if call else None,
                        "content": {"content_type": "tool_call" if call else "tool_result", "parts": [body]},
                        "metadata": {"source": "claude", "claude_offset": offset,
                                     "tool_call_id": block.get("id" if call else "tool_use_id")},
                    },
                }
                previous = uid

            metadata = {"source": "claude", "attachments": attachments}
            if role == "assistant":
                metadata["model_slug"] = export.model
            mapping[msg.uuid] = {
                "id": msg.uuid, "parent": previous, "children": [],
                "native_source": deepcopy(native[msg.uuid]),
                "message": {
                    "id": msg.uuid, "author": {"role": role}, "create_time": timestamp,
                    "update_time": _epoch(msg.updated_at or msg.created_at),
                    "content": {"content_type": "text", "parts": [text]}, "metadata": metadata,
                },
            }
            previous = msg.uuid
        for uid, node in mapping.items():
            if node["parent"] is not None:
                mapping[node["parent"]]["children"].append(uid)
        canonical = {
            "title": export.name or "Claude conversation", "conversation_id": export.uuid,
            "conversation_origin": "claude", "default_model_slug": export.model,
            "create_time": _epoch(export.created_at), "update_time": _epoch(export.updated_at),
            "current_node": export.current_leaf_message_uuid, "mapping": mapping,
        }
        diagnostics = analyze_raw_conversation(canonical)
        canonical["source_metadata"] = {"format": "claude", "derived_mapping": "active branch with recorded tool activity"}
        return ParsedSource(self.name, canonical, diagnostics)
