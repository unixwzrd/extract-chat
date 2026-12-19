"""Compare rendered Markdown with standalone HTML, not their source markup.

Set EXTRACT_CHAT_REVIEW_DIR to also audit private, already-extracted samples.
Private conversations are never required by the ordinary regression suite.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from html.parser import HTMLParser
import os
import json
from pathlib import Path

from markdown_it import MarkdownIt
import pytest

from extract_chat.adapters import parse_source
from extract_chat.context.document_context import DocumentContext
from extract_chat.formatters.html_formatter import HTMLFormatter, _REFERENCE_NAVIGATION
from extract_chat.formatters.markdown_formatter import MarkdownFormatter
from extract_chat.formatters.math_rendering import use_math_rendering
from extract_chat.processors.turn_processor import TurnProcessorV2
from extract_chat.schemas.conversation import Conversation
from extract_chat.schemas.render_models import (
    MediaItem, RenderDocument, RenderTurn, SystemContextEntry, ToolActivityItem,
)


def normalized(text: str) -> str:
    return " ".join(text.split())


@dataclass
class Element:
    tag: str
    attrs: dict
    children: list[Element | str] = field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Element):
                yield from child.walk()

    def text(self) -> str:
        return "".join(child.text() if isinstance(child, Element) else child for child in self.children)


class Fragment(HTMLParser):
    """Small inert tree for comparing the visible conversation, not activity."""
    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.root = Element("root", {})
        self.stack = [self.root]
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Element(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack = self.stack[:index]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def semantic_node(node: Element | str, *, verbatim: bool = False) -> tuple:
    if isinstance(node, str):
        text = node if verbatim else normalized(node)
        return ("text", text) if text else ()
    attributes = tuple((key, node.attrs[key]) for key in ("href", "src", "alt", "start") if key in node.attrs)
    children = tuple(value for child in node.children if (value := semantic_node(child, verbatim=verbatim or node.tag == "pre")))
    return node.tag, attributes, children


def visible_turns(text: str) -> list[tuple]:
    root = Fragment(text).root
    articles = [node for node in root.walk() if node.tag == "article" and "block" in node.attrs.get("class", "").split()]
    if articles:
        turns = []
        for article in articles:
            role = next(node.text() for node in article.walk() if node.tag == "h3")
            if role == "Exported activity":
                continue
            body = next((node.children for node in article.walk() if node.tag == "div" and "content" in node.attrs.get("class", "").split()), [])
            turns.append((role, tuple(value for node in body if (value := semantic_node(node)))))
        return turns
    # Rendered Markdown has no article wrappers. Anchors delimit turns; only
    # Their initial identity paragraphs and separate artifact/activity sections
    # are excluded. Artifact links and disclosures are compared below.
    turns = []
    pending = False
    identity = True
    for node in root.children:
        if isinstance(node, str):
            if not node.strip():
                continue
        elif not node.text().strip() and any(child.tag == "a" and child.attrs.get("id", "").startswith("turn-") for child in node.walk()):
            pending = True
            continue
        elif pending and node.tag == "h3":
            turns.append((node.text(), []))
            pending, identity = False, True
            continue
        elif node.tag == "details" or "artifact-list" in node.attrs.get("class", "").split():
            continue
        elif identity and node.tag == "p" and any(isinstance(child, Element) and child.tag == "strong" and child.text() in {"Turn:", "Time:", "Model:"} for child in node.children):
            continue
        if turns:
            identity = False
            if value := semantic_node(node):
                turns[-1][1].append(value)
    return [(role, tuple(body)) for role, body in turns if role != "Exported activity"]


def assert_visible_turn_parity(markdown: str, html: str) -> None:
    rendered = use_math_rendering(MarkdownIt("commonmark", {"html": True}).enable("table")).render(markdown)
    expected, actual = visible_turns(html), visible_turns(rendered)
    assert expected, "The acceptance sample must contain visible turns"
    assert actual == expected, "Visible turn order, text or Markdown formatting differs"


class RenderedSnapshot(HTMLParser):
    """Read inert markup; do not execute scripts or fetch referenced URLs."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.anchors: list[str] = []
        self.links: set[str] = set()
        self.code: list[str] = []
        self.summaries: list[str] = []
        self.headings: list[str] = []
        self.metadata: list[str] = []
        self.bodies: list[str] = []
        self.text: list[str] = []
        self._pre: list[str] | None = None
        self._summary: list[str] | None = None
        self._heading: list[str] | None = None
        self._metadata: list[str] | None = None
        self._body: list[str] | None = None
        self._body_depth = 0
        self._ignored = 0
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        # The HTML reading view adds shortcuts and compact disclosure labels.
        # Compare the underlying timestamps, IDs, models and artifact destinations.
        if tag in {"head", "script", "style", "nav"}:
            self._ignored += 1
        if self._ignored:
            return
        identifier = attributes.get("id", "")
        if identifier.startswith(("turn-", "ref-source-", "ref-target-")):
            self.anchors.append(identifier)
        for key in ("href", "src"):
            if attributes.get(key):
                self.links.add(attributes[key])
        if tag == "pre":
            self._pre = []
        if tag == "summary" and attributes.get("class") != "reading-info":
            self._summary = []
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._heading = []
        if tag == "dd" or (tag == "p" and "turn-metadata" in attributes.get("class", "").split()):
            self._metadata = []
        if tag == "div":
            if self._body is not None:
                self._body_depth += 1
            elif "content" in attributes.get("class", "").split():
                self._body = []
                self._body_depth = 1
        if tag == "img":
            self.handle_data(attributes.get("alt", ""))

    def handle_endtag(self, tag):
        if tag in {"head", "script", "style", "nav"}:
            self._ignored -= 1
            return
        if self._ignored:
            return
        if tag == "pre" and self._pre is not None:
            self.code.append("".join(self._pre).rstrip("\n"))
            self._pre = None
        if tag == "summary" and self._summary is not None:
            self.summaries.append(normalized("".join(self._summary)))
            self._summary = None
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self._heading is not None:
            self.headings.append(normalized(" ".join(self._heading)))
            self._heading = None
        if tag in {"dd", "p"} and self._metadata is not None:
            self.metadata.append(normalized(" ".join(self._metadata)))
            self._metadata = None
        if tag == "div" and self._body is not None:
            self._body_depth -= 1
            if not self._body_depth:
                self.bodies.append(normalized(" ".join(self._body)))
                self._body = None

    def handle_data(self, data):
        if self._ignored:
            return
        self.text.append(data)
        if self._pre is not None:
            self._pre.append(data)
        if self._summary is not None:
            self._summary.append(data)
        if self._heading is not None:
            self._heading.append(data)
        if self._metadata is not None:
            self._metadata.append(data)
        if self._body is not None:
            self._body.append(data)


