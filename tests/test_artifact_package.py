from __future__ import annotations

from base64 import b64decode
import json
import re
from pathlib import Path
import struct
import sys
import zlib

import pytest

from extract_chat.artifact_package import attach_local_artifacts, copy_artifact_package, load_artifact_entries, normalize_artifact_identifier
from extract_chat.formatters.html_formatter import HTMLFormatter
from extract_chat.formatters.markdown_formatter import MarkdownFormatter
from extract_chat.formatters.table_preview import render_table_preview
from extract_chat.pdf_preview import first_page_png
from extract_chat.schemas.render_models import MediaItem, RenderDocument, RenderTurn


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Core Graphics")
def test_first_page_preview_respects_rotation_and_leaves_pdf_intact(tmp_path: Path) -> None:
    # Minimal valid rotated page with a black rectangle on white.
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    drawing = b"0 0 50 50 re f\n"
    for obj in (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 200] /Rotate 90 /Resources << >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%sendstream" % (len(drawing), drawing),
    ):
        offsets.append(len(pdf))
        pdf.extend(b"%d 0 obj\n%s\nendobj\n" % (len(offsets), obj))
    start = len(pdf)
    pdf.extend(b"xref\n0 5\n0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(b"%010d 00000 n \n" % offset)
    pdf.extend(b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start)
    path = tmp_path / "example.pdf"
    path.write_bytes(pdf)
    png = first_page_png(path)
    assert png and png.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", png[16:24]) == (1200, 600)
    rows = zlib.decompress(png[png.index(b"IDAT") + 4:])
    assert b"\xff" * 30 in rows and b"\0" * 30 in rows
    assert path.read_bytes() == pdf
    path.write_bytes(b"not a PDF")
    assert first_page_png(path) is None


def test_v2_manifest_attaches_and_renders_general_artifacts(tmp_path: Path) -> None:
    input_path = tmp_path / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    package = tmp_path / "chat"
    generated = package / "artifacts" / "generated"
    generated.mkdir(parents=True)
    (generated / "diagram.svg").write_text("<svg></svg>", encoding="utf-8")
    (generated / "narration.mp3").write_bytes(b"ID3audio")
    (generated / "results.tsv").write_text("name\tvalue\na\t1\n", encoding="utf-8")
    (generated / "mystery.bin").write_bytes(b"\x01\x02")
    artifacts = [
        ("file-svg", "diagram.svg", "image/svg+xml"),
        ("file-audio", "narration.mp3", "audio/mpeg"),
        ("file-table", "results.tsv", "text/tab-separated-values"),
        ("file-bin", "mystery.bin", "application/octet-stream"),
    ]
    manifest = {
        "format_version": 2,
        "artifacts": [
            {
                "canonical_id": identifier,
                "origin": "generated",
                "original_filename": filename,
                "saved_filename": filename,
                "relative_path": f"chat/artifacts/generated/{filename}",
                "detected_mime_type": mime_type,
                "download_status": "downloaded",
            }
            for identifier, filename, mime_type in artifacts
        ],
    }
    (package / "artifact-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    document = RenderDocument(
        title="Artifacts",
        turns=[
            RenderTurn(
                role="assistant",
                turn_id="turn-1",
                media_items=[MediaItem(kind="file_id", label=identifier) for identifier, _, _ in artifacts],
            )
        ],
    )
    attach_local_artifacts(document=document, input_path=input_path, output_path=tmp_path / "chat.md")

    attached = document.turns[0].media_items
    assert attached[0].metadata["mime_type"] == "image/svg+xml"
    assert attached[2].metadata["table_rows"] == [["name", "value"], ["a", "1"]]
    markdown = MarkdownFormatter().format_conversation(document)
    html = HTMLFormatter().format_conversation(document)
    assert "![diagram.svg](chat/artifacts/generated/diagram.svg)" in markdown
    assert "<audio controls" in markdown
    assert "| name | value |" in markdown
    assert "[mystery.bin](chat/artifacts/generated/mystery.bin)" in markdown
    assert '<img src="chat/artifacts/generated/diagram.svg"' in html
    assert "<audio controls" in html
    assert 'class="attachment-thumb" data-preview="table"' in html
    assert 'href="chat/artifacts/generated/results.tsv" download' in html
    assert "mystery.bin" in html


def test_manifest_rejects_parent_traversal(tmp_path: Path) -> None:
    input_path = tmp_path / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    package = tmp_path / "chat"
    package.mkdir()
    (tmp_path / "secret.bin").write_bytes(b"secret")
    manifest = {
        "format_version": 2,
        "artifacts": [
            {
                "canonical_id": "file-secret",
                "relative_path": "../secret.bin",
                "download_status": "downloaded",
            }
        ],
    }
    (package / "artifact-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert load_artifact_entries(input_path) == {}


def test_tsv_reader_keeps_exact_columns_off_the_page() -> None:
    rows = [
        ["Speaker", "Adjusted start (filename local time)", "Adjusted end", "Audio start", "Audio end", "Text"],
        ["Sam & Pat", "2026-10-15 07:34:42.12345678", "", "00:00:00.00000000", "", "First\nsecond <script>"],
        ["Alex", "", "", "00:00:10.12345678", "00:00:20.00000000", "Next"],
    ]
    item = MediaItem(kind="file", label='file "1".tsv', url="data.tsv",
                     metadata={"local_path": "data.tsv", "table_rows": rows})
    doc = RenderDocument(turns=[RenderTurn(role="user", turn_id="x", media_items=[item])])
    html = HTMLFormatter().format_document(doc)
    assert 'data-preview="table"' in html and 'id="attachment-viewer"' in html
    assert 'file &quot;1&quot;.tsv' in html and 'class="table-wrapper"' not in html
    assert 'id="view-table"' in html and 'href="data.tsv" download' in html
    assert "Sam & Pat" not in html and 'First\nsecond' not in html
    assert json.loads(b64decode(re.search(r'data-rows="([^"]+)"', html)[1])) == rows


def test_regular_csv_keeps_grid_with_clock_and_prose_cells() -> None:
    rows = [["Name", "Recorded", "Notes"], ["First", "2026-10-15 07:34:42.00000000", "long text " * 15], ["Short"]]
    html = render_table_preview(rows, "data.csv")
    assert "<table>" in html and "transcript-rows" not in html
    assert '<td class="time-cell">2026-10-15 07:34:42.00000000</td>' in html
    assert '<td class="prose-cell">' in html and "<td>Short</td><td></td><td></td>" in html


@pytest.mark.parametrize("suffix,delimiter", [("csv", ","), ("tsv", "\t")])
def test_long_html_table_samples_csv_but_opens_complete_tsv(tmp_path, monkeypatch, suffix, delimiter):
    monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", "en")
    source = tmp_path / "source.json"
    source.write_text("{}", encoding="utf-8")
    path = tmp_path / "artifacts" / "uploaded" / f"file-demo.{suffix}"
    path.parent.mkdir(parents=True)
    data = "Number" + delimiter + "Description\n" + "".join(
        f'{n}{delimiter}"Row {n}\ncontinued"\n' for n in range(207)
    )
    path.write_text(data, encoding="utf-8")
    for html in (True, False):
        item = MediaItem(kind="file_id", label="file-demo")
        document = RenderDocument(turns=[RenderTurn(role="user", turn_id="t", media_items=[item])])
        attach_local_artifacts(document=document, input_path=source, output_path=None, html_previews=html)
        if html:
            output = HTMLFormatter().format_document(document)
            if suffix == "csv":
                assert "Showing the first 10 of 207 rows" in output
                assert "Row 9\ncontinued" in output and "Row 10\ncontinued" not in output
            else:
                assert "Showing the first" not in output
                assert 'data-preview="table"' in output
                assert item.metadata["table_rows"][-1] == ["206", "Row 206\ncontinued"]
            assert f'href="artifacts/uploaded/file-demo.{suffix}" download' in output
        else:
            assert "table_rows" not in item.metadata
    assert path.read_text(encoding="utf-8") == data


def test_over_limit_tsv_keeps_download_instead_of_partial_reader(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    source.write_text("{}", encoding="utf-8")
    path = tmp_path / "artifacts" / "uploaded" / "file-demo.tsv"
    path.parent.mkdir(parents=True)
    path.write_text("Name\tNumber\n" + "Test\t01\n" * 5000, encoding="utf-8")
    item = MediaItem(kind="file_id", label="file-demo")
    document = RenderDocument(turns=[RenderTurn(role="user", turn_id="t", media_items=[item])])
    attach_local_artifacts(document=document, input_path=source, output_path=None, html_previews=True)
    output = HTMLFormatter().format_document(document)
    assert 'href="artifacts/uploaded/file-demo.tsv" download' in output
    assert 'class="attachment-thumb" data-preview="table"' not in output


def test_uploads_stay_compact_and_captured_generated_links_get_previews(tmp_path: Path) -> None:
    input_path = tmp_path / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    entries = []
    for bucket, filename, content in [
        ("uploaded", "notes.pdf", b"fixture"),
        ("uploaded", "input.csv", b'SKU,Price\n"Item, <test>",3\n'),
        ("uploaded", "photo.png", b"fixture"),
        ("generated", "chart.svg", b"<svg />"),
        ("generated", "table.csv", b"Item,Count\nWidget,2\n"),
    ]:
        path = tmp_path / "artifacts" / bucket / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        entries.append({
            "canonical_id": f"file-{filename}",
            "relative_path": str(path.relative_to(tmp_path)),
            "origin": bucket,
            "original_filename": filename,
            "download_status": "downloaded",
        })
    (tmp_path / "artifact-manifest.json").write_text(json.dumps({"artifacts": entries}), encoding="utf-8")
    document = RenderDocument(turns=[
        RenderTurn(role="user", turn_id="u", media_items=[MediaItem(kind="file_id", label=f"file-{name}") for name in ("photo.png", "notes.pdf", "input.csv")]),
        RenderTurn(role="assistant", turn_id="a", content="[Chart](sandbox:/tmp/chart.svg)\n\n[Table](sandbox:/tmp/table.csv)"),
        RenderTurn(role="assistant", turn_id="embedded", content="![Chart](sandbox:/tmp/chart.svg)"),
    ])
    attach_local_artifacts(document=document, input_path=input_path, output_path=None)
    html = HTMLFormatter().format_document(document)
    md = MarkdownFormatter().format_document(document)
    assert '<p class="attachment-heading">Uploaded files</p>' in html
    assert '<details open>\n<summary>Uploaded files</summary>' in md
    assert '<summary>Image preview</summary>' not in html
    assert html.count('data-preview="image"') == 2
    assert html.count('id="attachment-viewer"') == 1
    assert 'aria-label="Open PDF in new tab"' in html
    assert 'data-preview="pdf"' not in html
    assert '<td>Item, &lt;test&gt;</td><td>3</td>' in html
    assert '| Item, &lt;test&gt; | 3 |' in md
    assert 'artifacts/uploaded/input.csv' in html and 'artifacts/uploaded/input.csv' in md
    assert html.count('class="table-wrapper"') == 2
    assert '<a href="artifacts/uploaded/notes.pdf" download' in html and '<iframe' not in html and '<embed' not in html
    assert '<div class="attachment-strip">\n<section class="attachment-card">' in html
    assert '<table><thead><tr><th>Item</th><th>Count</th>' in html
    assert html.count('<img src="artifacts/generated/chart.svg"') == 2, "One preview for each assistant turn"
    assert "| Item | Count |" in md and md.count("](artifacts/generated/chart.svg)") >= 2


@pytest.mark.parametrize("same_bytes", [True, False])
def test_duplicate_workspace_filename_requires_matching_bytes(tmp_path: Path, same_bytes: bool) -> None:
    source = tmp_path / "work.json"
    source.write_text("{}", encoding="utf-8")
    package = tmp_path / "work"
    records = []
    for origin in ("uploaded", "generated"):
        path = package / "artifacts" / origin / "sales.xlsx"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"one" if same_bytes or origin == "uploaded" else b"two")
        records.append({"original_filename": path.name, "relative_path": path.relative_to(package).as_posix(),
                        "origin": origin})
    (package / "artifact-manifest.json").write_text(json.dumps({"artifacts": records}), encoding="utf-8")
    entries = load_artifact_entries(source)
    if same_bytes:
        assert entries["filename:sales.xlsx"]["absolute_path"] == package / "artifacts/generated/sales.xlsx"
    else:
        assert "filename:sales.xlsx" not in entries


def test_work_artifacts_attach_by_sediment_id_and_workspace_link(tmp_path: Path) -> None:
    input_path = tmp_path / "work-chat.json"
    input_path.write_text("{}", encoding="utf-8")
    package = tmp_path / "work-chat"
    generated = package / "artifacts" / "generated"
    generated.mkdir(parents=True)
    (generated / "generated-image.png").write_bytes(b"png")
    (generated / "workspace-notes.md").write_text("# Notes\n", encoding="utf-8")
    manifest = {
        "format_version": 2,
        "artifacts": [
            {
                "canonical_id": "file-work-image",
                "asset_pointer": "sediment://file-work-image",
                "relative_path": "work-chat/artifacts/generated/generated-image.png",
                "original_filename": "generated-image.png",
                "detected_mime_type": "image/png",
                "origin": "generated",
                "download_status": "downloaded",
            },
            {
                "relative_path": "work-chat/artifacts/generated/workspace-notes.md",
                "original_filename": "workspace-notes.md",
                "source_url": "https://chatgpt.com/backend-api/estuary/content",
                "detected_mime_type": "text/markdown",
                "origin": "generated",
                "download_status": "downloaded",
            },
        ],
    }
    (package / "artifact-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    document = RenderDocument(
        title="Work artifacts",
        turns=[
            RenderTurn(
                role="assistant",
                turn_id="turn-work",
                content="[Notes](sandbox:/workspace/scratch/fixture/workspace-notes.md)",
                media_items=[MediaItem(kind="asset_pointer", label="sediment://file-work-image")],
            )
        ],
    )
    output_path = tmp_path / "rendered" / "work-output.md"
    attach_local_artifacts(document=document, input_path=input_path, output_path=output_path)

    turn = document.turns[0]
    assert turn.media_items[0].metadata["canonical_id"] == "file-work-image"
    assert turn.media_items[0].url == "work-output/artifacts/generated/generated-image.png"
    assert turn.content == "[Notes](work-output/artifacts/generated/workspace-notes.md)"
    assert (tmp_path / "rendered" / "work-output" / "artifacts" / "generated" / "workspace-notes.md").exists()
    assert normalize_artifact_identifier("sediment://file-work-image") == "file-work-image"


def test_copy_artifact_package_skips_identical_materialized_file(tmp_path: Path) -> None:
    input_path = tmp_path / "source.json"
    input_path.write_text("{}", encoding="utf-8")
    source_file = tmp_path / "source" / "artifacts" / "generated" / "image.png"
    source_file.parent.mkdir(parents=True)
    source_file.write_bytes(b"same-image")
    source_manifest = tmp_path / "source" / "artifact-manifest.json"
    source_manifest.write_text("{}", encoding="utf-8")

    destination = tmp_path / "rendered"
    target = destination / "artifacts" / "generated" / "image.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"same-image")

    result = copy_artifact_package(input_path, destination, force=False)
    assert result.artifact_copied == ()
    assert result.artifact_reused == (target,)
    assert result.artifact_total == 1
    assert result.metadata_copied == (destination / "artifact-manifest.json",)
    assert result.metadata_reused == ()
    assert result.metadata_total == 1
    assert target.read_bytes() == b"same-image"


def test_copy_artifact_package_refuses_different_existing_file(tmp_path: Path) -> None:
    input_path = tmp_path / "source.json"
    input_path.write_text("{}", encoding="utf-8")
    source_file = tmp_path / "source" / "artifacts" / "generated" / "image.png"
    source_file.parent.mkdir(parents=True)
    source_file.write_bytes(b"new-image")

    destination = tmp_path / "rendered"
    target = destination / "artifacts" / "generated" / "image.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"existing-image")

    try:
        copy_artifact_package(input_path, destination, force=False)
    except RuntimeError as exc:
        assert "Refusing to overwrite existing artifact" in str(exc)
    else:
        raise AssertionError("Expected a different existing artifact to be protected")
    assert target.read_bytes() == b"existing-image"


def test_same_stem_output_materializes_artifact_outside_temporary_source(tmp_path: Path) -> None:
    input_path = tmp_path / "temporary" / "chat.json"
    source_file = input_path.parent / "chat/artifacts/generated/file-note.txt"
    source_file.parent.mkdir(parents=True)
    input_path.write_text("{}", encoding="utf-8")
    source_file.write_text("preserved", encoding="utf-8")
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="t", media_items=[MediaItem(kind="file_id", label="file-note")])])
    output_path = tmp_path / "rendered/chat.md"
    attach_local_artifacts(document=document, input_path=input_path, output_path=output_path)
    assert document.turns[0].media_items[0].url == "chat/artifacts/generated/file-note.txt"
    assert (output_path.parent / document.turns[0].media_items[0].url).read_text() == "preserved"


