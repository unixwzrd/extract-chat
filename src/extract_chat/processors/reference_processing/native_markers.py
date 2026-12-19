"""Translate exported ChatGPT citation widgets into the existing cite pipeline."""

from copy import deepcopy
from hashlib import sha256
import json
import re
from typing import Any
from urllib.parse import quote, urlsplit

from extract_chat.formatters.display_links import clean_markdown_links
from extract_chat.formatters.widget_previews import transform_widget_prose
from extract_chat.processors.reference_processing.native_places import SavedPlaces
from extract_chat.processors.reference_processing.reference_utils import escape_reference_text, image_proxy_purpose

_CITE = re.compile(r'<Cite\s+(?:ref="([a-zA-Z0-9]+)"|refs=\{(\[[^\n{}]{1,4096}\])\})\s*/>')
_FILE = re.compile(r'<FileCite\s+ref="(turn\d+file\d+)"\s+line_range_start=\{(\d{1,8})\}\s+line_range_end=\{(\d{1,8})\}\s*/>')
_LINK = re.compile(r'<Link[ \t]+(url|ref)="([^"\n]{1,4096})"[ \t]+title="([^"\n]{1,2048})"[ \t]*/>')
_EMPTY_IMAGE = re.compile(r'^ {0,3}<AsyncImage[ \t]+query=""[ \t]*/>[ \t]*(?=\r?$)', re.M)
_FOLLOW_UP = re.compile(r'^ {0,3}<FollowUp[ \t]+value="([^"\n]{1,2048})"[ \t]+query="[^"\n]{0,8192}"[ \t]*/>[ \t]*(?=\r?$)', re.M)
_WORK_BLOCK = re.compile(r'^\ue200(genui|visualize)\ue202([^\ue201\n]{1,32768})\ue201[ \t]*(?=\r?$)', re.M)
_WORK_SOURCE = re.compile(r':codex-file-citation\{path="sandbox:(/workspace/[^"\n]{1,2048})" purpose="source"\}')
_FILE_ID = re.compile(r'(?m)^(?:\[L\d+\]\s*)?Use ref_id "(turn\d+file\d+)" to reference this file\.')
_LINE = re.compile(r'(?m)^\[L(\d{1,8})\][ \t]*(.*)$')
_ASYNC_IMAGE = re.compile(r'<AsyncImageGroup\b[^<>\n]{1,4096}/>')
_ASYNC_QUERY = re.compile(r'\bquery=\{(\[[^\n]{1,4096}?\])\}')
_ASYNC_SINGLE = re.compile(
    r'^(?P<indent>[ \t]{0,32})<AsyncImage[ \t]+(?P<kind>query|ref)="(?P<value>[^"<>\n]{0,1024})"'
    r'(?:[ \t]+aspectRatio="[0-9]{1,2}:[0-9]{1,2}")?(?:[ \t]+maxWidth="[0-9]{1,4}px")?[ \t]*/>[ \t]*(?=\r?$)', re.M
)


def _workspace_link(path: str, fallback: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if not path.startswith("/workspace/") or ".." in path.split("/") or not name or not path.isprintable():
        return fallback
    label = escape_reference_text(name, html=False)
    return f"[{label}](sandbox:{quote(path, safe='/')})"


def _work_block(match: re.Match[str]) -> str:
    """Translate saved Work data into the same inert previews as ChatGPT."""
    try:
        payload = json.loads(match[2])
    except (ValueError, RecursionError):
        return match[0]
    if not isinstance(payload, dict):
        return match[0]
    if match[1] == "visualize":
        path = payload.get("path")
        return _workspace_link(path, match[0]) if isinstance(path, str) else match[0]
    chart = payload.get("charts_widget_v2")
    if isinstance(chart, dict) and isinstance(chart.get("content"), dict):
        spec = json.dumps(chart["content"], separators=(",", ":")).replace("<", r"\u003c").replace(">", r"\u003e")
        return "<Chart content={" + spec + "}/>"
    suggestion = payload.get("suggest_automation")
    label = suggestion.get("label") if isinstance(suggestion, dict) else None
    if isinstance(label, str) and label.strip() and label.isprintable():
        return f"> **Suggested automation:** {escape_reference_text(label, html=False)}"
    return match[0]


def _web_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"https", "http"} and bool(parsed.hostname) and not parsed.username and not parsed.password


