"""HTML formatter for typed conversation render documents."""

from __future__ import annotations

from html import escape
from pathlib import Path
import re
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.token import Token

from extract_chat.css_manager import create_inline_css_style, get_css_content
from extract_chat.formatters.base import BaseFormatter, FormattingError
from extract_chat.formatters.chart_previews import CHART_SCRIPT, chart_library
from extract_chat.formatters.claude_charts import CHART_MARKER, THRESHOLD_SCRIPT, render_claude_charts
from extract_chat.formatters.math_rendering import use_math_rendering
from extract_chat.formatters.reading_view import ReadingNavigation, reading_header
from extract_chat.formatters.quadratic_preview import CONTROLS as QUADRATIC_CONTROLS, QUADRATIC_SCRIPT
from extract_chat.formatters.activity_details import JSON_DISPLAY_LABELS, render_activity_details, render_context_citations, render_image_generation
from extract_chat.formatters.turn_index import render_turn_index, turn_anchors
from extract_chat.i18n import resolve_language, tr
from extract_chat.formatters.attachment_viewer import STYLE as ATTACHMENT_STYLE, attachment_card, viewer_markup
from extract_chat.formatters.table_preview import render_table_preview
from extract_chat.formatters.display_links import clean_html_links, partition_media_items, render_related_links, render_unavailable_artifact
from extract_chat.formatters.widget_previews import replace_memory_placeholder, use_widget_rule
from extract_chat.processors.reference_processing.reference_utils import (
    build_reference_payload,
    format_apa_reference_entry,
    format_reference_excerpt,
    image_proxy_purpose,
    replace_inline_citation_markers,
)
from extract_chat.schemas.render_models import (
    MediaItem,
    RenderDocument,
    RenderTurn,
    ToolActivityItem,
)

_CITATION_TAG = re.compile(r'(?:<sup id="ref-source-[\w-]+">|<a (?:id="ref-source-[\w-]+"|href="#ref-target-[\w-]+")>|</(?:a|sup)>)')
_CITATION_BLOCK = re.compile(rf"(?:{_CITATION_TAG.pattern}|\[\d+\]|[\s,])+\Z")


# Some browsers scroll to a fragment before revealing a closed disclosure.
# Retain ordinary anchors for history, copy-link and script-free readers.
_REFERENCE_NAVIGATION = """<script>
(() => {
  function reveal(hash) {
    if (!hash.startsWith('#ref-target-') && hash !== '#view-references') return;
    const target = document.getElementById(hash.slice(1));
    if (!target) return;
    const details = target.closest('details.references') || target.querySelector('details.references');
    if (details && !details.open) {
      details.open = true;
      target.scrollIntoView({block: 'start'});
    }
  }
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href^="#ref-target-"],a[href="#view-references"]');
    if (link) reveal(link.hash);
  });
  window.addEventListener('hashchange', () => reveal(location.hash));
  reveal(location.hash);
})();
</script>"""


def _citation_html(tokens: list[Token], index: int, options: Any, env: Any) -> str:
    """Allow generated citation tags, not executable HTML from a transcript."""
    content = tokens[index].content
    return content if _CITATION_TAG.fullmatch(content) else escape(content)


def _raw_html_block(tokens: list[Token], index: int, options: Any, env: Any) -> str:
    content = tokens[index].content
    return content if _CITATION_BLOCK.fullmatch(content) else f"<pre><code>{escape(content)}</code></pre>\n"