def test_copy_package_updates_manifest_root_when_output_stem_changes(tmp_path: Path) -> None:
    input_path = tmp_path / "source" / "chat.1.json"
    source_file = input_path.parent / "chat.1/artifacts/generated/note.txt"
    source_file.parent.mkdir(parents=True)
    input_path.write_text("{}", encoding="utf-8")
    source_file.write_text("note", encoding="utf-8")
    manifest = {"artifacts": [{"relative_path": "chat.1/artifacts/generated/note.txt", "download_status": "downloaded"}]}
    (source_file.parents[2] / "artifact-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    destination = tmp_path / "rendered/chat-1"
    copy_artifact_package(input_path, destination, force=False)
    copied = json.loads((destination / "artifact-manifest.json").read_text())
    entry = copied["artifacts"][0]
    assert entry["relative_path"] == "chat-1/artifacts/generated/note.txt"
    assert (destination.parent / entry["relative_path"]).read_text() == "note"
    assert entry["archive_relative_path"] == "chat.1/artifacts/generated/note.txt"


def test_adjacent_artifacts_without_manifest_and_no_unrelated_copies(tmp_path: Path) -> None:
    input_path = tmp_path / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    artifact = tmp_path / "artifacts/generated/note.md"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("# Note", encoding="utf-8")
    (tmp_path / "private.txt").write_text("do not copy", encoding="utf-8")
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="t", content="[Notes](sandbox:/mnt/data/note.md)")])
    output = tmp_path / "output"
    attach_local_artifacts(document=document, input_path=input_path, output_path=output / "chat.md", artifact_destination=output)
    assert document.turns[0].content == "[Notes](artifacts/generated/note.md)"
    copy_artifact_package(input_path, output, force=False)
    assert (output / "artifacts/generated/note.md").read_bytes() == artifact.read_bytes()
    assert not (output / "private.txt").exists()
    assert not (output / "chat.json").exists()


