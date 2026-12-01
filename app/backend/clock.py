import os
from datetime import datetime
from zoneinfo import ZoneInfo

YAKUTSK = ZoneInfo("Asia/Yakutsk")


def lesson_time() -> datetime:
    override = os.getenv("LECTRA_NOW")
    if not override:
        return datetime.now(YAKUTSK)
    fixed = datetime.fromisoformat(override)
    if fixed.utcoffset() is None:
        raise ValueError("LECTRA_NOW must include a UTC offset")
    return fixed.astimezone(YAKUTSK)
