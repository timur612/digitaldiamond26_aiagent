import re
from collections import defaultdict, deque
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, ValidationError, model_validator

from .catalog import slot_limit

SLIDE_PLAN_KEY = "_slide_plan"
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
INLINE_CITATION = re.compile(r"\[chunk-\d{1,19}\]")


def xml_text(value: str) -> str:
    if INVALID_XML.search(value):
        raise ValueError("Недопустимый символ в тексте слайда")
    return value


def one_line(value: str) -> str:
    if INLINE_CITATION.search(value):
        raise ValueError("Ссылки на фрагменты указываются в evidence_ids или sources")
    return " ".join(xml_text(value).split())


def short_text(limit: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=limit),
                     AfterValidator(one_line)]


def slot_text(layout: str, slot: str):
    return short_text(slot_limit(layout, slot))


def slot_list(layout: str, slot: str, item_type, minimum: int = 1):
    return Annotated[list[item_type], Field(min_length=minimum, max_length=slot_limit(layout, slot, "max_items"))]


Title = short_text(75)
Takeaway = slot_text("objectives", "takeaway")
SourceID = short_text(100)
ChartNumber = Annotated[FiniteFloat, Field(strict=True, ge=-1e15, le=1e15)]
Points = Annotated[int, Field(strict=True, ge=1, le=1000)]


class Content(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Card(Content):
    title: short_text(45)
    body: short_text(170)


def card_text_limit(limit: int):
    def validate(card: Card) -> Card:
        if len(card.title) + len(card.body) > limit:
            raise ValueError(f"Заголовок и текст карточки вместе должны занимать до {limit} символов")
        return card
    return Annotated[Card, AfterValidator(validate)]


class ContentSlide(Content):
    title: Title
    evidence_ids: list[SourceID] = Field(max_length=5)


class Cover(ContentSlide):
    layout_id: Literal["cover"]
    subtitle: slot_text("cover", "subtitle") | None = None
    course: slot_text("cover", "course") | None = None
    session: slot_text("cover", "session") | None = None


class Objectives(ContentSlide):
    layout_id: Literal["objectives"]
    title: slot_text("objectives", "title")
    items: slot_list("objectives", "items", card_text_limit(slot_limit("objectives", "items", "item_max_chars")))
    takeaway: Takeaway


class Section(ContentSlide):
    layout_id: Literal["section"]
    title: slot_text("section", "title")
    subtitle: slot_text("section", "subtitle") | None = None
    section_no: slot_text("section", "section_no") | None = None


class Concept(ContentSlide):
    layout_id: Literal["concept"]
    definition: slot_text("concept", "definition")
    example: Card
    image_placeholder: slot_text("concept", "image_placeholder") | None = None
    takeaway: Takeaway


class Comparison(ContentSlide):
    layout_id: Literal["comparison"]
    columns: slot_list("comparison", "columns", card_text_limit(slot_limit("comparison", "columns", "item_max_chars")), 2)
    takeaway: Takeaway


class Process(ContentSlide):
    layout_id: Literal["process"]
    steps: slot_list("process", "steps", card_text_limit(slot_limit("process", "steps", "item_max_chars")))
    takeaway: Takeaway


class Branch(Content):
    title: short_text(45)
    children: list[short_text(30)] = Field(min_length=1, max_length=3)


class Hierarchy(ContentSlide):
    layout_id: Literal["hierarchy"]
    root: slot_text("hierarchy", "root")
    branches: slot_list("hierarchy", "branches", Branch)
    takeaway: Takeaway


class Table(ContentSlide):
    layout_id: Literal["table"]
    columns: slot_list("table", "columns", short_text(40))
    rows: slot_list("table", "rows", slot_list("table", "columns", short_text(55)))
    takeaway: Takeaway

    @model_validator(mode="after")
    def rectangular(self):
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("Количество ячеек в каждой строке должно совпадать с количеством столбцов")
        return self


class ChartSeries(Content):
    name: short_text(30)
    values: list[ChartNumber] = Field(min_length=1, max_length=slot_limit("line_chart", "chart", "max_categories"))


class ChartData(Content):
    categories: list[short_text(22)] = Field(min_length=1, max_length=slot_limit("line_chart", "chart", "max_categories"))
    series: list[ChartSeries] = Field(min_length=1, max_length=slot_limit("line_chart", "chart", "max_series"))

    @model_validator(mode="after")
    def matching_series(self):
        if any(len(series.values) != len(self.categories) for series in self.series):
            raise ValueError("В каждом ряду должно быть по одному значению на категорию")
        return self


class ChartSlide(ContentSlide):
    subtitle: short_text(110) | None = None
    chart: ChartData
    data_note: slot_text("bar_chart", "data_note")

    @model_validator(mode="after")
    def chart_limits(self):
        for field in ("categories", "series"):
            if len(getattr(self.chart, field)) > slot_limit(self.layout_id, "chart", f"max_{field}"):
                raise ValueError(f"Слишком много элементов в chart.{field} для {self.layout_id}")
        return self


class BarChart(ChartSlide):
    layout_id: Literal["bar_chart"]
    insight: slot_text("bar_chart", "insight")


class LineChart(ChartSlide):
    layout_id: Literal["line_chart"]
    insight: slot_text("line_chart", "insight")


class Variable(Content):
    symbol: short_text(12)
    meaning: short_text(80)


class Formula(ContentSlide):
    layout_id: Literal["formula"]
    formula: slot_text("formula", "formula")
    variables: slot_list("formula", "variables", Variable)
    condition: slot_text("formula", "condition")


class WorkedExample(ContentSlide):
    layout_id: Literal["worked_example"]
    input: slot_list("worked_example", "input", short_text(18))
    output: slot_list("worked_example", "output", short_text(18))
    explanation: slot_text("worked_example", "explanation")
    takeaway: Takeaway


class Code(ContentSlide):
    layout_id: Literal["code"]
    code: Annotated[str, StringConstraints(min_length=1, max_length=slot_limit("code", "code")), AfterValidator(xml_text)]
    explanation: slot_text("code", "explanation")
    takeaway: Takeaway

    @model_validator(mode="after")
    def code_lines(self):
        lines = self.code.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).split("\n")
        if (not self.code.strip() or len(lines) > slot_limit("code", "code", "max_lines")
                or any(len(line) > 60 for line in lines)):
            raise ValueError("Код должен занимать до 9 строк, до 60 символов в строке с учётом отступов")
        return self