def test_adjacent_artifact_symlink_cannot_read_outside_package(tmp_path: Path) -> None:
    root = tmp_path / "package"
    root.mkdir()
    input_path = root / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / "artifacts").mkdir()
    (root / "artifacts/escape.txt").symlink_to(outside)
    (root / "artifact-manifest.json").write_text(json.dumps({"artifacts": [{"canonical_id": "file-escape", "relative_path": "artifacts/escape.txt"}]}), encoding="utf-8")
    assert load_artifact_entries(input_path) == {}
    with pytest.raises(ValueError, match="Symlinked artifact"):
        copy_artifact_package(input_path, tmp_path / "output", force=False)


def test_failed_capture_is_explicit_and_never_leaves_a_working_sandbox_link(tmp_path: Path) -> None:
    input_path = tmp_path / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    manifest = {"artifacts": [{"original_filename": "missing.csv", "download_status": "failed", "failure_reason": "HTTP 404 from download endpoint"}]}
    (tmp_path / "artifact-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    raw_manifest = (tmp_path / "artifact-manifest.json").read_bytes()
    locator = "sandbox:/workspace/scratch/session/missing.csv"
    code = f'`[code]({locator})`\n\n```text\n[code]({locator})\n```'
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="a", content=f'[Data]({locator})\n\n' + code)])
    attach_local_artifacts(document=document, input_path=input_path, output_path=tmp_path / "out/chat.html")
    turn = document.turns[0]
    assert "Data (not captured)" in turn.content
    assert code in turn.content, "Do not rewrite examples/recorded code as links"
    assert turn.media_items[0].metadata["unavailable_reason"] == "HTTP 404 from download endpoint"
    for formatter in (HTMLFormatter, MarkdownFormatter):
        output = formatter().format_document(document)
        assert "<summary>Artifacts</summary>" in output
        assert "Not captured" in output and "HTTP 404" in output
        assert f'href="{locator}"' not in output
    assert not list(tmp_path.rglob("missing.csv"))
    assert (tmp_path / "artifact-manifest.json").read_bytes() == raw_manifest


def test_captured_filename_with_spaces_unicode_and_parentheses_has_valid_url(tmp_path: Path) -> None:
    input_path = tmp_path / "chat.json"
    input_path.write_text("{}", encoding="utf-8")
    filename = "résumé (1).csv"
    artifact = tmp_path / "artifacts" / filename
    artifact.parent.mkdir()
    artifact.write_bytes(b"a,b\n1,2\n")
    document = RenderDocument(turns=[RenderTurn(role="assistant", turn_id="a", content='[Data](<sandbox:/mnt/data/résumé (1).csv>)')])
    output = tmp_path / "out/chat.html"
    attach_local_artifacts(document=document, input_path=input_path, output_path=output, artifact_destination=output.parent)
    assert document.turns[0].content == '[Data](artifacts/r%C3%A9sum%C3%A9%20%281%29.csv)'
    assert (output.parent / "artifacts" / filename).read_bytes() == artifact.read_bytes()
