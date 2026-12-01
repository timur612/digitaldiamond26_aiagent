"""Read PDF layout boxes and prepare clean blocks with page coordinates."""

import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

import pymupdf

from .structure import (
    DECORATION, FENCE, HEADING, LIST_ITEM, Block, chunk_groups, clean_text, markdown_blocks,
    plain_heading, render_blocks, unwrap_prose,
)

PAGE_NUMBER = re.compile(
    r"^(?:(?:стр(?:аница)?\.?|page|p\.)\s+)?[#№–—-]?\s*"
    r"(?:\d{1,4}|[ivxlcdm]{1,8})(?:\s*(?:/|of|из)\s*\d{1,4})?\s*[–—-]?$",
    re.IGNORECASE,
)
DOT_LEADER = re.compile(r"(?:\.\s*){4,}\d{1,4}\b")
CONTENTS = re.compile(r"^(?:оглавление|содержание|table of contents|contents)[.:]?$", re.IGNORECASE)
CAPTION = re.compile(r"^(?:рис(?:унок|\.)|fig(?:ure|\.)|табл(?:ица|\.)|table)\s*[\dА-ЯA-Z][\d.]*\s*[-–—.: ]", re.IGNORECASE)
SECTION_NUMBER = re.compile(r"^(?:(?:глава|раздел|chapter|part)\s+)?(\d+(?:\.\d+)*)(?:\.)?\s+(?=\S)", re.IGNORECASE)
END_SECTIONS = {"заключение", "литература", "список литературы", "библиография", "conclusion", "references"}
PICTURE_TEXT_TAG = re.compile(r"<!--\s*(?:Start|End) of picture text\s*-->", re.IGNORECASE)
WORD_FORM = re.compile(r"[^\W\d_]+(?:[-\u2011][^\W\d_]+)*")
SYMBOL_FONT = {
    **{0xF000 + ord(glyph): char for glyph, char in zip(
        "ABGDEZHQIKLMNXOPRSTUFCYWVabgdezhqiklmnxoprstufcywv",
        "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩςαβγδεζηθικλμνξοπρστυφχψωϖ", strict=True,
    )},
    0xF02B: "+", 0xF02D: "−", 0xF03D: "=", 0xF03C: "<", 0xF03E: ">",
    0xF0A3: "≤", 0xF0B3: "≥", 0xF0B4: "×", 0xF0B9: "≠", 0xF0BB: "≈",
    0xF0D6: "√", 0xF0E5: "∑", 0xF0F2: "∫",
}


@dataclass(frozen=True)
class LayoutBox:
    text: str
    category: str
    bbox: tuple[int, int, int, int]

    @property
    def height(self):
        return self.bbox[3] - self.bbox[1]


def box_text(text: str) -> str:
    text = PICTURE_TEXT_TAG.sub("", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"(?m)^([ \t]*)\ufffd(?=[ \t]+\S)", r"\1-", text)
    return DECORATION.sub("", clean_text(text).translate(SYMBOL_FONT)).strip("\n").rstrip()


def box_label(text: str) -> str:
    label = plain_heading(re.sub(r"^#{1,6}\s+", "", text.strip()))
    return re.sub(r"^[•●▪]\s+", "", label)


def margin(box: LayoutBox, height: float) -> str | None:
    if box.bbox[1] <= 0.13 * height:
        return "top"
    if box.bbox[3] >= 0.88 * height:
        return "bottom"
    return None


def margin_key(box: LayoutBox, height: float):
    edge = margin(box, height)
    if (not edge or box.height > 0.045 * height
            or box.category in {"picture", "caption", "formula", "table", "list-item"}):
        return None
    key = box_label(box.text).casefold()
    return (edge, key) if 0 < len(key) <= 160 else None


def is_running_text(box: LayoutBox, height: float, repeated: set[tuple[str, str]]) -> bool:
    edge = margin(box, height)
    if not edge:
        return False
    if (box.category in {"text", "page-header", "page-footer", "section-header"}
            and box.height <= 0.045 * height and PAGE_NUMBER.fullmatch(box_label(box.text))):
        return True
    if margin_key(box, height) in repeated:
        return True
    # Require a matching position as the classifier can label slide titles as footers.
    if box.height <= 0.045 * height:
        return (
            (box.category == "page-header" and edge == "top" and box.bbox[3] <= 0.09 * height)
            or (box.category == "page-footer" and edge == "bottom" and box.bbox[1] >= 0.89 * height)
        )
    return False


def contents_entry_count(boxes: list[LayoutBox]) -> int:
    return sum(len(DOT_LEADER.findall(box.text)) for box in boxes if box.category != "picture")