def _web_sources(metadata: dict) -> dict[str, dict]:
    sources: dict[str, dict] = {}
    ambiguous: set[str] = set()
    for group in metadata.get("search_result_groups") or []:
        if not isinstance(group, dict):
            continue
        for item in group.get("entries") or []:
            ref = item.get("ref_id") if isinstance(item, dict) else None
            if not isinstance(ref, dict) or not _web_url(item.get("url")):
                continue
            turn, kind, index = ref.get("turn_index"), ref.get("ref_type"), ref.get("ref_index")
            if type(turn) is not int or type(index) is not int or not isinstance(kind, str) or not kind.isalpha():
                continue
            key = f"turn{turn}{kind}{index}"
            previous = sources.setdefault(key, item)
            if previous["url"] != item["url"]:
                ambiguous.add(key)
    return {key: item for key, item in sources.items() if key not in ambiguous}


def image_search_entries(reference: dict) -> list[tuple[str, str, str]]:
    """Return validated (title, source URL, image URL) triples from an image group."""
    if reference.get("invalid"):
        return []
    entries = []
    seen = set()
    images = reference.get("images")
    for item in images[:20] if isinstance(images, list) else []:
        result = item.get("image_result") if isinstance(item, dict) else None
        if not isinstance(result, dict):
            continue
        page = result.get("url")
        image = result.get("original_content_url")
        if not _web_url(image):
            image = result.get("content_url")
        if not _web_url(image):
            image = result.get("thumbnail_url")
        if not (_web_url(page) or _web_url(image)):
            continue
        key = (page if _web_url(page) else "", image if _web_url(image) else "")
        if key in seen:
            continue
        seen.add(key)
        title = result.get("title")
        label = " ".join(title.split())[:240] if isinstance(title, str) and title.strip() else "Image result"
        entries.append((label, _image_url(key[0]), _image_url(key[1])))
    return entries


def image_search_preview_url(item: Any) -> str | None:
    """Return the renderer's image URL for one exact image_group slot."""
    result = item.get("image_result") if isinstance(item, dict) else None
    if not isinstance(result, dict):
        return None
    for key in ("original_content_url", "content_url", "thumbnail_url"):
        value = result.get(key)
        if _web_url(value):
            return _image_url(value)
    return None


def image_search_fallback_caption(item: Any) -> tuple[str, str] | None:
    """Return the renderer's label and text-only caption for one image slot."""
    result = item.get("image_result") if isinstance(item, dict) else None
    if not isinstance(result, dict):
        return None
    title = result.get("title")
    label = escape_reference_text(" ".join(title.split())[:240] if isinstance(title, str) and title.strip() else "Image result", html=False)
    page = result.get("url")
    page_url = _image_url(page) if _web_url(page) else ""
    image_url = image_search_preview_url(item)
    caption = f"[{label}]({page_url})" if page_url else label
    if image_url and not image_url.lower().startswith("https://"):
        caption += f" ([Image link]({image_url}))"
    return label, caption


def _image_url(url: str) -> str:
    return quote(url, safe=":/?#[]@!$&*+,;=%~")


def _image_group_preview(reference: dict) -> str:
    """Embed remote HTTPS images at their marker; extraction never fetches them."""
    blocks = []
    for title, page, image in image_search_entries(reference):
        label = escape_reference_text(title, html=False)
        caption = f"[{label}]({page})" if page else label
        if image.lower().startswith("https://"):
            blocks.append(f"[![{label}]({image})]({image})")
        elif image:
            caption += f" ([Image link]({image}))"
        blocks.append(caption)
    if not blocks:
        return "**Image search:** No result links in the export."
    return "\n\n" + "\n\n".join(["**Image search results:**", *blocks]) + "\n\n"


