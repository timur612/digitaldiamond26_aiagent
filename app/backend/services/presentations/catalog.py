import json

from app import DATA_DIR

TEMPLATES = DATA_DIR / "storage" / "templates"
REFERENCE = TEMPLATES / "lectra_presentation_reference.pptx"
CATALOG = json.loads((TEMPLATES / "lectra_slide_layouts.json").read_text(encoding="utf-8"))
LAYOUTS = {layout["layout_id"]: layout for layout in CATALOG["layouts"]}
SLOTS = {
    (layout_id, slot["name"]): slot
    for layout_id, layout in LAYOUTS.items()
    for slot in layout["slots"]
}


def slot_limit(layout: str, slot: str, limit: str = "max_chars") -> int:
    return SLOTS[layout, slot][limit]