def assert_rendered_parity(markdown: str, html: str) -> None:
    """Allow layout differences, but reject missing or reordered payloads."""
    rendered = use_math_rendering(MarkdownIt("commonmark", {"html": True}).enable("table")).render(markdown)
    assert_visible_turn_parity(markdown, html)
    md, standalone = RenderedSnapshot(rendered), RenderedSnapshot(html)
    assert md.anchors == standalone.anchors, "Turn/citation anchors differ or are reordered"
    assert md.summaries == standalone.summaries, "Activity/reference disclosures differ"
    assert md.headings == standalone.headings, "Roles or section headings differ"
    assert md.links == standalone.links, "Citation, context or artifact destinations differ"
    assert md.code == standalone.code, "Code/tool payloads differ or are reordered"
    md_text = normalized(" ".join(md.text))
    for index, body in enumerate(standalone.bodies):
        assert body in md_text, f"Turn body {index + 1} is missing or changed in rendered Markdown"
    for field in standalone.metadata:
        assert field in md_text, "Turn/activity identity, time, model or status differs"
    # Both formats can be wrong in the same way; test fixtures also assert
    # expected source text and links independently below.


@pytest.mark.parametrize(("origin", "slug", "expected"), [
    ("chat", "gpt-5-6", "ChatGPT · GPT-5.6"),
    ("tpp", "gpt-6.2-sol-wm", "ChatGPT Work · GPT-6.2-sol-wm"),
    ("claude", "claude-sonnet-5-5", "Claude Sonnet 5.5"),
    ("dots", None, "Dots"),
])
def test_reading_header_and_shortcuts(origin: str, slug: str | None, expected: str, monkeypatch) -> None:
    monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", "en")
    formatter = HTMLFormatter(config={"timezone": "UTC", "tool_json": "none"})
    document = RenderDocument(title="My conversation", conversation_origin=origin, default_model_slug=slug,
                              create_time=0, turns=[
        RenderTurn(role="user", turn_id="u", content="Example"),
        RenderTurn(role="assistant", turn_id="a", content="    first()\n\nAnother\n\n    second()",
                   media_items=[MediaItem(kind="file", label="plot", url="artifacts/plot.png",
                                          metadata={"local_path": "artifacts/plot.png"})]),
    ])
    html = formatter.format_document(document)
    assert '<h1 class="title">My conversation</h1>' in html
    assert f'<strong class="reading-model">{expected}</strong>' in html
    assert '1970-01-01' in html and '2 turns' in html
    for key in ("images", "code"):
        assert html.count(f'href="#view-{key}"') == html.count(f'id="view-{key}"') == 1
    assert 'href="#view-uploads"' not in html
    assert 'class="reading-nav"' not in formatter.format_document(RenderDocument())


def test_turn_headers_expose_source_identity_and_precision_without_expanding() -> None:
    uid = "2b00e606-e7b5-41d3-8bdd-cfa908c38994"
    document = RenderDocument(default_model_slug="gpt-6", turns=[
        RenderTurn(role="user", turn_id="user-id", content="Question", timestamp=0),
        RenderTurn(role="assistant", turn_id=uid, content="Answer", timestamp=1.359,
                   metadata={"model_slug": "gpt-6"}),
        RenderTurn(role="assistant", turn_id="another", content="Later",
                   metadata={"model_slug": "model<2>"}),
        RenderTurn(role="assistant", turn_id="last", content="No per-turn model"),
    ])
    html = HTMLFormatter({"timezone": "UTC"}).format_document(document)
    articles = html.split('<article class="block ')[1:]
    assert len(articles) == 4
    for article, turn in zip(articles, document.turns):
        header = article.split('<div class="content">')[0]
        assert "<details" not in header
        assert f'Turn: <code style="overflow-wrap:anywhere">{turn.turn_id}</code><br>Time:' in header
    assert 'class="turn-model"' not in articles[0]
    assert 'Time: 1970-01-01 00:00:00.000 UTC (UTC+00:00)' in articles[0]
    assert '<h3>Assistant</h3>\n<span class="turn-model">Model: gpt-6</span>' in articles[1]
    assert 'Time: 1970-01-01 00:00:01.359 UTC (UTC+00:00)' in articles[1]
    assert 'Model: model&lt;2&gt;' in articles[2] and 'Time: Not provided' in articles[2]
    assert 'Default model: gpt-6' in articles[3]


def test_exported_layouts_render_static_previews_and_keep_source() -> None:
    diagram = '<box>\n<svg viewBox="0 0 120 60" width="100%"><rect x="2" y="2" width="116" height="56" fill="#123456"/>\n<text x="60" y="30" textAnchor="middle" fontSize="12">Flow</text></svg>\n<caption>Example diagram</caption>\n</box>'
    cards = '<box gap={3}>\n  <row>\n    **First card**\n\n    This text survives.\n  </row>\n</box>'
    steps = '<box>\n  <grid columns={3}>\n    {#each [{n:"1",t:"Start"},{n:"2",t:"Finish"}] as step}\n      <grid-item><text>{step.n}</text><text>{step.t}</text></grid-item>\n    {/each}\n  </grid>\n</box>'
    fenced = '```text\n<box><text>Code example</text></box>\n```'
    content = "\n\n".join(["Before", diagram, cards, steps, fenced, "After <MemoryCite />"])
    turn = RenderTurn(role="assistant", turn_id="preview", timestamp=100, content=content, metadata={
        "context_citations": [{"title": "Earlier chat", "attribution": "Past chat", "snippet": "Prior context."}],
    })
    document = RenderDocument(turns=[turn])
    md = MarkdownFormatter().format_document(document)
    html = HTMLFormatter().format_document(document)
    assert_rendered_parity(md, html)
    assert turn.content == content
    assert html.count('class="exported-widget"') == 3 and html.count("<svg") == 1
    assert '<strong>First card</strong>' in html
    assert 'text-anchor="middle" font-size="12"' in html
    for output in (html, md):
        svg = next(node for node in Fragment(output).root.walk() if node.tag == "svg")
        assert (svg.attrs["viewbox"], svg.attrs["width"], svg.attrs["height"]) == ("0 0 120 60", "640", "320")
        assert "max-width:100%;height:auto" in svg.attrs["style"]
        label = next(node for node in svg.walk() if node.tag == "text")
        assert label.attrs["style"] == "text-anchor:middle;font-size:12px"
    widgets = [node for node in Fragment(html).root.walk() if node.attrs.get("class") == "exported-widget"]
    for widget, source in zip(widgets, (diagram, cards, steps), strict=True):
        assert next(node.text() for node in widget.walk() if node.tag == "code") == source
    assert html.count('class="widget-grid-item"') == 2
    assert "&lt;box&gt;&lt;text&gt;Code example" in html and fenced in md
    assert "MemoryCite" not in html and "Prior context." in html


