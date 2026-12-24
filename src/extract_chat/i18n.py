"""Localize application messages, never transcript or machine-readable text."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from functools import lru_cache
import gettext
from importlib.resources import files
import json
import os
import sys
from typing import Any
from zipfile import BadZipFile

LANGUAGES = ("en", "es", "fr", "de", "it", "ja", "pt", "zh-Hans")


def resolve_language(environment: Mapping[str, str] | None = None) -> str:
    env = os.environ if environment is None else environment
    raw = env.get("EXTRACT_CHAT_LANGUAGE") or env.get("LC_ALL") or env.get("LC_MESSAGES") or env.get("LANG") or "en"
    tag = raw.partition(".")[0].partition("@")[0].replace("_", "-").lower()
    primary = tag.partition("-")[0]
    if primary == "zh":
        return "en" if any(part in {"hant", "tw", "hk", "mo"} for part in tag.split("-")[1:]) else "zh-Hans"
    return primary if primary in LANGUAGES else "en"


@lru_cache(maxsize=len(LANGUAGES))
def _catalog(language: str) -> gettext.NullTranslations:
    if language != "en":
        resource = files("extract_chat").joinpath("locale", language, "LC_MESSAGES", "extract_chat.mo")
        try:
            with resource.open("rb") as handle:
                return gettext.GNUTranslations(handle)
        except OSError:
            pass
    return gettext.NullTranslations()


def tr(message: str, **values: object) -> str:
    translated = _catalog(resolve_language()).gettext(message)
    return translated.format(**values) if values else translated


class UserMessage:
    """An English diagnostic plus a separately renderable user-facing message."""

    def __init__(self, template: str, **values: object) -> None:
        self.template = template
        self.values = values

    def english(self) -> str:
        return self.template.format(**self.values) if self.values else self.template

    def localized(self) -> str:
        return tr(self.template, **self.values)


class UserFacingError(ValueError):
    def __init__(self, template: str, **values: object) -> None:
        self.user_message = UserMessage(template, **values)
        super().__init__(self.user_message.english())


def display_exception(error: BaseException) -> str:
    message = getattr(error, "user_message", None)
    if isinstance(message, UserMessage):
        return message.localized()
    if isinstance(error, PermissionError):
        return tr("Permission denied: {path}", path=error.filename or str(error))
    if isinstance(error, FileNotFoundError):
        return tr("File not found: {path}", path=error.filename or str(error))
    if isinstance(error, json.JSONDecodeError):
        return tr("Invalid JSON at line {line}, column {column}.", line=error.lineno, column=error.colno)
    if isinstance(error, BadZipFile):
        return tr("The archive is not a readable ZIP or LGPT file.")
    return tr(str(error))


class LocalizedArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        for key in ("description", "epilog"):
            if kwargs.get(key):
                kwargs[key] = tr(kwargs[key])
        super().__init__(*args, **kwargs)

    # argparse creates groups internally; translate the untranslated group
    # names before the help formatter sees them, without touching flags.
    def add_argument_group(self, title: str | None = None, description: str | None = None, **kwargs: Any) -> Any:
        return super().add_argument_group(tr(title) if title else title, tr(description) if description else description, **kwargs)

    def add_argument(self, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("help") not in (None, argparse.SUPPRESS):
            kwargs["help"] = tr(kwargs["help"])
        return super().add_argument(*args, **kwargs)

    def _usage(self, text: str) -> str:
        return text.replace("usage:", tr("usage:"), 1) if text.startswith("usage:") else text

    def format_help(self) -> str:
        return self._usage(super().format_help())

    def format_usage(self) -> str:
        return self._usage(super().format_usage())

    def error(self, message: str) -> None:
        for prefix, template in (
            ("unrecognized arguments: ", "Unrecognized arguments: {value}"),
            ("the following arguments are required: ", "Required arguments: {value}"),
        ):
            if message.startswith(prefix):
                message = tr(template, value=message[len(prefix):])
                break
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: {tr('error:')} {tr(message)}\n")
