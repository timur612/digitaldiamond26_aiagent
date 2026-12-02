import re
import unicodedata
from functools import lru_cache

from pymupdf import Font
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Inches, Pt

from .catalog import CATALOG, LAYOUTS
from .plan import INVALID_XML

STYLE = CATALOG["style"]
FONT, CODE_FONT = STYLE["font"], STYLE["code_font"]
BG, TEXT, ACCENT, BLUE, MUTED, DARK = (
    STYLE[key].lstrip("#") for key in ("background", "text", "accent", "secondary", "muted", "dark")
)
WHITE, BORDER, PALE, PALE_BLUE, SOFT = "FFFFFF", "D7E1EA", "D9F0EB", "E9EEFC", "EDF2F6"
MINT = "A5E0D0"
LEFT, WIDTH = 0.65, 12.03
Box = tuple[float, float, float, float]
ANCHORS = {
    (layout_id, shape["name"].removeprefix("slot.")): tuple(shape[key] for key in ("x_in", "y_in", "w_in", "h_in"))
    for layout_id, layout in LAYOUTS.items()
    for shape in layout["named_shapes"]
}


class TextOverflow(ValueError):
    pass


def rgb(value: str) -> RGBColor:
    return RGBColor.from_string(value)


@lru_cache(maxsize=3)
def metrics(font: str) -> Font:
    return Font(font)


@lru_cache(maxsize=4096)
def glyph_width(character: str, mono: bool, bold: bool) -> float:
    if unicodedata.combining(character):
        return 0
    wide = unicodedata.east_asian_width(character) in ("W", "F")
    if wide or ord(character) >= 0x1F000:
        return 1.15
    if mono:
        return 0.66 if ord(character) < 0x500 else 1.0
    if "А" <= character <= "я" or character in "Ёё":
        if character in "ЖМФШЩЫЮжмфшщыю":
            return 0.99
        return 0.82 if character.isupper() else 0.68
    font = metrics("hebo" if bold else "helv")
    return max(0.27, font.glyph_advance(ord(character))) * 1.12 if font.has_glyph(ord(character)) else 1.05


def wrap(value: str, width: float, size: int, *, bold: bool = False, pack: bool = False) -> list[str]:
    budget = width * 72 / size - 0.5
    lines = []
    value = INVALID_XML.sub("�", value).replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    for paragraph in value.split("\n"):
        line, used = "", 0.0
        at_start = True
        for token in re.findall(r"\s+|\S+", paragraph):
            advances = [glyph_width(character, False, bold) for character in token]
            if not pack and line and used + sum(advances) > budget and not token.isspace():
                lines.append(line.rstrip())
                line, used = "", 0.0
            for character, advance in zip(token, advances):
                if used + advance > budget and line:
                    lines.append(line.rstrip())
                    line, used = "", 0.0
                if at_start or line or not character.isspace():
                    line += character
                    used += advance
                at_start = at_start and character.isspace()
        lines.append(line.rstrip())
    return lines