def test_static_layout_expands_literal_platform_list_and_arrows() -> None:
    layout = (
        '<box border>\n<box align="center" background="surface-secondary">**One account**</box>\n'
        '<grid columns={3}>\n'
        '{#each ["First [mobile]","Second","Third ＜script＞"] as platform}\n'
        '<grid-item><box border align="center"><text>{platform}</text></box></grid-item>\n'
        '{/each}\n</grid>\n<row justify="center"><icon name="arrow-down" color="secondary"/></row>\n'
        '<box border align="center">**Shared services**</box>\n</box>'
    )
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="platforms", timestamp=100, content=layout)])
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    assert_rendered_parity(md, html)
    for output in (html, md):
        nodes = list(Fragment(output).root.walk())
        grid = next(node for node in nodes if node.attrs.get("class") == "widget-grid")
        assert grid.attrs.get("style") == "--widget-columns:3"
        assert [node.text() for node in grid.walk() if node.attrs.get("class") == "widget-grid-item"] == [
            "First [mobile]", "Second", "Third ＜script＞",
        ]
        assert any(node.attrs.get("class") == "widget-arrow" and node.text() == "↓" for node in nodes)
        assert next(node.text() for node in nodes if node.tag == "code" and node.text().startswith("<box")) == layout
        assert not any(node.tag in {"script", "iframe"} for node in nodes)


@pytest.mark.parametrize("unsafe", [
    '<svg viewBox="0 0 120 60" onload="alert(1)"><text>Diagram</text></svg>',
    '<svg><image href="https://example.test/pixel"/></svg>',
    '<svg><foreignObject><script>alert(1)</script></foreignObject></svg>',
    '<svg><rect fill="url(https://example.test/pixel)"/></svg>',
    '<grid>{#each remote() as item}<text>{item}</text>{/each}</grid>',
    '<grid>{#each ["One", remote()] as item}<text>{item}</text>{/each}</grid>',
    '<grid>{#each ["One"] as item}<text>{item.toString()}</text>{/each}</grid>',
])
def test_unsupported_widget_does_not_enable_archived_markup(unsafe: str) -> None:
    source = f'<box>\n{unsafe}\n</box>'
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="unsafe", content=source)])
    for output in (HTMLFormatter().format_document(document), MarkdownFormatter().format_document(document)):
        assert "Interactive layout not available" in output
        assert next(node.text() for node in Fragment(output).root.walk() if node.tag == "code" and "<box>" in node.text()) == source
        assert not any(node.tag in {"svg", "script", "img", "iframe"} for node in Fragment(output).root.walk())


def test_widget_text_is_inert_after_unicode_normalization() -> None:
    source = '<box>\n<text>＜script＞ &lt;img src=x onerror=alert(1)&gt; café</text>\n</box>'
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="unicode", content=source)])
    for output in (HTMLFormatter().format_document(document), MarkdownFormatter().format_document(document)):
        tree = Fragment(output).root
        assert not any(node.tag in {"script", "img"} for node in tree.walk())
        preview = next(node for node in tree.walk() if node.attrs.get("class") == "widget-text")
        assert "＜script＞ <img src=x onerror=alert(1)> café" in preview.text()


def test_work_chart_and_file_directives_in_assistant_prose() -> None:
    chart = {"chartType": "bar", "meta": {"title": "Sales"}, "xKey": "month",
             "series": [{"dataKey": "base"}, {"dataKey": "plus"}],
             "data": [{"month": "October", "base": 32, "plus": 25}]}
    marker = "\ue200genui\ue202" + json.dumps({"charts_widget_v2": {"content": chart}}) + "\ue201"
    source = ':codex-file-citation{path="sandbox:/workspace/scratch/upload/sales.csv" purpose="source"}'
    content = "\n\n".join([
        '\ue200visualize\ue202{"path":"/workspace/sales.html"}\ue201',
        marker, f"Sources: {source}.",
        '\ue200genui\ue202{"suggest_automation":{"label":"Review sales"}}\ue201',
        f"`{source}`", f"```\n{marker}\n```",
    ])
    raw = {"title": "Work", "current_node": "a", "mapping": {"a": {
        "id": "a", "parent": None, "children": [], "message": {
            "id": "a", "author": {"role": "assistant"}, "recipient": "all", "create_time": 100,
            "content": {"content_type": "text", "parts": [content]}, "metadata": {},
        },
    }}}
    parsed = parse_source(raw).conversation
    text = parsed["mapping"]["a"]["message"]["content"]["parts"][0]
    assert "[sales.html](sandbox:/workspace/sales.html)" in text
    assert "Sources: [sales.csv](sandbox:/workspace/scratch/upload/sales.csv)【" in text
    assert parsed["mapping"]["a"]["message"]["metadata"]["content_references"][0]["title"] == "sales.csv"
    assert "Suggested automation:** Review sales" in text
    assert text.count(source) == text.count(marker) == 1  # Only in code.
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="a", content=text)])
    html = HTMLFormatter(config={"tool_json": "none"}).format_document(doc)
    md = MarkdownFormatter().format_document(doc)
    assert html.count("Chart.js v4.4.1") == 1 and "<script src=" not in html
    assert "<script" not in md and "Chart.js v" not in md
    for output in (html, md):
        assert output.count('<figure class="exported-chart"') == 1
        assert 'data-kind="bar" data-axis="x"' in output
        assert '<svg viewBox=' in output
        assert "<td>October</td><td>32</td><td>25</td>" in output


