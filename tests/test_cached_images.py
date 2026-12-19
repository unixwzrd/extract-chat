from __future__ import annotations

from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import zipfile

import pytest

from extract_chat.adapters import parse_source
from extract_chat.archive import extract_archive
from extract_chat.artifact_package import attach_local_artifacts, copy_artifact_package
from extract_chat.context.document_context import DocumentContext
from extract_chat.formatters.html_formatter import HTMLFormatter
from extract_chat.formatters.markdown_formatter import MarkdownFormatter
from extract_chat.processors.turn_processor import TurnProcessorV2
from extract_chat.schemas.conversation import Conversation
from extract_chat.schemas.render_models import RenderDocument, RenderTurn


class _ImageCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            self.sources.append(dict(attrs).get("src") or "")


def test_explicit_image_group_uses_cached_thumbnail_but_keeps_original_links(tmp_path: Path) -> None:
    thumbnail = "https://images.openai.com/thumb.png?token=raw%2Fvalue"
    full = "http://images.openai.com/full.png"
    source = "https://source.example/article"
    data = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000b4944415478da636000020000050001a5f645400000000049454e44ae426082")
    content_hash = sha256(data).hexdigest()
    package = tmp_path / "explicit"
    image_path = package / "artifacts" / "cached-images" / f"{content_hash}.png"
    image_path.parent.mkdir(parents=True)
    image_path.write_bytes(data)
    input_path = package / "conversation.json"
    input_path.write_text("{}", encoding="utf-8")
    (package / "artifact-manifest.json").write_text(json.dumps({
        "format_version": 2,
        "artifacts": [],
        "item_count": 0,
        "cached_images": [{
            "thumbnail_url_sha256": sha256(thumbnail.encode("utf-8")).hexdigest(),
            "relative_path": f"explicit/artifacts/cached-images/{content_hash}.png",
            "mime_type": "image/png",
            "size": len(data),
            "sha256": content_hash,
            "download_status": "downloaded",
            "failure_reason": None,
            "occurrences": [{"turn_id": "message-explicit", "image_position": 1}],
        }],
    }), encoding="utf-8")
    first_full = "https://images.openai.com/no-thumbnail.png"
    reference = {"type": "image_group", "images": [
        {"image_result": {"title": "No cache", "url": "https://source.example/other", "content_url": first_full}},
        {"image_result": {"title": "Example", "url": source, "original_content_url": full, "thumbnail_url": thumbnail}},
    ]}
    caption = f"[Example]({source}) ([Image link]({full}))"
    turn = RenderTurn(
        role="assistant", turn_id="mapping-explicit",
        content=f"`{caption}`\n\n[![No cache]({first_full})]({first_full})\n\n{caption}\n\n[Source]({source})",
        metadata={"message_id": "message-explicit", "cached_image_references": [reference]},
    )
    document = RenderDocument(turns=[turn])
    output_path = tmp_path / "output.md"
    attach_local_artifacts(document=document, input_path=input_path, output_path=output_path)
    html, markdown = HTMLFormatter().format_document(document), MarkdownFormatter().format_document(document)
    expected = f"output/artifacts/cached-images/{content_hash}.png"
    assert html.count(f'src="{expected}"') == 1 and f'src="{first_full}"' in html
    assert f'href="{full}"' in html and f'href="{source}"' in html
    assert f"`{caption}`" in markdown
    assert f"]({expected})]({full})" in markdown and f"]({first_full})]({first_full})" in markdown and f"]({source})" in markdown


@pytest.mark.parametrize("invalid", ["missing", "wrong_directory", "wrong_extension", "digest_mismatch", "oversized", "malformed_mime", "symlink"])
def test_invalid_thumbnails_keep_the_original_link(tmp_path: Path, invalid: str) -> None:
    thumbnail = "https://images.openai.com/thumb.png"
    full = "https://images.openai.com/full.png"
    original = f"[![Example]({thumbnail})]({full})"
    data = b"example cache bytes"
    content_hash = sha256(data).hexdigest()
    relative = Path("artifacts", "cached-images", f"{content_hash}.png")
    size, mime_type = len(data), "image/png"
    if invalid == "wrong_directory":
        relative = Path("artifacts", "generated", relative.name)
    elif invalid == "wrong_extension":
        relative = relative.with_suffix(".gif")
    elif invalid == "digest_mismatch":
        data = b"!" + data[1:]
    elif invalid == "oversized":
        size = 2 * 1024 * 1024 + 1
        data = b"x" * size
        content_hash = sha256(data).hexdigest()
        relative = relative.with_name(f"{content_hash}.png")
    elif invalid == "malformed_mime":
        mime_type = ["image/png"]
    cached_path = tmp_path / relative
    cached_path.parent.mkdir(parents=True)
    if invalid == "symlink":
        target = tmp_path / "artifact.png"
        target.write_bytes(data)
        cached_path.symlink_to(target)
    elif invalid != "missing":
        cached_path.write_bytes(data)
    (tmp_path / "artifact-manifest.json").write_text(json.dumps({
        "format_version": 2, "artifacts": [], "cached_images": [{
            "thumbnail_url_sha256": sha256(thumbnail.encode("utf-8")).hexdigest(),
            "download_status": "downloaded", "relative_path": relative.as_posix(),
            "size": size, "mime_type": mime_type, "sha256": content_hash,
            "occurrences": [{"turn_id": "turn", "image_position": 0}],
        }],
    }), encoding="utf-8")
    turn = RenderTurn(role="assistant", turn_id="turn", content=original, metadata={"cached_image_references": [{
        "type": "image_group", "images": [{"image_result": {
            "title": "Example", "thumbnail_url": thumbnail, "content_url": full,
        }}],
    }]})
    document = RenderDocument(turns=[turn])
    attach_local_artifacts(document=document, input_path=tmp_path / "source.json", output_path=tmp_path / "output.md")
    assert document.turns[0].content == original