def contents_headings(boxes: list[LayoutBox]) -> dict[str, str]:
    headings = {}
    for box in boxes:
        for line in box.text.splitlines():
            if leader := DOT_LEADER.search(line):
                label = box_label(line[:leader.start()].strip(" |_*\t")).strip(" *_")
                if section := SECTION_NUMBER.match(label):
                    headings[section[1]] = label[section.end():].casefold()
    return headings


def book_heading(label: str, outline: dict[str, str]) -> tuple[int, bool]:
    if section := SECTION_NUMBER.match(label):
        number = section[1]
        title = label[section.end():].casefold()
        expected = outline.get(number, "")
        in_contents = bool(expected and (
            title == expected or title.startswith(expected + " ") or expected.startswith(title + " ")
        ))
        return min(6, number.count(".") + 1), in_contents
    return 0, False


def merge_wrapped_headings(boxes: list[LayoutBox], outline: dict[str, str], height: float):
    index = 0
    while index < len(boxes):
        box = boxes[index]
        index += 1
        label = box_label(box.text)
        if box.category == "section-header" and (section := SECTION_NUMBER.match(label)):
            expected = outline.get(section[1], "")
            while (index < len(boxes) and expected.startswith(label[section.end():].casefold() + " ")
                   and boxes[index].bbox[1] - box.bbox[3] <= 0.025 * height):
                following = boxes[index]
                extended = f"{label} {box_label(following.text)}"
                if not expected.startswith(extended[section.end():].casefold()):
                    break
                x0 = min(box.bbox[0], following.bbox[0])
                x1 = max(box.bbox[2], following.bbox[2])
                box = replace(box, text=extended, bbox=(x0, box.bbox[1], x1, following.bbox[3]))
                label = extended
                index += 1
        yield box


def recover_slide_heading(page: pymupdf.Page) -> LayoutBox | None:
    """Recover a selectable title when the layout sees a full-slide illustration."""
    height = page.cropbox.height
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags, sort=True)["blocks"]:
        _, y0, _, _ = block["bbox"]
        if y0 > 0.30 * height:
            continue
        for line in block["lines"]:
            spans = line["spans"]
            text = box_text("".join(span["text"] for span in spans))
            if (text and not PAGE_NUMBER.fullmatch(text)
                    and max((span["size"] for span in spans), default=0) >= 0.045 * height):
                return LayoutBox(text, "section-header", tuple(round(coord) for coord in line["bbox"]))
    return None


def make_blocks(box: LayoutBox, page: int, words: set[str], *, slide: bool, first_heading: bool,
                numbered_parent: int, outline: dict[str, str]) -> list[Block]:
    location = {"page": page, "bbox": list(box.bbox), "kind": box.category}
    source = {"pages": (page,), "locations": (location,)}
    text = box.text
    label = box_label(text)
    if box.category == "caption" or (
        box.category not in {"table", "formula"} and len(label) <= 240 and CAPTION.match(label)
    ):
        return [Block(unwrap_prose(text, word_forms=words), "caption", **source)]
    heading = HEADING.match(text.strip())
    if box.category in {"title", "section-header", "page-header", "page-footer"} or heading:
        level = len(heading[1]) if heading else 1
        numbered_level, in_contents = book_heading(label, outline)
        if slide:
            level = 1 if first_heading else max(2, level)
        elif label.casefold() in END_SECTIONS:
            level = 1
        elif in_contents:
            level = numbered_level
        elif numbered_level:
            level = max(level, numbered_level)
            if outline and numbered_level == 1 and numbered_parent:
                level = max(2, level)
        elif box.category != "title" and numbered_parent:
            level = min(6, max(level, numbered_parent + 1))
        return [Block(label, "heading", level, **source)]
    if box.category in {"table", "formula"}:
        return [Block(text, box.category, **source)]
    if box.category == "list-item" or LIST_ITEM.match(text):
        indent = text[:len(text) - len(text.lstrip())]
        return [Block(indent + unwrap_prose(text, word_forms=words), "list-item", **source)]
    if FENCE.match(text):
        return [replace(block, **source) for block in markdown_blocks(text)]
    return [Block(unwrap_prose(text, word_forms=words), **source)]


def continuing_paragraph(previous: Block, following: Block) -> bool:
    if previous.kind != "paragraph" or following.kind != "paragraph":
        return False
    if previous.pages[-1] + 1 != following.pages[0]:
        return False
    return previous.text.endswith(("-", "\u2010", "\u2011")) or (
        previous.text[-1] not in ".!?…:;»”)" and following.text[0].islower()
    )


