"""Normalize prose and group document blocks within their sections."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?$")
LIST_ITEM = re.compile(r"^[ \t]*(?:[-*+•●▪]|\d+[.)])[ \t]+")
FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
SENTENCE_END = re.compile(r"""(?<=[.!?…])\s+(?=[«“"(\[]*[А-ЯЁA-Z0-9])""")
WRAPPED_WORD = re.compile(r"([^\W\d_]+)([-\u2010\u2011\u00ad])[ \t]*\n[ \t]*([^\W\d_]+)")
DECORATION = re.compile(r"</?(?:mark|u)(?:\s+[^>]+)?>", re.IGNORECASE)
EMPHASIS = re.compile(r"(?<!\w)(\*\*|__|_|\*)(?=\S)(.+?)(?<=\S)\1(?!\w)")
CONTROL = str.maketrans("", "", "".join(chr(code) for code in (*range(0, 9), 11, 12, *range(14, 32), *range(127, 160))))
SPACES = str.maketrans({
    "\u00a0": " ", "\u202f": " ", "\u200b": "", "\ufeff": "",
    "\u2028": "\n", "\u2029": "\n\n",
})
COMPOUND_PREFIXES = {"по", "из", "кое", "экс", "вице", "веб", "онлайн", "бизнес", "мини"}
COMPOUND_SUFFIXES = {"то", "либо", "нибудь", "ка", "таки"}


@dataclass(frozen=True)
class Block:
    text: str
    kind: str = "paragraph"
    level: int = 0
    pages: tuple[int, ...] = ()
    locations: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Fragment:
    content: str
    pages: tuple[int, ...] = ()
    headings: tuple[str, ...] = ()
    provenance: dict[str, Any] | None = None

    def with_title(self, title: str):
        return "\n".join(dict.fromkeys((title, *self.headings, self.content)))


def clean_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").translate(CONTROL).translate(SPACES)


def unwrap_prose(text: str, *, word_forms: set[str] | None = None) -> str:
    def dehyphenate(match: re.Match) -> str:
        left, hyphen, right = match.groups()
        if hyphen == "\u00ad":
            return left + right
        if hyphen == "\u2011":
            return left + hyphen + right
        if word_forms and (left + right).casefold() in word_forms:
            return left + right
        compound = (
            len(left) == 1 or left.isupper() or not right.islower()
            or left.casefold() in COMPOUND_PREFIXES or right in COMPOUND_SUFFIXES
            or bool(word_forms and f"{left}-{right}".casefold() in word_forms)
            or (left[-1].isascii() != right[0].isascii())
        )
        return left + ("-" if compound else "") + right

    text = clean_text(text)
    text = WRAPPED_WORD.sub(dehyphenate, text).replace("\u00ad", "")
    return " ".join(text.split())


def plain_heading(text: str) -> str:
    text = DECORATION.sub("", text)
    text = EMPHASIS.sub(r"\2", text)
    return unwrap_prose(text)


def markdown_blocks(text: str) -> Iterator[Block]:
    """Read heading, paragraph, list item, table and fenced code boundaries."""
    lines = clean_text(text).splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip():
            continue
        if fence := FENCE.match(line):
            marker = fence[1]
            code = [line]
            while index < len(lines):
                current = lines[index]
                code.append(current)
                index += 1
                if current.strip().startswith(marker) and not current.strip().strip(marker[0]):
                    break
            yield Block("\n".join(code), "code")
            continue
        if heading := HEADING.match(line.strip()):
            yield Block(plain_heading(heading[2]), "heading", len(heading[1]))
            continue
        if index < len(lines) and re.fullmatch(r"(?:={3,}|-{3,})", lines[index].strip()):
            yield Block(plain_heading(line), "heading", 1 if lines[index].lstrip().startswith("=") else 2)
            index += 1
            continue
        if line.lstrip().startswith("|"):
            table = [line]
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                table.append(lines[index])
                index += 1
            yield Block("\n".join(table), "table")
            continue
        kind = "list-item" if LIST_ITEM.match(line) else "paragraph"
        paragraph = [line]
        while index < len(lines):
            current = lines[index]
            if not current.strip() or HEADING.match(current.strip()) or LIST_ITEM.match(current) or FENCE.match(current):
                break
            if current.lstrip().startswith("|"):
                break
            paragraph.append(current)
            index += 1
        indent = line[:len(line) - len(line.lstrip())] if kind == "list-item" else ""
        yield Block(indent + unwrap_prose("\n".join(paragraph)), kind)


def split_paragraph(text: str, limit: int) -> Iterator[str]:
    """Use sentences first, with a word boundary fallback for a long sentence."""
    start = 0
    while len(text) - start > limit:
        end = start + limit
        candidates = list(SENTENCE_END.finditer(text, start, end))
        stop = candidates[-1].start() if candidates else text.rfind(" ", start + 1, end)
        if stop <= start:
            stop = text.find(" ", end)
        if stop == -1:
            break
        yield text[start:stop].rstrip()
        start = stop + 1
        while start < len(text) and text[start].isspace():
            start += 1
    if start < len(text):
        yield text[start:]


def render_blocks(blocks: Iterable[Block]) -> str:
    pieces = []
    previous = None
    for block in blocks:
        if block.kind == "break" or not block.text:
            continue
        if previous:
            if previous.kind == "heading" and block.kind == "caption" and previous.text == block.text:
                continue
            pieces.append("\n" if previous.kind == block.kind == "list-item" else "\n\n")
        prefix = f"{'#' * block.level} " if block.kind == "heading" else ""
        pieces.append(prefix + block.text)
        previous = block
    return "".join(pieces)


def make_fragment(blocks: list[Block], headings: list[tuple[int, str]]) -> Fragment:
    pages = tuple(sorted({page for block in blocks for page in block.pages}))
    locations = [dict(location, block_kind=block.kind) for block in blocks for location in block.locations]
    return Fragment(render_blocks(blocks), pages, tuple(text for _, text in headings),
                    {"blocks": locations} if locations else None)


def chunk_blocks(
    blocks: Iterable[Block], *, initial_headings: Iterable[str] = (), limit: int = 1100,
) -> Iterator[Fragment]:
    """Pack adjacent blocks. Headings and explicit boundaries always start a new chunk."""
    headings = list(enumerate(initial_headings, 1))
    pending = []
    length = 0
    for block in blocks:
        if block.kind in {"heading", "break"}:
            if pending:
                yield make_fragment(pending, headings)
                pending, length = [], 0
            if block.kind == "heading":
                headings = [(level, text) for level, text in headings if level < block.level]
                if block.text:
                    headings.append((block.level, block.text))
            continue
        if not block.text:
            continue
        parts = split_paragraph(block.text, limit) if block.kind in {"paragraph", "list-item"} else (block.text,)
        for part in parts:
            if pending and length + len(part) + 2 > limit:
                yield make_fragment(pending, headings)
                pending, length = [], 0
            pending.append(Block(part, block.kind, pages=block.pages, locations=block.locations))
            length += len(part) + 2
    if pending:
        yield make_fragment(pending, headings)
