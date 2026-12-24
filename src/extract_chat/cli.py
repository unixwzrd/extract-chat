#!/usr/bin/env python
"""Command line interface for extract_chat."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha1
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zipfile import BadZipFile

from pydantic import ValidationError

from extract_chat import __version__
from extract_chat.archive import ARCHIVE_SUFFIXES, ArchiveError, extract_archive
from extract_chat.artifact_package import attach_local_artifacts, copy_artifact_package, load_artifact_entries, validate_artifact_package_destination
from extract_chat.formatters.activity_details import TOOL_JSON_MODES
from extract_chat.chunking import CHUNK_INCLUDES, ChunkOptions, ChunkingError, NoContinuityTurns, build_markdown_chunks, write_chunk_bundle
from extract_chat.context.document_context import DocumentContext
from extract_chat.formatters import HTMLFormatter, MarkdownFormatter
from extract_chat.formatters.jekyll_formatter import JekyllTurnExporter
from extract_chat.formatters.pdf_blocks import pdf_blocks
from extract_chat.i18n import LocalizedArgumentParser, display_exception, tr
from extract_chat.adapters import parse_source
from extract_chat.processors.turn_processor import TurnProcessorV2
from extract_chat.schemas.conversation import Conversation
from extract_chat.schemas.render_models import RenderDocument, SchemaDiagnostics
from extract_chat.naming import canonical_conversation_stem, sanitize_title
from extract_chat.progress import report
from extract_chat.tables import write_embedded_tables

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s %(name)s:%(lineno)d: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_GITHUB_ISSUES_URL = "https://github.com/unixwzrd/extract-chat/issues"
_GITHUB_NEW_ISSUE_URL = f"{_GITHUB_ISSUES_URL}/new"
_DEFAULT_GH_REPO = "unixwzrd/extract-chat"
@dataclass
class ExportResult:
    input_path: Path
    format_name: str
    status: str
    output_path: Path | None = None
    schema_report_path: Path | None = None
    warning_count: int = 0
    warning_codes: list[str] | None = None
    failure_type: str | None = None
    failure_message: str | None = None
    media_inventory_path: Path | None = None
    elapsed_seconds: float = 0.0
    localized_failure_message: str | None = None
    title: str | None = None


def _slugify(value: str | None) -> str:
    if not value:
        return ""
    slug = value.lower()
    slug = _SLUG_CLEAN_RE.sub("-", slug)
    return slug.strip("-")


def _format_schema_issue_body(
    *,
    diagnostics: SchemaDiagnostics,
    input_path: Path | None = None,
    report_path: Path | None = None,
) -> str:
    warning_codes = sorted({warning.code for warning in diagnostics.warnings})
    signature = _schema_signature(diagnostics)
    body_lines = [
        "## Schema Drift Report",
        "",
        f"- schema signature: `{signature}`",
        f"- extract-chat version: `{__version__}`",
        f"- warning codes: `{', '.join(warning_codes) or 'none'}`",
        f"- content types: `{', '.join(diagnostics.content_types) or 'none'}`",
        f"- unknown top-level keys: `{', '.join(diagnostics.unknown_top_level_keys) or 'none'}`",
    ]
    if input_path is not None:
        body_lines.append(f"- source file: `{input_path.name}`")
    if report_path is not None:
        body_lines.append(f"- schema report path: `{report_path}`")
    body_lines.extend(
        [
            "",
            "## What Happened",
            "",
            "Describe the rendering problem or parse failure here.",
            "",
            "## Attachments",
            "",
            "- Attach the generated schema exception report.",
            "- Attach a redacted JSON sample if possible.",
        ]
    )
    return "\n".join(body_lines)


def _schema_signature(diagnostics: SchemaDiagnostics) -> str:
    payload = {
        "warning_codes": sorted({warning.code for warning in diagnostics.warnings}),
        "content_types": sorted(diagnostics.content_types),
        "unknown_top_level_keys": sorted(diagnostics.unknown_top_level_keys),
    }
    return sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def _build_schema_issue_url(
    *,
    diagnostics: SchemaDiagnostics,
    input_path: Path | None = None,
    report_path: Path | None = None,
) -> str:
    warning_codes = sorted({warning.code for warning in diagnostics.warnings})
    title_codes = ", ".join(warning_codes[:3]) if warning_codes else "schema-drift"
    title = f"Schema drift: {title_codes}"
    body = _format_schema_issue_body(diagnostics=diagnostics, input_path=input_path, report_path=report_path)
    return f"{_GITHUB_NEW_ISSUE_URL}?{urlencode({'title': title, 'body': body})}"


def _emit_schema_warnings(
    diagnostics: SchemaDiagnostics,
    *,
    input_path: Path,
    detail: str,
) -> None:
    if detail == "full":
        for warning in diagnostics.warnings:
            logger.warning(
                "Schema warning [%s] at %s%s: %s",
                warning.code,
                warning.path,
                f" (turn {warning.turn_id})" if warning.turn_id else "",
                warning.message,
            )
    if diagnostics.warnings:
        issue_url = _build_schema_issue_url(diagnostics=diagnostics, input_path=input_path)
        codes = ", ".join(sorted({warning.code for warning in diagnostics.warnings}))
        logger.warning("%s", tr(
            "Schema drift was detected. Export continued with fallback handling where possible. "
            "Warning codes: {codes}. Please open a GitHub issue and attach the generated schema exception report plus a redacted sample JSON when possible. "
            "Issue link: {url}",
            codes=codes or "none", url=issue_url,
        ))


def _schema_report_path(
    *,
    output_path: Path | None,
    output_dir: Path | None,
    input_file: str,
    fmt: str,
) -> Path:
    base_name = Path(input_file).stem
    if fmt == "jekyll" and output_dir is not None:
        return output_dir / f"{base_name}-schema-exception-report.json"
    if output_path is not None:
        parent = output_path.parent if output_path.suffix else output_path
        return parent / f"{base_name}-schema-exception-report.json"
    return Path(f"{base_name}-schema-exception-report.json")


def _write_schema_report(
    *,
    diagnostics: SchemaDiagnostics,
    destination: Path,
    conversation: Conversation | None,
    input_path: Path | None,
) -> None:
    issue_url = _build_schema_issue_url(diagnostics=diagnostics, input_path=input_path, report_path=destination)
    issue_body = _format_schema_issue_body(diagnostics=diagnostics, input_path=input_path, report_path=destination)
    issue_title = f"Schema drift: {', '.join(sorted({warning.code for warning in diagnostics.warnings})[:3]) or 'schema-drift'}"
    payload = {
        "extract_chat_version": __version__,
        "conversation_id": getattr(conversation, "conversation_id", None) if conversation else None,
        "content_types": diagnostics.content_types,
        "unknown_top_level_keys": diagnostics.unknown_top_level_keys,
        "warnings": [warning.model_dump() for warning in diagnostics.warnings],
        "issue_url": issue_url,
        "issue_title": issue_title,
        "issue_body": issue_body,
        "guidance": (
            "Open a GitHub issue and attach this report with a redacted JSON sample "
            f"if you want this schema variation supported in a later patch: {issue_url}"
        ),
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    issue_bundle_path = destination.with_name(destination.name.replace("-schema-exception-report.json", "-schema-issue.md"))
    issue_bundle_path.write_text(issue_body.rstrip() + "\n", encoding="utf-8")
    logger.warning("Wrote schema exception report to: %s", destination)
    logger.warning("Wrote schema issue bundle to: %s", issue_bundle_path)
    logger.warning("Open a prefilled schema issue here: %s", issue_url)


def _maybe_file_schema_issue(
    *,
    diagnostics: SchemaDiagnostics,
    input_path: Path,
    report_path: Path | None,
    repo: str,
) -> None:
    if not diagnostics.warnings:
        return
    signature = _schema_signature(diagnostics)
    search_term = f'"schema signature: `{signature}`" in:body state:open'
    try:
        search = subprocess.run(
            ["gh", "issue", "list", "--repo", repo, "--search", search_term, "--json", "number,title,url"],
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError:
        logger.warning("`gh` is not installed; skipping automatic schema issue filing.")
        return
    except subprocess.CalledProcessError as exc:
        logger.warning("Unable to query GitHub issues with `gh`; skipping automatic schema issue filing: %s", exc.stderr.strip() or exc)
        return

    existing = json.loads(search.stdout or "[]")
    if existing:
        issue = existing[0]
        logger.warning(
            "A matching schema issue already exists for signature %s: #%s %s",
            signature,
            issue.get("number"),
            issue.get("url"),
        )
        return

    title = f"Schema drift: {', '.join(sorted({warning.code for warning in diagnostics.warnings})[:3]) or 'schema-drift'}"
    body = _format_schema_issue_body(diagnostics=diagnostics, input_path=input_path, report_path=report_path)
    try:
        created = subprocess.run(
            ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body, "--label", "schema-drift"],
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        logger.warning("Unable to create GitHub issue with `gh`: %s", exc.stderr.strip() or exc)
        return

    logger.warning("Created schema issue for signature %s: %s", signature, created.stdout.strip())


def _configure_logging(*, verbose: bool, log_file: str | None) -> None:
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    if log_file:
        for handler in root_logger.handlers:
            if isinstance(handler, logging.FileHandler) and handler.baseFilename == os.path.abspath(log_file):
                return
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(root_logger.level)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s:%(lineno)d: %(message)s"))
        root_logger.addHandler(fh)


def _iter_media_candidates(value: Any) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if isinstance(value, dict):
        if value.get("type") == "conversation_context_citation":
            return []
        media_keys = (
            "url",
            "content_url",
            "thumbnail_url",
            "image_url",
            "image_urls",
            "download_url",
            "asset_pointer",
            "file_id",
            "audio_asset_pointer",
        )
        matched = {key: value.get(key) for key in media_keys if key in value and value.get(key)}
        if matched:
            candidates.append(matched)
        for key, child in value.items():
            if key != "conversation_context_citation_metadata":
                candidates.extend(_iter_media_candidates(child))
    elif isinstance(value, list):
        for item in value:
            candidates.extend(_iter_media_candidates(item))
    return candidates


def _collect_media_inventory(conversation: Conversation) -> list[dict[str, Any]]:
    inventory: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str, str]] = set()
    for turn_id, turn in getattr(conversation, "mapping", {}).items():
        message = getattr(turn, "message", None)
        if not message:
            continue
        role = getattr(getattr(message, "author", None), "role", None)
        content = getattr(message, "content", None)
        content_type = getattr(content, "content_type", None)
        payloads: list[Any] = []
        if content is not None and hasattr(content, "model_dump"):
            payloads.append(content.model_dump())
        metadata = getattr(message, "metadata", None)
        if isinstance(metadata, dict):
            payloads.append(metadata)
        parts = getattr(content, "parts", None)
        if isinstance(parts, list):
            payloads.append(parts)
        for payload in payloads:
            for candidate in _iter_media_candidates(payload):
                normalized = json.dumps(candidate, sort_keys=True, default=str)
                key = (getattr(message, "id", None), str(turn_id), normalized)
                if key in seen:
                    continue
                seen.add(key)
                inventory.append(
                    {
                        "turn_id": str(turn_id),
                        "message_id": getattr(message, "id", None),
                        "role": role,
                        "content_type": content_type,
                        "media": candidate,
                    }
                )
    return inventory


def _write_media_inventory(
    *,
    conversation: Conversation,
    input_path: Path,
    output_path: Path | None,
    output_dir: Path | None,
    format_name: str,
    inventory_dir: Path | None = None,
) -> Path | None:
    inventory = _collect_media_inventory(conversation)
    if not inventory:
        return None
    if inventory_dir is not None:
        base_dir = inventory_dir
    elif format_name == "jekyll" and output_dir is not None:
        base_dir = output_dir / input_path.stem
    elif output_path is not None:
        base_dir = output_path.parent / input_path.stem
    else:
        base_dir = input_path.parent / input_path.stem
    base_dir.mkdir(parents=True, exist_ok=True)
    destination = base_dir / "media-index.json"
    payload = {
        "conversation_title": getattr(conversation, "title", None),
        "conversation_id": getattr(conversation, "conversation_id", None),
        "source_file": input_path.name,
        "media_count": len(inventory),
        "items": inventory,
    }
    destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    logger.info("Wrote media inventory to: %s", destination)
    return destination


def _load_conversation(
    input_file: str,
    *,
    verbose: bool,
    schema_warning_detail: str,
    emit_schema_warnings: bool = True,
) -> tuple[Conversation, SchemaDiagnostics]:
    with open(input_file, "r", encoding="utf-8") as handle:
        raw_text = handle.read()
    raw_obj = json.loads(raw_text)
    parsed = parse_source(raw_obj)
    diagnostics = parsed.diagnostics
    raw_obj = parsed.conversation
    if emit_schema_warnings:
        _emit_schema_warnings(diagnostics, input_path=Path(input_file), detail=schema_warning_detail)

    try:
        conversation = Conversation.model_validate(raw_obj)
    except ValidationError as exc:
        raise RuntimeError(
            "The JSON could not be parsed into a usable conversation. "
            f"Please open a GitHub issue and attach a redacted sample or schema exception report: "
            f"{_build_schema_issue_url(diagnostics=diagnostics, input_path=Path(input_file))}"
        ) from exc

    if verbose:
        os.environ["EXTRACT_CHAT_DEBUG"] = "1"
    return conversation, diagnostics


def _resolve_single_output_path(input_file: str, output: str | None, format_name: str) -> Path:
    base_name = Path(input_file).stem
    ext = "md" if format_name == "markdown" else "html"
    output_file = output or f"{base_name}.{ext}"
    output_path = Path(output_file).expanduser()
    if output_path.exists() and output_path.is_dir():
        output_path = output_path / f"{base_name}.{ext}"
        logger.info("Output path is a directory; writing to %s inside it.", output_path)
    return output_path


def export_file(
    *,
    input_file: str,
    format_name: str,
    output: str | None,
    css_file: str | None,
    verbose: bool,
    force: bool,
    log_file: str | None = None,
    schema_warning_detail: str = "summary",
    media_index: bool = False,
    gh_file_schema_issue: bool = False,
    gh_repo: str = _DEFAULT_GH_REPO,
    jekyll_turn_id: str | None = None,
    jekyll_base_slug: str | None = None,
    jekyll_layout: str = "page",
    jekyll_reference_title: str = "References",
    chunk_options: ChunkOptions | None = None,
    timezone: str = "local",
    turn_index: bool = False,
    tool_json: str = "readable",
    reference_style: str = "apa",
    artifact_destination: Path | None = None,
    media_inventory_dir: Path | None = None,
    working_directory: Path | None = None,
) -> ExportResult:
    start = time.perf_counter()
    input_path = Path(input_file)
    if working_directory is not None and output is None and format_name != "jekyll":
        extension = "md" if format_name == "markdown" else "html"
        output = str(working_directory / f"{input_path.stem}.{extension}")
    warning_codes: list[str] = []

    try:
        _configure_logging(verbose=verbose, log_file=log_file)
        report("reading")
        conversation, diagnostics = _load_conversation(
            input_file,
            verbose=verbose,
            schema_warning_detail=schema_warning_detail,
        )
        warning_codes = [warning.code for warning in diagnostics.warnings]
        media_inventory_path: Path | None = None

        DocumentContext.initialize(conversation=conversation, verbose=verbose)
        try:
            if format_name == "jekyll":
                turn_id = jekyll_turn_id
                if not turn_id:
                    raise RuntimeError("--jekyll-turn-id is required when using --format jekyll")

                base_slug = jekyll_base_slug or _slugify(conversation.title)
                if not base_slug:
                    raise RuntimeError("Provide --jekyll-base-slug or ensure the conversation has a title to derive one.")

                output_dir = Path(output) if output else (working_directory or Path(".")) / base_slug
                output_dir = output_dir.expanduser().resolve()
                if output_dir.exists() and not output_dir.is_dir():
                    raise RuntimeError(f"Output path must be a directory for Jekyll exports: {output_dir}")

                exporter = JekyllTurnExporter(base_slug=base_slug, layout=jekyll_layout)
                sections, references_page = exporter.export_turn(
                    conversation=conversation,
                    turn_id=turn_id,
                    reference_page_title=jekyll_reference_title,
                    audit_dir=output_dir,
                )
                all_pages = sections + [references_page]
                if not force:
                    for page in all_pages:
                        destination = output_dir / page.filename
                        if destination.exists():
                            raise RuntimeError(f"Refusing to overwrite existing file: {destination} (use --force)")

                output_dir.mkdir(parents=True, exist_ok=True)
                for page in all_pages:
                    destination = output_dir / page.filename
                    destination.write_text(page.content, encoding="utf-8")
                    logger.info("Wrote %s", destination)

                schema_report_path = None
                if diagnostics.has_warnings:
                    schema_report_path = _schema_report_path(
                        output_path=None,
                        output_dir=output_dir,
                        input_file=input_file,
                        fmt=format_name,
                    )
                    _write_schema_report(
                        diagnostics=diagnostics,
                        destination=schema_report_path,
                        conversation=conversation,
                        input_path=input_path,
                    )
                    if gh_file_schema_issue:
                        _maybe_file_schema_issue(
                            diagnostics=diagnostics,
                            input_path=input_path,
                            report_path=schema_report_path,
                            repo=gh_repo,
                        )
                if media_index:
                    media_inventory_path = _write_media_inventory(
                        conversation=conversation,
                        input_path=input_path,
                        output_path=None,
                        output_dir=output_dir,
                        format_name=format_name,
                    )

                return ExportResult(
                    input_path=input_path,
                    format_name=format_name,
                    status="success_with_warnings" if diagnostics.has_warnings else "success",
                    output_path=output_dir,
                    schema_report_path=schema_report_path,
                    warning_count=len(diagnostics.warnings),
                    warning_codes=warning_codes,
                    media_inventory_path=media_inventory_path,
                    elapsed_seconds=time.perf_counter() - start,
                )

            processor = TurnProcessorV2()
            report("processing")
            document: RenderDocument = processor.process_conversation(conversation)
            document.schema_diagnostics = diagnostics

            config = {"css_file": css_file, "verbose": verbose, "timezone": timezone, "turn_index": turn_index, "tool_json": tool_json, "reference_style": reference_style}
            formatter = HTMLFormatter(config) if format_name == "html" else MarkdownFormatter(config)
            output_path = _resolve_single_output_path(input_file, output, format_name)
            attach_local_artifacts(document=document, input_path=input_path, output_path=output_path,
                                   artifact_destination=artifact_destination, html_previews=format_name == "html")
            unavailable_count = sum(bool(item.metadata.get("unavailable_reason")) for turn in document.turns for item in turn.media_items)
            if unavailable_count:
                warning_codes.append("unavailable_artifact")

            if output_path.exists() and output_path.is_dir():
                raise RuntimeError(f"Output path must be a file for markdown/html output. Got directory: {output_path}")
            if output_path.exists() and not force:
                raise RuntimeError(f"Refusing to overwrite existing file: {output_path} (use --force)")

            report("rendering")
            output_content = formatter.format_conversation(document)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(output_content, encoding="utf-8")
            logger.info("Wrote %s", output_path)

            if format_name == "markdown" and chunk_options is not None:
                report("chunking")
                chunk_stem = output_path.stem
                try:
                    bundle = build_markdown_chunks(document, stem=chunk_stem, options=chunk_options, formatter_config={"timezone": timezone, "tool_json": tool_json, "reference_style": reference_style})
                except NoContinuityTurns as exc:
                    warning_codes.append("no_continuity_turns")
                    logger.warning("%s", display_exception(exc))
                else:
                    chunk_dir = output_path.parent / f"{chunk_stem}-chunks"
                    write_chunk_bundle(bundle, chunk_dir, force=force)
                    logger.info("Wrote %d continuity chunks to %s", len(bundle.chunks), chunk_dir)

            schema_report_path = None
            if diagnostics.has_warnings:
                schema_report_path = _schema_report_path(
                    output_path=output_path,
                    output_dir=None,
                    input_file=input_file,
                    fmt=format_name,
                )
                _write_schema_report(
                    diagnostics=diagnostics,
                    destination=schema_report_path,
                    conversation=conversation,
                    input_path=input_path,
                )
                if gh_file_schema_issue:
                    _maybe_file_schema_issue(
                        diagnostics=diagnostics,
                        input_path=input_path,
                        report_path=schema_report_path,
                        repo=gh_repo,
                    )
            if media_index:
                media_inventory_path = _write_media_inventory(
                    conversation=conversation,
                    input_path=input_path,
                    output_path=output_path,
                    output_dir=None,
                    format_name=format_name,
                    inventory_dir=media_inventory_dir,
                )

            return ExportResult(
                input_path=input_path,
                format_name=format_name,
                status="success_with_warnings" if warning_codes else "success",
                output_path=output_path,
                title=document.title,
                schema_report_path=schema_report_path,
                warning_count=len(diagnostics.warnings) + unavailable_count + ("no_continuity_turns" in warning_codes),
                warning_codes=warning_codes,
                media_inventory_path=media_inventory_path,
                elapsed_seconds=time.perf_counter() - start,
            )
        finally:
            DocumentContext.reset()
    except Exception as exc:
        logger.error(tr("Could not convert {path} ({format}): {error}", path=input_file, format=format_name, error=display_exception(exc)))
        logger.debug("Conversion diagnostic", exc_info=True)
        return ExportResult(
            input_path=input_path,
            format_name=format_name,
            status="failed",
            warning_count=len(warning_codes),
            warning_codes=warning_codes,
            failure_type=exc.__class__.__name__,
            failure_message=str(exc),
            localized_failure_message=display_exception(exc),
            elapsed_seconds=time.perf_counter() - start,
        )


def _default_batch_output_root() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path("tmp") / f"batch-validate-{stamp}"


def _ensure_safe_batch_output(source_dir: Path, output_root: Path) -> Path:
    source_resolved = source_dir.resolve()
    output_resolved = output_root.expanduser().resolve()
    if os.path.commonpath([str(source_resolved), str(output_resolved)]) == str(source_resolved):
        raise RuntimeError("Batch output root must not be inside the source JSON directory or its symlink target.")
    return output_resolved


def _discover_json_files(batch_dir: Path) -> list[Path]:
    return sorted(
        path for path in batch_dir.rglob("*.json")
        if path.is_file() and path.suffix.lower() == ".json"
    )


def _write_batch_reports(records: list[dict[str, Any]], reports_dir: Path) -> tuple[Path, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    csv_path = reports_dir / "results.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "source_path",
                "markdown_status",
                "html_status",
                "warning_count",
                "warning_codes",
                "schema_report_paths",
                "failure_type",
                "failure_message",
                "markdown_output",
                "html_output",
                "elapsed_seconds",
            ],
        )
        writer.writeheader()
        writer.writerows(records)

    warning_counter: Counter[str] = Counter()
    failure_counter: Counter[str] = Counter()
    for record in records:
        for code in filter(None, str(record["warning_codes"]).split("|")):
            warning_counter[code] += 1
        if record["failure_type"]:
            failure_counter[str(record["failure_type"])] += 1

    markdown_successes = sum(1 for record in records if str(record["markdown_status"]).startswith("success"))
    markdown_failures = sum(1 for record in records if record["markdown_status"] == "failed")
    html_successes = sum(1 for record in records if str(record["html_status"]).startswith("success"))
    html_failures = sum(1 for record in records if record["html_status"] == "failed")
    warning_files = sum(1 for record in records if int(record["warning_count"]) > 0)
    schema_report_files = sum(1 for record in records if record["schema_report_paths"])

    md_path = reports_dir / "summary.md"
    lines = [
        "# Batch Validation Summary",
        "",
        f"- Total files discovered: {len(records)}",
        f"- Total files attempted: {len(records)}",
        f"- Markdown successes: {markdown_successes}",
        f"- Markdown failures: {markdown_failures}",
        f"- HTML successes: {html_successes}",
        f"- HTML failures: {html_failures}",
        f"- Files with schema warnings: {warning_files}",
        f"- Files with schema exception reports: {schema_report_files}",
        "",
        "## Top Warning Codes",
        "",
    ]
    if warning_counter:
        lines.extend(f"- `{code}`: {count}" for code, count in warning_counter.most_common(10))
    else:
        lines.append("- None")
    lines.extend(["", "## Top Failure Types", ""])
    if failure_counter:
        lines.extend(f"- `{failure}`: {count}" for failure, count in failure_counter.most_common(10))
    else:
        lines.append("- None")
    lines.extend(["", "## Partial Or Failed Files", ""])
    partial_or_failed = [
        record for record in records
        if "failed" in {record["markdown_status"], record["html_status"]} or int(record["warning_count"]) > 0
    ]
    if partial_or_failed:
        for record in partial_or_failed:
            lines.append(f"- `{record['source_path']}`")
            lines.append(
                f"  markdown={record['markdown_status']}, html={record['html_status']}, "
                f"warnings={record['warning_count']}, reports={record['schema_report_paths'] or 'none'}"
            )
            if record["failure_type"]:
                lines.append(f"  failure={record['failure_type']}: {record['failure_message']}")
    else:
        lines.append("- None")
    md_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return md_path, csv_path


def run_batch_validation(
    *,
    batch_dir: str,
    output_root: str | None,
    css_file: str | None,
    verbose: bool,
    log_file: str | None,
    formats: str,
    schema_warning_detail: str,
    media_index: bool,
    gh_file_schema_issue: bool,
    gh_repo: str,
) -> tuple[Path, Path, Path]:
    source_dir = Path(batch_dir).expanduser()
    if not source_dir.exists() or not source_dir.is_dir():
        raise RuntimeError(f"Batch source directory not found: {source_dir}")

    run_root = _ensure_safe_batch_output(source_dir, Path(output_root) if output_root else _default_batch_output_root())
    markdown_dir = run_root / "markdown"
    html_dir = run_root / "html"
    reports_dir = run_root / "reports"
    markdown_dir.mkdir(parents=True, exist_ok=True)
    html_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    json_files = _discover_json_files(source_dir)
    logger.info("Discovered %d JSON files in %s", len(json_files), source_dir)

    include_markdown = formats in {"both", "markdown"}
    include_html = formats in {"both", "html"}
    records: list[dict[str, Any]] = []

    for json_file in json_files:
        logger.info("Batch processing %s", json_file.name)
        md_result = None
        html_result = None

        if include_markdown:
            md_result = export_file(
                input_file=str(json_file),
                format_name="markdown",
                output=str(markdown_dir),
                css_file=None,
                verbose=verbose,
                force=True,
                log_file=log_file,
                schema_warning_detail=schema_warning_detail,
                media_index=media_index,
                gh_file_schema_issue=gh_file_schema_issue,
                gh_repo=gh_repo,
            )
        if include_html:
            html_result = export_file(
                input_file=str(json_file),
                format_name="html",
                output=str(html_dir),
                css_file=css_file,
                verbose=verbose,
                force=True,
                log_file=log_file,
                schema_warning_detail=schema_warning_detail,
                media_index=media_index,
                gh_file_schema_issue=gh_file_schema_issue,
                gh_repo=gh_repo,
            )

        warning_codes = sorted(
            set((md_result.warning_codes or []) + (html_result.warning_codes or [] if html_result else []))
        )
        schema_paths = [
            str(result.schema_report_path)
            for result in (md_result, html_result)
            if result and result.schema_report_path
        ]
        failure_result = next(
            (result for result in (md_result, html_result) if result and result.status == "failed"),
            None,
        )
        records.append(
            {
                "source_path": str(json_file),
                "markdown_status": md_result.status if md_result else "skipped",
                "html_status": html_result.status if html_result else "skipped",
                "warning_count": max((md_result.warning_count if md_result else 0), (html_result.warning_count if html_result else 0)),
                "warning_codes": "|".join(warning_codes),
                "schema_report_paths": "|".join(schema_paths),
                "failure_type": failure_result.failure_type if failure_result else "",
                "failure_message": failure_result.failure_message if failure_result else "",
                "markdown_output": str(md_result.output_path) if md_result and md_result.output_path else "",
                "html_output": str(html_result.output_path) if html_result and html_result.output_path else "",
                "elapsed_seconds": round((md_result.elapsed_seconds if md_result else 0.0) + (html_result.elapsed_seconds if html_result else 0.0), 3),
            }
        )

    summary_path, csv_path = _write_batch_reports(records, reports_dir)
    logger.info("Batch validation complete. Run root: %s", run_root)
    logger.info("Summary report: %s", summary_path)
    logger.info("CSV report: %s", csv_path)
    return run_root, summary_path, csv_path


def convert_file(source: str, args: argparse.Namespace, chunk_options: ChunkOptions | None = None, *, default_output_dir: Path | None = None) -> list[ExportResult]:
    output_stem = Path(source).stem
    destination_dir = Path(args.output_dir).expanduser() if args.output_dir else default_output_dir
    if destination_dir is not None:
        conversation, _ = _load_conversation(
            source,
            verbose=False,
            schema_warning_detail="summary",
            emit_schema_warnings=False,
        )
        output_stem = canonical_conversation_stem(conversation)
    flat_output = getattr(args, "flat_output", False)
    package_dir = Path(args.artifact_dir).expanduser() if args.artifact_dir else (destination_dir if flat_output else destination_dir / output_stem if destination_dir else None)
    if package_dir is not None:
        report("copying-artifacts")
        validate_artifact_package_destination(Path(source), package_dir, force=args.force)
    formats = ["markdown", "html"] if args.format == "both" else [args.format]
    results: list[ExportResult] = []
    for format_name in formats:
        output = args.output
        if destination_dir is not None:
            extension = "md" if format_name == "markdown" else "html"
            output = str(destination_dir / f"{output_stem}.{extension}")
        results.append(
            export_file(
                input_file=source,
                format_name=format_name,
                output=output,
                css_file=args.css_file,
                verbose=args.verbose,
                force=args.force,
                log_file=args.log_file,
                schema_warning_detail=args.schema_warning_detail,
                media_index=args.media_index,
                gh_file_schema_issue=args.gh_file_schema_issue,
                gh_repo=args.gh_repo,
                jekyll_turn_id=args.jekyll_turn_id,
                jekyll_base_slug=args.jekyll_base_slug,
                jekyll_layout=args.jekyll_layout,
                jekyll_reference_title=args.jekyll_reference_title,
                chunk_options=chunk_options if format_name == "markdown" else None,
                timezone=getattr(args, "timezone", "local"),
                turn_index=getattr(args, "turn_index", False),
                tool_json=getattr(args, "tool_json", "readable"),
                reference_style=getattr(args, "reference_style", "apa"),
                artifact_destination=package_dir if flat_output else None,
                media_inventory_dir=destination_dir if flat_output else None,
                working_directory=getattr(args, "_caller_directory", None),
            )
        )
    if package_dir is not None:
        copy_result = copy_artifact_package(Path(source), package_dir, force=args.force, root_relative=flat_output)
        if copy_result.artifact_total:
            logger.info(
                "Packaged %d artifact file(s) to %s (%d copied, %d already materialized); %d package metadata file(s) also present",
                copy_result.artifact_total,
                package_dir,
                len(copy_result.artifact_copied),
                len(copy_result.artifact_reused),
                copy_result.metadata_total,
            )
    if args.emit_tsv:
        conversation, _ = _load_conversation(
            source,
            verbose=False,
            schema_warning_detail="summary",
            emit_schema_warnings=False,
        )
        root = destination_dir or (Path(args.output).expanduser().parent if args.output else getattr(args, "_caller_directory", None) or Path.cwd())
        table_dir = (package_dir or (root / output_stem)) / "artifacts" / "derived"
        artifact_entries = load_artifact_entries(Path(source))
        existing_table_names = {
            sanitize_title(Path(str(entry.get("display_name") or entry["absolute_path"])).stem)
            for entry in artifact_entries.values()
            if Path(entry["absolute_path"]).suffix.lower() in {".csv", ".tsv", ".xls", ".xlsx", ".numbers"}
        }
        table_paths = write_embedded_tables(
            conversation,
            table_dir,
            force=args.force,
            existing_names=existing_table_names,
        )
        logger.info("Wrote %d derived TSV table(s) to %s", len(table_paths), table_dir)
    return results


def build_parser(*, native_pdf: bool = False) -> argparse.ArgumentParser:
    parser = LocalizedArgumentParser(
        description=tr("Extract a conversation from JSON or a LogGPT archive (.lgpt or .zip) in chronological order (v{version}).", version=__version__),
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "Chunk strategy and overlap mode are independent. Choose at most one overlap option and provide its numeric value.\n"
            "If no overlap option is supplied, chunking repeats one complete prior turn. Use --chunk-overlap-turns 0 for no overlap."
        ),
    )
    parser.add_argument("input_file", nargs="*", help="ChatGPT/Work, Claude, LogGPT Dots or Hermes Desktop JSON/LGPT/ZIP files or glob patterns (quote patterns for internal expansion).")
    parser.add_argument("--progress-json", action="store_true", help="Emit structured job events to stdout and use managed per-input result folders.")
    parser.add_argument("--managed-output", action="store_true", help="Use safe per-input result folders even for a single file (number collisions unless --force).")
    parser.add_argument("--timezone", default="local", help="Display time zone: local (default), UTC, IANA name such as America/Chicago, or UTC+05:30. Source epochs/UTC filenames are unchanged.")
    parser.add_argument("--turn-index", action="store_true", help="Include a collapsed linked conversation-turn index.")
    parser.add_argument("--tool-json", choices=TOOL_JSON_MODES, default="readable", help="Tool payload display: readable view plus captured payload (default), indented JSON, captured payload only, or none to hide activity in HTML and Markdown.")
    parser.add_argument("--reference-style", choices=["apa", "compact"], default="apa", help="Reference entries: APA-style with exported bibliographic fields (default), or compact linked titles. Inline citation numbers are unchanged.")
    parser.add_argument("-o", "--output", help="Output path. For batch mode this is the run root directory.")
    parser.add_argument(
        "-f",
        "--format",
        choices=["markdown", "html", "both", "jekyll"] + (["pdf"] if native_pdf else []),
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument("-c", "--css-file", help="Path to a custom CSS file for HTML output.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose debug output.")
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Show program version and exit.",
    )
    parser.add_argument("--log-file", help="Optional path to write logs to a file.")
    parser.add_argument("--force", action="store_true", help="Force overwrite existing files.")
    parser.add_argument(
        "--output-dir",
        help=(
            "Destination directory. Archive input defaults to a sibling directory matching its conversation stem; "
            "generated names include UTC start and update dates."
        ),
    )
    parser.add_argument("--artifact-dir", help="Artifact directory (default: OUTPUT_DIR/<conversation-stem>).")
    parser.add_argument("--emit-tsv", action="store_true", help="Convert embedded HTML tables to TSV artifacts.")
    parser.add_argument("--chunk", action="store_true", help="Write conversation-only Markdown continuity chunks by default.")
    parser.add_argument("--chunk-content", choices=["conversation", "transcript"], help="Use clean conversation turns (default) or legacy full-detail transcript turns.")
    parser.add_argument("--chunk-include", choices=CHUNK_INCLUDES, action="append", help="Add a detail to conversation chunks; repeat this option to add more than one.")
    parser.add_argument(
        "--chunk-strategy",
        choices=["hybrid", "turn", "heading", "paragraph", "fixed"],
        help="Select chunk boundaries independently of overlap (requires --chunk; default: hybrid).",
    )
    parser.add_argument(
        "--chunk-max-bytes",
        metavar="BYTES",
        type=int,
        help="Maximum final chunk size including headers and overlap (requires --chunk; default: 524288).",
    )
    parser.add_argument("--chunk-max-lines", metavar="LINES", type=int, help="Optional line limit per final chunk (requires --chunk).")
    parser.add_argument("--chunk-max-tokens", metavar="TOKENS", type=int, help="Optional token limit per final chunk (requires --chunk).")
    parser.add_argument("--chunk-token-encoding", metavar="ENCODING", help="Tokenizer encoding for --chunk-max-tokens (default: o200k_base).")
    parser.add_argument(
        "--chunk-upload-batch-size",
        metavar="FILES",
        type=int,
        help="Conversation chunks per upload batch in generated context-move instructions (requires --chunk; default: 10).",
    )
    overlap_group = parser.add_mutually_exclusive_group()
    overlap_group.add_argument(
        "--chunk-overlap-turns",
        metavar="N",
        type=int,
        help=tr("Repeat N complete prior turns. N is required when this option is used; use 0 for no overlap."),
    )
    overlap_group.add_argument(
        "--chunk-overlap-lines",
        metavar="N",
        type=int,
        help=tr("Repeat up to N prior lines. N is required when this option is used."),
    )
    overlap_group.add_argument(
        "--chunk-overlap-bytes",
        metavar="BYTES",
        type=int,
        help=tr("Repeat up to BYTES of prior content. BYTES is required when this option is used."),
    )
    parser.add_argument(
        "--schema-warning-detail",
        choices=["summary", "full"],
        default="summary",
        help="Show a schema drift summary only, or every warning entry (default: summary).",
    )
    parser.add_argument(
        "--media-index",
        action="store_true",
        help="Write a media inventory JSON file under a conversation-named subdirectory next to the output.",
    )
    parser.add_argument(
        "--gh-file-schema-issue",
        action="store_true",
        help="Use `gh` to file schema-drift issues automatically when warnings occur, with duplicate detection.",
    )
    parser.add_argument(
        "--gh-repo",
        default=_DEFAULT_GH_REPO,
        help=tr("GitHub repository for automatic schema issue filing (default: {repo}).", repo=_DEFAULT_GH_REPO),
    )
    parser.add_argument("--jekyll-turn-id", help="Assistant turn ID to export when using --format jekyll.")
    parser.add_argument("--jekyll-base-slug", help="Base slug used for generated filenames when using --format jekyll.")
    parser.add_argument(
        "--jekyll-layout",
        default="page",
        help="Layout value to include in generated front matter for Jekyll output (default: page)",
    )
    parser.add_argument(
        "--jekyll-reference-title",
        default="References",
        help="Title to use for the references page when exporting to Jekyll.",
    )
    parser.add_argument(
        "--batch-dir",
        help="Directory of JSON files to batch-process into markdown/html validation outputs.",
    )
    parser.add_argument(
        "--batch-formats",
        choices=["both", "markdown", "html"],
        default="both",
        help="Formats to generate in batch mode (default: both).",
    )
    return parser


def _apply_launcher_directory(args: argparse.Namespace, directory: str | None) -> None:
    """Keep CLI paths relative to the caller without needing getcwd() there.

    The sandboxed launcher supplies this private environment contract. Plain
    Python CLI runs leave it unset and retain their normal behavior. Normalize
    lexically: do not resolve symlinks, expand globs or probe permissions here.
    """
    if directory is None:
        return
    if not os.path.isabs(directory):
        raise ValueError("The CLI launcher working directory must be absolute")
    origin = Path(directory)

    def absolute(value: str) -> str:
        expanded = os.path.expanduser(value)
        return expanded if os.path.isabs(expanded) else str(origin / expanded)

    args.input_file = [absolute(value) for value in args.input_file]
    for name in ("output", "output_dir", "artifact_dir", "css_file", "log_file", "batch_dir"):
        value = getattr(args, name, None)
        if value is not None:
            setattr(args, name, absolute(value))
    if args.batch_dir and args.output is None:
        args.output = str(origin / _default_batch_output_root())
    args._caller_directory = origin


def main() -> None:
    native_pdf = os.environ.get("EXTRACT_CHAT_NATIVE_PDF") == "1"
    parser = build_parser(native_pdf=native_pdf)
    args = parser.parse_args()
    if args.format == "pdf" and not args.progress_json:
        parser.error("PDF export requires the Mac app.")
    if not args.chunk and any(value is not None for key, value in vars(args).items() if key.startswith("chunk_")):
        parser.error("Chunk options require --chunk.")
    if args.chunk and args.format not in {"markdown", "both"}:
        parser.error("Continuity chunks require Markdown or both output formats.")
    try:
        _apply_launcher_directory(args, os.environ.get("EXTRACT_CHAT_CALLER_DIRECTORY"))
    except ValueError as error:
        parser.error(display_exception(error))

    if args.batch_dir and args.input_file:
        parser.error("--batch-dir cannot be combined with positional input files")

    if args.batch_dir:
        try:
            run_batch_validation(
                batch_dir=args.batch_dir,
                output_root=args.output,
                css_file=args.css_file,
                verbose=args.verbose,
                log_file=args.log_file,
                formats=args.batch_formats,
                schema_warning_detail=args.schema_warning_detail,
                media_index=args.media_index,
                gh_file_schema_issue=args.gh_file_schema_issue,
                gh_repo=args.gh_repo,
            )
            return
        except Exception as exc:
            logger.error("Batch validation failed: %s", exc)
            sys.exit(1)

    if not args.input_file:
        parser.error("input_file is required unless --batch-dir is provided")

    # Import at the orchestration boundary: jobs reuses this module's legacy
    # conversion function without duplicating its render/artifact behavior.
    from extract_chat.jobs import ConversionOptions, ResultOverwriteError, resolve_inputs, run_jobs

    try:
        sources = resolve_inputs(args.input_file)
    except ValueError as error:
        parser.error(display_exception(error))

    chunk_options = None
    if args.chunk:
        defaults = ChunkOptions()
        overlap_turns = args.chunk_overlap_turns
        if overlap_turns is None:
            overlap_turns = 0 if args.chunk_overlap_lines is not None or args.chunk_overlap_bytes is not None else defaults.overlap_turns
        chunk_options = ChunkOptions(
            strategy=args.chunk_strategy or defaults.strategy,
            max_bytes=defaults.max_bytes if args.chunk_max_bytes is None else args.chunk_max_bytes,
            max_lines=args.chunk_max_lines,
            max_tokens=args.chunk_max_tokens,
            token_encoding=args.chunk_token_encoding or defaults.token_encoding,
            overlap_turns=overlap_turns,
            overlap_lines=args.chunk_overlap_lines or 0,
            overlap_bytes=args.chunk_overlap_bytes or 0,
            upload_batch_size=defaults.upload_batch_size if args.chunk_upload_batch_size is None else args.chunk_upload_batch_size,
            content=args.chunk_content or defaults.content,
            include=frozenset(args.chunk_include or []),
        )
        try:
            chunk_options.validate()
        except ChunkingError as error:
            parser.error(display_exception(error))

    if len(sources) > 1 or args.progress_json or args.managed_output:
        if args.output or args.artifact_dir:
            parser.error("Managed multi-file jobs use --output-dir, not --output or --artifact-dir")
        if args.gh_file_schema_issue or args.log_file:
            parser.error("Automatic GitHub filing and --log-file remain single-file/validation workflows")
        options = ConversionOptions(
            format=args.format, output_dir=Path(args.output_dir).expanduser() if args.output_dir else None,
            force=args.force, css_file=args.css_file, emit_tsv=args.emit_tsv, media_index=args.media_index,
            verbose=args.verbose, schema_warning_detail=args.schema_warning_detail, chunk_options=chunk_options,
            timezone=args.timezone, turn_index=args.turn_index,
            tool_json=args.tool_json,
            reference_style=args.reference_style,
        )
        def events(event: dict[str, Any]) -> None:
            if args.progress_json:
                print(json.dumps(event), flush=True)
            elif event.get("event") == "finished":
                detail = event.get("localized_error") or event.get("error")
                logger.info("%s: %s%s", event["input"], tr(event["status"]), f": {detail}" if detail else "")

        def request_pdf(html: Path) -> None:
            # Only static content crosses into the native renderer. Keep large
            # previews off the progress pipe and out of the published result.
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=html.parent, suffix=".json") as blocks:
                json.dump(pdf_blocks(html.read_text(encoding="utf-8")), blocks, ensure_ascii=False)
                blocks.flush()
                events({"protocol_version": 1, "event": "print-pdf", "output": str(html), "input": blocks.name})
                reply = sys.stdin.readline().strip()
            if reply != "ok":
                raise RuntimeError(reply or "The PDF renderer stopped unexpectedly.")

        try:
            records = run_jobs(sources, options, events, pdf_writer=request_pdf if native_pdf and args.progress_json else None,
                               index_title=os.environ.get("EXTRACT_CHAT_INDEX_TITLE") if args.progress_json else None)
        except ResultOverwriteError as error:
            parser.exit(2, f"{parser.prog}: {tr('error:')} {display_exception(error)}\n")
        except ValueError as error:
            parser.error(display_exception(error))
        if any(item["status"] == "cancelled" for item in records):
            sys.exit(130)
        if any(item["status"] == "failed" for item in records):
            sys.exit(1)
        return

    args.input_file = str(sources[0])


    try:
        if Path(args.input_file).suffix.lower() in ARCHIVE_SUFFIXES:
            archive_path = Path(args.input_file).expanduser()
            with tempfile.TemporaryDirectory(prefix="extract-chat-") as temp_dir:
                extracted = extract_archive(archive_path, Path(temp_dir))
                default_output_dir = (
                    archive_path.parent / extracted.json_path.stem if not args.output_dir and not args.output else None
                )
                results = convert_file(str(extracted.json_path), args, chunk_options, default_output_dir=default_output_dir)
        else:
            results = convert_file(args.input_file, args, chunk_options)
    except (ArchiveError, BadZipFile, OSError, ValueError) as error:
        logger.error("%s", display_exception(error))
        logger.debug("Conversion diagnostic", exc_info=True)
        sys.exit(1)
    if any(result.status == "failed" for result in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