def test_ipad_export_badge_links_image_and_follow_up() -> None:
    content = (
        '<badge color="success">Created</badge> <text color="secondary" size="xs">ZIP archive</text>\n\n'
        '<box border>\n'
        '  <row><icon name="archive"/><spacer/><badge>ZIP</badge></row>\n'
        '  <title color="success" tabularNums>$12.34</title>\n'
        '  <title>$5.67</title>\n'
        '  [Download archive](artifacts/generated/sample.zip)\n'
        '</box>\n\n'
        '<AsyncImage query=""/> \n'
        '![Monthly revenue](artifacts/generated/revenue.png)\n\n'
        '- <Link ref="turn9search1" title="Recorded link"/> — description.\n'
        '- <Link ref="turn9search2" title="Unknown link"/> — description.\n'
        '- <Link ref="turn9search3" title="Ambiguous link"/> — description.\n\n'
        '<FollowUp value="Draft another example" query="Do not run this tool prompt."/>\n\n'
        '```text\n<AsyncImage query=""/>\n```'
    )

    def result(index: int, url: str) -> dict:
        return {"ref_id": {"turn_index": 9, "ref_type": "search", "ref_index": index}, "url": url}

    raw = {"title": "iPad fixture", "current_node": "a", "mapping": {"a": {
        "id": "a", "parent": None, "children": [], "message": {
            "id": "a", "author": {"role": "assistant"}, "recipient": "all", "create_time": 100,
            "content": {"content_type": "text", "parts": [content]},
            "metadata": {"search_result_groups": [{"entries": [
                result(1, "https://example.test/recorded"),
                result(3, "https://example.test/ambiguous"),
                result(3, "https://example.test/other"),
            ]}]},
        },
    }}}
    conversation = Conversation.model_validate(parse_source(raw).conversation)
    try:
        DocumentContext.initialize(conversation=conversation)
        doc = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    for output in (html, md):
        nodes = list(Fragment(output).root.walk())
        assert any(n.attrs.get("class") == "widget-badge widget-color-success" and n.text() == "Created" for n in nodes)
        assert any(n.attrs.get("class") == "widget-title widget-color-success widget-tabular" and n.text() == "$12.34" for n in nodes)
        assert any(n.attrs.get("class") == "widget-title" and n.text() == "$5.67" for n in nodes)
        assert any(n.tag == "a" and n.attrs.get("href") == "artifacts/generated/sample.zip" for n in nodes)
        assert "Suggested follow-up:" in output and "Draft another example" in output
        assert "Do not run this tool prompt." not in output
        assert "Interactive layout not available" not in output
    nodes = list(Fragment(html).root.walk())
    image = next(n for n in nodes if n.tag == "img" and n.attrs.get("alt") == "Monthly revenue")
    assert image.attrs["src"] == "artifacts/generated/revenue.png"
    assert "max-width:100%;max-height:30rem;width:auto;height:auto" == image.attrs["style"]
    assert any(n.tag == "a" and n.text() == "Recorded link" and n.attrs.get("href") == "https://example.test/recorded" for n in nodes)
    assert any(n.tag == "li" and "Unknown link" in n.text() for n in nodes)
    assert any(n.tag == "li" and "Ambiguous link" in n.text() for n in nodes)
    assert not any(n.tag == "a" and n.text() in {"Unknown link", "Ambiguous link"} for n in nodes)
    assert any(n.tag == "code" and n.text().strip() == '<AsyncImage query=""/>' for n in nodes)


def test_saved_place_rows_and_map_use_matching_structured_references() -> None:
    thumbnail = "https://images.openai.com/static-rsc-4/preview?purpose=preview"
    content = (
        '<row align=start gap={3}>\n  <AsyncImage ref="turn1business5" aspectRatio="4:3" maxWidth="116px"/>\n'
        '  <box><text>Visit this site.</text></box>\n'
        '  **<Entity ref="turn1business5" value={turn1business5.name}/>**\n</row>\n\n'
        '<MapWidgetV2 title="City tour" points={[{"ref":"turn1business5","icon":"x"}]}/>\n\n'
        '<MapWidgetV2 title="Other city" points={[{"ref":"turn1business5","icon":"x"}]}/>'
    )
    reference = {"turn_index": 1, "ref_type": "business", "ref_index": 5}
    raw = {"title": "City fixture", "current_node": "a", "mapping": {"a": {
        "id": "a", "parent": None, "children": [], "message": {
            "id": "a", "author": {"role": "assistant"}, "recipient": "all", "create_time": 100,
            "content": {"content_type": "text", "parts": [content]},
            "metadata": {"content_references": [{
                "type": "client_defined_widget", "category": "map", "refs": [reference],
                "data": {"title": "City tour", "points": [{
                    "name": "Example Museum", "refs": [reference], "latitude": 40.1, "longitude": -74.3,
                    "entity": {"website_url": "https://example.test/museum", "reconciled_thumbnails": [
                        {"obfuscated_provider": "image-places", "image_url": thumbnail},
                    ]},
                }]},
            }]},
        },
    }}}
    convo = Conversation.model_validate(parse_source(raw).conversation)
    try:
        DocumentContext.initialize(conversation=convo)
        doc = TurnProcessorV2().process_conversation(convo)
    finally:
        DocumentContext.reset()
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    for output in (html, md):
        nodes = list(Fragment(output).root.walk())
        row = next(n for n in nodes if n.attrs.get("class") == "widget-row")
        assert any(n.tag == "img" and n.attrs.get("src") == thumbnail for n in row.walk())
        assert any(n.tag == "a" and n.text() == "Example Museum" and n.attrs["href"] == "https://example.test/museum" for n in row.walk())
        assert "40.10000, -74.30000" in output
        plot = next(n for n in nodes if n.attrs.get("class") == "exported-widget coordinate-plot")
        assert sum(n.tag == "circle" for n in plot.walk()) == 1
        assert "No matching map points in the export." in output
        assert "Interactive layout not available" not in output
        assert "MapWidgetV2" not in output