def _async_image_entries(references: list, *, require_prefix: bool = False) -> list[tuple[str, str, str]]:
    """Read raw ordered (source, full-size, thumbnail) triples from one hidden record."""
    candidates = []
    for reference in references:
        if not isinstance(reference, dict) or reference.get("type") != "hidden":
            continue
        urls = reference.get("safe_urls")
        if not isinstance(urls, list):
            continue
        entries = []
        offsets = []
        for offset, (source, full, thumb) in enumerate(zip(urls, urls[1:], urls[2:])):
            if (_web_url(source) and urlsplit(source).hostname != "images.openai.com"
                and image_proxy_purpose(full) == "fullsize" and image_proxy_purpose(thumb) == "inline"):
                entries.append((source, full, thumb))
                offsets.append(offset)
        if entries and (not require_prefix or offsets == list(range(0, len(entries) * 3, 3))):
            candidates.append(entries)
    return candidates[0] if len(candidates) == 1 else []


def _restore_async_images(content: dict, references: list, normalized: list) -> bool:
    """Bind a single saved gallery, optionally after a prefix of single-photo cards."""
    parts = content.get("parts")
    texts = [content.get("text"), *(parts if isinstance(parts, list) else [])]
    markers: list[tuple[str, str]] = []
    places = SavedPlaces(references)

    def collect_groups(span: str) -> str:
        markers.extend(("group", match[0]) for match in _ASYNC_IMAGE.finditer(span))
        if any(match["kind"] == "query" and match["value"].strip() for match in _ASYNC_SINGLE.finditer(span)):
            markers.append(("unbound", ""))
        return span

    def collect_cards(span: str) -> str:
        markers.extend(("single", match["value"]) for match in _ASYNC_SINGLE.finditer(span)
                       if match["kind"] == "query" and match["value"].strip())
        return span

    for text in texts:
        if isinstance(text, str) and "<AsyncImage" in text:
            transform_widget_prose(text, collect_groups, layout=collect_cards)
    groups = [value for kind, value in markers if kind == "group"]
    singles = [value for kind, value in markers if kind == "single"]
    if not groups and not singles and not any(isinstance(text, str) and ("<AsyncImage" in text or "<MapWidgetV2" in text) for text in texts):
        return False
    query = _ASYNC_QUERY.search(groups[0]) if len(groups) == 1 else None
    try:
        requested = json.loads(query[1]) if query else []
    except ValueError:
        requested = []
    valid_query = isinstance(requested, list) and requested and all(isinstance(q, str) for q in requested)
    entries = _async_image_entries(references, require_prefix=bool(singles)) if (
        len(groups) == 1 and valid_query and not any(kind == "unbound" for kind, _ in markers)
    ) else []
    if singles and (
        not groups or markers[-1][0] != "group" or 'layout="bento"' not in groups[0]
        or len(set(singles)) != len(singles) or len(entries) < len(singles) + len(requested)
    ):
        entries = []
    preview = "**Image search:** No unambiguous saved thumbnails in the export."
    cards: dict[str, str] = {}
    if entries:
        ordered = list(enumerate(entries, start=1))
        def image_link(item: tuple[int, tuple[str, str, str]]) -> str:
            n, (_, full, thumb) = item
            return f"[![Search thumbnail {n}]({_image_url(thumb)})]({_image_url(full)})"
        cards = {query_text: image_link(item) for query_text, item in zip(singles, ordered)}
        gallery = ordered[len(singles):]
        thumbnails = " ".join(map(image_link, gallery))
        sources = " · ".join(f"[{n}]({_image_url(source)})" for n, (_, (source, _, _)) in enumerate(gallery, start=1))
        preview = f"\n\n**Image search results:**\n\n{thumbnails}\n\nImage sources: {sources}\n\n"
        normalized.append({"type": "image_group", "async_thumbnail_group": True, "images": [
            {"image_result": {"title": f"Search image {n}", "url": source, "content_url": full, "thumbnail_url": thumb}}
            for n, (source, full, thumb) in ordered
        ]})

    def card(match: re.Match[str]) -> str:
        value = match["value"]
        image = places.image(value) if match["kind"] == "ref" else cards.get(value)
        return match["indent"] + image if image else ""

    def replace(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return transform_widget_prose(
            value,
            lambda span: places.render_maps(_ASYNC_IMAGE.sub(lambda _: preview, span)),
            layout=lambda span: places.render_entities(_ASYNC_SINGLE.sub(card, span)),
        )

    if isinstance(content.get("text"), str):
        content["text"] = replace(content["text"])
    if isinstance(content.get("parts"), list):
        content["parts"] = [replace(part) for part in content["parts"]]
    return True


def _file_sources(mapping: dict, node: dict) -> dict[str, tuple[str, dict[int, str]]]:
    sources: dict[str, tuple[str, dict[int, str]]] = {}
    ambiguous: set[str] = set()
    parent = node.get("parent")
    seen: set[str] = set()
    while isinstance(parent, str) and parent not in seen and len(seen) < 128:
        seen.add(parent)
        ancestor = mapping.get(parent)
        if not isinstance(ancestor, dict):
            break
        message = ancestor.get("message") or {}
        role = (message.get("author") or {}).get("role")
        if role == "user":
            break
        if role == "tool":
            content = message.get("content") or {}
            texts = [p for p in content.get("parts") or [] if isinstance(p, str)]
            if isinstance(content.get("text"), str):
                texts.append(content["text"])
            text = "\n".join(texts)
            ids = set(_FILE_ID.findall(text))
            if len(ids) == 1:
                key = next(iter(ids))
                if key in sources:
                    ambiguous.add(key)
                else:
                    sources[key] = (parent, {int(line): value for line, value in _LINE.findall(text)})
        parent = ancestor.get("parent")
    return {key: item for key, item in sources.items() if key not in ambiguous}


def _modern_inline_replacer(mapping: dict, node: dict, metadata: dict, normalized: list) -> Any:
    web = _web_sources(metadata)
    files: dict[str, tuple[str, dict[int, str]]] | None = None
    registered: set[str] = set()
    workspace_names: dict[str, dict[str, str]] = {}

    def register(identity: str, data: dict, start: int = 0, end: int = 0) -> str:
        identifier = 1_000_000 + int(sha256(identity.encode("utf-8")).hexdigest()[:12], 16)
        marker = f"【{identifier}†L{start}-L{end}】"
        if marker not in registered:
            registered.add(marker)
            normalized.append({**data, "matched_text": marker})
        return marker

    def citation(match: re.Match[str]) -> str:
        try:
            refs = [match[1]] if match[1] else json.loads(match[2])
        except ValueError:
            return match[0]
        if not refs or not all(isinstance(ref, str) and re.fullmatch(r"turn\d+[a-zA-Z]+\d+", ref) for ref in refs):
            return match[0]
        return " ".join(
            register(web[ref]["url"], web[ref]) if ref in web else f"(Source not in export: {ref})"
            for ref in dict.fromkeys(refs)
        )

    def file_citation(match: re.Match[str]) -> str:
        nonlocal files
        ref, start, end = match[1], int(match[2]), int(match[3])
        missing = f"(File source not in export: {ref}, lines {start}–{end})"
        if not 0 < start <= end:
            return match[0]
        if files is None:
            files = _file_sources(mapping, node)
        source = files.get(ref)
        if source is None:
            return missing
        node_id, rows = source
        excerpt = "\n".join(f"[L{line}] {value}" for line, value in sorted(rows.items()) if start <= line <= end)
        if not excerpt:
            return missing
        return register(
            f"{node_id}:{ref}",
            {"title": f"Exported file excerpt ({ref}, lines {start}–{end})", "snippet": excerpt[:4000]},
            start, end,
        )

    def link(match: re.Match[str]) -> str:
        kind, target, title = match.groups()
        label = escape_reference_text(title, html=False)
        source_url = web.get(target, {}).get("url") if kind == "ref" else target
        if not _web_url(source_url):
            return label
        url = quote(source_url, safe=":/?#[]@!$&'()*+,;=%~")
        return f"[{label}](<{url}>)"

    def workspace_citation(match: re.Match[str]) -> str:
        path = match[1]
        direct = _workspace_link(path, match[0])
        if direct == match[0]:
            return direct
        # Only the normal artifact resolver may turn this locator into a local link.
        # Keep the workspace path out of the public bibliography.
        name = path.rsplit("/", 1)[-1]
        # Distinct uploads can share a basename; only repeated paths share a note.
        names = workspace_names.setdefault(name.casefold(), {})
        label = names.setdefault(path, name if not names else f"{name} ({len(names) + 1})")
        marker = register(f"workspace:{path}", {"title": label, "source_label": label})
        return direct + marker

    def display(span: str) -> str:
        # An empty image query has no media of its own; leave adjacent Markdown alone.
        span = _EMPTY_IMAGE.sub("", span)
        span = _FOLLOW_UP.sub(lambda match: f"> **Suggested follow-up:** {escape_reference_text(match[1], html=False)}", span)
        span = _LINK.sub(link, _FILE.sub(file_citation, _CITE.sub(citation, span)))
        span = _WORK_SOURCE.sub(workspace_citation, span)
        return _WORK_BLOCK.sub(_work_block, span)

    def replace(text: str) -> str:
        if not any(marker in text for marker in ("<Cite", "<FileCite", "<Link", "<AsyncImage", "<FollowUp", "\ue200genui", "\ue200visualize", ":codex-file-citation")):
            return text
        return clean_markdown_links(text, transform=display)

    return replace


def normalize_native_references(conversation: dict[str, Any]) -> dict[str, Any]:
    mapping = conversation.get("mapping") or {}
    for node in mapping.values():
        if not isinstance(node, dict) or not isinstance(node.get("message"), dict):
            continue
        message = node["message"]
        content = message.get("content") or {}
        if content.get("content_type") not in {"text", "multimodal_text"}:
            continue
        metadata = message.get("metadata") or {}
        is_assistant = (message.get("author") or {}).get("role") == "assistant"
        references = metadata.get("content_references") or []
        if not isinstance(references, list):
            continue
        replacements = {}
        image_groups = {}
        normalized = []
        for reference in references:
            if not isinstance(reference, dict):
                normalized.append(reference)
                continue
            matched = reference.get("matched_text")
            if not isinstance(matched, str) or not matched.startswith("\ue200"):
                normalized.append(reference)
                continue
            kind = reference.get("type")
            if kind == "entity":
                label = reference.get("name")
                if not label:
                    try:
                        label = json.loads(matched.split("\ue202", 1)[1].removesuffix("\ue201"))[1]
                    except (ValueError, IndexError, TypeError):
                        label = reference.get("alt") or "Referenced entity"
                replacements[matched] = str(label)
            elif kind == "sources_footnote":
                replacements[matched] = ""  # The formatter writes the source list.
            elif kind == "image_group" and is_assistant and not reference.get("invalid"):
                image_groups[matched] = _image_group_preview(reference)
                normalized.append(reference)
            elif kind in {"grouped_webpages", "webpage", "webpages"}:
                items = reference.get("items") or [reference]
                sources = []
                for item in items:
                    if isinstance(item, dict):
                        sources.append(item)
                        sources.extend(source for source in item.get("supporting_websites", []) or [] if isinstance(source, dict))
                markers = []
                for source in sources:
                    url = source.get("url")
                    if not isinstance(url, str) or urlsplit(url).scheme not in {"http", "https"}:
                        continue
                    identifier = 1_000_000 + int(sha256(url.encode("utf-8")).hexdigest()[:12], 16)
                    marker = f"【{identifier}†L0-L0】"
                    if marker not in markers:
                        markers.append(marker)
                        normalized.append({**deepcopy(source), "matched_text": marker})
                if markers:
                    replacements[matched] = "".join(markers)
                else:
                    normalized.append(reference)
            else:
                normalized.append(reference)
        replace_modern = _modern_inline_replacer(mapping, node, metadata, normalized) if is_assistant else None
        def replace_images(span: str) -> str:
            for old, new in image_groups.items():
                span = span.replace(old, new)
            return span
        def replace(text: str) -> str:
            for old, new in replacements.items():
                text = text.replace(old, new)
            if image_groups:
                text = clean_markdown_links(text, transform=replace_images)
            return replace_modern(text) if replace_modern else text
        if isinstance(content.get("text"), str):
            content["text"] = replace(content["text"])
        if isinstance(content.get("parts"), list):
            content["parts"] = [replace(part) if isinstance(part, str) else part for part in content["parts"]]
        async_images = is_assistant and _restore_async_images(content, references, normalized)
        if replacements or image_groups or async_images or normalized != references:
            metadata["native_content_references"] = deepcopy(references)
            metadata["content_references"] = normalized
            message["metadata"] = metadata
    return conversation
