"""Static previews for a bounded subset of exported assistant layout markup."""

from collections.abc import Callable
from functools import lru_cache
from html import escape, unescape
from html.parser import HTMLParser
import json
from math import isfinite
import re

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.token import Token

from extract_chat.formatters.display_links import clean_markdown_links
from extract_chat.formatters.chart_previews import read_chart, render_chart
from extract_chat.formatters.math_rendering import use_math_rendering
from extract_chat.formatters.quadratic_preview import render_quadratic

_MAX_LINES = 400
_MAX_CHARS = 32_768
_ROOT = re.compile(r"<(box|row|grid|text|WritingBlock|Chart|LearningViz)(?=[\s>])")
_LAYOUT_ROOT = re.compile(r"<(?:box|row|grid)(?=[\s>])")
_WRITING_OPEN = re.compile(r'<WritingBlock((?:[ \t]+\w+="[^"\n]*")*)[ \t]*>')
_WRITING_ATTR = re.compile(r'(\w+)="([^"\n]*)"')
_WRITING_DIRECTIVE = re.compile(r':::writing\{[ \t]*((?:\w+="[^"\n]*"(?:[ \t]+\w+="[^"\n]*")*)?)[ \t]*\}[ \t]*')
_STATUS_LINE = re.compile(r'<badge(?:[ \t]+\w+="[^"<>\n]*")*>[^<>\n]+</badge>(?:[ \t]+<text(?:[ \t]+\w+="[^"<>\n]*")*>[^<>\n]+</text>)?[ \t]*')
_CHART_TAG = re.compile(r"<Chart[ \t]+content=\{")
_MEMORY = re.compile(r"(?<!\S)<MemoryCite[ \t]*/>[ \t]*(?=\r?$)", re.M)
_LAYOUT = {"box", "row", "grid", "grid-item", "text", "caption", "title", "badge"}
_COLORS = {"success", "warning", "danger", "secondary"}
_SVG_TAGS = {"svg", "g", "rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "text", "tspan", "title", "desc"}
_SVG_ATTRS = {
    "viewbox": "viewBox", "fillopacity": "fill-opacity", "strokeopacity": "stroke-opacity", "strokewidth": "stroke-width",
    "strokedasharray": "stroke-dasharray", "fontsize": "font-size", "fontweight": "font-weight",
    "textanchor": "text-anchor",
}
_SVG_VALUES = {
    "fill": r"(?:#[0-9a-fA-F]{3,8}|[a-zA-Z]{1,24})",
    "stroke": r"(?:#[0-9a-fA-F]{3,8}|[a-zA-Z]{1,24})",
    "text-anchor": r"(?:start|middle|end)",
    "d": r"[MmLlHhVvCcSsQqTtAaZz0-9 .,+\-Ee]+",
}
_SVG_NUMBER_ATTRS = set(
    "viewBox x y x1 y1 x2 y2 cx cy r rx ry width height points fill-opacity stroke-opacity stroke-width "
    "stroke-dasharray font-size font-weight".split()
)
_NUMBERS = r"[0-9 .,+%\-Ee]+"
_INLINE = MarkdownIt("commonmark", {"html": False}).disable(["autolink"])
_ANCHOR_TEXT = MarkdownIt("commonmark", {"html": False}).disable(["link", "image", "autolink"])
_WIDGET_IMAGE_URL = re.compile(
    r"(?:https://images\.openai\.com/static-rsc-[0-9]+/[A-Za-z0-9_-]+(?:\?purpose=(?:preview|inline))?"
    r"|(?:\.\./)?(?:[^/:?#]+/)?artifacts/cached-images/[a-f0-9]{64}\.(?:png|jpg|gif|webp|avif))"
)
_WRITING = use_math_rendering(MarkdownIt("commonmark", {"html": False}).enable("table").disable("image"))
_STRING = r'"(?:[^"\\\n]|\\.)*"'
_LOOP = re.compile(r'\{#each\s+\[((?:' + _STRING + r'|[^"\[\]\n])+)\]\s+as\s+([a-zA-Z]\w*)\}\s*(.*?)\s*\{/each\}', re.S)
_STEP = re.compile(r"\{\s*n\s*:\s*(" + _STRING + r")\s*,\s*t\s*:\s*(" + _STRING + r")\s*\}")
_ARROWS = {"arrow-down": "↓", "arrow-up": "↑", "arrow-left": "←", "arrow-right": "→"}


_render_image = _INLINE.renderer.rules["image"]


def _render_widget_image(tokens: list[Token], index: int, options: dict, env: dict) -> str:
    token = tokens[index]
    if not _WIDGET_IMAGE_URL.fullmatch(token.attrGet("src") or ""):
        return escape(token.content)
    token.attrSet("class", "widget-thumbnail")
    token.attrSet("loading", "lazy")
    token.attrSet("referrerpolicy", "no-referrer")
    token.attrSet("width", "116")
    return _render_image(tokens, index, options, env)


_INLINE.renderer.rules["image"] = _render_widget_image


def _fit_diagram(attributes: dict[str, str]) -> None:
    """Give the SVG intrinsic dimensions even if a viewer strips inline CSS."""
    try:
        _, _, width, height = map(float, re.split(r"[ ,]+", attributes.get("viewBox", "").strip()))
    except ValueError:
        return
    if not (isfinite(width) and isfinite(height) and width > 0 and height > 0):
        return
    ratio = height / width
    fit_width = 640 if ratio <= 0.7 else max(1, round(448 / ratio))
    fit_height = max(1, round(640 * ratio)) if ratio <= 0.7 else 448
    attributes.update(width=str(fit_width), height=str(fit_height))


def _literal_loop(match: re.Match[str]) -> str:
    """Expand bounded literal string or n/t lists, never evaluate expressions."""
    payload, name, template = match.groups()
    if payload.lstrip().startswith('"'):
        values = json.loads("[" + payload + "]")
        binding = "{" + name + "}"
        if not 1 <= len(values) <= 12 or not all(isinstance(value, str) for value in values):
            raise ValueError("Unsupported layout list")
        if not re.search(r">[ \t]*" + re.escape(binding) + r"[ \t]*<", template):
            raise ValueError("Unsupported layout binding")
        return "\n".join(template.replace(binding, escape(value)) for value in values)

    steps = list(_STEP.finditer(payload))
    if not 1 <= len(steps) <= 12 or not re.fullmatch(r"\s*X(?:\s*,\s*X)*\s*", _STEP.sub("X", payload)):
        raise ValueError("Unsupported layout loop")
    binding = re.compile(r"\{" + re.escape(name) + r"\.([nt])\}")
    if set(binding.findall(template)) != {"n", "t"}:
        raise ValueError("Unsupported layout bindings")
    result = []
    for step in steps:
        values = {"n": escape(json.loads(step[1])), "t": escape(json.loads(step[2]))}
        result.append(binding.sub(lambda entry: values[entry[1]], template))
    return "\n".join(result)


class _StaticLayout(HTMLParser):
    def __init__(self, charts: list[str], *, status: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[tuple[str, str]] = []
        self.in_svg = False
        self.charts = charts
        self.root_tags = {"badge", "text"} if status else {"box", "row", "grid", "text"}
        self.status = status

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.stack) >= 32 or (not self.stack and tag not in self.root_tags):
            raise ValueError("Unsupported layout nesting")
        if self.in_svg or tag == "svg":
            if tag not in _SVG_TAGS or (self.in_svg and tag == "svg"):
                raise ValueError("Unsupported SVG element")
            self.in_svg = True
            clean: dict[str, str] = {}
            for key, value in attrs:
                key = _SVG_ATTRS.get(key, key)
                if key == "xmlns" and value == "http://www.w3.org/2000/svg":
                    continue
                pattern = _SVG_VALUES.get(key) or (_NUMBERS if key in _SVG_NUMBER_ATTRS else None)
                if value is None or pattern is None or not re.fullmatch(pattern, value):
                    raise ValueError("Unsupported SVG attribute")
                clean[key] = value
            if tag == "svg":
                _fit_diagram(clean)
            attr = "".join(f' {key}="{escape(value, quote=True)}"' for key, value in clean.items())
            if tag == "svg":
                attr += ' role="img" aria-label="Exported diagram" style="display:block;margin:0 auto;max-width:100%;height:auto;max-height:448px;font-family:system-ui,sans-serif;font-style:normal"'
            elif tag in {"text", "tspan"}:
                # Presentation attributes alone lose to a viewer's global SVG CSS.
                # Use only the already allowlisted values; never copy source CSS.
                declarations = [f"{key}:{clean[key]}" for key in ("font-weight", "text-anchor") if key in clean]
                if size := clean.get("font-size"):
                    if re.fullmatch(r"\d+(?:\.\d+)?", size):
                        declarations.append(f"font-size:{size}px")
                if declarations:
                    attr += f' style="{";".join(declarations)}"'
            self.parts.append(f"<{tag}{attr}>")
            self.stack.append((tag, tag))
        elif tag in _LAYOUT:
            options = dict(attrs)
            classes = [f"widget-{tag}"]
            if options.get("align") == "center" or options.get("justify") == "center" or options.get("textalign") == "center":
                classes.append("widget-centered")
            if tag == "box" and "border" in options and options["border"] in (None, "{true}"):
                classes.append("widget-bordered")
            if tag == "box" and options.get("background") == "surface-secondary":
                classes.append("widget-surface")
            if tag in {"text", "title", "caption", "badge"}:
                if (color := options.get("color")) in _COLORS:
                    classes.append(f"widget-color-{color}")
                if options.get("tabularnums", False) is None:
                    classes.append("widget-tabular")
                if options.get("size") == "xs":
                    classes.append("widget-small")
            columns = re.fullmatch(r"\{([1-6])\}", options.get("columns") or "") if tag == "grid" else None
            style = f' style="--widget-columns:{columns[1]}"' if columns else ""
            element = "span" if tag == "badge" or self.status else "div"
            self.parts.append(f'<{element} class="{" ".join(classes)}"{style}>')
            self.stack.append((tag, element))
        elif tag in {"sup", "a"} and len(attrs) == 1:
            key, value = attrs[0]
            expected_key, pattern = ("id", r"ref-source-[\w-]+") if tag == "sup" else ("href", r"#ref-target-[\w-]+")
            if key != expected_key or not value or not re.fullmatch(pattern, value, re.ASCII):
                raise ValueError("Unsupported inline citation")
            self.parts.append(f'<{tag} {key}="{value}">')
            self.stack.append((tag, tag))
        else:
            raise ValueError("Unsupported layout element")

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack[-1][0] != tag:
            raise ValueError("Unbalanced layout")
        _, element = self.stack.pop()
        self.parts.append(f"</{element}>")
        if tag == "svg":
            self.in_svg = False

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.stack and not self.in_svg and tag == "extract-chart-preview":
            self.parts.append(self.charts[int(dict(attrs)["index"])])
        elif self.stack and not self.in_svg and tag in {"icon", "divider", "spacer"}:
            if tag == "divider":
                self.parts.append("<hr>")
            elif arrow := _ARROWS.get(dict(attrs).get("name")):
                self.parts.append(f'<span class="widget-arrow" aria-hidden="true">{arrow}</span>')
        else:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if not data.strip():
            return
        if not self.stack:
            raise ValueError("Text outside layout")
        if self.in_svg:
            self.parts.append(escape(data))
        elif self.stack[-1][0] == "a":
            self.parts.append(_ANCHOR_TEXT.renderInline(data))
        elif self.stack[-1][0] in {"sup", "caption", "badge"} or self.status:
            self.parts.append(_INLINE.renderInline(data))
        else:
            self.parts.extend(f'<div>{_INLINE.renderInline(line.strip())}</div>' for line in data.splitlines() if line.strip())


def _embedded_charts(source: str) -> tuple[str, list[str]]:
    if "<extract-chart-preview" in source.lower():
        raise ValueError("Reserved preview element")
    charts = []
    chunks = []
    index = 0
    while match := _CHART_TAG.search(source, index):
        payload, end = read_chart(source, match.start())
        chunks.extend([source[index:match.start()], f'<extract-chart-preview index="{len(charts)}"/>'])
        charts.append(render_chart(payload))
        index = end
    return "".join(chunks) + source[index:], charts


def _writing_card(source: str) -> str | None:
    if source.startswith(":::writing"):
        lines = source.split("\n")
        opening = _WRITING_DIRECTIVE.fullmatch(lines[0])
        if opening is None or lines[-1] != ":::":
            return None
        body = "\n".join(lines[1:-1]).strip()
    else:
        opening = _WRITING_OPEN.match(source)
        if opening is None or not source.endswith("</WritingBlock>"):
            return None
        body = source[opening.end():-len("</WritingBlock>")].strip()
    attrs = dict(_WRITING_ATTR.findall(opening[1]))
    email = attrs.get("variant") == "email"
    info = "".join(
        f"<div><strong>{label}:</strong> {escape(unescape(attrs[key]))}</div>"
        for key, label in (("recipient", "To"), ("cc", "Cc"), ("bcc", "Bcc"), ("subject", "Subject"))
        if email and key in attrs
    )
    if not email and attrs.get("title"):
        info = f'<div><strong>{escape(unescape(attrs["title"]))}</strong></div>'
    html = _WRITING.render(body).strip().replace("\n", "&#10;")
    card = f'<section class="writing-card"><header>{"Email draft" if email else "Writing"}{info}</header>{html}</section>'
    return card.encode("ascii", "xmlcharrefreplace").decode("ascii")


@lru_cache(maxsize=32)
def render_widget(source: str, *, include_source: bool = True, include_coordinate_plot: bool = True) -> str:
    """Keep original markup inspectable even if there is no safe preview."""
    coordinate_plot = source.startswith("<box archived-coordinate-plot>\n")
    if coordinate_plot and not include_coordinate_plot:
        return ""
    escaped = escape(source).replace("\n", "&#10;").encode("ascii", "xmlcharrefreplace").decode("ascii")
    source_details = f"<details><summary>Widget source</summary><pre><code>{escaped}</code></pre></details>" if include_source and not coordinate_plot else ""
    try:
        if source.startswith(("<WritingBlock", ":::writing")):
            card = _writing_card(source)
            if card is not None:
                return card
            raise ValueError("Unsupported writing block")
        if source.startswith("<Chart"):
            payload, end = read_chart(source, 0)
            if source[end:].strip():
                raise ValueError("Unexpected chart content")
            rendered = render_chart(payload)
        elif source.startswith("<LearningViz"):
            rendered = render_quadratic(source)
        else:
            status = _STATUS_LINE.fullmatch(source) is not None
            expanded, charts = _embedded_charts(_LOOP.sub(_literal_loop, source))
            if len(expanded) > _MAX_CHARS or "{#" in expanded or "{/" in expanded:
                raise ValueError("Unsupported layout expression")
            parser = _StaticLayout(charts, status=status)
            parser.feed(expanded)
            parser.close()
            if parser.stack:
                raise ValueError("Unclosed layout")
            rendered = "".join(parser.parts)
            if status:
                return f'<div class="widget-status">{rendered}</div>'.encode("ascii", "xmlcharrefreplace").decode("ascii")
    except (ValueError, AssertionError, RecursionError):
        return '<div class="exported-widget"><p>Interactive layout not available in this export.</p>' + source_details + "</div>"
    # Preserve Unicode as text through the final formatter's normalization.
    preview = rendered.encode("ascii", "xmlcharrefreplace").decode("ascii")
    classes = "exported-widget coordinate-plot" if coordinate_plot else "exported-widget"
    return f'<section class="{classes}">' + preview + source_details + "</section>"


def _widget_rule(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    if not state.env.get("preview_widgets") or state.sCount[start] != 0:
        return False
    line = state.src[state.bMarks[start]:state.eMarks[start]]
    if _WRITING_DIRECTIVE.fullmatch(line):
        next_line = _find_writing_directive_end(state, start, end)
        if next_line is None:
            return False
    elif _STATUS_LINE.fullmatch(line):
        next_line = start + 1
    elif match := _ROOT.match(line):
        tag = match[1]
        if tag in {"Chart", "LearningViz"}:
            next_line = start + 1
            if len(line) > _MAX_CHARS or not line.rstrip().endswith("}/>"):
                return False
        else:
            next_line = _find_layout_end(state, start, end, tag)
            if next_line is None:
                return False
    else:
        return False
    if not silent:
        token = state.push("exported_widget", "", 0)
        token.map = [start, next_line]
        token.content = state.src[state.bMarks[start]:state.eMarks[next_line - 1]].rstrip()
        state.line = next_line
    return True


def _find_writing_directive_end(state: StateBlock, start: int, end: int) -> int | None:
    """Find the top-level closer without treating code examples as delimiters."""
    fence = ""
    for index in range(start + 1, min(end, start + _MAX_LINES)):
        if state.eMarks[index] - state.bMarks[start] > _MAX_CHARS:
            return None
        line = state.src[state.bMarks[index]:state.eMarks[index]].rstrip()
        marker = re.match(r" {0,3}(\x60{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2]:
                fence = ""
        elif marker:
            fence = marker[1]
        elif line == ":::":
            return index + 1
        elif _WRITING_DIRECTIVE.fullmatch(line):
            return None
    return None


def _find_layout_end(state: StateBlock, start: int, end: int, tag: str) -> int | None:
    closing = f"</{tag}>"
    for index in range(start, min(end, start + _MAX_LINES)):
        if state.eMarks[index] - state.bMarks[start] > _MAX_CHARS:
            return None
        current = state.src[state.bMarks[index]:state.eMarks[index]].rstrip()
        if current == closing or ((index == start or tag == "WritingBlock") and current.endswith(closing)):
            return index + 1
    return None


def use_widget_rule(markdown: MarkdownIt) -> MarkdownIt:
    markdown.block.ruler.before("html_block", "exported_widget", _widget_rule, {"alt": ["paragraph"]})
    markdown.renderer.rules["exported_widget"] = lambda tokens, index, options, env: render_widget(
        tokens[index].content, include_source=env.get("widget_source", True)
    ) + "\n"
    return markdown


_WIDGETS = use_widget_rule(MarkdownIt("commonmark", {"html": True}).enable("table"))


def transform_widget_prose(
    text: str, transform: Callable[[str], str], *, layout: Callable[[str], str]
) -> str:
    """Treat indented widget rows as data only inside recognized, unfenced layouts."""
    if not re.search(r"(?m)^<(?:box|row|grid)(?=[\s>])", text):
        return clean_markdown_links(text, transform=transform)
    lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)", text)
    parts = []
    cursor = 0
    for token in _WIDGETS.parse(text, {"preview_widgets": True}):
        if token.type == "exported_widget" and token.map and _LAYOUT_ROOT.match(token.content):
            start, end = token.map
            parts.append(clean_markdown_links("".join(lines[cursor:start]), transform=transform))
            parts.append(layout("".join(lines[start:end])))
            cursor = end
    parts.append(clean_markdown_links("".join(lines[cursor:]), transform=transform))
    return "".join(parts)


def replace_memory_placeholder(text: str, *, has_context_citations: bool) -> str:
    if "<MemoryCite" not in text:
        return text
    replacement = "" if has_context_citations else "*(Memory reference not included in the export.)*"
    return clean_markdown_links(text, transform=lambda span: _MEMORY.sub(replacement, span))


def preview_markdown_widgets(text: str, *, include_source: bool = True, include_coordinate_plot: bool = True) -> str:
    if ":::writing{" not in text and not any(f"<{tag}" in text for tag in ("box", "row", "grid", "text", "badge", "WritingBlock", "Chart", "LearningViz")):
        return text
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    tokens: list[Token] = _WIDGETS.parse(normalized, {"preview_widgets": True})
    lines = normalized.split("\n")
    for token in reversed(tokens):
        if token.type == "exported_widget" and token.map:
            start, end = token.map
            lines[start:end] = ["", render_widget(
                token.content, include_source=include_source, include_coordinate_plot=include_coordinate_plot
            ), ""]
    return "\n".join(lines)