@pytest.mark.parametrize("values,expected,markers", [
    ({"a": 1, "b": 0, "c": -4}, "Discriminant: 16. Roots: -2, 2.", 2),
    ({"a": 1, "b": -2, "c": 1}, "Discriminant: 0. Repeated root: 1.", 1),
    ({"a": 1, "b": 0, "c": 4}, "No real roots (two complex roots).", 0),
    ({"a": 0, "b": 2, "c": -4}, "Linear equation. Root: 2.", 1),
])
def test_quadratic_widget_has_static_parity_and_html_controls(values, expected, markers) -> None:
    source = '<LearningViz type_id="QUADRATIC_FORMULA" initial_values={' + json.dumps(values) + '}/>'
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="learning", timestamp=100, content="Before\n\n" + source + "\n\nAfter")])
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    assert_rendered_parity(md, html)
    for output in (html, md):
        tree = Fragment(output).root
        widget = next(node for node in tree.walk() if node.attrs.get("class") == "quadratic-preview")
        assert expected in widget.text()
        assert any(node.tag == "mfrac" for node in widget.walk())
        assert any(node.attrs.get("class") == "quadratic-grid-x" and "-5" in node.text() for node in widget.walk())
        assert any(node.attrs.get("class") == "quadratic-grid-y" for node in widget.walk())
        assert sum(node.tag == "circle" and node.attrs.get("visibility") == "visible" for node in widget.walk()) == markers
        assert next(node.text() for node in tree.walk() if node.tag == "code" and node.text().startswith("<LearningViz")) == source
        assert not any(node.tag in {"iframe", "script"} for node in widget.walk())
    assert html.count("<script>") == 1 and "<script" not in md
    assert "field.type = 'range'" in html


@pytest.mark.parametrize("source", [
    '<LearningViz type_id="UNSUPPORTED" initial_values={{"a":1,"b":0,"c":-4}}/>',
    '<LearningViz type_id="QUADRATIC_FORMULA" initial_values={{"a":true,"b":0,"c":-4}}/>',
    '<LearningViz type_id="QUADRATIC_FORMULA" initial_values={{"a":alert(1),"b":0,"c":-4}}/>',
])
def test_unsupported_learning_widget_is_inert(source: str) -> None:
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="unsupported", content=source)])
    for output in (HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)):
        assert "Interactive layout not available" in output
        assert "<script" not in output and 'class="quadratic-preview"' not in output


def test_tex_renders_in_html_and_survives_markdown() -> None:
    inline = r"\(\sqrt{9} \ne \pm 3\)"
    display = "\\[\n\\frac{x}{2}=3\n\\]"
    prose = f"Inline **{inline}** and prices $5 or $10.\n\n{display}\n\n$$x^2=9$$"
    code = f"An inline example: " + chr(96) + inline + chr(96) + "\n\n" + chr(96) * 3 + "\n" + display + "\n" + chr(96) * 3
    writing = f'<WritingBlock variant="chat_message">Draft with {inline}.</WritingBlock>'
    content = "\n\n".join([prose, code, writing])
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="math", timestamp=100, content=content)])
    html = HTMLFormatter().format_document(doc)
    markdown = MarkdownFormatter().format_document(doc)
    assert prose in markdown and code in markdown
    assert "<?xml" not in html and "<script" not in html
    root = Fragment(html).root
    formulas = [node for node in root.walk() if node.tag == "math"]
    assert [node.attrs["display"] for node in formulas] == ["inline", "block", "block", "inline"]
    assert any(node.tag == "msqrt" for node in formulas[0].walk())
    assert any(node.tag == "mfrac" for node in formulas[1].walk())
    assert any(node.tag == "msup" for node in formulas[2].walk())
    assert "≠" in formulas[0].text() and "±" in formulas[0].text() and "$5 or $10" in root.text()
    card = next(node for node in root.walk() if node.attrs.get("class") == "writing-card")
    assert any(node is formulas[3] for node in card.walk())
    assert_rendered_parity(markdown, html)


def test_colon_writing_directive_renders_email_card_in_both_formats() -> None:
    opening = ':::writing{variant="email" id="58394" subject="Re: Fish &amp; Chips"}'
    card = opening + "\nHello,\n\n**Draft text.**\n\n~~~text\n:::\n~~~\n\nLast paragraph.\n:::"
    body = "Before the draft.\n\n" + card + "\n\nAfter the draft.\n\n~~~markdown\n" + card + "\n~~~"
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="draft", timestamp=100, content=body)])
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    for output in (html, md):
        nodes = list(Fragment(output).root.walk())
        cards = [node for node in nodes if node.attrs.get("class") == "writing-card"]
        assert len(cards) == 1
        assert "Email draft" in cards[0].text() and "Subject: Re: Fish & Chips" in cards[0].text()
        assert "To:" not in cards[0].text() and "Last paragraph." in cards[0].text()
        assert any(node.tag == "strong" and node.text() == "Draft text." for node in cards[0].walk())
        assert "After the draft." not in cards[0].text() and "After the draft." in output
        assert not any(node.tag in {"script", "form", "button"} for node in cards[0].walk())
    assert_rendered_parity(md, html)


def test_unclosed_writing_directive_leaves_prose_in_place() -> None:
    text = ':::writing{variant="email" subject="Unclosed"}\n\nLeave this text intact.'
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="unclosed", content=text)])
    for output in (HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)):
        assert 'class="writing-card"' not in output and "Leave this text intact." in output


@pytest.mark.parametrize("source", [r"\(\frac\)", r"\(\href{https://example.test}{x}\)", r"\(\style{background:red}{x}\)", r"\(\unsupported{x}\)"])
def test_malformed_or_active_tex_keeps_literal_source(source: str) -> None:
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="unsupported-math", content=source)])
    html = HTMLFormatter().format_document(doc)
    assert f"<code>{source}</code>" in html
    assert "<math" not in html and 'href="https://example.test' not in html