def read_pdf(path: Path, **chunk_options):
    with pymupdf.open(path) as pdf:
        if pdf.needs_pass:
            raise ValueError("Encrypted PDF")
        pages = pdf.to_markdown(
            page_chunks=True, header=True, footer=True, use_ocr=False,
            ignore_images=True, force_text=True,
        )
        boxes_by_page = [
            [LayoutBox(box_text(page["text"][slice(*box["pos"])]), box["class"], tuple(box["bbox"]))
             for box in page["page_boxes"]]
            for page in pages
        ]
        bounds = [(page.cropbox.width, page.cropbox.height) for page in pdf]
        filename_title = (pdf.metadata.get("title") or "").casefold()
        slide_deck = (
            filename_title.endswith((".ppt", ".pptx", ".odp"))
            or sum(w > 1.5 * h for w, h in bounds) >= 0.75 * len(bounds)
        )
        counts = Counter(
            key for boxes, (_, height) in zip(boxes_by_page, bounds, strict=True)
            for key in {margin_key(box, height) for box in boxes} if key
        )
        repeated = {key for key, count in counts.items() if count >= 3 or (count >= 2 and len(pdf) <= 3)}
        words = {word.casefold() for boxes in boxes_by_page for box in boxes if box.category != "picture"
                 for word in WORD_FORM.findall(box.text)}
        blocks: list[Block] = []
        skipped = Counter()
        contents_pages = []
        missing_text = []
        outline: dict[str, str] = {}
        numbered_parent = 0
        for index, (boxes, (width, height)) in enumerate(zip(boxes_by_page, bounds, strict=True)):
            number = index + 1
            slide = slide_deck and width > 1.25 * height
            visible = [box for box in boxes if box.text and box.category != "picture"]
            if not visible and not pdf[index].get_text().strip():
                missing_text.append(number)
            filtered = [box for box in visible if not is_running_text(box, height, repeated)]
            skipped["running_text"] += len(visible) - len(filtered)
            skipped["pictures"] += sum(box.category == "picture" for box in boxes)
            entries = contents_entry_count(filtered)
            begins_contents = any(CONTENTS.fullmatch(box_label(box.text)) for box in filtered)
            continues_contents = contents_pages and contents_pages[-1] == number - 1
            catalogue = (begins_contents and entries >= 2) or ((number == 1 or continues_contents) and entries >= 4)
            if catalogue:
                contents_pages.append(number)
                outline.update(contents_headings(filtered))
                filtered = [box for box in filtered if not (
                    DOT_LEADER.search(box.text) or CONTENTS.fullmatch(box_label(box.text))
                )]
            if slide and not filtered and any(
                box.category == "picture" and box.height > 0.72 * height for box in boxes
            ):
                if recovered := recover_slide_heading(pdf[index]):
                    filtered = [recovered]

            on_page: list[Block] = []
            first_heading = True
            for box in merge_wrapped_headings(filtered, outline, height):
                for block in make_blocks(box, number, words, slide=slide, first_heading=first_heading,
                                         numbered_parent=numbered_parent, outline=outline):
                    if not block.text:
                        continue
                    if block.kind == "heading":
                        first_heading = False
                        if not slide:
                            depth, in_contents = book_heading(block.text, outline)
                            if block.level == 1:
                                numbered_parent = int(depth == 1)
                            elif depth == block.level and (in_contents or not outline or depth > 1):
                                numbered_parent = depth
                    on_page.append(block)

            if slide and on_page:
                blocks.append(Block("", "break"))
                if all(block.kind == "heading" for block in on_page) and any(
                    box.category == "picture" for box in boxes
                ):
                    title = on_page[-1]
                    on_page.append(replace(title, kind="caption", level=0))
            if blocks and on_page and continuing_paragraph(blocks[-1], on_page[0]):
                previous, following = blocks.pop(), on_page.pop(0)
                text = unwrap_prose(f"{previous.text}\n{following.text}", word_forms=words)
                blocks.append(Block(text, pages=previous.pages + following.pages,
                                    locations=previous.locations + following.locations))
            blocks.extend(on_page)

        metadata = {
            "page_count": len(pdf), "pages_without_text": missing_text, "contents_pages": contents_pages,
            "removed": dict(skipped), "block_counts": dict(Counter(block.kind for block in blocks if block.text)),
        }
        if slide_deck and not chunk_options.get("document_type"):
            chunk_options["document_type"] = "slides"
        groups = list(chunk_groups(blocks, **chunk_options))
        if not groups and len(missing_text) < len(pdf):
            # A brief PDF can be classified entirely as running text by the layout parser.
            blocks = [
                Block(unwrap_prose(text), pages=(number,),
                      locations=({"page": number, "bbox": [x0, y0, x1, y1]},))
                for number, page in enumerate(pdf, 1)
                for x0, y0, x1, y1, text, _, kind in page.get_text("blocks", sort=True)
                if kind == 0 and text.strip()
            ]
            metadata["block_counts"] = {"paragraph": len(blocks)}
            groups = list(chunk_groups(blocks, **chunk_options))
    return render_blocks(blocks), metadata, groups
