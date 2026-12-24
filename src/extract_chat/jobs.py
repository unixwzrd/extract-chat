"""Sequential, transactional conversion jobs shared by the CLI and native app."""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from extract_chat.archive import ARCHIVE_SUFFIXES, extract_archive
from extract_chat.chunking import ChunkOptions
from extract_chat.cli import convert_file
from extract_chat.progress import report, reporting
from extract_chat.display_time import resolve_timezone
from extract_chat.formatters.activity_details import TOOL_JSON_MODES
from extract_chat.formatters.batch_index import BatchIndex, reserve_index
from extract_chat.i18n import UserFacingError, display_exception, tr

RESULT_MARKER = ".extract-chat-result.json"


class ResultOverwriteError(UserFacingError):
    """A destination is not safe to replace."""


@dataclass(frozen=True)
class ConversionOptions:
    format: str = "both"
    output_dir: Path | None = None
    force: bool = False
    css_file: str | None = None
    emit_tsv: bool = True
    media_index: bool = False
    verbose: bool = False
    schema_warning_detail: str = "summary"
    chunk_options: ChunkOptions | None = None
    timezone: str = "local"
    turn_index: bool = False
    tool_json: str = "readable"
    reference_style: str = "apa"

    def validate(self) -> None:
        resolve_timezone(self.timezone)
        if self.tool_json not in TOOL_JSON_MODES:
            raise ValueError("Tool JSON display must be readable, pretty, raw, or none.")
        if self.reference_style not in {"apa", "compact"}:
            raise ValueError("Reference style must be apa or compact.")
        if self.format not in {"markdown", "html", "both", "pdf"}:
            raise ValueError("Queued conversions support markdown, html, or both; use single-file mode for Jekyll.")
        if self.chunk_options:
            self.chunk_options.validate()
            if self.format not in {"markdown", "both"}:
                raise ValueError("Continuity chunks require Markdown or both output formats.")
        if self.css_file and self.format in {"html", "both"} and not Path(self.css_file).expanduser().is_file():
            raise ValueError(f"CSS file not found: {self.css_file}")
        if self.output_dir and self.output_dir.exists() and not self.output_dir.is_dir():
            raise ValueError(f"Output root is not a directory: {self.output_dir}")

    def arguments(self, destination: Path) -> argparse.Namespace:
        return argparse.Namespace(
            output=None, output_dir=str(destination), artifact_dir=None, flat_output=True,
            format=self.format, force=False, css_file=str(Path(self.css_file).expanduser().resolve()) if self.css_file and self.format in {"html", "both"} else None,
            emit_tsv=self.emit_tsv, media_index=self.media_index, verbose=self.verbose,
            timezone=self.timezone, turn_index=self.turn_index,
            tool_json=self.tool_json,
            reference_style=self.reference_style,
            schema_warning_detail=self.schema_warning_detail, log_file=None,
            gh_file_schema_issue=False, gh_repo="unixwzrd/extract-chat",
            jekyll_turn_id=None, jekyll_base_slug=None, jekyll_layout="page", jekyll_reference_title="References",
        )


def resolve_inputs(values: list[str]) -> list[Path]:
    """Literal paths win over patterns; discover everything before writing."""
    result: list[Path] = []
    seen: set[Path] = set()
    for value in values:
        expanded = os.path.expanduser(value)
        matches = [expanded] if Path(expanded).exists() else sorted(glob.glob(expanded, recursive="**" in expanded))
        if not matches:
            raise UserFacingError("Input or pattern has no matches: {path}", path=value)
        for match in matches:
            path = Path(match).resolve()
            if not path.is_file() or path.suffix.lower() not in ARCHIVE_SUFFIXES | {".json"}:
                raise UserFacingError("Unsupported input (expected JSON, LGPT or ZIP): {path}", path=match)
            if path not in seen:
                result.append(path)
                seen.add(path)
    return result


