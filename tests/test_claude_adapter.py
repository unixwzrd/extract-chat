"""Regression coverage for LogGPT's native Claude JSON and Plus archive."""

from copy import deepcopy
import json
from pathlib import Path
import zipfile

import pytest

from extract_chat.adapters import parse_source
from extract_chat.chunking import ChunkOptions
from extract_chat.context.document_context import DocumentContext
from extract_chat.formatters.claude_charts import render_claude_charts
from extract_chat.formatters.html_formatter import HTMLFormatter
from extract_chat.jobs import ConversionOptions, run_jobs
from extract_chat.processors.turn_processor import TurnProcessorV2
from extract_chat.schemas.conversation import Conversation
from extract_chat.schemas.render_models import ToolActivityItem


@pytest.fixture
def chat() -> dict:
    time = "2026-12-16T10:20:30.123Z"
    return {
        "uuid": "coffee", "name": "Coffee test", "model": "claude-fixture", "created_at": time,
        "updated_at": time, "current_leaf_message_uuid": "selected",
        "chat_messages": [
            {"uuid": "other", "sender": "assistant", "parent_message_uuid": "ask", "created_at": time,
             "content": [{"type": "text", "text": "Alternate branch."}]},
            {"uuid": "selected", "sender": "assistant", "parent_message_uuid": "ask", "created_at": time,
             "text": "Do not duplicate fallback text.", "content": [
                 {"type": "thinking", "thinking": "Hidden text."},
                 {"type": "text", "text": "First paragraph."},
                 {"type": "tool_use", "name": "visualize:show_widget", "id": "chart",
                  "input": {"title": "Coffee", "widget_code": "<script>alert(1)</script>"}},
                 {"type": "tool_result", "name": "visualize:show_widget", "tool_use_id": "chart", "content": []},
                 {"type": "tool_result", "name": "present_files", "content": [
                     {"type": "local_resource", "file_path": "/mnt/user-data/outputs/report.csv"},
                     {"type": "local_resource", "file_path": "/mnt/user-data/outputs/../outside"},
                 ]},
                 {"type": "text", "text": "Second paragraph with **formatting**."},
             ]},
            {"uuid": "ask", "sender": "human", "parent_message_uuid": "00000000-0000-0000-0000-000000000000",
             "index": 0, "created_at": time, "text": "Summarize my file.",
             "files": [{"path": "/mnt/user-data/uploads/input.csv"}],
             "attachments": [{"id": "snippet", "file_name": "code.txt", "extracted_content": "sample"}]},
        ],
    }


def test_claude_active_path_and_inert_activity(chat: dict) -> None:
    original = deepcopy(chat)
    parsed = parse_source(chat)
    assert parsed.adapter == "claude" and not parsed.diagnostics.warnings
    assert chat == original
    conversation = Conversation.model_validate(parsed.conversation)
    assert conversation.current_node == "selected" and conversation.default_model_slug == "claude-fixture"
    try:
        DocumentContext.initialize(conversation=conversation)
        document = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()
    assert [turn.role for turn in document.turns] == ["user", "assistant"]
    reply = document.turns[1]
    assert reply.content == "First paragraph.\n\nSecond paragraph with **formatting**."
    assert len(reply.tools_used) == 3
    assert reply.tools_used[0].metadata["pair_id"] == reply.tools_used[1].metadata["pair_id"]
    assert [item.metadata["canonical_id"] for item in reply.media_items] == [
        "claude:widget:selected:2", "claude:/mnt/user-data/outputs/report.csv",
    ]
    html = HTMLFormatter().format_document(document)
    assert "visualize:show_widget" in html and "<script>alert(1)</script>" not in html
    assert "Hidden text." not in html and "Alternate branch." not in html
    assert "Chart.js v" not in html


def test_claude_offline_chart_uses_data_not_archived_scripts(chat: dict) -> None:
    code = """
    <label>Minimum revenue</label><input type="range" id="min" min="0" max="50" value="0">
    <p>Showing 2 of 2 drinks</p><button id="reset">Reset</button>
    <script src="https://example.org/chart.js"></script><script>
    const names = ['Tea', '＜script＞alert(42)＜/script＞'];
    const revenue = [19, 32];
    const chart = new Chart(canvas, {type: 'bar', data: {labels: names, datasets: [{data: revenue.slice()}]}});
    const kept = revenue.map(v => v >= minVal ? v : null);
    alert("NEVER_RUN"); const currency = '$';
    </script>
    """
    blocks = chat["chat_messages"][1]["content"]
    blocks[2]["input"]["widget_code"] = code
    blocks.append({"type": "tool_use", "name": "chart_display_v0", "id": "native",
                   "input": {"style": "line", "x_axis": {"data": ["Mon", "Tue"]},
                             "series": [{"name": "Hot", "values": [20, 30]}]}})
    for i, source in enumerate([code, code.replace("19, 32", "compute(), 32")]):
        blocks.append({"type": "tool_use", "name": "visualize:show_widget", "id": f"widget{i}",
                       "input": {"widget_code": source}})
    conversation = Conversation.model_validate(parse_source(chat).conversation)
    try:
        DocumentContext.initialize(conversation=conversation)
        document = TurnProcessorV2().process_conversation(conversation)
    finally:
        DocumentContext.reset()
    html = HTMLFormatter(config={"tool_json": "none"}).format_document(document)
    assert html.count('<figure class="claude-threshold"') == 2
    assert 'data-kind="line" data-axis="x"' in html
    assert 'figure.exported-chart' in html and 'figure.claude-threshold' in html
    assert html.index("First paragraph.") < html.index('<figure class="claude-threshold"') < html.index("Second paragraph")
    assert html.count('id="view-interactive-chart"') == html.count('href="#view-interactive-chart"') == 1
    assert html.count("Chart.js v4.4.1") == 1 and "Chart.js Contributors" in html
    assert '<span>Tea</span>: $<b>19</b>' in html and 'max="50"' in html
    assert "NEVER_RUN" not in html and "example.org/chart.js" not in html
    assert "<script>alert(42)</script>" not in html and "compute()" not in html