@pytest.mark.parametrize("kind,layout", [("line", None), ("bar", "vertical"), ("bar", None)])
def test_chart_and_writing_block_use_data_and_preserve_order(kind: str, layout: str | None) -> None:
    chart = json.dumps({
        "chartType": kind, "layout": layout, "meta": {"title": "Sample chart"},
        "xKey": "period", "series": [{"dataKey": "count", "label": "Count"}],
        "data": [{"period": "One", "count": 4}, {"period": "Two", "count": 9}],
    }, separators=(",", ":"))
    markup = "<Chart content={" + chart + "}/>"
    content = (
        'Before\n\n<WritingBlock variant="email" recipient="test@example.test" subject="Fixture">Hello.\n\n'
        '**Formatted draft.**\n\n&lt;script&gt; remains text.</WritingBlock>\n\n'
        '<grid columns={2}>\n  <grid-item><box><title>One</title></box></grid-item>\n</grid>\n\n'
        + markup + "\n\nAfter"
    )
    doc = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="structured", timestamp=100, content=content)])
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    assert_rendered_parity(md, html)
    tree = Fragment(html).root
    card = next(node for node in tree.walk() if node.attrs.get("class") == "writing-card")
    assert "Email draft" in card.text() and "Subject: Fixture" in card.text()
    assert any(node.tag == "strong" and node.text() == "Formatted draft." for node in card.walk())
    assert not any(node.tag in {"script", "form", "button"} for node in card.walk())
    assert 'class="widget-grid-item"' in html and 'aria-label="Sample chart"' in html
    assert ('<polyline' in html) == (kind == "line")
    axis = "y" if kind == "bar" and layout == "vertical" else "x"
    assert f'data-kind="{kind}" data-axis="{axis}"' in html
    assert html.count("Chart.js v4.4.1") == 1 and "Chart.js v" not in md
    assert '<td>One</td><td>4</td>' in html and '<td>Two</td><td>9</td>' in html
    assert html.index("Before") < html.index('class="writing-card"') < html.index('aria-label="Sample chart"') < html.index("After")


def test_modern_native_citations_resolve_only_exported_matches() -> None:
    def node(identifier: str, role: str, text: str, *, parent: str | None = None, children: list[str] | None = None, **metadata) -> dict:
        return {"id": identifier, "parent": parent, "children": children or [], "message": {
            "id": identifier, "author": {"role": role}, "recipient": "all", "create_time": 100,
            "content": {"content_type": "text", "parts": [text]}, "metadata": metadata,
        }}

    def result(index: int, url: str) -> dict:
        return {"ref_id": {"turn_index": 9, "ref_type": "search", "ref_index": index}, "url": url, "title": "Exact source",
                "pub_date": 1789370922, "authors": ["Example Author"], "source_name": "Example Publisher",
                "snippet": "Escaped ＜script＞ and <img src=x> inside a snippet. " + "Long exported preview. " * 30}

    image_group = '\ue200image_group\ue202{"query":["sample search"]}\ue201'
    content = (
        'Web <Cite refs={["turn9search1","turn9search2"]}/>. '
        'File <FileCite ref="turn8file0" line_range_start={2} line_range_end={3}/>. '
        'Elsewhere <FileCite ref="turn8file1" line_range_start={1} line_range_end={1}/>. '
        'See the <Link url="https://example.test/notes" title="notes"/>.'
        "\n\n" + image_group +
        '\n\n' + chr(96) * 3 + 'text\n<Cite ref="turn9search1"/>\n' + chr(96) * 3
    )
    raw = {"title": "Reference fixture", "current_node": "a", "mapping": {
        "other": node("other", "tool", 'Use ref_id "turn8file1" to reference this file.\n[L1] Wrong exchange', children=["u"]),
        "u": node("u", "user", "Question", parent="other", children=["tool"]),
        "tool": node("tool", "tool", 'Use ref_id "turn8file0" to reference this file.\n[L1] Not cited\n[L2] Matched excerpt\n[L3] Another cited line', parent="u", children=["a"]),
        "a": node("a", "assistant", content, parent="tool",
                  search_result_groups=[{"entries": [result(1, "https://example.test/report.pdf")]}],
                  content_references=[{"type": "image_group", "matched_text": image_group, "images": [
                      {"image_result": {"url": "https://example.test/source", "original_content_url": "https://example.test/image.png", "title": "Example image"}},
                      {"image_result": {"url": "javascript:alert(1)", "content_url": "https://user:pass@example.test/not-safe"}},
                  ]}]),
    }}
    original = deepcopy(raw)
    parsed = parse_source(raw)
    conversation = Conversation.model_validate(parsed.conversation)
    try:
        DocumentContext.initialize(conversation=conversation)
        doc = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    assert raw == original
    body = next(n for n in Fragment(html).root.walk() if "assistant-block" in n.attrs.get("class", "").split())
    hrefs = [n.attrs.get("href") for n in body.walk() if n.tag == "a" and n.attrs.get("href")]
    assert hrefs.count("https://example.test/report.pdf") == 1
    assert hrefs.count("https://example.test/notes") == 1
    assert hrefs.count("https://example.test/source") == 1
    assert hrefs.count("https://example.test/image.png") == 2
    images = [n for n in body.walk() if n.tag == "img"]
    assert len(images) == 1 and images[0].attrs["src"] == "https://example.test/image.png"
    assert images[0].attrs["alt"] == "Example image" and images[0].attrs["referrerpolicy"] == "no-referrer"
    artifacts = next(n for n in body.walk() if n.tag == "details" and any(c.tag == "summary" and c.text() == "Artifacts" for c in n.walk()))
    assert any(n.tag == "a" and n.attrs.get("href") == "https://example.test/image.png" for n in artifacts.walk())
    assert not any(n.tag == "img" for n in artifacts.walk())
    assert "![Example image](https://example.test/image.png)" in md
    assert sum(href.startswith("#ref-target-") for href in hrefs) == 2
    for output in (html, md):
        assert "Source not in export: turn9search2" in output
        assert "File source not in export: turn8file1" in output
        assert "Matched excerpt" in output
        assert "Image search results:" in output and "sample search" not in output
        assert "Example Author. (2026)." in output and "Example Publisher." in output
        assert "Exported source preview:" in output and "Exported file excerpt:" in output
        assert output.count("Long exported preview.") < 12
        assert "Exported file excerpt (turn8file1" not in output
        # Allow only the exact static disclosure handler, never code from a reference.
        assert output.count(_REFERENCE_NAVIGATION) == (1 if output == html else 0)
        markup = output.replace(_REFERENCE_NAVIGATION, "", 1)
        assert not any(n.tag == "script" or (n.tag == "img" and n.attrs.get("src") != "https://example.test/image.png") for n in Fragment(markup).root.walk())
    assert '&lt;Cite ref=&quot;turn9search1&quot;/&gt;' in html
    for formatter in (HTMLFormatter, MarkdownFormatter):
        compact = formatter({"reference_style": "compact"}).format_document(doc)
        assert "Exact source" in compact and "Exported source preview:" in compact
        assert "Example Author. (2026)." not in compact and "Example Publisher." not in compact


