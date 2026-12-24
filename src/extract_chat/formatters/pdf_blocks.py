"""Project the generated transcript onto static, offline macOS print blocks."""

from html.parser import HTMLParser
import re
from xml.etree import ElementTree

from extract_chat.formatters.claude_charts import _drawing


def _static_chart(match: re.Match[str]) -> str:
    # The HTML renderer provides a static SVG under its interactive charts.
    # Reuse the same restricted shape set as the Claude drawing renderer.
    svg = match.group().replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    svg = re.sub(r' (?:style="[^"]*"|width="100%")', "", svg).replace("currentColor", "#24344a")
    try:
        return _drawing(svg)
    except ElementTree.ParseError:
        return ""


class PDFBlocks(HTMLParser):
    _blocks = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "summary", "li", "tr", "pre", "figcaption", "blockquote"}
    _omit = {"head", "nav", "script", "style", "template", "dialog", "iframe", "button", "svg", "canvas", "select"}

    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[dict[str, str]] = []
        self.parts: list[str] = []
        self.colors: list[str] = []
        self.kind = "body"
        self.skip = ""
        self.depth = 0

    def flush(self) -> None:
        text = "".join(self.parts)
        if self.kind != "pre":
            text = re.sub(r"[ \t\r\f\v]+", " ", text).strip()
        if text.strip():
            block = {"kind": self.kind, "text": text}
            if self.colors:
                block["legend"] = ",".join(self.colors)
            self.blocks.append(block)
        self.colors.clear()
        self.parts.clear()
        self.kind = "body"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skip:
            if tag == self.skip:
                self.depth += 1
            return
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag in self._omit or (tag == "details" and "open" not in attributes and "turn-index" not in classes):
            self.skip, self.depth = tag, 1
        elif tag == "img":
            self.flush()
            self.blocks.append({"kind": "image", "text": attributes.get("alt") or "", "source": attributes.get("src") or ""})
        elif tag == "span" and self.kind == "legend":
            if match := re.fullmatch(r"color:#([0-9a-fA-F]{6})", attributes.get("style") or ""):
                self.colors.append(match[1])
        elif tag in self._blocks or "turn-model" in classes:
            self.flush()
            self.kind = "meta" if {"reading-deck", "turn-model", "turn-metadata"}.intersection(classes) else tag
            if "chart-legend" in classes:
                self.kind = "legend"
            if tag == "li":
                self.parts.append("• ")
        elif tag == "br":
            self.parts.append("\n")
        elif "attachment-name" in classes:
            self.flush()
        elif tag in {"td", "th"} and self.parts:
            self.parts.append("  |  ")
        elif "reading-model" in classes:
            self.parts.append(" · ")

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag == self.skip:
                self.depth -= 1
                if not self.depth:
                    self.skip = ""
        elif tag in self._blocks:
            self.flush()

    def handle_data(self, data: str) -> None:
        if not self.skip and (self.parts or data.strip() or self.kind == "pre"):
            if self.kind == "legend" and data.startswith("●") and self.parts:
                self.parts.append("   ")
            self.parts.append(data if self.kind == "pre" else data.replace("\n", " "))


def pdf_blocks(page: str) -> list[dict[str, str]]:
    reader = PDFBlocks()
    reader.feed(re.sub(r'<svg viewBox="[^"]+"[^>]*>.*?</svg>', _static_chart, page, flags=re.DOTALL))
    reader.close()
    reader.flush()
    return reader.blocks
