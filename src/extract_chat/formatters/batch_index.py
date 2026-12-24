"""Local, portable navigation for an explicitly requested batch."""

from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from itertools import count
import os
from pathlib import Path
from typing import TextIO
from urllib.parse import quote

from extract_chat.i18n import resolve_language


class BatchIndex:
    def __init__(self, path: Path, title: str) -> None:
        self.path = path
        self.title = escape(title)
        self.rows: list[str] = []

    def add_backlink(self, transcript: Path) -> None:
        # Only touch the staged transcript, never an attachment or a previous export.
        body = transcript.read_text(encoding="utf-8")
        start = '<body>\n<div class="container">'
        if start not in body:
            raise ValueError("Missing HTML transcript header.")
        nav = f'<nav class="reading-nav"><a href="../{quote(self.path.name)}">← {self.title}</a></nav>'
        transcript.write_text(body.replace(start, start + "\n" + nav, 1), encoding="utf-8")

    def add(self, folder: Path, title: str, transcripts: dict[str, str]) -> None:
        labels = {"html": "HTML", "pdf": "PDF", "markdown": "Markdown"}
        links = " ".join(
            f'<a href="./{quote(folder.name)}/{quote(transcripts[key])}">{label}</a>'
            for key, label in labels.items() if key in transcripts
        )
        self.rows.append(f"<li><h2>{escape(title or folder.name)}</h2><small>{escape(folder.name)}</small><div>{links}</div></li>")

    def write(self, stream: TextIO) -> None:
        stream.write(f"""<!doctype html>
<html lang="{escape(resolve_language())}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{self.title}</title><style>
body{{color-scheme:light dark;background:Canvas;color:CanvasText;margin:3rem auto;padding:0 1rem;
max-width:52rem;font:1rem/1.5 system-ui;overflow-wrap:anywhere}}
h1{{font:700 2.5rem Georgia,serif}}ol{{padding:0;list-style:none}}
li{{border-top:1px solid #80808070;padding:1.2rem 0}}h2{{margin:0;font-size:1.15rem}}
small{{opacity:.75}}div{{display:flex;gap:.6rem;flex-wrap:wrap;margin-top:.75rem}}
a{{color:#155bb4;text-decoration:none;border:1px solid currentColor;border-radius:2rem;padding:.25rem .85rem}}
a:hover,a:focus-visible{{text-decoration:underline}}
@media(prefers-color-scheme:dark){{body{{background:#10151e;color:#edf2fc}}a{{color:#acd5ff}}}}
</style></head><body><h1>{self.title}</h1><ol>{''.join(self.rows)}</ol></body></html>""")


@contextmanager
def reserve_index(destinations: list[Path], title: str | None) -> Iterator[BatchIndex | None]:
    if not title or len(destinations) < 2:
        yield None
        return
    roots = {folder.parent for folder in destinations}
    if len(roots) != 1:
        raise ValueError("Choose a common output folder for the results index.")
    root = roots.pop()
    root.mkdir(parents=True, exist_ok=True)
    reserved = {folder.name.casefold() for folder in destinations}
    for number in count(1):
        suffix = "" if number == 1 else f"-{number}"
        path = root / f"Extract Chat Results{suffix}.html"
        if path.name.casefold() in reserved:
            continue
        try:
            stream = path.open("x", encoding="utf-8")
            break
        except FileExistsError:
            continue
    index = BatchIndex(path, title)
    with stream:
        try:
            yield index
        finally:
            if index.rows:
                index.write(stream)
            elif path.exists() and os.path.samestat(path.lstat(), os.fstat(stream.fileno())):
                path.unlink(missing_ok=True)