class Practice(ContentSlide):
    layout_id: Literal["practice"]
    scenario: slot_text("practice", "scenario")
    steps: slot_list("practice", "steps", card_text_limit(slot_limit("practice", "steps", "item_max_chars")))
    deliverable: slot_text("practice", "deliverable")


class Criterion(Content):
    title: short_text(45)
    description: short_text(105)
    points: Points


class Rubric(ContentSlide):
    layout_id: Literal["rubric"]
    criteria: slot_list("rubric", "criteria", Criterion)
    total: Points
    takeaway: Takeaway

    @model_validator(mode="after")
    def matching_total(self):
        if self.total != sum(criterion.points for criterion in self.criteria):
            raise ValueError("Сумма баллов критериев должна совпадать с total")
        return self


class Summary(ContentSlide):
    layout_id: Literal["summary"]
    items: slot_list("summary", "items", card_text_limit(slot_limit("summary", "items", "item_max_chars")))
    next_step: slot_text("summary", "next_step")


class Sources(ContentSlide):
    layout_id: Literal["sources"]
    sources: slot_list("sources", "sources", SourceID)


# Each variant has a distinct literal layout_id. The gateway receives a JSON Schema anyOf.
SlideSpec = (
    Cover | Objectives | Section | Concept | Comparison | Process | Hierarchy | Table | BarChart | LineChart
    | Formula | WorkedExample | Code | Practice | Rubric | Summary | Sources
)


def citation_ids(slide: ContentSlide) -> list[str]:
    sources = slide.sources if isinstance(slide, Sources) else []
    return list(dict.fromkeys([*slide.evidence_ids, *sources]))


def chart_note(slide: ChartSlide) -> str:
    return slide.data_note if slide.evidence_ids else f"Иллюстративные данные. {slide.data_note}"


def number_label(value: float) -> str:
    return str(int(value)) if value.is_integer() else str(value)


