"""Dispatch known source formats to independent parsers before shared rendering."""

from typing import Any

from extract_chat.adapters.base import ParsedSource, SourceAdapter
from extract_chat.adapters.chatgpt import ChatGPTAdapter
from extract_chat.adapters.claude import ClaudeAdapter
from extract_chat.adapters.dots import DotsAdapter
from extract_chat.adapters.hermes import HermesAdapter
from extract_chat.i18n import UserFacingError

SOURCE_ADAPTERS: tuple[SourceAdapter, ...] = (DotsAdapter(), HermesAdapter(), ClaudeAdapter(), ChatGPTAdapter())


def parse_source(raw: Any, *, adapters: tuple[SourceAdapter, ...] = SOURCE_ADAPTERS) -> ParsedSource:
    """Recognize a source explicitly; never turn an unfamiliar format into an empty transcript."""
    matches = [adapter for adapter in adapters if adapter.matches(raw)]
    if len(matches) != 1:
        raise UserFacingError("Unsupported or ambiguous conversation JSON; expected ChatGPT/Work, Claude, LogGPT Dots, or Hermes Desktop.")
    return matches[0].parse(raw)


__all__ = ["ParsedSource", "SourceAdapter", "SOURCE_ADAPTERS", "parse_source"]
