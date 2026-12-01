"""Normalize prose and group document blocks within their sections."""

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from math import ceil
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


@dataclass(frozen=True)
class ChunkGroup:
    parent: Fragment
    children: tuple[Fragment, ...]


@dataclass(frozen=True)
class ChunkProfile:
    child: int
    overlap: int
    parent: int


DEFAULT_PROFILE = ChunkProfile(384, 40, 1200)
PROFILES = {
    "slides": ChunkProfile(384, 0, 768),
    "lecture": ChunkProfile(384, 48, 1200),
    "lecture_notes": ChunkProfile(384, 32, 1024),
    "seminar": ChunkProfile(384, 32, 1024),
    "methodology": ChunkProfile(384, 48, 1200),
    "research_paper": ChunkProfile(448, 64, 1500),
    "journal_issue": ChunkProfile(448, 64, 1500),
    "textbook": ChunkProfile(448, 64, 1600),
    "calendar_plan": ChunkProfile(384, 0, 384),
    "curriculum": ChunkProfile(384, 0, 768),
    "syllabus": ChunkProfile(384, 32, 1024),
    "assignment": ChunkProfile(448, 0, 1200),
    "rubric": ChunkProfile(256, 0, 768),
}
ATOMIC_BLOCKS = {"slide", "table_row", "calendar_event", "calendar_summary"}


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


def approximate_tokens(text: str) -> int:
    return ceil(len(text) / 3)


def split_block(block: Block, budget: int, count: Callable[[str], int], overlap: int):
    if count(block.text) <= budget:
        yield block
        return
    text = block.text
    start = 0
    while start < len(text):
        if count(text[start:]) <= budget:
            stop = len(text)
        else:
            low, high = start + 1, len(text)
            while low < high:
                middle = (low + high) // 2
                if count(text[start:middle]) <= budget:
                    low = middle + 1
                else:
                    high = middle
            stop = max(start + 1, low - 1)
            midpoint = start + (stop - start) // 2
            if block.kind in {"paragraph", "list-item", "caption"}:
                sentences = list(SENTENCE_END.finditer(text, midpoint, stop))
                boundary = sentences[-1].start() if sentences else text.rfind(" ", midpoint, stop)
            else:
                boundary = text.rfind("\n", midpoint, stop)
            if boundary > start:
                stop = boundary
        part = text[start:stop].rstrip()
        if part.strip():
            locations = tuple({
                **location, "char_start": location.get("char_start", 0) + start,
                "char_end": location.get("char_start", 0) + start + len(part),
            } for location in block.locations)
            yield replace(block, text=part, locations=locations)
        if stop == len(text):
            return
        next_start = stop
        if overlap and block.kind in {"paragraph", "list-item"}:
            for match in reversed(list(re.finditer(r"\s+", text[start:stop]))):
                tail = start + match.end()
                if count(text[tail:stop]) > overlap:
                    break
                next_start = tail
        start = next_start
        if block.kind in {"paragraph", "list-item", "caption"}:
            while start < len(text) and text[start].isspace():
                start += 1
        elif text[start:start + 1] == "\n":
            start += 1


def pack_blocks(blocks, budget, count, *, overlap=0, atomic=()):
    pending = []
    for block in blocks:
        if not block.text.strip():
            continue
        if block.kind in atomic or count(block.text) > budget:
            if pending:
                yield pending
                pending = []
            for part in split_block(block, budget, count, overlap):
                yield [part]
        else:
            if pending and count(render_blocks([*pending, block])) > budget:
                yield pending
                pending = []
            pending.append(block)
    if pending:
        yield pending


def chunk_groups(
    blocks: Iterable[Block], *, initial_headings: Iterable[str] = (),
    document_type: str = "", count: Callable[[str], int] = approximate_tokens,
) -> Iterator[ChunkGroup]:
    """Keep structural boundaries, with smaller searchable passages inside a parent."""
    profile = PROFILES.get(document_type, DEFAULT_PROFILE)
    headings = list(enumerate(initial_headings, 1))
    pending = []

    def groups():
        standalone = {"calendar_event", "calendar_summary"}
        for parent in pack_blocks(pending, profile.parent, count, atomic=standalone):
            children = pack_blocks(parent, profile.child, count, overlap=profile.overlap, atomic=ATOMIC_BLOCKS)
            yield ChunkGroup(make_fragment(parent, headings), tuple(make_fragment(item, headings) for item in children))

    for block in blocks:
        if block.kind in {"heading", "break"}:
            yield from groups()
            pending = []
            if block.kind == "heading":
                headings = [(level, text) for level, text in headings if level < block.level]
                if block.text:
                    headings.append((block.level, block.text))
        else:
            pending.append(block)
    yield from groups()
