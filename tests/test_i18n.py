from __future__ import annotations

import gettext
import json
from pathlib import Path
import re
import string
import tomllib

import pytest

from extract_chat import cli
from extract_chat.i18n import LANGUAGES, resolve_language
from extract_chat.chunking import ChunkOptions
from extract_chat.jobs import ConversionOptions, run_jobs
from extract_chat.formatters.reading_view import ReadingNavigation, reading_header
from extract_chat.schemas.render_models import RenderDocument, RenderTurn
from tests.sample_data import SAMPLE_PATH


ROOT = Path(__file__).resolve().parents[1]
SWIFT_CATALOG = ROOT / "macos/ExtractChatApp/Sources/ExtractChatApp/Resources/Localizable.xcstrings"
PYTHON_CATALOGS = ROOT / "src/extract_chat/locale"
FORMATTER = string.Formatter()


def _fields(text: str) -> list[str]:
    return sorted(field for _, field, _, _ in FORMATTER.parse(text) if field is not None)


def test_language_overrides_and_fallbacks() -> None:
    assert resolve_language({"EXTRACT_CHAT_LANGUAGE": "ja", "LC_ALL": "de_DE.UTF-8"}) == "ja"
    assert resolve_language({"LC_MESSAGES": "fr_CA.UTF-8", "LANG": "es_MX.UTF-8"}) == "fr"
    assert resolve_language({"LANG": "zh_CN.UTF-8"}) == "zh-Hans"
    assert resolve_language({"LANG": "it_IT.UTF-8"}) == "it"
    assert resolve_language({"LANG": "pt_BR.UTF-8"}) == "pt"
    assert resolve_language({"EXTRACT_CHAT_LANGUAGE": "pt-PT"}) == "pt"
    assert resolve_language({"LANG": "zh_TW.UTF-8"}) == "en"
    assert resolve_language({"LC_ALL": "C.UTF-8"}) == "en"
    assert resolve_language({"EXTRACT_CHAT_LANGUAGE": "../../de"}) == "en"


def test_catalogs_match_compiled_gettext_and_preserve_placeholders() -> None:
    swift = json.loads(SWIFT_CATALOG.read_text(encoding="utf-8"))
    assert swift["sourceLanguage"] == "en"
    expected = set(LANGUAGES) - {"en"}
    swift_placeholder = re.compile(r"%(?:\d+\$)?(?:lld|d|@)")
    for english, row in swift["strings"].items():
        assert set(row["localizations"]) == expected, english
        for entry in row["localizations"].values():
            unit = entry["stringUnit"]
            assert unit["state"] == "translated" and unit["value"]
            assert sorted(swift_placeholder.findall(unit["value"])) == sorted(swift_placeholder.findall(english)), english

    base_messages = None
    for locale in expected:
        folder = PYTHON_CATALOGS / locale / "LC_MESSAGES"
        with (folder / "extract_chat.mo").open("rb") as handle:
            catalog = gettext.GNUTranslations(handle)
        pairs = re.findall(r'^msgid (".*")\nmsgstr (".*")$', (folder / "extract_chat.po").read_text(encoding="utf-8"), re.M)
        messages = {json.loads(key): json.loads(value) for key, value in pairs if key != '""'}
        assert len(messages) >= 80
        if base_messages is None:
            base_messages = messages.keys()
        assert messages.keys() == base_messages
        for english, localized in messages.items():
            assert localized and catalog.gettext(english) == localized
            assert _fields(english) == _fields(localized), (locale, english)


@pytest.mark.parametrize(("lang", "usage"), [("en", "usage:"), ("es", "uso:"), ("fr", "utilisation :"),
                                            ("de", "Aufruf:"), ("it", "uso:"), ("pt", "uso:"),
                                            ("ja", "使用法："), ("zh-Hans", "用法：")])
def test_cli_help_language_does_not_translate_options(monkeypatch, lang: str, usage: str) -> None:
    monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", lang)
    help_text = cli.build_parser().format_help()
    assert help_text.startswith(usage)
    assert "--chunk-include {citations,image-prompts,tools,reasoning,metadata}" in help_text


