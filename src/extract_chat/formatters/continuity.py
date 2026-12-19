"""Project a render document into readable, deliberately small continuity turns."""

from __future__ import annotations

from html import escape
import re
from urllib.parse import quote, urlsplit

from markdown_it.helpers import parseLinkDestination

from extract_chat.formatters.activity_details import render_context_citations, render_json_payload
from extract_chat.formatters.display_links import clean_markdown_links, partition_media_items
from extract_chat.formatters.markdown_formatter import MarkdownFormatter
from extract_chat.formatters.widget_previews import preview_markdown_widgets, replace_memory_placeholder, transform_widget_prose
from extract_chat.processors.reference_processing.citation_processor import MARKER_PATTERN
from extract_chat.processors.reference_processing.reference_utils import replace_inline_citation_markers
from extract_chat.schemas.render_models import RenderTurn

CHUNK_INCLUDES = ("citations", "image-prompts", "tools", "reasoning", "metadata")
_INLINE_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\(\s*")
_END_LINK = re.compile(r'''\s*(?:"[^"\n]*"|'[^'\n]*')?\s*\)''')
_NATIVE_CITATION = re.compile(r"<(?:Cite|FileCite|MemoryCite)\b[^<>\n]{0,4096}/>|\ue200(?:cite|filecite)\ue202[^\n\ue201]{0,4096}\ue201")


def _rebased(url: str) -> str:
    if not url or url.startswith(("/", "#", "?")):
        return url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    return url if parsed.scheme or not parsed.path else f"../{url}"


def _markdown_link(label: str, url: str) -> str:
    label = escape(" ".join(label.split()), quote=False).replace("[", r"\[").replace("]", r"\]")
    try:
        scheme = urlsplit(url).scheme
    except ValueError:
        return label
    url = quote(url, safe=":/?#[]@!$&'()*+,;=%~") if scheme in {"", "http", "https"} else ""
    return f"[{label}](<{url}>)" if url else label


def _compact_links(span: str, *, compact_images: bool = True) -> str:
    """Move relative links one directory down and replace inline images with links."""
    edits = []
    consumed = 0
    for match in _INLINE_LINK.finditer(span):
        if match.start() < consumed:
            continue
        dst = parseLinkDestination(span, match.end(), len(span))
        close = _END_LINK.match(span, dst.pos) if dst.ok else None
        if close is None:
            continue
        image = match[0].startswith("!")
        if image and compact_images:
            start, end = match.start(), close.end()
            url = _rebased(dst.str)
            if start and span[start - 1] == "[" and span.startswith("](", end):
                outer = parseLinkDestination(span, end + 2, len(span))
                outer_close = _END_LINK.match(span, outer.pos) if outer.ok else None
                if outer_close is not None:
                    # Keep the local capture when present, otherwise link to the original.
                    if not url.startswith("../"):
                        url = _rebased(outer.str)
                    start, end = start - 1, outer_close.end()
            edits.append((start, end, _markdown_link(match[1] or "Image", url)))
            consumed = end
        elif (url := _rebased(dst.str)) != dst.str:
            original = span[match.end():dst.pos]
            edits.append((match.end(), dst.pos, f"<../{original[1:]}" if original.startswith("<") else f"../{original}"))
    for start, end, replacement in reversed(edits):
        span = span[:start] + replacement + span[end:]
    return span


def rebase_transcript_turn(turn: RenderTurn) -> RenderTurn:
    """The legacy layout still needs links that work one directory lower."""
    result = turn.model_copy(deep=True)
    def rebase_links(span: str) -> str:
        return _compact_links(span, compact_images=False)
    result.content = transform_widget_prose(result.content, rebase_links, layout=rebase_links)
    for item in result.media_items:
        if item.url:
            item.url = _rebased(item.url)
        if item.metadata.get("local_path"):
            item.metadata["local_path"] = _rebased(item.metadata["local_path"])
        image = item.metadata.get("image_generation")
        if isinstance(image, dict) and image.get("local_path"):
            image["local_path"] = _rebased(image["local_path"])
    for activity in result.tools_used:
        for image in activity.metadata.get("images") or []:
            if isinstance(image, dict) and image.get("local_path"):
                image["local_path"] = _rebased(image["local_path"])
    return result


def _fenced(text: str) -> str:
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    return f"{fence}text\n{text}\n{fence}"


def render_continuity_turn(formatter: MarkdownFormatter, turn: RenderTurn, include: frozenset[str]) -> str:
    """Render selected structured fields without copying archive-only display sections."""
    if turn.role not in {"user", "assistant"} or turn.metadata.get("activity_only"):
        return ""
    artifacts, _ = partition_media_items(turn.media_items, turn.references_table)
    content = transform_widget_prose(turn.content, _compact_links, layout=_compact_links)
    refs = None
    context = turn.metadata.get("context_citations") or []
    if "citations" in include and turn.references_table:
        refs = turn.model_copy(deep=True)
        content = clean_markdown_links(content, transform=lambda span: replace_inline_citation_markers(
            span, refs.references_table.get("references", [])))
    if "citations" not in include:
        content = clean_markdown_links(content, transform=lambda span: _NATIVE_CITATION.sub("", MARKER_PATTERN.sub("", span)))
    if turn.role == "assistant":
        content = preview_markdown_widgets(
            replace_memory_placeholder(content, has_context_citations="citations" in include and bool(context)),
            include_source=False,
            include_coordinate_plot=False,
        )

    attachment_lines = []
    for item in artifacts:
        if item.kind == "thumbnail_url" or item.metadata.get("preview_in_content"):
            continue
        label = str(item.metadata.get("display_name") or item.metadata.get("artifact_filename") or item.label)
        url = str(item.metadata.get("local_path") or item.url or "")
        if url.startswith(("sandbox:", "sediment:", "file-service:", "file:", "data:", "https://chatgpt.com/backend-api/")) or item.metadata.get("unavailable_reason"):
            url = ""
        link = _markdown_link(label, _rebased(url))
        if link and link not in content and link not in attachment_lines:
            attachment_lines.append(link)
    if not content.strip() and not attachment_lines:
        return ""

    lines = [f"### {turn.role.title()}"]
    if "metadata" in include:
        if turn.timestamp is not None:
            lines.append(f"**Time:** {formatter._format_timestamp(turn.timestamp)}")
        if turn.metadata.get("model_slug"):
            lines.append(f'**Model:** {escape(str(turn.metadata["model_slug"]))}')
    if content.strip():
        lines.append(content.strip())
    if attachment_lines:
        lines.append("**Artifacts:**\n" + "\n".join(f"- {link}" for link in attachment_lines))
    if refs is not None:
        references = formatter._render_reference_details(refs)
        if references:
            lines.append(references)
    if "citations" in include and context:
        lines.append(render_context_citations(context, html=False))
    for activity in turn.tools_used:
        if activity.category == "reasoning" and "reasoning" in include and activity.content.strip():
            lines.append("**Exported reasoning**\n\n" + _fenced(activity.content))
        if activity.category in {"tool_call", "tool_output"} and "tools" in include:
            caption = "Tool call" if activity.category == "tool_call" else "Tool result"
            body = render_json_payload(activity.content, html=False, mode=formatter.config.get("tool_json", "readable")) if activity.content.strip() else None
            lines.append(f"**{caption}:** {escape(activity.title)}" + (
                "\n\n" + (body or _fenced(activity.content)) if activity.content.strip() else ""
            ))
    if "image-prompts" in include:
        images = [item.metadata.get("image_generation") for item in artifacts]
        images.extend(image for activity in turn.tools_used for image in activity.metadata.get("images") or [])
        prompts = dict.fromkeys(image["prompt"] for image in images if isinstance(image, dict) and isinstance(image.get("prompt"), str) and image["prompt"].strip())
        lines.extend("**Image-generation prompt**\n\n" + _fenced(prompt) for prompt in prompts)
    return "\n\n".join(lines).rstrip() + "\n"
