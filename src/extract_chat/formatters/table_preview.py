"""HTML previews for delimited attachments. Preserve the original cell strings."""

from html import escape
import re

from extract_chat.i18n import tr


_CLOCK = re.compile(r"(?:\d{4}-\d{2}-\d{2}[T ])?\d+:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?|\d{4}-\d{2}-\d{2}")


def _cell(value: str) -> str:
    text = escape(value)
    if _CLOCK.fullmatch(value.strip()):
        return f'<td class="time-cell">{text}</td>'
    if len(value) > 48:
        return f'<td class="prose-cell">{text}</td>'
    return f"<td>{text}</td>"


def render_table_preview(rows: list[list[str]], label: str, total: int | None = None) -> str:
    width = max(map(len, rows), default=0)
    if not width:
        return ""
    header, *data = [row + [""] * (width - len(row)) for row in rows]
    head = "".join(f"<th>{escape(value)}</th>" for value in header)
    body = "".join("<tr>" + "".join(map(_cell, row)) + "</tr>" for row in data)
    content = f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    notice = ""
    if total and total > len(data):
        message = tr("Showing the first {shown} of {total} rows. Download the file for all rows.",
                     shown=len(data), total=total)
        notice = f'<p class="table-sample">{escape(message)}</p>'
    # Keep the wrapper marker used by ReadingNavigation, and preserve literal
    # Unicode through the surrounding transcript's normalization pass.
    markup = (f'{notice}<div class="table-wrapper" role="region" tabindex="0" style="overflow-x:auto" '
              f'aria-label="{escape(label, quote=True)}">{content}</div>')
    return markup.encode("ascii", "xmlcharrefreplace").decode("ascii")