def test_bad_json_reports_localized_error_without_changing_job_protocol(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "sample.json"
    source.write_bytes(b"{")
    monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", "en")
    english = run_jobs([source], ConversionOptions())[0]
    assert english.pop("localized_error").startswith("Invalid JSON")
    monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", "fr")
    french = run_jobs([source], ConversionOptions())[0]
    localized = french.pop("localized_error")
    assert french == english
    assert french["event"] == "finished" and french["status"] == "failed"
    assert localized.startswith("JSON non valide") and source.read_bytes() == b"{"


def test_language_does_not_change_any_exported_bytes(tmp_path: Path, monkeypatch) -> None:
    def exported(locale: str) -> dict[Path, bytes]:
        monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", locale)
        options = ConversionOptions(output_dir=tmp_path / locale, chunk_options=ChunkOptions())
        result = run_jobs([SAMPLE_PATH], options)[0]
        assert result["status"] == "completed"
        root = Path(result["output"])
        return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    english, japanese = exported("en"), exported("ja")
    assert english.keys() == japanese.keys()
    for path in english.keys() - {next(path for path in english if path.suffix == ".html")}:
        assert english[path] == japanese[path]
    html_path = next(path for path in english if path.suffix == ".html")
    def without_reading_chrome(data: bytes) -> bytes:
        text = data.decode("utf-8")
        text = re.sub(r'<html lang="[^"]+">', '<html lang="_">', text)
        text = re.sub(r'<p class="reading-deck">.*?</p>', "", text, flags=re.S)
        text = re.sub(r'<nav class="reading-nav".*?</nav>', "", text, flags=re.S)
        text = re.sub(r'<p class="attachment-heading">[^<]*</p>', "", text)
        text = re.sub(r'<summary class="reading-info">(?:File details|ファイルの詳細)</summary>', "", text)
        text = re.sub(r'<dialog id="attachment-viewer".*?</dialog>', "", text, flags=re.S)
        return text.encode("utf-8")
    assert without_reading_chrome(english[html_path]) == without_reading_chrome(japanese[html_path])
    assert b"turns" in english[html_path] and "ターン".encode() in japanese[html_path]


@pytest.mark.parametrize(("lang", "turn", "turns", "jump", "chart"), [
    ("es", "turno", "turnos", "Ir al contenido", "Gráfico"),
    ("fr", "tour", "tours", "Aller au contenu", "Graphique"),
    ("de", "Beitrag", "Beiträge", "Zum Inhalt springen", "Diagramm"),
    ("it", "turno", "turni", "Vai al contenuto", "Grafico"),
    ("pt", "turno", "turnos", "Ir para o conteúdo", "Gráfico"),
    ("ja", "ターン", "ターン", "コンテンツへ移動", "グラフ"),
    ("zh-Hans", "轮对话", "轮对话", "跳转到内容", "图表"),
])
def test_reading_view_chrome_is_localized_and_preserves_provider_labels(
    monkeypatch, lang: str, turn: str, turns: str, jump: str, chart: str,
) -> None:
    monkeypatch.setenv("EXTRACT_CHAT_LANGUAGE", lang)
    doc = RenderDocument(conversation_origin="claude", default_model_slug="claude-sonnet-5-5")
    one = reading_header(doc, [RenderTurn(role="assistant", turn_id="a")], "2026-12-16")
    multiple = reading_header(doc, [RenderTurn(role="user", turn_id="u"),
                                    RenderTurn(role="assistant", turn_id="a")], "2026-12-16")
    assert f"{turn}<strong" in one and "Claude Sonnet 5.5" in one
    assert f"{turns}<strong" in multiple
    assert "2026-12-16" in multiple

    nav = ReadingNavigation()
    nav.previews('<figure class="exported-chart"><svg></svg></figure>')
    html = nav.render()
    assert f'aria-label="{jump}"' in html
    assert f">{chart}</a>" in html
    assert "ChatGPT" not in html and "Claude" not in html


def test_release_versions_and_wheel_resources_are_synchronized() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    assert version == "1.1.0"
    assert f'__version__ = "{version}"' in (ROOT / "src/extract_chat/__init__.py").read_text(encoding="utf-8")
    pbx = (ROOT / "macos/ExtractChatApp/ExtractChatApp.xcodeproj/project.pbxproj").read_text(encoding="utf-8")
    assert pbx.count(f"MARKETING_VERSION = {version};") == 2
    assert pbx.count("CURRENT_PROJECT_VERSION = 4;") == 2
    package_data = project["tool"]["setuptools"]["package-data"]["extract_chat"]
    assert "locale/*/LC_MESSAGES/*.mo" in package_data
    assert "vendor/chart.umd.js" in package_data
    assert (ROOT / "src/extract_chat/vendor/chart.umd.js").is_file()