@pytest.mark.parametrize("ambiguous", [False, True])
def test_async_image_group_restores_only_bound_thumbnail_urls(ambiguous: bool) -> None:
    raw_tag = '<AsyncImageGroup query={["example"]} aspectRatio="5:4" layout="carousel"/>'
    full = "https://images.openai.com/static-rsc-4/full?purpose=fullsize"
    thumb = "https://images.openai.com/static-rsc-4/thumb?purpose=inline"
    source = "https://example.test/source"
    hidden = {"type": "hidden", "matched_text": "", "safe_urls": [source, full, thumb, "https://example.test/unrelated"]}
    raw = {"current_node": "a", "mapping": {"a": {"id": "a", "parent": None, "children": [], "message": {
        "id": "a", "author": {"role": "assistant"}, "recipient": "all", "create_time": 100,
        "content": {"content_type": "text", "parts": ["Before\n\n" + raw_tag + "\n\nAfter\n\n" + chr(96) + raw_tag + chr(96)]},
        "metadata": {"content_references": [hidden] * (2 if ambiguous else 1)},
    }}}}
    raw_before = deepcopy(raw)
    conversation = Conversation.model_validate(parse_source(raw).conversation)
    try:
        DocumentContext.initialize(conversation=conversation)
        doc = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()
    html, md = HTMLFormatter().format_document(doc), MarkdownFormatter().format_document(doc)
    assert_rendered_parity(md, html)
    assert raw == raw_before
    rendered = Fragment(html).root
    assert next(el.text() for el in rendered.walk() if el.tag == "code" and "AsyncImageGroup" in el.text()) == raw_tag
    images = [el for el in rendered.walk() if el.tag == "img"]
    if ambiguous:
        assert not images and "No unambiguous saved thumbnails" in html
    else:
        assert len(images) == 1 and images[0].attrs["src"] == thumb
        assert images[0].attrs["class"] == "image-search-thumbnail"
        assert html.count(f'href="{full}"') == 2 and html.count(f'href="{source}"') == 1
        assert html.index("Before") < html.index(thumb) < html.index("After")
        assert f"[![Search thumbnail 1]({thumb})]({full})" in md
    assert "https://example.test/unrelated" not in html


@pytest.mark.parametrize("json_mode", ["readable", "pretty", "raw"])
@pytest.mark.parametrize("index", [False, True])
def test_formatter_semantic_parity(json_mode: str, index: bool) -> None:
    document = RenderDocument(
        title="Parity fixture", conversation_id="fixture", create_time=100,
        system_context=[SystemContextEntry(title="Profile", content="Preserved user preferences.")],
        turns=[
            RenderTurn(role="user", turn_id="question", timestamp=100, content="Please preserve **all** of this."),
            RenderTurn(role="assistant", turn_id="answer", timestamp=101,
                content="Answer:\n- First **point**\n- Second point\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n```python\nprint(\"fixture\")\n```",
                metadata={"model_slug": "fixture-model", "context_citations": [{"attribution": "Past chat", "title": "Earlier chat", "url": "/c/earlier", "snippet": "Preserved excerpt."}]},
                tools_used=[
                    ToolActivityItem(category="tool_call", title="Tool call: terminal", turn_id="call", content='{"command":"printf \\"hello\\"\\n"}', metadata={"pair_id": "call", "tool_name": "terminal"}),
                    ToolActivityItem(category="tool_output", title="Result", turn_id="result", content='{"output":"first\\nsecond","exit_code":0}', metadata={"pair_id": "call", "tool_name": "terminal"}),
                    ToolActivityItem(category="reasoning", title="Reasoning", content="Planning **carefully**.\n\nKeep this explanation."),
                ],
                media_items=[MediaItem(kind="file", label="sample.csv", url="artifacts/sample.csv", metadata={"local_path": "artifacts/sample.csv", "mime_type": "text/csv", "table_rows": [["x", "y"], ["1", "2"]]})]),
        ],
    )
    original = deepcopy(document)
    config = {"timezone": "UTC", "turn_index": index, "tool_json": json_mode}
    markdown = MarkdownFormatter(config).format_document(document)
    html = HTMLFormatter(config).format_document(document)
    assert_rendered_parity(markdown, html)
    for output in (markdown, html):
        assert "fixture-model" in output and "Preserved user preferences." in output
        assert "artifacts/sample.csv" in output and "Preserved excerpt." in output
    assert document == original