def set_text(
    frame, value: str, width: float, height: float, *, size: int = 20, minimum: int = 10,
    color: str = TEXT, bold: bool = False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.MIDDLE,
    mono: bool = False,
):
    frame.clear()
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = Pt(0)
    frame.word_wrap = False  # Explicit line breaks use the same fitting rules in every renderer.
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = anchor
    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\v", "\n").expandtabs(4)
    for font_size in range(size, minimum - 1, -1):
        line_height = font_size * 1.24
        if mono:
            lines = value.split("\n")
            fits_width = all(sum(glyph_width(c, True, bold) for c in line) * font_size <= width * 72 - 3
                             for line in lines)
        else:
            lines = wrap(value, width, font_size, bold=bold)
            fits_width = True
        if fits_width and len(lines) * line_height <= height * 72 - 2:
            break
    else:
        if not mono:
            lines = wrap(value, width, font_size, bold=bold, pack=True)
        if mono or len(lines) * line_height > height * 72 - 2:
            raise TextOverflow(f"Текст из {len(value)} символов не помещается в блок {width:.2f} × {height:.2f}")

    for i, line in enumerate(lines):
        paragraph = frame.add_paragraph() if i else frame.paragraphs[0]
        paragraph.text = line
        paragraph.alignment = align
        paragraph.line_spacing = Pt(line_height)
        paragraph.space_before = paragraph.space_after = Pt(0)
        paragraph.font.name = CODE_FONT if mono else FONT
        paragraph.font.size = Pt(font_size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = rgb(color)


def text(slide, label: str, value: str, box: Box, **style):
    shape = slide.shapes.add_textbox(*map(Inches, box))
    shape.name = label
    set_text(shape.text_frame, value, box[2], box[3], **style)
    return shape


def slot(slide, layout_id: str, name: str, value: str, *, box: Box | None = None, **style):
    return text(slide, f"slot.{name}", value, box or ANCHORS[layout_id, name], **style)


def panel(slide, box: Box, fill: str = WHITE, *, border: str | None = BORDER, shape_type=MSO_SHAPE.ROUNDED_RECTANGLE):
    shape = slide.shapes.add_shape(shape_type, *map(Inches, box))
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb(fill)
    if border:
        shape.line.color.rgb = rgb(border)
        shape.line.width = Pt(0.8)
    else:
        shape.line.fill.background()
    if shape_type == MSO_SHAPE.ROUNDED_RECTANGLE:
        shape.adjustments[0] = 0.10
    return shape


def grid(count: int, start: float, width: float, gap: float):
    cell_width = (width - (count - 1) * gap) / count
    return [(start + i * (cell_width + gap), cell_width) for i in range(count)]


def card(slide, box: Box, title: str, body: str, *, number: int | None = None,
         accent: str = ACCENT, fill: str = WHITE, heading_fill: str | None = None):
    x, y, w, h = box
    panel(slide, box, fill)
    offset = 0.23
    if number is not None:
        text(slide, "card.number", f"{number:02}", (x + .22, y + .20, .45, .35),
             size=17, color=accent, bold=True)
        offset += .52
    if heading_fill:
        panel(slide, (x + .12, y + .12, w - .24, .81), heading_fill, border=None)
    text(slide, "card.title", title, (x + .24, y + offset, w - .48, .67),
         size=24, minimum=9, color=accent, bold=True)
    text(slide, "card.body", body, (x + .24, y + offset + .76, w - .48, h - offset - .97),
         size=21, anchor=MSO_ANCHOR.TOP)


def band(slide, value: str, *, name: str = "takeaway"):
    panel(slide, (LEFT, 6.18, WIDTH, .58), PALE, border=None)
    text(slide, f"slot.{name}", value, (.86, 6.22, 11.62, .48), size=16, color=ACCENT, bold=True)


def dark_block(slide, name: str, value: str, box: Box, *, padding: tuple[float, float], **style):
    panel(slide, box, DARK, border=None)
    x, y, w, h = box
    px, py = padding
    text(slide, f"slot.{name}", value, (x + px, y + py, w - 2 * px, h - 2 * py), color=WHITE, **style)


def arrow(slide, box: Box, *, down: bool = False):
    panel(slide, box, ACCENT, border=None, shape_type=MSO_SHAPE.DOWN_ARROW if down else MSO_SHAPE.RIGHT_ARROW)


def line(slide, x1: float, y1: float, x2: float, y2: float):
    connector = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, *map(Inches, (x1, y1, x2, y2)))
    connector.line.color.rgb = rgb(ACCENT)
    connector.line.width = Pt(1.4)


def table(slide, box: Box, headers: list[str], rows: list[list[str]], widths: list[float] | None = None):
    graphic = slide.shapes.add_table(len(rows) + 1, len(headers), *map(Inches, box))
    graphic.name = "slot.table"
    native = graphic.table
    native.first_row = native.horz_banding = False
    widths = widths or [1 / len(headers)] * len(headers)
    row_height = box[3] / (len(rows) + 1)
    for column, fraction in zip(native.columns, widths):
        column.width = Inches(box[2] * fraction)
    for i, row in enumerate([headers, *rows]):
        native.rows[i].height = Inches(row_height)
        for j, value in enumerate(row):
            cell = native.cell(i, j)
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb(DARK if i == 0 else (WHITE if i % 2 else SOFT))
            inset_x, inset_y = .16, .055
            cell.margin_left = cell.margin_right = Inches(inset_x)
            cell.margin_top = cell.margin_bottom = Inches(inset_y)
            set_text(cell.text_frame, value, native.columns[j].width.inches - 2 * inset_x, row_height - 2 * inset_y,
                     size=18, minimum=8, color=WHITE if i == 0 else TEXT, bold=i == 0 or j == 0)


def placeholder(slide, box: Box, caption: str):
    panel(slide, box, SOFT)
    x, y, w, h = box
    text(slide, "slot.image_placeholder", caption, (x + .38, y + .32, w - .76, h - .64),
         color=MUTED, bold=True, align=PP_ALIGN.CENTER)