class HTMLFormatter(BaseFormatter):
    """Render conversation logs to standalone HTML."""

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.css_file = self.config.get("css_file")
        self._markdown = use_math_rendering(use_widget_rule(MarkdownIt("commonmark", {"html": True}).enable("table")))
        self._markdown.renderer.rules["html_inline"] = _citation_html
        self._markdown.renderer.rules["html_block"] = _raw_html_block
        render_image = self._markdown.renderer.rules["image"]

        def render_inline_image(tokens, index, options, env):
            token = tokens[index]
            src = token.attrGet("src") or ""
            thumbnail = image_proxy_purpose(src) == "inline" or "/cached-images/" in src
            if src.lower().startswith(("https://", "http://")):
                token.attrSet("referrerpolicy", "no-referrer")
            token.attrSet("loading", "lazy")
            if not thumbnail:
                token.attrSet("style", "max-width:100%;max-height:30rem;width:auto;height:auto")
            if thumbnail:
                token.attrJoin("class", "image-search-thumbnail")
            return render_image(tokens, index, options, env)

        self._markdown.renderer.rules["image"] = render_inline_image

    def get_file_extension(self) -> str:
        return ".html"

    def get_mime_type(self) -> str:
        return "text/html"

    def format_document(self, document: Any) -> str:
        return self.format_conversation(document)

    def format_conversation(self, conversation: Any) -> str:
        try:
            document = self._coerce_document(conversation)
            turns = self._transcript_turns(document)
            parts = [
                "<!DOCTYPE html>",
                f'<html lang="{escape(resolve_language(), quote=True)}">',
                "<head>",
                '    <meta charset="UTF-8">',
                '    <meta name="viewport" content="width=device-width, initial-scale=1.0">',
                f"    <title>{escape(document.title or 'Chat Conversation')}</title>",
                create_inline_css_style(get_css_content(self.css_file)),
                "</head>",
                "<body>",
                '<div class="container">',
            ]

            if document.title:
                parts.append(f'<h1 class="title">{escape(document.title)}</h1>')
            created = document.create_time if document.create_time is not None else next(
                (turn.timestamp for turn in turns if turn.timestamp is not None), None
            )
            parts.append(reading_header(document, turns, self._format_timestamp(created)))
            navigation = ReadingNavigation()
            nav_slot = len(parts)
            parts.extend(self._render_metadata(document))
            if self.config.get("turn_index"):
                parts.append(render_turn_index(turns, self._format_timestamp, html=True))

            if document.system_context:
                parts.append('<section class="system-context">')
                parts.append("<h2>System Context</h2>")
                for entry in document.system_context:
                    parts.append(f"<h3>{escape(entry.title)}</h3>")
                    parts.append(self._wrap_content(entry.content))
                parts.append("</section>")

            parts.append('<section class="conversation">')
            parts.append("<h2>Conversation</h2>")
            for turn in turns:
                parts.append(self._render_turn(turn, navigation, document.default_model_slug))
            parts.insert(nav_slot, navigation.render())
            parts.append("</section>")
            if "references" in navigation.links:
                parts.append(_REFERENCE_NAVIGATION)
            if any(QUADRATIC_CONTROLS in part for part in parts):
                parts.append(QUADRATIC_SCRIPT)
            parts.append("</div></body></html>")
            page = self._normalize_text(clean_html_links("\n".join(parts), open_new_tabs=True))
            scripts = []
            if '<figure class="exported-chart"' in page:
                scripts.append(CHART_SCRIPT)
            if CHART_MARKER in page:
                scripts.append(THRESHOLD_SCRIPT)
            if scripts:
                # Don't run the minified library through transcript text normalization.
                page = page.removesuffix("</body></html>") + chart_library() + "".join(scripts) + "</body></html>"
            viewer = any(marker in page for marker in ('class="attachment-thumb" data-preview=', 'class="claude-drawing"', 'data-inline-image'))
            if 'class="attachment-strip"' in page or viewer:
                page = page.replace("</head>", f"<style>{ATTACHMENT_STYLE}</style></head>", 1)
            if viewer:
                page = page.removesuffix("</body></html>") + viewer_markup() + "</body></html>"
            return page
        except Exception as exc:
            raise FormattingError(
                f"Failed to format conversation: {exc}", self
            ) from exc

    def _coerce_document(self, conversation: Any) -> RenderDocument:
        if isinstance(conversation, RenderDocument):
            return conversation
        if isinstance(conversation, dict) and "content_blocks" in conversation:
            return RenderDocument()
        if hasattr(conversation, "model_dump"):
            return RenderDocument.model_validate(conversation.model_dump())
        return RenderDocument.model_validate(conversation)

    def _render_metadata(self, document: RenderDocument) -> list[str]:
        metadata = document.get_metadata()
        lines = ['<details class="metadata"><summary class="reading-info">Conversation details</summary>']
        if metadata.get("conversation_id"):
            lines.append(
                f"<p><strong>Conversation ID:</strong> {escape(metadata['conversation_id'])}</p>"
            )
        if metadata.get("create_time"):
            lines.append(
                f"<p><strong>Created:</strong> {escape(self._format_timestamp(metadata['create_time']))}</p>"
            )
        if metadata.get("update_time"):
            lines.append(
                f"<p><strong>Last Update:</strong> {escape(self._format_timestamp(metadata['update_time']))}</p>"
            )
        if metadata.get("default_model_slug"):
            lines.append(
                f"<p><strong>Default Model:</strong> {escape(metadata['default_model_slug'])}</p>"
            )
        if self.show_activity and any(turn.tools_used for turn in document.turns):
            label = JSON_DISPLAY_LABELS[self.config.get("tool_json", "readable")]
            lines.append(f"<p><strong>Tool JSON:</strong> {escape(label)}</p>")
        if len(lines) == 1:
            return []
        lines.append("</details>")
        return lines

    def _render_turn(self, turn: RenderTurn, nav: ReadingNavigation, default_model: str | None) -> str:
        parts = [f'<article class="block {escape(turn.role)}-block">', turn_anchors(turn)]
        title = ("Exported activity" if self.show_activity else "Artifacts") if turn.metadata.get("activity_only") else turn.role.title()
        parts.append(f"<h3>{title}</h3>")
        if turn.role == "assistant":
            model = turn.metadata.get("model_slug")
            if model or default_model:
                label = "Model" if model else "Default model"
                parts.append(f'<span class="turn-model">{label}: {escape(str(model or default_model))}</span>')
        stamp = self._format_timestamp(turn.timestamp) or "Not provided"
        parts.append(
            f'<p class="turn-metadata">Turn: <code style="overflow-wrap:anywhere">{escape(turn.turn_id)}</code>'
            f'<br>Time: {escape(stamp)}</p>'
        )
        if turn.metadata.get("context_citations"):
            parts.append(render_context_citations(turn.metadata["context_citations"], html=True))

        if self.show_activity and turn.role == "assistant" and turn.tools_used:
            parts.append(self._render_tools_used(turn.tools_used))

        artifacts, links = partition_media_items(turn.media_items, turn.references_table)
        uploads = [item for item in artifacts if turn.role == "user" or item.metadata.get("origin") == "uploaded"]
        other = [] if turn.role == "user" else [item for item in artifacts if item.metadata.get("origin") != "uploaded"]

        content = turn.content or ""
        if turn.role == "assistant" and turn.references_table:
            refs = turn.references_table.get("references", [])
            if refs:
                content = replace_inline_citation_markers(content, refs)
        if turn.role == "assistant":
            content = replace_memory_placeholder(content, has_context_citations=bool(turn.metadata.get("context_citations")))
        cursor = 0
        fragments = []
        if turn.role == "assistant":
            for tool in turn.tools_used:
                if tool.metadata.get("source") != "claude":
                    continue
                charts = render_claude_charts([tool])
                if not charts:
                    continue
                offset = tool.metadata.get("claude_offset")
                if not isinstance(offset, int) or not cursor <= offset <= len(content) or (
                    offset not in (0, len(content)) and content[offset:offset + 2] != "\n\n"
                ):
                    offset = len(content)
                fragments.append(self._convert_markdown_to_html(content[cursor:offset], preview_widgets=True))
                fragments.extend(charts)
                cursor = offset
        if content[cursor:].strip():
            fragments.append(self._convert_markdown_to_html(content[cursor:], preview_widgets=turn.role == "assistant"))
        if fragments:
            parts.append(f'<div class="content">{nav.previews("".join(fragments))}</div>')
        if turn.role == "assistant" and turn.references_table:
            refs_html = self._render_reference_details(turn)
            if refs_html:
                parts.append(nav.section("references", "References", refs_html))

        if links:
            parts.append(render_related_links(links))
        for item in artifacts:
            if item.metadata.get("local_path") and item.url and item.url.lower().endswith(".pdf"):
                nav.links.setdefault("pdf", ("PDF", item.url))
                break
        if uploads:
            parts.append(nav.section("uploads", "Uploads", nav.previews(self._render_media(uploads, uploaded=True))))
        if other:
            parts.append(nav.section("files", "Artifacts", nav.previews(self._render_media(other))))

        parts.append("</article>")
        return "\n".join(parts)

    def _render_tools_used(self, tools: list[ToolActivityItem]) -> str:
        return render_activity_details(tools, html=True, json_mode=self.config.get("tool_json", "readable"), format_time=self._format_timestamp, render_text=self._convert_markdown_to_html)

    def _render_media(self, media_items: list[MediaItem], *, uploaded: bool = False) -> str:
        heading = "Uploaded files" if uploaded else "Artifacts"
        captured = any(item.metadata.get("local_path") and item.url for item in media_items)
        parts = ([f'<p class="attachment-heading">{escape(tr(heading))}</p>', '<div class="attachment-strip">']
                 if captured else [f'<details class="media-items" open><summary>{heading}</summary>',
                                   '<div class="artifact-list">'])
        for item in media_items:
            if item.metadata.get("unavailable_reason"):
                parts.append(f'<div class="attachment-wide">{render_unavailable_artifact(item)}</div>')
                continue
            label = escape(item.label)
            kind = escape(item.kind)
            href = escape(item.url or "", quote=True)
            meta = item.metadata
            if not (item.url and meta.get("local_path")):
                value = f'<a href="{href}">{label}</a>' if href else f"<code>{label}</code>"
                parts.append(f'<p class="attachment-wide"><strong>{kind}</strong>: {value}</p>')
            else:
                suffix = Path(item.url).suffix.lower()
                mime = str(meta.get("mime_type") or "").lower()
                rows = meta.get("table_rows")
                preview = ""
                if not meta.get("preview_in_content"):
                    if isinstance(rows, list) and rows and suffix != ".tsv":
                        preview = render_table_preview(rows, item.label, meta.get("table_total_rows"))
                        if suffix == ".csv":
                            kind = suffix[1:].upper() + " preview"
                    elif mime.startswith("audio/") or suffix in {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}:
                        preview = f'<audio controls preload="metadata" src="{href}" style="max-width:100%"></audio>'
                    elif mime.startswith("video/") or suffix in {".mp4", ".mov", ".webm"}:
                        preview = f'<video controls preload="metadata" src="{href}" style="max-width:100%"></video>'
                if preview or meta.get("preview_in_content"):
                    if kind in {"file_id", "asset_pointer"}:
                        kind = tr("File")
                    inline = ' data-inline-image' if meta.get("preview_in_content") else ''
                    body = f'<strong>{kind}</strong>: <a href="{href}" download{inline}>{label}</a>{preview}'
                    style = "attachment-wide"
                else:
                    body = attachment_card(item)
                    style = "attachment-card"
                details = "".join(
                    f'<p>{field}: <code>{escape(str(meta[key]))}</code></p>'
                    for key, field in (("canonical_id", "File ID"), ("original_url", "Remote")) if meta.get(key)
                )
                if details:
                    body += f'<details><summary class="reading-info">{escape(tr("File details"))}</summary>{details}</details>'
                parts.append(f'<section class="{style}">{body}</section>')
            if self.show_activity and meta.get("image_generation"):
                parts.append(render_image_generation(meta["image_generation"], html=True))
        parts.append("</div>" if captured else "</div></details>")
        return "\n".join(parts)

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

        parts = [
            '<details class="references">',
            "<summary>References</summary>",
            "<ol>",
        ]
        for index, group in enumerate(groups, start=1):
            meta = group.get("meta") or {}
            occurrences = group.get("occurrences") or []
            anchors = "".join(
                f'<a id="ref-target-{occ.get("unique_id")}"></a>'
                for occ in occurrences
                if occ.get("unique_id")
            )
            seq = meta.get("seq") or index
            citation = format_apa_reference_entry(meta, html=True, style=self.config.get("reference_style", "apa"))
            backlinks = [
                f'<a class="backref" href="#ref-source-{occ.get("unique_id")}">{escape(occ.get("backlink_label"))}^</a>'
                for occ in occurrences
                if occ.get("unique_id") and occ.get("backlink_label")
            ]
            body = f"<strong>Ref {seq}.</strong> {citation}"
            if backlinks:
                body = f"{body} {' , '.join(backlinks)}"
            parts.append(f'<li>{anchors}{body}{format_reference_excerpt(meta, html=True)}</li>')
        parts.extend(["</ol>", "</details>"])
        return "\n".join(parts)

    def _generate_global_references_section_html(
        self,
        content_blocks: list[dict[str, Any]],
    ) -> tuple[str, list[dict[str, Any]]]:
        payload = build_reference_payload(content_blocks)
        groups = payload.get("groups", [])
        if not groups:
            return "", []
        parts = [
            '<div class="block system-block">',
            '<div class="block-header">References</div>',
            "<ol>",
        ]
        for index, group in enumerate(groups, start=1):
            meta = group.get("meta") or {}
            occurrences = group.get("occurrences") or []
            anchors = "".join(
                f'<a id="ref-target-{occ.get("unique_id")}"></a>'
                for occ in occurrences
                if occ.get("unique_id")
            )
            seq = meta.get("seq") or index
            citation = format_apa_reference_entry(meta, html=True, style=self.config.get("reference_style", "apa"))
            backlinks = [
                f'<a class="backref" href="#ref-source-{occ.get("unique_id")}">{escape(occ.get("backlink_label"))}^</a>'
                for occ in occurrences
                if occ.get("unique_id") and occ.get("backlink_label")
            ]
            body = f"<strong>Ref {seq}.</strong> {citation}"
            if backlinks:
                body = f"{body} {' , '.join(backlinks)}"
            parts.append(f"<li>{anchors}{body}</li>")
        parts.extend(["</ol>", "</div>"])
        return "\n".join(parts), groups

    def _wrap_content(self, text: str) -> str:
        return f'<div class="content">{self._convert_markdown_to_html(text)}</div>'

    def _convert_markdown_to_html(self, text: str, *, preview_widgets: bool = False) -> str:
        if not text:
            return ""
        return self._markdown.render(text, {"preview_widgets": preview_widgets, "widget_source": self.show_activity})