@pytest.mark.parametrize("layout", ["carousel", "mixed", "ambiguous"])
def test_six_async_thumbnails_round_trip_offline_in_html_and_markdown(tmp_path: Path, layout: str) -> None:
    png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000b4944415478da636000020000050001a5f645400000000049454e44ae426082")
    images = []
    urls = []
    safe_urls = []
    for position in range(6):
        source = f"https://source.example/{position}"
        full = f"https://images.openai.com/static-rsc-{position}/full?purpose=fullsize"
        thumb = f"https://images.openai.com/static-rsc-{position}/thumb?purpose=inline"
        safe_urls.extend((source, full, thumb))
        urls.append((source, full, thumb))
        content_hash = sha256(png).hexdigest()
        images.append({
            "thumbnail_url_sha256": sha256(thumb.encode("utf-8")).hexdigest(),
            "relative_path": f"gallery/artifacts/cached-images/{content_hash}.png",
            "mime_type": "image/png",
            "size": len(png),
            "sha256": content_hash,
            "download_status": "downloaded",
            "failure_reason": None,
            "occurrences": [{"turn_id": "message-gallery", "image_position": position}],
        })

    tag = '<AsyncImageGroup query={["gallery"]} aspectRatio="5:4" layout="carousel"/>'
    prefix = "Before"
    if layout != "carousel":
        tag = tag.replace('"carousel"', '"bento"')
        prefix += (
            '\n\n<box>\n  <row>\n    <AsyncImage query="chart" aspectRatio="4:3" maxWidth="108px"/>\n'
            '    <box>Chart examples</box>\n  </row>\n  <row>\n'
            '    <AsyncImage query="audio" aspectRatio="4:3" maxWidth="108px"/>\n'
            '    <box>Audio examples</box>\n  </row>\n</box>'
        )
    if layout == "ambiguous":
        safe_urls.insert(3, "https://example.test/unbound")
    raw = {"title": "Gallery", "current_node": "gallery-node", "mapping": {
        "gallery-node": {"id": "gallery-node", "parent": None, "children": [], "message": {
            "id": "message-gallery", "author": {"role": "assistant"}, "recipient": "all", "create_time": 100,
            "content": {"content_type": "text", "parts": [f"{prefix}\n\n{tag}\n\nAfter"]},
            "metadata": {"content_references": [{"type": "hidden", "matched_text": "", "safe_urls": safe_urls}]},
        }}
    }}
    conversation_json = json.dumps(raw).encode("utf-8")
    manifest = {"format_version": 2, "artifacts": [], "item_count": 0, "cached_images": images}
    archive_path = tmp_path / "gallery.lgpt"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("gallery/gallery.json", conversation_json)
        archive.writestr("gallery/artifact-manifest.json", json.dumps(manifest))
        archive.writestr(f"gallery/artifacts/cached-images/{sha256(png).hexdigest()}.png", png)

    extracted = extract_archive(archive_path, tmp_path / "unpacked")
    parsed = parse_source(json.loads(extracted.json_path.read_text(encoding="utf-8")))
    conversation = Conversation.model_validate(parsed.conversation)
    try:
        DocumentContext.initialize(conversation=conversation)
        document = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()

    output_path = tmp_path / "rendered.md"
    attach_local_artifacts(document=document, input_path=extracted.json_path, output_path=output_path)
    html = HTMLFormatter().format_document(document)
    markdown = MarkdownFormatter().format_document(document)
    local = "rendered/artifacts/cached-images/"
    tree = _ImageCollector()
    tree.feed(html)
    previews = [source for source in tree.sources if source.startswith(local)]
    if layout == "ambiguous":
        assert not previews and "No unambiguous saved thumbnails" in html
        assert "Chart examples" in html and "Audio examples" in html
        return
    assert len(previews) == 6
    if layout == "mixed":
        assert html.count('class="widget-thumbnail"') == 2
        gallery = html.index("Image search results:")
        assert html.index(f'href="{urls[1][1]}"') < gallery < html.index(f'href="{urls[2][1]}"')
        assert f'href="{urls[0][0]}"' not in html[gallery:html.index("After", gallery)]
        assert "Chart examples" in markdown and "Audio examples" in markdown
    for position, (source, full, _) in enumerate(urls):
        assert previews[position].endswith(f"{sha256(png).hexdigest()}.png")
        assert f'href="{full}"' in html
        if layout == "carousel" or position >= 2:
            assert f'href="{source}"' in html
        assert f"]({local}{sha256(png).hexdigest()}.png)]({full})" in markdown
        if layout == "carousel" or position >= 2:
            assert f"]({source})" in markdown

    copied = tmp_path / "renamed"
    result = copy_artifact_package(extracted.json_path, copied, force=True)
    assert result.metadata_total == 1
    copied_manifest = json.loads((copied / "artifact-manifest.json").read_text(encoding="utf-8"))
    assert copied_manifest["cached_images"][0]["archive_relative_path"].startswith("gallery/")
    assert copied_manifest["cached_images"][0]["relative_path"].startswith("renamed/")
    assert copied_manifest["artifacts"] == [] and copied_manifest["item_count"] == 0
