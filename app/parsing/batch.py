"""Command line: python -m app.parsing batch <folder> --out <result folder>

Reads every document folder under <folder>. A document folder holds rag.md, and rag_ko.md
too when the document was translated into Korean:

    rag.md alone         a Korean document, read as it is
    rag_ko.md + rag.md   a translation and its source, read and compared

The result folder gets one result file per document (001.json, ...), names.json (which
number is which folder) and summary.json. Only summary.json is free of names and text:
it holds numbers, statuses, languages, counts, finding codes and, for the lines that were
not interpreted, which rule left them alone.

Exit codes: the worst of the documents (0 = OK, 1 = REVIEW_REQUIRED, 2 = FAILED or
skipped). 2 too when no document was found or a file of the result could not be written.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence, get_args

from app.models.document import Language
from app.parsing.ingest import PARSER_VERSION, ingest
from app.parsing.line_parser import unclassified_shape

SOURCE_NAME = "rag.md"
TRANSLATED_NAME = "rag_ko.md"
EXIT_CODES = {"OK": 0, "REVIEW_REQUIRED": 1, "FAILED": 2, "SKIPPED": 2}

# Shares of the letters of a text. Between the two limits of a pair nothing is decided.
HANGUL_SHARE = 0.3  # at least this much Hangul: Korean
HAN_SHARE = 0.3  # at least this much Han, with little Hangul: Chinese
LITTLE_SHARE = 0.05  # less Hangul or Han than this counts as none
VIETNAMESE_SHARE = 0.05  # of the Latin letters, at least this much: Vietnamese
ENGLISH_SHARE = 0.005  # of the Latin letters, at most this much: English
MIN_LETTERS = 50  # fewer letters than this decide nothing
VIETNAMESE_LETTERS = frozenset("ăâđêôơưĂÂĐÊÔƠƯ")

logger = logging.getLogger("app.parsing.batch")


def masked_form(line: str, keep_digits: bool = False) -> str:
    """The line with every letter turned into 'a' or 'A' and every digit into '9'.

    It shows how a line is built (brackets, spaces, upper case, how many digits) and
    nothing of what it says, so it can be logged.
    """
    out = []
    for char in line:
        if char.isdigit():
            out.append(char if keep_digits and char.isascii() else "9")
        elif char.isalpha():
            out.append("A" if char.isupper() else "a")
        elif char.isspace():
            out.append(" ")
        elif char.isascii():
            out.append(char)
        else:
            out.append("?")
    return "".join(out)


@dataclass(frozen=True)
class Entry:
    """One document of the summary. It holds no name and no text of a document."""

    number: int
    status: str  # OK, REVIEW_REQUIRED, FAILED or SKIPPED
    kind: str  # "korean" (rag.md alone) or "translated" (rag_ko.md, with or without rag.md)
    original_language: Optional[str] = None
    language_from: Optional[str] = None  # "file names", "detected" or "given"
    reason: Optional[str] = None  # why it was skipped or why it failed
    elements: Optional[int] = None
    findings: Optional[dict[str, int]] = None
    unclassified: Optional[dict[str, int]] = None  # shape of the line -> count
    page_like_forms: Optional[dict[str, int]] = None  # masked form -> count
    page_like_first: Optional[str] = None  # a page picture line, digits kept

    def as_json(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "status": self.status,
            "kind": self.kind,
            "original_language": self.original_language,
            "language_from": self.language_from,
            "reason": self.reason,
            "elements": self.elements,
            "findings": self.findings,
            "unclassified": self.unclassified,
            "page_like_forms": self.page_like_forms,
            "page_like_first": self.page_like_first,
        }


def detect_language(text: str) -> Optional[Language]:
    """The language a text is written in, or None when its letters do not decide it."""
    hangul = han = latin = vietnamese = 0
    for char in text:
        code = ord(char)
        if 0xAC00 <= code <= 0xD7A3:
            hangul += 1
        elif 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            han += 1
        elif char.isalpha() and code < 0x2000:
            latin += 1
            # U+1EA0..U+1EF9 are the Latin letters with the tone marks of Vietnamese
            if char in VIETNAMESE_LETTERS or 0x1EA0 <= code <= 0x1EF9:
                vietnamese += 1
    letters = hangul + han + latin
    if letters < MIN_LETTERS:
        return None
    if hangul / letters >= HANGUL_SHARE:
        return "ko"
    if hangul / letters >= LITTLE_SHARE:
        return None
    if han / letters >= HAN_SHARE:
        return "zh"
    if han / letters >= LITTLE_SHARE or not latin:
        return None
    if vietnamese / latin >= VIETNAMESE_SHARE:
        return "vi"
    if vietnamese / latin <= ENGLISH_SHARE:
        return "en"
    return None


def _language_of(path: Path) -> Optional[Language]:
    try:
        return detect_language(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return None


def find_documents(root: Path) -> list[Path]:
    """Folders under `root` (and `root` itself) that hold rag.md or rag_ko.md, in order."""
    folders = {path.parent for name in (SOURCE_NAME, TRANSLATED_NAME) for path in root.rglob(name)}
    return sorted(folders, key=lambda folder: folder.relative_to(root).as_posix())


def _read_one(
    folder: Path,
    number: int,
    *,
    doc_id: str,
    version: str,
    given: Optional[Language],
    out: Path,
) -> Entry:
    source = folder / SOURCE_NAME
    translated = folder / TRANSLATED_NAME
    if not translated.is_file():
        # rag.md alone is a Korean document. One that is clearly written in another
        # language has no translation yet: reading it as Korean would be wrong.
        found = _language_of(source)
        if found is not None and found != "ko":
            return Entry(number, "SKIPPED", "korean", found, "detected", "TRANSLATION_MISSING")
        main, source_path, language, language_from = source, None, "ko", "file names"
    else:
        source_path = source if source.is_file() else None
        if given is not None:
            language, language_from = given, "given"
        else:
            found = _language_of(source) if source_path is not None else None
            if found is None or found == "ko":
                return Entry(number, "SKIPPED", "translated", reason="LANGUAGE_UNKNOWN")
            language, language_from = found, "detected"
        main = translated
    kind = "korean" if language == "ko" else "translated"

    result = ingest(
        main, doc_id=doc_id, version=version, original_language=language, source_path=source_path
    )
    out.write_bytes(result.model_dump_json(indent=2).encode("utf-8"))
    counts = Counter(finding.code for finding in result.findings)
    shapes = Counter(
        unclassified_shape(element.text)
        for document in result.documents
        for element in document.elements
        if element.kind == "unclassified"
    )
    page_like = [
        element.text
        for document in result.documents
        for element in document.elements
        if element.kind == "unclassified" and unclassified_shape(element.text) == "page_marker_like"
    ]
    forms = Counter(masked_form(line) for line in page_like)
    # the digits of a picture line are a page number and a file number: they say why
    # the line was not read (the two differ, or one starts at 0)
    pictures = [line for line in page_like if line.startswith("![")]
    return Entry(
        number,
        result.status,
        kind,
        language,
        language_from,
        reason=result.failure.reason if result.failure is not None else None,
        elements=len(result.documents[0].elements) if result.documents else None,
        findings=dict(sorted(counts.items())),
        unclassified=dict(sorted(shapes.items())),
        page_like_forms=dict(forms.most_common()),
        page_like_first=masked_form(pictures[0], keep_digits=True) if pictures else None,
    )


def _summary(entries: Sequence[Entry]) -> dict[str, Any]:
    totals: Counter[str] = Counter()
    shapes: Counter[str] = Counter()
    forms: Counter[str] = Counter()
    for entry in entries:
        totals.update(entry.findings or {})
        shapes.update(entry.unclassified or {})
        forms.update(entry.page_like_forms or {})
    return {
        "parser_version": PARSER_VERSION,
        "documents": len(entries),
        "statuses": dict(sorted(Counter(entry.status for entry in entries).items())),
        "findings": dict(sorted(totals.items())),
        "unclassified": dict(sorted(shapes.items())),
        "page_like_forms": dict(forms.most_common()),
        "page_like_first": next(
            (entry.page_like_first for entry in entries if entry.page_like_first), None
        ),
        "entries": [entry.as_json() for entry in entries],
    }


def _write_json(path: Path, value: Any) -> None:
    path.write_bytes(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.parsing batch",
        description="Read every document folder (rag.md, rag_ko.md) under a folder.",
    )
    parser.add_argument("folder", type=Path, help="folder that holds the document folders")
    parser.add_argument("--out", type=Path, required=True, help="result folder (keep under out/)")
    parser.add_argument("--version", default="1", help="version written into every result")
    parser.add_argument(
        "--original-language",
        choices=[name for name in get_args(Language) if name != "ko"],
        default=None,
        help="language of every translated document; detected from rag.md when not given",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s"
    )
    # A log line names the type of an error only: its message can hold a path or text.
    try:
        if not args.folder.is_dir():
            logger.error("the folder was not found: check the path, and quote one with spaces")
            return 2
        folders = find_documents(args.folder)
        if not folders:
            others = sum(1 for _ in args.folder.rglob("*.md"))
            logger.error(
                "no file named %s or %s under the folder (%d .md files of another name)",
                SOURCE_NAME,
                TRANSLATED_NAME,
                others,
            )
            return 2
        args.out.mkdir(parents=True, exist_ok=True)
        if any(args.out.resolve() == folder.resolve() for folder in folders):
            logger.error("the result folder cannot be a document folder")
            return 2
    except Exception as error:
        logger.error("cannot start: %s", type(error).__name__)
        return 2

    entries: list[Entry] = []
    names: dict[str, str] = {}
    for number, folder in enumerate(folders, start=1):
        name = folder.relative_to(args.folder).as_posix()
        names[f"{number:03d}"] = name
        logger.info("document %d of %d", number, len(folders))
        try:
            entry = _read_one(
                folder,
                number,
                doc_id=name,
                version=args.version,
                given=args.original_language,
                out=args.out / f"{number:03d}.json",
            )
        except Exception as error:
            logger.error("document %d: internal error: %s", number, type(error).__name__)
            entry = Entry(number, "FAILED", "unknown", reason="INTERNAL_ERROR")
        entries.append(entry)
        if entry.status == "SKIPPED":
            logger.error("document %d: SKIPPED %s", number, entry.reason)
        else:
            logger.info(
                "document %d: %s, language=%s (%s)",
                number,
                entry.status,
                entry.original_language,
                entry.language_from,
            )

    summary = _summary(entries)
    try:
        _write_json(args.out / "names.json", names)
        _write_json(args.out / "summary.json", summary)
    except Exception as error:
        logger.error("cannot write the summary: %s", type(error).__name__)
        return 2
    logger.info(
        "documents: %d (%s)",
        len(entries),
        ", ".join(f"{status}={count}" for status, count in summary["statuses"].items()),
    )
    logger.info(
        "findings: %s",
        ", ".join(f"{code}={count}" for code, count in summary["findings"].items()) or "none",
    )
    if summary["unclassified"]:
        logger.info(
            "unclassified: %s",
            ", ".join(f"{shape}={count}" for shape, count in summary["unclassified"].items()),
        )
    for form, count in list(summary["page_like_forms"].items())[:5]:
        logger.info("page_marker_like form (%d lines): %s", count, form)
    if summary["page_like_first"]:
        logger.info("page_marker_like first picture line: %s", summary["page_like_first"])
    return max(EXIT_CODES[entry.status] for entry in entries)