def _is_finder_metadata(path: Path) -> bool:
    if path.name != ".DS_Store":
        return False
    try:
        with path.open("rb") as stream:
            return stream.read(8) == b"\x00\x00\x00\x01Bud1"
    except OSError:
        return False


def validate_owned_result(destination: Path) -> None:
    """Only replace an intact managed result, never unrelated/additional files."""
    if destination.is_symlink() or not destination.is_dir():
        raise ResultOverwriteError("Refusing to replace an unmanaged output: {path}", path=destination)
    marker = destination / RESULT_MARKER
    if marker.is_symlink() or not marker.is_file():
        raise ResultOverwriteError("Refusing to replace a folder without an Extract Chat result marker: {path}", path=destination)
    metadata = json.loads(marker.read_text(encoding="utf-8"))
    if metadata.get("producer") != "extract-chat":
        raise ResultOverwriteError("Refusing to replace a result with an unrecognized result marker: {path}", path=destination)
    expected_files = set(metadata.get("files", []))
    expected_dirs = set(metadata.get("directories", []))
    files: set[str] = set()
    directories: set[str] = set()
    unexpected: set[str] = set()
    for path in destination.rglob("*"):
        if path == marker:
            continue
        name = path.relative_to(destination).as_posix()
        if path.is_symlink():
            unexpected.add(name)
        elif path.is_dir():
            directories.add(name)
        elif path.is_file():
            if name in expected_files or not _is_finder_metadata(path):
                files.add(name)
        else:
            unexpected.add(name)
    unexpected.update((files - expected_files) | (directories - expected_dirs))
    missing = (expected_files - files) | (expected_dirs - directories)
    if unexpected or missing:
        details = []
        for label, paths in (("Unexpected", unexpected), ("Missing", missing)):
            if paths:
                names = ", ".join(repr(name) for name in sorted(paths)[:3])
                details.append(f"{label}: {names}" + (f" (and {len(paths) - 3} more)" if len(paths) > 3 else ""))
        raise ResultOverwriteError("Refusing to replace a result with unrecognized or additional files: {path}\n{details}",
                                   path=destination, details="\n".join(details))


def plan_destinations(sources: list[Path], options: ConversionOptions) -> list[Path]:
    options.validate()
    reserved: set[str] = set()
    destinations = []
    for source in sources:
        root = options.output_dir.expanduser().resolve() if options.output_dir else source.parent
        destination = root / source.stem
        ordinal = 2
        while str(destination).casefold() in reserved or (destination.exists() and not options.force):
            destination = root / f"{source.stem}-{ordinal}"
            ordinal += 1
        if options.force and destination.exists():
            validate_owned_result(destination)
        if destination.is_symlink() or any(item.is_relative_to(destination.resolve()) for item in sources):
            raise ValueError(f"Output overlaps a source file: {destination}")
        reserved.add(str(destination).casefold())
        destinations.append(destination)
    return destinations


def run_jobs(sources: list[Path], options: ConversionOptions, sink: Callable[[dict[str, Any]], None] | None = None,
             *, pdf_writer: Callable[[Path], None] | None = None, index_title: str | None = None) -> list[dict[str, Any]]:
    if options.format == "pdf" and pdf_writer is None:
        raise ValueError("PDF export requires the Mac app.")
    destinations = plan_destinations(sources, options)
    with reserve_index(destinations, index_title) as batch:
        records = _convert_jobs(sources, destinations, options, sink, pdf_writer, batch)
    if sink:
        sink({"protocol_version": 1, "event": "summary", "results": records})
    return records