@pytest.mark.parametrize("problem", ["window", "duplicate", "missing", "cycle", "empty", "truncated", "wrong-role"])
def test_claude_rejects_incomplete_or_broken_history(chat: dict, problem: str) -> None:
    answer = chat["chat_messages"][1]
    if problem == "window":
        chat["body_load"] = {"omitted_message_uuids": ["selected"]}
    elif problem == "duplicate":
        chat["chat_messages"].append(answer)
    elif problem == "missing":
        answer["parent_message_uuid"] = "missing"
    elif problem == "cycle":
        answer["parent_message_uuid"] = "selected"
    elif problem == "empty":
        answer.update(content=[], text="")
    elif problem == "truncated":
        answer["truncated"] = True
    else:
        answer["sender"] = "invalid"
    with pytest.raises(ValueError):
        parse_source(chat)


def test_claude_drawing_chart_and_quadratic_are_data_only() -> None:
    def tool(payload: dict, name: str = "visualize:show_widget") -> ToolActivityItem:
        return ToolActivityItem(category="tool_call", title=name, content=json.dumps(payload),
                                metadata={"source": "claude", "tool_name": name})

    drawing = '<svg xmlns="http://www.w3.org/2000/svg"><title>Lake</title><circle r="1"/></svg>'
    quadratic = "".join(f'<input type="range" id="s{k}" min="-3" max="3" step="0.5" value="{v}">'
                        for k, v in zip("abc", (1, -2, -3)))
    quadratic += '<script>var y=a*x*x+b*x+c;alert(42)</script>'
    chart = {"style": "bar", "x_axis": {"data": ["Mon", "Tue"]},
             "series": [{"name": "Hot", "values": [20, 30]}]}
    previews = render_claude_charts([
        tool({"widget_code": drawing}), tool(chart, "chart_display_v0"), tool({"widget_code": quadratic}),
        tool({"widget_code": drawing.replace("<circle", '<circle onload="alert(42)"')}),
        tool({"widget_code": quadratic.replace('step="0.5"', 'step="nan"')}),
        tool({**chart, "series": [{"values": [10]}]}, "chart_display_v0"),
    ])
    assert len(previews) == 3
    assert 'alt="Lake" src="data:image/svg+xml;base64,' in previews[0]
    assert "<td>Tue</td><td>30</td>" in previews[1]
    assert 'data-a-range="-3.0 3.0 0.5"' in previews[2] and 'Roots: -1, 3' in previews[2]
    assert "alert(42)" not in "".join(previews)


@pytest.mark.parametrize("extension", ["json", "lgpt"])
def test_claude_clean_transcripts_and_handoff(chat: dict, tmp_path: Path, extension: str) -> None:
    source = tmp_path / f"example.{extension}"
    chat["chat_messages"][2]["files"].extend([
        {"file_kind": "image", "file_uuid": "photo", "file_name": "sunset.png"},
        {"file_kind": "document", "uuid": "document", "file_name": "invoice.pdf"},
    ])
    raw = json.dumps(chat)
    if extension == "lgpt":
        with zipfile.ZipFile(source, "w") as bundle:
            bundle.writestr("example.json", raw)
            bundle.writestr("example/artifacts/generated/report.csv", "item,total\ncoffee,42\n")
            bundle.writestr("example/artifacts/uploaded/sunset.png", b"fixture")
            bundle.writestr("example/artifacts/uploaded/invoice.pdf", b"fixture")
            bundle.writestr("example/artifact-manifest.json", json.dumps({"format_version": 2, "artifacts": [{
                "canonical_id": "claude:/mnt/user-data/outputs/report.csv", "origin": "generated",
                "relative_path": "example/artifacts/generated/report.csv", "saved_filename": "report.csv",
                "download_status": "downloaded",
            }, {
                "canonical_id": "claude:file:photo", "origin": "uploaded",
                "relative_path": "example/artifacts/uploaded/sunset.png", "saved_filename": "sunset.png",
                "download_status": "downloaded",
            }, {
                "canonical_id": "claude:file:document", "origin": "uploaded",
                "relative_path": "example/artifacts/uploaded/invoice.pdf", "saved_filename": "invoice.pdf",
                "download_status": "downloaded",
            }]}))
    else:
        source.write_text(raw, encoding="utf-8")
    options = ConversionOptions(output_dir=tmp_path / "results", chunk_options=ChunkOptions(), tool_json="none")
    result = run_jobs([source], options)[0]
    assert result["status"] == "completed", result
    root = Path(result["output"])
    assert (root / "example.json").read_text(encoding="utf-8") == raw
    for pattern in ("*.md", "*.html", "*-chunks/*-part-*.md"):
        rendered = next(root.glob(pattern)).read_text(encoding="utf-8")
        assert rendered.index("Summarize my file.") < rendered.index("First paragraph.") < rendered.index("Second paragraph")
        assert "visualize:show_widget" not in rendered and "alert(1)" not in rendered
        assert "report.csv" in rendered and "input.csv" in rendered and "code.txt" in rendered
        assert ("artifacts/generated/report.csv" in rendered) == (extension == "lgpt")
        if pattern in ("*.md", "*.html"):
            for filename in ("sunset.png", "invoice.pdf"):
                assert rendered.index(filename) < rendered.index("First paragraph.")
                assert ("artifacts/uploaded/" + filename in rendered) == (extension == "lgpt")
        assert "Alternate branch." not in rendered and "Hidden text." not in rendered