@pytest.mark.parametrize("source", ["chatgpt", "work", "dots", "hermes"])
def test_source_adapter_output_parity(source: str) -> None:
    question, answer = "Preserved fixture question.", "Answer:\n- First point\n- Second point"
    if source in {"chatgpt", "work"}:
        raw = {"title": "Fixture", "conversation_origin": "tpp" if source == "work" else None, "mapping": {
            uid: {"id": uid, "parent": parent, "message": {"id": uid, "author": {"role": role}, "create_time": stamp, "content": {"content_type": "text", "parts": [text]}}}
            for uid, parent, role, stamp, text in [("q", None, "user", 100, question), ("a", "q", "assistant", 101, answer)]}}
    elif source == "dots":
        raw = {"format": "loggpt.dots", "format_version": 1, "title": "Fixture Dot", "conversation_id": "room", "create_time": 1793534400, "update_time": 1793534460, "source": {"kind": "dots", "scope": "main_timeline", "history_complete": True}, "dot": {"id": "dot"}, "room": {"id": "room", "members": [{"account_user_id": "human"}, {"account_user_id": "agent", "aeon_id": "dot"}]}, "messages": [
            {"id": uid, "role": "user", "account_user_id": sender, "created_at": stamp, "content": {"text": text}}
            for uid, sender, stamp, text in [("q", "human", "2026-11-01T12:00:00Z", question), ("a", "agent", "2026-11-01T12:01:00Z", answer)]]}
    else:
        raw = {"session_id": "fixture", "title": "Fixture Hermes", "exported_at": "2026-11-18T12:00:00Z", "message_count": 2, "messages": [
            {"id": stamp, "message_uid": uid, "session_id": "fixture", "role": role, "timestamp": stamp, "content": text}
            for uid, role, stamp, text in [("q", "user", 100, question), ("a", "assistant", 101, answer)]]}
    if source in {"chatgpt", "work"}:
        marker = "\ue200cite\ue202turn0search1\ue201"
        message = raw["mapping"]["a"]["message"]
        message["content"]["parts"][0] += "\n\nA cited claim." + marker
        message["metadata"] = {"content_references": [{"type": "grouped_webpages", "matched_text": marker, "items": [{"title": "Fixture source", "url": "https://example.org/source", "snippet": "Source excerpt."}]}]}
    conversation = Conversation.model_validate(parse_source(raw).conversation)
    try:
        DocumentContext.initialize(conversation=conversation)
        document = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()
    config = {"timezone": "America/Chicago", "turn_index": True}
    markdown = MarkdownFormatter(config).format_document(document)
    html = HTMLFormatter(config).format_document(document)
    assert_rendered_parity(markdown, html)
    assert [turn.role for turn in document.turns] == ["user", "assistant"]
    for output in (markdown, html):
        assert question in output and "First point" in output and "Second point" in output
        if source in {"chatgpt", "work"}:
            assert "https://example.org/source" in output
            assert 'href="#ref-source-' in output or '](#ref-source-' in output
            assert 'href="#ref-target-' in output


@pytest.mark.parametrize("damage", ["body", "code", "link", "anchor", "summary", "role", "time", "model"])
def test_parity_check_detects_missing_content(damage: str) -> None:
    html = '<article class="block"><a id="turn-fixture"></a><h3>Assistant</h3><p class="turn-metadata">Time: 2026-11-01 12:00 UTC</p><p class="turn-metadata">Model: fixture-model</p><div class="content"><p>Keep this text.</p></div><details><summary>Tool call</summary><pre><code>result</code></pre></details><a href="artifacts/data.csv">data</a></article>'
    markdown = html
    assert_rendered_parity(markdown, html)
    replacements = {"body": ("Keep this text.", "Missing text."), "code": ("result", "lost result"), "link": ("artifacts/data.csv", "missing.csv"), "anchor": ("turn-fixture", "turn-missing"), "summary": ("Tool call", "Missing activity"), "role": ("Assistant", "User"), "time": ("12:00 UTC", "13:00 UTC"), "model": ("fixture-model", "wrong-model")}
    before, after = replacements[damage]
    with pytest.raises(AssertionError):
        assert_rendered_parity(markdown.replace(before, after), html)


@pytest.mark.parametrize("damage", ["bold", "italic", "inline-code", "list", "ordered-list", "table", "quote", "line-break", "link", "fenced-code", "turn-order"])
def test_visible_turn_formatting_cannot_silently_disappear(damage: str) -> None:
    content = "**Bold text** and *italic text* with `inline_code`.\n\n- First item\n  - Nested item\n- Last item\n\n1. First step\n2. Second step\n\nHard break  \ncontinued text with a [source](https://example.org/source).\n\n> Quoted text\n\n| Name | Value |\n| --- | --- |\n| item | 42 |\n\n```python\nprint(\"preserved\")\n```"
    document = RenderDocument(turns=[
        RenderTurn(role="user", turn_id="q", timestamp=1, content="Question"),
        RenderTurn(role="assistant", turn_id="a", timestamp=2, content=content),
    ])
    formatter = MarkdownFormatter({"timezone": "UTC"})
    markdown = formatter.format_document(document)
    html = HTMLFormatter({"timezone": "UTC"}).format_document(document)
    assert_visible_turn_parity(markdown, html)
    replacements = {"bold": ("**Bold text**", "Bold text"), "italic": ("*italic text*", "italic text"), "inline-code": ("`inline_code`", "inline_code"), "list": ("- First item", "First item"), "ordered-list": ("1. First step\n2. Second step", "First step\nSecond step"), "table": ("| --- | --- |", ""), "quote": ("> Quoted text", "Quoted text"), "line-break": ("Hard break\\\n", "Hard break\n"), "link": ("https://example.org/source", "https://example.org/wrong"), "fenced-code": ("```", "")}
    if damage == "turn-order":
        document.turns.reverse()
        damaged = formatter.format_document(document)
    else:
        damaged = markdown.replace(*replacements[damage])
    with pytest.raises(AssertionError, match="Visible turn"):
        assert_visible_turn_parity(damaged, html)


def test_visible_turn_acceptance_does_not_require_reasoning_or_tools() -> None:
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="answer", timestamp=1, content="Visible **answer**.\n\n- Keep this item", tools_used=[ToolActivityItem(category="reasoning", title="Reasoning", content="Extra exported activity.")]), RenderTurn(role="assistant", turn_id="orphan", timestamp=2, content="Extra standalone activity.", metadata={"activity_only": True})])
    html = HTMLFormatter().format_document(document)
    continuation = deepcopy(document)
    continuation.turns = continuation.turns[:1]
    continuation.turns[0].tools_used = []
    markdown = MarkdownFormatter().format_document(continuation)
    assert "Extra exported activity." in html and "Extra exported activity." not in markdown
    assert_visible_turn_parity(markdown, html)


def private_pairs() -> list[Path]:
    root = os.environ.get("EXTRACT_CHAT_REVIEW_DIR")
    if not root:
        return []
    pairs = sorted(Path(root).glob("*/*.html"))
    if not pairs:
        raise ValueError("EXTRACT_CHAT_REVIEW_DIR contains no extracted HTML/Markdown pairs")
    return pairs


@pytest.mark.parametrize("html_path", private_pairs())
def test_private_review_format_parity(html_path: Path) -> None:
    """Opt-in real samples stay outside Git; missing Markdown is a failure."""
    markdown_path = html_path.with_suffix(".md")
    assert markdown_path.is_file(), f"Missing Markdown companion: {markdown_path}"
    assert_visible_turn_parity(markdown_path.read_text(encoding="utf-8"), html_path.read_text(encoding="utf-8"))