def slide_text(slide: ContentSlide) -> dict[str, str]:
    """Keep the editor and publication contract as title/body."""
    def cards(items: list[Card]) -> list[str]:
        return [f"- **{item.title}** — {item.body}" for item in items]

    match slide:
        case Cover():
            blocks = [slide.subtitle, slide.course, slide.session]
        case Section():
            blocks = [f"Раздел {slide.section_no}" if slide.section_no else None, slide.subtitle]
        case Objectives() | Summary():
            blocks = [*cards(slide.items), slide.next_step if isinstance(slide, Summary) else slide.takeaway]
        case Concept():
            blocks = [slide.definition, *cards([slide.example]), slide.image_placeholder, slide.takeaway]
        case Comparison():
            blocks = [*cards(slide.columns), slide.takeaway]
        case Process() | Practice():
            blocks = ([slide.scenario, *cards(slide.steps), slide.deliverable] if isinstance(slide, Practice)
                      else [*cards(slide.steps), slide.takeaway])
        case Hierarchy():
            blocks = [slide.root, *(f"- {branch.title} — {', '.join(branch.children)}"
                                    for branch in slide.branches), slide.takeaway]
        case Table():
            blocks = [" · ".join(slide.columns), *(" · ".join(row) for row in slide.rows), slide.takeaway]
        case ChartSlide():
            blocks = [slide.subtitle, " · ".join(slide.chart.categories), *(
                f"{series.name} — {', '.join(map(number_label, series.values))}" for series in slide.chart.series
            ), slide.insight, chart_note(slide)]
        case Formula():
            blocks = [slide.formula, *(f"- {item.symbol} — {item.meaning}" for item in slide.variables), slide.condition]
        case WorkedExample():
            blocks = ["Вход — " + ", ".join(slide.input), "Результат — " + ", ".join(slide.output),
                      slide.explanation, slide.takeaway]
        case Code():
            fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", slide.code)), default=0))
            blocks = [f"{fence}\n{slide.code}\n{fence}", slide.explanation, slide.takeaway]
        case Rubric():
            blocks = [*(f"- {item.title} ({item.points} б.) — {item.description}" for item in slide.criteria),
                      f"Итого — {slide.total} б.", slide.takeaway]
        case Sources():
            blocks = []
        case _:
            raise TypeError(f"Неизвестный тип слайда {type(slide)}")
    if ids := citation_ids(slide):
        blocks.append(" ".join(f"[{source_id}]" for source_id in ids))
    return {"title": slide.title, "body": "\n\n".join(filter(None, blocks)) or slide.title}


class SlidePlan(Content):
    title: short_text(200)
    audience: short_text(100)
    slides: list[SlideSpec] = Field(min_length=1, max_length=15)

    @model_validator(mode="after")
    def preview_size(self):
        if any(len(slide_text(slide)["body"]) > 800 for slide in self.slides):
            raise ValueError("Содержание одного слайда для предпросмотра должно занимать до 800 символов")
        return self

    def check_evidence(self, sources: list[dict]) -> None:
        available = {source["citation_id"] for source in sources}
        if any(source_id not in available for slide in self.slides for source_id in citation_ids(slide)):
            raise ValueError("В SlidePlan есть ссылка за пределами переданных источников")


def matching_slides(preview: dict) -> list[ContentSlide | None]:
    """Keep structured layouts when their editable API projection still matches."""
    originals = defaultdict(deque)
    if saved := preview.get(SLIDE_PLAN_KEY):
        for slide in SlidePlan.model_validate(saved).slides:
            text = slide_text(slide)
            originals[text["title"], text["body"]].append(slide)
    slides = preview["slides"]
    matched = [originals[slide["title"], slide["body"]].popleft()
               if originals[slide["title"], slide["body"]] else None for slide in slides]
    unmatched_by_body = defaultdict(list)
    for (_, body), specs in originals.items():
        unmatched_by_body[body].extend(specs)
    for index, (slide, spec) in enumerate(zip(slides, matched)):
        if spec is not None or len(unmatched_by_body[slide["body"]]) != 1:
            continue
        original = unmatched_by_body[slide["body"]].pop()
        try:
            matched[index] = type(original).model_validate({**original.model_dump(), "title": slide["title"]})
        except ValidationError:
            pass
    return matched