def _convert_jobs(sources: list[Path], destinations: list[Path], options: ConversionOptions,
                  sink: Callable[[dict[str, Any]], None] | None, pdf_writer: Callable[[Path], None] | None,
                  batch: BatchIndex | None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for index, (source, destination) in enumerate(zip(sources, destinations)):
        localized_failure = None
        def emit(event: dict[str, Any]) -> None:
            if sink:
                sink({"protocol_version": 1, **event, "input": str(source), "index": index, "count": len(sources)})
        emit({"event": "started", "output": str(destination)})
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".extract-chat-", dir=destination.parent) as temporary:
                holder = Path(temporary)
                staged = holder / "result"
                with reporting(emit):
                    report("reading")
                    if source.suffix.lower() in ARCHIVE_SUFFIXES:
                        extracted = extract_archive(source, holder / "input")
                        input_json = extracted.json_path
                    else:
                        input_json = source
                    arguments = options.arguments(staged)
                    if options.format == "pdf":
                        arguments.format = "html"  # Temporary input for the native PDF renderer.
                    elif pdf_writer and options.format == "markdown":
                        arguments.format = "both"
                    results = convert_file(str(input_json), arguments, options.chunk_options)
                    failures = [item for item in results if item.status == "failed"]
                    if failures:
                        localized_failure = "; ".join(item.localized_failure_message or item.failure_message or tr("Conversion failed") for item in failures)
                        raise ValueError("; ".join(item.failure_message or "Conversion failed" for item in failures))
                    transcripts = {item.format_name: item.output_path.name for item in results if item.output_path}
                    if pdf_writer:
                        html = next(item.output_path for item in results if item.format_name == "html")
                        if not html or html.parent != staged or not html.is_file() or html.is_symlink():
                            raise ValueError("Missing staged HTML for PDF export.")
                        pdf = html.with_suffix(".pdf")
                        if pdf.exists() or pdf.is_symlink():
                            raise FileExistsError(pdf)
                        report("pdf")
                        pdf_writer(html)
                        if pdf.is_symlink() or not pdf.is_file() or not pdf.stat().st_size:
                            raise ValueError("The PDF export did not produce a file.")
                        transcripts["pdf"] = pdf.name
                        if options.format in {"markdown", "pdf"}:
                            html.unlink()
                            del transcripts["html"]
                    if batch and "html" in transcripts:
                        batch.add_backlink(staged / transcripts["html"])
                    report("copying-source")
                    source_copy = staged / input_json.name
                    if source_copy.exists() or input_json.name == RESULT_MARKER:
                        raise ValueError(f"Source JSON name conflicts with a generated file: {input_json.name}")
                    shutil.copyfile(input_json, source_copy)
                    files = sorted(str(path.relative_to(staged)) for path in staged.rglob("*") if path.is_file())
                    directories = sorted(str(path.relative_to(staged)) for path in staged.rglob("*") if path.is_dir())
                    (staged / RESULT_MARKER).write_text(json.dumps({"producer": "extract-chat", "files": files, "directories": directories}, indent=2) + "\n", encoding="utf-8")
                    report("finishing")
                    if destination.exists():
                        if not options.force:
                            raise FileExistsError(f"Destination appeared while converting; retry: {destination}")
                        validate_owned_result(destination)
                        destination.rename(holder / "previous")
                    try:
                        staged.rename(destination)
                    except BaseException:
                        if (holder / "previous").exists():
                            (holder / "previous").rename(destination)
                        raise
            record = {"event": "finished", "status": "completed", "output": str(destination), "warnings": sum(item.warning_count for item in results)}
            record["transcripts"] = transcripts
            if batch:
                batch.add(destination, results[0].title or "", transcripts)
                record["batch_index"] = batch.path.name
            if any("no_continuity_turns" in (item.warning_codes or []) for item in results):
                record["notices"] = ["no_continuity_turns"]
        except KeyboardInterrupt:
            record = {"event": "finished", "status": "cancelled"}
            records.append({**record, "input": str(source)})
            emit(record)
            for pending in sources[index + 1:]:
                records.append({"event": "finished", "status": "cancelled", "input": str(pending)})
            break
        except Exception as error:
            record = {"event": "finished", "status": "failed", "error": str(error)}
            display = localized_failure or display_exception(error)
            if display != str(error):
                record["localized_error"] = display
        records.append({**record, "input": str(source)})
        emit(record)
    return records
