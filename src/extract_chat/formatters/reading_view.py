"""Presentation-only navigation and labels for standalone HTML transcripts."""

from datetime import date
from html import escape
import re

from extract_chat.i18n import tr
from extract_chat.schemas.render_models import RenderDocument, RenderTurn


def model_label(slug: str) -> str:
    """Format known version conventions, preserving unknown model names and suffixes."""
    slug = slug.strip()
    match = re.fullmatch(r"claude-(sonnet|opus|haiku)-(\d+)(?:-(\d{1,2}))?(-.*)?", slug, re.I)
    if match:
        minor = "." + match[3] if match[3] else ""
        return f"Claude {match[1].title()} {match[2]}{minor}{match[4] or ''}"
    if slug.lower().startswith("gpt-"):
        version = re.sub(r"^(\d+)-(\d{1,2})(?=-|$)", r"\1.\2", slug[4:])
        return "GPT-" + re.sub(r"-thinking$", " Thinking", version)
    return slug


def reading_header(document: RenderDocument, turns: list[RenderTurn], stamp: str) -> str:
    model = document.default_model_slug or next((
        str(t.metadata["model_slug"]) for t in reversed(turns)
        if t.role == "assistant" and t.metadata.get("model_slug")
    ), "")
    source = {"tpp": "ChatGPT Work", "work": "ChatGPT Work", "dots": "Dots", "claude": "Claude",
              "hermes": "Hermes", "chat": "ChatGPT"}.get(document.conversation_origin or "")
    if not source and model.lower().startswith("gpt-"):
        source = "ChatGPT"
    elif not source and model.lower().startswith("claude-"):
        source = "Claude"
    label = model_label(model)
    if source and label.lower() != source.lower() and not label.lower().startswith(source.lower() + " "):
        label = f"{source} · {label}" if label else source
    fields = []
    if stamp:
        try:
            created = date.fromisoformat(stamp[:10])
            fields.append(created.isoformat())
        except ValueError:
            fields.append(escape(stamp))
    count = sum(not turn.metadata.get("activity_only") for turn in turns)
    fields.append(f"{count} {tr('turn' if count == 1 else 'turns')}")
    deck = " &nbsp; · &nbsp; ".join(fields)
    if label:
        deck += f'<strong class="reading-model">{escape(label)}</strong>'
    return f'<p class="reading-deck">{deck}</p>'


# Match only renderer-produced markup. Normal transcript text is HTML-escaped.
_MARKS = {
    '<figure class="claude-drawing"><img ': ("illustration", "Illustration"),
    '<figure class="exported-chart"': ("chart", "Chart"),
    '<figure class="claude-threshold"': ("interactive-chart", "Interactive chart"),
    '<div class="quadratic-preview"': ("explorer", "Quadratic explorer"),
    '<div class="table-wrapper"': ("table", "Table"),
    '<a class="attachment-thumb" data-preview="table"': ("table", "Table"),
    '<section class="writing-card"': ("writing", "Writing"),
    '<pre><code': ("code", "Code"),
    '<video controls': ("video", "Video"),
    '<audio controls': ("audio", "Audio"),
}
_MARK = re.compile("|".join(map(re.escape, _MARKS)) + r"|<img [^>]+>")


class ReadingNavigation:
    """One link per kind, in encounter order, scoped to this output document."""

    def __init__(self) -> None:
        self.links: dict[str, tuple[str, str]] = {}

    def section(self, key: str, label: str, markup: str) -> str:
        if not markup or key in self.links:
            return markup
        self.links[key] = (tr(label), "#view-" + key)
        return f'<div id="view-{key}">{markup}</div>'

    def previews(self, markup: str) -> str:
        def target(match: re.Match[str]) -> str:
            key, label = _MARKS.get(match[0], ("images", "Images"))
            if key in self.links:
                return match[0]
            self.links[key] = (tr(label), "#view-" + key)
            if key == "illustration":
                return match[0].replace('><img ', ' id="view-illustration"><img ')
            if key == "code":
                return '<pre id="view-code"><code'
            if key == "images":
                return re.sub(r"(/?>)$", r' id="view-images"\1', match[0])
            return match[0] + f' id="view-{key}"'

        return _MARK.sub(target, markup)

    def render(self) -> str:
        if not self.links:
            return ""
        buttons = "".join(f'<a href="{escape(url, quote=True)}">{label}</a>' for label, url in self.links.values())
        return f'<nav class="reading-nav" aria-label="{escape(tr("Jump to content"), quote=True)}">{buttons}</nav>'
