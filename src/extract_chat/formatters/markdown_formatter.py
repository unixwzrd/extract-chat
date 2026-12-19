"""Markdown formatter for typed conversation render documents."""

from __future__ import annotations

from html import escape
from pathlib import Path
import re
from typing import Any

from extract_chat.formatters.base import BaseFormatter, FormattingError
from extract_chat.formatters.activity_details import JSON_DISPLAY_LABELS, render_activity_details, render_context_citations, render_image_generation
from extract_chat.formatters.turn_index import render_turn_index, turn_anchors
from extract_chat.formatters.display_links import clean_markdown_links, group_artifacts, is_image_artifact, partition_media_items, render_local_upload, render_related_links, render_unavailable_artifact
from extract_chat.formatters.widget_previews import preview_markdown_widgets, replace_memory_placeholder
from extract_chat.processors.reference_processing.reference_utils import (
    build_reference_payload,
    escape_reference_text,
    format_apa_reference_entry,
    format_reference_excerpt,
    replace_inline_citation_markers,
)
from extract_chat.schemas.render_models import (
    MediaItem,
    RenderDocument,
    RenderTurn,
    ToolActivityItem,
)


class MarkdownFormatter(BaseFormatter):
    """Render conversation logs to Markdown."""

    def _normalize_text(self, text: str) -> str:
        # Unicode cleanup trims trailing spaces. Encode intentional CommonMark
        # hard breaks in their equivalent backslash form first, outside code.
        protected = clean_markdown_links(text, transform=lambda span: re.sub(r" {2,}(?=\r?\n)", lambda match: "\\", span))
        return super()._normalize_text(protected)

    def get_file_extension(self) -> str:
        return "md"

    def get_mime_type(self) -> str:
        return "text/markdown"

    def format_document(self, document: Any) -> str:
        return self.format_conversation(document)

    def format_conversation(self, conversation: Any) -> str:
        try:
            document = self._coerce_document(conversation)
            turns = self._transcript_turns(document)
            lines: list[str] = []

            metadata = document.get_metadata()
            title = metadata.get("title")
            if title:
                lines.append(f"# {title}")
                lines.append("")

            if metadata.get("conversation_id"):
                lines.append(f"**Conversation ID:** {metadata['conversation_id']}")
                lines.append("")

            if metadata.get("create_time"):
                lines.append(
                    f"**Created:** {self._format_timestamp(metadata['create_time'])}"
                )
            if metadata.get("update_time"):
                lines.append(
                    f"**Last Update:** {self._format_timestamp(metadata['update_time'])}"
                )
            if metadata.get("create_time") or metadata.get("update_time"):
                lines.append("")
            if metadata.get("default_model_slug"):
                lines.append(f"**Default Model:** {metadata['default_model_slug']}")
                lines.append("")
            if self.show_activity and any(turn.tools_used for turn in document.turns):
                lines.extend([f"**Tool JSON:** {JSON_DISPLAY_LABELS[self.config.get('tool_json', 'readable')]}", ""])

            lines.append("---")
            lines.append("")
            if self.config.get("turn_index"):
                lines.extend([render_turn_index(turns, self._format_timestamp, html=False), ""])

            if document.system_context:
                lines.append("## System Context")
                lines.append("")
                for entry in document.system_context:
                    lines.append(f"### {entry.title}")
                    lines.append("")
                    lines.append(entry.content)
                    lines.append("")
                lines.append("---")
                lines.append("")

            lines.append("## Conversation")
            lines.append("")

            for turn in turns:
                lines.extend(self._render_turn(turn))

            return self._normalize_text(clean_markdown_links("\n".join(lines).rstrip() + "\n"))
        except Exception as exc:
            raise FormattingError(
                f"Failed to format conversation: {exc}", self
            ) from exc

    def _coerce_document(self, conversation: Any) -> RenderDocument:
        if isinstance(conversation, RenderDocument):
            return conversation
        if isinstance(conversation, dict) and "content_blocks" in conversation:
            return self._legacy_document_from_blocks(
                conversation.get("content_blocks") or []
            )
        if hasattr(conversation, "model_dump"):
            return RenderDocument.model_validate(conversation.model_dump())
        return RenderDocument.model_validate(conversation)

    def _legacy_document_from_blocks(
        self, blocks: list[dict[str, Any]]
    ) -> RenderDocument:
        document = RenderDocument()
        for block in blocks:
            block_type = block.get("type")
            metadata = block.get("metadata", {}) or {}
            if block_type == "conversation_context":
                document.system_context.append(
                    {
                        "title": metadata.get("title", "Context"),
                        "content": str(block.get("content") or ""),
                        "turn_id": metadata.get("turn_id"),
                        "timestamp": metadata.get("timestamp"),
                    }
                )
            elif block_type == "internal_dialogue":
                content = block.get("content") or {}
                document.turns.append(
                    RenderTurn(
                        role="assistant",
                        turn_id=str(metadata.get("turn_id") or "legacy"),
                        timestamp=metadata.get("timestamp"),
                        metadata={"activity_only": True} if not self.show_activity else {},
                        tools_used=[
                            ToolActivityItem(
                                category="internal",
                                title="Tools Used",
                                timestamp=metadata.get("timestamp"),
                                turn_id=metadata.get("turn_id"),
                                content_type=content.get("content_type"),
                                content=content.get("text", ""),
                                metadata={
                                    **metadata,
                                    "search_queries": content.get("search_queries", []),
                                    "search_result_groups": content.get(
                                        "search_result_groups", []
                                    ),
                                },
                            )
                        ],
                    )
                )
            elif block_type in {"assistant", "user", "system"}:
                document.turns.append(
                    RenderTurn(
                        role=block_type,
                        turn_id=str(metadata.get("turn_id") or "legacy"),
                        timestamp=metadata.get("timestamp"),
                        content=str(block.get("content") or ""),
                        metadata=metadata,
                        references_table=block.get("references_table"),
                    )
                )
        return document

    def _render_turn(self, turn: RenderTurn) -> list[str]:
        title = ("Exported activity" if self.show_activity else "Artifacts") if turn.metadata.get("activity_only") else turn.role.title()
        lines = [turn_anchors(turn), f"### {title}", "", f"**Turn:** {turn.turn_id}", ""]
        if turn.timestamp is not None:
            lines.append(f"**Time:** {self._format_timestamp(turn.timestamp)}")
        lines.append("")
        if turn.role == "assistant" and turn.metadata.get("model_slug"):
            lines.extend([f'**Model:** {escape(str(turn.metadata["model_slug"]))}', ""])
        if turn.metadata.get("context_citations"):
            lines.extend([render_context_citations(turn.metadata["context_citations"], html=False), ""])

        if self.show_activity and turn.role == "assistant" and turn.tools_used:
            lines.append(self._render_tools_used(turn.tools_used))
            lines.append("")

        artifacts, links = partition_media_items(turn.media_items, turn.references_table)
        uploads, previews, other = group_artifacts(artifacts, turn.role)
        leading = [item for item in previews if item.metadata.get("preview_before_answer")]
        if leading:
            lines.extend([self._render_media(leading, inline=True), ""])

        content = turn.content or ""
        if turn.role == "assistant" and turn.references_table:
            refs = turn.references_table.get("references", [])
            if refs:
                content = replace_inline_citation_markers(content, refs)
        if content.strip():
            if turn.role == "assistant":
                content = preview_markdown_widgets(
                    replace_memory_placeholder(content, has_context_citations=bool(turn.metadata.get("context_citations"))),
                    include_source=self.show_activity,
                )
            lines.append(content.strip())
            lines.append("")

        if turn.role == "assistant" and turn.references_table:
            rendered_references = self._render_reference_details(turn)
            if rendered_references:
                lines.append(rendered_references)
                lines.append("")

        trailing = [item for item in previews if not item.metadata.get("preview_before_answer")]
        if trailing:
            lines.extend([self._render_media(trailing, inline=True), ""])
        if uploads:
            lines.append(self._render_media(uploads, uploaded=True))
            lines.append("")
        if other:
            lines.append(self._render_media(other))
            lines.append("")
        if links:
            lines.append(render_related_links(links))
            lines.append("")

        return lines

    def render_turn(self, turn: RenderTurn) -> str:
        """Render one complete turn for chunking and other structured exports."""

        return self._normalize_text(clean_markdown_links("\n".join(self._render_turn(turn)).rstrip() + "\n"))

    def _render_tools_used(self, tools: list[ToolActivityItem]) -> str:
        return render_activity_details(tools, html=False, json_mode=self.config.get("tool_json", "readable"), format_time=self._format_timestamp)

    def _render_media(self, media_items: list[MediaItem], *, inline: bool = False, uploaded: bool = False) -> str:
        lines = ['<div class="artifact-list">', ""] if inline else [
            "<details open>" if uploaded else "<details>",
            "<summary>Uploaded files</summary>" if uploaded else "<summary>Artifacts</summary>",
            "",
        ]
        for item in media_items:
            if item.metadata.get("unavailable_reason"):
                lines.append(render_unavailable_artifact(item))
                continue
            local_path = item.metadata.get("local_path")
            original_url = item.metadata.get("original_url")
            canonical_id = item.metadata.get("canonical_id")
            mime_type = str(item.metadata.get("mime_type") or "").lower()
            suffix = Path(item.url or "").suffix.lower()
            table_rows = item.metadata.get("table_rows")
            if uploaded and item.url and local_path:
                lines.extend([render_local_upload(item, item.url), ""])
                if isinstance(table_rows, list) and table_rows:
                    lines.extend(self._render_artifact_table(table_rows))
                    lines.append("")
                continue
            kind = suffix[1:].upper() + " preview" if table_rows and suffix in {".csv", ".tsv"} else item.kind
            lines.extend([f"**{kind}**", ""])
            if item.url and local_path:
                if item.metadata.get("preview_in_content"):
                    lines.append(f"- Local: [{item.label}]({item.url})")
                elif isinstance(table_rows, list) and table_rows:
                    lines.extend(self._render_artifact_table(table_rows))
                    lines.append("")
                    lines.append(f"- Download original: [{item.label}]({item.url})")
                elif is_image_artifact(item.url, mime_type):
                    lines.append(f"![{item.label}]({item.url})")
                    lines.append(f"- Download image: [{item.label}]({item.url})")
                elif mime_type.startswith("audio/") or suffix in {
                    ".mp3",
                    ".wav",
                    ".m4a",
                    ".aac",
                    ".flac",
                    ".ogg",
                }:
                    lines.append(
                        f'<audio controls src="{escape(item.url, quote=True)}">[{item.label}]({item.url})</audio>'
                    )
                    lines.append(f"- Download audio: [{item.label}]({item.url})")
                elif mime_type.startswith("video/") or suffix in {
                    ".mp4",
                    ".mov",
                    ".webm",
                }:
                    lines.append(
                        f'<video controls src="{escape(item.url, quote=True)}">[{item.label}]({item.url})</video>'
                    )
                    lines.append(f"- Download video: [{item.label}]({item.url})")
                else:
                    lines.append(f"- Local: [{item.label}]({item.url})")
                if canonical_id:
                    lines.append(f"- File ID: `{canonical_id}`")
                if original_url:
                    lines.append(f"- Remote: `{original_url}`")
            elif item.url:
                label = escape_reference_text(item.label, html=False) if item.kind == "Image search result" else item.label
                lines.append(f"- Link: [{label}]({item.url})")
            else:
                lines.append(f"- Value: `{item.label}`")
            if self.show_activity and item.metadata.get("image_generation"):
                lines.append(render_image_generation(item.metadata["image_generation"], html=False))
            lines.append("")
        lines.append("</div>" if inline else "</details>")
        return "\n".join(lines).strip()

    def _render_artifact_table(self, rows: list[list[str]]) -> list[str]:
        width = max(len(row) for row in rows)
        padded = [list(row) + [""] * (width - len(row)) for row in rows]

        def cell(value: str) -> str:
            escaped = escape(str(value)).encode("ascii", "xmlcharrefreplace").decode("ascii")
            return re.sub(r"([\\|`*_\[\]~])", r"\\\1", escaped).replace("\n", "<br>")

        lines = ["| " + " | ".join(cell(value) for value in padded[0]) + " |"]
        lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
        lines.extend(
            "| " + " | ".join(cell(value) for value in row) + " |" for row in padded[1:]
        )
        return lines

    def _render_reference_details(self, turn: RenderTurn) -> str:
        payload = build_reference_payload(
            [
                {
                    "type": "assistant",
                    "references_table": turn.references_table or {},
                    "metadata": {
                        "reference_turn_number": turn.metadata.get(
                            "reference_turn_number"
                        )
                    },
                }
            ]
        )
        groups = payload.get("groups", [])
        if not groups:
            return ""

        lines = ["<details>", "<summary>References</summary>", ""]
        for index, group in enumerate(groups, start=1):
            meta = group.get("meta") or {}
            occurrences = group.get("occurrences") or []
            anchors = " ".join(
                f'<a id="ref-target-{occ.get("unique_id")}"></a>'
                for occ in occurrences
                if occ.get("unique_id")
            )
            seq = meta.get("seq") or index
            citation = format_apa_reference_entry(meta, html=False, style=self.config.get("reference_style", "apa"))
            backlinks = [
                f"[{occ.get('backlink_label')}^](#ref-source-{occ.get('unique_id')})"
                for occ in occurrences
                if occ.get("unique_id") and occ.get("backlink_label")
            ]
            line = f"- Ref {seq}. {citation}"
            if backlinks:
                line = f"{line} {', '.join(backlinks)}"
            if excerpt := format_reference_excerpt(meta, html=False):
                line = f"{line}{excerpt}"
            if anchors:
                line = f"{anchors} {line}"
            lines.append(line.strip())
            lines.append("")
        lines.append("</details>")
        return "\n".join(lines).strip()

    def _generate_global_references_section(
        self, conversation_blocks: list[dict[str, Any]]
    ) -> str:
        payload = build_reference_payload(conversation_blocks)
        groups = payload.get("groups", [])
        if not groups:
            return ""
        lines = ["## References", ""]
        for index, group in enumerate(groups, start=1):
            meta = group.get("meta") or {}
            occurrences = group.get("occurrences") or []
            anchors = " ".join(
                f'<a id="ref-target-{occ.get("unique_id")}"></a>'
                for occ in occurrences
                if occ.get("unique_id")
            )
            seq = meta.get("seq") or index
            citation = format_apa_reference_entry(meta, html=False, style=self.config.get("reference_style", "apa"))
            backlinks = [
                f"[{occ.get('backlink_label')}^](#ref-source-{occ.get('unique_id')})"
                for occ in occurrences
                if occ.get("unique_id") and occ.get("backlink_label")
            ]
            line = f"- Ref {seq}. {citation}"
            if backlinks:
                line = f"{line} {', '.join(backlinks)}"
            if anchors:
                line = f"{anchors} {line}"
            lines.append(line)
            lines.append("")
        return "\n".join(lines).strip()
